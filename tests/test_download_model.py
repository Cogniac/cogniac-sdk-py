"""
download_model() sends the package filename as a query parameter (no creds).

The API answers 400 {"ccp_filename": ["Missing data for required field."]} when
the filename is sent in the body of GET /1/applications/{id}/ccppkg, and 200 with
the package bytes when it is sent as ?ccp_filename=... (Cogniac/cogniac-sdk-py#213).

These tests drive the real CogniacConnection / AsyncCogniacConnection request
code over an httpx.MockTransport, so they check what actually goes on the wire.
The package is streamed to disk, so the test also checks that the file holds every
byte and that no temporary .part file is left behind.
"""

import httpx
import pytest

import cogniac
from cogniac.async_connection import AsyncCogniacConnection
from cogniac.cogniac import CogniacConnection

APP_ID = 'app-placeholder'
ACTIVE_MODEL = 'active-model-placeholder.tgz'
# larger than one 1 MiB chunk, so the download arrives in several pieces
PACKAGE = bytes(range(256)) * (5 * 1024 * 16)


def _handler(requests_seen, ccppkg_status=200):
    def handle(request):
        requests_seen.append(request)
        path = request.url.path
        if path == '/1/applications/%s/ccp' % APP_ID:
            return httpx.Response(200, json={
                'best_model_ccp_url': 'https://example.invalid/models/%s' % ACTIVE_MODEL})
        if path == '/1/applications/%s/ccppkg' % APP_ID:
            # behave like the API: only the query string is read
            if 'ccp_filename' not in request.url.params:
                return httpx.Response(400, json={
                    'ccp_filename': ['Missing data for required field.']})
            if ccppkg_status != 200:
                return httpx.Response(ccppkg_status, json={'message': 'not found'})
            return httpx.Response(200, content=PACKAGE,
                                  headers={'Content-Type': 'binary/octet-stream'})
        return httpx.Response(404)
    return handle


def _sync_app(requests_seen, **kw):
    conn = object.__new__(CogniacConnection)
    conn.session = httpx.Client(transport=httpx.MockTransport(_handler(requests_seen, **kw)))
    conn.url_prefix = 'https://example.invalid'
    conn.timeout = 60
    return cogniac.CogniacApplication(conn, {'application_id': APP_ID})


def _async_app(requests_seen, **kw):
    conn = object.__new__(AsyncCogniacConnection)
    conn.session = httpx.AsyncClient(transport=httpx.MockTransport(_handler(requests_seen, **kw)))
    conn.url_prefix = 'https://example.invalid'
    conn.timeout = 60
    return cogniac.AsyncCogniacApplication(conn, {'application_id': APP_ID})


def _assert_ccppkg_request(request, filename):
    assert request.method == 'GET'
    assert request.url.path == '/1/applications/%s/ccppkg' % APP_ID
    assert request.url.params['ccp_filename'] == filename
    assert request.content == b''  # nothing in the body


# -- sync --------------------------------------------------------------------

def test_sync_download_active_model(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    seen = []
    filename = _sync_app(seen).download_model()

    assert filename == ACTIVE_MODEL
    _assert_ccppkg_request(seen[-1], ACTIVE_MODEL)
    assert (tmp_path / filename).read_bytes() == PACKAGE
    assert not (tmp_path / (filename + '.part')).exists()


def test_sync_download_named_model(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    seen = []
    filename = _sync_app(seen).download_model(model_id='models/other-model-placeholder.tgz')

    assert filename == 'other-model-placeholder.tgz'
    assert len(seen) == 1  # no lookup of the active model
    _assert_ccppkg_request(seen[0], 'other-model-placeholder.tgz')
    assert (tmp_path / filename).read_bytes() == PACKAGE


def test_sync_download_error_leaves_no_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(cogniac.ClientError) as exc:
        _sync_app([], ccppkg_status=404).download_model(model_id='missing.tgz')
    assert exc.value.status_code == 404
    assert list(tmp_path.iterdir()) == []


# -- async -------------------------------------------------------------------

@pytest.mark.asyncio
async def test_async_download_active_model(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    seen = []
    filename = await _async_app(seen).download_model()

    assert filename == ACTIVE_MODEL
    _assert_ccppkg_request(seen[-1], ACTIVE_MODEL)
    assert (tmp_path / filename).read_bytes() == PACKAGE
    assert not (tmp_path / (filename + '.part')).exists()


@pytest.mark.asyncio
async def test_async_download_named_model(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    seen = []
    filename = await _async_app(seen).download_model(model_id='other-model-placeholder.tgz')

    assert filename == 'other-model-placeholder.tgz'
    assert len(seen) == 1
    _assert_ccppkg_request(seen[0], 'other-model-placeholder.tgz')
    assert (tmp_path / filename).read_bytes() == PACKAGE


@pytest.mark.asyncio
async def test_async_download_error_leaves_no_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(cogniac.ClientError) as exc:
        await _async_app([], ccppkg_status=404).download_model(model_id='missing.tgz')
    assert exc.value.status_code == 404
    assert list(tmp_path.iterdir()) == []


# -- streamed requests re-authenticate once on an expired token --------------

def test_sync_stream_reauthenticates_on_401():
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(401 if len(calls) == 1 else 200, content=b'ok')

    conn = object.__new__(CogniacConnection)
    conn.session = httpx.Client(transport=httpx.MockTransport(handle))
    conn.url_prefix = 'https://example.invalid'
    conn.timeout = 60
    reauths = []
    conn._CogniacConnection__authenticate = lambda: reauths.append(1)

    with conn._stream('GET', '/1/thing') as resp:
        assert resp.read() == b'ok'
    assert len(calls) == 2 and reauths == [1]


@pytest.mark.asyncio
async def test_async_stream_reauthenticates_on_401():
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(401 if len(calls) == 1 else 200, content=b'ok')

    conn = object.__new__(AsyncCogniacConnection)
    conn.session = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    conn.url_prefix = 'https://example.invalid'
    conn.timeout = 60
    reauths = []

    async def fake_auth():
        reauths.append(1)
    conn._AsyncCogniacConnection__authenticate = fake_auth

    async with conn._stream('GET', '/1/thing') as resp:
        assert await resp.aread() == b'ok'
    assert len(calls) == 2 and reauths == [1]
