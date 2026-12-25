#!/bin/bash
# Runs inside the cardano-node container (docker compose exec): sets the complete mainnet
# cost models with a protocol parameter update governance action.
# The genesis files only accept the cost models with their original number of parameters, which
# lack the builtins added since. The devnet's governance thresholds are zero, so the action is
# ratified without votes and enacted two epoch boundaries after submission.
set -euo pipefail

export CARDANO_NODE_SOCKET_PATH=/devnet/ipc/node.socket
MAGIC=42
ENV=/devnet/env
WORK=$(mktemp -d)
# utxo2 pays for the action, utxo1 is left to the tests
KEY="$ENV"/utxo-keys/utxo2
ADDR=$(cardano-cli conway address build --payment-verification-key-file "$KEY"/utxo.vkey --testnet-magic "$MAGIC")

if [ "$(cardano-cli conway query protocol-parameters --testnet-magic "$MAGIC" | jq '.costModels.PlutusV3 | length')" = \
     "$(jq '.costModels.PlutusV3 | length' /code/specs/mainnet-protocol-params.json)" ]; then
  echo "[gov] cost models already set"
  exit 0
fi

jq '.costModels' /code/specs/mainnet-protocol-params.json > "$WORK"/cost-models.json
echo '{"title": "set the mainnet cost models"}' > "$WORK"/anchor.json
# `transaction build` downloads the anchor and checks its hash, so serve it locally
{
  printf 'HTTP/1.0 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n' "$(stat -c%s "$WORK"/anchor.json)"
  cat "$WORK"/anchor.json
} > "$WORK"/anchor.http
socat TCP-LISTEN:18080,bind=127.0.0.1,fork,reuseaddr SYSTEM:"cat $WORK/anchor.http" &
trap 'kill $! 2>/dev/null || true' EXIT
sleep 1

cardano-cli conway governance action create-protocol-parameters-update \
  --testnet \
  --governance-action-deposit "$(cardano-cli conway query protocol-parameters --testnet-magic "$MAGIC" | jq .govActionDeposit)" \
  --deposit-return-stake-verification-key-file "$ENV"/stake-delegators/delegator1/staking.vkey \
  --anchor-url "http://127.0.0.1:18080/anchor.json" \
  --anchor-data-hash "$(cardano-cli hash anchor-data --file-text "$WORK"/anchor.json)" \
  --cost-model-file "$WORK"/cost-models.json \
  --out-file "$WORK"/action

cardano-cli conway transaction build \
  --testnet-magic "$MAGIC" \
  --tx-in "$(cardano-cli conway query utxo --address "$ADDR" --testnet-magic "$MAGIC" --output-json | jq -r 'keys[0]')" \
  --change-address "$ADDR" \
  --proposal-file "$WORK"/action \
  --out-file "$WORK"/tx.raw
cardano-cli conway transaction sign \
  --testnet-magic "$MAGIC" \
  --tx-body-file "$WORK"/tx.raw \
  --signing-key-file "$KEY"/utxo.skey \
  --out-file "$WORK"/tx.signed
cardano-cli conway transaction submit --testnet-magic "$MAGIC" --tx-file "$WORK"/tx.signed
echo "[gov] submitted the cost model update, waiting for its enactment (two epoch boundaries)"

for i in $(seq 1 120); do
  LENGTHS=$(cardano-cli conway query protocol-parameters --testnet-magic "$MAGIC" | jq -c '.costModels | map_values(length)')
  if [ "$LENGTHS" = "$(jq -c '.costModels | map_values(length)' /code/specs/mainnet-protocol-params.json)" ]; then
    echo "[gov] cost models set: $LENGTHS"
    exit 0
  fi
  echo "[gov] epoch $(cardano-cli conway query tip --testnet-magic "$MAGIC" | jq .epoch), cost models $LENGTHS"
  sleep 5
done
echo "[gov] ERROR: the cost models were not updated in time" >&2
exit 1
