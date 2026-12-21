"""Exercise the lab-only RPC adapter in a separate daemon interpreter."""

import os
import subprocess
import sys
from pathlib import Path


def test_native_receive_rpc() -> None:
    root = Path(__file__).resolve().parent.parent
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(map(str, (root / "daemons", root)))}
    subprocess.run(
        [sys.executable, str(root / "tests/native/receive_rpc_checks.py")], cwd=root, env=env, check=True, timeout=30
    )
