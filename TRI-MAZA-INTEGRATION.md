# Experimental TRI and MAZA Bitcart integration

This branch contains an offline receive-side invoice policy, not an installed
Bitcart currency. No supported-currency registry is changed. It cannot allocate
addresses, query nodes, settle invoices, sign or broadcast transactions.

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
python -m unittest discover -s tests -p test_tri_maza_policy.py -v
```

Seven test methods passed locally, covering exact atomic-unit conversion,
bounds, malformed values, checksum and network rejection, unsupported P2SH
and payment URIs. MAZA address tests use synthetic public payloads; TRI includes
a published SDK address fixture.

## Required before upstream submission

- Confirm supported node versions, RPC contracts, genesis identity and
  test-chain addressing; TRI and MAZA need their own native adapter checks.
- Implement Bitcart's daemon protocol, durable wallet/address allocation,
  transaction synchronization, and confirmation/reorg accounting. Never
  settle solely on mempool observation or unverified RPC metadata.
- Implement chain-specific SDK classes, currency formatting and Docker
  configuration after the adapter works.
- Exercise isolated new invoices, partial/multiple/overpayments, duplicate
  notifications, unconfirmed and confirmed transitions, restarts, reorgs, node
  outages and wrong-chain configurations, with no production keys or funds.
- Verify both integrations in Bitcart CI and open separate upstream changes
  where appropriate. Keep them unlisted until end-to-end tests pass.
