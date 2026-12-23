'use client';

import { useState } from 'react';
import { toast } from 'sonner';
import {
  NETWORKS, rememberWallet, starknetAvailable, switchNetwork, useNetwork, type NetworkId,
} from '@/lib/network';
import { loadSession } from '@/lib/embedded-wallet';
import { connectStarknet, starknetWallet } from '@/lib/starknet';

export function NetworkSwitcher() {
  const network = useNetwork();
  const [busy, setBusy] = useState(false);

  async function pick(id: NetworkId) {
    setBusy(true);
    try {
      // Google players have a wallet on both networks. Otherwise, if there's a
      // Starknet wallet installed, connect it now; if not, they can sign in there.
      if (id === 'starknet' && !loadSession() && starknetWallet()) {
        await connectStarknet();
        rememberWallet(id); // reconnects silently after the reload
      }
      switchNetwork(id);
    } catch (e: any) {
      toast.error(e?.message ?? 'Could not switch network');
      setBusy(false);
    }
  }

  return (
    <select
      aria-label="Switch chain"
      title="Switch chain"
      value={network.id}
      disabled={busy}
      onChange={(e) => pick(e.target.value as NetworkId)}
      className="h-9 rounded-lg border border-primary/50 bg-background px-2 text-xs font-semibold text-foreground outline-none focus:border-primary"
    >
      {Object.values(NETWORKS).map((n) => (
        <option key={n.id} value={n.id} disabled={n.id === 'starknet' && !starknetAvailable}>
          {n.id === 'base' ? 'Base' : `Starknet${starknetAvailable ? '' : ' (soon)'}`}
        </option>
      ))}
    </select>
  );
}
