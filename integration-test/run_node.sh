#!/bin/bash
# Runs inside the cardano-node container: creates a fresh single-pool devnet that starts
# directly in the Conway era (at the protocol version of specs/shelley.json) and runs the
# block producing node.
set -euo pipefail

OUT=/devnet
rm -rf "$OUT"/env "$OUT"/db "$OUT"/ipc
mkdir -p "$OUT"/ipc
ENV="$OUT"/env

cardano-cli conway genesis create-testnet-data \
  --spec-shelley /code/specs/shelley.json \
  --spec-alonzo /code/specs/alonzo.json \
  --spec-conway /code/specs/conway.json \
  --pools 1 \
  --stake-delegators 1 \
  --utxo-keys 2 \
  --total-supply 45000000000000000 \
  --delegated-supply 9000000000000000 \
  --testnet-magic 42 \
  --start-time "$(date -u -d '+5 seconds' +%Y-%m-%dT%H:%M:%SZ)" \
  --out-dir "$ENV"

hash() { cardano-cli hash genesis-file --genesis "$ENV/$1-genesis.json"; }
jq -n \
  --arg byron "$(cardano-cli byron genesis print-genesis-hash --genesis-json "$ENV"/byron-genesis.json)" \
  --arg shelley "$(hash shelley)" --arg alonzo "$(hash alonzo)" \
  --arg conway "$(hash conway)" --arg dijkstra "$(hash dijkstra)" '{
  Protocol: "Cardano",
  RequiresNetworkMagic: "RequiresMagic",
  "LastKnownBlockVersion-Major": 3,
  "LastKnownBlockVersion-Minor": 1,
  "LastKnownBlockVersion-Alt": 0,
  ByronGenesisFile: "byron-genesis.json", ByronGenesisHash: $byron,
  ShelleyGenesisFile: "shelley-genesis.json", ShelleyGenesisHash: $shelley,
  AlonzoGenesisFile: "alonzo-genesis.json", AlonzoGenesisHash: $alonzo,
  ConwayGenesisFile: "conway-genesis.json", ConwayGenesisHash: $conway,
  DijkstraGenesisFile: "dijkstra-genesis.json", DijkstraGenesisHash: $dijkstra,
  ExperimentalProtocolsEnabled: false,
  ExperimentalHardForksEnabled: false,
  TestShelleyHardForkAtEpoch: 0,
  TestAllegraHardForkAtEpoch: 0,
  TestMaryHardForkAtEpoch: 0,
  TestAlonzoHardForkAtEpoch: 0,
  TestBabbageHardForkAtEpoch: 0,
  TestConwayHardForkAtEpoch: 0,
  EnableP2P: true,
  TurnOnLogging: true,
  UseTraceDispatcher: true,
  TraceOptions: {"": {severity: "Notice", detail: "DNormal", backends: ["Stdout MachineFormat"]}}
}' > "$ENV"/config.json
echo '{"localRoots": [], "publicRoots": [], "useLedgerAfterSlot": -1}' > "$ENV"/topology.json

POOL="$ENV"/pools-keys/pool1
chmod 600 "$POOL"/*.skey
echo "devnet created in $ENV, starting node"
exec cardano-node run \
  --config "$ENV"/config.json \
  --topology "$ENV"/topology.json \
  --database-path "$OUT"/db \
  --socket-path "$OUT"/ipc/node.socket \
  --shelley-kes-key "$POOL"/kes.skey \
  --shelley-vrf-key "$POOL"/vrf.skey \
  --shelley-operational-certificate "$POOL"/opcert.cert \
  --host-addr 0.0.0.0 \
  --port 3001
