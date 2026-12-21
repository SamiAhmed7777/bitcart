"""RPC-contract fixtures only; no live blockchain or funds."""

import copy
import unittest
from decimal import Decimal
from typing import Any, NoReturn

from daemons.tri_maza_evidence import GENESIS, EvidenceError, FullNodeEvidence, InvoiceEvidence, RpcCallable
from daemons.tri_maza_policy import MAZA, TRI, CoinPolicy
from tests.test_tri_maza_policy import address


def h(n: int) -> str:
    return f"{n:064x}"


class Node:
    def __init__(self, policy: CoinPolicy) -> None:
        self.policy = policy
        self.genesis = GENESIS[policy.ticker]
        self.chain = "main"
        self.headers = 2
        self.tip_reads = 0
        self.change_tip = False
        payload = bytes(range(20)).hex()
        self.script = {"type": "pubkeyhash", "asm": f"OP_DUP OP_HASH160 {payload} OP_EQUALVERIFY OP_CHECKSIG"}
        if policy == MAZA:
            self.script["hex"] = "76a914" + payload + "88ac"
        self.blocks: dict[int, dict[str, Any]] = {
            1: {
                "hash": h(1),
                "height": 1,
                "previousblockhash": self.genesis,
                "tx": [self.tx(10, "1.25", "0.25"), self.tx(11, "99", coinbase=True)],
            },
            2: {"hash": h(2), "height": 2, "previousblockhash": h(1), "tx": [self.tx(12, "0.75")]},
        }

    def tx(self, txid: int, *amounts: str, coinbase: bool = False) -> dict[str, Any]:
        return {
            "txid": h(txid),
            "vin": [{"coinbase": "00"} if coinbase else {"txid": h(99), "vout": 1}],
            "vout": [{"n": i, "value": Decimal(a), "scriptPubKey": copy.deepcopy(self.script)} for i, a in enumerate(amounts)],
        }

    def __call__(self, method: str, *args: Any) -> Any:
        if method == "getblockchaininfo":
            self.tip_reads += 1
            tip = h(99) if self.change_tip and self.tip_reads > 1 else self.blocks[2]["hash"]
            info = {"chain": self.chain, "blocks": 2, "headers": self.headers, "bestblockhash": tip}
            if self.policy == MAZA:
                info["initialblockdownload"] = False
            return info
        if method == "getblockhash":
            return self.genesis if args[0] == 0 else self.blocks[args[0]]["hash"]
        if method == "getblock":
            assert args[1] == 2
            return next(b for b in self.blocks.values() if b["hash"] == args[0])
        raise AssertionError(method)


class NodeEvidenceTests(unittest.TestCase):
    def scan(self, policy: CoinPolicy, node: RpcCallable, amount: str = "2", conf: int = 2, start: int = 1) -> InvoiceEvidence:
        return FullNodeEvidence(policy, node).scan(address(policy.p2pkh), policy.parse_amount(amount), start, conf)

    def test_partial_and_multiple_outputs(self) -> None:
        for policy in (TRI, MAZA):
            node = Node(policy)
            result = self.scan(policy, node)
            self.assertEqual(result.observed_atoms, policy.parse_amount("2.25"))
            self.assertEqual(result.confirmed_atoms, policy.parse_amount("1.5"))
            self.assertFalse(result.meets_confirmation_threshold)
            self.assertEqual(len(result.receipts), 3)
            self.assertTrue(self.scan(policy, node, conf=1).meets_confirmation_threshold)

    def test_reorg_recomputes_confirmation(self) -> None:
        for policy in (TRI, MAZA):
            node = Node(policy)
            self.assertTrue(self.scan(policy, node, conf=1).meets_confirmation_threshold)
            node.blocks[2]["hash"] = h(22)
            node.blocks[2]["tx"] = [node.tx(98, "0.1")]
            self.assertFalse(self.scan(policy, node, conf=1).meets_confirmation_threshold)

    def test_wrong_network_same_genesis(self) -> None:
        n = Node(TRI)
        n.chain = "test"
        with self.assertRaises(EvidenceError):
            self.scan(TRI, n)
        n.chain = "main"
        n.genesis = GENESIS["MAZA"]
        with self.assertRaises(EvidenceError):
            self.scan(TRI, n)

    def test_incomplete_and_changed_chain(self) -> None:
        n = Node(MAZA)
        n.headers = 3
        with self.assertRaises(EvidenceError):
            self.scan(MAZA, n)
        n.headers = 2
        n.tip_reads = 0
        n.change_tip = True
        with self.assertRaises(EvidenceError):
            self.scan(MAZA, n)

    def test_maza_requires_explicit_false_sync_flag(self) -> None:
        node = Node(MAZA)

        def altered_rpc(method: str, *args: Any) -> Any:
            response = node(method, *args)
            if method == "getblockchaininfo":
                response.pop("initialblockdownload")
                response.update(replacement)
            return response

        for replacement in ({}, {"initialblockdownload": None}, {"initialblockdownload": 0}, {"initialblockdownload": True}):
            with self.subTest(replacement=replacement), self.assertRaisesRegex(EvidenceError, "incomplete synchronization"):
                self.scan(MAZA, altered_rpc)
        self.assertTrue(self.scan(MAZA, node, conf=1).meets_confirmation_threshold)
        self.assertTrue(self.scan(TRI, Node(TRI), conf=1).meets_confirmation_threshold)

    def test_no_double_counting(self) -> None:
        n = Node(TRI)
        n.blocks[2]["tx"].append(n.blocks[1]["tx"][0])
        with self.assertRaises(EvidenceError):
            self.scan(TRI, n)

    def test_generated_and_unrelated_outputs(self) -> None:
        n = Node(TRI)
        stake = n.tx(20, "0", "20")
        stake["vout"][0]["scriptPubKey"] = {"asm": "", "type": "nonstandard"}
        n.blocks[2]["tx"].append(stake)
        n.blocks[2]["tx"][0]["vout"][0]["scriptPubKey"]["asm"] = "OP_RETURN"
        self.assertEqual(self.scan(TRI, n, conf=1).observed_atoms, TRI.parse_amount("1.5"))

    def test_reject_float_and_excess_precision(self) -> None:
        n = Node(MAZA)
        output = n.blocks[2]["tx"][0]["vout"][0]
        for invalid in (0.75, Decimal("0.123456789"), Decimal("NaN"), Decimal("-1")):
            output["value"] = invalid
            with self.assertRaises(EvidenceError):
                self.scan(MAZA, n)

    def test_disconnected_and_malformed(self) -> None:
        def broken(*args: object) -> NoReturn:
            raise TimeoutError

        with self.assertRaises(EvidenceError):
            self.scan(TRI, broken)
        n = Node(MAZA)
        del n.blocks[2]["tx"][0]["vout"][0]["scriptPubKey"]["hex"]
        with self.assertRaises(EvidenceError):
            self.scan(MAZA, n)

    def test_scan_limits(self) -> None:
        n = Node(TRI)
        with self.assertRaises(ValueError):
            self.scan(TRI, n, conf=0)
        with self.assertRaises(EvidenceError):
            self.scan(TRI, n, start=4)
        self.assertEqual(self.scan(TRI, n, start=3).observed_atoms, 0)

    def test_wrong_previous_block(self) -> None:
        n = Node(MAZA)
        n.blocks[2]["previousblockhash"] = h(44)
        with self.assertRaises(EvidenceError):
            self.scan(MAZA, n)


if __name__ == "__main__":
    unittest.main()
