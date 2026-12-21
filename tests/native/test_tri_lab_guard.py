import unittest

from tests.native.tri_lab import LabError, require_disposable_chain

_TRI_GENESIS = "7e7a6e4dd5fe895106fca912dfbacaeaf2a89e76c6a588df8ff96e0e18b96021"


class TestTriLabGuard(unittest.TestCase):
    def test_accepts_only_pinned_explicit_test_network_without_peers(self) -> None:
        info = {"testnet": True, "connections": 0}
        status = {"testnet": True, "isolated": True}
        require_disposable_chain(info, status, _TRI_GENESIS)
        cases = (
            ({**info, "testnet": False}, status, _TRI_GENESIS),
            ({**info, "connections": 1}, status, _TRI_GENESIS),
            ({**info, "connections": False}, status, _TRI_GENESIS),
            (info, {"testnet": True}, _TRI_GENESIS),
            (info, {"testnet": False, "isolated": True}, _TRI_GENESIS),
            (info, status, "0" * 64),
        )
        for node, mode, genesis in cases:
            with self.subTest(node=node, mode=mode, genesis=genesis), self.assertRaises(LabError):
                require_disposable_chain(node, mode, genesis)
