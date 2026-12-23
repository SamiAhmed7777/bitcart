# TRI receive adapter (review candidate)

The SDK and daemon are distinct. The staged wheel under tests/native/vendor is
a reviewed, unpublished SDK candidate (1.19.5.0+tri.1); the acceptance workflow
adds it to the web group, regenerates a disposable lock and installs via frozen
sync. Before public submission, replace the local wheel with the official
first TRI SDK release and refresh the application lock.

Build the adapter from the Bitcart root:

    docker build --target runtime -f docker/tri/Dockerfile -t tri-receive:review .

The adapter does not create or start a node, import a key, or spend. The
operator must provide an independently audited, synchronized dedicated Classic
node with its native RPC bound to loopback in the shared private networking
namespace. Do not expose either RPC port publicly. Explicit credentials of at
least 32 characters are required; the application-facing credentials and
native-node credentials are separate. The existing app CoinService must have
TRI_HOST=tri-node, TRI_PORT=5012, TRI_LOGIN and TRI_PASSWORD matching the
adapter, TRI_NETWORK=mainnet, and TRI_LIGHTNING=false. Set the wallet xpub
field to the configured native:alias, not an xpub or seed.

The compose file is an inert review template with no published ports and no
default credentials or native image. It is not an official Bitcart Docker
generator contribution. That requires adding TRI metadata and its component,
choosing the reviewed native node image/version and integrating secrets with
the supported installation process. No deployment is performed.

The receipt ledger persists canonical block checkpoints and matching outpoints;
it removes orphaned evidence on reorganization and catches up in bounded
batches. If the fork crosses the initial allocation anchor, it deliberately
fails closed, requiring a reviewed rescan/reconciliation. One configured
dedicated wallet only; no multi-merchant key custody, no pruning, no mempool
settlement, no auto-spending. Native balance compatibility is confirmed-only.

Bitcart's TRI post-completion reorg path flags lost canonical receipt evidence
as invalid/failed_confirm. It preserves historical paid_date and does not
automatically run fulfillment or stock changes a second time on reconfirmation.
The merchant must reconcile such an order; this is a conservative candidate
policy, not an upstream-approved general policy. The existing pending-payment
flow is unchanged for other currencies.

CI builds the exact pinned Classic isolated fixture, builds the adapter image
and runs its acceptance target unprivileged with network none, all capabilities
dropped and no new privileges. All funds in this workflow are generated
disposable fixture funds. The actual API/worker acceptance uses the same
daemon receipt/RPC implementation with a genuine isolated Classic node.

Mainnet readiness fails closed unless Classic provides explicit
`initialblockdownload=false` and `forcestaking=false` fields. Classic's
`headers` mirrors the active block height and is not independent header
evidence; the adapter additionally requires a recently active outbound
peer with a reported starting height and rejects observed peer heights
more than five blocks ahead. Chain identity, canonical tip hash and tip
freshness are also checked. These are local readiness safeguards, not a
proof against a coordinated eclipse or a substitute for independently
verified mainnet synchronization. Classic v6.2.6.8 does not expose the
required fields; a reviewed successor is needed before production use.

## Source-pinned node candidate

`Dockerfile.node` builds the ordinary (non-fixture) Classic daemon from the
exact review commit `96ae2a8078f739b6991d2f0b7f27de81f127647a` on
SamiAhmed7777/triangles_v5 PR #59. CI checks the source SHA and the recursive
submodule checkout, builds amd64 with embedded Tor and
`ENABLE_ISOLATED_TESTNET=OFF`, and records the binary checksums and image
revision. The Ubuntu base image is digest-pinned; apt dependencies are
resolved at build time, so byte-for-byte reproducibility is not claimed.

The node starts nonroot (10002:10002), with the native RPC bound to
loopback. It requires a mounted `TRI_NODE_CONFIG_FILE` secret consisting only
of one `rpcuser`, `rpcpassword` (at least 32 safe ASCII characters) and
`rpcport` entry, with optional blank lines and comments. The mounted file must be
readable by UID 10002; the launcher writes only the validated fields to
an owner-only (0600) temporary file on /tmp, as Classic itself rejects
configurations with group or other access. Mount /tmp as a tmpfs when
the root filesystem is read-only. Other settings and
extra command-line flags are rejected. The production launcher explicitly
disables mining, staking, force staking, snapshot bootstrap, inbound P2P,
and secure messaging, and keeps the native Tor transport enabled. No node
image is published; the fork's source-pinned candidate is not a Classic
release or a production deployment.

Classic has no wallet-disabled startup mode. The offline review runs only
with a fresh disposable volume and Docker **network none**, no published
ports, a read-only root filesystem, and all capabilities dropped. It
uses Classic's diagnostic recovery flags only in that disconnected
namespace (Tor cannot bootstrap without connectivity); the ordinary
launcher never accepts those flags. The empty wallet created internally is
not used for address allocation, funding or spending. The real native RPC
and the packaged receive adapter must identify the mainnet genesis, report
IBD and force-staking status, and reject the disconnected chain. This is
not evidence of connected Tor operation, mainnet synchronization, or
production readiness. Connected sync requires independent evidence, a
disposable empty data directory, and the ordinary Tor-native launcher.

### Connected disposable mainnet review

A fork-only bounded workflow builds the same pinned ordinary Classic node
and adapter, starts two independent anonymous datadirs using the actual
production launcher and private bridge networks, and observes native
read-only RPC. No host ports, no address allocation, no wallet imports, no
funding, no staking or mining; Classic creates its own empty disposable
wallet and both volumes are destroyed. The workflow checks the native staking
state, chain identity, actual validated common block and independently
observed outbound peers. A fresh full-height agreement and packaged adapter
preflight on both nodes are required to pass. A prefix by itself is not a
full sync proof; the 90-minute bound can expose peer or runner limitations.
This does not change consensus or establish official support.

## Verified policy inputs

- Six decimal places; mainnet P2PKH version 65; `Triangles:` URI; merchant quote
  limit 2,222,222 TRI. See https://github.com/SamiAhmed7777/triangles-sdk.
- Other address types and test networks are explicitly not enabled in this policy.
- Classic's older RPC `getnewaddress` accepts no arguments.
- Verbose block output omits script hex, so payments are matched against the
  decoded P2PKH assembly.
- Mainnet and testnet share a genesis, so wrong-network rejection cannot rely on
  the genesis hash alone.
