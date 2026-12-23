"""Explicit native-only acceptance entry point; not collected as a unit test."""

import os
import sys
from decimal import Decimal
from pathlib import Path

from tests.native.tri_lab import TriLab
from tests.native.tri_lab_invoices import LabInvoices


def main() -> None:
    executable = Path(os.environ["TRI_LAB_DAEMON"])
    with TriLab(executable) as lab:
        assert lab.read("getblockcount") == 0
        lab.mine(24)
        assert lab.read("getbalance") >= 2
        ledger = LabInvoices(lab)
        invoice = ledger.add(Decimal("1.0"))
        address, request_id = invoice["address"], invoice["request_id"]
        assert invoice["status"] == 0 and invoice["sent_amount"] == "0.000000"
        first = lab.fund(address, Decimal("0.25"))
        lab.mine(1)
        partial = ledger.get(request_id)
        assert partial["status"] == 0 and partial["sent_amount"] == "0.250000"
        second = lab.fund(address, Decimal("0.75"))
        payment_block = lab.mine(1)[0]
        pending = ledger.get(request_id)
        assert pending["status"] == 7 and pending["confirmed_amount"] == "0.250000"
        lab.mine(1)
        settled = ledger.get(request_id)
        assert settled["status"] == 3 and settled["sent_amount"] == "1.000000"
        assert settled["tx_amounts"] == {first: "0.250000", second: "0.750000"}
        assert ledger.get(request_id) == settled
        lab.restart()
        assert lab.read("getblockhash", 26) == payment_block
        reopened = LabInvoices(lab)
        assert reopened.get(request_id) == settled
        lab.fork(2)
        assert lab.read("getblockhash", 26) != payment_block
        replaced = reopened.get(request_id)
        assert replaced["status"] == 0 and replaced["tx_amounts"] == {first: "0.250000"}
    sys.stdout.write("PASS: TRI split payment, persisted invoice and native reorg; not Bitcart checkout\n")


if __name__ == "__main__":
    main()
