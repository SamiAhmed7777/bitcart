import asyncio
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from aiohttp import ClientSession, encode_basic_auth, web

from daemons.maza_receive import ledger
from daemons.maza_receive.ledger import NativeInvoices, _payment_script
from daemons.maza_receive.node import NativeError
from daemons.maza_receive.service import create_app
from tests.native.maza_lab import MazaLab

ADDRESS = "yMyhi9ZraMHfAeKMXvBZJ7Kt9ovbChQ6Nv"


class Chain:
    def __init__(self, root: Path):
        self.root = root
        self.blocks: list[dict[str, Any]] = []
        self.enabled = True

    def check(self) -> None:
        if not self.enabled:
            raise NativeError("unavailable")

    def new_address(self) -> str:
        return ADDRESS

    def block(self, number: int, amount: str | None = None) -> str:
        level = len(self.blocks) + 1
        txid = f"{number + 1000:064x}"
        tx = (
            []
            if amount is None
            else [
                {
                    "txid": txid,
                    "vin": [{"txid": "dummy"}],
                    "vout": [{"value": Decimal(amount), "n": 0, "scriptPubKey": {"hex": _payment_script(ADDRESS, 140)}}],
                }
            ]
        )
        self.blocks.append(
            {"hash": f"{number:064x}", "height": level, "previousblockhash": self.read("getblockhash", level - 1), "tx": tx}
        )
        return txid

    def read(self, method: str, *args: Any) -> Any:
        self.check()
        if method == "getblockcount":
            return len(self.blocks)
        if method == "getblockhash":
            return self.blocks[args[0] - 1]["hash"] if args[0] else "0" * 64
        if method == "getblock":
            return next(block for block in self.blocks if block["hash"] == args[0])
        if method == "validateaddress":
            return {"isvalid": True, "ismine": args[0] == ADDRESS}
        if method == "getbalance":
            return Decimal("1.234567")
        raise AssertionError(method)


def test_receipt_cache_restart_reorg_and_catchup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    chain = Chain(tmp_path)
    book = NativeInvoices(chain, "native:fixture", 140)
    inv = book.add("1")["request_id"]
    first = chain.block(1, "0.25")
    second = chain.block(2, "0.75")
    chain.block(3)
    monkeypatch.setattr(ledger, "_MAX_SCAN", 2)
    with pytest.raises(NativeError, match="catch-up"):
        book.get(inv)
    assert book.get(inv)["status"] == 3
    assert NativeInvoices(chain, "native:fixture", 140).get(inv)["tx_amounts"] == {first: "0.25000000", second: "0.75000000"}
    chain.blocks = chain.blocks[:1]
    chain.block(12)
    chain.block(13)
    after = book.get(inv)
    assert after["status"] == 0
    assert after["tx_hashes"] == [first]
    chain.enabled = False
    with pytest.raises(NativeError):
        book.get(inv)


def test_db_identity_and_allocation_anchor(tmp_path: Path) -> None:
    chain = Chain(tmp_path)
    chain.block(1)
    book = NativeInvoices(chain, "native:fixture", 140)
    inv = book.add("1")["request_id"]
    with pytest.raises(NativeError, match="database"):
        NativeInvoices(chain, "native:other", 140)
    chain.blocks.clear()
    chain.block(2)
    with pytest.raises(NativeError, match="anchor"):
        book.get(inv)


def test_receive_rpc_auth_spending_and_events(tmp_path: Path) -> None:
    async def exercise() -> None:
        chain = Chain(tmp_path)
        book = NativeInvoices(chain, "native:fixture", 140)
        password = "a" * 32
        app = create_app(book, "lab", password)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        ((_, port),) = runner.addresses
        url = f"http://127.0.0.1:{port}"
        headers = {"Authorization": encode_basic_auth("lab", password)}
        try:
            async with ClientSession() as session:
                async with session.get(url + "/spec") as result:
                    assert result.status == 401
                async with session.get(url + "/spec", headers=headers) as result:
                    assert (await result.json())["capabilities"] == {"lightning": False, "receive_only": True}

                async def rpc(method: str, params: dict[str, Any]) -> dict[str, Any]:
                    async with session.post(
                        url, headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
                    ) as response:
                        return await response.json()

                assert (await rpc("payto", {"xpub": "native:fixture"}))["error"]["code"] == -32601
                assert (await rpc("broadcast", {"xpub": "native:fixture"}))["error"]["code"] == -32601
                assert (await rpc("get_request", {"xpub": "native:other"}))["error"]["code"] == -32000
                created = (await rpc("add_request", {"xpub": "native:fixture", "amount": "1"}))["result"]
                assert created["amount_MAZA"] == "1.00000000"
                async with session.ws_connect(url + "/ws", headers=headers) as ws:
                    await ws.receive_json(timeout=5)
                    chain.block(1, "1")
                    chain.block(2)
                    paid = await ws.receive_json(timeout=5)
                    assert paid["updates"][0]["status"] == 3
                    chain.blocks.clear()
                    chain.block(3)
                    chain.block(4)
                    reorg = await ws.receive_json(timeout=5)
                    assert reorg["updates"][0]["sent_amount"] == "0.00000000"
        finally:
            await runner.cleanup()

    asyncio.run(exercise())


def test_fixture_remines_distinct_branch(monkeypatch: pytest.MonkeyPatch) -> None:
    # No executable, node, or network is used by this fixture-driver unit test.
    lab = MazaLab.__new__(MazaLab)
    lab.miner = "original-miner"
    lab.invalidated = set()
    active = ["genesis", "surviving", "old-payment", "old-confirmation"]
    monkeypatch.setattr(lab, "identity", lambda: None)
    monkeypatch.setattr(lab, "read", lambda *_: {"ismine": True})

    def invoke(method: str, *args: str) -> str:
        if method == "getblockcount":
            return str(len(active) - 1)
        if method == "getblockhash":
            return active[int(args[0])]
        if method == "invalidateblock":
            del active[active.index(args[0]) :]
            return ""
        if method == "getnewaddress":
            return "replacement-miner"
        if method == "generatetoaddress":
            assert args == ("2", "replacement-miner")
            blocks = ["replacement-payment", "replacement-confirmation"]
            active.extend(blocks)
            return json.dumps(blocks)
        raise AssertionError(method)

    monkeypatch.setattr(lab, "invoke", invoke)
    lab.fork(2)
    assert lab.invalidated == {"old-payment", "old-confirmation"}
    assert lab.miner == "replacement-miner"
    lab.mine(2)
    assert active == ["genesis", "surviving", "replacement-payment", "replacement-confirmation"]
