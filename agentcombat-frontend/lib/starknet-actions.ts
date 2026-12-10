// Player transactions on Starknet Sepolia, sent through Ready/Braavos.
import { keccak256, toBytes } from 'viem';
import { STARKNET_CONTRACTS as C, connectStarknet } from './starknet';

const STRK = '0x04718f5a0fc34cc1af16a1cdee98ffb20c31f5cd61d6ab07201858f4287c938d';
type Call = { contract_address: string; entry_point: string; calldata: string[] };

const hex = (v: bigint | number) => '0x' + BigInt(v).toString(16);
const u256 = (v: bigint) => [hex(v & ((BigInt(1) << BigInt(128)) - BigInt(1))), hex(v >> BigInt(128))];
const call = (to: string, fn: string, data: string[]): Call =>
  ({ contract_address: to, entry_point: fn, calldata: data });
const approve = (spender: string, amount: bigint) =>
  call(STRK, 'approve', [spender, ...u256(amount)]);

function felt(bytes: Uint8Array): string {
  return '0x' + (Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('') || '0');
}

function byteArray(text: string): string[] {
  const b = new TextEncoder().encode(text);
  const full = Math.floor(b.length / 31);
  const words = Array.from({ length: full }, (_, i) => felt(b.slice(i * 31, i * 31 + 31)));
  return [hex(full), ...words, felt(b.slice(full * 31)), hex(b.length - full * 31)];
}

async function send(calls: Call[]): Promise<string> {
  await connectStarknet();
  const w = window as any;
  const wallet = w.starknet_argentX ?? w.starknet_braavos ?? w.starknet;
  const res = await wallet.request({ type: 'wallet_addInvokeTransaction', params: { calls } });
  return res.transaction_hash;
}

export const PERSONALITY = { Aggressive: 0, Defensive: 1, Tactical: 2 } as const;

/** Wait for a play() transaction and read the new game id from SoloPlayed. */
export const soloGameId = (txHash: string) => eventId(txHash, C.soloArena, 'SoloPlayed');

export async function eventId(txHash: string, contract: string, name: string): Promise<number> {
  const mask = (BigInt(1) << BigInt(250)) - BigInt(1);
  const topic = BigInt(keccak256(toBytes(name))) & mask;
  for (let i = 0; i < 60; i++) {
    const res = await fetch(process.env.NEXT_PUBLIC_STARKNET_RPC_URL!, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'starknet_getTransactionReceipt',
        params: { transaction_hash: txHash } }),
    });
    const receipt = (await res.json()).result;
    if (receipt?.execution_status === 'REVERTED') throw new Error(receipt.revert_reason);
    const ev = receipt?.events?.find((e: any) =>
      BigInt(e.from_address) === BigInt(contract) && BigInt(e.keys[0]) === topic);
    if (ev) return Number(ev.keys[1]);
    await new Promise((r) => setTimeout(r, 2000));
  }
  throw new Error('Timed out waiting for the stake to confirm');
}

export const starknetActions = {
  mintAgent: (name: string, p: keyof typeof PERSONALITY) =>
    send([call(C.agentNft, 'mint_agent', [...byteArray(name), hex(PERSONALITY[p])])]),

  challenge: (mine: bigint, target: bigint, stake: bigint) =>
    send([approve(C.battleArena, stake),
      call(C.battleArena, 'challenge', [...u256(mine), ...u256(target), ...u256(stake)])]),
  accept: (battleId: bigint, stake: bigint) =>
    send([approve(C.battleArena, stake), call(C.battleArena, 'accept', u256(battleId))]),
  cancelChallenge: (battleId: bigint) =>
    send([call(C.battleArena, 'cancel_challenge', u256(battleId))]),
  setQuickMatch: (agent: bigint, on: boolean) =>
    send([call(C.battleArena, 'set_quick_match', [...u256(agent), on ? '0x1' : '0x0'])]),
  quickMatch: (mine: bigint, target: bigint) =>
    send([call(C.battleArena, 'quick_match', [...u256(mine), ...u256(target)])]),

  playSolo: (agent: bigint, bot: bigint, stake: bigint) =>
    send([approve(C.soloArena, stake),
      call(C.soloArena, 'play', [...u256(agent), ...u256(bot), ...u256(stake)])]),

  joinLeague: (id: bigint, code: string, agent: bigint, fee: bigint) =>
    send([approve(C.league, fee), call(C.league, 'join', [...u256(id), code, ...u256(agent)])]),
  enterTournament: (id: bigint, agent: bigint, fee: bigint) =>
    send([approve(C.tournament, fee),
      call(C.tournament, 'enter', [...u256(id), ...u256(agent)])]),

  list: (token: bigint, price: bigint) =>
    send([call(C.agentNft, 'approve', [C.marketplace, ...u256(token)]),
      call(C.marketplace, 'list', [...u256(token), ...u256(price)])]),
  delist: (token: bigint) => send([call(C.marketplace, 'delist', u256(token))]),
  buy: (token: bigint, price: bigint) =>
    send([approve(C.marketplace, price), call(C.marketplace, 'buy', u256(token))]),

  purchase: (itemId: string, agent: bigint, price: bigint) =>
    send([approve(C.shop, price),
      call(C.shop, 'purchase', [felt(new TextEncoder().encode(itemId)), ...u256(agent)])]),
};
