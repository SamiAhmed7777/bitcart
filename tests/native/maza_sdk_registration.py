import asyncio
from collections.abc import Callable
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

from bitcart import BTC, COINS, MAZA, APIManager  # type: ignore[attr-defined]
from fastapi import HTTPException

from api.ext.moneyformat import currency_table
from api.services.coins import CoinService
from api.services.plugin_registry import PluginRegistry
from api.settings import Settings


async def main() -> None:
    assert COINS["MAZA"] is MAZA and COINS["BTC"] is BTC
    assert currency_table.get_divisibility("MAZA") == 8
    assert type(APIManager({"MAZA": ["native:fixture"]}).wallets["MAZA"]["native:fixture"]) is MAZA
    values = {"MAZA_HOST": "127.0.0.1", "MAZA_PORT": 19353, "MAZA_LOGIN": "lab", "MAZA_PASSWORD": "fixture"}

    def config(key: str, default: object = None, cast: Callable[[object], object] = lambda value: value) -> object:
        return cast(values.get(key, default))

    settings = SimpleNamespace(ENABLED_CRYPTOS=["btc", "maza"], config=config)
    filters = SimpleNamespace(apply_filters=AsyncMock(side_effect=lambda _name, obj, *args: obj))
    service = CoinService(cast(Settings, settings), cast(PluginRegistry, filters))
    assert service.get_coin_list() == ["btc", "maza"]
    assert type(service.manager.wallets["MAZA"][""]) is MAZA
    assert type(await service.get_coin("BTC")) is BTC
    scoped = await service.get_coin("MAZA", {"xpub": "native:fixture"})
    # CoinService intentionally passes a wallet descriptor; the SDK annotation is narrower.
    assert type(scoped) is MAZA and cast(object, scoped.xpub) == {"xpub": "native:fixture"}
    assert scoped.rpc_url == "http://127.0.0.1:19353" and scoped.amount_field == "amount_MAZA"
    values.clear()
    default_settings = SimpleNamespace(ENABLED_CRYPTOS=["maza", "xmr"], config=config)
    default_service = CoinService(cast(Settings, default_settings), cast(PluginRegistry, filters))
    assert (await default_service.get_coin("MAZA")).rpc_url == "http://localhost:5013"
    assert (await default_service.get_coin("XMR")).rpc_url == "http://localhost:5011"
    try:
        await service.get_coin("tri")
    except HTTPException as exc:
        assert exc.status_code == 422
    else:
        raise AssertionError("TRI unexpectedly supported")


if __name__ == "__main__":
    asyncio.run(main())
