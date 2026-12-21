"""Explicit launch path for the unregistered receive adapter, in a Linux lab only."""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
from pathlib import Path
from socket import if_nameindex
from typing import TYPE_CHECKING

from daemons.tri_maza_evidence import GENESIS
from daemons.tri_maza_node import InvoiceReservations, LoopbackRPC, NodeError
from daemons.tri_maza_policy import MAZA, TRI

if TYPE_CHECKING:
    from tri_maza_daemon import NativeReceiveDaemon

_FIELDS = {"coin", "rpc_port", "rpc_user", "rpc_password", "listen_port", "login", "password", "wallet", "confirmations"}
_POLICIES = {"TRI": TRI, "MAZA": MAZA}


def _object(fields: list[tuple[str, object]]) -> dict[str, object]:
    value = dict(fields)
    if len(value) != len(fields):
        raise ValueError("Duplicate configuration key")
    return value


def _private(info: os.stat_result) -> bool:
    return info.st_uid == os.geteuid() and not info.st_mode & 0o077


def _settings(path: Path) -> dict[str, object]:
    if not path.is_absolute() or not _private(path.parent.lstat()) or path.parent.resolve() != path.parent:
        raise ValueError("Configuration directory must be a private, real local directory")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as config:
        info = os.fstat(config.fileno())
        if not stat.S_ISREG(info.st_mode) or not _private(info) or info.st_nlink != 1:
            raise ValueError("Configuration must be a private regular file")
        data = config.read(4097)
    if len(data) > 4096:
        raise ValueError("Configuration is too large")
    value = json.loads(data, object_pairs_hook=_object)
    if not isinstance(value, dict) or set(value) != _FIELDS:
        raise ValueError("Configuration fields do not match the lab contract")
    return value


def _token(value: object, min_length: int, max_length: int) -> str:
    if not isinstance(value, str) or not min_length <= len(value) <= max_length or not value.isascii() or not value.isalnum():
        raise ValueError("Invalid lab credential")
    return value


def _integer(value: object, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("Invalid numeric lab setting")
    return value


def build_daemon(path: Path) -> NativeReceiveDaemon:
    # Importing Bitcart's daemon base changes the process umask; this module is
    # intended to run in its own process, not inside the main API server.
    from tri_maza_daemon import NativeReceiveDaemon

    from daemons.tri_maza_protocol import ReceiveProtocol

    value = _settings(path)
    ticker, wallet = value["coin"], value["wallet"]
    if not isinstance(ticker, str) or ticker not in _POLICIES:
        raise ValueError("Unsupported lab currency")
    if not isinstance(wallet, str) or re.fullmatch(r"native:[a-zA-Z0-9_-]{1,48}", wallet) is None:
        raise ValueError("Explicit dedicated wallet alias required")
    policy = _POLICIES[ticker]
    rpc_port = _integer(value["rpc_port"], 1024, 65535)
    listen_port = _integer(value["listen_port"], 1024, 65535)
    rpc_password = _token(value["rpc_password"], 32, 128)
    password = _token(value["password"], 32, 128)
    login, rpc_user = _token(value["login"], 1, 32), _token(value["rpc_user"], 1, 32)
    confirmations = _integer(value["confirmations"], 1, 100)
    if rpc_port == listen_port or rpc_password == password:
        raise ValueError("Use separate native and Bitcart endpoints and credentials")
    rpc = LoopbackRPC(rpc_port, rpc_user, rpc_password, timeout=5)
    info = rpc("getblockchaininfo")
    if (
        not isinstance(info, dict)
        or info.get("chain") != "main"
        or type(info.get("blocks")) is not int
        or info["blocks"] != 0
        or rpc("getblockhash", 0) != GENESIS[ticker]
    ):
        raise NodeError("Expected isolated native genesis")
    ledger = path.parent / f"{ticker.lower()}-requests.sqlite"
    if os.path.lexists(ledger):
        info = ledger.lstat()
        if not stat.S_ISREG(info.st_mode) or not _private(info) or info.st_nlink != 1:
            raise ValueError("Unsafe lab request database")
    protocol = ReceiveProtocol(InvoiceReservations(ledger, policy, rpc), wallet, confirmations)
    return NativeReceiveDaemon(protocol, login=login, password=password, port=listen_port)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    # Refuse before reading credentials or contacting a node.
    if os.geteuid() == 0 or {name for _, name in if_nameindex()} != {"lo"}:
        parser.exit(2, "The lab must run unprivileged inside a loopback-only Linux network namespace.\n")
    try:
        daemon = build_daemon(args.config)
    except (OSError, NodeError, ValueError):
        parser.exit(2, "Lab startup refused: check the private configuration and isolated native genesis.\n")
    daemon.start()


if __name__ == "__main__":
    main()
