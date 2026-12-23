'use client';

import { useEffect, useState } from 'react';

/**
 * The network the player is on. Everything chain-specific — wallet,
 * contracts, API instance, token, explorer — follows this one value.
 *
 * Agent, battle and game ids restart at 1 on each chain, so each network has
 * its own API instance and database. Never fall back from one to the other.
 */
export type NetworkId = 'base' | 'starknet';

export interface Network {
  id: NetworkId;
  /** e.g. "Base Sepolia" */
  label: string;
  /** token used for stakes, fees and purchases (18 decimals on both) */
  symbol: string;
  api: string;
  explorer: string;
  txUrl: (hash: string) => string;
  addressUrl: (address: string) => string;
}

const KEY = 'network';
const dev = process.env.NODE_ENV !== 'production';

export const BASE_MAINNET = Number(process.env.NEXT_PUBLIC_CHAIN_ID) === 8453;

const with0x = (h: string) => (h.startsWith('0x') ? h : `0x${h}`);

const baseExplorer = BASE_MAINNET ? 'https://basescan.org' : 'https://sepolia.basescan.org';
const starknetExplorer = 'https://sepolia.voyager.online';

export const NETWORKS: Record<NetworkId, Network> = {
  base: {
    id: 'base',
    label: BASE_MAINNET ? 'Base' : 'Base Sepolia',
    symbol: 'ETH',
    api: process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000',
    explorer: baseExplorer,
    txUrl: (h) => `${baseExplorer}/tx/${with0x(h)}`,
    addressUrl: (a) => `${baseExplorer}/address/${a}`,
  },
  starknet: {
    id: 'starknet',
    label: 'Starknet Sepolia',
    symbol: 'STRK',
    api: process.env.NEXT_PUBLIC_STARKNET_API_URL || (dev ? 'http://localhost:8001' : ''),
    explorer: starknetExplorer,
    txUrl: (h) => `${starknetExplorer}/tx/${with0x(h)}`,
    addressUrl: (a) => `${starknetExplorer}/contract/${a}`,
  },
};

/** Starknet needs its own API instance; without one it can't be selected. */
export const starknetAvailable = NETWORKS.starknet.api !== '';

export function getNetwork(): Network {
  if (typeof window === 'undefined') return NETWORKS.base;
  return localStorage.getItem(KEY) === 'starknet' && starknetAvailable
    ? NETWORKS.starknet
    : NETWORKS.base;
}

/** Switch network. Reloads, so no screen keeps data from the other chain. */
export function switchNetwork(id: NetworkId): void {
  localStorage.setItem(KEY, id);
  // ids in the URL (/battle?id=…, /agents/…) mean something else over there
  window.location.assign('/');
}

/** Whether the player had a wallet connected on this network, so a reload
 *  (including the one a network switch does) can reconnect silently. */
const walletKey = (id: NetworkId) => `wallet-connected:${id}`;
export const walletRemembered = (id: NetworkId) => localStorage.getItem(walletKey(id)) === '1';
export const rememberWallet = (id: NetworkId) => localStorage.setItem(walletKey(id), '1');
export const forgetWallet = (id: NetworkId) => localStorage.removeItem(walletKey(id));

/** For rendering: starts as Base to match server HTML, then settles. */
export function useNetwork(): Network {
  const [network, setNetwork] = useState<Network>(NETWORKS.base);
  useEffect(() => setNetwork(getNetwork()), []);
  return network;
}
