"""Real Bitcart SDK and process-launched receive adapter against an isolated native node."""

import asyncio
import json
import os
import secrets
import sys
from decimal import Decimal
from pathlib import Path

from aiohttp import ClientError
from bitcart.coins.btc import BTC
from bitcart.errors import UnknownError

from daemons.tri_maza_node import LoopbackRPC
from daemons.tri_maza_policy import TRI, CoinPolicy
from daemons.tri_maza_protocol import PR_UNPAID


class TRIClient(BTC):
    coin_name = "TRI"


class MAZAClient(BTC):
    coin_name = "MAZA"


async def verify_launcher(root: Path, policy: CoinPolicy, rpc: LoopbackRPC, rpc_password: str) -> None:
    if {entry.name for entry in Path("/sys/class/net").iterdir()} != {"lo"} or os.geteuid() == 0:
        raise RuntimeError("SDK smoke requires the unprivileged loopback-only native lab")
    directory = root / "sdk-daemon"
    directory.mkdir(mode=0o700)
    password = secrets.token_hex(32)
    alias = "native:smoke"
    port = 19343
    config = directory / "lab.json"
    config.write_text(
        json.dumps(
            {
                "coin": policy.ticker,
                "rpc_port": rpc.port,
                "rpc_user": "fixture",
                "rpc_password": rpc_password,
                "listen_port": port,
                "login": "lab",
                "password": password,
                "wallet": alias,
                "confirmations": 2,
            }
        ),
        encoding="utf-8",
    )
    config.chmod(0o600)
    base_path = Path(__file__).resolve().parents[2]
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join((str(base_path / "daemons"), os.environ.get("PYTHONPATH", str(base_path)))),
    }
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "daemons.tri_maza_lab",
        "--config",
        str(config),
        cwd=base_path,
        env=env,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    client_class = TRIClient if policy == TRI else MAZAClient
    client = client_class(f"http://127.0.0.1:{port}/", "lab", password, alias)
    try:
        for _ in range(80):
            if proc.returncode is not None:
                raise RuntimeError(f"Bitcart lab launcher exited before readiness: {proc.returncode}")
            try:
                spec = await asyncio.wait_for(client.server.fetch_spec(), timeout=1)
                if spec.get("version") == "0.1.0":
                    break
            except (ClientError, TimeoutError):
                pass
            await asyncio.sleep(0.25)
        else:
            raise RuntimeError("Bitcart lab launcher did not become ready")

        assert await asyncio.wait_for(client.server.validatekey(alias), timeout=5) is True
        assert await asyncio.wait_for(client.server.validatekey("native:another"), timeout=5) is False
        one_atom = Decimal(policy.format_amount(1))
        # This path does NOT alter sync reports; a stock native IBD must refuse a request.
        info = rpc("getblockchaininfo")
        create = client.add_request(one_atom, "Native SDK smoke", expire=0)
        if info.get("initialblockdownload", False if policy == TRI else None) is not False:
            try:
                await asyncio.wait_for(create, timeout=10)
            except UnknownError as exc:
                assert "Native evidence unavailable" in str(exc)
            else:
                raise AssertionError("SDK created an invoice on an unsynchronized node")
            sys.stdout.write(
                f"PASS: {policy.ticker} SDK reached the real lab daemon; native synchronization guard refused checkout\n"
            )
        else:
            invoice = await asyncio.wait_for(create, timeout=10)
            assert invoice[f"amount_{policy.ticker}"] == one_atom
            assert invoice["status"] == PR_UNPAID and invoice["expiration"] == 0
            assert invoice["URI"] == policy.payment_uri(invoice["address"], 1)
            assert rpc("validateaddress", invoice["address"])["ismine"] is True
            assert await asyncio.wait_for(client.get_request(invoice["request_id"]), timeout=10) == invoice
            sys.stdout.write(f"PASS: {policy.ticker} real SDK and launcher round-tripped an unpaid native-owned invoice\n")
    finally:
        try:
            await client.server.close()
        finally:
            if proc.returncode is None:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=8)
                except TimeoutError:
                    proc.kill()
                    await proc.wait()
                    raise RuntimeError("Bitcart lab launcher did not shut down cleanly") from None
