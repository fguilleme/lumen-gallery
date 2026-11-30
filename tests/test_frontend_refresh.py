from pathlib import Path

from fastapi.testclient import TestClient

from app import Settings, create_app


PROJECT = Path(__file__).resolve().parents[1]


def make_client(tmp_path: Path) -> TestClient:
    root = tmp_path / 'photos'
    root.mkdir()
    return TestClient(create_app(Settings(
        project_dir=PROJECT, photo_root=root, data_dir=tmp_path / 'data',
        upload_dir=tmp_path / 'uploads', access_password='test',
        session_secret='test-secret', auth_required=False,
    )))


def test_frontend_document_cannot_be_reused_from_http_cache(tmp_path: Path):
    with make_client(tmp_path) as client:
        initial = client.get('/')
        assert initial.status_code == 200
        directives = initial.headers.get('cache-control', '')
        assert 'no-store' in directives and 'no-cache' in directives
        # Query-busted document loads receive the same cache protection.
        refresh = client.get('/?_reload=acceptance')
        assert refresh.status_code == 200
        assert refresh.headers['cache-control'] == directives
        # Versioned images and static assets keep their independent cache policy.
        script = client.get('/static/app.js?v=refresh-acceptance')
        assert script.status_code == 200 and script.headers.get('etag')
