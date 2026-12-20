"""Bitcart-shaped receive request methods (experimental, unregistered).

This is the protocol/service layer, not an enabled Bitcart network daemon.
A dedicated wallet alias is required; arbitrary xpubs, spending, Lightning,
fee quotes, and global wallet balances are deliberately unsupported.
"""

import re
import secrets
import time
from collections.abc import Callable
from decimal import Decimal
from typing import Any

from daemons.tri_maza_evidence import InvoiceEvidence
from daemons.tri_maza_node import InvoiceReservations, Reservation

PR_UNPAID = 0
PR_EXPIRED = 1
PR_PAID = 3
PR_UNCONFIRMED = 7
_REQUEST_ID = re.compile(r"req-[a-zA-Z0-9_-]{1,100}", re.ASCII)


class ReceiveProtocol:
    """A single-wallet, polling-only request interface."""

    def __init__(
        self,
        reservations: InvoiceReservations,
        wallet_alias: str,
        min_confirmations: int,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not isinstance(wallet_alias, str) or not wallet_alias.startswith("native:") or not 7 < len(wallet_alias) <= 128:
            raise ValueError("A dedicated native wallet alias is required")
        if type(min_confirmations) is not int or not 1 <= min_confirmations <= 100:
            raise ValueError("Invalid confirmations")
        self.reservations = reservations
        self.policy = reservations.policy
        self.wallet_alias = wallet_alias
        self.min_confirmations = min_confirmations
        self.clock = clock

    def _wallet(self, wallet: object) -> None:
        if wallet != self.wallet_alias:
            raise PermissionError("Wallet not loaded")

    def _amount(self, value: object) -> str:
        if type(value) is int:
            value = str(value)
        elif isinstance(value, Decimal):
            if not value.is_finite() or not 0 < value <= Decimal(self.policy.max_invoice_atoms).scaleb(-self.policy.decimals):
                raise ValueError("Invalid invoice amount")
            exponent = value.as_tuple().exponent
            if not isinstance(exponent, int) or exponent < -self.policy.decimals:
                raise ValueError("Excess precision")
            value = format(value, "f")
        if not isinstance(value, str):
            raise ValueError("Expected a bounded decimal string")
        self.policy.parse_amount(value)
        return value

    @staticmethod
    def _request_id(value: object) -> str:
        if not isinstance(value, str) or not _REQUEST_ID.fullmatch(value):
            raise ValueError("Invalid request ID")
        return value

    def add_request(
        self,
        amount: object,
        memo: str = "",
        expiration: object = 3600,
        force: object = False,
        *,
        wallet: object,
        request_id: object = None,
    ) -> dict[str, Any]:
        self._wallet(wallet)
        if force is not True and force is not False:
            raise ValueError("Invalid force parameter")
        if expiration is None:
            expiration = 0
        # SDK passes seconds; no silent truncation of fractional expiration.
        if type(expiration) is not int or not 0 <= expiration <= 86400 * 30:
            raise ValueError("Invalid invoice expiration")
        request_id = self._request_id(request_id if request_id is not None else "req-" + secrets.token_hex(16))
        record = self.reservations.reserve(
            request_id, self._amount(amount), self.min_confirmations, memo=memo, expiration_seconds=expiration
        )
        # Always poll the current evidence, including when an ID is retried.
        return self._export(record, self.reservations.inspect(record.invoice_id))

    def get_request(self, request_id: object, *, wallet: object) -> dict[str, Any]:
        self._wallet(wallet)
        request_id = self._request_id(request_id)
        record = self.reservations.get_record(request_id)
        return self._export(record, self.reservations.inspect(request_id))

    def recommended_fee(self, _target: object, *, wallet: object) -> None:
        self._wallet(wallet)
        return

    def validateaddress(self, address: object, *, wallet: object) -> bool:
        self._wallet(wallet)
        return self.policy.validate_address(address)

    def _format(self, atoms: int) -> str:
        # Outputs can exceed the invoice ceiling when a customer overpays.
        whole, fraction = divmod(atoms, 10**self.policy.decimals)
        return f"{whole}.{fraction:0{self.policy.decimals}d}"

    def _export(self, record: Reservation, evidence: InvoiceEvidence) -> dict[str, Any]:
        expires = record.created_at + record.expiration_seconds if record.expiration_seconds else 0
        if expires and self.clock() >= expires:
            # No trustworthy time-of-receipt evidence yet. Do not auto-fulfill
            # an expired invoice, even if confirmed funds are discovered later.
            status, status_str = PR_EXPIRED, "Expired; reconcile any observed funds"
        elif evidence.meets_confirmation_threshold:
            status, status_str = PR_PAID, "Paid"
        elif evidence.observed_atoms >= record.required_atoms:
            status, status_str = PR_UNCONFIRMED, "Awaiting confirmations"
        else:
            status, status_str = PR_UNPAID, "Unpaid"
        tx_amounts: dict[str, int] = {}
        for receipt in evidence.receipts:
            tx_amounts[receipt.txid] = tx_amounts.get(receipt.txid, 0) + receipt.atoms
        return {
            "id": record.invoice_id,
            "request_id": record.invoice_id,
            "address": record.address,
            "payment_address": record.address,
            "URI": self.policy.payment_uri(record.address, record.required_atoms),
            f"amount_{self.policy.ticker}": self._format(record.required_atoms),
            "sent_amount": self._format(evidence.observed_atoms),
            "confirmed_amount": self._format(evidence.confirmed_atoms),
            "message": record.memo,
            "timestamp": record.created_at,
            "expiration": expires,
            "status": status,
            "status_str": status_str,
            "tx_hashes": list(tx_amounts),
            "tx_amounts": {txid: self._format(atoms) for txid, atoms in tx_amounts.items()},
            "confirmations": min((r.confirmations for r in evidence.receipts), default=0),
            "is_lightning": False,
        }
