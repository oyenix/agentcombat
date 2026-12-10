let cached: { price: number; at: number } | null = null;

export async function getEthPrice(): Promise<number> {
  if (cached && Date.now() - cached.at < 60_000) return cached.price;
  const res = await fetch('https://api.coinbase.com/v2/prices/ETH-USD/spot');
  const price = Number((await res.json())?.data?.amount);
  if (!res.ok || !(price > 0)) throw new Error('ETH price unavailable');
  cached = { price, at: Date.now() };
  return price;
}

export function usdToWei(usd: number, ethUsd: number): bigint {
  if (ethUsd <= 0) return BigInt(0);
  return BigInt(Math.round((usd / ethUsd) * 1e12)) * BigInt(1e6);
}
