import asyncio
import base64
import json
from collections.abc import Callable
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from aiohttp.test_utils import make_mocked_request
from tri_maza_daemon import NativeReceiveDaemon, NodeError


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


if __name__ == "__main__":
    for coin in ("tri", "maza"):
        asyncio.run(run(coin))
