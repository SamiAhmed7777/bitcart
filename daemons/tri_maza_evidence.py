"""Experimental, read-only full-node invoice evidence for TRI and MAZA.

The caller supplies a trusted, authenticated synchronous RPC callable that
decodes JSON numbers as Decimal. This module does not allocate addresses,
store keys, publish events, or authorize fulfillment. It scans a bounded
range from an externally recorded invoice creation height.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from daemons.tri_maza_policy import MAZA, TRI, CoinPolicy

GENESIS = {
    "TRI": "7e7a6e4dd5fe895106fca912dfbacaeaf2a89e76c6a588df8ff96e0e18b96021",
    "MAZA": "00000c7c73d8ce604178dae13f0fc6ec0be3275614366d44b1b4b5c6e238c60c",
}
_BASE58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_HASH = re.compile(r"[0-9a-f]{64}")
MAX_SCAN_BLOCKS = 256
# JSON-RPC results have method-dependent shapes and are validated at use.
RpcCallable = Callable[..., Any]


class EvidenceError(RuntimeError):
    """No reliable complete snapshot; do not treat this as unpaid or paid."""


@dataclass(frozen=True)
class Receipt:
    txid: str
    vout: int
    height: int
    block_hash: str
    atoms: int
    confirmations: int


@dataclass(frozen=True)
class InvoiceEvidence:
    tip: str
    tip_height: int
    receipts: tuple[Receipt, ...]
    confirmed_atoms: int
    observed_atoms: int
    required_atoms: int

    @property
    def meets_confirmation_threshold(self) -> bool:
        return self.confirmed_atoms >= self.required_atoms


def _hash(value: object) -> str:
    if not isinstance(value, str) or not _HASH.fullmatch(value):
        raise EvidenceError("Malformed block or transaction hash")
    return value


def _nonnegative_int(value: object) -> int:
    if type(value) is not int or value < 0:
        raise EvidenceError("Malformed height or output index")
    return value


def _script_hash(policy: CoinPolicy, address: str) -> str:
    if not policy.validate_address(address):
        raise ValueError("Invalid mainnet P2PKH invoice address")
    n = 0
    for char in address:
        n = n * 58 + _BASE58.index(char)
    return n.to_bytes(25, "big")[1:21].hex()


def _atoms(policy: CoinPolicy, value: Any) -> int:
    if type(value) not in (int, Decimal):
        raise EvidenceError("RPC amounts must be decoded without binary floats")
    d = Decimal(value)
    if not d.is_finite() or d.is_signed() or d > Decimal(policy.max_invoice_atoms).scaleb(-policy.decimals):
        raise EvidenceError("Invalid or excessive output amount")
    if d == 0:
        return 0
    try:
        return policy.parse_amount(format(d, "f"))
    except ValueError as exc:
        raise EvidenceError("Invalid output precision") from exc


class FullNodeEvidence:
    def __init__(self, policy: CoinPolicy, rpc: RpcCallable) -> None:
        if policy not in (TRI, MAZA):
            raise ValueError("Unsupported coin policy")
        self.policy = policy
        self.rpc = rpc

    def _tip(self) -> tuple[int, str]:
        info = self.rpc("getblockchaininfo")
        if info["chain"] != "main" or self.rpc("getblockhash", 0) != GENESIS[self.policy.ticker]:
            raise EvidenceError("Wrong network or genesis")
        # The pinned MAZA RPC always supplies an explicit boolean. A missing
        # field is not evidence of freshness. Classic TRI's RPC omits it.
        ibd = info.get("initialblockdownload", False if self.policy == TRI else None)
        if ibd is not False or info.get("headers") != info["blocks"]:
            raise EvidenceError("Node reports incomplete synchronization")
        height = _nonnegative_int(info["blocks"])
        tip = _hash(info["bestblockhash"])
        if self.rpc("getblockhash", height) != tip:
            raise EvidenceError("Inconsistent tip")
        return height, tip

    def scan(self, address: str, required_atoms: int, start_height: int, min_confirmations: int) -> InvoiceEvidence:
        self.policy.format_amount(required_atoms)
        payload = _script_hash(self.policy, address)
        if type(start_height) is not int or start_height < 1:
            raise ValueError("A recorded positive start height is required")
        if type(min_confirmations) is not int or min_confirmations < 1:
            raise ValueError("Confirmed-only policy requires at least one confirmation")
        try:
            return self._scan(payload, required_atoms, start_height, min_confirmations)
        except EvidenceError:
            raise
        except Exception as exc:
            # RPC failures and malformed results cannot become zero receipts.
            raise EvidenceError("Incomplete or malformed node response") from exc

    def _payment_outputs(self, tx: dict[str, Any]) -> list[dict[str, Any]]:
        vin, vout = tx["vin"], tx["vout"]
        if not isinstance(vin, list) or not vin or not isinstance(vout, list) or not vout:
            raise EvidenceError("Missing decoded inputs or outputs")
        if any("coinbase" in item for item in vin):
            return []
        # TRI coinstake begins with an empty zero-value output.
        if self.policy == TRI and _atoms(self.policy, vout[0]["value"]) == 0 and vout[0]["scriptPubKey"].get("asm") == "":
            return []
        return vout

    def _matches_script(self, script: dict[str, Any], script_hex: str, script_asm: str) -> bool:
        # TRI classic verbose block RPC supplies asm but omits hex.
        if self.policy == TRI:
            matches = script.get("type") == "pubkeyhash" and script.get("asm") == script_asm
            if matches and "hex" in script and script["hex"] != script_hex:
                raise EvidenceError("Contradictory TRI script representation")
            return matches
        if not isinstance(script.get("hex"), str):
            raise EvidenceError("Missing MAZA output script hex")
        return script["hex"] == script_hex

    def _scan(self, payload: str, required_atoms: int, start_height: int, min_confirmations: int) -> InvoiceEvidence:
        tip_height, tip = self._tip()
        if start_height > tip_height + 1 or tip_height - start_height + 1 > MAX_SCAN_BLOCKS:
            raise EvidenceError("Invoice range outside supported scan window")
        script_hex = "76a914" + payload + "88ac"
        script_asm = "OP_DUP OP_HASH160 " + payload + " OP_EQUALVERIFY OP_CHECKSIG"
        receipts: list[Receipt] = []
        seen: set[tuple[str, int]] = set()
        parent = _hash(self.rpc("getblockhash", start_height - 1))
        for height in range(start_height, tip_height + 1):
            block_hash = _hash(self.rpc("getblockhash", height))
            block = self.rpc("getblock", block_hash, 2)
            if block["hash"] != block_hash or block["height"] != height or block["previousblockhash"] != parent:
                raise EvidenceError("Noncanonical block sequence")
            if not isinstance(block["tx"], list) or not block["tx"]:
                raise EvidenceError("Missing decoded block transactions")
            for tx in block["tx"]:
                txid = _hash(tx["txid"])
                for index, output in enumerate(self._payment_outputs(tx)):
                    n = _nonnegative_int(output["n"])
                    if n != index:
                        raise EvidenceError("Invalid output numbering")
                    if not self._matches_script(output["scriptPubKey"], script_hex, script_asm):
                        continue
                    outpoint = (txid, n)
                    if outpoint in seen:
                        raise EvidenceError("Duplicate invoice outpoint")
                    seen.add(outpoint)
                    atoms = _atoms(self.policy, output["value"])
                    if atoms:
                        receipts.append(Receipt(txid, n, height, block_hash, atoms, tip_height - height + 1))
            parent = block_hash
        if parent != tip or self._tip() != (tip_height, tip):
            raise EvidenceError("Chain changed during invoice scan")
        observed = sum(r.atoms for r in receipts)
        confirmed = sum(r.atoms for r in receipts if r.confirmations >= min_confirmations)
        return InvoiceEvidence(tip, tip_height, tuple(receipts), confirmed, observed, required_atoms)
