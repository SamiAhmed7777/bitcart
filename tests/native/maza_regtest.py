"""Prove the pinned MAZA node can fund/reorg a payment in a disposable regtest.

This is native RPC evidence only. The production receive adapter still rejects
regtest identity; this fixture never rewrites its settings or sync result.
"""

import json
import os
import re
import secrets
import subprocess
import sys
import time
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from daemons.tri_maza_node import LoopbackRPC, NodeError
from tests.native.smoke import require_isolation, stop

GENESIS = "57939ce0a96bf42965fee5956528a456d0edfb879b8bd699bcbb4786d27b979d"
HASH = re.compile(r"[0-9a-f]{64}")


def run() -> None:
    require_isolation()
    if os.geteuid() == 0:
        raise RuntimeError("Regtest fixture must run unprivileged")
    with TemporaryDirectory(prefix="bitcart-maza-regtest-") as tmp:
        root = Path(tmp)
        conf = root / "node.conf"
        password = secrets.token_hex(32)
        conf.write_text(f"rpcuser=fixture\nrpcpassword={password}\n")
        conf.chmod(0o600)
        port = 19352
        common = ["-regtest=1", f"-datadir={root}", f"-conf={conf}", f"-rpcport={port}"]
        rpc = LoopbackRPC(port, "fixture", password)

        def invoke(method: str, *args: str) -> str:
            return subprocess.check_output(["maza-cli", *common, method, *args], text=True, timeout=90).strip()

        def inspect_chain() -> dict[str, Any]:
            info = rpc("getblockchaininfo")
            if info["chain"] != "regtest" or rpc("getblockhash", 0) != GENESIS:
                raise RuntimeError("Refusing to fund anything except the pinned disposable MAZA regtest")
            assert invoke("getconnectioncount") == "0"
            return info

        with (root / "daemon.log").open("wb") as log:
            proc = subprocess.Popen(
                [
                    # Trace only our disposable child; the Docker job still
                    # drops every capability and uses the default seccomp profile.
                    "gdb",
                    "-nx",
                    "-batch",
                    "--return-child-result",
                    "-iex",
                    "set debuginfod enabled off",
                    "-ex",
                    "set disable-randomization off",
                    "-ex",
                    "set print frame-arguments none",
                    "-ex",
                    "run",
                    "-ex",
                    "thread apply all bt 10",
                    "--args",
                    "/usr/local/bin/mazad",
                    *common,
                    "-daemon=0",
                    "-printtoconsole=1",
                    "-server=1",
                    "-rpcbind=127.0.0.1",
                    "-listen=0",
                    "-upnp=0",
                    "-dnsseed=0",
                    "-discover=0",
                    "-listenonion=0",
                    "-connect=127.0.0.1:1",
                    "-addresstype=legacy",
                ],
                stdout=log,
                stderr=subprocess.STDOUT,
            )
            try:
                for _ in range(90):
                    if (exit_code := proc.poll()) is not None:
                        raise RuntimeError(f"MAZA regtest exited before startup (status {exit_code})")
                    try:
                        info = inspect_chain()
                        break
                    except NodeError:
                        time.sleep(1)
                else:
                    raise RuntimeError("MAZA regtest did not reach RPC readiness")
                assert info["blocks"] == 0
                miner = rpc("getnewaddress", "", "legacy")
                recipient = rpc("getnewaddress", "", "legacy")
                assert miner != recipient and rpc("validateaddress", recipient)["ismine"] is True
                assert len(json.loads(invoke("generatetoaddress", "101", miner))) == 101
                assert inspect_chain()["initialblockdownload"] is False
                txid = invoke("sendtoaddress", recipient, "0.25")
                assert HASH.fullmatch(txid)
                block_hash = json.loads(invoke("generatetoaddress", "1", miner))[0]
                block = rpc("getblock", block_hash, 2)
                tx = next(tx for tx in block["tx"] if tx["txid"] == txid)
                assert block["confirmations"] == 1
                assert sum(
                    Decimal(out["value"]) for out in tx["vout"] if recipient in out["scriptPubKey"].get("addresses", [])
                ) == Decimal("0.25")
                invoke("invalidateblock", block_hash)
                assert rpc("getblock", block_hash, 2)["confirmations"] == -1
                invoke("reconsiderblock", block_hash)
                assert rpc("getblock", block_hash, 2)["confirmations"] == 1
                assert inspect_chain()["blocks"] == 102
                sys.stdout.write("PASS: MAZA disposable regtest payment, active-chain invalidation and reconfirmation\n")
            except Exception:
                # Keep diagnostics useful even if the node exits before RPC starts.
                with (root / "daemon.log").open("rb") as output:
                    output.seek(max(0, output.seek(0, os.SEEK_END) - 12000))
                    sys.stderr.write(output.read(12000).decode(errors="replace").replace(password, "<redacted>"))
                raise
            finally:
                if proc.poll() is None:
                    try:
                        invoke("stop")
                        proc.wait(timeout=30)
                    except (OSError, subprocess.SubprocessError):
                        stop(proc)


if __name__ == "__main__":
    run()
