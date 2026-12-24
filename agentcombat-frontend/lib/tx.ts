'use client';

import type { Abi, Address } from 'viem';
import { decodeEventLog } from 'viem';
import { getWalletClient, getPublicClient, ensureChain, chain } from './chain';
import { getSigningAccount, loadSession, waitForUnlock } from './embedded-wallet';

/** The client and account to sign with, on Base, matching what's on screen. */
async function signerFor(address: Address) {
  // A signed-in embedded wallet with no key in memory can't sign anything.
  // Catch it here and ask for the PIN, instead of falling through to the
  // injected-provider path and failing with a misleading
  // "Wallet not connected" at a player who is very much connected.
  if (!getSigningAccount() && loadSession()) await waitForUnlock();
  const local = getSigningAccount();

  const client = getWalletClient();
  if (!client) throw new Error('Wallet not connected');
  await ensureChain();

  // An embedded wallet signs in-process, so viem needs the Account OBJECT,
  // not just an address — passing the address alone would make it try to
  // delegate signing to a provider that isn't there.
  if (local && local.address.toLowerCase() !== address.toLowerCase()) {
    throw new Error('Your unlocked wallet is a different account. Refresh the page and try again.');
  }
  return { client, account: (local ?? address) as any };
}

/** Send native ETH. Returns the transaction hash. */
export async function sendEth(from: Address, to: Address, value: bigint) {
  const { client, account } = await signerFor(from);
  return client.sendTransaction({ account, to, value } as any);
}

/** Send a contract write and wait for the receipt. */
export async function writeContract(params: {
  address: Address;
  abi: Abi;
  functionName: string;
  args?: readonly unknown[];
  value?: bigint;
  account: Address;
}) {
  const { client, account } = await signerFor(params.account);
  const publicClient = getPublicClient();
  // A call to an address with no contract "succeeds" and keeps the money,
  // so make sure something is deployed there before sending anything.
  if (params.address === '0x' || !(await publicClient.getCode({ address: params.address }))) {
    throw new Error(`This contract isn't deployed on ${chain.name} yet`);
  }
  const { request } = await publicClient.simulateContract({
    ...params,
    account,
  } as any);
  const hash = await client.writeContract({ ...request, account } as any);
  const receipt = await publicClient.waitForTransactionReceipt({ hash });
  if (receipt.status !== 'success') throw new Error('Transaction reverted on-chain');
  return receipt;
}

/** Pull one decoded event's args out of a receipt. */
export function eventArgs<T = any>(
  receipt: { logs: any[] },
  abi: Abi,
  eventName: string,
): T | null {
  for (const log of receipt.logs) {
    try {
      const decoded = decodeEventLog({ abi, data: log.data, topics: log.topics });
      if (decoded.eventName === eventName) return decoded.args as T;
    } catch {
      /* other contract's log */
    }
  }
  return null;
}
