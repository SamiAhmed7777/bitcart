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
