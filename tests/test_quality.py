from __future__ import annotations

import math
import sqlite3
import threading
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

from gallery.db import Database
from gallery.quality import QualityManager


class FakeSettings:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir


class FakeDatabase:
    def __init__(self, rows: list[dict]):
        self.rows = rows
        self.calls: list[dict] = []

    def list_photos(self, **kwargs):
        self.calls.append(kwargs)
        return list(self.rows), len(self.rows)


class FakeMedia:
    def __init__(self):
        self.calls: list[tuple[str, str]] = []

    def jpeg(self, kind: str, row: dict) -> Path:
        self.calls.append((kind, row["name"]))
        return Path(row["path"])


def make_textured(path: Path, *, blur: bool = False) -> bytes:
    image = Image.new("RGB", (512, 384), (120, 140, 160))
    draw = ImageDraw.Draw(image)
    for x in range(0, image.width, 16):
        draw.line((x, 0, x, image.height), fill=(20, 30, 40), width=3)
    for y in range(0, image.height, 16):
        draw.line((0, y, image.width, y), fill=(220, 230, 240), width=2)
    draw.rectangle((80, 60, 430, 320), outline=(255, 20, 20), width=8)
    draw.ellipse((150, 110, 350, 270), outline=(20, 255, 20), width=8)
    if blur:
        image = image.filter(ImageFilter.GaussianBlur(6))
    image.save(path, format="JPEG", quality=95)
    return path.read_bytes()


def row_for(path: Path, photo_id: int, *, media_type: str = "photo") -> dict:
    stat = path.stat()
    return {
        "id": photo_id,
        "name": path.name,
        "path": str(path),
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
        "media_type": media_type,
    }


def wait_for_quality(manager: QualityManager, timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = manager.snapshot()
        if not status["running"]:
            return status
        time.sleep(0.01)
    raise AssertionError("quality analysis did not finish")


def test_analysis_uses_preview_detects_probable_blur_and_persists_finite_metrics(tmp_path: Path):
    sharp = tmp_path / "sharp.jpg"
    blurred = tmp_path / "blurred.jpg"
    sharp_bytes = make_textured(sharp)
    blurred_bytes = make_textured(blurred, blur=True)
    rows = [row_for(sharp, 1), row_for(blurred, 2)]
    media = FakeMedia()
    manager = QualityManager(
        FakeSettings(tmp_path / "data"),
        FakeDatabase(rows),
        media,
    )

    assert manager.start() is True
    status = wait_for_quality(manager)

    assert status["total"] == 2
    assert status["processed"] == 2
    assert status["analyzed"] == 2
    assert status["errors"] == []
    assert [kind for kind, _name in media.calls] == ["preview", "preview"]

    annotated = manager.annotate_and_sort(rows, sensitivity="medium")
    by_id = {row["id"]: row for row in annotated}
    assert by_id[1]["quality_flags"] == []
    assert by_id[2]["quality_flags"] == ["blur"]
    assert by_id[2]["quality_metrics"]["blur_score"] > by_id[1]["quality_metrics"]["blur_score"]
    for row in annotated:
        assert all(math.isfinite(float(value)) for value in row["quality_metrics"].values() if isinstance(value, (int, float)))

    with sqlite3.connect(manager.database_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM quality_results").fetchone()[0] == 2

    assert sharp.read_bytes() == sharp_bytes
    assert blurred.read_bytes() == blurred_bytes


def test_moderate_softness_is_not_reported_as_probable_blur():
    # Normal photographic previews, including sharp subjects with smooth areas,
    # can have midrange blur scores. Avoid classifying most of a library as bad.
    metrics = {
        'blur_score': 0.82, 'texture_score': 0.12,
        'dark_ratio': 0.05, 'bright_ratio': 0.03,
        'mean_luminance': 0.45, 'uncertain': False,
    }
    for sensitivity in ('low', 'medium', 'high'):
        assert QualityManager.classify_metrics(metrics, sensitivity) == []
    metrics['blur_score'] = 0.999
    for sensitivity in ('low', 'medium', 'high'):
        assert QualityManager.classify_metrics(metrics, sensitivity) == ['blur']


def test_analysis_publishes_without_requerying_catalogue(tmp_path: Path):
    image = tmp_path / "image.jpg"
    make_textured(image)
    database = FakeDatabase([row_for(image, 1)])
    manager = QualityManager(FakeSettings(tmp_path / "data"), database, FakeMedia())

    assert manager.start() is True
    assert wait_for_quality(manager)["errors"] == []

    assert database.calls == [{"media_type": "photo", "limit": 1_000_000_000}]


def make_solid(path: Path, value: int) -> bytes:
    image = Image.new("RGB", (256, 192), (value, value, value))
    image.save(path, format="JPEG", quality=95)
    return path.read_bytes()


def test_exposure_candidates_and_textureless_caution(tmp_path: Path):
    dark = tmp_path / "dark.jpg"
    bright = tmp_path / "bright.jpg"
    flat = tmp_path / "flat.jpg"
    dark_bytes = make_solid(dark, 20)
    bright_bytes = make_solid(bright, 240)
    flat_bytes = make_solid(flat, 128)
    rows = [row_for(dark, 1), row_for(bright, 2), row_for(flat, 3)]
    manager = QualityManager(FakeSettings(tmp_path / "data"), FakeDatabase(rows), FakeMedia())

    assert manager.start() is True
    assert wait_for_quality(manager)["errors"] == []
    annotated = {row["id"]: row for row in manager.annotate_and_sort(rows)}

    assert annotated[1]["quality_flags"] == ["dark"]
    assert annotated[2]["quality_flags"] == ["bright"]
    assert annotated[3]["quality_flags"] == []
    assert annotated[3]["quality_metrics"]["uncertain"] is True
    assert dark.read_bytes() == dark_bytes
    assert bright.read_bytes() == bright_bytes
    assert flat.read_bytes() == flat_bytes


def test_sensitivity_is_monotonic_and_does_not_redecode_cached_metrics(tmp_path: Path):
    image = tmp_path / "image.jpg"
    make_textured(image, blur=True)
    row = row_for(image, 1)
    media = FakeMedia()
    manager = QualityManager(FakeSettings(tmp_path / "data"), FakeDatabase([row]), media)

    assert manager.start() is True
    assert wait_for_quality(manager)["errors"] == []
    first_calls = list(media.calls)
    low = set(manager.annotate_and_sort([row], sensitivity="low")[0]["quality_flags"])
    medium = set(manager.annotate_and_sort([row], sensitivity="medium")[0]["quality_flags"])
    high = set(manager.annotate_and_sort([row], sensitivity="high")[0]["quality_flags"])
    assert low <= medium <= high

    assert manager.start() is True
    status = wait_for_quality(manager)
    assert status["cached"] == 1
    assert media.calls == first_calls


class BlockingMedia(FakeMedia):
    def __init__(self, blocked_names: set[str]):
        super().__init__()
        self.blocked_names = blocked_names
        self.started = threading.Event()
        self.release = threading.Event()

    def jpeg(self, kind: str, row: dict) -> Path:
        self.calls.append((kind, row["name"]))
        if row["name"] in self.blocked_names:
            self.started.set()
            if not self.release.wait(timeout=10):
                raise TimeoutError("test preview was not released")
        return Path(row["path"])


class FailingMedia(FakeMedia):
    def __init__(self, failures: set[str]):
        super().__init__()
        self.failures = failures

    def jpeg(self, kind: str, row: dict) -> Path:
        self.calls.append((kind, row["name"]))
        if row["name"] in self.failures:
            raise OSError("preview unavailable")
        return Path(row["path"])


def test_videos_and_trashed_rows_are_excluded_from_analysis(tmp_path: Path):
    photo = tmp_path / "photo.jpg"
    video = tmp_path / "video.mp4"
    trashed = tmp_path / "trashed.jpg"
    make_textured(photo)
    video.write_bytes(b"video")
    make_textured(trashed)
    rows = [
        row_for(photo, 1),
        row_for(video, 2, media_type="video"),
        dict(row_for(trashed, 3), is_trashed=1),
    ]
    media = FakeMedia()
    manager = QualityManager(FakeSettings(tmp_path / "data"), FakeDatabase(rows), media)

    assert manager.start() is True
    status = wait_for_quality(manager)
    assert status["total"] == 1
    assert status["processed"] == 1
    assert status["analyzed"] == 1
    assert media.calls == [("preview", "photo.jpg")]


def test_cached_persistence_signature_and_algorithm_invalidation(tmp_path: Path, monkeypatch):
    import gallery.quality as quality_module

    image = tmp_path / "image.jpg"
    make_textured(image)
    row = row_for(image, 1)
    data_dir = tmp_path / "data"

    first_media = FakeMedia()
    first = QualityManager(FakeSettings(data_dir), FakeDatabase([row]), first_media)
    assert first.start() is True
    assert wait_for_quality(first)["errors"] == []

    cached_media = FailingMedia({"image.jpg"})
    reloaded = QualityManager(FakeSettings(data_dir), FakeDatabase([row]), cached_media)
    assert reloaded.snapshot()["analyzed"] == 1
    assert reloaded.start() is True
    cached_status = wait_for_quality(reloaded)
    assert cached_status["cached"] == 1
    assert cached_status["errors"] == []
    assert cached_media.calls == []

    image.write_bytes(make_textured(image, blur=True))
    changed = row_for(image, 1)
    changed_media = FakeMedia()
    changed_manager = QualityManager(FakeSettings(data_dir), FakeDatabase([changed]), changed_media)
    assert changed_manager.start() is True
    changed_status = wait_for_quality(changed_manager)
    assert changed_status["cached"] == 0
    assert changed_media.calls == [("preview", "image.jpg")]

    monkeypatch.setattr(quality_module, "QUALITY_ALGORITHM_VERSION", "quality-heuristic-v2")
    version_media = FakeMedia()
    version_manager = QualityManager(FakeSettings(data_dir), FakeDatabase([changed]), version_media)
    assert version_manager.start() is True
    version_status = wait_for_quality(version_manager)
    assert version_status["cached"] == 0
    assert version_media.calls == [("preview", "image.jpg")]


def test_errors_are_per_file_and_previous_snapshot_stays_usable_until_publish(tmp_path: Path):
    good = tmp_path / "good.jpg"
    broken = tmp_path / "broken.jpg"
    make_textured(good, blur=True)
    broken.write_bytes(b"not a jpeg")
    good_row = row_for(good, 1)
    broken_row = row_for(broken, 2)
    data_dir = tmp_path / "data"

    baseline = QualityManager(
        FakeSettings(data_dir), FakeDatabase([good_row]), FakeMedia()
    )
    assert baseline.start() is True
    assert wait_for_quality(baseline)["errors"] == []

    manager = QualityManager(
        FakeSettings(data_dir),
        FakeDatabase([good_row, broken_row]),
        FailingMedia({"broken.jpg"}),
    )
    assert manager.start() is True
    during = manager.annotate_and_sort([good_row])
    assert during[0]["quality_flags"] == ["blur"]
    status = wait_for_quality(manager)
    assert status["errors"] == ["broken.jpg: preview unavailable"]
    assert manager.annotate_and_sort([good_row])[0]["quality_flags"] == ["blur"]


def test_cancellation_is_single_flight_and_keeps_previous_atomic_results(tmp_path: Path):
    first = tmp_path / "first.jpg"
    second = tmp_path / "second.jpg"
    make_textured(first, blur=True)
    make_textured(second, blur=False)
    first_row = row_for(first, 1)
    second_row = row_for(second, 2)
    data_dir = tmp_path / "data"

    baseline = QualityManager(
        FakeSettings(data_dir), FakeDatabase([first_row]), FakeMedia()
    )
    assert baseline.start() is True
    assert wait_for_quality(baseline)["errors"] == []

    blocker = BlockingMedia({"second.jpg"})
    manager = QualityManager(
        FakeSettings(data_dir),
        FakeDatabase([first_row, second_row]),
        blocker,
    )
    assert manager.start() is True
    assert manager.start() is False
    assert blocker.started.wait(timeout=5)
    assert manager.annotate_and_sort([first_row])[0]["quality_flags"] == ["blur"]

    manager.cancel()
    blocker.release.set()
    status = wait_for_quality(manager)
    assert status["cancelled"] is True
    assert status["running"] is False
    assert manager.annotate_and_sort([first_row])[0]["quality_flags"] == ["blur"]
    with sqlite3.connect(manager.database_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM quality_results").fetchone()[0] == 1


class CountingMedia(FakeMedia):
    def __init__(self):
        super().__init__()
        self._lock = threading.Lock()
        self.active = 0
        self.maximum = 0

    def jpeg(self, kind: str, row: dict) -> Path:
        with self._lock:
            self.active += 1
            self.maximum = max(self.maximum, self.active)
        try:
            time.sleep(0.02)
            self.calls.append((kind, row["name"]))
            return Path(row["path"])
        finally:
            with self._lock:
                self.active -= 1


def test_preview_preparation_concurrency_is_bounded(tmp_path: Path):
    rows = []
    for photo_id in range(1, 7):
        path = tmp_path / f"{photo_id}.jpg"
        make_textured(path)
        rows.append(row_for(path, photo_id))
    media = CountingMedia()
    manager = QualityManager(FakeSettings(tmp_path / "data"), FakeDatabase(rows), media)

    assert manager.start() is True
    status = wait_for_quality(manager)
    assert status["errors"] == []
    assert media.maximum <= 2


def test_quality_does_not_mutate_catalogue_ratings_jobs_or_source_bytes(tmp_path: Path):
    source = tmp_path / "source"
    source.mkdir()
    image = source / "photo.jpg"
    original_bytes = make_textured(image, blur=True)
    catalogue = Database(tmp_path / "catalogue.sqlite3")
    photo_id = catalogue.upsert_photo(
        {
            "path": str(image),
            "root_path": str(source),
            "relative_path": image.name,
            "name": image.name,
            "format": "JPEG",
            "date": "2025-01-01T00:00:00Z",
            "camera": "Test Camera",
            "lens": "Test Lens",
            "iso": 100,
            "aperture": 2.8,
            "shutter": "1/125",
            "focal": 50,
            "width": 512,
            "height": 384,
            "size": image.stat().st_size,
            "mtime_ns": image.stat().st_mtime_ns,
            "exif": {},
            "media_type": "photo",
            "duration": None,
        }
    )
    catalogue.update_rating(photo_id, 0)
    catalogue.schedule_zero()
    with catalogue.connect() as connection:
        before_photo = connection.execute(
            "SELECT path, rating, camera, lens FROM photos WHERE id = ?", (photo_id,)
        ).fetchone()
        before_jobs = connection.execute(
            "SELECT media_id, status, original_name, source_size, source_mtime_ns FROM deletion_jobs"
        ).fetchall()

    rows, _total = catalogue.list_photos(limit=100)
    manager = QualityManager(
        FakeSettings(tmp_path / "quality-data"), catalogue, FakeMedia()
    )
    assert manager.start() is True
    assert wait_for_quality(manager)["errors"] == []

    with catalogue.connect() as connection:
        after_photo = connection.execute(
            "SELECT path, rating, camera, lens FROM photos WHERE id = ?", (photo_id,)
        ).fetchone()
        after_jobs = connection.execute(
            "SELECT media_id, status, original_name, source_size, source_mtime_ns FROM deletion_jobs"
        ).fetchall()
        catalogue_tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
    assert before_photo == after_photo
    assert before_jobs == after_jobs
    assert "quality_results" not in catalogue_tables
    assert image.read_bytes() == original_bytes
    assert rows[0]["rating"] == 0

