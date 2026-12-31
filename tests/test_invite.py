"""An administrator inviting someone: New key, on the Keys page."""
import pytest

import email_service
import routes
from config import Config
from test_web import post, signed_in


@pytest.fixture
def mail(client, monkeypatch):
    """Email set up, with everything sent kept: (kind, to, token or key)."""
    sent = []
    S = email_service.EmailService
    real = S.__init__

    def init(self):
        real(self)
        self.enabled = True
    monkeypatch.setattr(S, '__init__', init)
    monkeypatch.setattr(S, 'send_invitation', lambda self, to, name, token, **kw: sent.append(('invite', to, token)) or True)
    monkeypatch.setattr(S, 'send_set_password', lambda self, to, name, token, **kw: sent.append(('set', to, token)) or True)
    monkeypatch.setattr(S, 'send_user_key_activated', lambda self, to, name, key, **kw: sent.append(('key', to, key)) or True)
    return sent


def invite(client, csrf, email, name='Sam'):
    return post(client, '/api/v1/admin/keys', {'name': name, 'email': email}, **{'X-CSRF-Token': csrf})


def listed(client, email):
    keys = client.get('/api/v1/admin/keys?inactive=1').get_json()['keys']
    return next((k for k in keys if k['identifier'] == email), None)


def test_an_invited_person_does_every_step_even_with_sign_ups_closed(client, mail, monkeypatch):
    monkeypatch.setattr(Config, 'REGISTRATION', 'closed')
    csrf = signed_in(client)
    r = invite(client, csrf, 'Sam.Invited@Example.com')
    assert r.status_code == 201, r.get_json()
    email = 'sam.invited@example.com'
    k = listed(client, email)
    assert not k['active'] and k['has_password'] is False and not k['admin']
    assert 'api_key' not in r.get_json(), 'nobody but them sees the key'

    kind, to, token = mail.pop()
    assert (kind, to) == ('invite', email)
    assert client.get(f'/api/v1/register/verify?t={token}').status_code == 200
    kind, to, token = mail.pop()
    assert kind == 'set'
    assert post(client, '/api/v1/password/set', {'token': token, 'new_password': 'a long password'}).status_code == 200
    kind, to, key = mail.pop()
    assert kind == 'key'
    assert client.get('/api/v1/me', headers={'X-API-Key': key}).get_json()['identifier'] == email
    k = listed(client, email)
    assert k['active'] and k['has_password'] is True

    # Already set up: no second invitation, by either route.
    assert invite(client, csrf, email).status_code == 409
    assert post(client, f"/api/v1/admin/keys/{k['id']}/invite", **{'X-CSRF-Token': csrf}).status_code == 409
    assert client.get('/api/v1/admin/audit').get_json()['data'][0]['action'] == 'invite'


def test_sending_it_again_replaces_the_link_and_deleting_withdraws_it(client, mail):
    csrf = signed_in(client)
    key_id = invite(client, csrf, 'again@example.com').get_json()['id']
    first = mail[-1][2]
    assert invite(client, csrf, 'again@example.com').status_code == 409
    assert post(client, f'/api/v1/admin/keys/{key_id}/invite', **{'X-CSRF-Token': csrf}).status_code == 200
    second = mail[-1][2]
    assert client.get(f'/api/v1/register/verify?t={first}').status_code == 400
    assert routes.db_manager.get_email_verification(second)
    assert client.delete(f'/api/v1/admin/keys/{key_id}', headers={'X-CSRF-Token': csrf}).status_code == 200
    assert client.get(f'/api/v1/register/verify?t={second}').status_code == 400


def test_nothing_is_made_when_the_email_cannot_go(client, mail, monkeypatch):
    csrf = signed_in(client)
    monkeypatch.setattr(email_service.EmailService, 'send_invitation', lambda self, *a, **kw: False)
    assert invite(client, csrf, 'bounce@example.com').status_code == 502
    assert listed(client, 'bounce@example.com') is None
    monkeypatch.undo()  # email not set up at all
    r = invite(client, csrf, 'bounce@example.com')
    assert r.status_code == 409 and 'Email page' in r.get_json()['error']
    assert listed(client, 'bounce@example.com') is None


def test_only_administrators_and_only_real_addresses(client, mail):
    csrf = signed_in(client)
    assert invite(client, csrf, 'not an address').status_code == 400
    assert invite(client, csrf, 'x@example.com', name='  ').status_code == 400
    post(client, '/api/v1/auth/logout')
    assert post(client, '/api/v1/admin/keys', {'name': 'X', 'email': 'x@example.com'}).status_code == 401


def test_the_invitation_looks_like_the_other_emails_until_it_is_changed(client, monkeypatch):
    csrf = signed_in(client)
    name = 'registration-verification'
    # An earlier test may have given every email its own look
    post(client, '/api/v1/admin/email-templates/invitation/reset', **{'X-CSRF-Token': csrf})
    r = post(client, f'/api/v1/admin/email-templates/{name}', {'bg_color': '#1f2e4a', 'footer_text': 'Us'}, **{'X-CSRF-Token': csrf})
    assert r.status_code == 200, r.get_json()
    try:
        t = client.get('/api/v1/admin/email-templates/invitation').get_json()
        assert (t['bg_color'], t['footer_text']) == ('#1f2e4a', 'Us') and '{invite_url}' in t['body_text']
        out = {}
        monkeypatch.setattr(email_service.EmailService, '_send', lambda self, to, s, text, html: out.update(text=text, html=html) or True)
        email_service.EmailService().send_invitation('a@example.com', 'A <b>', 'TOKEN', template=t)
        assert '/verify' in out['text'] and 't=TOKEN' in out['html'] and '<b>' not in out['html']
    finally:
        post(client, f'/api/v1/admin/email-templates/{name}/reset', **{'X-CSRF-Token': csrf})
