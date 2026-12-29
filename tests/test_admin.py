"""Administration through the web app's session."""
import json
import os
import subprocess
import sys

import pytest

from test_web import H, post, signed_in


def test_admin_can_manage_a_registered_key(client):
    csrf = signed_in(client)
    C = {'X-CSRF-Token': csrf}
    r = post(client, '/api/v1/register', {'name': 'Pat', 'email': 'pat@example.com'})
    assert r.status_code in (200, 201)
    keys = client.get('/api/v1/admin/keys?inactive=1').get_json()['keys']
    pat = next(k for k in keys if k['identifier'] == 'pat@example.com')
    assert 'key_enc' not in pat

    r = post(client, f"/api/v1/admin/keys/{pat['id']}/limits",
             {'rate_per_minute': 5, 'rate_per_hour': None, 'rate_per_day': 100}, **C)
    assert r.status_code == 200
    detail = client.get(f"/api/v1/admin/keys/{pat['id']}").get_json()
    assert detail['rate_per_minute'] == 5 and detail['rate_per_hour'] is None

    assert post(client, f"/api/v1/admin/keys/{pat['id']}/enable", **C).status_code == 200
    assert post(client, f"/api/v1/admin/keys/{pat['id']}/disable", **C).status_code == 200


def test_admin_cannot_lock_themselves_out(client):
    csrf = signed_in(client)
    me = client.get('/api/v1/me').get_json()
    C = {'X-CSRF-Token': csrf}
    assert post(client, f"/api/v1/admin/keys/{me['id']}/disable", **C).status_code == 400
    r = client.delete(f"/api/v1/admin/keys/{me['id']}", headers=C)
    assert r.status_code == 400


def test_registration_can_be_closed(client, monkeypatch):
    from config import Config
    monkeypatch.setattr(Config, 'REGISTRATION', 'closed')
    r = post(client, '/api/v1/register', {'name': 'Sam', 'email': 'sam@example.com'})
    assert r.status_code == 403


def test_health_says_only_that_the_server_is_online(client):
    for path in ('/health', '/api/v1/health'):
        r = client.get(path)
        assert r.status_code == 200 and r.get_json() == {'status': 'healthy'}
    assert client.get('/api/v1/features').status_code == 401
    signed_in(client)
    f = client.get('/api/v1/features').get_json()
    assert f['version'] and f['registration']['open'] and 'registered_users' not in f


@pytest.mark.parametrize('value, mode', [('true', 'open'), ('Yes', 'open'), ('apps', 'apps'), (' Apps ', 'apps'),
                                         ('false', 'closed'), ('app', 'closed'), ('', 'closed')])
def test_who_can_register_is_read_from_the_settings(value, mode):
    env = {**os.environ, 'ALLOW_REGISTRATION': value}
    done = subprocess.run([sys.executable, '-c', 'from config import Config; print(Config.REGISTRATION)'],
                          cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))), env=env,
                          capture_output=True, text=True)
    assert done.stdout.split()[-1:] == [mode], done.stdout + done.stderr


def test_settings_and_tools_are_admin_only(client):
    csrf = signed_in(client)
    s = client.get('/api/v1/admin/settings').get_json()
    assert s['version'] and 'database' in s
    assert client.get('/api/v1/admin/federation-test/services').get_json()['services'] == []
    t = client.get('/api/v1/admin/email-templates/2fa-code').get_json()
    assert '{code}' in t['body_text']
    post(client, '/api/v1/auth/logout')
    assert client.get('/api/v1/admin/settings').status_code == 401
    assert client.get('/api/v1/admin/email-templates/2fa-code').status_code == 401


def _png(width=300, height=80):
    import struct, zlib
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    rows = (b'\0' + b'\x30\x60\x90' * width) * height
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b''))


def test_the_look_of_every_email_changes_at_once(client):
    csrf = signed_in(client)
    C = {'X-CSRF-Token': csrf}
    url = '/api/v1/admin/email-look'
    original = {'bg_color': '#f4f4f4', 'panel_color': '#ffffff', 'text_color': '#1a1a1a',
                'content_width': 600, 'header_align': 'left', 'footer_text': 'ephemeralREST', 'header': None, 'same': True}
    assert client.get(url).get_json() == original
    post(client, '/api/v1/admin/email-templates/2fa-code',
         {'subject': 'My code', 'panel_color': '#abcdef'}, **C)
    assert client.get(url).get_json()['same'] is False

    look = {'bg_color': '#101010', 'panel_color': '#202020', 'text_color': '#f0f0f0',
            'content_width': 640, 'header_align': 'center', 'footer_text': 'My Site\nhttps://example.com'}
    assert post(client, url, look, **C).status_code == 200
    assert client.get(url).get_json() == {**look, 'header': None, 'same': True}
    from routes import _TEMPLATE_CONTENT_DEFAULTS
    for name, default in _TEMPLATE_CONTENT_DEFAULTS.items():
        t = client.get(f'/api/v1/admin/email-templates/{name}').get_json()
        assert {k: t[k] for k in look} == look
        assert t['body_text'] == default['body_text']
        assert t['subject'] == ('My code' if name == '2fa-code' else default['subject'])

    # One colour alone leaves the rest; anything that isn't a colour or text is refused
    assert post(client, url, {'text_color': '#ffffff'}, **C).get_json()['bg_color'] == '#101010'
    for bad in ({}, [], {'bg_color': 'red'}, {'bg_color': '#fff;"><script>'}, {'text_color': None},
                {'content_width': 100}, {'content_width': '600'}, {'content_width': True}, {'header_align': 'right'},
                {'footer_text': 5}, {'footer_text': 'x' * 2001}):
        assert post(client, url, bad, **C).status_code == 400
    assert post(client, url, {k: original[k] for k in look}, **C).status_code == 200
    post(client, '/api/v1/auth/logout')
    assert client.get(url).status_code == 401


def test_your_own_look(client):
    csrf = signed_in(client)
    C = {'X-CSRF-Token': csrf}
    url = '/api/v1/me/look'
    mine = {'mode': 'dark', 'light': 'linen', 'dark': 'charcoal', 'accent': 'f58220', 'buttons': 'right'}
    assert client.get(url).get_json() == {'look': None}
    assert client.patch(url, json={'mode': 'light'}, headers=C).get_json() == {'look': None}  # nothing of theirs to change
    assert client.put(url, json=mine, headers=C).get_json() == {'look': mine}
    assert client.patch(url, json={'mode': 'light'}, headers=C).get_json()['look'] == {**mine, 'mode': 'light'}
    for bad in (None, [], {}, {'mode': 'dark'}, {**mine, 'extra': 1}, {**mine, 'light': 'navy'}, {**mine, 'buttons': []},
                {**mine, 'accent': 'F58220'}, {**mine, 'accent': 'red;}'}, {**mine, 'accent': 5}):
        assert client.put(url, json=bad, headers=C).status_code == 400, bad
    assert client.put(url, json=mine).status_code == 403  # another site can't change it
    assert client.get(url).get_json()['look']['buttons'] == 'right'
    assert client.delete(url, headers=C).get_json() == {'look': None}
    post(client, '/api/v1/auth/logout')
    assert client.get(url).status_code == 401


def test_header_image(client):
    import base64
    csrf = signed_in(client)
    C = {'X-CSRF-Token': csrf}
    url = '/api/v1/admin/email-look'
    image = base64.b64encode(_png()).decode()
    assert post(client, url, {'header': {'width': 200}}, **C).status_code == 400  # nothing to resize yet

    r = post(client, url, {'header': {'image': 'data:image/svg+xml;base64,' + image}}, **C)  # it goes by the content
    assert r.status_code == 200
    assert r.get_json()['header'] == {'image': 'data:image/png;base64,' + image,
                                      'image_width': 300, 'image_height': 80, 'width': 300}
    assert post(client, url, {'header': {'width': 150}}, **C).get_json()['header']['width'] == 150
    assert post(client, url, {'text_color': '#1a1a1a'}, **C).get_json()['header']['width'] == 150

    # A bad image changes nothing, not even what came with it
    b64 = lambda raw: base64.b64encode(raw).decode()
    for bad in ('not base64!', b64(b'<svg xmlns="http://www.w3.org/2000/svg"/>'), b64(b'\xff\xd8\xff\xe0'),
                b64(b'RIFF\0\0\0\0WEBPVP8 '), b64(_png() + b'\0' * 1024 * 1024), 5):
        r = post(client, url, {'bg_color': '#000000', 'header': {'image': bad}}, **C)
        assert r.status_code == 400, bad
    for width in (5, 5000, '200', 1.5, True):
        assert post(client, url, {'header': {'width': width}}, **C).status_code == 400
    now = client.get(url).get_json()
    assert now['bg_color'] == '#f4f4f4' and now['header']['width'] == 150

    # The audit log says what changed, without the image in it
    actions = client.get('/api/v1/admin/audit').get_json()
    assert image[:100] not in json.dumps(actions)

    assert post(client, url, {'header': None}, **C).get_json()['header'] is None


def test_a_banner_touches_the_top_and_both_sides():
    from email_service import EmailService
    service = EmailService.__new__(EmailService)
    def html(width, content_width=620):
        service.header = {'width': width}
        return service._render_template_html({'body_text': 'Hi', 'content_width': content_width})
    for width in (600, 620, 1200):  # nearly as wide as the email is wide enough
        banner = html(width)
        assert 'padding:0 0 32px;' in banner and 'padding:32px 16px' not in banner
        assert 'width="620" style="display:block;width:100%;' in banner
    logo = html(150)
    assert 'padding:32px 16px;' in logo and 'width="150"' in logo and 'padding:28px 32px 0;' in logo
    service.header = {}
    assert 'padding:32px 16px;' in service._render_template_html({'body_text': 'Hi'})


def test_emails_carry_the_header_image(app, client, monkeypatch):
    import base64, email
    import email_service
    C = {'X-CSRF-Token': signed_in(client)}
    url = '/api/v1/admin/email-look'
    post(client, url, {'header': {'image': base64.b64encode(_png(600, 90)).decode()}, 'footer_text': 'One\nhttps://example.com'}, **C)
    sent = []

    class Server:
        def __init__(self, *a): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def starttls(self): pass
        def login(self, *a): pass
        def sendmail(self, sender, to, text): sent.append(email.message_from_string(text))
    monkeypatch.setattr(email_service.smtplib, 'SMTP', Server)
    monkeypatch.setattr(email_service, '_load_config', lambda: {
        'host': 'h', 'port': '587', 'user': 'u@example.com', 'password': 'p', 'from_addr': '', 'use_tls': 'true',
        'use_ssl': 'false', 'admin_email': '', 'base_url': 'https://x.example', 'portal_url': ''})
    from routes import _resolve_template
    with app.app_context():
        template = _resolve_template('2fa-code')
        assert email_service.EmailService().send_2fa_code('a@example.com', 'Al <b>', '123456', template=template)
        post(client, url, {'header': None, 'footer_text': 'ephemeralREST'}, **C)
        assert email_service.EmailService().send_2fa_code('a@example.com', 'Al', '123456', template=template)

    with_image, without = sent
    assert with_image.get_content_type() == 'multipart/alternative'
    text, related = with_image.get_payload()
    assert text.get_content_type() == 'text/plain' and related.get_content_type() == 'multipart/related'
    html, image = related.get_payload()
    body = html.get_payload(decode=True).decode()
    assert 'src="cid:header@ephemeralrest"' in body and image['Content-ID'] == '<header@ephemeralrest>'
    assert image.get_content_type() == 'image/png' and image.get_payload(decode=True) == _png(600, 90)
    assert 'One<br><a href="https://example.com"' in body
    assert 'Al &lt;b&gt;' in body and 'Al <b>' in text.get_payload(decode=True).decode()  # a name is never HTML
    assert [p.get_content_type() for p in without.get_payload()] == ['text/plain', 'text/html']


def test_links_in_emails_can_be_read_on_a_dark_panel():
    from email_service import EmailService
    render = EmailService._render_template_html
    service = EmailService.__new__(EmailService)
    template = {'body_text': 'https://example.com/x', 'panel_color': '#202020'}
    assert '#8ab8e6' in render(service, template) and '#2E75B6' not in render(service, template)
    assert '#2E75B6' in render(service, {**template, 'panel_color': '#ffffff'})


def test_federation_test_sends_with_your_key(client, monkeypatch):
    csrf = signed_in(client)
    C = {'X-CSRF-Token': csrf}
    r = post(client, '/api/v1/admin/federated-services',
             {'slug': 'demo', 'display_name': 'Demo', 'base_url': 'https://demo.invalid'}, **C)
    assert r.status_code == 201
    seen = {}

    class Fake:
        status_code = 200
        text = '{"ok": true}'
        url = 'https://demo.invalid/ping'
        headers = {'Content-Type': 'application/json'}

    def fake_request(method, url, **kw):
        seen.update(method=method, url=url, key=kw['headers']['X-API-Key'])
        return Fake()

    import admin_tools
    monkeypatch.setattr(admin_tools.requests, 'request', fake_request)
    r = post(client, '/api/v1/admin/federation-test/send', {'service': 'demo', 'method': 'GET', 'path': '/ping'}, **C)
    assert r.status_code == 200 and r.get_json()['status'] == 200
    assert seen['url'] == 'https://demo.invalid/ping' and len(seen['key']) > 20
    assert post(client, '/api/v1/admin/federation-test/send', {'service': 'demo', 'path': 'http://x'}, **C).status_code == 400
