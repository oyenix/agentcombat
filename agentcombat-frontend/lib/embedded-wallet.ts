'use client';

import { privateKeyToAccount, type PrivateKeyAccount } from 'viem/accounts';
import { getNetwork } from './network';
import { getSupabase } from './supabase';

/**
 * Embedded (social-login) wallet client.
 *
 * Players sign in with Google and a wallet is generated for them server-side.
 * No extension, no seed phrase to write down before they can play — which is
 * the whole point on mobile, where "install MetaMask first" loses most of
 * your players before they've seen the game.
 *
 * ── How signing works, and why ──────────────────────────────────────────
 * The wallet service has NO transaction-signing endpoint: it can custody a
 * key and hand it back, but it cannot sign for you. So to send a
 * transaction we must hold the key locally:
 *
 *     PIN -> /wallet/verify-pin -> single-use signing grant (120s)
 *         -> /wallet/export-privatekey -> signing key (memory only)
 *
 * One login gives the player an address on every chain, all from one seed.
 * We unlock only the key for the network they're on.
 *
 * That key is kept in a module-local variable, never in localStorage,
 * sessionStorage, cookies, or React state, and is dropped on lock/logout.
 * It is still, unavoidably, in the page's memory while unlocked — an XSS
 * on this origin would be able to steal it. The right long-term fix is a
 * `POST /wallet/sign-transaction` on the wallet service so the key never
 * leaves it; until that exists this is the only workable design.
 */

/** agentcombat-wallet. No fallback: a login must never go to another service. */
const WALLET_API = (process.env.NEXT_PUBLIC_WALLET_API ?? '').replace(/\/$/, '');

/** Ids the wallet service uses to pick which key to export. The EVM key is the
 *  same on every EVM chain, so this also covers Base Sepolia. */
const KEY_EVM = 8453;
const KEY_STARKNET = 902;

const SESSION_KEY = 'agent-arena:wallet-session';

export interface WalletSession {
  token: string;
  /** EVM address, also the account id */
  address: string;
  starknet_address?: string | null;
  solana_address?: string | null;
  stellar_address?: string | null;
  linked_socials: string[];
}

export interface WalletMe {
  address: string;
  wallet_type: 'embedded';
  linked_socials: string[];
  created_at: string;
  has_pin: boolean;
  has_security_questions: boolean;
}

/** The wallet service rejected the session: expired, or the wallet is locked. */
export class SessionEndedError extends Error {}

/** Actions paused until the player enters their PIN. */
let waiting: { resolve: () => void; reject: (e: Error) => void }[] = [];

/**
 * Open the PIN sheet and wait for it. Resolves once the wallet is unlocked, so
 * whatever the player tapped carries on by itself; rejects if they close the
 * sheet, lock or sign out.
 *
 * The app shell hears a window event rather than a callback registry:
 * transactions are sent from a dozen places that have no idea the wallet might
 * be embedded, and threading an "onLocked" handler through all of them would
 * be noise.
 */
export function waitForUnlock(): Promise<void> {
  return new Promise((resolve, reject) => {
    waiting.push({ resolve, reject });
    window.dispatchEvent(new CustomEvent('agent-arena:wallet-locked'));
  });
}

/** The player gave up on the PIN: drop what was waiting for it, so an unlock
 *  later on can't send something they've walked away from. */
export function cancelUnlock(): void {
  const dropped = waiting;
  waiting = [];
  dropped.forEach((w) => w.reject(new WalletLockedError()));
}

/** Thrown when the wallet stays locked, so the action can't be signed. */
export class WalletLockedError extends Error {
  constructor() {
    super('Cancelled — your wallet is still locked');
    this.name = 'WalletLockedError';
  }
}

// ---------------------------------------------------------------- session

export function loadSession(): WalletSession | null {
  if (typeof window === 'undefined') return null;
  try {
    const raw = localStorage.getItem(SESSION_KEY);
    return raw ? (JSON.parse(raw) as WalletSession) : null;
  } catch {
    return null;
  }
}

export function saveSession(s: WalletSession): void {
  localStorage.setItem(SESSION_KEY, JSON.stringify(s));
}

export function clearSession(): void {
  localStorage.removeItem(SESSION_KEY);
  lock();
}

// ------------------------------------------------------- the unlocked key
//
// Deliberately a module-local binding: not exported, not in React state
// (which ends up in devtools and in any error-reporting payload that
// serialises props), and never persisted.

let _account: PrivateKeyAccount | null = null;
let _starknetKey: string | null = null;

export function getSigningAccount(): PrivateKeyAccount | null {
  return _account;
}

export function getStarknetKey(): string | null {
  return _starknetKey;
}

export function isUnlocked(): boolean {
  return _account !== null || _starknetKey !== null;
}

export function lock(): void {
  _account = null;
  _starknetKey = null;
  cancelUnlock();
}

// ------------------------------------------------------------------ HTTP

async function req<T>(
  path: string,
  opts: { method?: string; body?: unknown; token?: string } = {},
): Promise<T> {
  if (!WALLET_API) throw new Error('Google sign-in is not configured: set NEXT_PUBLIC_WALLET_API.');
  const res = await fetch(`${WALLET_API}${path}`, {
    method: opts.method ?? 'GET',
    cache: 'no-store',
    headers: {
      ...(opts.body ? { 'Content-Type': 'application/json' } : {}),
      ...(opts.token ? { Authorization: `Bearer ${opts.token}` } : {}),
    },
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const text = await res.text();
  let data: any;
  try { data = text ? JSON.parse(text) : {}; } catch { data = { detail: text }; }
  if (!res.ok) {
    const message =
      typeof data?.detail === 'string' ? data.detail : `Wallet service error (${res.status})`;
    // Reads take no input, so a refusal there is about the session itself
    // (elsewhere a 401 can also mean "wrong PIN")
    if (!opts.method && (res.status === 401 || res.status === 403)) {
      throw new SessionEndedError(message);
    }
    throw new Error(message);
  }
  return data as T;
}

// ----------------------------------------------------------- social login

export type SocialProvider = 'google';

/**
 * Social login goes through Supabase OAuth, which is what the wallet service
 * expects: it has no OAuth endpoints of its own, it verifies a Supabase
 * access_token at POST /wallet/social-login.
 *
 *   click -> supabase.auth.signInWithOAuth (implicit flow) in a popup
 *         -> Google -> <origin>/auth/callback#access_token=…
 *         -> callback page reads the token from the URL hash
 *         -> POST /wallet/social-login { provider, supabase_token }
 *         -> wallet session saved to localStorage
 *         -> result handed back to this tab through a `storage` event
 *
 * The result comes back through localStorage, not window.opener/postMessage:
 * Google's sign-in pages set Cross-Origin-Opener-Policy, which severs the
 * popup from its opener — after that, window.opener is null in the popup and
 * popup.closed reads true here even though the user is still signing in.
 */

const AUTH_PENDING_KEY = 'agent-arena:auth-pending';
const AUTH_RESULT_KEY = 'agent-arena:auth-result';
const LOGIN_TIMEOUT_MS = 5 * 60_000;

interface AuthPending {
  provider: SocialProvider;
  mode: 'popup' | 'redirect';
  returnTo: string;
  ts: number;
}

type AuthResult =
  | { ok: true; session: WalletSession; ts: number }
  | { ok: false; error: string; ts: number };

function authCallbackUrl(): string {
  return `${window.location.origin}/auth/callback`;
}

/** Exchange a Supabase access token for a wallet-service session. */
async function walletLoginWithSupabaseToken(
  provider: SocialProvider,
  supabaseToken: string,
): Promise<WalletSession> {
  const res = await req<WalletSession & { evm_address?: string | null }>(
    '/wallet/social-login',
    { method: 'POST', body: { provider, supabase_token: supabaseToken } },
  );
  const out: WalletSession = {
    token: res.token,
    address: (res.evm_address ?? res.address).toLowerCase(),
    starknet_address: res.starknet_address ?? null,
    solana_address: res.solana_address ?? null,
    stellar_address: res.stellar_address ?? null,
    linked_socials: res.linked_socials ?? [],
  };
  saveSession(out);
  return out;
}

/**
 * Start a social login. `popup` must have been opened synchronously in the
 * click handler (see openAuthPopup) or mobile browsers block it; if it was
 * blocked we fall back to a full-page redirect and this promise never
 * settles, because the page navigates away.
 */
export async function socialLogin(
  provider: SocialProvider,
  popup: Window | null,
): Promise<WalletSession> {
  let supabase;
  try {
    supabase = getSupabase();
  } catch (e) {
    try { popup?.close(); } catch { /* ignore */ }
    throw e;
  }

  const usePopup = !!popup && !popup.closed;
  const pending: AuthPending = {
    provider,
    mode: usePopup ? 'popup' : 'redirect',
    returnTo: window.location.pathname + window.location.search,
    ts: Date.now(),
  };
  localStorage.setItem(AUTH_PENDING_KEY, JSON.stringify(pending));
  localStorage.removeItem(AUTH_RESULT_KEY);

  const { data, error } = await supabase.auth.signInWithOAuth({
    provider,
    options: {
      redirectTo: authCallbackUrl(),
      skipBrowserRedirect: true,
      queryParams: provider === 'google' ? { prompt: 'select_account' } : undefined,
    },
  });
  if (error || !data?.url) {
    try { popup?.close(); } catch { /* ignore */ }
    throw new Error(error?.message ?? 'Could not start sign-in');
  }

  if (!usePopup) {
    window.location.assign(data.url);
    return new Promise<WalletSession>(() => { /* navigating away */ });
  }

  const result = waitForAuthResult(pending.ts);
  popup!.location.href = data.url;
  return result;
}

function waitForAuthResult(since: number): Promise<WalletSession> {
  return new Promise((resolve, reject) => {
    const check = (raw: string | null): boolean => {
      if (!raw) return false;
      let r: AuthResult;
      try { r = JSON.parse(raw); } catch { return false; }
      if (r.ts < since) return false; // stale result from an earlier attempt
      cleanup();
      localStorage.removeItem(AUTH_RESULT_KEY);
      if (r.ok) resolve(r.session);
      else reject(new Error(r.error));
      return true;
    };
    const onStorage = (e: StorageEvent) => {
      if (e.key === AUTH_RESULT_KEY) check(e.newValue);
    };
    // Belt and braces: some browsers throttle storage events in background tabs.
    const poll = setInterval(() => check(localStorage.getItem(AUTH_RESULT_KEY)), 1000);
    const timer = setTimeout(() => {
      cleanup();
      reject(new Error('Sign-in timed out — please try again'));
    }, LOGIN_TIMEOUT_MS);
    const cleanup = () => {
      window.removeEventListener('storage', onStorage);
      clearInterval(poll);
      clearTimeout(timer);
    };
    window.addEventListener('storage', onStorage);
  });
}

/**
 * Runs on /auth/callback (in the popup, or in the main tab after a redirect).
 * Takes the Supabase access_token from the URL hash, logs into the wallet
 * service, and reports the outcome to the tab that started the login.
 */
export async function completeAuthCallback(): Promise<{
  ok: boolean;
  error?: string;
  mode: 'popup' | 'redirect';
  returnTo: string;
}> {
  let pending: AuthPending | null = null;
  try { pending = JSON.parse(localStorage.getItem(AUTH_PENDING_KEY) ?? 'null'); } catch { /* ignore */ }
  localStorage.removeItem(AUTH_PENDING_KEY);
  const mode = pending?.mode ?? 'redirect';
  const returnTo = pending?.returnTo && pending.returnTo.startsWith('/') ? pending.returnTo : '/';

  let result: AuthResult;
  try {
    const params = new URLSearchParams(window.location.search);
    const hash = new URLSearchParams(window.location.hash.slice(1));
    // Don't leave the token sitting in the address bar or browser history.
    window.history.replaceState(null, '', window.location.pathname);

    const oauthError = params.get('error_description') ?? hash.get('error_description')
      ?? params.get('error') ?? hash.get('error');
    if (oauthError) throw new Error(oauthError);

    const accessToken = hash.get('access_token');
    if (!accessToken) {
      throw new Error(
        params.get('code')
          ? 'Sign-in came back in the old format — refresh the page and try again'
          : 'Sign-in did not return an access token',
      );
    }

    // The Supabase token only proves identity once; the wallet JWT is what
    // the app uses from here on.
    const session = await walletLoginWithSupabaseToken(
      pending?.provider ?? 'google',
      accessToken,
    );
    result = { ok: true, session, ts: Date.now() };
  } catch (e: any) {
    result = { ok: false, error: e?.message ?? 'Sign-in failed', ts: Date.now() };
  }

  if (mode === 'popup') localStorage.setItem(AUTH_RESULT_KEY, JSON.stringify(result));
  return result.ok
    ? { ok: true, mode, returnTo }
    : { ok: false, error: result.error, mode, returnTo };
}

// ---------------------------------------------------------------- account

export const walletApi = {
  me: (token: string) => req<WalletMe>('/wallet/me', { token }),

  addresses: (token: string) =>
    req<{ evm: string; starknet: string | null; solana: string | null; stellar: string | null;
          wallet_type: string; has_mnemonic: boolean }>('/wallet/all-addresses', { token }),

  setPin: (token: string, pin: string, currentPin?: string) =>
    req<{ success: boolean }>('/wallet/set-pin', {
      method: 'POST', token,
      body: { pin, ...(currentPin ? { current_pin: currentPin } : {}) },
    }),

  /** Ask for the Starknet account to be deployed for free. "unavailable" = not today. */
  deployStarknet: (token: string) =>
    req<{ status: string }>('/wallet/deploy-starknet', { method: 'POST', token }),

  starknetStatus: (token: string) =>
    req<{ status: string }>('/wallet/starknet-status', { token }),

  /** Returns a single-use grant, valid ~2 minutes. */
  verifyPin: (token: string, pin: string) =>
    req<{ signing_grant: string; expires_in: number }>('/wallet/verify-pin', {
      method: 'POST', token, body: { pin },
    }),

  exportPrivateKey: (token: string, grant: string, chainId: number) =>
    req<{ address: string; private_key: string }>('/wallet/export-privatekey', {
      method: 'POST', token, body: { chain_id: chainId, signing_grant: grant },
    }),

  exportSeed: (token: string, grant: string) =>
    req<{ mnemonic: string; addresses: Record<string, string> }>('/wallet/export-seed', {
      method: 'POST', token, body: { signing_grant: grant },
    }),

  securityQuestions: (token: string) =>
    req<{ has_security_questions: boolean; questions: string[] }>(
      '/wallet/security-questions', { token }),

  setSecurityQuestions: (
    token: string,
    items: { question: string; answer: string }[],
    currentPin?: string,
  ) =>
    req<{ success: boolean }>('/wallet/security-questions/set', {
      method: 'POST', token,
      body: { items, ...(currentPin ? { current_pin: currentPin } : {}) },
    }),

  verifySecurityAnswers: (token: string, answers: { question: string; answer: string }[]) =>
    req<{ reset_grant: string }>('/wallet/security-questions/verify', {
      method: 'POST', token, body: { answers },
    }),

  resetPin: (token: string, pin: string, resetGrant: string) =>
    req<{ success: boolean }>('/wallet/reset-pin', {
      method: 'POST', token, body: { pin, reset_grant: resetGrant },
    }),
};

/**
 * Exchange a PIN for the current network's signing key, held in memory.
 *
 * One PIN entry unlocks the wallet for the session rather than per
 * transaction: the grant is single-use and only lives 2 minutes, so
 * re-exporting per transaction would mean re-typing the PIN for every
 * single fight, mint and purchase. That is unusable in a game.
 */
export async function unlockWithPin(
  token: string,
  pin: string,
): Promise<void> {
  const { signing_grant } = await walletApi.verifyPin(token, pin);
  const starknet = getNetwork().id === 'starknet';
  const { private_key } = await walletApi.exportPrivateKey(
    token, signing_grant, starknet ? KEY_STARKNET : KEY_EVM);
  const key = (private_key.startsWith('0x') ? private_key : `0x${private_key}`) as `0x${string}`;
  if (starknet) _starknetKey = key;
  else _account = privateKeyToAccount(key);
  const ready = waiting;
  waiting = [];
  ready.forEach((w) => w.resolve());
}

/** Open a popup synchronously (before any await) so mobile doesn't block it. */
export function openAuthPopup(): Window | null {
  try {
    return window.open('', '_blank', 'width=480,height=720');
  } catch {
    return null;
  }
}