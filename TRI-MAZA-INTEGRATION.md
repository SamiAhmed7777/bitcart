# Experimental TRI and MAZA Bitcart integration

This branch contains an offline receive-side invoice policy and an experimental
read-only full-node evidence scanner, not an installed Bitcart currency. No
supported-currency registry is changed. The scanner accepts an injected RPC
callable, but no live transport, wallet allocation, persistence, fulfillment,
signing or broadcast is enabled.

## Verified policy inputs

* TRI: six decimal places; mainnet P2PKH version 65; `Triangles:` URI;
  merchant quote limit 2,222,222 TRI. See
  https://github.com/SamiAhmed7777/triangles-sdk.
* MAZA: eight decimal places; mainnet P2PKH version 50; `maza:` URI. See
  https://github.com/SamiAhmed7777/maza-sdk. The code's signed 64-bit ceiling
  is a software bound, not a monetary-supply limit.

Other address types and test networks are explicitly not enabled in this policy.

## Offline tests

From the repository root:

```sh
python -m unittest discover -s tests -p 'test_tri_maza*.py' -v
```

Seventeen test methods passed locally, covering exact atomic-unit conversion,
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

## Required before upstream submission

- Confirm supported node versions, RPC contracts, genesis identity and
  test-chain addressing; TRI and MAZA need their own native adapter checks.
- Implement authenticated RPC transport, Bitcart's daemon protocol, durable wallet/address allocation,
  transaction synchronization, and confirmation/reorg accounting. Never
  settle solely on mempool observation or unverified RPC metadata.
- Implement chain-specific SDK classes, currency formatting and Docker
  configuration after the adapter works.
- Exercise isolated new invoices, partial/multiple/overpayments, duplicate
  notifications, unconfirmed and confirmed transitions, restarts, reorgs, node
  outages and wrong-chain configurations, with no production keys or funds.
- Verify both integrations in Bitcart CI and open separate upstream changes
  where appropriate. Keep them unlisted until end-to-end tests pass.
