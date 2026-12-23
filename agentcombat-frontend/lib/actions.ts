/**
 * Every on-chain thing a player can do, on whichever network they're on.
 * Views call these and never deal with a chain directly.
 *
 * Base pays in native ETH attached to the call. Starknet has no native
 * value, so STRK is approved and the contract pulls it — both calls go out
 * as one transaction, so the player still confirms once.
 */
import { poseidonHashMany } from '@scure/starknet';
import {
  isAddress, keccak256, toBytes, type Abi, type Address,
} from 'viem';
import { getPublicClient } from './chain';
import {
  ADDRESSES, AGENT_NFT_ABI, BATTLE_ARENA_ABI, LEAGUE_ABI, SHOP_ABI,
  SOLO_ARENA_ABI, TOURNAMENT_ABI,
} from './contracts';
import { getNetwork } from './network';
import {
  isStarknetAddress, readStarknet, sendStarknet, starknetEventId, STRK,
  STARKNET_CONTRACTS as SN, type Call,
} from './starknet';
import { eventArgs, sendEth, writeContract } from './tx';

export interface NewLeague {
  entryFee: bigint;
  maxPlayers: number;
  start: number; // unix seconds
  end: number;
  /** '' = public room */
  code: string;
}

/** Ids are null if the transaction worked but its event wasn't found. */
interface Actions {
  balance(address: string): Promise<bigint>;
  isAddress(value: string): boolean;
  send(from: string, to: string, amount: bigint): Promise<string>;

  mintAgent(account: string, name: string, personality: number): Promise<bigint | null>;

  quickMatch(account: string, mine: number, target: number): Promise<bigint | null>;
  challenge(account: string, mine: number, target: number, stake: bigint): Promise<bigint | null>;
  accept(account: string, battleId: bigint, stake: bigint): Promise<void>;
  setQuickMatch(account: string, agent: number, on: boolean): Promise<void>;

  playSolo(account: string, agent: number, bot: number, stake: bigint): Promise<bigint | null>;
  reclaimSolo(account: string, gameId: number): Promise<void>;
  /** 0 none, 1 pending, 2 resolved, 3 reclaimed */
  soloStatus(gameId: number): Promise<number>;

  createLeague(account: string, league: NewLeague): Promise<void>;
  joinLeague(account: string, id: bigint, code: string, agent: number, fee: bigint): Promise<void>;
  enterTournament(account: string, id: bigint, agent: number, fee: bigint): Promise<void>;

  /** 0 = not for sale */
  shopPrice(itemId: string): Promise<bigint>;
  purchase(account: string, itemId: string, price: bigint): Promise<void>;
}

// ------------------------------------------------------------------ Base

const write = (
  address: Address, abi: unknown, functionName: string,
  account: string, args: readonly unknown[], value?: bigint,
) => writeContract({ address, abi: abi as Abi, functionName, args, value, account: account as Address });

const read = (address: Address, abi: unknown, functionName: string, args: readonly unknown[]) => {
  if (address === '0x') throw new Error('Contract address not configured');
  return getPublicClient().readContract({ address, abi: abi as Abi, functionName, args });
};

const baseActions: Actions = {
  balance: (address) => getPublicClient().getBalance({ address: address as Address }),
  isAddress: (v) => isAddress(v),
  send: (from, to, amount) => sendEth(from as Address, to as Address, amount),

  async mintAgent(account, name, personality) {
    const r = await write(ADDRESSES.agentNFT, AGENT_NFT_ABI, 'mintAgent', account, [name, personality]);
    return eventArgs<{ tokenId: bigint }>(r, AGENT_NFT_ABI as any, 'AgentMinted')?.tokenId ?? null;
  },

  async quickMatch(account, mine, target) {
    const r = await write(ADDRESSES.battleArena, BATTLE_ARENA_ABI, 'quickMatch', account,
      [BigInt(mine), BigInt(target)]);
    return eventArgs<{ battleId: bigint }>(r, BATTLE_ARENA_ABI as any, 'QuickMatchStarted')?.battleId ?? null;
  },
  async challenge(account, mine, target, stake) {
    const r = await write(ADDRESSES.battleArena, BATTLE_ARENA_ABI, 'challenge', account,
      [BigInt(mine), BigInt(target)], stake);
    return eventArgs<{ battleId: bigint }>(r, BATTLE_ARENA_ABI as any, 'ChallengeCreated')?.battleId ?? null;
  },
  async accept(account, battleId, stake) {
    await write(ADDRESSES.battleArena, BATTLE_ARENA_ABI, 'accept', account, [battleId], stake);
  },
  async setQuickMatch(account, agent, on) {
    await write(ADDRESSES.battleArena, BATTLE_ARENA_ABI, 'setQuickMatch', account, [BigInt(agent), on]);
  },

  async playSolo(account, agent, bot, stake) {
    const r = await write(ADDRESSES.soloArena, SOLO_ARENA_ABI, 'play', account,
      [BigInt(agent), BigInt(bot)], stake);
    return eventArgs<{ gameId: bigint }>(r, SOLO_ARENA_ABI as any, 'SoloPlayed')?.gameId ?? null;
  },
  async reclaimSolo(account, gameId) {
    await write(ADDRESSES.soloArena, SOLO_ARENA_ABI, 'reclaim', account, [BigInt(gameId)]);
  },
  async soloStatus(gameId) {
    const g = await read(ADDRESSES.soloArena, SOLO_ARENA_ABI, 'getGame', [BigInt(gameId)]);
    return Number((g as readonly unknown[])[4]);
  },

  async createLeague(account, l) {
    await write(ADDRESSES.league, LEAGUE_ABI, 'createLeague', account, [
      l.entryFee, l.maxPlayers, BigInt(l.start), BigInt(l.end),
      l.code ? keccak256(toBytes(l.code)) : `0x${'0'.repeat(64)}`,
    ]);
  },
  async joinLeague(account, id, code, agent, fee) {
    await write(ADDRESSES.league, LEAGUE_ABI, 'join', account, [id, code, BigInt(agent)], fee);
  },
  async enterTournament(account, id, agent, fee) {
    await write(ADDRESSES.tournament, TOURNAMENT_ABI, 'enter', account, [id, BigInt(agent)], fee);
  },

  async shopPrice(itemId) {
    return await read(ADDRESSES.shop, SHOP_ABI, 'priceOf', [itemId]) as bigint;
  },
  async purchase(account, itemId, price) {
    await write(ADDRESSES.shop, SHOP_ABI, 'purchase', account, [itemId, BigInt(0)], price);
  },
};

// -------------------------------------------------------------- Starknet

const hex = (v: bigint | number) => '0x' + BigInt(v).toString(16);
const MASK128 = (BigInt(1) << BigInt(128)) - BigInt(1);
const u256 = (v: bigint | number) =>
  [hex(BigInt(v) & MASK128), hex(BigInt(v) >> BigInt(128))];

const feltOf = (bytes: Uint8Array) =>
  '0x' + (Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('') || '0');

/** Cairo short string: up to 31 ASCII characters in one felt. */
export function shortString(text: string): string {
  if (!/^[\x20-\x7e]{0,31}$/.test(text)) {
    throw new Error('Codes on Starknet can be at most 31 plain characters');
  }
  return feltOf(toBytes(text));
}

/** Cairo ByteArray: 31-byte words, then the remainder and its length. */
export function byteArray(text: string): string[] {
  const b = toBytes(text);
  const full = Math.floor(b.length / 31);
  const words = Array.from({ length: full }, (_, i) => feltOf(b.slice(i * 31, i * 31 + 31)));
  return [hex(full), ...words, feltOf(b.slice(full * 31)), hex(b.length - full * 31)];
}

const call = (to: string, fn: string, data: string[]): Call =>
  ({ contract_address: to, entry_point: fn, calldata: data });

/** A call that spends `amount` STRK: approve exactly that much, then call. */
const paid = (to: string, fn: string, data: string[], amount: bigint): Call[] => [
  ...(amount > BigInt(0) ? [call(STRK, 'approve', [to, ...u256(amount)])] : []),
  call(to, fn, data),
];

const starknetActions: Actions = {
  async balance(address) {
    const [low, high] = await readStarknet(STRK, 'balance_of', [address]);
    return low + (high << BigInt(128));
  },
  isAddress: isStarknetAddress,
  async send(from, to, amount) {
    return (await sendStarknet(from, [call(STRK, 'transfer', [to, ...u256(amount)])])).transaction_hash;
  },

  async mintAgent(account, name, personality) {
    const r = await sendStarknet(account,
      [call(SN.agentNft, 'mint_agent', [...byteArray(name), hex(personality)])]);
    return starknetEventId(r, SN.agentNft, 'AgentMinted');
  },

  async quickMatch(account, mine, target) {
    const r = await sendStarknet(account,
      [call(SN.battleArena, 'quick_match', [...u256(mine), ...u256(target)])]);
    return starknetEventId(r, SN.battleArena, 'QuickMatchStarted');
  },
  async challenge(account, mine, target, stake) {
    const r = await sendStarknet(account, paid(SN.battleArena, 'challenge',
      [...u256(mine), ...u256(target), ...u256(stake)], stake));
    return starknetEventId(r, SN.battleArena, 'ChallengeCreated');
  },
  async accept(account, battleId, stake) {
    await sendStarknet(account, paid(SN.battleArena, 'accept', u256(battleId), stake));
  },
  async setQuickMatch(account, agent, on) {
    await sendStarknet(account,
      [call(SN.battleArena, 'set_quick_match', [...u256(agent), hex(on ? 1 : 0)])]);
  },

  async playSolo(account, agent, bot, stake) {
    const r = await sendStarknet(account, paid(SN.soloArena, 'play',
      [...u256(agent), ...u256(bot), ...u256(stake)], stake));
    return starknetEventId(r, SN.soloArena, 'SoloPlayed');
  },
  async reclaimSolo(account, gameId) {
    await sendStarknet(account, [call(SN.soloArena, 'reclaim', u256(gameId))]);
  },
  async soloStatus(gameId) {
    // Game: player, agent_id(2), bot_id(2), stake(2), created_at, status, …
    return Number((await readStarknet(SN.soloArena, 'get_game', u256(gameId)))[8]);
  },

  async createLeague(account, l) {
    const codeHash = l.code ? hex(poseidonHashMany([BigInt(shortString(l.code))])) : '0x0';
    await sendStarknet(account, [call(SN.league, 'create_league',
      [...u256(l.entryFee), hex(l.maxPlayers), hex(l.start), hex(l.end), codeHash])]);
  },
  async joinLeague(account, id, code, agent, fee) {
    await sendStarknet(account, paid(SN.league, 'join',
      [...u256(id), shortString(code), ...u256(agent)], fee));
  },
  async enterTournament(account, id, agent, fee) {
    await sendStarknet(account, paid(SN.tournament, 'enter', [...u256(id), ...u256(agent)], fee));
  },

  async shopPrice(itemId) {
    const [low, high] = await readStarknet(SN.shop, 'price_of', [shortString(itemId)]);
    return low + (high << BigInt(128));
  },
  async purchase(account, itemId, price) {
    await sendStarknet(account,
      paid(SN.shop, 'purchase', [shortString(itemId), ...u256(0)], price));
  },
};

/** Actions for the player's current network. */
export const onchain = (): Actions =>
  getNetwork().id === 'starknet' ? starknetActions : baseActions;
