"""Pure mainnet receive-side policy for experimental TRI and MAZA adapters.

Not a daemon or a settlement engine; callers must verify network identity and
obtain addresses and canonical transaction evidence from the relevant full node.
"""

import re
from dataclasses import dataclass
from hashlib import sha256

_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_AMOUNT = re.compile(r"(0|[1-9][0-9]{0,12})(?:\.([0-9]+))?", re.ASCII)


@dataclass(frozen=True)
class CoinPolicy:
    ticker: str
    decimals: int
    p2pkh: int
    uri_scheme: str
    max_invoice_atoms: int

    def parse_amount(self, amount: object) -> int:
        """Parse a positive decimal invoice without floating-point rounding."""
        if not isinstance(amount, str) or len(amount) > 24:
            raise ValueError("Expected a bounded decimal string")
        match = _AMOUNT.fullmatch(amount)
        if not match:
            raise ValueError("Invalid decimal amount")
        whole, fraction = match.groups()
        fraction = fraction or ""
        if len(fraction) > self.decimals:
            raise ValueError("Excess decimal precision")
        atoms = int(whole) * 10**self.decimals + int(fraction.ljust(self.decimals, "0"))
        if not 0 < atoms <= self.max_invoice_atoms:
            raise ValueError("Amount outside invoice limits")
        return atoms

    def format_amount(self, atoms: int) -> str:
        if type(atoms) is not int or not 0 < atoms <= self.max_invoice_atoms:
            raise ValueError("Amount outside invoice limits")
        whole, fraction = divmod(atoms, 10**self.decimals)
        return f"{whole}.{fraction:0{self.decimals}d}"

    def validate_address(self, address: object) -> bool:
        """Accept only mainnet Base58Check P2PKH receive addresses for now."""
        if not isinstance(address, str) or not 26 <= len(address) <= 35:
            return False
        number = 0
        for char in address:
            index = _ALPHABET.find(char)
            if index < 0:
                return False
            number = number * 58 + index
        raw = b"\0" * (len(address) - len(address.lstrip("1")))
        raw += number.to_bytes((number.bit_length() + 7) // 8, "big")
        if len(raw) != 25 or raw[0] != self.p2pkh:
            return False
        return raw[-4:] == sha256(sha256(raw[:-4]).digest()).digest()[:4]

    def payment_uri(self, address: str, atoms: int) -> str:
        if not self.validate_address(address):
            raise ValueError("Unsupported or invalid receive address")
        return f"{self.uri_scheme}:{address}?amount={self.format_amount(atoms)}"


# TRI merchant limit from triangles-sdk; MAZA limit is a conservative software
# bound (signed 64-bit atomic units), not a claim about monetary supply.
TRI = CoinPolicy("TRI", 6, 65, "Triangles", 2_222_222 * 10**6)
MAZA = CoinPolicy("MAZA", 8, 50, "maza", 2**63 - 1)
