from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from typing import Any

from fastapi.testclient import TestClient
from PIL import Image

from app import Settings, _item, create_app
from gallery.db import Database


PROJECT = Path(__file__).resolve().parents[1]


def _settings(tmp_path: Path, *, auth_required: bool = False) -> Settings:
    root = tmp_path / "photos"
    root.mkdir(parents=True, exist_ok=True)
    return Settings(
        project_dir=PROJECT,
        photo_root=root,
        data_dir=tmp_path / "data",
        upload_dir=tmp_path / "uploads",
        access_password="secret",
        session_secret="session-secret",
        auth_required=auth_required,
    )


def _photo(root: Path, relative_path: str, *, date: str, size: int = 1234, mtime_ns: int = 5678) -> dict[str, Any]:
    return {
        "path": str((root / relative_path).resolve()),
        "root_path": str(root),
        "relative_path": relative_path,
        "name": Path(relative_path).name,
        "format": "JPEG",
        "date": date,
        "camera": "Camera",
        "lens": "Lens",
        "iso": 100,
        "aperture": 2.8,
        "shutter": "1/125",
        "focal": 35,
        "width": 80,
        "height": 40,
        "size": size,
        "mtime_ns": mtime_ns,
        "exif": {"MakerNote": "x" * 10000},
        "media_type": "photo",
        "duration": None,
        "rating": 1,
    }


def _insert(database: Database, root: Path, relative_path: str, *, date: str) -> int:
    return database.upsert_photo(_photo(root, relative_path, date=date))


def test_days_projection_excludes_exif_and_heavy_display_columns(tmp_path: Path):
    database = Database(tmp_path / "gallery.sqlite3")
    root = tmp_path / "photos"
    root.mkdir()
    database.upsert_photo(_photo(root, "one.jpg", date="2024-02-29T10:00:00"))

    rows, total = database.list_photos(projection="days")

    assert total == 1
    assert set(rows[0]) >= {"id", "date", "path", "size", "mtime_ns", "media_type"}
    assert "exif_json" not in rows[0]
    assert "camera" not in rows[0]
    assert "width" not in rows[0]


def test_photo_days_uses_sql_aggregate_without_hydrating_catalogue_rows(tmp_path: Path, monkeypatch):
    settings = _settings(tmp_path)
    client = TestClient(create_app(settings))
    database = client.app.state.lumen_database
    root = settings.photo_root
    _insert(database, root, "one.jpg", date="2024-02-29T10:00:00")
    _insert(database, root, "two.jpg", date="2024-02-29T11:00:00")

    def fail_list_photos(*args, **kwargs):
        raise AssertionError("photo-days should use SQL day aggregation")

    monkeypatch.setattr(database, "list_photos", fail_list_photos)

    response = client.get("/api/photo-days", params={"sort": "date_asc"})

    assert response.status_code == 200
    assert response.json() == {
        "days": [{"day": "2024-02-29", "count": 2}],
        "total": 2,
    }


def test_similarity_photo_days_use_narrow_rows_and_dedupe_members(tmp_path: Path, monkeypatch):
    settings = _settings(tmp_path)
    client = TestClient(create_app(settings))
    database = client.app.state.lumen_database
    root = settings.photo_root
    first = _insert(database, root, "one.jpg", date="2024-03-01T10:00:00")
    second = _insert(database, root, "two.jpg", date="2024-03-02T10:00:00")
    calls: list[dict[str, Any]] = []

    original_list = database.list_photos

    def record_list(*args, **kwargs):
        calls.append(dict(kwargs))
        rows, total = original_list(*args, **kwargs)
        assert all("exif_json" not in row for row in rows)
        return rows, total

    monkeypatch.setattr(database, "list_photos", record_list)

    def annotate(rows, mode, *, keep_singletons=False):
        assert mode == "near"
        assert keep_singletons is False
        by_id = {int(row["id"]): row for row in rows}
        return [dict(by_id[first]), dict(by_id[first]), dict(by_id[second])]

    monkeypatch.setattr(client.app.state.lumen_similarity, "annotate_and_sort", annotate)

    response = client.get("/api/photo-days", params={"similarity": "near"})

    assert response.status_code == 200
    assert response.json() == {
        "days": [
            {"day": "2024-03-01", "count": 1},
            {"day": "2024-03-02", "count": 1},
        ],
        "total": 2,
    }
    assert len(calls) == 1
    assert calls[0]["projection"] == "days"


def test_item_versions_thumbnail_and_preview_urls_with_exact_source_signature():
    row = _photo(Path("/photos"), "one.jpg", date="2024-01-01T00:00:00", size=1234, mtime_ns=987654321)
    row["id"] = 7

    first = _item(row)
    assert parse_qs(urlsplit(first["thumb_url"]).query) == {"v": ["987654321-1234"]}
    assert parse_qs(urlsplit(first["preview_url"]).query) == {"v": ["987654321-1234"]}
    assert first["download_url"] == "/api/photos/7/download"

    changed = dict(row, size=1235, mtime_ns=987654322)
    second = _item(changed)
    assert second["thumb_url"] != first["thumb_url"]
    assert second["preview_url"] != first["preview_url"]
    assert parse_qs(urlsplit(second["thumb_url"]).query) == {"v": ["987654322-1235"]}


def test_binary_media_cache_policy_is_version_bound_and_auth_is_per_request(tmp_path: Path, monkeypatch):
    settings = _settings(tmp_path, auth_required=True)
    client = TestClient(create_app(settings))
    database = client.app.state.lumen_database
    source = settings.photo_root / "one.jpg"
    source.write_bytes(b"source")
    photo_id = database.upsert_photo(
        _photo(
            settings.photo_root,
            "one.jpg",
            date="2024-01-01T00:00:00",
            size=1234,
            mtime_ns=987654321,
        )
    )
    prepared = tmp_path / "prepared.jpg"
    Image.new("RGB", (8, 8), (20, 40, 60)).save(prepared, format="JPEG")
    monkeypatch.setattr(client.app.state.lumen_media, "jpeg", lambda kind, row: prepared)
    version = "987654321-1234"

    assert client.get(f"/api/photos/{photo_id}/thumb?v={version}").status_code == 401
    assert client.post("/api/login", json={"password": "secret"}).status_code == 200

    matched = client.get(f"/api/photos/{photo_id}/thumb?v={version}")
    wrong = client.get(f"/api/photos/{photo_id}/thumb?v=987654320-1234")
    unversioned = client.get(f"/api/photos/{photo_id}/preview")

    assert matched.status_code == 200
    assert matched.headers["cache-control"] == "private, max-age=86400, immutable"
    assert wrong.status_code == 200
    assert wrong.headers["cache-control"] == "private, no-cache, must-revalidate"
    assert unversioned.status_code == 200
    assert unversioned.headers["cache-control"] == "private, no-cache, must-revalidate"
