import { useEffect, useState } from 'react';
import { api } from './api';

const FRESH_MS = 60_000;     // the backend asks for a new rate once a minute too
let rate: number | null = null;
let askedAt = -Infinity;
let asking: Promise<void> | null = null;

/** Ask for the rate at most once a minute, however many screens want it.
 *  A failed lookup keeps the last known rate. */
function loadRate(): Promise<void> {
  if (asking) return asking;
  if (Date.now() - askedAt < FRESH_MS) return Promise.resolve();
  askedAt = Date.now();
  asking = api.marketCatalog()
    .then((c) => { if (c.token_usd_price > 0) rate = c.token_usd_price; })
    .catch(() => {})
    .finally(() => { asking = null; });
  return asking;
}

/** Live USD price of one ETH or STRK, or null until it's known. Switching
 *  network reloads the page, so a rate never outlives its token. */
export function useTokenUsd(): number | null {
  const [usd, setUsd] = useState(rate);
  useEffect(() => {
    let live = true;
    const update = () => loadRate().then(() => { if (live) setUsd(rate); });
    update();
    const timer = setInterval(update, FRESH_MS);
    return () => { live = false; clearInterval(timer); };
  }, []);
  return usd;
}

/** Turns a token amount into "≈ $58.08", or '' while the rate is unknown. */
export function useUsd(): (amount: number) => string {
  const usd = useTokenUsd();
  return (amount) => (usd === null || !Number.isFinite(amount) ? '' : `≈ ${fmtUsd(amount * usd)}`);
}

export function fmtUsd(usd: number): string {
  if (usd > 0 && usd < 0.01) return 'under $0.01';
  return usd.toLocaleString('en-US', { style: 'currency', currency: 'USD' });
}

/** Token base units (18 decimals) for a USD amount at the given price. */
export function usdToWei(usd: number, tokenUsd: number): bigint {
  if (tokenUsd <= 0) return BigInt(0);
  return BigInt(Math.round((usd / tokenUsd) * 1e12)) * BigInt(1e6);
}

/** Token amount for display: more decimals the smaller it is, since the same
 *  $1 is 0.0007 ETH or 18 STRK. */
export function fmtAmount(amount: number): string {
  if (amount === 0) return '0';
  if (amount >= 100) return amount.toFixed(0);
  if (amount >= 1) return amount.toFixed(2);
  return Number(amount.toPrecision(3)).toLocaleString('en-US', { maximumFractionDigits: 10 });
}
