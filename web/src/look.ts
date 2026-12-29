/** The person's own look (the palette button in the app bar), as in the Studio Apps. The work is in
 * look.js, which index.html loads before anything is drawn. */

import { useEffect, useState } from 'preact/hooks';
import { api } from './api';
import { getPref, usePref } from './prefs';

export type Mode = 'light' | 'dark';

export interface Look {
  mode: Mode | 'system';
  light: string;
  dark: string;
  /** Six hex digits, or "app": ephemeralREST's own colour. */
  accent: string;
  buttons: 'left' | 'right';
}

interface Background { name: string; bg: string; surface: string; border: string; text: string }

export interface StudioLook {
  STANDARD: Look;
  BACKGROUNDS: Record<Mode, Record<string, Background>>;
  ACCENTS: Array<[hex: string, name: string]>;
  tokens: (look: Look, mode: Mode) => Record<string, string>;
  set: (look: Look | null) => void;
  sync: (look: Look | null) => void;
  current: () => Look | null;
  onSwitch: ((mode: Mode) => void) | null;
}

declare global {
  interface Window { StudioLook?: StudioLook }
}

export const look = (): StudioLook | undefined => window.StudioLook;

/** The look in use, or null for the standard one; follows changes made anywhere. */
export function useLook(): Look | null {
  const [, force] = useState(0);
  useEffect(() => {
    const changed = () => force((n) => n + 1);
    window.addEventListener('studiolook', changed);
    return () => window.removeEventListener('studiolook', changed);
  }, []);
  return look()?.current() ?? null;
}

export const saveLook = (next: Look | null): Promise<unknown> =>
  next ? api('/me/look', 'PUT', next) : api('/me/look', 'DELETE');

/** Signed in: catch up with the look kept with the account, and keep the light/dark switch there too. */
export function startLook(): void {
  const kit = look();
  if (!kit) return;
  kit.onSwitch = (mode) => { void api('/me/look', 'PATCH', { mode }).catch(() => undefined); };
  void api<{ look: Look | null }>('/me/look').then((r) => kit.sync(r.look)).catch(() => undefined);
}

// ---- Text size: kept on this device, because it depends on the screen ---------------------------

export const TEXT_SIZES: Array<[percent: number, label: string]> = [[90, 'Smaller'], [100, 'Normal'], [115, 'Larger'], [130, 'Largest']];
const isSize = (v: unknown): v is number => TEXT_SIZES.some(([size]) => size === v);

const applySize = (size: number) => { document.documentElement.style.zoom = size === 100 ? '' : String(size / 100); };
export const startTextSize = (): void => applySize(getPref('text_size', 100, isSize));

export function useTextSize(): [number, (size: number) => void] {
  const [size, setSize] = usePref<number>('text_size', 100, isSize);
  useEffect(() => applySize(size), [size]);
  return [size, setSize];
}
