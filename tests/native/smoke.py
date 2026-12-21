"""Native genesis-only smoke test; run only inside Docker --network none.

Creates an ephemeral, private data directory. No mining, transactions,
existing wallets, external peers, or production keys are used. It verifies
authenticated RPC, chain identity, decoded genesis and address ownership,
and unpaid request persistence; it does not verify funded settlement.
"""

import asyncio
import secrets
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from daemons.tri_maza_evidence import GENESIS, EvidenceError
from daemons.tri_maza_node import InvoiceReservations, LoopbackRPC, NodeError
from daemons.tri_maza_policy import MAZA, TRI, CoinPolicy
from daemons.tri_maza_protocol import PR_UNPAID, ReceiveProtocol


def require_isolation() -> None:
    interfaces = {p.name for p in Path("/sys/class/net").iterdir()}
    if interfaces != {"lo"}:
        raise RuntimeError("Native smoke requires Docker --network none")


def stop(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=60)
        except subprocess.TimeoutExpired as exc:
            proc.kill()
            proc.wait()
            raise RuntimeError("Native daemon did not shut down cleanly") from exc


def native_invoice_fixture(root: Path, policy: CoinPolicy, rpc: LoopbackRPC) -> ReceiveProtocol:
    require_isolation()

    def genesis_rpc(method: str, *args: Any) -> Any:
        result = rpc(method, *args)
        if method == "getblockchaininfo":
            # Only the sync flag is synthetic. The chain, genesis, actual tip,
            # native address allocation and ownership all come from the node.
            if (
                result["chain"] != "main"
                or result["blocks"] != 0
                or result["headers"] != 0
                or result["bestblockhash"] != GENESIS[policy.ticker]
            ):
                raise RuntimeError("Invoice fixture must stay at isolated genesis")
            return {**result, "initialblockdownload": False}
        return result

    return ReceiveProtocol(InvoiceReservations(root / "invoice.db", policy, genesis_rpc), "native:smoke", 2)


def create_native_invoice(root: Path, policy: CoinPolicy, rpc: LoopbackRPC) -> dict[str, Any]:
    # If the pinned node reports initial download, the real policy
    # must refuse the invoice without allocating a destination.
    if rpc("getblockchaininfo").get("initialblockdownload", False if policy == TRI else None) is not False:
        raw = InvoiceReservations(root / "raw.db", policy, rpc)
        try:
            raw.reserve("req-ibd", "1", 2)
        except EvidenceError as exc:
            assert str(exc) == "Node reports incomplete synchronization"
        else:
            raise AssertionError("Unsynchronized node reserved a payment address")
    amount = policy.format_amount(1)
    protocol = native_invoice_fixture(root, policy, rpc)
    invoice = protocol.add_request(amount, "isolated invoice", 3600, wallet="native:smoke", request_id="req-native")
    assert invoice["status"] == PR_UNPAID and invoice["tx_hashes"] == []
    assert invoice[f"amount_{policy.ticker}"] == amount
    assert invoice["URI"] == policy.payment_uri(invoice["address"], 1)
    return invoice


def run(policy: CoinPolicy, *, with_sdk: bool = False) -> None:
    require_isolation()
    daemon, cli = ("trianglesd", "triangles-cli") if policy == TRI else ("mazad", "maza-cli")
    port = 19342
    with TemporaryDirectory(prefix="bitcart-native-") as tmp:
        root = Path(tmp)
        conf = root / "node.conf"
        password = secrets.token_hex(32)
        conf.write_text(f"rpcuser=fixture\nrpcpassword={password}\n")
        conf.chmod(0o600)
        common = [f"-datadir={root}", f"-conf={conf}", f"-rpcport={port}"]
        flags = ["-daemon=0", "-server=1", "-rpcbind=127.0.0.1", "-listen=0", "-upnp=0", "-dnsseed=0", "-connect=127.0.0.1:1"]
        if policy == TRI:
            flags += [
                "-notor=1",
                "-recovery-mode=1",
                "-i2p=0",
                "-nobootstrap=1",
                "-snapshot=0",
                "-staking=0",
                "-noseedurl=1",
                "-onionseed=0",
                "-keypool=50",
            ]
        else:
            flags += ["-discover=0", "-listenonion=0", "-addresstype=legacy", "-keypool=50"]
        rpc = LoopbackRPC(port, "fixture", password)
        with (root / "daemon.log").open("wb") as log:

            def start() -> subprocess.Popen[bytes]:
                return subprocess.Popen([daemon, *common, *flags], stdout=log, stderr=subprocess.STDOUT)

            def ready(proc: subprocess.Popen[bytes]) -> dict[str, Any]:
                for _ in range(120):
                    if proc.poll() is not None:
                        raise RuntimeError("Native daemon exited before RPC readiness")
                    try:
                        return rpc("getblockchaininfo")
                    except NodeError:
                        time.sleep(1)
                raise RuntimeError("Native RPC startup timed out")

            def verify_genesis(proc: subprocess.Popen[bytes]) -> None:
                info = ready(proc)
                assert info["chain"] == "main" and info["blocks"] == 0, "Unexpected chain or height"
                genesis = rpc("getblockhash", 0)
                assert genesis == GENESIS[policy.ticker], "Wrong genesis"
                block = rpc("getblock", genesis, 2)
                assert block["hash"] == genesis and block["height"] == 0
                assert isinstance(block["tx"], list) and block["tx"] and isinstance(block["tx"][0], dict)
                peers = subprocess.check_output([cli, *common, "getconnectioncount"], text=True, timeout=15).strip()
                assert peers == "0", "Unexpected peer connectivity"

            proc = start()
            try:
                verify_genesis(proc)
                args = () if policy == TRI else ("", "legacy")
                addresses = [rpc("getnewaddress", *args) for _ in range(2)]
                assert len(set(addresses)) == 2
                invoice = create_native_invoice(root, policy, rpc)
                assert invoice["address"] not in addresses
                for addr in [*addresses, invoice["address"]]:
                    assert policy.validate_address(addr)
                    assert rpc("validateaddress", addr)["ismine"] is True
            finally:
                stop(proc)
            proc = start()
            try:
                verify_genesis(proc)
                for addr in addresses:
                    assert rpc("validateaddress", addr)["ismine"] is True
                reopened = native_invoice_fixture(root, policy, rpc)
                assert reopened.get_request("req-native", wallet="native:smoke") == invoice
                assert (
                    reopened.add_request(
                        policy.format_amount(1), "isolated invoice", 3600, wallet="native:smoke", request_id="req-native"
                    )
                    == invoice
                )
                assert rpc("validateaddress", invoice["address"])["ismine"] is True
                new_addr = rpc("getnewaddress", *args)
                assert policy.validate_address(new_addr) and new_addr not in addresses
                if with_sdk:
                    from tests.native.sdk_smoke import verify_launcher

                    asyncio.run(verify_launcher(root, policy, rpc, password))
            finally:
                stop(proc)
    sys.stdout.write(
        f"PASS: {policy.ticker} isolated genesis, RPC, address allocation and unpaid invoice restart; "
        "fixture sync flag, no settlement tested\n"
    )


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in ("TRI", "MAZA") or sys.argv[2:] not in ([], ["--with-sdk"]):
        raise SystemExit("Specify TRI or MAZA, optionally followed by --with-sdk")
    run(TRI if sys.argv[1] == "TRI" else MAZA, with_sdk="--with-sdk" in sys.argv[2:])
