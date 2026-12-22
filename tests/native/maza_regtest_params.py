"""Initialize missing legacy regtest parameters for the disposable build only."""

import sys
from pathlib import Path


def main() -> None:
    path = Path(sys.argv[1])
    original = path.read_text()
    prefix, marker, suffix = original.partition("class CRegTestParams : public CChainParams {")
    if not marker:
        raise RuntimeError("Pinned regtest class missing")
    regtest, end, rest = suffix.partition("\n};")
    if not end:
        raise RuntimeError("Pinned regtest class boundary missing")
    limit = '        consensus.powLimitSHA = uint256S("7fffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff");'
    if regtest.count(limit) != 1 or "powTypeLimits" in regtest or "startingDifficulty" in regtest:
        raise RuntimeError("Regtest parameters changed; re-review source")
    # The existing regtest SHA target is unchanged. Fill in defaults that were
    # never ported when MinotaurX support was added; keep the legacy test chain.
    regtest = regtest.replace(
        limit,
        limit
        + """
        consensus.powLimit = consensus.powLimitSHA;
        consensus.startingDifficulty = consensus.powLimitSHA;
        consensus.powTypeLimits.assign(NUM_BLOCK_TYPES, consensus.powLimitSHA);
        consensus.powForkTime = std::numeric_limits<uint32_t>::max();
        consensus.vDeployments[Consensus::DEPLOYMENT_MINOTAURX].bit = 7;
        consensus.vDeployments[Consensus::DEPLOYMENT_MINOTAURX].nStartTime = std::numeric_limits<int64_t>::max();
        consensus.vDeployments[Consensus::DEPLOYMENT_MINOTAURX].nTimeout = Consensus::BIP9Deployment::NO_TIMEOUT;
        consensus.minHiveCheckBlock = std::numeric_limits<int>::max();
        consensus.lwmaAveragingWindow = 90;""",
    )
    updated = prefix + marker + regtest + end + rest
    assert updated.split(marker, 1)[0] == original.split(marker, 1)[0]
    assert updated.rsplit(end, 1)[-1] == original.rsplit(end, 1)[-1]
    path.write_text(updated)


if __name__ == "__main__":
    main()
