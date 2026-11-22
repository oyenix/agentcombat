'use client';

import { createClient, type SupabaseClient } from '@supabase/supabase-js';

/**
 * Supabase is used only as the OAuth broker for the embedded wallet: it runs
 * the Google sign-in and hands us an access_token, which the wallet service
 * verifies against /auth/v1/user. It must be the same Supabase project the
 * wallet service is configured with (its SUPABASE_URL, or one listed in
 * EXTRA_SUPABASE_PROJECTS) — otherwise login fails with
 * "Supabase project not allowed".
 *
 * Implicit flow, not PKCE: Supabase sends the access_token straight back in
 * the callback URL's #hash. PKCE needs a code verifier saved in localStorage
 * when sign-in starts and read back on /auth/callback; any time those two run
 * on different origins (www vs bare domain) or the verifier gets cleared in
 * between, the exchange fails with "both auth code and code verifier should
 * be non-empty". We only use the token once, to log into the wallet service,
 * so there is nothing to persist and no verifier to lose.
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
        flowType: 'implicit',
        // The callback page reads the token from the URL itself.
        detectSessionInUrl: false,
        // Nothing to keep: the wallet JWT is the app's session.
        persistSession: false,
        autoRefreshToken: false,
      },
    });
  }
  return _client;
}