"""Authenticated, allowlisted Classic RPC. This service never mines or spends."""

import base64
import json
import secrets
import socket
import time
from decimal import Decimal
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from typing import Any

GENESIS = "7e7a6e4dd5fe895106fca912dfbacaeaf2a89e76c6a588df8ff96e0e18b96021"
_METHODS = frozenset(
    {
        "getinfo",
        "testnetstatus",
        "getblockchaininfo",
        "getpeerinfo",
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


class NativeNode:
    def __init__(self, root: Path, network: str, port: int, login: str, password: str):
        if network not in ("mainnet", "isolated") or not 1 <= port <= 65535:
            raise ValueError("Explicit supported network and native RPC port required")
        if not login or ":" in login or len(password) < 32:
            raise ValueError("Explicit native RPC credentials required")
        self.root, self.network, self.port = root, network, port
        self.prefix = 65 if network == "mainnet" else 111
        self.auth = "Basic " + base64.b64encode(f"{login}:{password}".encode()).decode()

    def _rpc(self, method: str, *params: object) -> Any:
        if method not in _METHODS:
            raise NativeError("Unsupported native RPC")
        if self.network == "isolated" and {
            name for _, name in socket.if_nameindex()
        } != {"lo"}:
            raise NativeError("Isolated network must have loopback only")
        request_id = secrets.token_hex(16)
        body = json.dumps(
            {"jsonrpc": "1.0", "id": request_id, "method": method, "params": params},
            allow_nan=False,
        )
        connection = HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            connection.request(
                "POST",
                "/",
                body,
                {"Authorization": self.auth, "Content-Type": "application/json"},
            )
            response = connection.getresponse()
            data = response.read(32 * 1024 * 1024 + 1)
            if response.status != 200 or len(data) > 32 * 1024 * 1024:
                raise NativeError("Native RPC unavailable")
            reply = json.loads(data, parse_float=Decimal)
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
        info = self._rpc("getinfo")
        if not isinstance(info, dict) or self._rpc("getblockhash", 0) != GENESIS:
            raise NativeError("Wrong native chain")
        if self.network == "isolated":
            status = self._rpc("testnetstatus")
            if (
                info.get("testnet") is not True
                or type(info.get("connections")) is not int
                or info["connections"] != 0
                or not isinstance(status, dict)
                or status.get("isolated") is not True
                or status.get("testnet") is not True
            ):
                raise NativeError("Not a disposable isolated TRI chain")
            return
        chain = self._rpc("getblockchaininfo")
        if (
            info.get("testnet") is not False
            or type(info.get("connections")) is not int
            or info["connections"] < 1
        ):
            raise NativeError("Mainnet requires a connected node")
        if (
            not isinstance(chain, dict)
            or chain.get("chain") != "main"
            or type(chain.get("blocks")) is not int
            or chain["blocks"] < 0
            or type(chain.get("headers")) is not int
            or chain["headers"] != chain["blocks"]
            or chain.get("initialblockdownload") is not False
            or chain.get("forcestaking") is not False
        ):
            raise NativeError("Mainnet node not synchronized")
        # Classic reports active block height as "headers", not a separate
        # header chain. Check fresh peer observations as additional evidence.
        peers = self._rpc("getpeerinfo")
        now = time.time()
        if not isinstance(peers, list):
            raise NativeError("Malformed peer evidence")
        heights = [
            peer["startingheight"]
            for peer in peers
            if isinstance(peer, dict)
            and peer.get("inbound") is False
            and type(peer.get("startingheight")) is int
            and peer["startingheight"] >= 0
            and type(peer.get("version")) is int
            and peer["version"] > 0
            and type(peer.get("lastrecv")) is int
            and 0 <= now - peer["lastrecv"] <= 600
        ]
        if not heights or max(heights) > chain["blocks"] + 5:
            raise NativeError(
                "Missing fresh outbound peers or active chain behind peer"
            )
        tip = self._rpc("getblockhash", chain["blocks"])
        if tip != chain.get("bestblockhash"):
            raise NativeError("Inconsistent chain tip")
        block = self._rpc("getblock", tip)
        if (
            not isinstance(block, dict)
            or type(block.get("time")) is not int
            or abs(time.time() - block["time"]) > 7200
        ):
            raise NativeError("Stale or implausible mainnet tip")

    def read(self, method: str, *params: object) -> Any:
        if method == "getnewaddress":
            raise NativeError("Use checked allocation")
        return self._rpc(method, *params)

    def new_address(self) -> str:
        self.check()
        address = self._rpc("getnewaddress")
        if not isinstance(address, str):
            raise NativeError("Malformed native address")
        return address
