"""Native receipt accounting for disposable TRI checkout only, not an enabled daemon."""

import re
import secrets
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol

from tests.native.tri_lab import LabError

_HASH = re.compile(r"[0-9a-f]{64}")
_ADDRESS = re.compile(r"[mn][1-9A-HJ-NP-Za-km-z]{25,34}")
_REQUEST = re.compile(r"tri-lab-[0-9a-f]{32}")
_ATOMS = 1_000_000
_MAX_SCAN = 128


class Chain(Protocol):
    root: Path

    def check(self) -> None: ...
    def new_address(self) -> str: ...
    def read(self, method: str, *params: object) -> Any: ...


def _hash(value: object) -> str:
    if not isinstance(value, str) or not _HASH.fullmatch(value):
        raise LabError("Malformed native hash")
    return value


def _amount(value: object) -> int:
    if not isinstance(value, str | int | Decimal) or isinstance(value, bool) or (isinstance(value, str) and len(value) > 32):
        raise LabError("Invalid test amount")
    try:
        amount = Decimal(value)
    except ArithmeticError:
        raise LabError("Invalid test amount") from None
    if not amount.is_finite() or amount < 0 or amount > 2_222_222:
        raise LabError("Amount outside the test chain bound")
    if amount == 0:
        return 0
    exponent = amount.as_tuple().exponent
    if not isinstance(exponent, int) or exponent < -12:
        raise LabError("Excess native precision")
    numerator, denominator = amount.as_integer_ratio()
    units, remainder = divmod(numerator * _ATOMS, denominator)
    if remainder:
        raise LabError("Non-atomic TRI output")
    return units


def _format(units: int) -> str:
    integer, fraction = divmod(units, _ATOMS)
    return f"{integer}.{fraction:06d}"


def _payment_script(address: str) -> str:
    # Address came from the checked native wallet; use its exact P2PKH payload.
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    number = 0
    for letter in address:
        number = number * 58 + alphabet.index(letter)
    raw = number.to_bytes(25, "big")
    if raw[0] != 111:
        raise LabError("Only Classic testnet P2PKH invoices are supported")
    return "OP_DUP OP_HASH160 " + raw[1:21].hex() + " OP_EQUALVERIFY OP_CHECKSIG"


def _matched_outputs(tx: Any, script: str) -> Iterator[tuple[str, int, int]]:
    if not isinstance(tx, dict) or not isinstance(tx.get("vin"), list) or not isinstance(tx.get("vout"), list):
        raise LabError("Malformed native transaction")
    if not tx["vin"] or any(not isinstance(vin, dict) for vin in tx["vin"]):
        raise LabError("Malformed native input")
    if "coinbase" in tx["vin"][0]:
        return
    outputs = tx["vout"]
    if not outputs or any(
        not isinstance(output, dict) or not isinstance(output.get("scriptPubKey"), dict) for output in outputs
    ):
        raise LabError("Malformed native output")
    # Classic stake transactions reserve an empty output zero.
    if outputs[0].get("value") == 0 and outputs[0]["scriptPubKey"].get("asm") == "":
        return
    for n, output in enumerate(outputs):
        if output["scriptPubKey"].get("asm") != script:
            continue
        if type(output.get("n")) is not int or output["n"] != n:
            raise LabError("Malformed native output index")
        units = _amount(output.get("value"))
        if units:
            yield _hash(tx.get("txid")), n, units


class LabInvoices:
    alias = "native:fixture"

    def __init__(self, chain: Chain, confirmations: int = 2) -> None:
        chain.check()
        if type(confirmations) is not int or not 1 <= confirmations <= 6:
            raise LabError("Invalid lab confirmations")
        self.chain = chain
        self.confirmations = confirmations
        self.path = chain.root / "checkout-invoices.sqlite"
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS invoices (
                id TEXT PRIMARY KEY, address TEXT UNIQUE NOT NULL, atoms INTEGER NOT NULL,
                height INTEGER NOT NULL, expires INTEGER NOT NULL, threshold INTEGER NOT NULL
            ) STRICT""")

    def _tip(self) -> tuple[int, str]:
        self.chain.check()
        height = self.chain.read("getblockcount")
        if type(height) is not int or not 0 <= height <= 2048:
            raise LabError("Malformed disposable height")
        return height, _hash(self.chain.read("getblockhash", height))

    def _owned(self, address: str) -> None:
        if not _ADDRESS.fullmatch(address):
            raise LabError("Not a Classic testnet address")
        info = self.chain.read("validateaddress", address)
        if not isinstance(info, dict) or info.get("isvalid") is not True or info.get("ismine") is not True:
            raise LabError("Not owned by the disposable TRI wallet")

    def add(self, amount: object, expiry: object = None) -> dict[str, Any]:
        atoms = _amount(amount)
        if not 1 <= atoms <= 10 * _ATOMS:
            raise LabError("Invoice exceeds the disposable checkout limit")
        if expiry is not None and (type(expiry) is not int or not 0 <= expiry <= 86400):
            raise LabError("Invalid fixture expiration")
        height, tip = self._tip()
        address = self.chain.new_address()
        self._owned(address)
        if self._tip() != (height, tip):
            raise LabError("Chain changed during allocation")
        invoice = "tri-lab-" + secrets.token_hex(16)
        expires = int(time.time()) + expiry if expiry else 0
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "INSERT INTO invoices VALUES (?, ?, ?, ?, ?, ?)",
                (invoice, address, atoms, height + 1, expires, self.confirmations),
            )
        return self.get(invoice)

    def _blocks(self, start: int, height: int, tip: str) -> Iterator[tuple[int, list[Any]]]:
        if start > height:
            return
        parent = _hash(self.chain.read("getblockhash", start - 1))
        for level in range(start, height + 1):
            block_hash = _hash(self.chain.read("getblockhash", level))
            block = self.chain.read("getblock", block_hash, 2)
            if (
                not isinstance(block, dict)
                or block.get("hash") != block_hash
                or block.get("height") != level
                or block.get("previousblockhash") != parent
                or not isinstance(block.get("tx"), list)
            ):
                raise LabError("Inconsistent native block snapshot")
            parent = block_hash
            yield height - level + 1, block["tx"]
        if parent != tip:
            raise LabError("Native scan did not end at the pinned tip")

    def _scan(self, script: str, start: int, height: int, tip: str, threshold: int) -> tuple[dict[str, int], int, int]:
        amounts: dict[str, int] = {}
        matched: set[tuple[str, int]] = set()
        minimum = confirmed = 0
        for depth, txs in self._blocks(start, height, tip):
            for tx in txs:
                for txid, n, units in _matched_outputs(tx, script):
                    if (txid, n) in matched:
                        raise LabError("Duplicate received outpoint")
                    matched.add((txid, n))
                    amounts[txid] = amounts.get(txid, 0) + units
                    minimum = depth if minimum == 0 else min(minimum, depth)
                    if depth >= threshold:
                        confirmed += units
        return amounts, minimum, confirmed

    def get(self, invoice: str) -> dict[str, Any]:
        if not isinstance(invoice, str) or not _REQUEST.fullmatch(invoice):
            raise KeyError("Unknown lab invoice")
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                "SELECT address, atoms, height, expires, threshold FROM invoices WHERE id=?", (invoice,)
            ).fetchone()
        if row is None:
            raise KeyError("Unknown lab invoice")
        address, atoms, start, expires, threshold = row
        height, tip = self._tip()
        self._owned(address)
        if height - start + 1 > _MAX_SCAN:
            raise LabError("Invoice exceeds the disposable scan window")
        amounts, minimum, confirmed = self._scan(_payment_script(address), start, height, tip, threshold)
        if self._tip() != (height, tip):
            raise LabError("Tip changed while scanning the invoice")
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
