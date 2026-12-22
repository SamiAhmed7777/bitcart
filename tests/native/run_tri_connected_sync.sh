#!/usr/bin/env bash
# Ordinary production launcher, disposable empty datadirs, only read RPC.
set -euo pipefail
review_dir=$(mktemp -d)
nodes=()
networks=()
cleanup() {
    status=$?
    for node in "${nodes[@]}"; do
        if [[ "$status" -ne 0 ]]; then
            docker inspect --format 'Classic state={{.State.Status}} exit={{.State.ExitCode}}' "$node" >&2 || true
            docker logs --tail 200 "$node" 2>&1 |
                grep -Ei 'error|failed|fatal|assert|denied|read-only|exception|cannot|could not' |
                sed -E 's/[a-f0-9]{32,}/[redacted]/g' | tail -n 15 >&2 || true
        fi
        docker rm -f -v "$node" >/dev/null || true
    done
    for network in "${networks[@]}"; do docker network rm "$network" >/dev/null || true; done
    rm -f "$review_dir"/{node,login,password}-{1,2}
    rmdir "$review_dir"
}
trap cleanup EXIT
umask 077
for i in 1 2; do
    password=$(openssl rand -hex 32)
    printf '%s\n' review > "$review_dir/login-$i"
    printf '%s\n' "$password" > "$review_dir/password-$i"
    printf '%s\n' 'rpcuser=review' "rpcpassword=$password" 'rpcport=18466' > "$review_dir/node-$i"
    chmod 0444 "$review_dir/"{node,login,password}"-$i"
    unset password
    network=$(docker network create --driver bridge "tri-review-$(basename "$review_dir")-$i")
    networks+=("$network")
    node=$(docker run -d --network "$network" --cap-drop ALL --security-opt=no-new-privileges \
        --read-only --tmpfs /tmp:rw,nosuid,nodev \
        --mount "type=bind,src=$review_dir/node-$i,dst=/run/secrets/tri-node-config,readonly" \
        tri-node:review)
    nodes+=("$node")
    [[ "$node" =~ ^[0-9a-f]{64}$ ]]
    test "$(docker inspect --format '{{.Config.User}}' "$node")" = 10002:10002
    test "$(docker inspect --format '{{.HostConfig.ReadonlyRootfs}}' "$node")" = true
    port_bindings=$(docker inspect --format '{{json .HostConfig.PortBindings}}' "$node")
    [[ "$port_bindings" == '{}' || "$port_bindings" == null ]]
done

# No address allocation, key export, funding, mining or transaction RPC.
# Classic initializes its own empty wallet; the anonymous volumes are deleted.
python3 - "${nodes[@]}" <<'PY'
import json
import subprocess
import sys
import time

GENESIS = "7e7a6e4dd5fe895106fca912dfbacaeaf2a89e76c6a588df8ff96e0e18b96021"
NODES = sys.argv[1:]
DEADLINE = time.monotonic() + 90 * 60


def rpc(node, method, *args):
    result = subprocess.run(
        ["docker", "exec", node, "bash", "-ceu",
         'files=(/tmp/tri-node-config.*); [[ ${#files[@]} == 1 ]]; '
         'exec /usr/local/bin/triangles-cli -conf="${files[0]}" -datadir=/data "$@"',
         "--", method, *map(str, args)],
        capture_output=True, text=True, check=False, timeout=30,
    )
    if result.returncode:
        raise RuntimeError(f"Native read RPC not ready: {method}")
    # Classic's standalone CLI serializes every result as JSON, including
    # string results. Treating getblockhash as bare stdout compares the
    # enclosing quotation marks as part of the chain identity.
    value = json.loads(result.stdout)
    if method == "getblockhash":
        assert isinstance(value, str) and len(value) == 64 and all(
            char in "0123456789abcdef" for char in value
        ), "Malformed native block hash"
    return value


def sample(node):
    chain = rpc(node, "getblockchaininfo")
    assert chain["chain"] == "main", "Unexpected native chain name"
    assert rpc(node, "getblockhash", 0) == GENESIS, "Unexpected native genesis"
    assert chain["forcestaking"] is False, "Forced staking must be disabled"
    assert type(chain["initialblockdownload"]) is bool, "Missing native IBD state"
    assert type(chain["blocks"]) is int and chain["blocks"] >= 0, "Invalid native height"
    assert chain["headers"] == chain["blocks"], "Unexpected Classic header height"
    staking = rpc(node, "getstakinginfo")
    assert staking["enabled"] is False and staking["staking"] is False, "Staking must be disabled"
    peers = rpc(node, "getpeerinfo")
    now = time.time()
    outbound = [
        peer for peer in peers
        if peer.get("inbound") is False
        and type(peer.get("version")) is int and peer["version"] > 0
        and type(peer.get("lastrecv")) is int and 0 <= now - peer["lastrecv"] <= 600
        and type(peer.get("startingheight")) is int and peer["startingheight"] >= 0
        and isinstance(peer.get("addr"), str)
    ]
    return chain, outbound


last = None
prefix = False
while time.monotonic() < DEADLINE:
    for node in NODES:
        running = subprocess.run(["docker", "inspect", "--format", "{{.State.Running}}", node],
                                 text=True, capture_output=True, check=True, timeout=15)
        assert running.stdout.strip() == "true", "Production Classic launcher exited"
    try:
        samples = [sample(node) for node in NODES]
        chains = [item[0] for item in samples]
        peers = [item[1] for item in samples]
        endpoints = [{p["addr"] for p in ps} for ps in peers]
        heights = [c["blocks"] for c in chains]
        last = [(c["blocks"], c["initialblockdownload"], len(p)) for c, p in samples]
        print(f"validated blocks, IBD, fresh outbound peer counts: {last}", flush=True)
        common = min(heights)
        if common >= 100 and all(endpoints) and len(set.union(*endpoints)) >= 2:
            hashes = [rpc(node, "getblockhash", common) for node in NODES]
            if hashes[0] == hashes[1]:
                if not prefix:
                    print(f"Connected validated prefix observed at {common}: {hashes[0]}", flush=True)
                    prefix = True
                full = (
                    all(c["initialblockdownload"] is False for c in chains)
                    and max(heights) - common <= 5
                    and all(endpoints[i] - endpoints[1 - i] for i in range(2))
                    and all(max(p["startingheight"] for p in ps) <= h + 5 for ps, h in zip(peers, heights))
                )
                if full:
                    tips = [rpc(node, "getblock", c["bestblockhash"]) for node, c in zip(NODES, chains)]
                    full = all(
                        type(tip["time"]) is int and abs(time.time() - tip["time"]) <= 7200
                        and rpc(node, "getblockhash", h) == c["bestblockhash"]
                        for node, h, c, tip in zip(NODES, heights, chains, tips)
                    )
                if full:
                    print(f"Full fresh native sync observed at common height {common}: {hashes[0]}")
                    break
    except (RuntimeError, subprocess.TimeoutExpired):
        pass
    time.sleep(30)
else:
    raise SystemExit(f"Full TRI review not obtained within 90 minutes; prefix={prefix}, last={last!r}")
PY

# Verify the exact packaged adapter independently accepts both synchronized
# native RPC endpoints, without creating addresses or touching a live wallet.
for i in 1 2; do
    docker run --rm -i --network "container:${nodes[i-1]}" --cap-drop ALL \
        --security-opt=no-new-privileges --read-only \
        --mount "type=bind,src=$review_dir/login-$i,dst=/run/secrets/tri-native-login,readonly" \
        --mount "type=bind,src=$review_dir/password-$i,dst=/run/secrets/tri-native-password,readonly" \
        --entrypoint /opt/venv/bin/python tri-receive:review - <<'PY'
from pathlib import Path

from daemons.tri_receive.node import NativeNode

node = NativeNode(
    Path("/data"), "mainnet", 18466,
    Path("/run/secrets/tri-native-login").read_text().strip(),
    Path("/run/secrets/tri-native-password").read_text().strip(),
)
node.check()
print("PASS: packaged TRI adapter accepts synchronized native node (read-only)")
PY
done
