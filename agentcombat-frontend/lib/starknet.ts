export const SN_SEPOLIA = '0x534e5f5345504f4c4941';

export const STARKNET_CONTRACTS = {
  agentNft: '0x014019c349cfe4fc1684faa7bd0e244fd0f5bb02f6295f9f7eef6de92035ae3b',
  battleArena: '0x0345a2834588186c5c211ba414833dab5e9fd926b0f08b8ba287c38d302f862c',
  soloArena: '0x02fed8d9b047c40a07eb074ee61430bb150972d31562318892c249578b3c1e2e',
  league: '0x05ea5d7638f68ae0e97bf7ae793c23f6d969d13f54f061e517f0912f3520353c',
  tournament: '0x00361379d4db98b5ecc6d9d119066000dd6eb692ca31638ed5ba21a759a66943',
  marketplace: '0x037cca99606c3b79106ff3e43fa5ddb85e8a5fdc92855be164c798b057080f08',
  shop: '0x01e74300d47234d101e81c24da5cb5c80c5db3d9d18cf0a38d76d16fddacb396',
} as const;

/** Connect Ready (Argent) or Braavos and move it to Starknet Sepolia. */
export async function connectStarknet(): Promise<string> {
  const w = window as any;
  const wallet = w.starknet_argentX ?? w.starknet_braavos ?? w.starknet;
  if (!wallet) throw new Error('No Starknet wallet found. Install Ready or Braavos.');
  const [address] = await wallet.request({ type: 'wallet_requestAccounts' });
  const chainId = await wallet.request({ type: 'wallet_requestChainId' });
  if (chainId !== SN_SEPOLIA) {
    await wallet.request({
      type: 'wallet_switchStarknetChain',
      params: { chainId: SN_SEPOLIA },
    });
  }
  return '0x' + address.slice(2).toLowerCase().padStart(64, '0');
}
