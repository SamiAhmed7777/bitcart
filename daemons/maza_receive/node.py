"""Allowlisted Maza Core RPC; mainnet and network-none fixture are distinct."""

import base64
import json
import secrets
import socket
import time
from decimal import Decimal
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from typing import Any, NoReturn

# From pinned Maza Core src/chainparams.cpp (03e8f72746757b603d9855d3130cbffcd5100430).
MAIN_GENESIS = "00000c7c73d8ce604178dae13f0fc6ec0be3275614366d44b1b4b5c6e238c60c"
REGTEST_GENESIS = "57939ce0a96bf42965fee5956528a456d0edfb879b8bd699bcbb4786d27b979d"
_METHODS = frozenset(
    {
        "getblockchaininfo",
        "getconnectioncount",
        "getblockcount",
        "getblockhash",
        "getblock",
        "getbalance",
        "validateaddress",
        "getnewaddress",
    }
)


class NativeError(RuntimeError):
    """Unavailable or inconsistent native evidence."""


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value
    return result


def _invalid_constant(_value: str) -> NoReturn:
    raise ValueError("Nonfinite JSON number")


class NativeNode:
    def __init__(self, root: Path, network: str, port: int, login: str, password: str):
        if network not in ("mainnet", "regtest") or type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("Explicit supported network and native RPC port required")
        if not login or ":" in login or len(password) < 32:
            raise ValueError("Explicit native RPC credentials required")
        self.root, self.network, self.port = root, network, port
        self.prefix = 50 if network == "mainnet" else 140
        self.auth = "Basic " + base64.b64encode(f"{login}:{password}".encode()).decode()

    def _rpc(self, method: str, *params: object) -> Any:
        if method not in _METHODS:
            raise NativeError("Unsupported native RPC")
        if self.network == "regtest" and {name for _, name in socket.if_nameindex()} != {"lo"}:
            raise NativeError("MAZA regtest requires a loopback-only namespace")
        request_id = secrets.token_hex(16)
        body = json.dumps({"jsonrpc": "1.0", "id": request_id, "method": method, "params": params}, allow_nan=False)
        connection = HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            connection.request("POST", "/", body, {"Authorization": self.auth, "Content-Type": "application/json"})
            response = connection.getresponse()
            data = response.read(32 * 1024 * 1024 + 1)
            if response.status != 200 or len(data) > 32 * 1024 * 1024:
                raise NativeError("Native RPC unavailable")
            reply = json.loads(data, parse_float=Decimal, parse_constant=_invalid_constant, object_pairs_hook=_unique_object)
            if (
                not isinstance(reply, dict)
                or reply.get("id") != request_id
                or "error" not in reply
                or reply["error"] is not None
                or "result" not in reply
            ):
                raise NativeError("Invalid native RPC response")
            return reply["result"]
        except (OSError, ValueError, HTTPException):
            raise NativeError("Native RPC transport or decode failed") from None
        finally:
            connection.close()

    def check(self) -> None:
        chain = self._rpc("getblockchaininfo")
        connections = self._rpc("getconnectioncount")
        regtest = self.network == "regtest"
        if (
            not isinstance(chain, dict)
            or chain.get("chain") != ("regtest" if regtest else "main")
            or self._rpc("getblockhash", 0) != (REGTEST_GENESIS if regtest else MAIN_GENESIS)
            or type(connections) is not int
            or (connections != 0 if regtest else connections < 1)
            or type(chain.get("blocks")) is not int
            or chain["blocks"] < 0
            or type(chain.get("headers")) is not int
            or (chain["headers"] < chain["blocks"] if regtest else chain["headers"] != chain["blocks"])
            or chain.get("initialblockdownload") is not False
        ):
            raise NativeError("Wrong, disconnected, or unsynchronized MAZA chain")
        tip = self._rpc("getblockhash", chain["blocks"])
        if tip != chain.get("bestblockhash"):
            raise NativeError("Inconsistent chain tip")
        if not regtest:
            block = self._rpc("getblock", tip)
            if not isinstance(block, dict) or type(block.get("time")) is not int or abs(time.time() - block["time"]) > 7200:
                raise NativeError("Stale or implausible MAZA mainnet tip")

    def read(self, method: str, *params: object) -> Any:
        if method == "getnewaddress":
            raise NativeError("Use checked allocation")
        return self._rpc(method, *params)

    def new_address(self) -> str:
        self.check()
        address = self._rpc("getnewaddress", "", "legacy")
        if not isinstance(address, str):
            raise NativeError("Malformed native address")
        return address
