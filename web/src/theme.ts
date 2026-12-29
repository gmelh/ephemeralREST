/**
 * Light or dark appearance.
 * Until someone picks one, the app follows the computer's own setting.
 * index.html applies the remembered choice before the page first paints, so there's no flash.
 * Someone with a look of their own (look.ts) has light or dark in that: look.js notices this
 * switch being used, and keeps it there.
 */

import { useEffect, useState } from 'preact/hooks';
import { clearPref, getPref, hasPref, oneOf, setPref } from './prefs';

export type Theme = 'light' | 'dark';
const KEY = 'theme';
const valid = oneOf<Theme>('light', 'dark');
const systemQuery = () => matchMedia('(prefers-color-scheme: dark)');
const system = (): Theme => (systemQuery().matches ? 'dark' : 'light');
const shown = (): Theme => (document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light');

function apply(theme: Theme): void {
  document.documentElement.dataset.theme = theme;
}

/** At start-up: apply the remembered theme, and follow the computer's setting until one is chosen. */
export function startTheme(): void {
  apply(getPref(KEY, system(), valid));
  systemQuery().addEventListener('change', () => {
    if (!hasPref(KEY)) apply(system());
  });
  // Back to the standard look: the light or dark that came with the old one is forgotten too.
  window.addEventListener('studiolook', () => {
    if (!window.StudioLook?.current()) clearPref(KEY);
  });
}

/** The theme on screen, however it was chosen, and a way to change (and remember) it. */
export function useTheme(): [Theme, (theme: Theme) => void] {
  const [theme, setTheme] = useState<Theme>(shown);
  useEffect(() => {
    const watch = new MutationObserver(() => setTheme(shown()));
    watch.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
    setTheme(shown());
    return () => watch.disconnect();
  }, []);
  return [theme, (next) => {
    setPref(KEY, next);
    apply(next);
  }];
}
