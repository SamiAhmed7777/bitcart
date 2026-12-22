#!/usr/bin/env bash
# Disposable, wallet-disabled, block-only mainnet sync observation. Never
# mount existing data or publish ports. Native RPC is read-only in this test.
set -euo pipefail
review_dir=$(mktemp -d)
nodes=()
networks=()
cleanup() {
    for node in "${nodes[@]}"; do docker rm -f -v "$node" >/dev/null || true; done
    for network in "${networks[@]}"; do docker network rm "$network" >/dev/null || true; done
    rm -f "$review_dir"/node-{1,2}.conf
    rmdir "$review_dir"
}
trap cleanup EXIT
umask 077

for i in 1 2; do
    password=$(openssl rand -hex 32)
    printf '%s\n' 'server=1' 'disablewallet=1' 'listen=0' 'blocksonly=1' \
        'discover=0' 'upnp=0' 'dnsseed=1' 'maxconnections=4' \
        'rpcbind=127.0.0.1' 'rpcallowip=127.0.0.1' 'rpcport=18465' \
        'rpcuser=review' "rpcpassword=$password" > "$review_dir/node-$i.conf"
    chmod 0444 "$review_dir/node-$i.conf"
    unset password
    network=$(docker network create --driver bridge "maza-review-$(basename "$review_dir")-$i")
    networks+=("$network")
    node=$(docker run -d --network "$network" --cap-drop ALL --security-opt=no-new-privileges \
        --read-only --tmpfs /tmp:rw,nosuid,nodev \
        --mount "type=bind,src=$review_dir/node-$i.conf,dst=/run/secrets/maza-node-config,readonly" \
        maza-node:review)
    nodes+=("$node")
    [[ "$node" =~ ^[0-9a-f]{64}$ ]]
    test "$(docker inspect --format '{{.Config.User}}' "$node")" = 10002:10002
    test "$(docker inspect --format '{{.HostConfig.ReadonlyRootfs}}' "$node")" = true
    port_bindings=$(docker inspect --format '{{json .HostConfig.PortBindings}}' "$node")
    [[ "$port_bindings" == '{}' || "$port_bindings" == null ]]
done

# Independent fresh datadirs and separate network namespaces. No wallet,
# no funding, no address allocation, no mining and no transaction RPC.
python3 - "${nodes[@]}" <<'PY'
import json
import subprocess
import sys
import time

GENESIS = "00000c7c73d8ce604178dae13f0fc6ec0be3275614366d44b1b4b5c6e238c60c"
MIN_BLOCKS = 100
DEADLINE = time.monotonic() + 600


def cli(node, method, *args):
    return subprocess.run(
        [
            "docker", "exec", node, "/usr/local/bin/maza-cli",
            "-conf=/run/secrets/maza-node-config", "-datadir=/data",
            method, *map(str, args),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
    )


def rpc(node, method, *args):
    result = cli(node, method, *args)
    if result.returncode:
        raise RuntimeError(f"Native read RPC not ready: {method}")
    raw = result.stdout.strip()
    if method == "getblockhash":
        return raw
    return json.loads(raw)


def sample(node):
    chain = rpc(node, "getblockchaininfo")
    assert chain["chain"] == "main"
    assert rpc(node, "getblockhash", 0) == GENESIS
    assert type(chain["blocks"]) is int and chain["blocks"] >= 0
    assert type(chain["headers"]) is int and chain["headers"] >= chain["blocks"]
    assert type(chain["initialblockdownload"]) is bool
    assert cli(node, "getwalletinfo").returncode != 0, "Wallet RPC must remain disabled"
    assert subprocess.run(
        ["docker", "exec", node, "sh", "-ec", "test ! -e /data/wallet.dat"],
        check=False, capture_output=True, timeout=15,
    ).returncode == 0, "Unexpected wallet file"
    peers = rpc(node, "getpeerinfo")
    outbound = {
        peer["addr"] for peer in peers
        if peer.get("inbound") is False and type(peer.get("version")) is int
        and peer["version"] > 0 and isinstance(peer.get("addr"), str)
    }
    return chain, outbound


last = None
while time.monotonic() < DEADLINE:
    try:
        samples = [sample(node) for node in sys.argv[1:]]
    except (RuntimeError, subprocess.TimeoutExpired):
        time.sleep(10)
        continue
    chains = [item[0] for item in samples]
    peers = [item[1] for item in samples]
    heights = [chain["blocks"] for chain in chains]
    last = [(h, c["headers"], c["initialblockdownload"], len(p)) for h, c, p in zip(heights, chains, peers)]
    print(f"blocks, headers, IBD, outbound peer counts: {last}", flush=True)
    common_height = min(heights)
    # Matching a common *validated* block is stronger than just seeing peers or headers.
    if common_height >= MIN_BLOCKS and all(peers) and len(set.union(*peers)) >= 2:
        hashes = [rpc(node, "getblockhash", common_height) for node in sys.argv[1:]]
        assert hashes[0] == hashes[1], "Independent downloaded chains disagree"
        print(f"PASS: two fresh wallet-disabled nodes agree at validated mainnet block {common_height}: {hashes[0]}")
        full = all(
            chain["initialblockdownload"] is False and chain["headers"] == chain["blocks"]
            for chain in chains
        )
        if full:
            # A stale chain must not be described as current, even if IBD is false.
            tips = [rpc(node, "getblock", chain["bestblockhash"]) for node, chain in zip(sys.argv[1:], chains)]
            full = max(heights) - min(heights) <= 5 and all(
                type(tip["time"]) is int and abs(time.time() - tip["time"]) <= 7200 for tip in tips
            )
        print("Fresh synchronized tips observed" if full else "PARTIAL PREFIX ONLY: full mainnet synchronization remains unverified")
        break
    time.sleep(15)
else:
    raise SystemExit(f"Connected sync prefix proof not obtained in ten minutes; last sample={last!r}")
PY
