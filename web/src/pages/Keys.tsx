/** Every API key (one per account), with its status and rate limits. */

import { useState } from 'preact/hooks';
import { api, type KeyRecord } from '../api';
import { Link } from '../router';
import { usePref, isBoolean } from '../prefs';
import { Modal } from '../modal';
import { Button, Checkbox, EmptyState, Field, KeyStatus, Loading, Notice, PageHeader, count, useLoad, useSubmit } from '../ui';

export function Keys() {
  const [showDisabled, setShowDisabled] = usePref('keys_show_disabled', false, isBoolean);
  const [search, setSearch] = useState('');
  const [inviting, setInviting] = useState(false);
  const [invited, setInvited] = useState<{ id: number; email: string } | null>(null);
  const [keys, reload] = useLoad(() => api<{ keys: KeyRecord[] }>(`/admin/keys${showDisabled ? '?inactive=1' : ''}`), [showDisabled]);

  const limit = (n: number | null) => (n === null ? <span class="muted">default</span> : n.toLocaleString());

  return (
    <>
      <PageHeader title="Keys" intro="Each account has one API key. Open one to change its limits, output, access or status."
                  actions={<Button variant="primary" onClick={() => setInviting(true)}>New key</Button>} />
      {inviting && <NewKey onClose={() => setInviting(false)} onDone={(made) => {
        setInviting(false);
        setInvited(made);
        if (showDisabled) reload();
        else setShowDisabled(true);  // so the new one can be seen
      }} />}
      {invited && (
        <Notice tone="success">Invitation sent to {invited.email}. The account works once they've set it up.{' '}
          <Link href={`/keys/${invited.id}`}>Set its limits and access</Link></Notice>
      )}
      <div class="toolbar">
        <input class="search" type="search" placeholder="Search by name or email" value={search}
               onInput={(e) => setSearch(e.currentTarget.value)} aria-label="Search keys" />
        <Checkbox label="Show disabled and not set up" checked={showDisabled} onChecked={setShowDisabled} />
      </div>
      <Loading result={keys}>{() => {
        if (keys.state !== 'ready') return null;
        const term = search.trim().toLowerCase();
        const shown = keys.data.keys.filter((k) => !term || k.identifier.toLowerCase().includes(term) || k.name.toLowerCase().includes(term));
        if (!shown.length) return <EmptyState title={term ? 'No keys match' : 'No keys yet'}><p>Use New key to invite someone.</p></EmptyState>;
        return (
          <>
            <div class="table-scroll">
              <table class="table">
                <thead>
                  <tr><th>Email</th><th>Name</th><th>Prefix</th><th>Status</th><th>Per minute</th><th>Per hour</th><th>Per day</th></tr>
                </thead>
                <tbody>
                  {shown.map((k) => (
                    <tr key={k.id}>
                      <td>
                        <Link href={`/keys/${k.id}`} class="row-link">{k.identifier}</Link>
                        {Boolean(k.admin) && <span class="badge badge--admin" style="margin-left:8px">admin</span>}
                      </td>
                      <td>{k.name}</td>
                      <td class="mono">{k.key_prefix}</td>
                      <td><KeyStatus of={k} /></td>
                      <td>{limit(k.rate_per_minute)}</td>
                      <td>{limit(k.rate_per_hour)}</td>
                      <td>{limit(k.rate_per_day)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p class="muted small">{count(shown.length, 'key')}</p>
          </>
        );
      }}</Loading>
    </>
  );
}

/** Invites someone. They do the rest themselves, the same as anyone who registers. */
function NewKey({ onDone, onClose }: { onDone: (made: { id: number; email: string }) => void; onClose: () => void }) {
  const [name, setName] = useState('');
  const [email, setEmail] = useState('');
  const { busy, error, onSubmit } = useSubmit(async () => {
    onDone(await api<{ id: number; email: string }>('/admin/keys', 'POST', { name, email }));
  });
  return (
    <Modal title="New key" onClose={onClose}
           intro="We'll email them an invitation. They confirm their address, choose a password and are sent their API key.">
      <form class="ui-modal__form" onSubmit={onSubmit}>
        <div class="ui-modal__body form">
          {error && <Notice tone="error">{error}</Notice>}
          <Field label="Name" value={name} onValue={setName} id="new-key-name" autoComplete="off" required />
          <Field label="Email" type="email" value={email} onValue={setEmail} id="new-key-email" autoComplete="off" required
                 hint="The invitation lasts 7 days. You can send it again from their key's page." />
        </div>
        <div class="ui-modal__foot">
          <Button type="submit" variant="primary" busy={busy}>Send invitation</Button>
          <Button onClick={onClose}>Cancel</Button>
        </div>
      </form>
    </Modal>
  );
}
