'use client';

import { useCallback, useEffect, useState } from 'react';
import { useWallet } from './wallet';

/**
 * Proof that this player owns the wallet, so their fights may teach its agents.
 * Signed once per device; the server checks it (backend app/learning.py).
 */
export interface TeachProof { type: 'teach'; expires: number; signature: string }

const DAYS = 30;
const key = (address: string) => `agent-arena:teach:${address.toLowerCase()}`;

function stored(address: string): TeachProof | null {
  try {
    const p = JSON.parse(localStorage.getItem(key(address)) ?? 'null');
    return p && p.expires > Date.now() / 1000 + 300 ? p : null;
  } catch { return null; }
}

/** `proof` is null while learning is off on this device. */
export function useTeaching() {
  const { address, signMessage } = useWallet();
  const [proof, setProof] = useState<TeachProof | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { setProof(address ? stored(address) : null); }, [address]);

  const start = useCallback(async () => {
    if (!address) return;
    setBusy(true);
    try {
      const expires = Math.floor(Date.now() / 1000) + DAYS * 86400;
      const signature = await signMessage(`agent-arena:teach:${expires}`);
      const p: TeachProof = { type: 'teach', expires, signature };
      localStorage.setItem(key(address), JSON.stringify(p));
      setProof(p);
    } finally { setBusy(false); }
  }, [address, signMessage]);

  const stop = useCallback(() => {
    if (address) localStorage.removeItem(key(address));
    setProof(null);
  }, [address]);

  return { proof, busy, start, stop };
}
