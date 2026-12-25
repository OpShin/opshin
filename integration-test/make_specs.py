"""
Generates the genesis specification files in specs/ for the local devnet.

Protocol parameters (protocol version, cost models, fees, limits) are taken from a snapshot
of the current mainnet parameters, so contracts are tested under mainnet conditions.
Timing parameters are changed to make the devnet fast.

Refresh the snapshot with:
    curl -s https://api.koios.rest/api/v1/cli_protocol_params -o specs/mainnet-protocol-params.json
    python make_specs.py
"""

import json
from fractions import Fraction
from pathlib import Path

SPECS = Path(__file__).parent / "specs"

# fast devnet: 0.1s slots, a block every ~0.2s, 50s epochs.
# Transactions with scripts must be valid only up to 3k/f slots (12s) in the future, as the
# node can not convert later slots to times (see TTL_OFFSET in test/devnet_utils.py)
SLOT_LENGTH = 0.1
ACTIVE_SLOTS_COEFF = 0.5
SECURITY_PARAM = 20
EPOCH_LENGTH = 500


def as_number(x):
    # the ledger expects rationals in genesis files, keep integers as integers
    return int(x) if Fraction(str(x)).denominator == 1 else x


def main():
    p = json.loads((SPECS / "mainnet-protocol-params.json").read_text())
    shelley = {
        "activeSlotsCoeff": ACTIVE_SLOTS_COEFF,
        "epochLength": EPOCH_LENGTH,
        "maxKESEvolutions": 60,
        "maxLovelaceSupply": 45000000000000000,
        "networkId": "Testnet",
        "networkMagic": 42,
        "protocolParams": {
            "a0": as_number(p["poolPledgeInfluence"]),
            "decentralisationParam": 0,
            "eMax": p["poolRetireMaxEpoch"],
            "extraEntropy": {"tag": "NeutralNonce"},
            "keyDeposit": p["stakeAddressDeposit"],
            "maxBlockBodySize": p["maxBlockBodySize"],
            "maxBlockHeaderSize": p["maxBlockHeaderSize"],
            "maxTxSize": p["maxTxSize"],
            "minFeeA": p["txFeePerByte"],
            "minFeeB": p["txFeeFixed"],
            "minPoolCost": p["minPoolCost"],
            "minUTxOValue": 0,
            "nOpt": p["stakePoolTargetNum"],
            "poolDeposit": p["stakePoolDeposit"],
            "protocolVersion": p["protocolVersion"],
            "rho": as_number(p["monetaryExpansion"]),
            "tau": as_number(p["treasuryCut"]),
        },
        "securityParam": SECURITY_PARAM,
        "slotLength": SLOT_LENGTH,
        "slotsPerKESPeriod": 129600,
        "updateQuorum": 2,
        # set by create-testnet-data
        "systemStart": "2020-01-01T00:00:00Z",
        "genDelegs": {},
        "initialFunds": {},
        "staking": {"pools": {}, "stake": {}},
    }
    alonzo = {
        "collateralPercentage": p["collateralPercentage"],
        "executionPrices": p["executionUnitPrices"],
        # the Alonzo genesis only accepts the original number of parameters (opshin only
        # produces PlutusV3 scripts, whose cost model in the Conway genesis is complete)
        "costModels": {
            "PlutusV1": p["costModels"]["PlutusV1"][:166],
            "PlutusV2": p["costModels"]["PlutusV2"][:175],
        },
        # the Babbage translation divides by 8 (bytes per word)
        "lovelacePerUTxOWord": p["utxoCostPerByte"] * 8,
        "maxBlockExUnits": p["maxBlockExecutionUnits"],
        "maxCollateralInputs": p["maxCollateralInputs"],
        "maxTxExUnits": p["maxTxExecutionUnits"],
        "maxValueSize": p["maxValueSize"],
    }
    conway = {
        "committee": {"members": {}, "threshold": 0},
        "committeeMaxTermLength": p["committeeMaxTermLength"],
        "committeeMinSize": 0,
        "constitution": {"anchor": {"dataHash": "0" * 64, "url": ""}},
        "dRepActivity": p["dRepActivity"],
        "dRepDeposit": p["dRepDeposit"],
        # zero thresholds: governance actions (e.g. setting the full cost models, see
        # setup_governance.sh) are ratified without votes
        "dRepVotingThresholds": {k: 0 for k in p["dRepVotingThresholds"]},
        "govActionDeposit": p["govActionDeposit"],
        "govActionLifetime": p["govActionLifetime"],
        "minFeeRefScriptCostPerByte": p["minFeeRefScriptCostPerByte"],
        # the genesis only accepts the original number of parameters, the complete cost
        # models are set by a governance action after the start (setup_governance.sh)
        "plutusV3CostModel": p["costModels"]["PlutusV3"][:251],
        "poolVotingThresholds": {k: 0 for k in p["poolVotingThresholds"]},
    }
    for name, spec in (("shelley", shelley), ("alonzo", alonzo), ("conway", conway)):
        (SPECS / f"{name}.json").write_text(json.dumps(spec, indent=2) + "\n")
    print(
        f"protocol version {p['protocolVersion']}, cost model lengths",
        {k: len(v) for k, v in p["costModels"].items()},
    )


if __name__ == "__main__":
    main()
