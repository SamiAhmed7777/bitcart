"""Explicit isolated test through Bitcart's actual API and worker."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import signal
import sys
import tempfile
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from aiohttp import web

from api import constants
from api.settings import Settings
from daemons.maza_receive.ledger import NativeInvoices
from daemons.maza_receive.node import NativeNode
from daemons.maza_receive.service import WS_READY, create_app
from tests.helper import create_store
from tests.native.maza_lab import MazaLab, require_isolated_namespace

if TYPE_CHECKING:
    from httpx import AsyncClient

pytestmark = pytest.mark.anyio


@dataclass(frozen=True)
class CheckoutLab:
    node: MazaLab
    app: web.Application
    port: int
    login: str
    password: str

    async def wait_for_worker(self, process: asyncio.subprocess.Process) -> None:
        async with asyncio.timeout(15):
            while not self.app[WS_READY].is_set():
                assert process.returncode is None, "Bitcart worker exited before connecting"
                await asyncio.sleep(0.1)


@pytest.fixture(scope="session")
async def maza_funded_lab(anyio_backend: tuple[str, dict[str, Any]]) -> AsyncIterator[CheckoutLab]:
    require_isolated_namespace()
    executable = Path(os.environ["MAZA_LAB_DAEMON"])
    node = await asyncio.to_thread(MazaLab, executable)
    runner = None
    try:
        await asyncio.to_thread(node.start)
        await asyncio.to_thread(node.mine, 101)
        assert node.read("getbalance") >= 2
        login = "mazalab"
        password = secrets.token_hex(32)
        native = NativeNode(node.root, "regtest", node.port, "lab", node.password)
        invoices = await asyncio.to_thread(NativeInvoices, native, "native:fixture", 140)
        app = create_app(invoices, login, password)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        ((_, port),) = runner.addresses
        yield CheckoutLab(node, app, port, login, password)
    finally:
        if runner is not None:
            await runner.cleanup()
        await asyncio.to_thread(node.close)


@pytest.fixture(scope="session")
async def renderer_socket(anyio_backend: tuple[str, dict[str, Any]]) -> AsyncIterator[str]:
    # CI builds this exact renderer before closing the lab's network namespace.
    require_isolated_namespace()
    executable = Path("renderer/target/debug/bitcart-renderer").resolve()
    if not executable.is_file() or not os.access(executable, os.X_OK):
        raise RuntimeError("The isolated MAZA checkout needs the prebuilt Bitcart renderer")
    with tempfile.TemporaryDirectory(prefix="maza-renderer-") as directory:
        destination = str(Path(directory) / "renderer.sock")
        process = await asyncio.create_subprocess_exec(
            str(executable), env={**os.environ, "RENDERER_SOCKET": destination, "RENDERER_WORKERS": "1"}
        )
        try:
            async with asyncio.timeout(10):
                while not Path(destination).is_socket():
                    if process.returncode is not None:
                        raise RuntimeError("Bitcart renderer exited before opening its socket")
                    await asyncio.sleep(0.02)
            yield destination
        finally:
            if process.returncode is None:
                process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=5)
            except TimeoutError:
                process.kill()
                await process.wait()


@pytest.fixture(scope="session")
def settings(tmp_path_factory: pytest.TempPathFactory, renderer_socket: str, maza_funded_lab: CheckoutLab) -> Settings:
    datadir = tmp_path_factory.mktemp("maza-data")
    # The production worker loads its cached plugin schema before starting coin
    # processing. Seed a bounded empty test schema so the loopback-only namespace
    # never attempts the marketplace URL.
    (datadir / "plugins_schema.json").write_text(
        json.dumps(
            {
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                "$id": constants.PLUGINS_SCHEMA_URL,
                "type": "object",
            }
        ),
        encoding="utf-8",
    )
    os.environ.update(
        BITCART_ENV="testing",
        BITCART_CRYPTOS="maza",
        MAZA_HOST="127.0.0.1",
        MAZA_PORT=str(maza_funded_lab.port),
        MAZA_LOGIN=maza_funded_lab.login,
        MAZA_PASSWORD=maza_funded_lab.password,
        MAZA_NETWORK="regtest",
        MAZA_LIGHTNING="false",
        BITCART_DATADIR=str(datadir),
        RENDERER_SOCKET=renderer_socket,
        RENDERER_TIMEOUT="5",
    )
    return Settings()


@asynccontextmanager
async def actual_worker(lab: CheckoutLab) -> AsyncGenerator[None, None]:
    process = await asyncio.create_subprocess_exec(sys.executable, "worker.py")
    try:
        await lab.wait_for_worker(process)
        yield
    finally:
        if process.returncode is None:
            process.send_signal(signal.SIGINT)
        try:
            await asyncio.wait_for(process.wait(), 10)
        except TimeoutError:
            process.kill()
            await asyncio.wait_for(process.wait(), 5)
            raise
        async with asyncio.timeout(10):
            while lab.app[WS_READY].is_set():
                await asyncio.sleep(0.05)


async def wait_status(
    client: AsyncClient, invoice_id: str, expected: str, amount: Decimal, *, allow_complete: bool = False
) -> dict[str, Any]:
    async with asyncio.timeout(30):
        while True:
            result = await client.get(f"/invoices/{invoice_id}")
            assert result.status_code == 200, result.text
            observed = result.json()
            if observed["status"] == expected and Decimal(str(observed["sent_amount"] or 0)) == amount:
                return observed
            if expected != "complete" and not allow_complete:
                assert observed["status"] != "complete", observed
            await asyncio.sleep(0.25)
    raise AssertionError("No matching invoice state")


async def test_maza_native_checkout(client: AsyncClient, token: str, maza_funded_lab: CheckoutLab) -> None:
    lab = maza_funded_lab
    async with actual_worker(lab):
        store = await create_store(client, token, custom_wallet_attrs={"currency": "maza", "xpub": "native:fixture"})
        changed = await client.patch(
            f"/stores/{store['id']}/checkout_settings",
            json={"transaction_speed": 2, "underpaid_percentage": 0, "include_network_fee": False},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert changed.status_code == 200, changed.text
        precision = await client.post("/invoices", json={"price": "0.12345678", "currency": "MAZA", "store_id": store["id"]})
        assert precision.status_code == 200, precision.text
        assert Decimal(str(precision.json()["payments"][0]["amount"])) == Decimal("0.12345678")
        created = await client.post("/invoices", json={"price": "1.00000000", "currency": "MAZA", "store_id": store["id"]})
        assert created.status_code == 200, created.text
        invoice = created.json()
        assert invoice["status"] == "pending" and len(invoice["payments"]) == 1
        method = invoice["payments"][0]
        assert method["currency"].lower() == "maza"
        assert Decimal(str(method["amount"])) == Decimal("1.00000000")
        address = method["payment_address"]
        first = await asyncio.to_thread(lab.node.fund, address, Decimal("0.25"))
        await asyncio.to_thread(lab.node.mine, 2)
        await wait_status(client, invoice["id"], "pending", Decimal("0.25"))

    # The second receipt is validated once while the real worker is down. It
    # must recover that one-confirmation payment after reconnect.
    second = await asyncio.to_thread(lab.node.fund, address, Decimal("0.75"))
    await asyncio.to_thread(lab.node.mine, 1)
    async with actual_worker(lab):
        paid = await wait_status(client, invoice["id"], "paid", Decimal("1"))
        assert len(paid["tx_hashes"]) == 2 and set(paid["tx_hashes"]) == {first, second}

    # Replace the payment block while the worker is down. On reconnect the actual
    # payment processor must roll its persisted database row back to the surviving
    # partial receipt, not retain a fixture-only or stale complete result.
    await asyncio.to_thread(lab.node.mine, 2)
    await asyncio.to_thread(lab.node.fork, 3)
    async with actual_worker(lab):
        rolled_back = await wait_status(client, invoice["id"], "pending", Decimal("0.25"))
        assert rolled_back["tx_hashes"] == [first]

        # MAZA regtest returns the disconnected payment to its mempool. Mine it again
        # through ordinary native validation and require the worker/database to
        # progress from paid to complete at the configured two confirmations.
        await asyncio.to_thread(lab.node.mine, 1)
        await wait_status(client, invoice["id"], "paid", Decimal("1"))
        await asyncio.to_thread(lab.node.mine, 1)
        settled = await wait_status(client, invoice["id"], "complete", Decimal("1"))
        assert len(settled["tx_hashes"]) == 2 and set(settled["tx_hashes"]) == {first, second}

    # A native-node restart must not change the completed API/database receipt.
    await asyncio.to_thread(lab.node.restart)
    reread = await wait_status(client, invoice["id"], "complete", Decimal("1"))
    assert reread["tx_hashes"] == settled["tx_hashes"]

    # Reorganize a completed invoice while no payment worker is running.
    # Previously complete invoices were excluded from reconnect reconciliation.
    await asyncio.to_thread(lab.node.fork, 2)
    async with actual_worker(lab):
        flagged = await wait_status(client, invoice["id"], "invalid", Decimal("0.25"), allow_complete=True)
        assert flagged["exception_status"] == "failed_confirm"
        assert flagged["tx_hashes"] == [first]
        assert flagged["paid_date"] == settled["paid_date"]
        # A recovered payment is not a new order. Do not replay fulfillment.
        await asyncio.to_thread(lab.node.mine, 2)
        await asyncio.sleep(2)
        result = await client.get(f"/invoices/{invoice['id']}")
        assert result.status_code == 200, result.text
        assert result.json()["status"] == "invalid"
        assert result.json()["paid_date"] == settled["paid_date"]

        # Independent exact-payment invoice remains able to settle after the fork.
        exact = await client.post("/invoices", json={"price": "0.12500001", "currency": "MAZA", "store_id": store["id"]})
        assert exact.status_code == 200, exact.text
        exact_invoice = exact.json()
        assert Decimal(str(exact_invoice["payments"][0]["amount"])) == Decimal("0.12500001")
        tx = await asyncio.to_thread(lab.node.fund, exact_invoice["payments"][0]["payment_address"], Decimal("0.12500001"))
        await asyncio.to_thread(lab.node.mine, 2)
        exact_paid = await wait_status(client, exact_invoice["id"], "complete", Decimal("0.12500001"))
        assert exact_paid["tx_hashes"] == [tx]
        result = await client.get(f"/invoices/{invoice['id']}")
        assert result.json()["status"] == "invalid"
