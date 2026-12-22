# MAZA-only receive adapter review candidate

This independent branch is based on the Bitcart master base, not the TRI
branch or historical combined laboratory branch. SDK wheel 1.19.5.0+maza.1
is a local review candidate, not an official release. The native test image
uses pinned Maza Core commit 03e8f72746757b603d9855d3130cbffcd5100430
with documented regtest-only initialization fixes and compiler portability
fixes. It is not a production node image. No live funds or deployment.

The adapter requires a synchronized dedicated node, native RPC bound to
loopback in a shared network namespace, explicit separate credentials, and
a private RPC CIDR. MAZA SDK uses port 5013, eight decimals and the native
MAX_MONEY (2,400,000,000 MAZA). Only native legacy P2PKH receive addresses
are allocated; canonical output script bytes, not floating point or address
labels, determine payment evidence. Mainnet and disposable regtest have
separate verified genesis hashes and P2PKH prefixes (50 and 140). Regtest
requires a nonconnected network namespace; the adapter guards it separately
from its mainnet freshness and synchronization checks. No payout or
Lightning support. The adapter does not mine or spend; only the guarded
test harness can fund from disposable coinbase outputs.

A completed invoice losing confirmation is terminal invalid/failed_confirm
and requires merchant review. Never replay paid-date or fulfillment when
the receipt returns. Other currencies retain upstream behavior. The ledger
fails closed if a fork crosses its original allocation anchor, and bounded
catch-up does not report incomplete evidence as zero. One dedicated wallet,
no mempool settlement or multi-merchant custody.

The production-node review image is built from the official Maza Core 0.16.4
x86_64 release asset, verified by its published SHA-256 digest, on a pinned
Ubuntu 24.04 base image. It runs as a dedicated non-root user, publishes no
ports and refuses to start without an explicit configuration secret. CI builds
and inspects this image without publishing or connecting it to a network. A
network-disabled, unprivileged stage runs the release's passing blockchain
difficulty, work-limit and equivalent-work tests.
The image review also starts the official daemon at mainnet genesis with
wallet support disabled, no network, no published ports, and fresh dummy RPC
credentials. A separately built receive adapter shares only that disconnected
namespace to verify the native RPC identity and initial-download contract;
the mainnet preflight must reject the unsynchronized node before allocation.
This is an offline runtime test, not connected mainnet synchronization.

The complete 0.16.4 `pow_tests` binary is not green: three inherited
difficulty fixtures expect values that no longer match MAZA parameters, and
the Hive canonicalization case aborts on the release's stale regtest genesis
assertion. This is a verified upstream test/fixture prerequisite, so this
candidate does not claim that the released Hive/MinotaurX self-suite passes.
Independent mainnet synchronization and Hive/MinotaurX validation, an official
SDK release and final Docker generator acceptance remain outstanding; local
compose is an inert template.

The candidate's native workflow is push-triggered only on the independent
MAZA branch. It builds the pinned disposable native fixture and the
packaged adapter, validates a network-none container, then installs the
candidate wheel and exercises the actual Bitcart API/worker with the
same native RPC and ledger in a loopback-only namespace.

### Bounded connected mainnet review

A separate fork-only push workflow builds the same pinned released node and
starts two fresh disposable, wallet-disabled, block-only nodes with their own
anonymous volumes, private bridge networks, no inbound P2P, no published
ports and separate dummy RPC credentials. No existing wallet or data is
mounted. The only native calls are read-only observations. This check needs
two distinct outbound peer endpoints and two locally validated chains that
agree at a common height of at least 100, not merely header or peer counts.
It stops after ten minutes if the proof cannot be obtained and cleans up
both nodes and networks. A successful prefix check does not establish full
mainnet synchronization, contemporary Hive/MinotaurX validation, independent
external chain authority, or official support. Full synchronization requires
fresh matching tips past the actual activation points and further review.
