#!/usr/bin/env bash
# Receive-only node launcher: allow only RPC credentials and port in the secret.
set -euo pipefail
umask 077
fail() {
    echo 'TRI node requires a readable explicit RPC-only configuration secret (user, strong password, port); no extra options' >&2
    exit 64
}
config=${TRI_NODE_CONFIG_FILE:-/run/secrets/tri-node-config}
[[ $# -eq 0 && -f "$config" && -r "$config" ]] || fail
user="" password="" port=""
while IFS= read -r line || [[ -n "$line" ]]; do
    case "$line" in
        ''|'#'*) ;;
        rpcuser=*)
            [[ -z "$user" ]] || fail
            user=${line#rpcuser=}
            [[ "$user" =~ ^[a-zA-Z0-9_.-]+$ ]] || fail
            ;;
        rpcpassword=*)
            [[ -z "$password" ]] || fail
            password=${line#rpcpassword=}
            [[ "$password" =~ ^[a-zA-Z0-9._~-]{32,}$ ]] || fail
            ;;
        rpcport=*)
            [[ -z "$port" ]] || fail
            port=${line#rpcport=}
            [[ "$port" =~ ^[1-9][0-9]{0,4}$ ]] && ((port <= 65535)) || fail
            ;;
        *) fail ;;
    esac
done < "$config"
[[ -n "$user" && -n "$password" && -n "$port" ]] || fail
# Classic requires its actual config to be a regular file owned by the
# current UID with no group/other access. A Compose file secret can have
# different ownership/mode; copy only the already validated fields into
# the container-local /tmp (use a tmpfs with a read-only root filesystem).
config=$(mktemp /tmp/tri-node-config.XXXXXXXX)
printf 'rpcuser=%s\nrpcpassword=%s\nrpcport=%s\n' "$user" "$password" "$port" > "$config"
chmod 0600 "$config"
unset user password port line
# No user-supplied flags, no clearnet recovery mode, no mining/staking,
# no snapshot import, and no exposed native RPC.
exec /usr/local/bin/trianglesd -conf="$config" -datadir=/data \
    -daemon=0 -server=1 -rpcbind=127.0.0.1 -rpcallowip=127.0.0.1 \
    -testnet=0 -listen=0 -staking=0 -forcestaking=0 -gen=0 \
    -snapshot=0 -bootstrap=0 -nosmsg=1 -rest=0 -printtoconsole=1
