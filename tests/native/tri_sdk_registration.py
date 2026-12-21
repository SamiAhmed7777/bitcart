import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from bitcart import BTC, COINS, TRI, APIManager  # type: ignore[attr-defined]
from fastapi import HTTPException

from api.services.coins import CoinService


async def main() -> None:
    assert COINS["TRI"] is TRI and COINS["BTC"] is BTC
    assert type(APIManager({"TRI": ["native:fixture"]}).wallets["TRI"]["native:fixture"]) is TRI
    values = {"TRI_HOST": "127.0.0.1", "TRI_PORT": 19343, "TRI_LOGIN": "lab", "TRI_PASSWORD": "fixture"}

    def config(key, default=None, cast=lambda value: value):
        return cast(values.get(key, default))

    settings = SimpleNamespace(ENABLED_CRYPTOS=["btc", "tri"], config=config)
    filters = SimpleNamespace(apply_filters=AsyncMock(side_effect=lambda _name, obj, *args: obj))
    service = CoinService(settings, filters)
    assert service.get_coin_list() == ["btc", "tri"]
    assert type(service.manager.wallets["TRI"][""]) is TRI
    assert type(await service.get_coin("BTC")) is BTC
    scoped = await service.get_coin("TRI", {"xpub": "native:fixture"})
    assert type(scoped) is TRI and scoped.xpub == {"xpub": "native:fixture"}
    assert scoped.rpc_url == "http://127.0.0.1:19343" and scoped.amount_field == "amount_TRI"
    try:
        await service.get_coin("maza")
    except HTTPException as exc:
        assert exc.status_code == 422
    else:
        raise AssertionError("MAZA unexpectedly supported")


if __name__ == "__main__":
    asyncio.run(main())
