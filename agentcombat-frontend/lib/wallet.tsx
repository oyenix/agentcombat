'use client';

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react';
import type { Address } from 'viem';
import { toast } from 'sonner';
import { ensureChain, getWalletClient } from './chain';
import { api } from './api';
import { forgetWallet, getNetwork, rememberWallet, walletRemembered } from './network';
import {
  connectStarknet, padAddress, reconnectStarknet, signStarknetMessage, starknetWallet,
} from './starknet';
import {
  clearSession, getSigningAccount, isUnlocked, loadSession, lock as lockKey,
  openAuthPopup, requestUnlock, saveSession, SessionEndedError, socialLogin, unlockWithPin,
  walletApi, WalletLockedError,
  type SocialProvider, type WalletSession,
} from './embedded-wallet';

const isStarknet = () => getNetwork().id === 'starknet';

/** The session's address on the current network. */
async function sessionAddress(s: WalletSession): Promise<Address> {
  if (!isStarknet()) return s.address as Address;
  let addr = s.starknet_address;
  if (!addr) {   // signed in before the app kept Starknet addresses
    addr = (await walletApi.addresses(s.token)).starknet;
    if (!addr) throw new Error('Your account has no Starknet wallet yet');
    saveSession({ ...s, starknet_address: addr });
  }
  return padAddress(addr) as Address;
}

/** Ask the app shell to open the sign-in sheet (Google or own wallet). */
export function requestSignIn(): void {
  window.dispatchEvent(new CustomEvent('agent-arena:sign-in'));
}

export type WalletMode = 'none' | 'embedded' | 'external';

interface WalletContextValue {
  address: Address | '';
  connected: boolean;
  connecting: boolean;
  /** how this player is signed in */
  mode: WalletMode;
  /** embedded only: is the signing key currently in memory? */
  unlocked: boolean;
  /** embedded only: has the player set a 6-digit PIN yet? */
  hasPin: boolean;
  session: WalletSession | null;

  /** external wallet for the current network; false if it didn't connect */
  connect: () => Promise<boolean>;
  connectSocial: (p: SocialProvider) => Promise<void>;
  disconnect: () => void;
  /** the string the API expects as `signature` on this network */
  signMessage: (message: string) => Promise<string>;

  /** Unlock the embedded key. Resolves true if the wallet can now sign. */
  unlock: (pin: string) => Promise<void>;
  lock: () => void;
  setPin: (pin: string, currentPin?: string) => Promise<void>;
  refreshAccount: () => Promise<void>;
}

const WalletContext = createContext<WalletContextValue | null>(null);

export function WalletProvider({ children }: { children: ReactNode }) {
  const [address, setAddress] = useState<Address | ''>('');
  const [connecting, setConnecting] = useState(false);
  const [mode, setMode] = useState<WalletMode>('none');
  const [session, setSession] = useState<WalletSession | null>(null);
  const [hasPin, setHasPin] = useState(false);
  const [unlocked, setUnlocked] = useState(false);

  const setExternal = useCallback((addr: string) => {
    clearSession(); // one wallet at a time: a leftover session would do the signing
    setAddress(addr as Address);
    setMode('external');
    rememberWallet(getNetwork().id);
    api.upsertUser(addr).catch(() => {});
  }, []);

  // Reconnect the wallet used last time on this network, without a prompt.
  useEffect(() => {
    if (!walletRemembered(getNetwork().id) || loadSession()) return;
    const restore = isStarknet()
      ? reconnectStarknet()
      : (window as any).ethereum?.request({ method: 'eth_accounts' })
        .then((a: string[]) => a[0] ?? '');
    Promise.resolve(restore)
      .then((addr) => { if (addr && !loadSession()) setExternal(addr); })
      .catch(() => {});
  }, [setExternal]);

  const disconnect = useCallback(() => {
    clearSession();
    forgetWallet(getNetwork().id);
    setAddress('');
    setSession(null);
    setMode('none');
    setHasPin(false);
    setUnlocked(false);
  }, []);

  // Restore an embedded session on load. A player whose session hasn't
  // expired is still signed in, on either network — they only have to
  // re-enter their PIN, because the key itself is memory-only by design.
  useEffect(() => {
    const s = loadSession();
    if (!s) return;
    (async () => {
      const addr = await sessionAddress(s);
      setSession(loadSession());
      setAddress(addr);
      setMode('embedded');
      setUnlocked(isUnlocked());
      api.upsertUser(addr).catch(() => {});
      setHasPin((await walletApi.me(s.token)).has_pin);
    })().catch((e) => {
      if (e instanceof SessionEndedError) {
        disconnect();
        toast.error('You were signed out — sign in again to keep playing');
      } // anything else is the wallet service being unreachable: stay signed in
    });
  }, [disconnect]);

  const refreshAccount = useCallback(async () => {
    const s = loadSession();
    if (!s) return;
    const me = await walletApi.me(s.token);
    setHasPin(me.has_pin);
    setSession({ ...s, linked_socials: me.linked_socials });
    saveSession({ ...s, linked_socials: me.linked_socials });
  }, []);

  // ---------------------------------------------------------- external
  const connect = useCallback(async () => {
    setConnecting(true);
    try {
      if (isStarknet()) {
        setExternal(await connectStarknet());
        return true;
      }
      const client = getWalletClient();
      if (!client) {
        throw new Error('No wallet found — install MetaMask, or sign in with Google instead.');
      }
      await ensureChain();
      const [addr] = await client.requestAddresses();
      setExternal(addr);
      return true;
    } catch (e: any) {
      toast.error(e?.shortMessage ?? e?.message ?? 'Could not connect');
      return false;
    } finally {
      setConnecting(false);
    }
  }, [setExternal]);

  // ---------------------------------------------------------- embedded
  const connectSocial = useCallback(async (provider: SocialProvider) => {
    // opened synchronously by the caller's click; opening it after an await
    // gets it blocked on mobile Safari
    const popup = openAuthPopup();
    setConnecting(true);
    try {
      const s = await socialLogin(provider, popup);
      const addr = await sessionAddress(s);
      setSession(loadSession());
      setAddress(addr);
      setMode('embedded');
      api.upsertUser(addr).catch(() => {});
      try {
        const me = await walletApi.me(s.token);
        setHasPin(me.has_pin);
      } catch { /* non-fatal */ }
    } finally {
      setConnecting(false);
    }
  }, []);

  const unlock = useCallback(async (pin: string) => {
    const s = loadSession();
    if (!s) throw new Error('Not signed in');
    await unlockWithPin(s.token, pin);
    setUnlocked(true);
  }, []);

  const lock = useCallback(() => {
    lockKey();
    setUnlocked(false);
  }, []);

  const setPin = useCallback(async (pin: string, currentPin?: string) => {
    const s = loadSession();
    if (!s) throw new Error('Not signed in');
    await walletApi.setPin(s.token, pin, currentPin);
    setHasPin(true);
  }, []);

  const signMessage = useCallback(
    async (message: string) => {
      if (isStarknet()) {
        if (!address) throw new Error('Wallet not connected');
        return signStarknetMessage(address, message);
      }
      const local = getSigningAccount();
      if (local) return local.signMessage({ message });
      if (loadSession()) {
        requestUnlock();
        throw new WalletLockedError();
      }
      const client = getWalletClient();
      if (!client || !address) throw new Error('Wallet not connected');
      return client.signMessage({ account: address as Address, message });
    },
    [address],
  );

  // Follow account changes in an injected wallet (external mode only).
  useEffect(() => {
    if (mode !== 'external') return;
    const starknet = isStarknet();
    const provider = starknet ? starknetWallet() : (window as any).ethereum;
    if (!provider?.on) return;
    const onAccounts = (accts?: string[]) => {
      const next = accts?.[0] ?? '';
      setAddress((next && starknet ? padAddress(next) : next) as Address | '');
    };
    provider.on('accountsChanged', onAccounts);
    return () => (provider.removeListener ?? provider.off)
      ?.call(provider, 'accountsChanged', onAccounts);
  }, [mode]);

  const value = useMemo<WalletContextValue>(() => ({
    address,
    connected: !!address,
    connecting,
    mode,
    unlocked,
    hasPin,
    session,
    connect,
    connectSocial,
    disconnect,
    signMessage,
    unlock,
    lock,
    setPin,
    refreshAccount,
  }), [address, connecting, mode, unlocked, hasPin, session, connect,
       connectSocial, disconnect, signMessage, unlock, lock, setPin, refreshAccount]);

  return <WalletContext.Provider value={value}>{children}</WalletContext.Provider>;
}

export function useWallet() {
  const ctx = useContext(WalletContext);
  if (!ctx) throw new Error('useWallet must be used within WalletProvider');
  return ctx;
}

export function shortAddr(addr: string): string {
  return addr ? `${addr.slice(0, 6)}…${addr.slice(-4)}` : '';
}
