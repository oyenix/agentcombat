import { keccak256, toBytes } from 'viem';
import { getStarknetKey, loadSession, waitForUnlock, walletApi } from './embedded-wallet';

export const SN_SEPOLIA = '0x534e5f5345504f4c4941';

const RPC_URL =
  process.env.NEXT_PUBLIC_STARKNET_RPC_URL || 'https://starknet-sepolia-rpc.publicnode.com';

/** The token the contracts were deployed with */
export const STRK = process.env.NEXT_PUBLIC_STARKNET_TOKEN
  || '0x04718f5a0fc34cc1af16a1cdee98ffb20c31f5cd61d6ab07201858f4287c938d';

/** Set in the env; defaults are the current Starknet Sepolia deployment. */
export const STARKNET_CONTRACTS = {
  agentNft: process.env.NEXT_PUBLIC_STARKNET_AGENT_NFT
    || '0x014019c349cfe4fc1684faa7bd0e244fd0f5bb02f6295f9f7eef6de92035ae3b',
  battleArena: process.env.NEXT_PUBLIC_STARKNET_BATTLE_ARENA
    || '0x0345a2834588186c5c211ba414833dab5e9fd926b0f08b8ba287c38d302f862c',
  soloArena: process.env.NEXT_PUBLIC_STARKNET_SOLO_ARENA
    || '0x02fed8d9b047c40a07eb074ee61430bb150972d31562318892c249578b3c1e2e',
  league: process.env.NEXT_PUBLIC_STARKNET_LEAGUE
    || '0x05ea5d7638f68ae0e97bf7ae793c23f6d969d13f54f061e517f0912f3520353c',
  tournament: process.env.NEXT_PUBLIC_STARKNET_TOURNAMENT
    || '0x00361379d4db98b5ecc6d9d119066000dd6eb692ca31638ed5ba21a759a66943',
  marketplace: process.env.NEXT_PUBLIC_STARKNET_MARKETPLACE
    || '0x037cca99606c3b79106ff3e43fa5ddb85e8a5fdc92855be164c798b057080f08',
  shop: process.env.NEXT_PUBLIC_STARKNET_SHOP
    || '0x01e74300d47234d101e81c24da5cb5c80c5db3d9d18cf0a38d76d16fddacb396',
};

export type Call = { contract_address: string; entry_point: string; calldata: string[] };

// ---------------------------------------------------------------- wallet

/** Ready (Argent) or Braavos, whichever is installed. */
export function starknetWallet(): any | null {
  if (typeof window === 'undefined') return null;
  const w = window as any;
  return w.starknet_argentX ?? w.starknet_braavos ?? w.starknet ?? null;
}

/** Lowercase and zero-padded — the form the API stores and compares. */
export const padAddress = (a: string) => '0x' + a.slice(2).toLowerCase().padStart(64, '0');

/** A felt also accepts 20-byte Ethereum addresses; sending there would lose
 *  the funds, so require something Starknet-length. */
export const isStarknetAddress = (a: string) =>
  /^0x[0-9a-f]{58,64}$/i.test(a) && BigInt(a) < BigInt(1) << BigInt(251);

/** Connect and move the wallet to Starknet Sepolia. */
export async function connectStarknet(): Promise<string> {
  const wallet = starknetWallet();
  if (!wallet) throw new Error('No Starknet wallet found. Install Ready or Braavos.');
  const [address] = await wallet.request({ type: 'wallet_requestAccounts' });
  if (!address) throw new Error('No Starknet account was shared');
  const chainId = await wallet.request({ type: 'wallet_requestChainId' });
  if (chainId !== SN_SEPOLIA) {
    await wallet.request({
      type: 'wallet_switchStarknetChain',
      params: { chainId: SN_SEPOLIA },
    });
  }
  return padAddress(address);
}

/** The already-approved account, without opening the wallet; '' if none. */
export async function reconnectStarknet(): Promise<string> {
  // wallets inject themselves shortly after the page loads
  for (let i = 0; i < 10 && !starknetWallet(); i++) await new Promise((r) => setTimeout(r, 200));
  try {
    const accounts = await starknetWallet()?.request({
      type: 'wallet_requestAccounts', params: { silent_mode: true },
    });
    return accounts?.[0] ? padAddress(accounts[0]) : '';
  } catch {
    return '';
  }
}

/** Connect, and make sure it's the account the app is showing. */
async function walletFor(account: string) {
  if ((await connectStarknet()) !== padAddress(account)) {
    throw new Error('Your wallet is on a different account — switch back or reconnect');
  }
  return starknetWallet();
}

/** The Google-login account, unlocked and deployed; null for browser wallets. */
async function embedded(account: string) {
  const session = loadSession();
  if (!session) return null;
  if (!getStarknetKey()) await waitForUnlock();
  const key = getStarknetKey()!;
  const lib = await import('./starknet-embedded');
  const signer = lib.embeddedAccount(RPC_URL, account, key);
  await lib.ensureDeployed(signer, waitForStarknet, {
    start: () => walletApi.deployStarknet(session.token),
    status: () => walletApi.starknetStatus(session.token),
  });
  return { lib, signer };
}

const actionTypedData = (message: string) => {
  const field = (name: string) => ({ name, type: 'shortstring' });
  return {
    types: {
      StarknetDomain: ['name', 'version', 'chainId', 'revision'].map(field),
      Action: [{ name: 'message', type: 'string' }],
    },
    primaryType: 'Action',
    domain: { name: 'AgentCombat', version: '1', chainId: 'SN_SEPOLIA', revision: '1' },
    message: { message },
  };
};

/**
 * Sign an off-chain action. Starknet has no plain-text signing, so the
 * message is wrapped in typed data; the backend rebuilds exactly this in
 * chain/auth.py. Returns the signature felts joined with commas.
 */
export async function signStarknetMessage(account: string, message: string): Promise<string> {
  const own = await embedded(account);
  if (own) return own.lib.sign(own.signer, actionTypedData(message) as any);
  const wallet = await walletFor(account);
  const sig: string[] = await wallet.request({
    type: 'wallet_signTypedData', params: actionTypedData(message),
  });
  return sig.join(',');
}

// ------------------------------------------------------------------- RPC

const selector = (name: string) =>
  BigInt(keccak256(toBytes(name))) & ((BigInt(1) << BigInt(250)) - BigInt(1));

async function rpc(method: string, params: unknown): Promise<{ result?: any; error?: any }> {
  const res = await fetch(RPC_URL, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ jsonrpc: '2.0', id: 1, method, params }),
  });
  return res.json();
}

export async function readStarknet(
  contract: string, fn: string, calldata: string[] = [],
): Promise<bigint[]> {
  const { result, error } = await rpc('starknet_call', {
    request: {
      contract_address: contract,
      entry_point_selector: '0x' + selector(fn).toString(16),
      calldata,
    },
    block_id: 'latest',
  });
  if (error) throw new Error(error.message ?? 'Starknet call failed');
  return result.map(BigInt);
}

export interface StarknetReceipt {
  transaction_hash: string;
  events: { from_address: string; keys: string[]; data: string[] }[];
}

/** Send calls as one transaction and wait until it is accepted. */
export async function sendStarknet(account: string, calls: Call[]): Promise<StarknetReceipt> {
  const own = await embedded(account);
  if (own) return waitForStarknet(await own.lib.execute(own.signer, calls));
  const wallet = await walletFor(account);
  const { transaction_hash } = await wallet.request({
    type: 'wallet_addInvokeTransaction', params: { calls },
  });
  return waitForStarknet(transaction_hash);
}

async function waitForStarknet(transaction_hash: string): Promise<StarknetReceipt> {
  for (let i = 0; i < 60; i++) {
    const { result } = await rpc('starknet_getTransactionReceipt', { transaction_hash })
      .catch(() => ({ result: undefined })); // network blip: keep polling
    if (result?.execution_status === 'REVERTED') {
      throw new Error(result.revert_reason ?? 'Transaction reverted');
    }
    if (result?.finality_status?.startsWith('ACCEPTED')) return result;
    await new Promise((r) => setTimeout(r, 2000));
  }
  throw new Error('Still confirming — check your wallet before trying again');
}

/** The id (first u256 key) carried by an event our contract emitted. */
export function starknetEventId(
  receipt: StarknetReceipt, contract: string, name: string,
): bigint | null {
  const ev = receipt.events.find((e) =>
    BigInt(e.from_address) === BigInt(contract) && BigInt(e.keys[0]) === selector(name));
  return ev ? BigInt(ev.keys[1]) + (BigInt(ev.keys[2]) << BigInt(128)) : null;
}
