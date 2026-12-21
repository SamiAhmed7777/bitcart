"""Explicit native-only acceptance entry point; not collected as a unit test."""

import os
import sys
from decimal import Decimal
from pathlib import Path

from tests.native.tri_lab import TriLab


def main() -> None:
    executable = Path(os.environ["TRI_LAB_DAEMON"])
    with TriLab(executable) as lab:
        assert lab.read("getblockcount") == 0
        address = lab.new_address()
        assert lab.read("validateaddress", address)["ismine"] is True
        lab.mine(24)
        assert lab.read("getbalance") >= 2
        txid = lab.fund(address, Decimal("1.0"))
        payment_block = lab.mine(1)[0]
        confirmed = lab.read("getblock", payment_block)
        assert txid in confirmed["tx"]
        lab.restart()
        assert lab.read("getblockhash", 25) == payment_block
        assert lab.read("validateaddress", address)["ismine"] is True
        lab.fork(1)
        assert lab.read("getblockhash", 25) != payment_block
    sys.stdout.write("PASS: TRI isolated native payment, restart and competing fork; no Bitcart checkout claimed\n")


if __name__ == "__main__":
    main()
