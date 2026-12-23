#!/usr/bin/env bash
# Use the ordinary Classic build, with explicit diagnostic recovery flags ONLY
# in Docker's disconnected namespace. Never run this against a live wallet.
set -euo pipefail
review_dir=$(mktemp -d)
node_id=""
cleanup() {
    status=$?
    if [[ -n "$node_id" ]]; then
        if [[ "$status" -ne 0 ]]; then
            docker inspect --format 'Classic state={{.State.Status}} exit={{.State.ExitCode}}' "$node_id" >&2 || true
            # Only error diagnostics; do not print full startup logs or wallet data.
            docker logs --tail 200 "$node_id" 2>&1 |
                grep -Ei 'error|failed|fatal|assert|denied|read-only|exception|cannot|could not' |
                sed -E 's/[a-f0-9]{32,}/[redacted]/g' | tail -n 30 >&2 || true
        fi
        docker rm -f -v "$node_id" >/dev/null || true
    fi
    rm -f "$review_dir/node.conf" "$review_dir/native-login" "$review_dir/native-password" "$review_dir/unsafe.conf"
    rmdir "$review_dir"
}
trap cleanup EXIT
trap 'echo "TRI offline review failed at line $LINENO" >&2' ERR
umask 077
password=$(openssl rand -hex 32)
printf '%s\n' review > "$review_dir/native-login"
printf '%s\n' "$password" > "$review_dir/native-password"
printf '%s\n' 'rpcuser=review' "rpcpassword=$password" 'rpcport=18466' > "$review_dir/node.conf"
cp "$review_dir/node.conf" "$review_dir/unsafe.conf"
printf '%s\n' 'forcestaking=1' >> "$review_dir/unsafe.conf"
chmod 0444 "$review_dir/"{node.conf,native-login,native-password,unsafe.conf}
unset password

# The production launcher refuses unsafe config instead of invoking Classic.
set +e
docker run --rm --network none --cap-drop ALL --security-opt=no-new-privileges \
    --mount "type=bind,src=$review_dir/unsafe.conf,dst=/run/secrets/tri-node-config,readonly" tri-node:review
status=$?
set -e
test "$status" -eq 64

# Classic cannot bootstrap Tor in a disconnected namespace, and has no
# wallet-disabled startup mode. The fresh anonymous /data volume is disposable;
# the automatically generated empty wallet is never used or exported.
# Diagnostic recovery flags are deliberately absent from the real entrypoint.
node_id=$(docker run -d --network none --cap-drop ALL --security-opt=no-new-privileges \
    --read-only --tmpfs /tmp:rw,nosuid,nodev \
    --mount "type=bind,src=$review_dir/node.conf,dst=/run/secrets/tri-node-config,readonly" \
    --entrypoint /bin/bash tri-node:review -ceu '
    umask 077
    install -m 0600 /run/secrets/tri-node-config /tmp/tri-review.conf
    exec /usr/local/bin/trianglesd \
    -conf=/tmp/tri-review.conf -datadir=/data -daemon=0 -server=1 \
    -rpcbind=127.0.0.1 -rpcallowip=127.0.0.1 -testnet=0 -listen=0 -connect=0 \
    -staking=0 -forcestaking=0 -gen=0 -snapshot=0 -bootstrap=0 -nosmsg=1 -rest=0 \
    -notor=1 -recovery-mode=1 -i2p=0 -printtoconsole=1')
[[ "$node_id" =~ ^[0-9a-f]{64}$ ]]
test "$(docker inspect --format '{{.HostConfig.NetworkMode}}' "$node_id")" = none
test "$(docker inspect --format '{{.Config.User}}' "$node_id")" = 10002:10002
test "$(docker inspect --format '{{.HostConfig.ReadonlyRootfs}}' "$node_id")" = true
port_bindings=$(docker inspect --format '{{json .HostConfig.PortBindings}}' "$node_id")
[[ "$port_bindings" == '{}' || "$port_bindings" == null ]]

native_rpc() {
    docker exec "$node_id" /usr/local/bin/triangles-cli -conf=/tmp/tri-review.conf -datadir=/data "$@"
}
ready=false
for _ in $(seq 1 120); do
    if native_rpc getblockchaininfo >/dev/null 2>&1; then
        ready=true
        break
    fi
    if [[ "$(docker inspect --format '{{.State.Running}}' "$node_id")" != true ]]; then
        echo 'Classic exited before RPC readiness' >&2
        exit 1
    fi
    sleep 1
done
if [[ "$ready" != true ]]; then
    echo 'Classic production candidate did not become RPC-ready offline' >&2
    exit 1
fi
test "$(native_rpc getconnectioncount)" = 0

docker run --rm -i --network "container:$node_id" --cap-drop ALL \
    --security-opt=no-new-privileges --read-only \
    --mount "type=bind,src=$review_dir/native-login,dst=/run/secrets/tri-native-login,readonly" \
    --mount "type=bind,src=$review_dir/native-password,dst=/run/secrets/tri-native-password,readonly" \
    --entrypoint /opt/venv/bin/python tri-receive:review - <<'PY'
import socket
from pathlib import Path

from daemons.tri_receive.node import GENESIS, NativeError, NativeNode

assert {name for _, name in socket.if_nameindex()} == {"lo"}
node = NativeNode(
    Path("/data"),
    "mainnet",
    18466,
    Path("/run/secrets/tri-native-login").read_text().strip(),
    Path("/run/secrets/tri-native-password").read_text().strip(),
)
chain = node.read("getblockchaininfo")
assert chain["chain"] == "main"
assert chain["blocks"] == chain["headers"] == 0
assert chain["initialblockdownload"] is True
assert chain["forcestaking"] is False
assert node.read("getblockhash", 0) == chain["bestblockhash"] == GENESIS
info = node.read("getinfo")
assert info["testnet"] is False and info["connections"] == 0
try:
    node.check()
except NativeError as exc:
    assert str(exc) == "Mainnet requires a connected node"
else:
    raise AssertionError("A disconnected mainnet-genesis node must fail closed")
print("PASS: source-pinned ordinary Classic mainnet RPC and packaged adapter fail-closed preflight (offline only)")
PY
