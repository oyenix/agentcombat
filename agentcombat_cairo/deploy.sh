#!/usr/bin/env bash
set -uo pipefail

NET="--network sepolia"
DEPLOYER=0x066f362b55a15e3c0b552070d57430c7e7a8672ee2cd086fb7fcee4eaaa3de50
STRK=0x04718f5a0fc34cc1af16a1cdee98ffb20c31f5cd61d6ab07201858f4287c938d   # stake token (stand-in for BOT)
SERVER=$DEPLOYER                                                          # game server signer
BASE_URI="https://agentcombat.xyz/metadata/"                              # change to your metadata URL

declare_contract() {
  local name=$1 out hash=""
  echo "  declaring $name..." >&2
  if out=$(sncast --wait declare $NET --contract-name "$name" 2>&1); then
    hash=$(echo "$out" | grep -i "class hash" | grep -oE '0x[0-9a-fA-F]+' | head -1)
  elif echo "$out" | grep -qi "already declared"; then
    hash=$(sncast utils class-hash --contract-name "$name" 2>/dev/null | grep -oE '0x[0-9a-fA-F]+' | head -1)
  fi
  if [ -z "$hash" ]; then
    echo "DECLARE FAILED for $name:" >&2
    echo "$out" >&2
    exit 1
  fi
  echo "$hash"
}

deploy_contract() {
  local label=$1 hash=$2 args=$3 out addr
  out=$(sncast deploy $NET --class-hash "$hash" --arguments "$args" 2>&1)
  addr=$(echo "$out" | grep -i "contract address" | grep -oE '0x[0-9a-fA-F]+' | head -1)
  if [ -z "$addr" ]; then
    echo "DEPLOY FAILED for $label:" >&2
    echo "$out" >&2
    exit 1
  fi
  echo "$addr"
}

echo "Declaring..."
for c in AgentNFT BattleArena SoloArena League Tournament Marketplace Shop; do
  h=$(declare_contract $c) || exit 1
  declare -g "H_$c=$h"
  echo "  $c: $h"
  sleep 5
done

echo "Deploying..."
NFT=$(deploy_contract AgentNFT "$H_AgentNFT" "\"$BASE_URI\", $DEPLOYER") || exit 1;                   echo "  AgentNFT:    $NFT";    sleep 8
BATTLE=$(deploy_contract BattleArena "$H_BattleArena" "$NFT, $STRK, $SERVER, $DEPLOYER") || exit 1;  echo "  BattleArena: $BATTLE"; sleep 8
SOLO=$(deploy_contract SoloArena "$H_SoloArena" "$NFT, $STRK, $SERVER, $DEPLOYER") || exit 1;        echo "  SoloArena:   $SOLO";   sleep 8
LEAGUE=$(deploy_contract League "$H_League" "$NFT, $STRK, $SERVER, $DEPLOYER") || exit 1;            echo "  League:      $LEAGUE"; sleep 8
TOURN=$(deploy_contract Tournament "$H_Tournament" "$NFT, $STRK, $SERVER, $DEPLOYER") || exit 1;     echo "  Tournament:  $TOURN";  sleep 8
MARKET=$(deploy_contract Marketplace "$H_Marketplace" "$NFT, $STRK, $DEPLOYER") || exit 1;           echo "  Marketplace: $MARKET"; sleep 8
SHOP=$(deploy_contract Shop "$H_Shop" "$STRK, $DEPLOYER") || exit 1;                                 echo "  Shop:        $SHOP";   sleep 8

echo "Authorizing BattleArena on AgentNFT..."
sncast invoke $NET --contract-address "$NFT" --function set_arena --arguments "$BATTLE, true"

cat > deployments.sepolia.env <<EOF
AGENT_NFT=$NFT
BATTLE_ARENA=$BATTLE
SOLO_ARENA=$SOLO
LEAGUE=$LEAGUE
TOURNAMENT=$TOURN
MARKETPLACE=$MARKET
SHOP=$SHOP
STAKE_TOKEN=$STRK
GAME_SERVER=$SERVER
EOF
echo "Done -> deployments.sepolia.env"