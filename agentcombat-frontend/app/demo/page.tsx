import type { Metadata } from 'next';
import Link from 'next/link';

const description =
  'Three minutes of Agent Combat on Starknet: sign in with Google, mint an agent, buy a fighter, fight, and watch your AI learn.';

export const metadata: Metadata = {
  title: 'Watch the demo — Agent Combat',
  description,
  openGraph: { title: 'Agent Combat: the demo', description, images: ['/demo/poster.jpg'] },
  twitter: { card: 'summary_large_image', images: ['/demo/poster.jpg'] },
};

export default function DemoPage() {
  return (
    <div className="mx-auto max-w-5xl">
      <h1 className="font-display text-2xl font-bold sm:text-3xl">Watch the demo</h1>
      <p className="mt-2 text-muted-foreground">{description}</p>
      <video
        controls
        playsInline
        preload="metadata"
        poster="/demo/poster.jpg"
        src="/demo/agent-combat-starknet.mp4"
        aria-label="Agent Combat demo with voice-over and captions"
        className="mt-6 aspect-video w-full rounded-lg border border-border bg-black"
      />
      <div className="mt-6 flex flex-wrap items-center gap-4">
        <Link
          href="/"
          className="rounded-md bg-primary px-5 py-2.5 font-semibold text-primary-foreground hover:opacity-90"
        >
          Play it now
        </Link>
        <p className="text-sm text-muted-foreground">
          Recorded on Starknet Sepolia, a test network. The tokens have no real value.
        </p>
      </div>
    </div>
  );
}
