"""The sample visualizer's own websocket carries the TLS client context.

It connects with websockets directly instead of through WsSubscriber
(TLS spec section 3), so it needs the same ssl= argument.
"""

import types

import pytest

from helao.core.tests.tls_fixtures import make_pki, tls_env
from helao.deploy.hte.servers.sample.bokeh import sample_vis
from helao.helpers.tls import client_context, reset_tls_cache

_TLS_VARS = ("HELAO_TLS_CA", "HELAO_TLS_CERT", "HELAO_TLS_KEY")


@pytest.fixture(autouse=True)
def _fresh_tls():
    reset_tls_cache()
    yield
    reset_tls_cache()


async def _connect_kwargs(monkeypatch, url) -> dict:
    seen: dict = {}

    def fake_connect(url, **kw):
        seen.update(kw)
        raise OSError("refused")

    monkeypatch.setattr(sample_vis.websockets, "connect", fake_connect)
    fake_self = types.SimpleNamespace(data_url=url, IOloop_data_run=False)
    await sample_vis.C_vis.IOloop_data(fake_self)
    return seen


@pytest.mark.asyncio
async def test_tls_on_passes_the_client_context(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    seen = await _connect_kwargs(monkeypatch, "wss://127.0.0.1:1/ws_data")
    assert seen["ssl"] is client_context()


@pytest.mark.asyncio
async def test_tls_off_passes_no_context(monkeypatch):
    for var in _TLS_VARS:
        monkeypatch.delenv(var, raising=False)
    reset_tls_cache()
    seen = await _connect_kwargs(monkeypatch, "ws://127.0.0.1:1/ws_data")
    assert "ssl" in seen and seen["ssl"] is None
