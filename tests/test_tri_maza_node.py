"""Local loopback HTTP and durable SQLite tests; node responses are fixtures."""

import base64
import json
import unittest
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from typing import Any, cast

from daemons.tri_maza_evidence import EvidenceError
from daemons.tri_maza_node import InvoiceReservations, LoopbackRPC, NodeError
from daemons.tri_maza_policy import MAZA, TRI, CoinPolicy
from tests.test_tri_maza_evidence import Node
from tests.test_tri_maza_policy import address


class NativeFixture(Node):
    def __init__(self, policy: CoinPolicy) -> None:
        super().__init__(policy)
        self.calls = 0
        self.owned = True
        self.result = address(policy.p2pkh)

    def __call__(self, method: str, *args: Any) -> Any:
        if method == "getnewaddress":
            assert args == (("", "legacy") if self.policy == MAZA else ())
            self.calls += 1
            return self.result
        if method == "validateaddress":
            return {"isvalid": True, "ismine": self.owned}
        return super().__call__(method, *args)


class ReservationTests(unittest.TestCase):
    def test_restart_idempotency_and_conflict(self) -> None:
        for policy in (TRI, MAZA):
            with TemporaryDirectory() as tmp:
                db = Path(tmp) / "invoice.db"
                node = NativeFixture(policy)
                first = InvoiceReservations(db, policy, node).reserve("order-1", "1.25", 2)
                second = InvoiceReservations(db, policy, node).reserve("order-1", "1.250", 2)
                self.assertEqual(first, second)
                self.assertEqual(node.calls, 1)
                with self.assertRaises(ValueError):
                    InvoiceReservations(db, policy, node).reserve("order-1", "2", 2)
                with self.assertRaises(EvidenceError):
                    InvoiceReservations(db, policy, node).reserve("order-2", "1", 1)

    def test_wrong_net_and_no_ownership(self) -> None:
        with TemporaryDirectory() as tmp:
            n = NativeFixture(TRI)
            ledger = InvoiceReservations(Path(tmp) / "db", TRI, n)
            n.chain = "test"
            with self.assertRaises(EvidenceError):
                ledger.reserve("order", "1", 1)
            self.assertEqual(n.calls, 0)
            n.chain = "main"
            n.owned = False
            with self.assertRaises(EvidenceError):
                ledger.reserve("order", "1", 1)
            with self.assertRaises(KeyError):
                ledger.inspect("order")
            n.owned = True
            n.result = address(MAZA.p2pkh)
            with self.assertRaises(EvidenceError):
                ledger.reserve("order", "1", 1)

    def test_scan_after_restart(self) -> None:
        with TemporaryDirectory() as tmp:
            n = NativeFixture(MAZA)
            db = Path(tmp) / "db"
            InvoiceReservations(db, MAZA, n).reserve("order", "0.75", 1)
            reopened = InvoiceReservations(db, MAZA, n)
            evidence = reopened.inspect("order")
            self.assertTrue(evidence.meets_confirmation_threshold)
            self.assertEqual(evidence.confirmed_atoms, MAZA.parse_amount("0.75"))
            n.owned = False
            with self.assertRaises(EvidenceError):
                reopened.inspect("order")


class FixtureHTTPServer(ThreadingHTTPServer):
    seen: list[dict[str, Any]]
    auth: str | None
    mode: str


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args: object) -> None:
        pass

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        server = cast(FixtureHTTPServer, self.server)
        server.seen.append(body)
        server.auth = self.headers.get("Authorization")
        mode = server.mode
        if mode == "redirect":
            self.send_response(302)
            self.send_header("Location", "/other")
            self.end_headers()
            return
        if mode == "wrong_id":
            body["id"] = "wrong"
        payload = ('{"result":0.00000001,"error":null,"id":' + json.dumps(body["id"]) + "}").encode()
        if mode == "duplicate":
            payload = payload.replace(b'"error":null', b'"error":null,"error":null')
        if mode == "rpc_error":
            payload = payload.replace(b'"error":null', b'"error":{"code":-1}')
        self.send_response(200)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class TransportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server = FixtureHTTPServer(("127.0.0.1", 0), Handler)
        self.server.seen = []
        self.server.mode = "ok"
        self.worker = Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.worker.join)
        self.addCleanup(self.server.shutdown)
        self.rpc = LoopbackRPC(self.server.server_port, "fixture", "fixture-password")

    def test_auth_exact_decimal_and_method(self) -> None:
        self.assertEqual(self.rpc("getblockhash", 0), Decimal("0.00000001"))
        self.assertEqual(self.server.seen[0]["params"], [0])
        self.assertEqual(self.server.auth, "Basic " + base64.b64encode(b"fixture:fixture-password").decode())
        with self.assertRaises(ValueError):
            self.rpc("sendrawtransaction", "unused")
        self.assertEqual(len(self.server.seen), 1)

    def test_reject_invalid_response_without_retry(self) -> None:
        for mode in ("redirect", "wrong_id", "duplicate", "rpc_error"):
            self.server.mode = mode
            before = len(self.server.seen)
            with self.assertRaises(NodeError):
                self.rpc("getblockchaininfo")
            self.assertEqual(len(self.server.seen), before + 1)


if __name__ == "__main__":
    unittest.main()
