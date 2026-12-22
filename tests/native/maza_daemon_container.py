"""Run only inside network-none Docker with the pinned isolated Maza Core binary."""

import base64
import json
import os
import secrets
import socket
import subprocess
import sys
import time
from collections.abc import Generator
from contextlib import contextmanager
from decimal import Decimal
from http.client import HTTPConnection
from pathlib import Path
from typing import Any

from tests.native.maza_lab import MazaLab, require_isolated_namespace


def rpc(port: int, password: str, method: str, params: dict[str, Any] | list[Any]) -> dict[str, Any]:
    request = HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        auth = base64.b64encode(f"adapter:{password}".encode()).decode()
        request.request("POST", "/", body, {"Authorization": "Basic " + auth, "Content-Type": "application/json"})
        response = request.getresponse()
        assert response.status == 200
        return json.loads(response.read())
    finally:
        request.close()


@contextmanager
def service(node: MazaLab, port: int, password: str) -> Generator[None, None, None]:
    env = {
        **os.environ,
        "MAZA_DATA_PATH": str(node.root / "adapter"),
        "MAZA_NETWORK": "regtest",
        "MAZA_HOST": "127.0.0.1",
        "MAZA_RPC_CIDR": "127.0.0.0/8",
        "MAZA_PORT": str(port),
        "MAZA_NATIVE_RPC_PORT": str(node.port),
        "MAZA_NATIVE_LOGIN": "lab",
        "MAZA_NATIVE_PASSWORD": node.password,
        "MAZA_LOGIN": "adapter",
        "MAZA_PASSWORD": password,
        "MAZA_WALLET_ALIAS": "native:fixture",
    }
    process = subprocess.Popen([sys.executable, "-m", "daemons.maza_receive"], env=env)
    try:
        for _ in range(80):
            if process.poll() is not None:
                raise RuntimeError("Adapter exited before readiness")
            try:
                if rpc(port, password, "validatekey", ["native:fixture"]).get("result") is True:
                    break
            except OSError:
                pass
            time.sleep(0.25)
        else:
            raise RuntimeError("Adapter readiness timeout")
        yield
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def main() -> None:
    require_isolated_namespace()
    with MazaLab(Path(os.environ["MAZA_LAB_DAEMON"])) as node:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        password = secrets.token_hex(32)
        node.mine(101)
        with service(node, port, password):
            assert rpc(port, password, "broadcast", {"xpub": "native:fixture"})["error"]["code"] == -32601
            invoice = rpc(port, password, "add_request", {"xpub": "native:fixture", "amount": "1"})["result"]
            selector = [invoice["request_id"], {"xpub": "native:fixture"}]
            first = node.fund(invoice["address"], Decimal("0.25"))
            node.mine(2)
            second = node.fund(invoice["address"], Decimal("0.75"))
            node.mine(2)
            paid = rpc(port, password, "get_request", selector)["result"]
            assert paid["status"] == 3 and set(paid["tx_hashes"]) == {first, second}
        node.fork(2)
        with service(node, port, password):
            rolled = rpc(port, password, "get_request", selector)["result"]
            assert rolled["status"] == 0 and rolled["tx_hashes"] == [first]
            node.mine(2)
            restored = rpc(port, password, "get_request", selector)["result"]
            assert restored["status"] == 3 and set(restored["tx_hashes"]) == {first, second}
    sys.stdout.write(
        "PASS: packaged MAZA entry point, nonroot network-none native funding, restart and post-completion reorg\n"
    )


if __name__ == "__main__":
    main()
