import asyncio
import base64
import json
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from aiohttp.test_utils import TestServer, make_mocked_request
from bitcart.coins.btc import BTC
from tri_maza_daemon import NativeReceiveDaemon, NodeError
from tri_maza_lab import build_daemon, main

from daemons.tri_maza_node import InvoiceReservations
from daemons.tri_maza_policy import MAZA, TRI, CoinPolicy
from daemons.tri_maza_protocol import PR_UNPAID, ReceiveProtocol
from tests.test_tri_maza_node import NativeFixture


class FakeProtocol:
    def __init__(self, ticker: str) -> None:
        self.policy = SimpleNamespace(ticker=ticker)
        self.wallet_alias = "native:fixture"
        self.calls: list[tuple[Decimal, str, int]] = []

    def add_request(
        self, amount: Decimal, memo: str, expiration: int, force: bool, *, wallet: str, request_id: str | None
    ) -> dict[str, str]:
        self.calls.append((amount, wallet, expiration))
        return {"request_id": "req-fixture", "amount": str(amount), "wallet": wallet}

    def get_request(self, request_id: str, *, wallet: str) -> dict[str, str]:
        if request_id == "req-outage":
            raise NodeError("Potentially sensitive fixture secret")
        if request_id == "req-fixture":
            return {"request_id": request_id}
        raise KeyError(request_id)

    def recommended_fee(self, target: int, *, wallet: str) -> None:
        return None

    def validateaddress(self, address: str, *, wallet: str) -> bool:
        return address == "fixture"


async def run(ticker: str) -> None:
    p = FakeProtocol(ticker)
    pwd = "p" * 32
    d = NativeReceiveDaemon(p, login="lab", password=pwd, port=5011)
    assert d.HOST == "127.0.0.1"
    auth = "Basic " + base64.b64encode(f"lab:{pwd}".encode()).decode()

    async def invoke(raw: str, authorized: bool = True) -> dict[str, Any]:
        headers = {"Authorization": auth} if authorized else {}
        req = make_mocked_request("POST", "/", headers=headers, app=d.app)

        async def read_json(*, loads: Callable[[str], Any] = json.loads) -> Any:
            return loads(raw)

        with patch.object(req, "json", new=read_json):
            result = await d.handle_request(req)
        return json.loads(result.text)

    def msg(name: str, params: list[object] | dict[str, object]) -> str:
        return json.dumps({"id": 9, "method": name, "params": params})

    assert (await invoke(msg("get_request", []), False))["error"]["code"] == -32600
    assert (await invoke(msg("get_request", {"xpub": "native:other"})))["error"]["code"] == -32000
    assert (await invoke(msg("add_request", {"xpub": "native:fixture", "wallet": "native:other"})))["error"]["code"] == -32602
    assert (await invoke(msg("sendtoaddress", [])))["error"]["code"] == -32601
    assert (await invoke(msg("get_request", {"xpub": "native:fixture", "request_id": "req-missing"})))["error"][
        "code"
    ] == -32003
    err = (await invoke(msg("get_request", {"xpub": "native:fixture", "request_id": "req-outage"})))["error"]
    assert err == {"code": -32603, "message": "Native evidence unavailable"}, err
    assert (await invoke(msg("validatekey", ["native:fixture"])))["result"] is True
    assert (await invoke(msg("validatekey", ["not_the_alias"])))["result"] is False
    assert (await invoke(msg("recommended_fee", [1, {"xpub": "native:fixture"}])))["result"] is None
    assert not p.calls
    amount = "0.000001" if ticker == "tri" else "0.00000001"
    raw = f'{{"method":"add_request","id":9,"params":{{"amount":{amount},"xpub":"native:fixture","expiry":900}}}}'
    result = await invoke(raw)
    assert Decimal(result["result"]["amount"]) == Decimal(amount), result
    assert p.calls == [(Decimal(amount), "native:fixture", 900)]
    assert (await invoke(msg("get_request", {"xpub": {"xpub": "native:fixture"}, "request_id": "req-fixture"})))["result"][
        "request_id"
    ] == "req-fixture"
    assert (await invoke(msg("validateaddress", ["fixture"])))["result"] is True


class TRIClient(BTC):
    coin_name = "TRI"


class MAZAClient(BTC):
    coin_name = "MAZA"


async def sdk_round_trip(policy: CoinPolicy, client_class: type[BTC]) -> None:
    # Real SDK and authenticated HTTP; daemon responses are deterministic fixtures.
    with TemporaryDirectory() as directory:
        node = NativeFixture(policy)
        node.blocks[1]["tx"] = [node.tx(21, "1", coinbase=True)]
        node.blocks[2]["tx"] = [node.tx(22, "1", coinbase=True)]
        protocol = ReceiveProtocol(InvoiceReservations(Path(directory) / "requests.db", policy, node), "native:fixture", 2)
        password = "p" * 32
        daemon = NativeReceiveDaemon(protocol, login="lab", password=password, port=5011)
        async with TestServer(daemon.app, host="127.0.0.1") as server:
            client = client_class(str(server.make_url("/")), "lab", password, "native:fixture")
            try:
                one_atom = Decimal(policy.format_amount(1))
                invoice = await client.add_request(one_atom, "SDK fixture", expire=0)
                assert invoice[f"amount_{policy.ticker}"] == one_atom
                assert invoice["expiration"] == 0 and invoice["status"] == PR_UNPAID
                assert invoice["URI"] == policy.payment_uri(invoice["address"], 1)
                assert await client.get_request(invoice["request_id"]) == invoice
                assert node.calls == 1
            finally:
                await client.server.close()


def test_entrypoint() -> None:
    for policy in (TRI, MAZA):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "lab.json"
            node = NativeFixture(policy)
            # The configured launcher accepts only genesis, not a funded chain.
            node.headers = 0

            def rpc(method: str, *args: Any, node: NativeFixture = node) -> Any:
                if method == "getblockchaininfo":
                    return {"chain": node.chain, "blocks": 0}
                return node(method, *args)

            settings = {
                "coin": policy.ticker,
                "rpc_port": 19342,
                "rpc_user": "native",
                "rpc_password": "n" * 32,
                "listen_port": 5011,
                "login": "lab",
                "password": "p" * 32,
                "wallet": "native:fixture",
                "confirmations": 2,
            }
            path.write_text(json.dumps(settings), encoding="utf-8")
            path.chmod(0o600)
            with patch("tri_maza_lab.LoopbackRPC", return_value=rpc) as transport:
                daemon = build_daemon(path)
                assert daemon.HOST == "127.0.0.1" and daemon.PORT == 5011
                assert daemon.protocol.policy == policy
                assert (path.parent / f"{policy.ticker.lower()}-requests.sqlite").is_file()
                transport.assert_called_once_with(19342, "native", "n" * 32, timeout=5)
                node.chain = "test"
                try:
                    build_daemon(path)
                except NodeError:
                    pass
                else:
                    raise AssertionError("wrong genesis network was allowed")
                path.chmod(0o644)
                try:
                    build_daemon(path)
                except ValueError:
                    pass
                else:
                    raise AssertionError("public lab credentials were allowed")

    with (
        patch("sys.argv", ["tri_maza_lab", "--config", "/no-such-secret"]),
        patch("tri_maza_lab.if_nameindex", return_value=[(1, "lo"), (2, "eth0")]),
        patch("tri_maza_lab.build_daemon") as launcher,
    ):
        try:
            main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("non-isolated lab startup was allowed")
        launcher.assert_not_called()


if __name__ == "__main__":
    test_entrypoint()
    for coin in ("tri", "maza"):
        asyncio.run(run(coin))
    asyncio.run(sdk_round_trip(TRI, TRIClient))
    asyncio.run(sdk_round_trip(MAZA, MAZAClient))
