#!/usr/bin/env bash
# Run only after bringing up lo in an otherwise empty network namespace.
set -euo pipefail

test "$(id -u)" -ne 0
test "$(ip -o link show | wc -l)" -eq 1
ip -o -4 addr show dev lo | grep -Fq '127.0.0.1/'
test -x "${MAZA_LAB_DAEMON:?use a pinned isolated Maza Core build}"
test -x "$PWD/.venv/bin/python"
test -x "$PWD/renderer/target/debug/bitcart-renderer"

root="$(mktemp -d)"
pg_bin="$(pg_config --bindir)"
redis_pid=
cleanup() {
  "$pg_bin/pg_ctl" -D "$root/pg" stop -m immediate >/dev/null 2>&1 || true
  if [[ -n "$redis_pid" ]]; then
    kill "$redis_pid" 2>/dev/null || true
    wait "$redis_pid" 2>/dev/null || true
  fi
  rm -rf "$root"
}
trap cleanup EXIT
mkdir -m 700 "$root/pgsocket"
"$pg_bin/initdb" -D "$root/pg" -U maza_lab -A trust --no-locale > "$root/pg-init.log"
"$pg_bin/pg_ctl" -D "$root/pg" -l "$root/pg.log" \
  -o "-h 127.0.0.1 -p 15432 -k $root/pgsocket" -w start
redis-server --bind 127.0.0.1 --protected-mode yes --port 16379 --save "" \
  --appendonly no --dir "$root" > "$root/redis.log" 2>&1 &
redis_pid=$!
for _ in $(seq 1 50); do
  if redis-cli -h 127.0.0.1 -p 16379 ping 2>/dev/null | grep -Fxq PONG; then break; fi
  sleep 0.1
done
redis-cli -h 127.0.0.1 -p 16379 ping | grep -Fxq PONG

export DB_HOST=127.0.0.1 DB_PORT=15432 DB_USER=maza_lab DB_PASSWORD='' DB_DATABASE=maza_checkout
export REDIS_URL=redis://127.0.0.1:16379/0 CARGO_NET_OFFLINE=true BITCART_ENV=testing
"$PWD/.venv/bin/python" -m pytest -o addopts= tests/native/maza_worker_checkout.py -x
