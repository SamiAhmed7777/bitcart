"""Bitcart request-contract fixtures; no SDK registration or live chain."""

import sqlite3
import unittest
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from daemons.tri_maza_evidence import EvidenceError
from daemons.tri_maza_node import InvoiceReservations
from daemons.tri_maza_policy import MAZA, TRI, CoinPolicy
from daemons.tri_maza_protocol import PR_EXPIRED, PR_PAID, PR_UNCONFIRMED, PR_UNPAID, ReceiveProtocol
from tests.test_tri_maza_evidence import h
from tests.test_tri_maza_node import NativeFixture


class ProtocolTests(unittest.TestCase):
    def setup_protocol(
        self, directory: str, policy: CoinPolicy, confirmations: int = 1, clock: Callable[[], float] = lambda: 1
    ) -> tuple[NativeFixture, Path, ReceiveProtocol]:
        node = NativeFixture(policy)
        path = Path(directory) / "requests.db"
        reservations = InvoiceReservations(path, policy, node)
        protocol = ReceiveProtocol(reservations, "native:merchant", confirmations, clock=clock)
        return node, path, protocol

    def test_bitcart_checkout_fields_and_precision(self) -> None:
        for policy in (TRI, MAZA):
            with TemporaryDirectory() as directory:
                node, _, protocol = self.setup_protocol(directory, policy)
                request = protocol.add_request(Decimal("0.75"), memo="order", expiration=900, wallet="native:merchant")
                self.assertEqual(request["status"], PR_PAID)
                self.assertEqual(request[f"amount_{policy.ticker}"], policy.format_amount(policy.parse_amount("0.75")))
                self.assertEqual(request["sent_amount"], request[f"amount_{policy.ticker}"])
                self.assertEqual(request["URI"], policy.payment_uri(request["address"], policy.parse_amount("0.75")))
                self.assertEqual(request["request_id"], request["id"])
                self.assertEqual(request["message"], "order")
                self.assertEqual(request["expiration"] - request["timestamp"], 900)
                self.assertEqual(request["tx_hashes"], [h(12)])
                self.assertEqual(request["tx_amounts"][h(12)], request["sent_amount"])
                self.assertFalse(request["is_lightning"])

    def test_partial_unconfirmed_reorg(self) -> None:
        for policy in (TRI, MAZA):
            with TemporaryDirectory() as directory:
                node, _, protocol = self.setup_protocol(directory, policy, confirmations=2)
                request = protocol.add_request("1", wallet="native:merchant")
                self.assertEqual(request["status"], PR_UNPAID)
                node.blocks[2]["tx"].append(node.tx(13, "0.25"))
                request = protocol.get_request(request["id"], wallet="native:merchant")
                self.assertEqual(request["status"], PR_UNCONFIRMED)
                self.assertEqual(request["confirmed_amount"], protocol._format(0))
                node.blocks[2]["hash"] = h(42)
                node.blocks[2]["tx"] = [node.tx(14, "0.1")]
                self.assertEqual(protocol.get_request(request["id"], wallet="native:merchant")["status"], PR_UNPAID)

    def test_restart_and_idempotent_metadata(self) -> None:
        with TemporaryDirectory() as directory:
            node, path, protocol = self.setup_protocol(directory, MAZA)
            request = protocol.add_request("1", "order", 3600, wallet="native:merchant", request_id="req-order")
            reopened = ReceiveProtocol(InvoiceReservations(path, MAZA, node), "native:merchant", 1, clock=lambda: 1)
            result = reopened.add_request("1.00", "order", 3600, wallet="native:merchant", request_id="req-order")
            self.assertEqual(request, result)
            self.assertEqual(node.calls, 1)
            with self.assertRaises(ValueError):
                reopened.add_request("1", "changed", 3600, wallet="native:merchant", request_id="req-order")

    def test_expired_funds_require_manual_reconciliation(self) -> None:
        with TemporaryDirectory() as directory:
            _, _, protocol = self.setup_protocol(directory, TRI)
            request = protocol.add_request("0.75", expiration=60, wallet="native:merchant")
            protocol.clock = lambda: request["expiration"]
            request = protocol.get_request(request["request_id"], wallet="native:merchant")
            self.assertEqual(request["status"], PR_EXPIRED)
            self.assertEqual(request["confirmed_amount"], "0.750000")

    def test_invalid_wallet_amount_and_expiration(self) -> None:
        with TemporaryDirectory() as directory:
            node, _, protocol = self.setup_protocol(directory, TRI)
            with self.assertRaises(PermissionError):
                protocol.add_request("1", wallet="unrecognized")
            for amount in (1.2, Decimal("1e-7"), Decimal("NaN"), "0", True):
                with self.assertRaises(ValueError):
                    protocol.add_request(amount, wallet="native:merchant")
            for expire in (True, -1, 1.2):
                with self.assertRaises(ValueError):
                    protocol.add_request("1", expiration=expire, wallet="native:merchant")
            self.assertEqual(node.calls, 0)
            fee_method: Callable[..., object] = protocol.recommended_fee
            self.assertIsNone(fee_method(2, wallet="native:merchant"))
            with self.assertRaises(ValueError):
                protocol.get_request("invalid", wallet="native:merchant")

    def test_node_failure_not_unpaid(self) -> None:
        with TemporaryDirectory() as directory:
            node, _, protocol = self.setup_protocol(directory, MAZA)
            request = protocol.add_request("1", wallet="native:merchant")
            node.chain = "test"
            with self.assertRaises(EvidenceError):
                protocol.get_request(request["request_id"], wallet="native:merchant")

    def test_legacy_db_preserves_reserved_address(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "legacy.db"
            node = NativeFixture(TRI)
            with sqlite3.connect(path) as db:
                db.execute(
                    "CREATE TABLE reservations (invoice_id TEXT, coin TEXT, address TEXT, required_atoms INTEGER, "
                    "min_confirmations INTEGER, start_height INTEGER, PRIMARY KEY(coin, invoice_id), UNIQUE(coin,address))"
                )
                db.execute(
                    "INSERT INTO reservations VALUES (?, ?, ?, ?, ?, ?)", ("req-old", "TRI", node.result, 1000000, 1, 2)
                )
            repo = InvoiceReservations(path, TRI, node)
            self.assertEqual(repo.get_record("req-old").address, node.result)
            self.assertEqual(repo.get_record("req-old").created_at, 0)
            with self.assertRaises(EvidenceError):
                repo.reserve("req-new", "1", 1)


if __name__ == "__main__":
    unittest.main()
