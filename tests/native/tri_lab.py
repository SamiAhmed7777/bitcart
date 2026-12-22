"""Disposable TRI testnet chain controller for Bitcart functional tests.

This module is not installable as a Bitcart daemon. It never connects to an
existing node or wallet and never runs in the host network namespace.
"""

import base64
import contextlib
import json
import os
import re
import secrets
import socket
import subprocess
import time
from decimal import Decimal
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from tempfile import TemporaryDirectory
from types import TracebackType
from typing import Any

_HASH = re.compile(r"[0-9a-f]{64}")
_ADDRESS = re.compile(r"[mn][1-9A-HJ-NP-Za-km-z]{25,34}")
_GENESIS = "7e7a6e4dd5fe895106fca912dfbacaeaf2a89e76c6a588df8ff96e0e18b96021"
_FIXTURE_AMOUNTS = {Decimal("0.25"): 0.25, Decimal("0.75"): 0.75, Decimal("1.0"): 1.0}
_MAX_RPC_BYTES = 4 * 1024 * 1024
_FLAGS = (
    "-daemon=0",
    "-server=1",
    "-rpcbind=127.0.0.1",
    "-testnet=1",
    "-isolatedtestnet=1",
    "-listen=0",
    "-snapshot=0",
    "-staking=0",
    "-addressindex=1",
    "-nosmsg=1",
    "-rest=0",
    "-printtoconsole=1",
)
_READ_METHODS = frozenset(
    ("getinfo", "testnetstatus", "getblockcount", "getblockhash", "getblock", "getbalance", "validateaddress")
)


class LabError(RuntimeError):
    pass


def require_isolated_namespace() -> None:
    if os.geteuid() == 0 or {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise LabError("TRI functional tests require a nonroot, loopback-only network namespace")


def require_disposable_chain(info: object, status: object, genesis: object) -> None:
    if (
        not isinstance(info, dict)
        or info.get("testnet") is not True
        or type(info.get("connections")) is not int
        or info["connections"] != 0
        or not isinstance(status, dict)
        or status.get("isolated") is not True
        or status.get("testnet") is not True
        or genesis != _GENESIS
    ):
        raise LabError("Expected the pinned TRI isolated testnet with zero peers")


def _hash(value: object) -> str:
    if not isinstance(value, str) or not _HASH.fullmatch(value):
        raise LabError("Invalid native fixture hash")
    return value


class TriLab:
    def __init__(self, executable: Path) -> None:
        require_isolated_namespace()
        if not executable.is_absolute() or not executable.is_file():
            raise LabError("Set TRI_LAB_DAEMON to the pinned isolated-testnet executable")
        self.binary = executable.resolve()
        self._dir = TemporaryDirectory(prefix="bitcart-tri-isolated-")
        self.root = Path(self._dir.name)
        self.conf = self.root / "triangles.conf"
        self.password = secrets.token_hex(32)
        self.conf.write_text(f"rpcuser=lab\nrpcpassword={self.password}\n", encoding="utf-8")
        self.conf.chmod(0o600)
        sentinel = self.root / ".tri-isolated-testnet"
        sentinel.write_text("TRI_ISOLATED_TESTNET_V1\n", encoding="ascii")
        sentinel.chmod(0o600)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.process: subprocess.Popen[bytes] | None = None
        self.output_path = self.root / "trianglesd-output.log"
        self._output: Any = None

    def __enter__(self) -> "TriLab":
        try:
            self.start()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, _kind: type[BaseException] | None, _error: BaseException | None, _tb: TracebackType | None) -> None:
        self.close()

    def _rpc(self, method: str, *params: object) -> Any:
        require_isolated_namespace()
        request_id = secrets.token_hex(16)
        body = json.dumps({"jsonrpc": "1.0", "id": request_id, "method": method, "params": params})
        connection = HTTPConnection("127.0.0.1", self.port, timeout=35)
        auth = base64.b64encode(f"lab:{self.password}".encode()).decode()
        try:
            connection.request("POST", "/", body, {"Authorization": "Basic " + auth, "Content-Type": "application/json"})
            response = connection.getresponse()
            data = response.read(_MAX_RPC_BYTES + 1)
            if len(data) > _MAX_RPC_BYTES:
                raise LabError("Oversized TRI fixture response")
            reply = json.loads(data, parse_float=Decimal)
            if (
                response.status != 200
                or not isinstance(reply, dict)
                or reply.get("id") != request_id
                or "error" not in reply
                or reply["error"] is not None
                or "result" not in reply
            ):
                raise LabError(f"TRI fixture RPC failed: {method} (HTTP {response.status})")
            return reply["result"]
        except (OSError, ValueError, HTTPException):
            raise LabError(f"TRI fixture RPC transport failed: {method}") from None
        finally:
            connection.close()

    def check(self) -> None:
        require_disposable_chain(self._rpc("getinfo"), self._rpc("testnetstatus"), self._rpc("getblockhash", 0))

    def read(self, method: str, *params: object) -> Any:
        if method not in _READ_METHODS:
            raise LabError("Not a read-only TRI fixture method")
        return self._rpc(method, *params)

    def start(self) -> None:
        require_isolated_namespace()
        if self.process is not None:
            raise LabError("TRI fixture is already running")
        self._output = self.output_path.open("ab", buffering=0)
        self.process = subprocess.Popen(
            [
                str(self.binary),
                f"-datadir={self.root}",
                f"-rpcport={self.port}",
                "-rpcuser=lab",
                f"-rpcpassword={self.password}",
                *_FLAGS,
            ],
            stdin=subprocess.DEVNULL,
            stdout=self._output,
            stderr=subprocess.STDOUT,
        )
        for _ in range(80):
            if self.process.poll() is not None:
                if self._output is not None:
                    self._output.close()
                    self._output = None
                details = self.output_path.read_text(encoding="utf-8", errors="replace")[-4096:].strip()
                for debug_log in self.root.rglob("debug.log"):
                    debug = debug_log.read_text(encoding="utf-8", errors="replace")[-4096:].strip()
                    if debug:
                        details += f"\n{debug_log.relative_to(self.root)}:\n{debug}"
                raise LabError("TRI fixture exited during startup" + (f":\n{details}" if details else ""))
            try:
                self.read("getinfo")
            except LabError:
                time.sleep(0.25)
                continue
            self.check()
            return
        raise LabError("TRI fixture startup timed out")

    def stop(self) -> None:
        child, self.process = self.process, None
        if child is None or child.poll() is not None:
            return
        with contextlib.suppress(LabError):
            self.check()
            self._rpc("stop")
        try:
            child.wait(timeout=20)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=10)
            raise LabError("TRI fixture did not stop cleanly") from None

    def restart(self) -> None:
        self.stop()
        self.start()

    def close(self) -> None:
        try:
            self.stop()
        finally:
            if self._output is not None:
                self._output.close()
                self._output = None
            self._dir.cleanup()

    def _height(self) -> int:
        result = self.read("getblockcount")
        if type(result) is not int or not 0 <= result <= 2048:
            raise LabError("TRI fixture height is outside its disposable range")
        return result

    def mine(self, count: int) -> list[str]:
        self.check()
        if type(count) is not int or not 1 <= count <= 32:
            raise LabError("Invalid fixture block count")
        before = self._height()
        result = self._rpc("testnetgenerate", count)
        if not isinstance(result, list) or len(result) != count:
            raise LabError("TRI fixture mining did not return the expected blocks")
        blocks = [_hash(value) for value in result]
        if self._height() != before + count or self.read("getblockhash", before + count) != blocks[-1]:
            raise LabError("TRI fixture mining returned a different active chain")
        self.check()
        return blocks

    def new_address(self) -> str:
        self.check()
        address = self._rpc("getnewaddress")
        if not isinstance(address, str) or not _ADDRESS.fullmatch(address):
            raise LabError("Native wallet did not return a TRI testnet address")
        return address

    def fund(self, address: str, amount: Decimal) -> str:
        self.check()
        if not _ADDRESS.fullmatch(address) or amount not in _FIXTURE_AMOUNTS:
            raise LabError("Invalid testnet address or amount")
        destination = self.read("validateaddress", address)
        if not isinstance(destination, dict) or destination.get("isvalid") is not True:
            raise LabError("TRI node refused the fixture address")
        return _hash(self._rpc("sendtoaddress", address, _FIXTURE_AMOUNTS[amount]))

    def fork(self, depth: int) -> list[str]:
        self.check()
        before = self._height()
        if type(depth) is not int or not 1 <= depth <= min(16, before):
            raise LabError("Invalid fixture branch depth")
        result = self._rpc("testnetfork", depth)
        if not isinstance(result, list) or not 1 <= len(result) <= depth + 10:
            raise LabError("Native fixture did not return a bounded competing branch")
        blocks = [_hash(value) for value in result]
        expected = before - depth + len(blocks)
        if self._height() != expected or self.read("getblockhash", expected) != blocks[-1]:
            raise LabError("TRI fixture fork returned a different active chain")
        self.check()
        return blocks
