"""Offline unit tests; no daemon, keys, funds or external requests."""

import unittest
from decimal import Decimal
from hashlib import sha256

from api.ext.moneyformat import currency_table
from daemons.tri_maza_policy import MAZA, TRI


def address(version: int) -> str:
    payload = bytes([version]) + bytes(range(20))
    raw = payload + sha256(sha256(payload).digest()).digest()[:4]
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    number = int.from_bytes(raw, "big")
    encoded = ""
    while number:
        number, digit = divmod(number, 58)
        encoded = alphabet[digit] + encoded
    return "1" * (len(raw) - len(raw.lstrip(b"\0"))) + encoded


class InvoicePolicyTests(unittest.TestCase):
    def test_precision(self) -> None:
        self.assertEqual(TRI.parse_amount("0.000001"), 1)
        self.assertEqual(MAZA.parse_amount("0.00000001"), 1)
        self.assertEqual(TRI.parse_amount("12.345678"), 12_345_678)
        self.assertEqual(MAZA.parse_amount("12.34567890"), 1_234_567_890)

    def test_bitcart_preserves_atomic_invoice_precision(self) -> None:
        for policy in (TRI, MAZA):
            with self.subTest(policy=policy.ticker):
                amount = policy.format_amount(1)
                self.assertEqual(currency_table.get_divisibility(policy.ticker), policy.decimals)
                self.assertEqual(currency_table.format_decimal(policy.ticker.lower(), Decimal(amount)), amount)

    def test_exact_roundtrip(self) -> None:
        for policy in (TRI, MAZA):
            for atoms in (1, 10, 123_456_789, policy.max_invoice_atoms):
                with self.subTest(policy=policy.ticker, atoms=atoms):
                    self.assertEqual(policy.parse_amount(policy.format_amount(atoms)), atoms)

    def test_bad_amounts(self) -> None:
        for policy in (TRI, MAZA):
            for amount in (
                "0",
                "-1",
                "+1",
                "1e2",
                "0.0",
                "01",
                "1.",
                ".1",
                " 1",
                "1\n",
                "NaN",
                "Infinity",
                "１２",
                "9" * 100,
                None,
                1,
                1.2,
                "0." + "0" * policy.decimals + "1",
            ):
                with self.subTest(policy=policy.ticker, amount=amount), self.assertRaises(ValueError):
                    policy.parse_amount(amount)

    def test_limits(self) -> None:
        for policy in (TRI, MAZA):
            with self.assertRaises(ValueError):
                policy.format_amount(policy.max_invoice_atoms + 1)
            with self.assertRaises(ValueError):
                policy.format_amount(True)
        with self.assertRaises(ValueError):
            TRI.parse_amount("2222222.000001")
        with self.assertRaises(ValueError):
            MAZA.parse_amount("92233720368.54775808")

    def test_addresses(self) -> None:
        for policy, other in ((TRI, MAZA), (MAZA, TRI)):
            valid = address(policy.p2pkh)
            self.assertTrue(policy.validate_address(valid))
            self.assertFalse(policy.validate_address(address(other.p2pkh)))
            self.assertFalse(policy.validate_address(address(0)))
            self.assertFalse(policy.validate_address(address(111)))
            self.assertFalse(policy.validate_address(valid[:-1] + ("1" if valid[-1] != "1" else "2")))
            self.assertFalse(policy.validate_address(valid + " "))
            self.assertFalse(policy.validate_address("0" * 34))
            self.assertFalse(policy.validate_address(None))
        self.assertTrue(TRI.validate_address("TWrw4PfBWQkanfBfEVrAhLkhjyJaMQLNE6"))

    def test_p2sh_not_enabled(self) -> None:
        self.assertFalse(TRI.validate_address(address(28)))
        self.assertFalse(MAZA.validate_address(address(9)))

    def test_payment_uri(self) -> None:
        self.assertEqual(TRI.payment_uri(address(65), 1), f"Triangles:{address(65)}?amount=0.000001")
        self.assertEqual(MAZA.payment_uri(address(50), 1), f"maza:{address(50)}?amount=0.00000001")
        with self.assertRaises(ValueError):
            TRI.payment_uri(address(50), 1)
        with self.assertRaises(ValueError):
            MAZA.payment_uri(address(50), 0)


if __name__ == "__main__":
    unittest.main()
