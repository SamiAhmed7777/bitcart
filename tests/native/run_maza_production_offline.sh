#!/usr/bin/env bash
# Validate the released node and packaged receive adapter without any peers or wallet.
set -euo pipefail

review_dir=$(mktemp -d)
node_id=""
cleanup() {
    if [[ -n "$node_id" ]]; then
        docker rm -f -v "$node_id" >/dev/null || true
    fi
    rm -f "$review_dir/node.conf" "$review_dir/native-login" "$review_dir/native-password"
    rmdir "$review_dir"
}
trap cleanup EXIT
umask 077
password=$(openssl rand -hex 32)
printf '%s\n' review > "$review_dir/native-login"
printf '%s\n' "$password" > "$review_dir/native-password"
printf '%s\n' \
    'server=1' 'disablewallet=1' 'listen=0' 'connect=0' 'dnsseed=0' \
    'discover=0' 'upnp=0' 'rpcbind=127.0.0.1' 'rpcallowip=127.0.0.1' \
    'rpcport=18465' 'rpcuser=review' "rpcpassword=$password" > "$review_dir/node.conf"
# Dedicated temporary directory, accessible file mounts for the two non-root UIDs.
chmod 0444 "$review_dir/"{node.conf,native-login,native-password}
unset password

node_id=$(docker run -d --network none --cap-drop ALL --security-opt=no-new-privileges \
    --read-only --mount "type=bind,src=$review_dir/node.conf,dst=/run/secrets/maza-node-config,readonly" \
    maza-node:review)
[[ "$node_id" =~ ^[0-9a-f]{64}$ ]]
test "$(docker inspect --format '{{.HostConfig.NetworkMode}}' "$node_id")" = none
test "$(docker inspect --format '{{.Config.User}}' "$node_id")" = 10002:10002
test "$(docker inspect --format '{{.HostConfig.ReadonlyRootfs}}' "$node_id")" = true
port_bindings=$(docker inspect --format '{{json .HostConfig.PortBindings}}' "$node_id")
[[ "$port_bindings" == '{}' || "$port_bindings" == null ]]

native_rpc() {
    docker exec "$node_id" /usr/local/bin/maza-cli -conf=/run/secrets/maza-node-config -datadir=/data "$@"
}

ready=false
for _ in $(seq 1 90); do
    if native_rpc getblockchaininfo >/dev/null 2>&1; then
        ready=true
        break
    fi
    test "$(docker inspect --format '{{.State.Running}}' "$node_id")" = true
    sleep 1
done
if [[ "$ready" != true ]]; then
    echo 'Released native node did not become RPC-ready in 90 seconds' >&2
    exit 1
fi
test "$(native_rpc getconnectioncount)" = 0
if native_rpc getwalletinfo >/dev/null 2>&1; then
    echo 'Wallet RPC unexpectedly enabled' >&2
    exit 1
fi
docker exec "$node_id" sh -ec 'test ! -e /data/wallet.dat'

# Exercise the actual adapter image in the node's disconnected network namespace.
# Read only the native identity and sync state. The fail-closed preflight must
# reject this real mainnet-genesis node before address or invoice allocation.
docker run --rm -i --network "container:$node_id" --cap-drop ALL \
    --security-opt=no-new-privileges --read-only \
    --mount "type=bind,src=$review_dir/native-login,dst=/run/secrets/maza-native-login,readonly" \
    --mount "type=bind,src=$review_dir/native-password,dst=/run/secrets/maza-native-password,readonly" \
    --entrypoint /opt/venv/bin/python maza-receive:review - <<'PY'
import socket
from pathlib import Path

from daemons.maza_receive.node import MAIN_GENESIS, NativeError, NativeNode

assert {name for _, name in socket.if_nameindex()} == {"lo"}
node = NativeNode(
    Path("/data"),
    "mainnet",
    18465,
    Path("/run/secrets/maza-native-login").read_text().strip(),
    Path("/run/secrets/maza-native-password").read_text().strip(),
)
chain = node.read("getblockchaininfo")
assert chain["chain"] == "main"
assert chain["blocks"] == chain["headers"] == 0
assert chain["initialblockdownload"] is True
assert node.read("getblockhash", 0) == chain["bestblockhash"] == MAIN_GENESIS
assert node.read("getconnectioncount") == 0
try:
    node.check()
except NativeError as exc:
    assert str(exc) == "Wrong, disconnected, or unsynchronized MAZA chain"
else:
    raise AssertionError("An unsynchronized production node must fail closed")
print("PASS: official MAZA node RPC, mainnet genesis, IBD, zero peers, and packaged adapter fail-closed preflight")
PY
