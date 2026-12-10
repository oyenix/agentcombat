'use client';

import { useState } from 'react';
import { createWalletClient, custom, http, isAddress, parseEther } from 'viem';
import { useWallet } from '@/lib/wallet';
import { baseSepolia } from '@/lib/chain';
import { getSigningAccount } from '@/lib/embedded-wallet';
import { Button } from '@/components/ui/button';
import { toast } from 'sonner';
import { Loader2, Lock, Send, Unlock, X } from 'lucide-react';

const EXPLORER = baseSepolia.blockExplorers?.default.url ?? '';

export function SendModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { address, mode, unlocked, hasPin, unlock, setPin } = useWallet();
  const [to, setTo] = useState('');
  const [amount, setAmount] = useState('');
  const [pin, setPinValue] = useState('');
  const [confirm, setConfirm] = useState('');
  const [busy, setBusy] = useState(false);
  const [unlocking, setUnlocking] = useState(false);

  if (!open) return null;

  const handleClose = () => {
    setTo(''); setAmount(''); setPinValue(''); setConfirm('');
    onClose();
  };

  const needsPin = mode === 'embedded' && !unlocked;
  const creating = needsPin && !hasPin;

  const toValid  = isAddress(to);
  const amtValid = parseFloat(amount) > 0;
  const pinReady = !needsPin || (
    pin.length === 6 && (!creating || confirm.length === 6)
  );
  const canSend  = toValid && amtValid && pinReady;

  const send = async () => {
    if (!canSend) return;
    setBusy(true);
    try {
      // ── 1. unlock if needed ──────────────────────────────────────────
      if (needsPin) {
        if (pin.length !== 6) { toast.error('PIN must be 6 digits'); return; }
        if (creating) {
          if (pin !== confirm) { toast.error('PINs do not match'); return; }
          setUnlocking(true);
          await setPin(pin);
        } else {
          setUnlocking(true);
        }
        await unlock(pin);
        setUnlocking(false);
      }

      // ── 2. send ──────────────────────────────────────────────────────
      const value = parseEther(amount);
      let hash: `0x${string}`;

      if (mode === 'embedded') {
        const account = getSigningAccount();
        if (!account) throw new Error('Wallet still locked — try again');
        const client = createWalletClient({ account, chain: baseSepolia, transport: http() });
        hash = await client.sendTransaction({ to: to as `0x${string}`, value });
      } else {
        const eth = (window as any).ethereum;
        if (!eth) throw new Error('No injected wallet found');
        const client = createWalletClient({
          account: address as `0x${string}`,
          chain: baseSepolia,
          transport: custom(eth),
        });
        hash = await client.sendTransaction({ to: to as `0x${string}`, value });
      }

      toast.success(
        <span>
          Sent!{' '}
          {EXPLORER && (
            <a href={`${EXPLORER}/tx/${hash}`} target="_blank" rel="noopener noreferrer"
              className="underline">
              View tx ↗
            </a>
          )}
        </span>,
      );
      handleClose();
    } catch (e: any) {
      toast.error(e?.shortMessage ?? e?.message ?? 'Transaction failed');
    } finally {
      setBusy(false);
      setUnlocking(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-[200] flex items-end justify-center bg-black/70 backdrop-blur-sm sm:items-center"
      onClick={handleClose}
    >
      <div
        onClick={(e) => e.stopPropagation()}
        className="w-full max-w-sm rounded-t-2xl border border-border bg-card p-5 sm:rounded-2xl"
      >
        {/* header */}
        <div className="mb-1 flex items-center justify-between">
          <h2 className="flex items-center gap-2 font-display text-lg font-bold text-steel">
            <Send className="h-4 w-4 text-primary" />
            SEND ETH
          </h2>
          <button onClick={handleClose} className="text-muted-foreground">
            <X className="h-4 w-4" />
          </button>
        </div>
        <p className="mb-4 text-xs text-muted-foreground">
          Transfer ETH from your wallet to any address on Base Sepolia.
        </p>

        {/* recipient */}
        <label className="mb-1.5 block font-display text-[10px] tracking-widest text-muted-foreground">
          TO ADDRESS
        </label>
        <input
          value={to}
          onChange={(e) => setTo(e.target.value.trim())}
          placeholder="0x…"
          spellCheck={false}
          className="h-11 w-full rounded-lg border border-border bg-input px-3 font-mono text-sm outline-none focus:border-primary"
        />
        {to && !toValid && (
          <p className="mt-1 text-[10px] text-destructive">Not a valid address</p>
        )}

        {/* amount */}
        <label className="mb-1.5 mt-3 block font-display text-[10px] tracking-widest text-muted-foreground">
          AMOUNT (ETH)
        </label>
        <input
          value={amount}
          onChange={(e) => setAmount(e.target.value.replace(/[^0-9.]/g, ''))}
          placeholder="0.00"
          inputMode="decimal"
          className="h-11 w-full rounded-lg border border-border bg-input px-3 font-display text-sm outline-none focus:border-primary"
        />

        {/* ── inline PIN section ── */}
        {needsPin && (
          <div className="mt-4 rounded-lg border border-border bg-background/50 p-3">
            <div className="mb-2 flex items-center gap-2 font-display text-[10px] tracking-widest text-muted-foreground">
              {creating
                ? <><Lock className="h-3 w-3" /> CREATE A PIN TO CONTINUE</>
                : <><Lock className="h-3 w-3" /> UNLOCK YOUR WALLET TO SEND</>}
            </div>
            <p className="mb-3 text-[10px] text-muted-foreground">
              {creating
                ? "You haven't set a PIN yet. Choose a 6-digit PIN — it authorises all transactions."
                : 'Your wallet is locked. Enter your PIN to unlock and send in one step.'}
            </p>

            <label className="mb-1 block font-display text-[10px] tracking-widest text-muted-foreground">
              {creating ? 'NEW PIN' : 'PIN'}
            </label>
            <input
              value={pin}
              onChange={(e) => setPinValue(e.target.value.replace(/\D/g, '').slice(0, 6))}
              onKeyDown={(e) => { if (e.key === 'Enter' && !creating) send(); }}
              type="password"
              inputMode="numeric"
              autoComplete="one-time-code"
              placeholder="······"
              className="h-11 w-full rounded-lg border border-border bg-input px-3 text-center font-display text-2xl tracking-[0.5em] outline-none focus:border-primary"
            />

            {creating && (
              <>
                <label className="mb-1 mt-3 block font-display text-[10px] tracking-widest text-muted-foreground">
                  CONFIRM PIN
                </label>
                <input
                  value={confirm}
                  onChange={(e) => setConfirm(e.target.value.replace(/\D/g, '').slice(0, 6))}
                  onKeyDown={(e) => { if (e.key === 'Enter') send(); }}
                  type="password"
                  inputMode="numeric"
                  placeholder="······"
                  className="h-11 w-full rounded-lg border border-border bg-input px-3 text-center font-display text-2xl tracking-[0.5em] outline-none focus:border-primary"
                />
                {pin.length === 6 && confirm.length === 6 && pin !== confirm && (
                  <p className="mt-1 text-[10px] text-destructive">PINs do not match</p>
                )}
              </>
            )}
          </div>
        )}

        {/* send button */}
        <Button
          onClick={send}
          disabled={busy || !canSend}
          className="mt-4 h-11 w-full font-display tracking-widest"
        >
          {busy ? (
            <Loader2 className="mr-2 h-4 w-4 animate-spin" />
          ) : needsPin ? (
            <Unlock className="mr-2 h-4 w-4" />
          ) : (
            <Send className="mr-2 h-4 w-4" />
          )}
          {unlocking ? 'UNLOCKING…' : needsPin ? (creating ? 'SET PIN & SEND' : 'UNLOCK & SEND') : 'SEND'}
        </Button>
      </div>
    </div>
  );
}