/** A box over the page for doing one thing. Escape or × closes it; clicking outside doesn't, so
 * half-typed work isn't lost by accident. (The Studio Apps' one.) Inside it: a `ui-modal__form` (if it saves something)
 * holding `ui-modal__body` and `ui-modal__foot`. */

import type { ComponentChildren } from 'preact';
import { useEffect, useId, useRef } from 'preact/hooks';

export function Modal({ title, intro, wide = false, onClose, children }: {
  title: string; intro?: ComponentChildren; wide?: boolean; onClose: () => void; children: ComponentChildren;
}) {
  const box = useRef<HTMLDialogElement>(null);
  const id = useId();
  useEffect(() => {
    const dialog = box.current;
    if (dialog && !dialog.open) dialog.showModal();
    return () => dialog?.close();
  }, []);
  return (
    <dialog class={`ui-modal${wide ? ' ui-modal--wide' : ''}`} ref={box} aria-labelledby={id}
            onCancel={(e) => {
              if (e.target !== box.current) return;
              e.preventDefault();
              onClose();
            }}>
      <header class="ui-modal__head">
        <div>
          <h2 id={id}>{title}</h2>
          {intro && <p class="ui-modal__intro">{intro}</p>}
        </div>
        <button type="button" class="ui-modal__close" aria-label="Close" onClick={onClose}>×</button>
      </header>
      {children}
    </dialog>
  );
}
