import { ethers } from "hardhat";
import * as dotenv from "dotenv";
// The backend's own settings: the contracts must trust the wallet it signs with.
dotenv.config({ path: "../agentcombat-backend/.env", override: !process.env.SKIP_BACKEND_ENV });

/** Point the deployed contracts at the backend's GAME_SERVER_ADDRESS.
 *  Run by the owner; skips whatever is already right. */
async function main() {
  const env = (k: string) => {
    if (!process.env[k]) throw new Error(`${k} is not set`);
    return process.env[k] as string;
  };
  const server = ethers.getAddress(env("GAME_SERVER_ADDRESS"));
  console.log("Game server:", server);

  for (const [name, key] of [
    ["BattleArena", "BATTLE_ARENA_ADDRESS"],
    ["SoloArena", "SOLO_ARENA_ADDRESS"],
    ["League", "LEAGUE_ADDRESS"],
    ["Tournament", "TOURNAMENT_ADDRESS"],
  ]) {
    const c: any = await ethers.getContractAt(name, env(key));
    if ((await c.gameServer()) === server) { console.log(`${name}: already set`); continue; }
    await (await c.setGameServer(server)).wait();
    console.log(`${name}: updated`);
  }

  const nft: any = await ethers.getContractAt("AgentNFT", env("AGENT_NFT_ADDRESS"));
  if (await nft.arenas(server)) return console.log("AgentNFT: already authorized");
  await (await nft.setArena(server, true)).wait();
  console.log("AgentNFT: authorized for stat boosts");
}

main().catch((e) => { console.error(e); process.exitCode = 1; });
