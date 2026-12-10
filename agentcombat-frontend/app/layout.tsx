import { NetworkSwitcher } from '@/components/game/network-switcher';
import './globals.css';
import type { Metadata } from 'next';
import { Orbitron, Press_Start_2P, Rajdhani } from 'next/font/google';
import { Providers } from './providers';

const orbitron = Orbitron({
  subsets: ['latin'],
  variable: '--font-display',
  display: 'swap',
});

const rajdhani = Rajdhani({
  subsets: ['latin'],
  weight: ['400', '500', '600', '700'],
  variable: '--font-body',
  display: 'swap',
});

// 8-bit type for the arena only — HUD, damage numbers, VS slam.
const pressStart = Press_Start_2P({
  subsets: ['latin'],
  weight: '400',
  variable: '--font-pixel',
  display: 'swap',
});

export const metadata: Metadata = {
  metadataBase: new URL('https://www.agentcombat.xyz'),
  title: 'Agent Arena — AI-Powered Onchain Battle Game',
  description:
    'Create, train, and battle autonomous AI-powered NFT agents on Base Sepolia. A Pokémon-style AI battle ecosystem where agents learn, evolve, and compete.',
  openGraph: {
    title: 'Agent Arena',
    description:
      'Create, train, and battle autonomous AI-powered NFT agents on Base Sepolia.',
  },
  // iOS home-screen install (Android reads these from manifest.ts instead)
  appleWebApp: {
    capable: true,
    statusBarStyle: 'black-translucent',
    title: 'Agent Combat',
  },
  viewport: {
    width: 'device-width',
    initialScale: 1,
    maximumScale: 1,
    userScalable: false,
    viewportFit: 'cover',     // draw under the notch/home-indicator area
  },
  themeColor: '#08090f',      // status bar / URL bar tint matches the theme
  other: {
    'talentapp:project_verification':
      '2aa7a19b3e43e2a67c598c51b4b5eb4275726462455b8d3e711fd89a5e47506cfde0bb7de2083ecb2bcb824610e6c656879a473151afb30e0983f67c2619fa34',
  },
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en" className="dark">
      <body
        className={`${orbitron.variable} ${rajdhani.variable} ${pressStart.variable} font-body antialiased`}
      >
        <Providers>{children}</Providers>
      <NetworkSwitcher />
      </body>
    </html>
  );
}