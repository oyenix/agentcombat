import {
  createPublicClient,
  createWalletClient,
  custom,
  http,
  type Chain,
} from 'viem';
import { base, baseSepolia } from 'viem/chains';
import { getSigningAccount } from './embedded-wallet';

/** Base env is only trusted when it names a Base chain. Settings left over
 *  from another chain must not point real transactions at its addresses. */
const envChainId = Number(process.env.NEXT_PUBLIC_CHAIN_ID || baseSepolia.id);
export const baseEnvValid = envChainId === base.id || envChainId === baseSepolia.id;

export const chain: Chain = envChainId === base.id ? base : baseSepolia;

const RPC_URL =
  (baseEnvValid && process.env.NEXT_PUBLIC_RPC_URL) || chain.rpcUrls.default.http[0];

let _publicClient: ReturnType<typeof createPublicClient> | null = null;

/** Lazy — never constructed at module scope so builds don't need env vars. */
export function getPublicClient() {
  if (!_publicClient) {
    _publicClient = createPublicClient({
      chain,
      transport: http(RPC_URL),
    });
  }
  return _publicClient;
}

/**
 * Wallet client for whichever wallet is active.
 *
 * Embedded (social-login) wallets hold a local key, so they talk to the
 * chain over plain HTTP and sign in-process. External wallets proxy through
 * the injected provider. Callers don't need to care which — but they DO
 * need to pass `getSigningAccount() ?? address` as `account`, because a
 * local account must be handed to viem as an object, not an address.
 */
export function getWalletClient() {
  const local = getSigningAccount();
  if (local) {
    return createWalletClient({
      account: local,
      chain,
      transport: http(RPC_URL),
    });
  }
  if (typeof window === 'undefined' || !(window as any).ethereum) return null;
  return createWalletClient({
    chain,
    transport: custom((window as any).ethereum),
  });
}

/** Prompt the wallet to add/switch to Base. */
export async function ensureChain(): Promise<void> {
  // Embedded wallets are pinned to Base by construction — there is no
  // provider to switch, and calling into an unrelated injected wallet here
  // would pop MetaMask at a player who deliberately chose Google sign-in.
  if (getSigningAccount()) return;
  const eth = (window as any).ethereum;
  if (!eth) return;
  const hex = `0x${chain.id.toString(16)}`;
  try {
    await eth.request({
      method: 'wallet_switchEthereumChain',
      params: [{ chainId: hex }],
    });
  } catch (err: any) {
    if (err?.code === 4902) {
      await eth.request({
        method: 'wallet_addEthereumChain',
        params: [
          {
            chainId: hex,
            chainName: chain.name,
            nativeCurrency: chain.nativeCurrency,
            rpcUrls: chain.rpcUrls.default.http,
            blockExplorerUrls: [chain.blockExplorers!.default.url],
          },
        ],
      });
    } else {
      throw err;
    }
  }
}
