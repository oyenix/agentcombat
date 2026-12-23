'use client';

import { useEffect, useState } from 'react';

/**
 * Immersive game mode — used by the COMBAT SCREEN ONLY, and only from the
 * countdown to the end of the fight (and while arranging the buttons). The
 * lobby, the queue and the result stay upright like every other page.
 *
 * How landscape is achieved, in order of preference:
 * 1. requestFullscreen, on the tap that starts the fight (hides browser
 *    chrome, and is a precondition for orientation.lock on Android)
 * 2. screen.orientation.lock('landscape'), when the countdown starts
 * 3. iOS / unsupported: CSS-rotate the game 90° while the device is held
 *    portrait, so the fight is ALWAYS landscape however the phone is
 *    held. Buttons keep working — the browser hit-tests through
 *    transforms.
 */

/** Must run inside a tap: browsers refuse fullscreen otherwise. */
function enterFullscreen(): void {
  if (!window.matchMedia('(pointer: coarse)').matches) return;
  if (document.fullscreenElement) return;
  document.documentElement.requestFullscreen?.({ navigationUI: 'hide' })
    .catch(() => { /* denied: the CSS fallback still turns the fight */ });
}

export async function exitGameMode(): Promise<void> {
  try {
    (screen.orientation as any)?.unlock?.();
  } catch {}
  try {
    if (document.fullscreenElement) await document.exitFullscreen();
  } catch {}
}

/**
 * Fire-and-forget unlock for non-game screens. Safe to call on every
 * route change: it is a no-op when nothing is locked, and it guarantees a
 * fight that locked landscape can't leave the rest of the app sideways.
 */
export function releaseGameMode(): void {
  if (typeof window === 'undefined') return;
  void exitGameMode();
}

/**
 * Hook for the combat screen.
 * - `playing`: from the tap that starts a fight until it's over; leaving it
 *   gives fullscreen back
 * - `landscape`: turn the screen now
 * Returns `rotated` (the CSS fallback is on), the game root's
 * `containerStyle`, and `activate()` to call from the tap.
 */
export function useLandscapeGameMode(playing: boolean, landscape: boolean) {
  const [rotated, setRotated] = useState(false);

  useEffect(() => {
    if (!landscape) return;
    let live = true;
    const coarse = window.matchMedia('(pointer: coarse)'); // touch device
    const portrait = window.matchMedia('(orientation: portrait)');
    // still upright after asking for a real turn? then fake it
    const evaluate = () => { if (live) setRotated(portrait.matches && coarse.matches); };
    (async () => {
      try { if (coarse.matches) await (screen.orientation as any)?.lock?.('landscape'); } catch { /* unsupported (iOS) */ }
      if (!live) return;
      evaluate();
      portrait.addEventListener?.('change', evaluate);
      window.addEventListener('resize', evaluate);
    })();
    return () => {
      live = false;
      portrait.removeEventListener?.('change', evaluate);
      window.removeEventListener('resize', evaluate);
      setRotated(false);
      try { (screen.orientation as any)?.unlock?.(); } catch { /* unsupported */ }
    };
  }, [landscape]);

  useEffect(() => {
    if (!playing) return;
    return () => { void exitGameMode(); };
  }, [playing]);

  const containerStyle: React.CSSProperties = rotated
    ? {
        position: 'fixed',
        top: 0,
        left: 0,
        width: '100vh',
        height: '100vw',
        transform: 'rotate(90deg) translateY(-100%)',
        transformOrigin: 'top left',
      }
    : { position: 'fixed', inset: 0 };

  return { rotated, containerStyle, activate: enterFullscreen };
}
