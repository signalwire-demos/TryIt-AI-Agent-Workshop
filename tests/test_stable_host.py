"""Truth table for Settings.stable_public_host: provisioning must stay off
on ephemeral hosts, since the webhook URL it writes dies with the tunnel."""
from config import Settings


def _settings(app_url):
    s = Settings.from_env()
    s.app_url = app_url
    return s


def test_unset_app_url_is_unstable():
    assert _settings("").stable_public_host is False


def test_trycloudflare_is_unstable():
    assert _settings("https://random-words.trycloudflare.com").stable_public_host is False


def test_ngrok_io_is_unstable():
    assert _settings("https://abcd1234.ngrok.io").stable_public_host is False


def test_ngrok_free_app_is_unstable():
    assert _settings("https://abcd1234.ngrok-free.app").stable_public_host is False


def test_localtunnel_is_unstable():
    assert _settings("https://my-app.loca.lt").stable_public_host is False


def test_localhost_is_unstable():
    assert _settings("http://localhost:5000").stable_public_host is False


def test_loopback_ip_is_unstable():
    assert _settings("http://127.0.0.1:5000").stable_public_host is False


def test_ip_literal_is_unstable():
    assert _settings("http://203.0.113.5:5000").stable_public_host is False


def test_real_domain_is_stable():
    assert _settings("https://showcase.example.com").stable_public_host is True


def test_real_domain_with_port_is_stable():
    assert _settings("https://showcase.example.com:8443").stable_public_host is True
