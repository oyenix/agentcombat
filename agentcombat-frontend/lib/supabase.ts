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
        persistSession: true,
        autoRefreshToken: false,
      },
    });
  }
  return _client;
}
