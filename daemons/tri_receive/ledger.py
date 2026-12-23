"""Persistent receive-only Classic TRI receipt ledger."""

import re
import secrets
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from typing import Any, Protocol

from .node import NativeError

_HASH = re.compile(r"[0-9a-f]{64}")
_ADDRESS = re.compile(r"[1-9A-HJ-NP-Za-km-z]{26,35}")
_REQUEST = re.compile(r"tri-[0-9a-f]{32}")
_ATOMS = 1_000_000
_MAX_SCAN = 2048


class Chain(Protocol):
    root: Path

    def check(self) -> None: ...
    def new_address(self) -> str: ...
    def read(self, method: str, *params: object) -> Any: ...


def _hash(value: object) -> str:
    if not isinstance(value, str) or not _HASH.fullmatch(value):
        raise NativeError("Malformed native hash")
    return value


def _amount(value: object) -> int:
    if not isinstance(value, str | int | Decimal) or isinstance(value, bool) or (isinstance(value, str) and len(value) > 32):
        raise NativeError("Invalid TRI amount")
    try:
        amount = Decimal(value)
    except ArithmeticError:
        raise NativeError("Invalid TRI amount") from None
    if not amount.is_finite() or amount < 0 or amount > 2_222_222:
        raise NativeError("Amount outside the native chain bound")
    if amount == 0:
        return 0
    exponent = amount.as_tuple().exponent
    if not isinstance(exponent, int) or exponent < -12:
        raise NativeError("Excess native precision")
    numerator, denominator = amount.as_integer_ratio()
    units, remainder = divmod(numerator * _ATOMS, denominator)
    if remainder:
        raise NativeError("Non-atomic TRI output")
    return units


def _format(units: int) -> str:
    integer, fraction = divmod(units, _ATOMS)
    return f"{integer}.{fraction:06d}"


def _payment_script(address: str, prefix: int) -> str:
    # Address came from the checked native wallet; use its exact P2PKH payload.
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    if not _ADDRESS.fullmatch(address):
        raise NativeError("Invalid Classic address")
    number = 0
    for letter in address:
        number = number * 58 + alphabet.index(letter)
    if number.bit_length() > 200:
        raise NativeError("Invalid Classic address")
    raw = number.to_bytes(25, "big")
    if raw[0] != prefix or raw[-4:] != sha256(sha256(raw[:-4]).digest()).digest()[:4]:
        raise NativeError("Wrong-network or invalid P2PKH address")
    return "OP_DUP OP_HASH160 " + raw[1:21].hex() + " OP_EQUALVERIFY OP_CHECKSIG"


def _matched_outputs(tx: Any, script: str) -> Iterator[tuple[str, int, int]]:
    if not isinstance(tx, dict) or not isinstance(tx.get("vin"), list) or not isinstance(tx.get("vout"), list):
        raise NativeError("Malformed native transaction")
    if not tx["vin"] or any(not isinstance(vin, dict) for vin in tx["vin"]):
        raise NativeError("Malformed native input")
    if "coinbase" in tx["vin"][0]:
        return
    outputs = tx["vout"]
    if not outputs or any(
        not isinstance(output, dict) or not isinstance(output.get("scriptPubKey"), dict) for output in outputs
    ):
        raise NativeError("Malformed native output")
    # Classic stake transactions reserve an empty output zero.
    if outputs[0].get("value") == 0 and outputs[0]["scriptPubKey"].get("asm") == "":
        return
    for n, output in enumerate(outputs):
        if output["scriptPubKey"].get("asm") != script:
            continue
        if type(output.get("n")) is not int or output["n"] != n:
            raise NativeError("Malformed native output index")
        units = _amount(output.get("value"))
        if units:
            yield _hash(tx.get("txid")), n, units


class NativeInvoices:
    def __init__(self, chain: Chain, alias: str, prefix: int, confirmations: int = 2) -> None:
        chain.check()
        if type(confirmations) is not int or not 1 <= confirmations <= 100:
            raise NativeError("Invalid confirmation threshold")
        if not re.fullmatch(r"native:[A-Za-z0-9_-]{1,64}", alias) or prefix not in (65, 111):
            raise NativeError("Invalid dedicated wallet settings")
        self.alias, self.prefix = alias, prefix
        self.chain = chain
        self.confirmations = confirmations
        self.path = chain.root / "tri-invoices.sqlite"
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS invoices (
                id TEXT PRIMARY KEY, address TEXT UNIQUE NOT NULL, atoms INTEGER NOT NULL,
                height INTEGER NOT NULL, anchor TEXT NOT NULL, expires INTEGER NOT NULL, threshold INTEGER NOT NULL
            ) STRICT""")
            db.execute(
                "CREATE TABLE IF NOT EXISTS identity (id INTEGER PRIMARY KEY CHECK(id=1), "
                "alias TEXT NOT NULL, prefix INTEGER NOT NULL) STRICT"
            )
            db.execute("INSERT OR IGNORE INTO identity VALUES (1,?,?)", (alias, prefix))
            if db.execute("SELECT alias,prefix FROM identity WHERE id=1").fetchone() != (alias, prefix):
                raise NativeError("Receipt database does not match configured wallet/network")
            db.execute("""CREATE TABLE IF NOT EXISTS receipt_blocks (
                invoice_id TEXT NOT NULL, height INTEGER NOT NULL, hash TEXT NOT NULL,
                PRIMARY KEY (invoice_id,height)
            ) STRICT""")
            db.execute("""CREATE TABLE IF NOT EXISTS receipts (
                invoice_id TEXT NOT NULL, height INTEGER NOT NULL, txid TEXT NOT NULL,
                n INTEGER NOT NULL, atoms INTEGER NOT NULL,
                PRIMARY KEY (invoice_id,txid,n)
            ) STRICT""")

    def _tip(self) -> tuple[int, str]:
        self.chain.check()
        height = self.chain.read("getblockcount")
        if type(height) is not int or height < 0:
            raise NativeError("Malformed native height")
        return height, _hash(self.chain.read("getblockhash", height))

    def _owned(self, address: str) -> None:
        if not _ADDRESS.fullmatch(address):
            raise NativeError("Not a Classic P2PKH address")
        _payment_script(address, self.prefix)
        info = self.chain.read("validateaddress", address)
        if not isinstance(info, dict) or info.get("isvalid") is not True or info.get("ismine") is not True:
            raise NativeError("Not owned by the configured TRI wallet")

    def add(self, amount: object, expiry: object = None) -> dict[str, Any]:
        atoms = _amount(amount)
        if not 1 <= atoms <= 2_222_222 * _ATOMS:
            raise NativeError("Invoice exceeds the native money range")
        if expiry is not None and (type(expiry) is not int or not 0 <= expiry <= 86400 * 30):
            raise NativeError("Invalid invoice expiration")
        height, tip = self._tip()
        address = self.chain.new_address()
        self._owned(address)
        if self._tip() != (height, tip):
            raise NativeError("Chain changed during allocation")
        invoice = "tri-" + secrets.token_hex(16)
        expires = int(time.time()) + expiry if expiry else 0
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "INSERT INTO invoices VALUES (?, ?, ?, ?, ?, ?, ?)",
                (invoice, address, atoms, height + 1, tip, expires, self.confirmations),
            )
        return self.get(invoice)

    def _scan(
        self, db: sqlite3.Connection, invoice: str, script: str, start: int, anchor: str, height: int, tip: str, threshold: int
    ) -> tuple[dict[str, int], int, int] | None:
        # A fork crossing the allocation anchor requires explicit rescan; never
        # present incomplete evidence as a zero payment.
        if height < start - 1 or _hash(self.chain.read("getblockhash", start - 1)) != anchor:
            raise NativeError("Reorg crossed invoice allocation anchor; reconciliation required")
        latest = db.execute("SELECT height,hash FROM receipt_blocks WHERE invoice_id=? ORDER BY height DESC", (invoice,))
        common = start - 1
        parent = anchor
        for level, block_hash in latest:
            if level <= height and _hash(self.chain.read("getblockhash", level)) == block_hash:
                common, parent = level, block_hash
                break
        db.execute("DELETE FROM receipts WHERE invoice_id=? AND height>?", (invoice, common))
        db.execute("DELETE FROM receipt_blocks WHERE invoice_id=? AND height>?", (invoice, common))
        end = min(height, common + _MAX_SCAN)
        for level in range(common + 1, end + 1):
            block_hash = _hash(self.chain.read("getblockhash", level))
            block = self.chain.read("getblock", block_hash, 2)
            if (
                not isinstance(block, dict)
                or block.get("hash") != block_hash
                or block.get("height") != level
                or block.get("previousblockhash") != parent
                or not isinstance(block.get("tx"), list)
            ):
                raise NativeError("Inconsistent native block snapshot")
            for tx in block["tx"]:
                for txid, n, units in _matched_outputs(tx, script):
                    db.execute("INSERT INTO receipts VALUES (?, ?, ?, ?, ?)", (invoice, level, txid, n, units))
            db.execute("INSERT INTO receipt_blocks VALUES (?, ?, ?)", (invoice, level, block_hash))
            parent = block_hash
        if parent != _hash(self.chain.read("getblockhash", end)) or self._tip() != (height, tip):
            raise NativeError("Tip changed while scanning invoice")
        if end < height:
            return None  # Commit stable catch-up progress, never report partial evidence.
        amounts: dict[str, int] = {}
        minimum = confirmed = 0
        for level, txid, units in db.execute(
            "SELECT height, txid, atoms FROM receipts WHERE invoice_id=? ORDER BY height, txid, n", (invoice,)
        ):
            depth = height - level + 1
            amounts[txid] = amounts.get(txid, 0) + units
            minimum = depth if minimum == 0 else min(minimum, depth)
            if depth >= threshold:
                confirmed += units
        return amounts, minimum, confirmed

    def get(self, invoice: str) -> dict[str, Any]:
        if not isinstance(invoice, str) or not _REQUEST.fullmatch(invoice):
            raise KeyError("Unknown TRI invoice")
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT address, atoms, height, anchor, expires, threshold FROM invoices WHERE id=?", (invoice,)
            ).fetchone()
            if row is None:
                raise KeyError("Unknown TRI invoice")
            address, atoms, start, anchor, expires, threshold = row
            height, tip = self._tip()
            self._owned(address)
            evidence = self._scan(db, invoice, _payment_script(address, self.prefix), start, anchor, height, tip, threshold)
        if evidence is None:
            raise NativeError("Invoice catch-up in progress; no complete evidence")
        amounts, minimum, confirmed = evidence
        total = sum(amounts.values())
        status = 1 if expires and time.time() >= expires else 3 if confirmed >= atoms else 7 if total >= atoms else 0
        # Worker completion checks use the confirmations of funds actually needed to pay.
        confirmations = max(threshold, minimum) if status == 3 else minimum
        return {
            "request_id": invoice,
            "address": address,
            "URI": f"Triangles:{address}?amount={_format(atoms)}",
            "amount_TRI": _format(atoms),
            "sent_amount": _format(total),
            "confirmed_amount": _format(confirmed),
            "tx_hashes": list(amounts),
            "tx_amounts": {tx: _format(value) for tx, value in amounts.items()},
            "confirmations": confirmations,
            "expiration": expires,
            "status": status,
        }
