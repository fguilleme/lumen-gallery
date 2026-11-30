from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import Settings, create_app
from gallery.db import Database, directory_token


PROJECT = Path(__file__).resolve().parents[1]


def _photo(root: Path, relative_path: str, *, date: str, media_type: str = "photo") -> dict[str, Any]:
    return {
        "path": str((root / relative_path).resolve()),
        "root_path": str(root),
        "relative_path": relative_path,
        "name": Path(relative_path).name,
        "format": "MP4" if media_type == "video" else "JPEG",
        "date": date,
        "camera": "Camera",
        "lens": "Lens",
        "iso": 100,
        "aperture": 2.8,
        "shutter": "1/125",
        "focal": 35,
        "width": 80,
        "height": 40,
        "size": 1234,
        "mtime_ns": 5678,
        "exif": {},
        "media_type": media_type,
        "duration": 2.5 if media_type == "video" else None,
    }


def _client(tmp_path: Path, *, auth_required: bool = False) -> TestClient:
    root = tmp_path / "photos"
    root.mkdir(parents=True)
    settings = Settings(
        project_dir=PROJECT,
        photo_root=root,
        data_dir=tmp_path / "data",
        upload_dir=tmp_path / "uploads",
        access_password="secret",
        session_secret="session-secret",
        auth_required=auth_required,
    )
    return TestClient(create_app(settings))


def _insert(
    database: Database,
    root: Path,
    relative_path: str,
    *,
    date: str,
    media_type: str = "photo",
    rating: int = 1,
    imported: bool = False,
) -> int:
    photo = _photo(root, relative_path, date=date, media_type=media_type)
    photo_id = database.upsert_photo(photo)
    database.update_rating(photo_id, rating)
    if imported:
        database.register_upload(photo["path"], photo["name"])
    return photo_id


def _trash(database: Database, photo_id: int, root: Path, relative_path: str) -> None:
    path = str((root / relative_path).resolve())
    with database.connect() as connection:
        connection.execute(
            """
            INSERT INTO deletion_jobs(
                media_id, path_key, status, original_name, scheduled_at, due_at,
                source_size, source_mtime_ns
            ) VALUES (?, ?, 'trashed', ?, ?, ?, ?, ?)
            """,
            (photo_id, path, Path(relative_path).name, "2024-01-01T00:00:00Z", "2024-02-01T00:00:00Z", 1234, 5678),
        )


def test_capture_day_is_strict_and_intersects_bounds_sort_and_pagination(tmp_path: Path):
    client = _client(tmp_path)
    database = client.app.state.lumen_database
    root = client.app.state.lumen_settings.photo_root
    _insert(database, root, "leap-a.jpg", date="2024-02-29T08:00:00", rating=0)
    _insert(database, root, "leap-video.mp4", date="2024-02-29T09:00:00", media_type="video", rating=0)
    _insert(database, root, "march.jpg", date="2024-03-01T08:00:00", rating=0)

    page = client.get(
        "/api/photos",
        params={
            "capture_day": "2024-02-29",
            "date_from": "2024-02-29",
            "date_to": "2024-02-29",
            "rating": 0,
            "sort": "name_asc",
            "offset": 1,
            "limit": 1,
        },
    )
    assert page.status_code == 200
    assert page.json()["total"] == 2
    assert [item["name"] for item in page.json()["items"]] == ["leap-video.mp4"]

    outside_bounds = client.get(
        "/api/photos",
        params={"capture_day": "2024-02-29", "date_from": "2024-03-01"},
    )
    assert outside_bounds.status_code == 200
    assert outside_bounds.json() == {"items": [], "total": 0}

    for value in (
        "2024-2-29",
        "20240229",
        "2024-02-30",
        "2023-02-29",
        "2024-02-29T00:00:00",
        "",
        "not-a-date",
    ):
        assert client.get("/api/photos", params={"capture_day": value}).status_code == 422



def test_photo_days_filters_catalogue_rows_and_ignores_invalid_or_trashed_dates(tmp_path: Path):
    client = _client(tmp_path)
    database = client.app.state.lumen_database
    root = client.app.state.lumen_settings.photo_root
    leap = _insert(database, root, "album/leap.jpg", date="2024-02-29T08:00:00", rating=0)
    _insert(database, root, "album/march-photo.jpg", date="2024-03-01T08:00:00", rating=0)
    imported_video = _insert(
        database,
        root,
        "album/march-video.mp4",
        date="2024-03-01T09:00:00",
        media_type="video",
        rating=0,
        imported=True,
    )
    trashed = _insert(database, root, "album/trashed.jpg", date="2024-03-02T08:00:00", rating=0)
    _trash(database, trashed, root, "album/trashed.jpg")
    _insert(database, root, "album/impossible.jpg", date="2024-02-30T08:00:00", rating=0)
    _insert(database, root, "album/missing.jpg", date="", rating=0)
    database.update_rating(leap, 4)

    all_days = client.get("/api/photo-days", params={"sort": "date_asc"})
    assert all_days.status_code == 200
    assert all_days.json() == {
        "days": [
            {"day": "2024-02-29", "count": 1},
            {"day": "2024-03-01", "count": 2},
        ],
        "total": 3,
    }
    assert database.get_photo(leap)["rating"] == 4  # type: ignore[index]

    filtered = client.get(
        "/api/photo-days",
        params={
            "date_from": "2024-03-01",
            "date_to": "2024-03-01",
            "directory": directory_token(root, "album"),
            "media_type": "video",
            "imported_only": "true",
            "rating": 0,
        },
    )
    assert filtered.status_code == 200
    assert filtered.json() == {"days": [{"day": "2024-03-01", "count": 1}], "total": 1}
    assert imported_video == database.get_photo(imported_video)["id"]  # type: ignore[index]

    assert client.get("/api/photo-days", params={"date_from": "2099-01-01"}).json() == {
        "days": [],
        "total": 0,
    }



def test_photo_days_reuses_photo_query_validation_and_rejects_capture_day(tmp_path: Path):
    client = _client(tmp_path)
    protected = _client(tmp_path / "protected", auth_required=True)

    assert protected.get("/api/photo-days").status_code == 401
    assert client.get("/api/photo-days", params={"capture_day": "2024-02-29"}).status_code == 422
    assert client.get("/api/photo-days", params={"similarity": "bogus"}).status_code == 422
    assert client.get("/api/photo-days", params={"quality_sensitivity": "high"}).status_code == 422
    assert client.get(
        "/api/photo-days", params={"similarity": "near", "quality_sensitivity": "high"}
    ).status_code == 422
    assert client.get("/api/photo-days", params={"similarity_group": "near:1"}).status_code == 422
    assert client.get(
        "/api/photo-days",
        params={"similarity": "near", "similarity_group": "near:1", "similarity_view": "stacks"},
    ).status_code == 422
    assert client.get(
        "/api/photo-days",
        params={"similarity": "quality", "similarity_group": "quality:unknown"},
    ).status_code == 422


@pytest.mark.parametrize("mode", ["near", "content"])
def test_photo_days_similarity_counts_members_not_stack_representatives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
):
    client = _client(tmp_path / mode)
    database = client.app.state.lumen_database
    root = client.app.state.lumen_settings.photo_root
    ids = [
        _insert(database, root, "one.jpg", date="2024-01-01T00:00:00"),
        _insert(database, root, "two.jpg", date="2024-01-02T00:00:00"),
        _insert(database, root, "three.jpg", date="2024-01-03T00:00:00"),
    ]
    calls: list[tuple[list[int], str, bool]] = []

    def annotate(rows, selected_mode, *, keep_singletons=False):
        calls.append(([int(row["id"]) for row in rows], selected_mode, keep_singletons))
        output = []
        for row in rows:
            token = f"{selected_mode}:7" if int(row["id"]) in ids[:2] else None
            output.append(dict(row, similarity_group=token, similarity_size=2 if token else 1))
        return output

    monkeypatch.setattr(client.app.state.lumen_similarity, "annotate_and_sort", annotate)

    all_members = client.get(
        "/api/photo-days",
        params={"similarity": mode, "similarity_view": "stacks", "sort": "name_asc"},
    )
    assert all_members.status_code == 200
    assert all_members.json() == {
        "days": [
            {"day": "2024-01-01", "count": 1},
            {"day": "2024-01-02", "count": 1},
            {"day": "2024-01-03", "count": 1},
        ],
        "total": 3,
    }

    selected_group = client.get(
        "/api/photo-days",
        params={"similarity": mode, "similarity_group": f"{mode}:7", "sort": "name_asc"},
    )
    assert selected_group.status_code == 200
    assert selected_group.json() == {
        "days": [
            {"day": "2024-01-01", "count": 1},
            {"day": "2024-01-02", "count": 1},
        ],
        "total": 2,
    }
    assert [entry[1:] for entry in calls] == [(mode, False), (mode, True)]
    assert all(set(entry[0]) == set(ids) for entry in calls)



def test_photo_days_quality_union_deduplicates_overlap_and_supports_category_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    client = _client(tmp_path)
    database = client.app.state.lumen_database
    root = client.app.state.lumen_settings.photo_root
    ids = [
        _insert(database, root, "blur.jpg", date="2024-04-01T00:00:00"),
        _insert(database, root, "overlap.jpg", date="2024-04-01T01:00:00"),
        _insert(database, root, "exposure.jpg", date="2024-04-02T00:00:00"),
        _insert(database, root, "clear.jpg", date="2024-04-03T00:00:00"),
    ]
    calls: list[tuple[list[int], str]] = []

    def annotate(rows, sensitivity="medium"):
        calls.append(([int(row["id"]) for row in rows], sensitivity))
        groups = {
            ids[0]: ["quality:blur"],
            ids[1]: ["quality:blur", "quality:exposure"],
            ids[2]: ["quality:exposure"],
            ids[3]: [],
        }
        return [
            dict(
                row,
                quality_flags=["blur"] if groups[int(row["id"])] else [],
                quality_groups=groups[int(row["id"])],
            )
            for row in rows
        ]

    monkeypatch.setattr(client.app.state.lumen_quality, "annotate_and_sort", annotate)

    union = client.get(
        "/api/photo-days",
        params={
            "similarity": "quality",
            "similarity_view": "stacks",
            "quality_sensitivity": "high",
            "sort": "name_asc",
        },
    )
    assert union.status_code == 200
    assert union.json() == {
        "days": [
            {"day": "2024-04-01", "count": 2},
            {"day": "2024-04-02", "count": 1},
        ],
        "total": 3,
    }

    exposure = client.get(
        "/api/photo-days",
        params={
            "similarity": "quality",
            "similarity_group": "quality:exposure",
            "quality_sensitivity": "high",
            "sort": "name_asc",
        },
    )
    assert exposure.status_code == 200
    assert exposure.json() == {
        "days": [
            {"day": "2024-04-01", "count": 1},
            {"day": "2024-04-02", "count": 1},
        ],
        "total": 2,
    }
    assert [entry[1] for entry in calls] == ["high", "high"]
    assert all(set(entry[0]) == set(ids) for entry in calls)
