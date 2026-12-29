"""The keys commands."""
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize('key_type', ['user', 'domain'])
def test_verify_a_key(app, capsys, monkeypatch, key_type):
    import key_manager
    import routes
    from config import Config
    from key_crypto import KeyCrypto
    crypto, key = KeyCrypto(Config.SECRET_KEY), KeyCrypto.generate_key()
    routes.db_manager.create_api_key(name='V', identifier=f'v-{key_type}.example.com', key_enc=crypto.encrypt(key),
                                     key_prefix=crypto.prefix(key), key_type=key_type, active=True)
    monkeypatch.setattr(key_manager, 'get_db', lambda: routes.db_manager)
    key_manager.cmd_verify(SimpleNamespace(key=key))
    out = capsys.readouterr().out
    assert 'VALID key' in out and 'INVALID' not in out
    assert key_type in out.split('Type:')[1].splitlines()[0]
    key_manager.cmd_verify(SimpleNamespace(key='nonsense'))
    assert 'INVALID' in capsys.readouterr().out
