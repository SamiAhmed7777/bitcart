# Experimental TRI and MAZA Bitcart integration

This branch contains an offline receive-side invoice policy and an experimental
read-only full-node evidence scanner, not an installed Bitcart currency. No
supported-currency registry is changed. The scanner accepts an injected RPC
callable. The branch now also implements a loopback-only authenticated native
RPC transport and SQLite-backed invoice address reservation for a dedicated
single-merchant wallet. The standalone lab adapter is not registered or
connected to merchant fulfillment; signing and broadcast are not enabled.

## Verified policy inputs

- TRI: six decimal places; mainnet P2PKH version 65; `Triangles:` URI;
  merchant quote limit 2,222,222 TRI. See
  https://github.com/SamiAhmed7777/triangles-sdk.
- MAZA: eight decimal places; mainnet P2PKH version 50; `maza:` URI. See
  https://github.com/SamiAhmed7777/maza-sdk. The code's signed 64-bit ceiling
  is a software bound, not a monetary-supply limit.

Other address types and test networks are explicitly not enabled in this policy.

## Offline tests

From the repository root:

```sh
python -m unittest discover -s tests -p 'test_tri_maza*.py' -v
```

Twenty-nine test methods passed locally, covering exact atomic-unit conversion,
bounds, malformed values, checksum and network rejection, unsupported P2SH
and payment URIs. MAZA address tests use synthetic public payloads; TRI includes
a published SDK address fixture.

Ten additional fixture tests exercise the read-only node evidence scanner:
partial/multiple payments, confirmation thresholds, reorg recomputation,
wrong-network rejection (TRI mainnet and testnet share a genesis), duplicate
outpoints, generated-output exclusion, malformed amounts, node outages,
scan boundaries and parent-block continuity. Source contracts were inspected
in triangles_v5/src/main.h, rpcblockchain.cpp and rpcrawtransaction.cpp,
and maza/src/chainparams.cpp. TRI matches the decoded P2PKH assembly because
its verbose block output omits script hex; MAZA matches script hex.

The scanner is mainnet-policy-only, requires a trusted Decimal-decoding
RPC callable and a recorded invoice start height, and refuses ranges over
256 blocks. It detects tip changes within a scan but does not maintain a
persistent ledger, check node freshness independently, or provide testnet
configuration. Fixture success is not live native acceptance.

Five further tests use a real loopback HTTP server and temporary SQLite files.
They exercise authentication, Decimal decoding, response IDs, redirect/error
rejection without retry, restart persistence, ownership checks and duplicate
address rejection. Native source confirms MAZA's `getnewaddress` accepts
`[\"\", \"legacy\"]`; TRI's older RPC accepts no arguments. The adapter
requires a dedicated local wallet, not Bitcart's normal multi-wallet model.
Docker and both native executables are absent from the current test environment;
GitHub Actions run 50609183742 successfully ran the 22-test fixture suite
inside a network-isolated Docker container. This does not validate actual
native settlement. The expanded 29-test suite passed locally and in Docker fixture CI run 50609758610.

A separate native genesis-only Docker workflow now builds pinned TRI `dd4e10fc6dd3c60dd7f25d9ca3b0ef451b4b078c` and MAZA `03e8f72746757b603d9855d3130cbffcd5100430` test images, then runs the smoke test with `--network none`, ephemeral data, no real funds, and a non-root user. It checks RPC/chain identity, verbose block shape, wallet address ownership and restart persistence. Build and native execution have not yet been verified; base-image and dependency pinning remain release gates. This does not test funded settlement or integration with the actual Bitcart daemon process.

Seven new request-contract tests cover Bitcart-shaped invoice responses,
confirmed and partial states, reorgs, restart/idempotency, expiry behavior,
wallet scope, and migration of existing SQLite reservations. The protocol
matches the checkout fields used in Bitcart SDK's BTC base class and API
invoice service. It is not a registered daemon or an SDK integration yet.
A dedicated single-wallet alias is required. No websocket notification,
mempool processing, multi-wallet routing, spending or production fulfillment
is enabled. Expired invoices always require manual reconciliation because
no trustworthy receipt timestamp is retained.

## Required before upstream submission

- Confirm supported node versions, RPC contracts, genesis identity and
  test-chain addressing; TRI and MAZA need their own native adapter checks.
- Integrate the tested RPC transport and reservation primitives with Bitcart's daemon protocol, multi-wallet allocation,
  transaction synchronization, and confirmation/reorg accounting. Never
  settle solely on mempool observation or unverified RPC metadata.
- Implement chain-specific SDK classes, currency formatting and Docker
  configuration after the adapter works.
- Exercise isolated new invoices, partial/multiple/overpayments, duplicate
  notifications, unconfirmed and confirmed transitions, restarts, reorgs, node
  outages and wrong-chain configurations, with no production keys or funds.
- Verify both integrations in Bitcart CI and open separate upstream changes
  where appropriate. Keep them unlisted until end-to-end tests pass.

### Lab RPC boundary

The experimental `NativeReceiveDaemon` adapts the receive protocol to Bitcart’s authenticated JSON-RPC router. It binds to loopback only if explicitly started by an embedding lab, has no CLI or default credentials, and exposes no key import or spending methods. The Python test exercises the actual authenticated request handler for both currencies using synthetic protocol responses. This is not a native checkout, SDK registration, Docker deployment, or payment event test.

### Isolated launcher

`PYTHONPATH=.:daemons python -m daemons.tri_maza_lab --config <absolute private JSON file>`
starts the unregistered receive daemon only as a non-root process in a
loopback-only Linux lab. Use an owned private directory and file containing
the explicit coin, native RPC port/user/password, separate adapter listen
port/login/password, dedicated wallet alias and confirmation count. The JSON
keys are `coin`, `rpc_port`, `rpc_user`, `rpc_password`, `listen_port`,
`login`, `password`, `wallet` and `confirmations`. Use disposable
credentials and a fresh chain directory. The launcher checks the coin's
genesis before binding to loopback. It does not bypass the normal sync
check for payments, start the native daemon, or enable events, withdrawals,
or production use. The launcher and SDK are not registered in stock Bitcart.
