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
