"""Explicit entry point. No node is started and no wallet is imported here."""

import os
from pathlib import Path

from aiohttp import web

from .ledger import NativeInvoices
from .node import NativeNode
from .service import create_app


def secret(name: str) -> str:
    if value := os.environ.get(f"{name}_FILE"):
        return Path(value).read_text(encoding="utf-8").strip()
    return os.environ[name]


def main() -> None:
    os.umask(0o077)
    root = Path(os.environ["TRI_DATA_PATH"])
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    network = os.environ["TRI_NETWORK"]
    host = os.environ.get("TRI_HOST", "127.0.0.1")
    allowed = os.environ.get("TRI_RPC_CIDR", "127.0.0.0/8")
    if network == "isolated" and (host != "127.0.0.1" or allowed != "127.0.0.0/8"):
        raise ValueError("Isolated TRI binds loopback only")
    node = NativeNode(
        root, network, int(os.environ["TRI_NATIVE_RPC_PORT"]), secret("TRI_NATIVE_LOGIN"), secret("TRI_NATIVE_PASSWORD")
    )
    invoices = NativeInvoices(node, os.environ["TRI_WALLET_ALIAS"], node.prefix, int(os.environ.get("TRI_CONFIRMATIONS", "2")))
    app = create_app(invoices, secret("TRI_LOGIN"), secret("TRI_PASSWORD"), allowed)
    web.run_app(app, host=host, port=int(os.environ.get("TRI_PORT", "5012")), access_log=None)


if __name__ == "__main__":
    main()
