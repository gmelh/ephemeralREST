/** The wording and look of each email the server sends, with a live preview. */

import { useEffect, useState } from 'preact/hooks';
import { api, type EmailColors, type EmailTemplate } from '../api';
import { Link } from '../router';
import { Button, Field, Loading, Notice, PageHeader, Select, TextArea, describe, useLoad } from '../ui';

interface TemplateInfo { label: string; description: string; vars: Record<string, string> }

export const TEMPLATES: Record<string, TemplateInfo> = {
  'test': { label: 'Test email', description: 'Sent from the Email page to check the mail settings.', vars: {} },
  'registration-verification': { label: 'Verify email address', description: 'Sent when someone registers, with a link to confirm their address.',
    vars: { name: 'Their name', verify_url: 'The verification link (lasts 24 hours)' } },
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
  name: 'Alex Example', verify_url: 'https://example.com/verify?t=…', set_password_url: 'https://example.com/set-password?t=…',
  api_key: 'k7Hq…example…P2', code: '482913', expiry_minutes: '10', identifier: 'alex@example.com', date: '3 March 2027',
};

const APPEARANCE = ['bg_color', 'panel_color', 'text_color', 'content_width', 'header_align'] as const;

export function EmailTemplates() {
  return (
    <>
      <p class="crumbs"><Link href="/email">Email</Link></p>
      <PageHeader title="Email templates" intro="What each email says and how it looks." />
      <EveryEmailColors />
      <table class="table">
        <tbody>
          {Object.entries(TEMPLATES).map(([name, info]) => (
            <tr key={name}>
              <td><Link href={`/email/templates/${name}`} class="row-link">{info.label}</Link></td>
              <td class="muted">{info.description}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}

/** The colours of every email, changed together. */
const ORIGINAL = { bg_color: '#f4f4f4', panel_color: '#ffffff', text_color: '#1a1a1a' };

function EveryEmailColors() {
  const [loaded, reload] = useLoad(() => api<EmailColors>('/admin/email-colors'), []);
  const [draft, setDraft] = useState<typeof ORIGINAL | null>(null);
  const [message, setMessage] = useState<{ tone: 'success' | 'error'; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (loaded.state !== 'ready') return;
    const { bg_color, panel_color, text_color } = loaded.data;
    setDraft({ bg_color, panel_color, text_color });
  }, [loaded]);

  const save = async (colors: typeof ORIGINAL, done: string) => {
    setBusy(true);
    setMessage(null);
    try {
      await api('/admin/email-colors', 'POST', colors);
      setMessage({ tone: 'success', text: done });
      reload();
    } catch (e) {
      setMessage({ tone: 'error', text: describe(e) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div class="email-colors">
      {message && <Notice tone={message.tone}>{message.text}</Notice>}
      <Loading result={loaded}>{() => draft && loaded.state === 'ready' && (
        <div class="columns">
          <div class="card form-card">
            <h2>Colours for every email</h2>
            <p class="muted small">
              {loaded.data.same ? 'Changes all the emails below at once. Their wording stays as it is.'
                : 'Some emails have colours of their own. Saving here replaces those too. Their wording stays as it is.'}
            </p>
            <div class="swatch-row">
              {([['bg_color', 'Background'], ['panel_color', 'Panel'], ['text_color', 'Text']] as const).map(([key, label]) => (
                <label class="field" key={key}><span>{label}</span>
                  <input type="color" value={draft[key]} onInput={(e) => setDraft({ ...draft, [key]: e.currentTarget.value })} /></label>
              ))}
            </div>
            <div class="actions">
              <Button variant="primary" busy={busy} onClick={() => void save(draft, 'Saved. Every email now uses these colours.')}>
                Save for every email</Button>
              <Button busy={busy} onClick={() => {
                if (confirm('Go back to the original colours for every email?')) void save(ORIGINAL, 'Every email is back to the original colours.');
              }}>Original colours</Button>
            </div>
          </div>
          <div class="card">
            <h2 class="card__title">Preview</h2>
            <iframe class="email-preview email-preview--short" title="Preview of the colours" sandbox="" srcdoc={render({
              ...draft, name: '', subject: '', content_width: 600, header_align: 'left', header_text: 'Verify Your Email',
              body_text: 'Hi {name},\n\nClick the link below to verify your email address:\n\n{verify_url}', footer_text: 'ephemeralREST',
            }, SAMPLE)} />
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

/** Same layout as email_service.py's _render_template_html, for the preview. */
function render(t: EmailTemplate, vars: Record<string, string>): string {
  const fill = (s: string) => s.replace(/\{(\w+)\}/g, (m, k: string) => (k in vars ? vars[k]! : m));
  const esc = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;');
  const link = (s: string) => s.replace(/(https?:\/\/[^\s<>"']+)/g, `<a href="$1" style="color:${panelShades(t.panel_color).link};word-break:break-all;">$1</a>`);
  const body = fill(t.body_text).split('\n')
    .map((line) => (line.trim() ? `<p style="margin:0 0 12px;">${link(esc(line))}</p>` : '<br>')).join('');
  const w = Number(t.content_width) || 600;
  const shades = panelShades(t.panel_color);
  return `<!DOCTYPE html><html><head><meta charset="UTF-8"></head>
<body style="margin:0;padding:0;background:${t.bg_color};font-family:Arial,sans-serif;">
<table width="100%" cellpadding="0" cellspacing="0" style="background:${t.bg_color};padding:32px 16px;"><tr><td align="center">
<table width="100%" cellpadding="0" cellspacing="0" style="max-width:${w}px;background:${t.panel_color};border-radius:6px;overflow:hidden;">
<tr><td style="padding:28px 32px 20px;border-bottom:1px solid ${shades.line};text-align:${t.header_align};"><span style="font-size:18px;font-weight:600;color:${t.text_color};">${esc(fill(t.header_text))}</span></td></tr>
<tr><td style="padding:28px 32px;color:${t.text_color};font-size:14px;line-height:1.6;">${body}</td></tr>
<tr><td style="padding:16px 32px;background:${t.panel_color};color:${shades.muted};font-size:12px;border-top:1px solid ${shades.line};">${esc(fill(t.footer_text))}</td></tr>
</table></td></tr></table></body></html>`;
}

export function EmailTemplateEditor({ name }: { name: string }) {
  const info = TEMPLATES[name];
  const [loaded, reload] = useLoad(() => api<EmailTemplate>(`/admin/email-templates/${name}`), [name]);
  const [draft, setDraft] = useState<EmailTemplate | null>(null);
  const [message, setMessage] = useState<{ tone: 'success' | 'error'; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (loaded.state === 'ready') setDraft({ ...loaded.data });
  }, [loaded]);

  if (!info) return <Notice tone="error">There's no email template called "{name}".</Notice>;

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

  const appearance = (t: EmailTemplate) => Object.fromEntries(APPEARANCE.map((k) => [k, t[k]]));

  return (
    <>
      <p class="crumbs"><Link href="/email">Email</Link> / <Link href="/email/templates">Templates</Link></p>
      <PageHeader title={info.label} intro={info.description} />
      {message && <Notice tone={message.tone}>{message.text}</Notice>}
      <Loading result={loaded}>{() => {
        if (!draft) return null;
        const set = (key: keyof EmailTemplate) => (value: string) => setDraft({ ...draft, [key]: key === 'content_width' ? Number(value) : value });
        return (
          <div class="columns">
            <div class="card form-card">
              <Field label="Subject" value={draft.subject} onValue={set('subject')} />
              <Field label="Heading" value={draft.header_text} onValue={set('header_text')} />
              <TextArea label="Message" rows={10} value={draft.body_text} onValue={set('body_text')} />
              <Field label="Footer" value={draft.footer_text} onValue={set('footer_text')} />
              {Object.keys(info.vars).length > 0 && (
                <div class="muted small">
                  These are filled in when the email is sent:
                  <ul>
                    {Object.entries(info.vars).map(([k, v]) => <li key={k}><code>{`{${k}}`}</code> — {v}</li>)}
                  </ul>
                </div>
              )}
              <h3 class="card__title">Look</h3>
              <div class="swatch-row">
                <label class="field"><span>Background</span><input type="color" value={draft.bg_color} onInput={(e) => set('bg_color')(e.currentTarget.value)} /></label>
                <label class="field"><span>Panel</span><input type="color" value={draft.panel_color} onInput={(e) => set('panel_color')(e.currentTarget.value)} /></label>
                <label class="field"><span>Text</span><input type="color" value={draft.text_color} onInput={(e) => set('text_color')(e.currentTarget.value)} /></label>
                <Field label="Width (px)" type="number" value={String(draft.content_width)} onValue={set('content_width')} />
                <Select label="Heading" value={draft.header_align} onValue={set('header_align')} options={[['left', 'Left'], ['center', 'Centred']]} />
              </div>
              <div class="actions">
                <Button variant="primary" busy={busy} onClick={() => void run(async () => {
                  await api(`/admin/email-templates/${name}`, 'POST', draft);
                  return 'Template saved.';
                })}>Save</Button>
                <Button busy={busy} onClick={() => void run(async () => {
                  await api(`/admin/email-templates/${name}`, 'POST', draft);
                  for (const other of Object.keys(TEMPLATES)) {
                    if (other !== name) await api(`/admin/email-templates/${other}`, 'POST', appearance(draft));
                  }
                  return 'Saved, and every email now uses this look.';
                })}>Save and use this look for every email</Button>
                <Button busy={busy} onClick={() => {
                  if (confirm('Go back to the original wording and look for this email?')) {
                    void run(async () => {
                      await api(`/admin/email-templates/${name}/reset`, 'POST');
                      return 'Back to the original.';
                    });
                  }
                }}>Reset</Button>
              </div>
            </div>
            <div class="card">
              <h2 class="card__title">Preview</h2>
              <p class="muted small">Subject: {draft.subject.replace(/\{(\w+)\}/g, (m, k: string) => SAMPLE[k] ?? m)}</p>
              <iframe class="email-preview" title="Email preview" sandbox="" srcdoc={render(draft, SAMPLE)} />
            </div>
          </div>
        );
      }}</Loading>
    </>
  );
}
