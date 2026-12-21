"""Authenticated, receive-only Bitcart RPC adapter for an injected lab protocol.

Run only in a disposable lab. There is intentionally no CLI, public listener,
production configuration, wallet import, spend RPC, or payment event emitter.
"""

import asyncio
from decimal import Decimal
from inspect import signature
from json import JSONDecodeError, loads
from re import fullmatch

from base import BaseDaemon
from utils import JsonResponse, rpc

from daemons.tri_maza_evidence import EvidenceError
from daemons.tri_maza_node import NodeError
from daemons.tri_maza_protocol import ReceiveProtocol


class RequestNotFound(Exception):
    """The scoped reservation does not exist."""


class NativeReceiveDaemon(BaseDaemon):
    """Expose the existing polling contract through Bitcart's authenticated router."""

    BASE_SPEC_FILE = ""
    DEFAULT_PORT = 0  # This lab adapter always requires an explicit port.

    def __init__(self, protocol: ReceiveProtocol, *, login: str, password: str, port: int):
        self.protocol = protocol
        self.name = protocol.policy.ticker.upper()
        if self.name not in ("TRI", "MAZA"):
            raise ValueError("Unsupported native receive currency")
        if (
            not isinstance(login, str)
            or not login.isascii()
            or not login.isalnum()
            or not isinstance(password, str)
            or not password.isascii()
            or not password.isalnum()
            or len(password) < 32
        ):
            raise ValueError("Explicit lab credentials required")
        if type(port) is not int or not 1024 <= port <= 65535:
            raise ValueError("Invalid lab port")
        self._settings = login, password, port
        super().__init__()

    def load_env(self):
        # Do not inherit a wildcard bind or the stock Electrum credentials.
        self.LOGIN, self.PASSWORD, self.PORT = self._settings
        self.HOST = "127.0.0.1"
        self.VERBOSE = False

    def load_spec(self):
        self.spec = {
            "capabilities": {"lightning": False},
            "version": "0.1.0",
            "exceptions": {
                "-32000": {"exc_name": "WalletNotLoadedError", "docstring": "Wallet not loaded"},
                "-32003": {"exc_name": "RequestNotFoundError", "docstring": "Request not found"},
            },
        }

    async def get_handle_request_params(self, request):
        # Keep fractional invoice amounts exact through JSON decoding.
        class DecimalRequest:
            async def json(self):
                value = await request.json(loads=lambda body: loads(body, parse_float=Decimal))
                if not isinstance(value, dict) or not isinstance(value.get("params", []), list | dict):
                    raise JSONDecodeError("Invalid JSON-RPC object", "", 0)
                return value

        return await super().get_handle_request_params(DecimalRequest())

    def parse_xpub(self, xpub):
        if not isinstance(xpub, str | dict | type(None)):
            return None, None, {"invalid_wallet": True}
        if isinstance(xpub, dict) and not isinstance(xpub.get("xpub"), str | type(None)):
            return None, None, {"invalid_wallet": True}
        return super().parse_xpub(xpub)

    async def execute_method(self, req_id, req_method, xpub, contract, extra_params, req_args, req_kwargs):
        def fail(code, message):
            return JsonResponse(id=req_id, code=code, error=message).send()

        method = self.supported_methods.get(req_method) if isinstance(req_method, str) else None
        if method is None:
            return fail(-32601, "Procedure not found")
        if contract is not None or extra_params:
            return fail(-32602, "Unsupported wallet options")
        if xpub is not None and xpub != self.protocol.wallet_alias:
            return fail(-32000, "Wallet not loaded")
        if method.requires_wallet and xpub is None:
            return fail(-32000, "Wallet not loaded")
        if method.requires_wallet:
            req_kwargs["wallet"] = xpub
        try:
            signature(method).bind(*req_args, **req_kwargs)
        except TypeError:
            return fail(-32602, "Invalid parameters")
        try:
            result = await asyncio.to_thread(method, *req_args, **req_kwargs)
        except PermissionError:
            return fail(-32000, "Wallet not loaded")
        except RequestNotFound:
            return fail(-32003, "Request not found")
        except (NodeError, EvidenceError, OSError, KeyError):
            return fail(-32603, "Native evidence unavailable")
        except ValueError:
            return fail(-32602, "Invalid parameters")
        return JsonResponse(id=req_id, result=result).send()

    @rpc(requires_wallet=True)
    def add_request(self, amount, memo="", expiry=3600, force=False, *, wallet, request_id=None):
        # The Bitcart SDK serializes Decimal using str(), including MAZA's
        # smallest unit as "1E-8". Interpret only bounded canonical SDK
        # exponent strings; the receive protocol still checks exact precision.
        if isinstance(amount, str) and len(amount) <= 32 and fullmatch(r"[0-9]+(?:\.[0-9]+)?E[+-][0-9]{1,2}", amount):
            decoded = Decimal(amount)
            if str(decoded) != amount:
                raise ValueError("Non-canonical SDK amount")
            amount = decoded
        return self.protocol.add_request(
            amount, memo, 0 if expiry is None else expiry, force, wallet=wallet, request_id=request_id
        )

    @rpc(requires_wallet=True)
    def get_request(self, request_id, *, wallet):
        try:
            return self.protocol.get_request(request_id, wallet=wallet)
        except KeyError as exc:
            raise RequestNotFound from exc

    @rpc(requires_wallet=True)
    def recommended_fee(self, target, *, wallet):
        return self.protocol.recommended_fee(target, wallet=wallet)

    @rpc
    def validateaddress(self, address):
        return self.protocol.validateaddress(address, wallet=self.protocol.wallet_alias)

    @rpc
    def validatekey(self, key):
        # Bitcart calls this method when saving a wallet. This adapter accepts
        # only its configured wallet alias, never a seed, xpub or private key.
        return isinstance(key, str) and key == self.protocol.wallet_alias
