#!/bin/sh
set -eu

if [ ! -r "${MAZA_NODE_CONFIG_FILE}" ]; then
    echo "MAZA node configuration secret is required" >&2
    exit 64
fi

exec /usr/local/bin/mazad \
    -conf="${MAZA_NODE_CONFIG_FILE}" \
    -datadir="${MAZA_DATA_DIR}" \
    -printtoconsole=1 \
    "$@"
