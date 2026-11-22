from __future__ import annotations

from pathlib import Path
import time

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFilter

from app import Settings, create_app

PROJECT = Path(__file__).resolve().parents[1]


def client_for(tmp_path: Path, *, auth_required: bool) -> TestClient:
    settings = Settings(
        project_dir=PROJECT,
        photo_root=tmp_path / "source",
        data_dir=tmp_path / "data",
        upload_dir=tmp_path / "uploads",
        access_password="secret",
        session_secret="session-secret",
        auth_required=auth_required,
    )
    return TestClient(create_app(settings))


def test_quality_routes_have_auth_origin_protection_and_status_shape(tmp_path, monkeypatch):
    protected = client_for(tmp_path / "protected", auth_required=True)
    assert protected.get("/api/quality/status").status_code == 401
    assert protected.post("/api/quality/analyze").status_code == 401
    assert protected.post("/api/quality/cancel").status_code == 401

    public = client_for(tmp_path / "public", auth_required=False)
    manager = public.app.state.lumen_quality
    started: list[bool] = []
    monkeypatch.setattr(manager, "start", lambda: started.append(True) or True)

    assert public.get("/api/quality/status").status_code == 200
    assert public.post(
        "/api/quality/analyze", headers={"Origin": "https://attacker.invalid"}
    ).status_code == 403
    assert started == []

    same_origin = public.post(
        "/api/quality/analyze", headers={"Origin": "http://testserver"}
    )
    assert same_origin.status_code == 200
    assert same_origin.json()["started"] is True
    assert started == [True]
    body = public.get("/api/quality/status").json()
    assert {
        "running",
        "total",
        "processed",
        "cached",
        "analyzed",
        "cancelled",
        "errors",
        "updated_at",
        "categories",
        "algorithm",
    } <= body.keys()


def insert_photo(db, tmp_path: Path, photo_id: int, name: str, *, rating: int = 1, media_type: str = "photo") -> None:
    with db.connect() as connection:
        connection.execute(
            """
            INSERT INTO photos(
                id, path, root_path, relative_path, name, format, media_type,
                date, camera, lens, size, mtime_ns, rating
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                photo_id,
                str(tmp_path / name),
                str(tmp_path),
                name,
                name,
                "JPEG" if media_type == "photo" else "MP4",
                media_type,
                "2025-01-01",
                "Camera",
                "Lens",
                100,
                1,
                rating,
            ),
        )


def quality_annotation(row_names: dict[int, tuple[list[str], list[str]]], calls: list[tuple[list[str], str]]):
    def annotate(rows, sensitivity="medium"):
        calls.append(([row["name"] for row in rows], sensitivity))
        output = []
        for row in rows:
            flags, groups = row_names.get(int(row["id"]), ([], []))
            item = dict(row, quality_flags=list(flags), quality_groups=list(groups))
            item["quality_metrics"] = {
                "blur_score": 0.9 if "blur" in flags else 0.1,
                "texture_score": 0.5,
                "edge_ratio": 0.2,
                "dark_ratio": 0.9 if "dark" in flags else 0.0,
                "bright_ratio": 0.9 if "bright" in flags else 0.0,
                "exposure_score": 0.9 if any(flag in flags for flag in ("dark", "bright")) else 0.0,
                "mean_luminance": 0.2 if "dark" in flags else 0.8 if "bright" in flags else 0.5,
                "laplacian_variance": 0.01,
                "uncertain": False,
            }
            output.append(item)
        return output

    return annotate


def quality_client(tmp_path: Path) -> TestClient:
    return client_for(tmp_path, auth_required=False)


def test_quality_query_filters_before_classification_and_pagination(tmp_path, monkeypatch):
    client = quality_client(tmp_path)
    db = client.app.state.lumen_database
    insert_photo(db, tmp_path, 1, "blur-a.jpg", rating=1)
    insert_photo(db, tmp_path, 2, "exposure-b.jpg", rating=1)
    insert_photo(db, tmp_path, 3, "overlap-c.jpg", rating=2)
    insert_photo(db, tmp_path, 4, "unflagged-d.jpg", rating=1)
    insert_photo(db, tmp_path, 5, "video-e.mp4", rating=1, media_type="video")
    calls: list[tuple[list[str], str]] = []
    monkeypatch.setattr(
        client.app.state.lumen_quality,
        "annotate_and_sort",
        quality_annotation(
            {
                1: (["blur"], ["quality:blur"]),
                2: (["dark"], ["quality:exposure"]),
                3: (["blur", "dark"], ["quality:blur", "quality:exposure"]),
                4: ([], []),
            },
            calls,
        ),
    )

    response = client.get(
        "/api/photos",
        params={
            "similarity": "quality",
            "quality_sensitivity": "high",
            "rating": 1,
            "sort": "name_asc",
            "offset": 1,
            "limit": 1,
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert calls == [
        (["blur-a.jpg", "exposure-b.jpg", "unflagged-d.jpg", "video-e.mp4"], "high")
    ]
    assert body["total"] == 2
    assert body["media_total"] == 2
    assert [item["name"] for item in body["items"]] == ["exposure-b.jpg"]
    assert body["items"][0]["quality_flags"] == ["dark"]
    assert "quality_metrics" in body["items"][0]
    assert body["items"][0]["similarity_group"] is None


def test_quality_stacks_allow_overlap_and_singleton_categories(tmp_path, monkeypatch):
    client = quality_client(tmp_path)
    db = client.app.state.lumen_database
    insert_photo(db, tmp_path, 1, "blur-a.jpg")
    insert_photo(db, tmp_path, 2, "exposure-b.jpg")
    insert_photo(db, tmp_path, 3, "overlap-c.jpg")
    insert_photo(db, tmp_path, 4, "unflagged-d.jpg")
    calls: list[tuple[list[str], str]] = []
    monkeypatch.setattr(
        client.app.state.lumen_quality,
        "annotate_and_sort",
        quality_annotation(
            {
                1: (["blur"], ["quality:blur"]),
                2: (["dark"], ["quality:exposure"]),
                3: (["blur", "dark"], ["quality:blur", "quality:exposure"]),
                4: ([], []),
            },
            calls,
        ),
    )

    stacks = client.get(
        "/api/photos",
        params={"similarity": "quality", "similarity_view": "stacks", "limit": 10},
    )
    assert stacks.status_code == 200
    body = stacks.json()
    assert body["total"] == 2
    assert body["media_total"] == 3
    assert [item["similarity_group"] for item in body["items"]] == [
        "quality:blur",
        "quality:exposure",
    ]
    assert [item["similarity_size"] for item in body["items"]] == [2, 2]
    assert [item["quality_label"] for item in body["items"]] == [
        "Flou probable",
        "Exposition à vérifier",
    ]
    assert all(item["is_stack"] for item in body["items"])
    assert all(len(item["stack_covers"]) <= 3 for item in body["items"])

    singleton = client.get(
        "/api/photos",
        params={
            "similarity": "quality",
            "similarity_view": "stacks",
            "rating": 1,
            "q": "blur-a",
        },
    )
    assert singleton.status_code == 200
    # The filtered query contains one flagged member and still exposes its pile.
    assert singleton.json()["total"] == 1
    assert singleton.json()["media_total"] == 1
    assert singleton.json()["items"][0]["similarity_size"] == 1


def test_quality_group_detail_keeps_matching_token_for_singletons_and_rejects_unknown_groups(tmp_path, monkeypatch):
    client = quality_client(tmp_path)
    db = client.app.state.lumen_database
    insert_photo(db, tmp_path, 1, "blur-a.jpg")
    insert_photo(db, tmp_path, 2, "exposure-b.jpg")
    calls: list[tuple[list[str], str]] = []
    monkeypatch.setattr(
        client.app.state.lumen_quality,
        "annotate_and_sort",
        quality_annotation(
            {
                1: (["blur"], ["quality:blur"]),
                2: (["dark"], ["quality:exposure"]),
            },
            calls,
        ),
    )

    detail = client.get(
        "/api/photos",
        params={"similarity": "quality", "similarity_group": "quality:exposure"},
    )
    assert detail.status_code == 200
    assert detail.json()["total"] == 1
    assert detail.json()["items"][0]["similarity_group"] == "quality:exposure"
    assert detail.json()["items"][0]["similarity_size"] == 1

    assert client.get(
        "/api/photos",
        params={"similarity": "quality", "similarity_group": "quality:unknown"},
    ).status_code == 422
    assert client.get(
        "/api/photos",
        params={"similarity": "quality", "similarity_group": "quality:1"},
    ).status_code == 422


def test_quality_sensitivity_is_only_valid_with_quality_mode(tmp_path):
    client = quality_client(tmp_path)
    assert client.get("/api/photos", params={"quality_sensitivity": "high"}).status_code == 422
    assert client.get("/api/photos", params={"quality_sensitivity": "medium"}).status_code == 422
    assert client.get(
        "/api/photos", params={"similarity": "near", "quality_sensitivity": "low"}
    ).status_code == 422
    assert client.get(
        "/api/photos", params={"similarity": "quality", "quality_sensitivity": "invalid"}
    ).status_code == 422


def wait_for_quality_api(client: TestClient, timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = client.get("/api/quality/status").json()
        if not status["running"]:
            return status
        time.sleep(0.01)
    raise AssertionError("quality API analysis did not finish")


def make_real_blurred(path: Path) -> bytes:
    image = Image.new("RGB", (512, 384), (120, 140, 160))
    draw = ImageDraw.Draw(image)
    for x in range(0, image.width, 16):
        draw.line((x, 0, x, image.height), fill=(20, 30, 40), width=3)
    for y in range(0, image.height, 16):
        draw.line((0, y, image.width, y), fill=(220, 230, 240), width=2)
    image = image.filter(ImageFilter.GaussianBlur(6))
    image.save(path, format="JPEG", quality=95)
    return path.read_bytes()


def test_real_quality_api_uses_preview_persists_and_excludes_video(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    image_path = source / "blurred.jpg"
    original_bytes = make_real_blurred(image_path)
    video_path = source / "clip.mp4"
    video_path.write_bytes(b"not-analyzed-video")

    client = quality_client(tmp_path)
    db = client.app.state.lumen_database
    db.upsert_photo(
        {
            "path": str(image_path),
            "root_path": str(source),
            "relative_path": image_path.name,
            "name": image_path.name,
            "format": "JPEG",
            "date": "2025-01-01T00:00:00Z",
            "camera": "",
            "lens": "",
            "iso": None,
            "aperture": None,
            "shutter": "",
            "focal": None,
            "width": 512,
            "height": 384,
            "size": image_path.stat().st_size,
            "mtime_ns": image_path.stat().st_mtime_ns,
            "exif": {},
            "media_type": "photo",
            "duration": None,
        }
    )
    db.upsert_photo(
        {
            "path": str(video_path),
            "root_path": str(source),
            "relative_path": video_path.name,
            "name": video_path.name,
            "format": "MP4",
            "date": "2025-01-01T00:00:00Z",
            "camera": "",
            "lens": "",
            "iso": None,
            "aperture": None,
            "shutter": "",
            "focal": None,
            "width": 512,
            "height": 384,
            "size": video_path.stat().st_size,
            "mtime_ns": video_path.stat().st_mtime_ns,
            "exif": {},
            "media_type": "video",
            "duration": 1.0,
        }
    )

    started = client.post("/api/quality/analyze")
    assert started.status_code == 200
    assert started.json()["started"] is True
    status = wait_for_quality_api(client)
    assert status["total"] == 1
    assert status["processed"] == 1
    assert status["analyzed"] == 1
    assert status["errors"] == []
    assert status["categories"]["blur"] == 1

    flat = client.get("/api/photos", params={"similarity": "quality"})
    assert flat.status_code == 200
    assert flat.json()["total"] == 1
    assert [item["name"] for item in flat.json()["items"]] == ["blurred.jpg"]
    assert flat.json()["items"][0]["quality_flags"] == ["blur"]
    assert flat.json()["items"][0]["quality_metrics"]["blur_score"] > 0.0

    stacks = client.get(
        "/api/photos",
        params={"similarity": "quality", "similarity_view": "stacks"},
    )
    assert stacks.json()["total"] == 1
    assert stacks.json()["media_total"] == 1
    assert stacks.json()["items"][0]["quality_label"] == "Flou probable"
    assert image_path.read_bytes() == original_bytes

    reloaded = quality_client(tmp_path)
    assert reloaded.get("/api/quality/status").json()["analyzed"] == 1
