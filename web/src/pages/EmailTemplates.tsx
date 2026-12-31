/** The wording and look of each email the server sends, with a live preview. */

import { useEffect, useRef, useState } from 'preact/hooks';
import { api, type EmailHeader, type EmailLook, type EmailTemplate } from '../api';
import { Modal } from '../modal';
import { Link, navigate } from '../router';
import { Button, Field, Loading, Notice, PageHeader, Select, TextArea, UserError, describe, useLoad } from '../ui';

interface TemplateInfo { label: string; description: string; vars: Record<string, string> }

export const TEMPLATES: Record<string, TemplateInfo> = {
  'test': { label: 'Test email', description: 'Sent from the Email page to check the mail settings.', vars: {} },
  'registration-verification': { label: 'Verify email address', description: 'Sent when someone registers, with a link to confirm their address.',
    vars: { name: 'Their name', verify_url: 'The verification link (lasts 24 hours)' } },
  'invitation': { label: 'Invitation', description: 'Sent when an administrator adds someone with New key, with a link to accept.',
    vars: { name: 'Their name', invite_url: 'The link to accept (lasts 7 days)' } },
  'set-password': { label: 'Set a password', description: 'Sent once an address is verified, with a link to choose a password.',
    vars: { name: 'Their name', set_password_url: 'The link (lasts 24 hours)' } },
  'user-activated': { label: 'Account ready', description: 'Sent when a new account has its password. Contains the API key.',
    vars: { name: 'Their name', api_key: 'Their API key' } },
  'password-reset-required': { label: 'New password needed', description: 'Sent for a forgotten password, or when an administrator asks for a new one.',
    vars: { name: 'Their name', set_password_url: 'The link (lasts 24 hours)' } },
  '2fa-code': { label: 'Sign-in code', description: 'Sent when someone logs in on a device that isn\'t remembered.',
    vars: { name: 'Their name', code: 'The 6-digit code', expiry_minutes: 'Minutes until it expires' } },
  'key-rotated': { label: 'New API key', description: 'Sent when a key is replaced, by its owner or an administrator.',
    vars: { name: 'Their name', identifier: 'Their email address', api_key: 'The new key' } },
  'key-rotated-notice': { label: 'API key replaced', description: 'Tells someone that their key was replaced, without showing the new one.',
    vars: { name: 'Their name', identifier: 'Their email address', date: 'When it was replaced' } },
};

const SAMPLE: Record<string, string> = {
  name: 'Alex Example', verify_url: 'https://example.com/verify?t=…', invite_url: 'https://example.com/verify?t=…', set_password_url: 'https://example.com/set-password?t=…',
  api_key: 'k7Hq…example…P2', code: '482913', expiry_minutes: '10', identifier: 'alex@example.com', date: '3 March 2027',
};

type Tab = 'list' | 'look';
const TABS: Array<[Tab, string, string]> = [['look', 'Every email', '/email/look'], ['list', 'Individual emails', '/email/templates']];

/** Two tabs: the look every email shares, and each email's own wording, which opens in a window. */
export function EmailTemplates({ tab, open }: { tab: Tab; open?: string }) {
  // A tab that's been opened stays as it was left, half-made changes included.
  const opened = useRef(new Set<Tab>());
  opened.current.add(tab);
  const info = open ? TEMPLATES[open] : undefined;
  return (
    <>
      <p class="crumbs"><Link href="/email">Email</Link></p>
      <PageHeader title="Email templates" />
      <nav class="ui-tabs" aria-label="Email templates">
        {TABS.map(([id, label, href]) => (
          <Link key={id} href={href} class={`ui-tab${id === tab ? ' is-active' : ''}`} aria-current={id === tab ? 'page' : undefined}>{label}</Link>
        ))}
      </nav>
      {opened.current.has('look') && <div class="ui-tabpage" hidden={tab !== 'look'}><EveryEmailLook /></div>}
      {opened.current.has('list') && (
        <div class="ui-tabpage" hidden={tab !== 'list'}>
          {open && !info && <Notice tone="error">There's no email template called "{open}".</Notice>}
          <table class="table">
            <tbody>
              {Object.entries(TEMPLATES).map(([name, t]) => (
                <tr key={name}>
                  <td><Link href={`/email/templates/${name}`} class="row-link">{t.label}</Link></td>
                  <td class="muted">{t.description}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {open && info && <EmailTemplateEditor key={open} name={open} info={info} onClose={() => navigate('/email/templates')} />}
    </>
  );
}

/** The look of every email, changed together: header image, colours and footer. */
type Look = Omit<EmailLook, 'same'>;
const ORIGINAL: Look = {
  bg_color: '#f4f4f4', panel_color: '#ffffff', text_color: '#1a1a1a', content_width: 600, header_align: 'left',
  footer_text: 'ephemeralREST', header: null,
};
const MAX_IMAGE = 1024 * 1024;

/** Read a chosen image, or say why it can't be used. The server checks it again. */
async function readImage(file: File): Promise<EmailHeader> {
  if (!['image/png', 'image/jpeg', 'image/gif'].includes(file.type)) {
    throw new UserError("Choose a PNG, JPEG or GIF image. Many mail programs can't show other kinds, such as SVG or WebP.");
  }
  if (file.size > MAX_IMAGE) throw new UserError('That image is over 1 MB. It goes in every email, so choose a smaller one.');
  const image = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(new UserError("That file couldn't be read."));
    reader.readAsDataURL(file);
  });
  return new Promise((resolve, reject) => {
    const probe = new Image();
    probe.onload = () => resolve({
      image, image_width: probe.naturalWidth, image_height: probe.naturalHeight, width: Math.max(20, Math.min(probe.naturalWidth, 600)),
    });
    probe.onerror = () => reject(new UserError('That image looks damaged. Try saving it again, or choose another.'));
    probe.src = image;
  });
}

function EveryEmailLook() {
  const [loaded, reload] = useLoad(() => api<EmailLook>('/admin/email-look'), []);
  const [draft, setDraft] = useState<Look | null>(null);
  const [message, setMessage] = useState<{ tone: 'success' | 'error'; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (loaded.state !== 'ready') return;
    const { same: _same, ...look } = loaded.data;
    setDraft(look);
  }, [loaded]);

  const save = async (look: Look, done: string) => {
    setBusy(true);
    setMessage(null);
    try {
      const { header, ...rest } = look;
      const before = loaded.state === 'ready' ? loaded.data.header : null;
      // The image itself is only sent when it's a new one.
      const change = header && header.image === before?.image ? { width: header.width } : header && { image: header.image, width: header.width };
      await api('/admin/email-look', 'POST', { ...rest, header: change });
      setMessage({ tone: 'success', text: done });
      reload();
    } catch (e) {
      setMessage({ tone: 'error', text: describe(e) });
    } finally {
      setBusy(false);
    }
  };

  const choose = async (input: HTMLInputElement) => {
    const file = input.files?.[0];
    input.value = '';  // so the same file can be chosen again
    if (!file || !draft) return;
    setMessage(null);
    try {
      const header = await readImage(file);
      setDraft((d) => d && { ...d, header });
    } catch (e) {
      setMessage({ tone: 'error', text: describe(e) });
    }
  };

  return (
    <div class="email-look">
      {message && <Notice tone={message.tone}>{message.text}</Notice>}
      <Loading result={loaded}>{() => draft && loaded.state === 'ready' && (
        <div class="columns">
          <div class="card form-card">
            <p class="muted small">
              {loaded.data.same ? 'Changes every email at once. Their messages stay as they are.'
                : 'Some emails have a look or a footer of their own. Saving here replaces those too. Their messages stay as they are.'}
            </p>
            <div class="field">
              <span>Header image</span>
              <div class="image-field__row">
                {draft.header && <img class="image-field__thumb email-look__thumb" src={draft.header.image} alt="The header image" />}
                <label class="btn">{draft.header ? 'Replace' : 'Choose an image'}
                  <input type="file" class="visually-hidden" accept="image/png,image/jpeg,image/gif"
                         onChange={(e) => void choose(e.currentTarget)} /></label>
                {draft.header && <Button onClick={() => setDraft({ ...draft, header: null })}>Remove</Button>}
              </div>
              <small class="muted">{draft.header
                ? `This image is ${draft.header.image_width} pixels wide. Close to the email's width, it's a banner against the top and both sides.`
                : 'PNG, JPEG or GIF, up to 1 MB.'}</small>
            </div>
            <div class="swatch-row">
              {([['bg_color', 'Background'], ['panel_color', 'Panel'], ['text_color', 'Text']] as const).map(([key, label]) => (
                <label class="field" key={key}><span>{label}</span>
                  <input type="color" value={draft[key]} onInput={(e) => setDraft({ ...draft, [key]: e.currentTarget.value })} /></label>
              ))}
              <Field label="Email width (px)" type="number" value={String(draft.content_width || '')}
                     onValue={(v) => setDraft((d) => d && { ...d, content_width: Number(v) })} />
              <Select label="Heading" value={draft.header_align} onValue={(v) => setDraft((d) => d && { ...d, header_align: v })}
                      options={[['left', 'Left'], ['center', 'Centred']]} />
              {draft.header && (
                <Field label="Image width (px)" type="number" value={String(draft.header.width || '')}
                       onValue={(v) => setDraft((d) => d && d.header && { ...d, header: { ...d.header, width: Number(v) } })} />
              )}
            </div>
            <TextArea label="Footer" rows={2} value={draft.footer_text} onValue={(v) => setDraft({ ...draft, footer_text: v })}
                      hint="Web addresses become links." />
            <div class="actions">
              <Button variant="primary" busy={busy} onClick={() => void save(draft, 'Saved. Every email now has this look.')}>
                Save for every email</Button>
              <Button busy={busy} onClick={() => {
                if (confirm('Go back to the original look and footer for every email, and take away the header image?')) {
                  void save(ORIGINAL, 'Every email is back to the original look.');
                }
              }}>Original look</Button>
            </div>
          </div>
          <div class="card">
            <h2 class="card__title">Preview</h2>
            <iframe class="email-preview email-preview--look" title="Preview of every email's look" sandbox="" srcdoc={render({
              ...draft, name: '', subject: '', header_text: 'Verify Your Email',
              body_text: 'Hi {name},\n\nClick the link below to verify your email address:\n\n{verify_url}',
            }, SAMPLE, draft.header)} />
          </div>
        </div>
      )}</Loading>
    </div>
  );
}

/** Link, line and footer colours that can be read on a panel, as in email_service.py. */
function panelShades(panel: string) {
  const [r = 255, g = 255, b = 255] = [1, 3, 5].map((i) => parseInt(panel.slice(i, i + 2), 16));
  return 0.299 * r + 0.587 * g + 0.114 * b < 128
    ? { link: '#8ab8e6', line: '#4a4a4a', muted: '#a8a8a8' }
    : { link: '#2E75B6', line: '#e0e0e0', muted: '#888' };
}

/** From this share of the email's width an image is a banner: against the top and both sides. */
const BANNER_FROM = 0.75;

/** Same layout as email_service.py's _render_template_html, for the preview. */
function render(t: EmailTemplate, vars: Record<string, string>, header: EmailHeader | null): string {
  const fill = (s: string) => s.replace(/\{(\w+)\}/g, (m, k: string) => (k in vars ? vars[k]! : m));
  const esc = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;');
  const link = (s: string) => s.replace(/(https?:\/\/[^\s<>"']+)/g, `<a href="$1" style="color:${panelShades(t.panel_color).link};word-break:break-all;">$1</a>`);
  const body = fill(t.body_text).split('\n')
    .map((line) => (line.trim() ? `<p style="margin:0 0 12px;">${link(esc(line))}</p>` : '<br>')).join('');
  const w = Number(t.content_width) || 600;
  const shades = panelShades(t.panel_color);
  const footer = fill(t.footer_text).split('\n').map((line) => link(esc(line))).join('<br>');
  let top = '', outer = '32px 16px', corners = '6px';
  if (header) {
    const width = Math.min(header.width || 600, w);
    if (width >= w * BANNER_FROM) {
      [outer, corners] = ['0 0 32px', '0 0 6px 6px'];
      top = `<tr><td style="padding:0;font-size:0;line-height:0;"><img src="${header.image}" alt="" width="${w}" style="display:block;width:100%;height:auto;border:0;"></td></tr>`;
    } else {
      top = `<tr><td style="padding:28px 32px 0;text-align:${t.header_align};"><img src="${header.image}" alt="" width="${width}" style="display:inline-block;width:${width}px;max-width:100%;height:auto;border:0;"></td></tr>`;
    }
  }
  return `<!DOCTYPE html><html><head><meta charset="UTF-8"></head>
<body style="margin:0;padding:0;background:${t.bg_color};font-family:Arial,sans-serif;">
<table width="100%" cellpadding="0" cellspacing="0" style="background:${t.bg_color};"><tr><td align="center" style="padding:${outer};">
<table width="100%" cellpadding="0" cellspacing="0" style="max-width:${w}px;background:${t.panel_color};border-radius:${corners};overflow:hidden;">
${top}<tr><td style="padding:28px 32px 20px;border-bottom:1px solid ${shades.line};text-align:${t.header_align};"><span style="font-size:18px;font-weight:600;color:${t.text_color};">${esc(fill(t.header_text))}</span></td></tr>
<tr><td style="padding:28px 32px;color:${t.text_color};font-size:14px;line-height:1.6;">${body}</td></tr>
<tr><td style="padding:16px 32px;background:${t.panel_color};color:${shades.muted};font-size:12px;border-top:1px solid ${shades.line};">${footer}</td></tr>
</table></td></tr></table></body></html>`;
}

/** One email: its message and its look on two tabs, beside a preview. */
function EmailTemplateEditor({ name, info, onClose }: { name: string; info: TemplateInfo; onClose: () => void }) {
  const [loaded, reload] = useLoad(() => api<EmailTemplate>(`/admin/email-templates/${name}`), [name]);
  const [look] = useLoad(() => api<EmailLook>('/admin/email-look'), []);
  const [draft, setDraft] = useState<EmailTemplate | null>(null);
  const [part, setPart] = useState<'message' | 'look'>('message');
  const [message, setMessage] = useState<{ tone: 'success' | 'error'; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (loaded.state === 'ready') setDraft({ ...loaded.data });
  }, [loaded]);

  const run = async (action: () => Promise<string>) => {
    setBusy(true);
    setMessage(null);
    try {
      setMessage({ tone: 'success', text: await action() });
      reload();
    } catch (e) {
      setMessage({ tone: 'error', text: describe(e) });
    } finally {
      setBusy(false);
    }
  };
  const save = () => void run(async () => {
    await api(`/admin/email-templates/${name}`, 'POST', draft);
    return 'Saved.';
  });
  const reset = () => {
    if (!confirm('Go back to the original wording and look for this email?')) return;
    void run(async () => {
      await api(`/admin/email-templates/${name}/reset`, 'POST');
      return 'Back to the original.';
    });
  };
  const set = (key: keyof EmailTemplate) => (value: string) =>
    setDraft((d) => d && { ...d, [key]: key === 'content_width' ? Number(value) : value });

  return (
    <Modal title={info.label} intro={info.description} wide onClose={onClose}>
      <div class="ui-modal__body">
        {message && <Notice tone={message.tone}>{message.text}</Notice>}
        <Loading result={loaded}>{() => draft && (
          <div class="email-edit">
            <div class="email-edit__side">
              <div class="tabs">
                <button type="button" class={part === 'message' ? 'is-active' : ''} aria-pressed={part === 'message'} onClick={() => setPart('message')}>Message</button>
                <button type="button" class={part === 'look' ? 'is-active' : ''} aria-pressed={part === 'look'} onClick={() => setPart('look')}>Look</button>
              </div>
              {part === 'message' ? (
                <>
                  <Field label="Subject" value={draft.subject} onValue={set('subject')} />
                  <Field label="Heading" value={draft.header_text} onValue={set('header_text')} />
                  <TextArea label="Message" rows={8} value={draft.body_text} onValue={set('body_text')} />
                  {Object.keys(info.vars).length > 0 && (
                    <p class="vars muted small">
                      Filled in when it's sent: {Object.entries(info.vars).map(([k, v]) => <span key={k} title={v}><code>{`{${k}}`}</code> {v}</span>)}
                    </p>
                  )}
                </>
              ) : (
                <>
                  <p class="muted small">For this email only. To change them all, use the <Link href="/email/look">Every email</Link> tab.</p>
                  <div class="swatch-row">
                    <label class="field"><span>Background</span><input type="color" value={draft.bg_color} onInput={(e) => set('bg_color')(e.currentTarget.value)} /></label>
                    <label class="field"><span>Panel</span><input type="color" value={draft.panel_color} onInput={(e) => set('panel_color')(e.currentTarget.value)} /></label>
                    <label class="field"><span>Text</span><input type="color" value={draft.text_color} onInput={(e) => set('text_color')(e.currentTarget.value)} /></label>
                    <Field label="Email width (px)" type="number" value={String(draft.content_width || '')} onValue={set('content_width')} />
                    <Select label="Heading" value={draft.header_align} onValue={set('header_align')} options={[['left', 'Left'], ['center', 'Centred']]} />
                  </div>
                  <TextArea label="Footer" rows={3} value={draft.footer_text} onValue={set('footer_text')} hint="Web addresses become links." />
                </>
              )}
            </div>
            <div class="email-edit__side">
              <p class="muted small">Subject: {draft.subject.replace(/\{(\w+)\}/g, (m, k: string) => SAMPLE[k] ?? m)}</p>
              {/* Drawn once the header is known: a frame redrawn while it's still loading can miss the change. */}
              {look.state !== 'loading' && (
                <iframe class="email-preview" title="Email preview" sandbox=""
                        srcdoc={render(draft, SAMPLE, look.state === 'ready' ? look.data.header : null)} />
              )}
            </div>
          </div>
        )}</Loading>
      </div>
      <div class="ui-modal__foot">
        <Button variant="primary" busy={busy} disabled={!draft} onClick={save}>Save</Button>
        <Button busy={busy} disabled={!draft} onClick={reset}>Reset</Button>
        <Button onClick={onClose}>Close</Button>
      </div>
    </Modal>
  );
}
