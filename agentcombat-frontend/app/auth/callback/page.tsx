'use client';

import { useEffect, useRef, useState } from 'react';
import { Loader2 } from 'lucide-react';
import { completeAuthCallback } from '@/lib/embedded-wallet';

/**
 * OAuth landing page. Supabase redirects here with ?code=… after Google.
 * Must be listed under Supabase → Authentication → URL Configuration →
 * Redirect URLs (e.g. https://agentcombat.xyz/auth/callback).
 */
export default function AuthCallbackPage() {
  const [state, setState] = useState<'working' | 'done' | 'error'>('working');
  const [error, setError] = useState('');
  const ran = useRef(false);

  useEffect(() => {
    // The code is single-use; StrictMode's double effect would burn it.
    if (ran.current) return;
    ran.current = true;

    completeAuthCallback().then((r) => {
      if (r.mode === 'redirect') {
        // Full reload so WalletProvider picks up the saved session.
        if (r.ok) { window.location.replace(r.returnTo); return; }
      } else {
        // Popup: the opening tab has been told; close ourselves.
        window.close();
      }
      setState(r.ok ? 'done' : 'error');
      setError(r.error ?? '');
    });
  }, []);

  return (
    <main className="flex min-h-screen items-center justify-center p-6 text-center">
      {state === 'working' && (
        <div className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" /> Signing you in…
        </div>
      )}
      {state === 'done' && (
        <p className="text-sm text-muted-foreground">
          Signed in. You can close this window.
        </p>
      )}
      {state === 'error' && (
        <div className="space-y-3">
          <p className="text-sm text-destructive">{error || 'Sign-in failed'}</p>
          <a href="/" className="text-sm underline">Back to the game</a>
        </div>
      )}
    </main>
  );
}
