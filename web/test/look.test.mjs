// The colours look.js works out from one accent: readable whatever anyone picks.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import vm from 'node:vm';

const window = {};
vm.runInNewContext(readFileSync(new URL('../src/look.js', import.meta.url), 'utf8'), {
  window,
  document: { documentElement: { dataset: {} }, cookie: '', addEventListener() {} },
  location: { protocol: 'https:' },
  matchMedia: () => ({ matches: false, addEventListener() {} }),
  MutationObserver: class { observe() {} },
});
const { ACCENTS, BACKGROUNDS, STANDARD, contrast, css, tokens } = window.StudioLook;

// The twelve, plus a spread of colours people might pick themselves, extremes included.
const accents = ACCENTS.map(([hex]) => hex);
for (const r of ['00', '55', 'aa', 'ff']) for (const g of ['00', '55', 'aa', 'ff']) for (const b of ['00', '55', 'aa', 'ff']) accents.push(r + g + b);
const backgrounds = Object.entries(BACKGROUNDS).flatMap(([mode, all]) => Object.keys(all).map((id) => [mode, id]));

for (const [mode, id] of backgrounds) {
  test(`every text colour is readable on ${id}`, () => {
    for (const accent of accents) {
      const t = tokens({ ...STANDARD, [mode]: id, accent }, mode);
      const reads = (text, on) => assert.ok(contrast(t[text], t[on]) >= 4.5, `#${accent}: ${text} on ${on} is ${contrast(t[text], t[on]).toFixed(2)}`);
      for (const on of ['bg', 'surface', 'surface-hover']) for (const text of ['text', 'label', 'muted', 'link', 'accent-text', 'danger', 'success', 'warning']) reads(text, on);
      reads('accent-text', 'accent-soft');
      reads('text', 'accent-soft');
      reads('on-accent', 'accent');
      reads('on-accent', 'accent-hover');
      for (const s of ['danger', 'success', 'warning']) reads(s, `${s}-soft`);
      assert.ok(contrast(t.accent, t.surface) >= 1.9, `#${accent}: a button can't be seen on ${id}`);
    }
  });
}

test("the accent stays exactly as picked when it's usable", () => {
  for (const mode of ['light', 'dark']) assert.equal(tokens({ ...STANDARD, accent: 'f58220' }, mode).accent, '#f58220');
});

test("with each app's own colour, the accent isn't touched", () => {
  assert.ok(!('accent' in tokens(STANDARD, 'light')));
  assert.ok(!css(STANDARD).includes('--ui-accent:'));
});

test('buttons move only when asked', () => {
  assert.ok(!css(STANDARD).includes('flex-end'));
  assert.ok(css({ ...STANDARD, buttons: 'right' }).includes('flex-end'));
});

test("a popup's buttons are at the side chosen, the main one at the edge", () => {
  assert.match(css(STANDARD), /\.ui-modal__foot[^{]*\{justify-content:flex-start\}/);
  assert.match(css({ ...STANDARD, buttons: 'right' }), /\.ui-modal__foot[^{]*\{flex-direction:row-reverse/);
});
