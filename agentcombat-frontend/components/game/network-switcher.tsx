'use client';

import { useEffect, useState } from 'react';
import { ensureChain } from '@/lib/chain';
import { connectStarknet } from '@/lib/starknet';

export function NetworkSwitcher() {
  const [label, setLabel] = useState('Network');

  useEffect(() => {
    if (localStorage.getItem('network') === 'starknet') setLabel('Starknet Sepolia');
  }, []);

  async function pick(net: string) {
    try {
      if (net === 'base') {
        await ensureChain();
        localStorage.setItem('network', 'base');
        setLabel('Base Sepolia');
      } else {
        const a = await connectStarknet();
        localStorage.setItem('network', 'starknet');
        setLabel(`Starknet ${a.slice(0, 6)}…${a.slice(-4)}`);
      }
      window.location.reload();
    } catch (e: any) {
      alert(e?.message ?? 'Could not switch network');
    }
  }

  return (
    <select
      aria-label="Switch network"
      value=""
      onChange={(e) => pick(e.target.value)}
      className="fixed bottom-20 right-3 z-50 rounded border bg-background px-3 py-2 text-sm"
    >
      <option value="" disabled>{label}</option>
      <option value="base">Base Sepolia</option>
      <option value="starknet">Starknet Sepolia</option>
    </select>
  );
}
