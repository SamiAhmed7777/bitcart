"""Authenticated Bitcart-compatible MAZA receive-only HTTP and event service."""

import asyncio
import hmac
import json
import sqlite3
from collections.abc import Awaitable, Callable
from contextlib import closing, suppress
from decimal import Decimal
from ipaddress import IPv4Network, ip_address
from typing import Any

from aiohttp import encode_basic_auth, web

from .ledger import NativeInvoices
from .node import NativeError

WS_READY = web.AppKey("maza_rpc_ws_ready", asyncio.Event)
_WS_CLIENTS = web.AppKey("maza_rpc_clients", set[web.WebSocketResponse])
_LEDGER = web.AppKey("maza_ledger", NativeInvoices)
_AUTH = web.AppKey("maza_auth", bytes)
_NETWORK = web.AppKey("maza_network", IPv4Network)


class WalletUnavailable(RuntimeError):
    pass


class ProcedureUnavailable(RuntimeError):
    pass


@web.middleware
async def guard(request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]) -> web.StreamResponse:
    provided = request.headers.get("Authorization", "")
    if (
        request.remote is None
        or ip_address(request.remote) not in request.app[_NETWORK]
        or not hmac.compare_digest(provided.encode(), request.app[_AUTH])
    ):
        raise web.HTTPUnauthorized()
    return await handler(request)


def parse(body: dict[str, Any]) -> tuple[object, object, list[Any], dict[str, Any]]:
    method = body.get("method")
    params = body.get("params", [])
    args: list[Any]
    if isinstance(params, dict):
        args, kwargs = [], params.copy()
    elif isinstance(params, list):
        args, kwargs = (params[:-1], params[-1].copy()) if params and isinstance(params[-1], dict) else (params, {})
    else:
        raise ValueError
    selector = kwargs.pop("xpub", None)
    if isinstance(selector, dict):
        if set(selector) - {"xpub", "contract"} or selector.get("contract") not in (None, ""):
            raise ValueError
        selector = selector.get("xpub")
    return method, selector, args, kwargs


def recommended_fee(args: list[Any], kwargs: dict[str, Any]) -> None:
    if len(args) != 1 or kwargs:
        raise ValueError
    return


def native_balance(invoices: NativeInvoices, args: list[Any], kwargs: dict[str, Any]) -> dict[str, str]:
    if args or kwargs:
        raise ValueError
    invoices.chain.check()
    balance = invoices.chain.read("getbalance")
    if isinstance(balance, bool) or not isinstance(balance, str | int | Decimal):
        raise NativeError("Malformed native balance")
    confirmed = Decimal(balance)
    if not confirmed.is_finite() or confirmed < 0 or confirmed > 2_400_000_000:
        raise NativeError("Native balance outside the money range")
    return {"confirmed": str(confirmed), "unconfirmed": "0", "unmatured": "0"}


async def invoke(body: dict[str, Any], invoices: NativeInvoices) -> Any:
    method, selector, args, kwargs = parse(body)
    if selector not in (None, invoices.alias):
        raise WalletUnavailable
    if method == "validatekey" and len(args) == 1 and not kwargs:
        return isinstance(args[0], str) and args[0] == invoices.alias
    if method not in ("add_request", "get_request", "getbalance", "recommended_fee"):
        raise ProcedureUnavailable
    if method == "recommended_fee":
        return recommended_fee(args, kwargs)
    if selector != invoices.alias:
        raise WalletUnavailable
    if method == "getbalance":
        return await asyncio.to_thread(native_balance, invoices, args, kwargs)
    if method == "get_request" and len(args) == 1 and not kwargs:
        return await asyncio.to_thread(invoices.get, args[0])
    if method == "add_request" and not args and set(kwargs) <= {"amount", "expiry", "memo", "force"}:
        memo = kwargs.get("memo", "")
        force = kwargs.get("force", False)
        if not isinstance(memo, str) or len(memo) > 512 or type(force) is not bool:
            raise ValueError
        return await asyncio.to_thread(invoices.add, kwargs.get("amount"), kwargs.get("expiry"))
    raise ValueError


async def rpc(request: web.Request) -> web.Response:
    req_id = None

    def response(result: Any = None, error: tuple[int, str] | None = None) -> web.Response:
        payload = {"result": result} if error is None else {"error": {"code": error[0], "message": error[1]}}
        return web.json_response({"jsonrpc": "2.0", "id": req_id, **payload})

    try:
        body = await request.json(loads=lambda data: json.loads(data, parse_float=Decimal))
        if not isinstance(body, dict):
            raise ValueError
        value = body.get("id")
        if value is not None and type(value) not in (str, int):
            raise ValueError
        req_id = value
        return response(await invoke(body, request.app[_LEDGER]))
    except WalletUnavailable:
        return response(error=(-32000, "Wallet not loaded"))
    except ProcedureUnavailable:
        return response(error=(-32601, "Procedure not found"))
    except KeyError:
        return response(error=(-32003, "Request not found"))
    except (ValueError, TypeError):
        return response(error=(-32602, "Invalid parameters"))
    except (NativeError, OSError, sqlite3.Error):
        return response(error=(-32603, "Native evidence unavailable"))


async def spec(request: web.Request) -> web.Response:
    try:
        await asyncio.to_thread(request.app[_LEDGER].chain.check)
    except (NativeError, OSError):
        raise web.HTTPServiceUnavailable() from None
    return web.json_response(
        {
            "version": "0.1.0",
            "capabilities": {"lightning": False, "receive_only": True},
            "exceptions": {
                "-32000": {"exc_name": "WalletNotLoadedError", "docstring": "Wallet not loaded"},
                "-32003": {"exc_name": "RequestNotFoundError", "docstring": "Request not found"},
            },
        }
    )


def snapshot(invoices: NativeInvoices) -> list[str]:
    invoices.chain.check()
    with closing(sqlite3.connect(invoices.path)) as db:
        return [row[0] for row in db.execute("SELECT id FROM invoices ORDER BY id")]


async def websocket(request: web.Request) -> web.WebSocketResponse:
    ws = web.WebSocketResponse(heartbeat=10, max_msg_size=4096)
    await ws.prepare(request)
    invoices = request.app[_LEDGER]
    peers = request.app[_WS_CLIENTS]
    peers.add(ws)
    request.app[WS_READY].set()
    previous: dict[str, tuple[object, ...]] = {}
    try:
        while not ws.closed:
            with suppress(TimeoutError):
                await ws.receive(timeout=0.25)
            if ws.closed:
                break
            try:
                current = await asyncio.to_thread(snapshot, invoices)
            except (NativeError, OSError, sqlite3.Error):
                continue  # Do not convert unavailable evidence to a zero-payment event.
            for key in current:
                try:
                    item = await asyncio.to_thread(invoices.get, key)
                except (NativeError, OSError, sqlite3.Error):
                    continue  # An unavailable invoice must not hide other events.
                if ws.closed:
                    break
                evidence = (item["status"], item["sent_amount"], item["confirmations"], tuple(item["tx_amounts"].items()))
                if previous.get(key) == evidence:
                    continue
                previous[key] = evidence
                await ws.send_json(
                    {
                        "currency": "MAZA",
                        "wallet": invoices.alias,
                        "updates": [
                            {
                                "event": "new_payment",
                                "address": key,
                                "status": item["status"],
                                "status_str": {0: "Pending", 1: "Expired", 3: "Paid", 7: "Unconfirmed"}[item["status"]],
                                "tx_hashes": item["tx_hashes"],
                                "tx_amounts": item["tx_amounts"],
                                "sent_amount": item["sent_amount"],
                            }
                        ],
                    }
                )
    finally:
        peers.discard(ws)
        if not peers:
            request.app[WS_READY].clear()
        await ws.close()
    return ws


def create_app(invoices: NativeInvoices, login: str, password: str, network: str = "127.0.0.0/8") -> web.Application:
    invoices.chain.check()
    if not login.isascii() or not login.isalnum() or len(password) < 32 or not password.isascii() or not password.isalnum():
        raise ValueError("Explicit dedicated RPC credentials required")
    app = web.Application(middlewares=[guard], client_max_size=32 * 1024)
    allowed = IPv4Network(network)
    if not any(
        allowed.subnet_of(IPv4Network(prefix)) for prefix in ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
    ):
        raise ValueError("MAZA RPC requires a loopback or private subnet")
    app[_NETWORK] = allowed
    app[_AUTH] = encode_basic_auth(login, password).encode()
    app[_LEDGER] = invoices
    app[_WS_CLIENTS] = set()
    app[WS_READY] = asyncio.Event()
    app.router.add_post("/", rpc)
    app.router.add_get("/spec", spec)
    app.router.add_get("/ws", websocket)
    return app
