"""Disposable, pinned MAZA regtest driver; never invoked on a connected network."""

import json
import os
import secrets
import socket
import subprocess
import time
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from daemons.maza_receive.node import REGTEST_GENESIS, NativeError, NativeNode


def require_isolated_namespace() -> None:
    if os.geteuid() == 0 or {name for _, name in socket.if_nameindex()} != {"lo"}:
        raise RuntimeError("Funded fixture needs nonroot, loopback-only namespace")


class MazaLab:
    def __init__(self, executable: Path):
        require_isolated_namespace()
        self.executable = executable
        self.cli = executable.with_name("maza-cli")
        if not executable.is_file() or not self.cli.is_file():
            raise RuntimeError("Missing pinned fixture executables")
        self.tmp = TemporaryDirectory(prefix="maza-lab-")
        self.root = Path(self.tmp.name)
        self.password = secrets.token_hex(32)
        self.conf = self.root / "node.conf"
        self.conf.write_text(f"rpcuser=lab\nrpcpassword={self.password}\n")
        self.conf.chmod(0o600)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.common = ["-regtest=1", f"-datadir={self.root}", f"-conf={self.conf}", f"-rpcport={self.port}"]
        self.proc: subprocess.Popen[bytes] | None = None
        self.miner: str | None = None
        self.invalidated: set[str] = set()
        self.rpc = NativeNode(self.root, "regtest", self.port, "lab", self.password)
        self.native_env = dict(os.environ)
        if libraries := os.environ.get("MAZA_NATIVE_LIBS"):
            self.native_env["LD_LIBRARY_PATH"] = libraries

    def invoke(self, method: str, *args: str) -> str:
        require_isolated_namespace()
        return subprocess.check_output(
            [str(self.cli), *self.common, method, *args], text=True, timeout=90, env=self.native_env
        ).strip()

    def identity(self) -> None:
        require_isolated_namespace()
        info = json.loads(self.invoke("getblockchaininfo"))
        if info["chain"] != "regtest" or self.invoke("getblockhash", "0") != REGTEST_GENESIS:
            raise RuntimeError("Wrong disposable MAZA chain identity")
        if self.invoke("getconnectioncount") != "0":
            raise RuntimeError("Regtest must have no peers")

    def start(self) -> None:
        require_isolated_namespace()
        with (self.root / "daemon.log").open("ab") as log:
            self.proc = subprocess.Popen(
                [
                    str(self.executable),
                    *self.common,
                    "-daemon=0",
                    "-printtoconsole=1",
                    "-server=1",
                    "-rpcbind=127.0.0.1",
                    "-listen=0",
                    "-upnp=0",
                    "-dnsseed=0",
                    "-discover=0",
                    "-listenonion=0",
                    "-connect=127.0.0.1:1",
                    "-addresstype=legacy",
                ],
                stdout=log,
                stderr=subprocess.STDOUT,
                env=self.native_env,
            )
        for _ in range(120):
            if self.proc.poll() is not None:
                raise RuntimeError("MAZA fixture exited")
            try:
                self.identity()
                if self.miner is None:
                    self.miner = self.invoke("getnewaddress", "", "legacy")
                return
            except (OSError, subprocess.SubprocessError, NativeError):
                time.sleep(0.25)
        raise RuntimeError("MAZA fixture RPC readiness timeout")

    def read(self, method: str, *args: object) -> Any:
        return self.rpc.read(method, *args)

    def mine(self, n: int) -> None:
        self.identity()
        if self.miner is None:
            raise RuntimeError("No fixture mining address")
        if n <= 0:
            raise ValueError("Fixture must mine at least one block")
        height = int(self.invoke("getblockcount"))
        try:
            hashes = json.loads(self.invoke("generatetoaddress", str(n), self.miner))
        except subprocess.CalledProcessError as exc:
            # Preserve the native rejection reason, which generatetoaddress masks.
            # All native stdout here belongs to the loopback-only disposable fixture.
            with (self.root / "daemon.log").open("rb") as log:
                log.seek(max(0, log.seek(0, os.SEEK_END) - 16384))
                tail = log.read().decode(errors="replace").replace(self.password, "[redacted]")
            raise RuntimeError(f"Native fixture block generation failed:\n{tail}") from exc
        assert len(hashes) == n and len(set(hashes)) == n
        assert self.invalidated.isdisjoint(hashes), "Replacement reused an invalidated block"
        assert int(self.invoke("getblockcount")) == height + n
        assert self.invoke("getblockhash", str(height + n)) == hashes[-1]

    def fund(self, address: str, amount: Decimal) -> str:
        self.identity()
        self.rpc.check()
        assert self.read("validateaddress", address)["ismine"] is True
        return self.invoke("sendtoaddress", address, format(amount, "f"))

    def fork(self, depth: int) -> None:
        self.identity()
        height = int(self.invoke("getblockcount"))
        assert 0 < depth <= height
        disconnected = [self.invoke("getblockhash", str(h)) for h in range(height - depth + 1, height + 1)]
        self.invoke("invalidateblock", disconnected[0])
        assert int(self.invoke("getblockcount")) == height - depth
        self.invalidated.update(disconnected)

        # generateBlocks resets its extra nonce on each RPC call. In this fast
        # fixture, identical coinbase script, transactions and timestamp can
        # recreate an invalidated hash. A fresh wallet-owned coinbase script
        # makes the replacement branch distinct without loosening validation.
        replacement_miner = self.invoke("getnewaddress", "", "legacy")
        assert replacement_miner != self.miner
        assert self.read("validateaddress", replacement_miner)["ismine"] is True
        self.miner = replacement_miner

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.invoke("stop")
                self.proc.wait(timeout=30)
            except (OSError, subprocess.SubprocessError):
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait()
        self.proc = None

    def restart(self) -> None:
        self.stop()
        self.start()

    def close(self) -> None:
        self.stop()
        self.tmp.cleanup()

    def __enter__(self) -> "MazaLab":
        try:
            self.start()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *args: object) -> None:
        self.close()
