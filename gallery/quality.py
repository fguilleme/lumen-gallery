from __future__ import annotations

import math
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

import numpy as np
from PIL import Image, ImageOps


QUALITY_ALGORITHM = "quality-heuristic"
QUALITY_ALGORITHM_VERSION = "quality-heuristic-v1"
ALGORITHM_VERSION = QUALITY_ALGORITHM_VERSION
QUALITY_SENSITIVITIES = ("low", "medium", "high")
QUALITY_PREP_WORKERS = 2
QUALITY_PREP_BATCH_SIZE = 8

_VIDEO_SUFFIXES = {
    ".3gp",
    ".avi",
    ".m4v",
    ".mkv",
    ".mov",
    ".mp4",
    ".mpeg",
    ".mpg",
    ".webm",
    ".wmv",
}

_METRIC_COLUMNS = (
    "blur_score",
    "texture_score",
    "edge_ratio",
    "dark_ratio",
    "bright_ratio",
    "exposure_score",
    "mean_luminance",
    "laplacian_variance",
)


class QualityManager:
    """Persisted, local and conservative photographic quality hints.

    The manager stores measurements, not sensitivity-dependent labels. A later
    request can therefore change sensitivity without decoding photographs again.
    A run prepares measurements in memory and publishes the complete snapshot in
    one SQLite transaction; a cancelled or failed run leaves the last published
    snapshot available to readers.
    """

    def __init__(self, settings: Any, database: Any, media: Any):
        self.settings = settings
        self.database = database
        self.catalogue = database
        self.media = media
        self.database_path = Path(settings.data_dir) / "quality.sqlite3"
        self._lock = threading.RLock()
        self._cancel_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._snapshot: dict[str, Any] = {
            "running": False,
            "total": 0,
            "processed": 0,
            "cached": 0,
            "analyzed": 0,
            "cancelled": False,
            "errors": [],
            "updated_at": None,
            "categories": {"blur": 0, "exposure": 0},
            "flag_counts": {"dark": 0, "bright": 0},
            "algorithm": QUALITY_ALGORITHM_VERSION,
        }
        self.initialize()

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(self.database_path, timeout=30, check_same_thread=False)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA busy_timeout = 30000")
            connection.execute("PRAGMA journal_mode = WAL")
            with connection:
                yield connection
        finally:
            connection.close()

    def initialize(self) -> None:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS quality_results (
                    photo_id INTEGER PRIMARY KEY,
                    path TEXT NOT NULL,
                    size INTEGER NOT NULL,
                    mtime_ns INTEGER NOT NULL,
                    algorithm_version TEXT NOT NULL,
                    blur_score REAL NOT NULL,
                    texture_score REAL NOT NULL,
                    edge_ratio REAL NOT NULL,
                    dark_ratio REAL NOT NULL,
                    bright_ratio REAL NOT NULL,
                    exposure_score REAL NOT NULL,
                    mean_luminance REAL NOT NULL,
                    laplacian_variance REAL NOT NULL,
                    uncertain INTEGER NOT NULL DEFAULT 0,
                    analyzed_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_quality_results_signature
                    ON quality_results(path, size, mtime_ns, algorithm_version);
                """
            )
        self._restore_persisted_status()

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

    def _touch_locked(self) -> None:
        self._snapshot["updated_at"] = self._now()

    @staticmethod
    def _exception_message(exc: BaseException) -> str:
        message = str(exc).strip()
        return message or exc.__class__.__name__

    @staticmethod
    def _row_basename(row: Mapping[str, Any]) -> str:
        name = row.get("name")
        if isinstance(name, str) and name:
            return Path(name).name
        path = row.get("path")
        if path:
            return Path(str(path)).name
        return str(row.get("id", "photo"))

    @staticmethod
    def _is_trashed(row: Mapping[str, Any]) -> bool:
        for key in ("is_trashed", "trashed"):
            value = row.get(key)
            if isinstance(value, str):
                if value.strip().lower() not in {"", "0", "false", "no", "none", "null"}:
                    return True
            elif value:
                return True
        for key in ("deletion_status", "status"):
            if str(row.get(key) or "").lower() == "trashed":
                return True
        return False

    @classmethod
    def _eligible(cls, row: Mapping[str, Any]) -> bool:
        if cls._is_trashed(row):
            return False
        if str(row.get("media_type") or "photo").lower() != "photo":
            return False
        return Path(str(row.get("path") or "")).suffix.lower() not in _VIDEO_SUFFIXES

    @staticmethod
    def _signature(row: Mapping[str, Any]) -> tuple[int, str, int, int]:
        try:
            photo_id = int(row["id"])
        except (KeyError, TypeError, ValueError):
            photo_id = -1
        try:
            size = int(row.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        try:
            mtime_ns = int(row.get("mtime_ns") or 0)
        except (TypeError, ValueError):
            mtime_ns = 0
        return photo_id, str(row.get("path") or ""), size, mtime_ns

    def _catalogue_rows(self) -> list[dict[str, Any]]:
        result = self.database.list_photos(media_type="photo", limit=1_000_000_000)
        rows = result[0] if isinstance(result, tuple) else result
        return [dict(row) for row in rows if self._eligible(dict(row))]

    @staticmethod
    def _finite(value: Any, default: float = 0.0) -> float:
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return default
        return number if math.isfinite(number) else default

    @classmethod
    def _metrics_from_image(cls, image: Image.Image) -> dict[str, Any]:
        oriented = ImageOps.exif_transpose(image)
        oriented.load()
        oriented.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
        gray = np.asarray(oriented.convert("L"), dtype=np.float32) / 255.0
        if gray.ndim != 2 or gray.size == 0:
            raise ValueError("image has no luminance pixels")

        mean_luminance = float(np.mean(gray))
        std_luminance = float(np.std(gray))
        dark_ratio = float(np.mean(gray <= 0.12))
        bright_ratio = float(np.mean(gray >= 0.88))

        if gray.shape[0] >= 3 and gray.shape[1] >= 3:
            center = gray[1:-1, 1:-1]
            laplacian = (
                -4.0 * center
                + gray[:-2, 1:-1]
                + gray[2:, 1:-1]
                + gray[1:-1, :-2]
                + gray[1:-1, 2:]
            )
            laplacian_variance = float(np.var(laplacian))
        else:
            laplacian_variance = 0.0

        if gray.shape[0] >= 2 and gray.shape[1] >= 2:
            horizontal = np.diff(gray, axis=1)
            vertical = np.diff(gray, axis=0)
            gradient = np.hypot(horizontal[:-1, :], vertical[:, :-1])
            gradient_mean = float(np.mean(gradient))
            edge_ratio = float(np.mean(gradient >= 0.08))
        else:
            gradient_mean = 0.0
            edge_ratio = 0.0

        texture_score = float(
            np.clip(0.5 * std_luminance + 2.5 * gradient_mean + 0.5 * edge_ratio, 0.0, 1.0)
        )
        # A high score means the measurement looks blur-like. It is only a
        # candidate signal; textureless frames are explicitly marked uncertain.
        blur_score = float(np.clip(math.exp(-35.0 * max(laplacian_variance, 0.0)), 0.0, 1.0))
        uncertain = texture_score < 0.012
        values = {
            "blur_score": blur_score,
            "texture_score": texture_score,
            "edge_ratio": edge_ratio,
            "dark_ratio": dark_ratio,
            "bright_ratio": bright_ratio,
            "exposure_score": max(dark_ratio, bright_ratio),
            "mean_luminance": mean_luminance,
            "laplacian_variance": max(laplacian_variance, 0.0),
            "uncertain": bool(uncertain),
        }
        for key in _METRIC_COLUMNS:
            values[key] = cls._finite(values[key])
        return values

    def _measure_row(self, row: dict[str, Any]) -> dict[str, Any]:
        preview = self.media.jpeg("preview", row)
        with Image.open(Path(preview)) as image:
            return self._metrics_from_image(image)

    @staticmethod
    def _thresholds(sensitivity: str) -> tuple[float, float, float]:
        if sensitivity not in QUALITY_SENSITIVITIES:
            raise ValueError("sensitivity must be 'low', 'medium', or 'high'")
        # Lower thresholds intentionally make high sensitivity broader while
        # retaining a texture floor so flat images are not called blurry.
        return {
            # Midrange scores are common even on sharp photographic previews.
            # Only the pronounced low-frequency tail is a probable-blur hint.
            "low": (0.995, 0.90, 0.020),
            "medium": (0.990, 0.75, 0.015),
            "high": (0.975, 0.60, 0.010),
        }[sensitivity]

    @classmethod
    def classify_metrics(cls, metrics: Mapping[str, Any], sensitivity: str = "medium") -> list[str]:
        blur_threshold, exposure_threshold, texture_floor = cls._thresholds(sensitivity)
        blur_score = cls._finite(metrics.get("blur_score"))
        texture_score = cls._finite(metrics.get("texture_score"))
        dark_ratio = cls._finite(metrics.get("dark_ratio"))
        bright_ratio = cls._finite(metrics.get("bright_ratio"))
        mean_luminance = cls._finite(metrics.get("mean_luminance"), 0.5)
        uncertain = bool(metrics.get("uncertain", False)) or texture_score < texture_floor

        flags: list[str] = []
        if not uncertain and blur_score >= blur_threshold:
            flags.append("blur")
        if dark_ratio >= exposure_threshold and mean_luminance <= 0.32:
            flags.append("dark")
        if bright_ratio >= exposure_threshold and mean_luminance >= 0.68:
            flags.append("bright")
        return flags

    @classmethod
    def classify(cls, metrics: Mapping[str, Any], sensitivity: str = "medium") -> list[str]:
        """Public classifier for cached metric dictionaries."""
        return cls.classify_metrics(metrics, sensitivity)

    @staticmethod
    def _groups_for_flags(flags: Iterable[str]) -> list[str]:
        values = set(flags)
        groups: list[str] = []
        if "blur" in values:
            groups.append("quality:blur")
        if values.intersection({"dark", "bright"}):
            groups.append("quality:exposure")
        return groups

    @classmethod
    def _metrics_from_row(cls, row: Mapping[str, Any]) -> dict[str, Any] | None:
        try:
            values: dict[str, Any] = {}
            for key in _METRIC_COLUMNS:
                value = float(row[key])
                if not math.isfinite(value):
                    return None
                values[key] = value
            values["uncertain"] = bool(row["uncertain"])
        except (KeyError, TypeError, ValueError, OverflowError):
            return None
        return values

    def _load_cached(self, row: Mapping[str, Any]) -> dict[str, Any] | None:
        photo_id, path, size, mtime_ns = self._signature(row)
        if photo_id < 0:
            return None
        with self._connect() as connection:
            cached = connection.execute(
                "SELECT * FROM quality_results WHERE photo_id = ?", (photo_id,)
            ).fetchone()
        if cached is None:
            return None
        if (
            str(cached["path"]) != path
            or int(cached["size"]) != size
            or int(cached["mtime_ns"]) != mtime_ns
            or str(cached["algorithm_version"]) != QUALITY_ALGORITHM_VERSION
        ):
            return None
        return self._metrics_from_row(cached)

    def _load_cached_many(self, rows: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
        if not rows:
            return {}
        ids = []
        for row in rows:
            photo_id, _path, _size, _mtime_ns = self._signature(row)
            if photo_id >= 0:
                ids.append(photo_id)
        if not ids:
            return {}
        output: dict[int, dict[str, Any]] = {}
        with self._connect() as connection:
            for start in range(0, len(ids), 800):
                chunk = ids[start : start + 800]
                placeholders = ", ".join("?" for _ in chunk)
                cached_rows = connection.execute(
                    f"SELECT * FROM quality_results WHERE photo_id IN ({placeholders})",
                    chunk,
                ).fetchall()
                for cached in cached_rows:
                    photo_id = int(cached["photo_id"])
                    result = self._metrics_from_row(cached)
                    if result is not None:
                        output[photo_id] = dict(result, _path=str(cached["path"]), _size=int(cached["size"]), _mtime_ns=int(cached["mtime_ns"]), _algorithm=str(cached["algorithm_version"]))
        return output

    @classmethod
    def _cached_matches(cls, row: Mapping[str, Any], cached: Mapping[str, Any]) -> bool:
        _photo_id, path, size, mtime_ns = cls._signature(row)
        return (
            str(cached.get("_path")) == path
            and int(cached.get("_size", -1)) == size
            and int(cached.get("_mtime_ns", -1)) == mtime_ns
            and str(cached.get("_algorithm")) == QUALITY_ALGORITHM_VERSION
        )

    def _record_error(self, row: Mapping[str, Any], exc: BaseException) -> None:
        with self._lock:
            self._snapshot["errors"].append(
                f"{self._row_basename(row)}: {self._exception_message(exc)}"
            )
            self._snapshot["processed"] += 1
            self._touch_locked()

    def _mark_processed(self, *, cached: bool) -> None:
        with self._lock:
            self._snapshot["processed"] += 1
            if cached:
                self._snapshot["cached"] += 1
            self._touch_locked()

    def _restore_persisted_status(self) -> None:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM quality_results WHERE algorithm_version = ? ORDER BY photo_id",
                (QUALITY_ALGORITHM_VERSION,),
            ).fetchall()
        metrics = [self._metrics_from_row(row) for row in rows]
        valid = [item for item in metrics if item is not None]
        categories, flag_counts = self._summary(valid)
        with self._lock:
            self._snapshot["analyzed"] = len(valid)
            self._snapshot["categories"] = categories
            self._snapshot["flag_counts"] = flag_counts
            if rows:
                self._snapshot["updated_at"] = str(rows[-1]["analyzed_at"])

    @classmethod
    def _summary(cls, metrics: Iterable[Mapping[str, Any]]) -> tuple[dict[str, int], dict[str, int]]:
        categories = {"blur": 0, "exposure": 0}
        flag_counts = {"dark": 0, "bright": 0}
        for item in metrics:
            flags = cls.classify_metrics(item, "medium")
            groups = cls._groups_for_flags(flags)
            if "quality:blur" in groups:
                categories["blur"] += 1
            if "quality:exposure" in groups:
                categories["exposure"] += 1
            for flag in ("dark", "bright"):
                if flag in flags:
                    flag_counts[flag] += 1
        return categories, flag_counts

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": bool(self._snapshot["running"]),
                "total": int(self._snapshot["total"]),
                "processed": int(self._snapshot["processed"]),
                "cached": int(self._snapshot["cached"]),
                "analyzed": int(self._snapshot["analyzed"]),
                "cancelled": bool(self._snapshot["cancelled"]),
                "errors": list(self._snapshot["errors"]),
                "updated_at": self._snapshot["updated_at"],
                "categories": dict(self._snapshot["categories"]),
                "algorithm": QUALITY_ALGORITHM_VERSION,
            }

    def start(self) -> bool:
        """Start one background pass; return False while one is active."""
        with self._lock:
            if self._snapshot["running"]:
                return False
            self._cancel_event.clear()
            self._snapshot.update(
                {
                    "running": True,
                    "total": 0,
                    "processed": 0,
                    "cached": 0,
                    "analyzed": 0,
                    "cancelled": False,
                    "errors": [],
                }
            )
            self._touch_locked()
            self._thread = threading.Thread(
                target=self._run,
                name="lumen-gallery-quality",
                daemon=True,
            )
            self._thread.start()
            return True

    def cancel(self) -> None:
        with self._lock:
            if self._snapshot["running"]:
                self._cancel_event.set()
                self._snapshot["cancelled"] = True
                self._touch_locked()

    def _run(self) -> None:
        try:
            self._analyze()
        except Exception as exc:  # keep worker failures observable in status
            with self._lock:
                self._snapshot["errors"].append(
                    f"analysis: {self._exception_message(exc)}"
                )
                self._touch_locked()
        finally:
            with self._lock:
                if self._cancel_event.is_set():
                    self._snapshot["cancelled"] = True
                self._snapshot["running"] = False
                self._touch_locked()

    def _analyze(self) -> None:
        rows = self._catalogue_rows()
        with self._lock:
            self._snapshot["total"] = len(rows)
            self._touch_locked()

        staged: dict[int, tuple[dict[str, Any], dict[str, Any]]] = {}
        pending: list[dict[str, Any]] = []
        cached_rows = self._load_cached_many(rows)
        for row in rows:
            if self._cancel_event.is_set():
                return
            photo_id = self._signature(row)[0]
            cached = cached_rows.get(photo_id)
            if cached is not None and self._cached_matches(row, cached):
                staged[photo_id] = (row, cached)
                self._mark_processed(cached=True)
            else:
                pending.append(row)

        with ThreadPoolExecutor(
            max_workers=QUALITY_PREP_WORKERS,
            thread_name_prefix="lumen-quality-prep",
        ) as executor:
            for start in range(0, len(pending), QUALITY_PREP_BATCH_SIZE):
                if self._cancel_event.is_set():
                    return
                batch = pending[start : start + QUALITY_PREP_BATCH_SIZE]
                futures = [(row, executor.submit(self._measure_row, row)) for row in batch]
                for row, future in futures:
                    if self._cancel_event.is_set():
                        return
                    try:
                        metrics = future.result()
                    except Exception as exc:
                        self._record_error(row, exc)
                    else:
                        photo_id = self._signature(row)[0]
                        staged[photo_id] = (row, metrics)
                        self._mark_processed(cached=False)

        if self._cancel_event.is_set():
            return
        self._publish(staged)
        categories, flag_counts = self._summary(
            metrics for _row, metrics in staged.values()
        )
        with self._lock:
            self._snapshot["analyzed"] = len(staged)
            self._snapshot["categories"] = categories
            self._snapshot["flag_counts"] = flag_counts
            self._touch_locked()

    def _publish(
        self,
        staged: Mapping[int, tuple[Mapping[str, Any], Mapping[str, Any]]],
    ) -> None:
        now = self._now()
        payload = []
        for photo_id, (row, metrics) in sorted(staged.items()):
            _photo_id, path, size, mtime_ns = self._signature(row)
            payload.append(
                (
                    photo_id,
                    path,
                    size,
                    mtime_ns,
                    QUALITY_ALGORITHM_VERSION,
                    *[self._finite(metrics.get(key)) for key in _METRIC_COLUMNS],
                    1 if bool(metrics.get("uncertain")) else 0,
                    now,
                )
            )

        # Readers see either the old complete snapshot or this new complete
        # snapshot; a cancellation returns before this transaction starts.
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("DELETE FROM quality_results")
            connection.executemany(
                """
                INSERT INTO quality_results(
                    photo_id, path, size, mtime_ns, algorithm_version,
                    blur_score, texture_score, edge_ratio, dark_ratio,
                    bright_ratio, exposure_score, mean_luminance,
                    laplacian_variance, uncertain, analyzed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                payload,
            )

    def annotate_and_sort(
        self,
        rows: list[dict[str, Any]],
        sensitivity: str = "medium",
        *,
        keep_singletons: bool = True,
    ) -> list[dict[str, Any]]:
        """Annotate analyzed eligible rows in their incoming catalogue order."""
        self._thresholds(sensitivity)
        unique: list[dict[str, Any]] = []
        seen: set[int] = set()
        for source in rows:
            row = dict(source)
            try:
                photo_id = int(row["id"])
            except (KeyError, TypeError, ValueError):
                continue
            if photo_id in seen or not self._eligible(row):
                continue
            seen.add(photo_id)
            unique.append(row)

        cached = self._load_cached_many(unique)
        annotated: list[dict[str, Any]] = []
        for row in unique:
            photo_id = int(row["id"])
            item = cached.get(photo_id)
            if item is None or not self._cached_matches(row, item):
                continue
            metrics = {key: item[key] for key in _METRIC_COLUMNS}
            metrics["uncertain"] = bool(item.get("uncertain"))
            flags = self.classify_metrics(metrics, sensitivity)
            groups = self._groups_for_flags(flags)
            row["quality_flags"] = flags
            row["quality_metrics"] = metrics
            if len(groups) == 1:
                row["quality_group"] = groups[0]
            row["quality_groups"] = groups
            annotated.append(row)
        return annotated

    def annotate(
        self,
        rows: list[dict[str, Any]],
        sensitivity: str = "medium",
    ) -> list[dict[str, Any]]:
        return self.annotate_and_sort(rows, sensitivity)


__all__ = [
    "ALGORITHM_VERSION",
    "QUALITY_ALGORITHM",
    "QUALITY_ALGORITHM_VERSION",
    "QUALITY_SENSITIVITIES",
    "QualityManager",
]
