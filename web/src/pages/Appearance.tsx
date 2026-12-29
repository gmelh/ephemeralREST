/** Appearance: the palette button's window, with what the Studio Apps' Appearance has: light or dark,
 * the backgrounds, the accent colour, text size and which side buttons sit, with small previews of
 * light and dark. Each choice shows, and saves, straight away. */

import type { ComponentChildren } from 'preact';
import { useRef, useState } from 'preact/hooks';
import { look, saveLook, TEXT_SIZES, useLook, useTextSize, type Look, type Mode } from '../look';
import { Modal } from '../modal';
import { getPref, oneOf } from '../prefs';
import { Button, describe, Notice } from '../ui';

/** The palette: a drawing in the colour of the text around it. */
export function PaletteIcon() {
  return (
    <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"
         stroke-linejoin="round" aria-hidden="true">
      <path d="M12 3a9 9 0 1 0 0 18c1.2 0 1.8-.8 1.8-1.7 0-.5-.2-.9-.5-1.3-.3-.4-.5-.8-.5-1.3 0-1 .8-1.7 1.8-1.7H17a4 4 0 0 0 4-4C21 6.6 17 3 12 3z" />
      <circle cx="7.5" cy="11" r="1.2" fill="currentColor" stroke="none" />
      <circle cx="10" cy="7.3" r="1.2" fill="currentColor" stroke="none" />
      <circle cx="14.5" cy="7.3" r="1.2" fill="currentColor" stroke="none" />
      <circle cx="17.2" cy="11" r="1.2" fill="currentColor" stroke="none" />
    </svg>
  );
}

const OWN = '4768da';

export function Appearance({ onClose }: { onClose: () => void }) {
  const kit = look();
  const mine = useLook();
  const [size, setSize] = useTextSize();
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const queue = useRef<Promise<unknown>>(Promise.resolve());
  if (!kit) return null;

  // Until something's chosen, keep showing the light or dark they have now.
  const now: Look = mine ?? { ...kit.STANDARD, mode: getPref<Look['mode']>('theme', 'system', oneOf<Look['mode']>('light', 'dark')) };
  const custom = now.accent !== 'app' && !kit.ACCENTS.some(([hex]) => hex === now.accent);

  const save = (next: Look | null) => {
    setSaved(false);
    setError(null);
    // One at a time, in the order they were made, so the last choice is the one kept.
    queue.current = queue.current
      .then(() => saveLook(next))
      .then(() => setSaved(true))
      .catch((e: unknown) => setError(`That didn't save. ${describe(e)}`));
  };
  const choose = (patch: Partial<Look>) => {
    const next = { ...now, ...patch };
    kit.set(next);
    save(next);
  };
  const reset = () => {
    kit.set(null);
    save(null);
  };

  return (
    <Modal title="Appearance" intro="Each choice shows straight away, and is kept for your account." onClose={onClose}>
      <div class="ui-modal__body look">
      {error && <Notice tone="error">{error}</Notice>}
      <div class="look__rows">
        <Row label="Light or dark">
          <Choice name="mode" value={now.mode} onValue={(mode) => choose({ mode })}
                  options={[['light', 'Light'], ['dark', 'Dark'], ['system', 'Match my device']]} />
        </Row>
        {(['light', 'dark'] as Mode[]).map((mode) => (
          <Row key={mode} label={mode === 'light' ? 'Light background' : 'Dark background'}>
            {Object.entries(kit.BACKGROUNDS[mode]).map(([id, b]) => (
              <label key={id} class="look__bg" style={{ background: b.bg, color: b.text }}>
                <input type="radio" class="visually-hidden" name={mode} checked={now[mode] === id} onChange={() => choose({ [mode]: id })} />
                {b.name}
              </label>
            ))}
          </Row>
        ))}
        <Row label="Accent colour" hint={now.accent === 'app' ? "ephemeralREST's own colour" : custom ? `#${now.accent}` : kit.ACCENTS.find(([hex]) => hex === now.accent)?.[1]}>
          <div class="look__dots">
            <label class="look__dot look__dot--app" title="ephemeralREST's own colour">
              <input type="radio" class="visually-hidden" name="accent" aria-label="ephemeralREST's own colour" checked={now.accent === 'app'} onChange={() => choose({ accent: 'app' })} />
            </label>
            {/* The Studio Apps' Blue is ephemeralREST's own colour, which is already first. */}
            {kit.ACCENTS.filter(([hex]) => hex !== OWN || now.accent === OWN).map(([hex, name]) => (
              <label key={hex} class="look__dot" title={name} style={{ background: `#${hex}` }}>
                <input type="radio" class="visually-hidden" name="accent" aria-label={name} checked={now.accent === hex} onChange={() => choose({ accent: hex })} />
              </label>
            ))}
          </div>
          <label class={`btn look__custom ${custom ? 'is-chosen' : ''}`}>
            <input
              type="color"
              value={`#${now.accent === 'app' ? '4768da' : now.accent}`}
              ref={(el) => {
                if (!el) return;
                // Show it while they're picking; save once, when they've picked.
                el.oninput = () => kit.set({ ...now, accent: el.value.slice(1).toLowerCase() });
                el.onchange = () => choose({ accent: el.value.slice(1).toLowerCase() });
              }}
            />
            Your own
          </label>
        </Row>
        <Row label="Text size" hint="On this device">
          <Choice name="text" value={String(size)} onValue={(v) => setSize(Number(v))}
                  options={TEXT_SIZES.map(([v, label]) => [String(v), label] as [string, string])} />
        </Row>
        <Row label="Buttons" hint="Under forms and sections">
          <Choice name="buttons" value={now.buttons} onValue={(buttons) => choose({ buttons })}
                  options={[['left', 'On the left'], ['right', 'On the right']]} />
        </Row>
      </div>
      <div class="look__previews">
        <Preview look={now} mode="light" />
        <Preview look={now} mode="dark" />
      </div>
      </div>
      <div class="ui-modal__foot">
        <Button variant="primary" onClick={onClose}>Done</Button>
        <Button onClick={reset} disabled={!mine}>Use the standard look</Button>
        <span class="muted small look__saved" role="status">{saved ? 'Saved' : ''}</span>
      </div>
    </Modal>
  );
}

function Row({ label, hint, children }: { label: string; hint?: string | undefined; children: ComponentChildren }) {
  return (
    <fieldset class="look__row">
      <legend class="visually-hidden">{label}</legend>
      <div aria-hidden="true">
        <strong>{label}</strong>
        {hint && <div class="muted small">{hint}</div>}
      </div>
      <div class="look__control">{children}</div>
    </fieldset>
  );
}

function Choice<T extends string>({ name, value, options, onValue }: {
  name: string;
  value: T;
  options: Array<[T, string]>;
  onValue: (value: T) => void;
}) {
  return (
    <div class="look__choice">
      {options.map(([id, label]) => (
        <label key={id}>
          <input type="radio" class="visually-hidden" name={name} checked={value === id} onChange={() => onValue(id)} />
          {label}
        </label>
      ))}
    </div>
  );
}

/** A small page in light or dark, so both can be seen at once. */
function Preview({ look: choice, mode }: { look: Look; mode: Mode }) {
  const kit = look()!;
  const t = kit.tokens(choice.accent === 'app' ? { ...choice, accent: '4768da' } : choice, mode);
  return (
    <div class="look__preview" aria-hidden="true" style={{ background: t.bg, borderColor: t.border, color: t.text }}>
      <div class="look__page" style={{ background: t.surface, borderColor: t.border }}>
        <strong>{mode === 'light' ? 'Light' : 'Dark'}</strong>
        <div>
          Some text and <span style={{ color: t.link, textDecoration: 'underline' }}>a link</span>
        </div>
        <div class="look__note" style={{ background: t['accent-soft'], color: t['accent-text'], borderColor: t.accent }}>A highlight</div>
        <div style={{ textAlign: choice.buttons }}>
          <span class="look__button" style={{ background: t.accent, color: t['on-accent'] }}>Save</span>
        </div>
      </div>
    </div>
  );
}
