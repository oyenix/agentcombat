'use client';

import { createClient, type SupabaseClient } from '@supabase/supabase-js';

/**
 * Supabase is used only as the OAuth broker for the embedded wallet: it runs
 * the Google sign-in and hands us an access_token, which the wallet service
 * verifies against /auth/v1/user. It must be the same Supabase project the
 * wallet service is configured with (its SUPABASE_URL, or one listed in
 * EXTRA_SUPABASE_PROJECTS) — otherwise login fails with
 * "Supabase project not allowed".
 */
const SUPABASE_URL = process.env.NEXT_PUBLIC_SUPABASE_URL ?? '';
const SUPABASE_ANON_KEY = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY ?? '';

/**
 * Storage for the Supabase client.
 *
 * Only the PKCE code verifier goes to localStorage — the popup running
 * /auth/callback needs to read the verifier this tab wrote. The Supabase
 * session itself stays in memory: we only need it for a moment, to hand its
 * access_token to the wallet service.
 *
 * Keeping the session out of localStorage matters. If an old or expired
 * session is sitting there, supabase-js clears it when the client starts up,
 * and clearing it also deletes the code verifier. That can happen between
 * writing the verifier and the callback reading it, which fails the exchange
 * with "both auth code and code verifier should be non-empty".
 */
const STORAGE_KEY = 'agent-combat-auth';
const VERIFIER_KEY = `${STORAGE_KEY}-code-verifier`;
const memory = new Map<string, string>();

const verifierOnlyStorage = {
  getItem(key: string): string | null {
    if (key === VERIFIER_KEY) return window.localStorage.getItem(key);
    return memory.get(key) ?? null;
  },
  setItem(key: string, value: string): void {
    if (key === VERIFIER_KEY) window.localStorage.setItem(key, value);
    else memory.set(key, value);
  },
  removeItem(key: string): void {
    if (key === VERIFIER_KEY) window.localStorage.removeItem(key);
    else memory.delete(key);
  },
};

let _client: SupabaseClient | null = null;

export function getSupabase(): SupabaseClient {
  if (!SUPABASE_URL || !SUPABASE_ANON_KEY) {
    throw new Error(
      'Google sign-in is not configured: set NEXT_PUBLIC_SUPABASE_URL and ' +
      'NEXT_PUBLIC_SUPABASE_ANON_KEY.',
    );
  }
  if (!_client) {
    _client = createClient(SUPABASE_URL, SUPABASE_ANON_KEY, {
      auth: {
        // PKCE: the code verifier is kept in localStorage, which the popup
        // shares with this tab (same origin), so the popup can finish the
        // exchange on /auth/callback.
        flowType: 'pkce',
        // The callback page exchanges the code explicitly; nothing else
        // should consume it.
        detectSessionInUrl: false,
        // Must stay true so supabase-js uses the storage below (with false it
        // keeps everything in memory, and the popup can't see the verifier).
        persistSession: true,
        storageKey: STORAGE_KEY,
        storage: verifierOnlyStorage,
        autoRefreshToken: false,
      },
    });
  }
  return _client;
}