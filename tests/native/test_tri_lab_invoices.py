import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from tests.native.tri_lab import LabError
from tests.native.tri_lab_invoices import LabInvoices, _payment_script

_ADDRESS = "mipcBbFg9gMiCh81Kj8tqqdgoZub1ZJRfn"


def hash_number(value: int) -> str:
    return f"{value:064x}"


class ChainFixture:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.blocks: list[dict[str, Any]] = []
        self.enabled = True

    def check(self) -> None:
        if not self.enabled:
            raise LabError("Isolated chain unavailable")

    def new_address(self) -> str:
        return _ADDRESS

    def add_block(self, marker: int, payment: Decimal | None = None) -> str:
        height = len(self.blocks) + 1
        txid = hash_number(marker + 1000)
        txs = (
            []
            if payment is None
            else [
                {
                    "txid": txid,
                    "vin": [{"txid": hash_number(marker + 2000)}],
                    "vout": [{"value": payment, "n": 0, "scriptPubKey": {"asm": _payment_script(_ADDRESS)}}],
                }
            ]
        )
        self.blocks.append(
            {
                "hash": hash_number(marker),
                "height": height,
                "tx": txs,
                "previousblockhash": self.read("getblockhash", height - 1),
            }
        )
        return txid

    def read(self, method: str, *params: object) -> Any:
        if method == "getblockcount":
            return len(self.blocks)
        if method == "getblockhash":
            index = params[0]
            assert isinstance(index, int)
            return self.blocks[index - 1]["hash"] if index else hash_number(0)
        if method == "getblock":
            return next(block for block in self.blocks if block["hash"] == params[0])
        if method == "validateaddress":
            return {"isvalid": True, "ismine": True}
        raise AssertionError(method)


class TestLabInvoices(unittest.TestCase):
    def test_split_confirmation_restart_and_reorg(self) -> None:
        with TemporaryDirectory() as root:
            node = ChainFixture(Path(root))
            ledger = LabInvoices(node)
            request = ledger.add("1E+0")["request_id"]
            first = node.add_block(1, Decimal("0.25"))
            self.assertEqual(ledger.get(request)["sent_amount"], "0.250000")
            second = node.add_block(2, Decimal("0.75"))
            self.assertEqual(ledger.get(request)["status"], 7)
            node.add_block(3)
            paid = ledger.get(request)
            self.assertEqual(paid["status"], 3)
            self.assertEqual(paid["tx_amounts"], {first: "0.250000", second: "0.750000"})
            self.assertEqual(LabInvoices(node).get(request), paid)
            node.blocks = node.blocks[:1]
            node.add_block(12)
            node.add_block(13)
            self.assertEqual(ledger.get(request)["status"], 0)
            self.assertEqual(ledger.get(request)["tx_amounts"], {first: "0.250000"})
            node.enabled = False
            with self.assertRaises(LabError):
                ledger.get(request)

    def test_refuses_non_atomic_and_large_exponents(self) -> None:
        with TemporaryDirectory() as root:
            ledger = LabInvoices(ChainFixture(Path(root)))
            for value in ("0.0000001", "1E-100000000", "NaN", "11"):
                with self.subTest(value=value), self.assertRaises(LabError):
                    ledger.add(value)
