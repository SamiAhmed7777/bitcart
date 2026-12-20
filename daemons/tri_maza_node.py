"""Experimental single-wallet native RPC transport and invoice reservations.

The node must be dedicated to one merchant, reachable on loopback only, and
administered separately. No signing, spending, private keys or production
Bitcart registration are provided here.
"""

import base64
import json
import re
import secrets
import sqlite3
import time
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from typing import Any, NoReturn

from daemons.tri_maza_evidence import EvidenceError, FullNodeEvidence, InvoiceEvidence, RpcCallable
from daemons.tri_maza_policy import MAZA, TRI, CoinPolicy


class NodeError(RuntimeError):
    """An RPC failed; an address allocation may have happened on the node."""


_METHODS = frozenset({"getblockchaininfo", "getblockhash", "getblock", "getnewaddress", "validateaddress"})
_MAX_RESPONSE = 32 * 1024 * 1024
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}", re.ASCII)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value
    return result


def _invalid_constant(_value: str) -> NoReturn:
    raise ValueError("Nonfinite JSON number")


class LoopbackRPC:
    """Bounded JSON-RPC 1.0 transport; never follows redirects or retries."""

    def __init__(self, port: int, username: str, password: str, timeout: float = 15) -> None:
        if type(port) is not int or not 1 <= port <= 65535 or not 0 < timeout <= 60:
            raise ValueError("Invalid loopback RPC settings")
        if not isinstance(username, str) or not isinstance(password, str) or not username or not password or ":" in username:
            raise ValueError("RPC credentials required")
        self.port = port
        self.timeout = timeout
        self._auth = "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode("ascii")

    def __call__(self, method: str, *params: object) -> Any:
        if method not in _METHODS:
            raise ValueError("Unsupported receive-side RPC method")
        request_id = secrets.token_hex(16)
        body = json.dumps({"jsonrpc": "1.0", "id": request_id, "method": method, "params": params}, allow_nan=False)
        connection = HTTPConnection("127.0.0.1", self.port, timeout=self.timeout)
        try:
            connection.request(
                "POST",
                "/",
                body=body.encode(),
                headers={
                    "Authorization": self._auth,
                    "Content-Type": "application/json",
                    "Connection": "close",
                },
            )
            response = connection.getresponse()
            if response.status != 200:
                raise NodeError("Native RPC returned an unsuccessful HTTP status")
            data = response.read(_MAX_RESPONSE + 1)
            if len(data) > _MAX_RESPONSE:
                raise NodeError("Native RPC response exceeds size limit")
            payload = json.loads(data, parse_float=Decimal, parse_constant=_invalid_constant, object_pairs_hook=_unique_object)
            if (
                not isinstance(payload, dict)
                or payload.get("id") != request_id
                or "error" not in payload
                or payload["error"] is not None
                or "result" not in payload
            ):
                raise NodeError("Invalid or unsuccessful native RPC response")
            return payload["result"]
        except (OSError, HTTPException, ValueError):
            # Do not include RPC bodies, credentials, or node errors in messages.
            raise NodeError("Native RPC transport or decode failed") from None
        finally:
            connection.close()


@dataclass(frozen=True)
class Reservation:
    invoice_id: str
    coin: str
    address: str
    required_atoms: int
    min_confirmations: int
    start_height: int
    memo: str
    created_at: int
    expiration_seconds: int


class InvoiceReservations:
    """Persistent, idempotent address reservation in a single-merchant lab.

    A successful reservation is committed before the address is returned. If
    a node call times out, a never-returned address may remain in its wallet;
    this module never attempts to recover or reuse that unknown address.
    """

    def __init__(self, db_path: Path, policy: CoinPolicy, rpc: RpcCallable) -> None:
        if policy not in (TRI, MAZA):
            raise ValueError("Unsupported policy")
        self.policy = policy
        self.rpc = rpc
        self.evidence = FullNodeEvidence(policy, rpc)
        self.path = str(Path(db_path))
        if self.path == ":memory:":
            raise ValueError("Reservations require a persistent database")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS reservations (
                invoice_id TEXT NOT NULL, coin TEXT NOT NULL, address TEXT NOT NULL,
                required_atoms INTEGER NOT NULL, min_confirmations INTEGER NOT NULL,
                start_height INTEGER NOT NULL, memo TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL DEFAULT 0, expiration_seconds INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (coin, invoice_id), UNIQUE (coin, address)
            )""")
            # Upgrade existing experimental reservation databases without losing addresses.
            columns = {row[1] for row in db.execute("PRAGMA table_info(reservations)")}
            for column, spec in (
                ("memo", "TEXT NOT NULL DEFAULT ''"),
                ("created_at", "INTEGER NOT NULL DEFAULT 0"),
                ("expiration_seconds", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if column not in columns:
                    db.execute(f"ALTER TABLE reservations ADD COLUMN {column} {spec}")

    @contextmanager
    def _connect(self) -> Generator[sqlite3.Connection, None, None]:
        db = sqlite3.connect(self.path, timeout=30)
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _validate_id(invoice_id: object) -> None:
        if not isinstance(invoice_id, str) or not _ID.fullmatch(invoice_id):
            raise ValueError("Invalid invoice identifier")

    def _get(self, db: sqlite3.Connection, invoice_id: str) -> Reservation | None:
        row = db.execute(
            "SELECT invoice_id, coin, address, required_atoms, min_confirmations, start_height, "
            "memo, created_at, expiration_seconds FROM reservations WHERE coin=? AND invoice_id=?",
            (self.policy.ticker, invoice_id),
        ).fetchone()
        return Reservation(*row) if row else None

    def reserve(
        self, invoice_id: str, amount: object, min_confirmations: int, *, memo: str = "", expiration_seconds: int = 0
    ) -> Reservation:
        self._validate_id(invoice_id)
        required = self.policy.parse_amount(amount)
        if not isinstance(memo, str) or len(memo) > 512:
            raise ValueError("Invalid memo")
        if type(expiration_seconds) is not int or not 0 <= expiration_seconds <= 86400 * 30:
            raise ValueError("Invalid invoice expiration")
        if type(min_confirmations) is not int or not 1 <= min_confirmations <= 100:
            raise ValueError("Invalid confirmations")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = self._get(db, invoice_id)
            if existing:
                if (existing.required_atoms, existing.min_confirmations, existing.memo, existing.expiration_seconds) != (
                    required,
                    min_confirmations,
                    memo,
                    expiration_seconds,
                ):
                    raise ValueError("Invoice parameters changed")
                # Check ownership and chain even when reopening an existing invoice.
                self.evidence._tip()
                self._check_address(existing.address)
                return existing
            height, tip = self.evidence._tip()
            params = ("", "legacy") if self.policy == MAZA else ()
            address = self.rpc("getnewaddress", *params)
            self._check_address(address)
            if self.evidence._tip() != (height, tip):
                raise EvidenceError("Chain changed during address allocation")
            record = Reservation(
                invoice_id,
                self.policy.ticker,
                address,
                required,
                min_confirmations,
                max(1, height),
                memo,
                int(time.time()),
                expiration_seconds,
            )
            try:
                db.execute(
                    "INSERT INTO reservations (invoice_id, coin, address, required_atoms, min_confirmations, "
                    "start_height, memo, created_at, expiration_seconds) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        record.invoice_id,
                        record.coin,
                        record.address,
                        record.required_atoms,
                        record.min_confirmations,
                        record.start_height,
                        record.memo,
                        record.created_at,
                        record.expiration_seconds,
                    ),
                )
            except sqlite3.IntegrityError:
                raise EvidenceError("Native node returned a previously reserved address") from None
            return record

    def _check_address(self, address: object) -> None:
        if not self.policy.validate_address(address):
            raise EvidenceError("Native node returned a wrong-network or unsupported address")
        details = self.rpc("validateaddress", address)
        if not isinstance(details, dict) or details.get("isvalid") is not True or details.get("ismine") is not True:
            raise EvidenceError("Native wallet does not recognize this address as owned")

    def get_record(self, invoice_id: str) -> Reservation:
        self._validate_id(invoice_id)
        with self._connect() as db:
            record = self._get(db, invoice_id)
        if record is None:
            raise KeyError(invoice_id)
        return record

    def inspect(self, invoice_id: str) -> InvoiceEvidence:
        record = self.get_record(invoice_id)
        self._check_address(record.address)
        return self.evidence.scan(record.address, record.required_atoms, record.start_height, record.min_confirmations)
