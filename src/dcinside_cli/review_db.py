"""Private local index of public gallery post numbers and fixed account IDs."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
import sqlite3

from .errors import DCInsideError

DEFAULT_REVIEW_POSTS = 100
MAX_REVIEW_POSTS = 1_000_000


def default_db_path() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "DCInsideCLI" / "review.sqlite3"
    return Path.home() / ".local" / "share" / "dcinside-cli" / "review.sqlite3"


def default_settings_path() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "DCInsideCLI" / "review-settings.json"
    return Path.home() / ".config" / "dcinside-cli" / "review-settings.json"


@dataclass(frozen=True)
class ReviewSettings:
    max_posts: int = DEFAULT_REVIEW_POSTS

    def to_dict(self) -> dict:
        return asdict(self)


class ReviewSettingsStore:
    """Persist the CLI's bounded collection count in a small local JSON file."""

    def __init__(self, path: str | os.PathLike[str] | None = None):
        self.path = Path(path) if path is not None else default_settings_path()

    def load(self) -> ReviewSettings:
        try:
            if not self.path.exists():
                return ReviewSettings()
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise DCInsideError(f"로컬 review 설정을 읽을 수 없습니다: {exc}") from exc
        count = payload.get("max_posts") if isinstance(payload, dict) else None
        if type(count) is not int or not 1 <= count <= MAX_REVIEW_POSTS:
            raise DCInsideError(
                f"review 설정의 max_posts 값은 1~{MAX_REVIEW_POSTS} 정수여야 합니다."
            )
        return ReviewSettings(max_posts=count)

    def save(self, settings: ReviewSettings) -> None:
        if not 1 <= settings.max_posts <= MAX_REVIEW_POSTS:
            raise DCInsideError(f"최대 수집 글 수는 1~{MAX_REVIEW_POSTS} 사이여야 합니다.")
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(
                json.dumps(settings.to_dict(), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            temporary.replace(self.path)
        except OSError as exc:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
            raise DCInsideError(f"로컬 review 설정을 저장할 수 없습니다: {exc}") from exc


class ReviewStore:
    """Store public-ID records and local per-gallery watch cursors."""

    def __init__(self, path: str | os.PathLike[str] | None = None):
        self.path = Path(path) if path is not None else default_db_path()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(self.path, timeout=10)
            self.db.row_factory = sqlite3.Row
            self.db.execute(
                """CREATE TABLE IF NOT EXISTS records (
                    gallery TEXT NOT NULL,
                    post_id INTEGER NOT NULL CHECK(post_id > 0),
                    user_id TEXT NOT NULL CHECK(length(user_id) > 0),
                    PRIMARY KEY (gallery, post_id)
                ) WITHOUT ROWID"""
            )
            self.db.execute(
                "CREATE INDEX IF NOT EXISTS records_by_gallery_user_post "
                "ON records(gallery, user_id, post_id DESC)"
            )
            self.db.execute(
                """CREATE TABLE IF NOT EXISTS watch_cursors (
                    source_gallery TEXT NOT NULL,
                    target_gallery TEXT NOT NULL,
                    last_post_id INTEGER NOT NULL CHECK(last_post_id >= 0),
                    PRIMARY KEY (source_gallery, target_gallery)
                ) WITHOUT ROWID"""
            )
            self.db.commit()
        except (OSError, sqlite3.Error) as exc:
            db = getattr(self, "db", None)
            if db is not None:
                db.close()
            raise DCInsideError(f"로컬 식별 코드 DB를 열 수 없습니다: {exc}") from exc

    def __enter__(self) -> "ReviewStore":
        return self

    def __exit__(self, *_):
        self.close()

    def close(self) -> None:
        self.db.close()

    def replace_gallery(self, gallery: str, entries) -> tuple[int, int]:
        """Atomically replace a gallery window after a complete network scan."""
        unique_entries = {}
        for entry in entries:
            post_id = int(entry.post_id)
            current = unique_entries.get(post_id)
            if current is None or (not current.user_id and entry.user_id):
                unique_entries[post_id] = entry
        records = [
            (gallery, post_id, entry.user_id)
            for post_id, entry in unique_entries.items()
            if entry.user_id and entry.user_id.strip()
        ]
        try:
            with self.db:
                self.db.execute("DELETE FROM records WHERE gallery = ?", (gallery,))
                self.db.executemany(
                    "INSERT INTO records(gallery, post_id, user_id) VALUES (?, ?, ?)", records
                )
        except sqlite3.Error as exc:
            raise DCInsideError(f"로컬 식별 코드 DB를 갱신할 수 없습니다: {exc}") from exc
        return len(unique_entries), len(records)

    def list_gallery(self, gallery: str) -> list[dict]:
        try:
            rows = self.db.execute(
                "SELECT gallery, post_id, user_id FROM records "
                "WHERE gallery = ? ORDER BY post_id DESC",
                (gallery,),
            )
            return [dict(row) for row in rows]
        except sqlite3.Error as exc:
            raise DCInsideError(f"로컬 식별 코드 DB를 읽을 수 없습니다: {exc}") from exc

    def for_user(self, gallery: str, user_id: str) -> list[dict]:
        try:
            rows = self.db.execute(
                "SELECT gallery, post_id, user_id FROM records "
                "WHERE gallery = ? AND user_id = ? ORDER BY post_id DESC",
                (gallery, user_id),
            )
            return [dict(row) for row in rows]
        except sqlite3.Error as exc:
            raise DCInsideError(f"로컬 식별 코드 DB를 읽을 수 없습니다: {exc}") from exc

    def watch_cursor(self, source_gallery: str, target_gallery: str) -> int | None:
        try:
            row = self.db.execute(
                "SELECT last_post_id FROM watch_cursors WHERE source_gallery = ? AND target_gallery = ?",
                (source_gallery, target_gallery),
            ).fetchone()
            return int(row["last_post_id"]) if row is not None else None
        except sqlite3.Error as exc:
            raise DCInsideError(f"로컬 감시 기준점을 읽을 수 없습니다: {exc}") from exc

    def set_watch_cursor(self, source_gallery: str, target_gallery: str, post_id: int) -> None:
        if type(post_id) is not int or post_id < 0:
            raise DCInsideError("감시 기준 글번호가 올바르지 않습니다.")
        try:
            with self.db:
                self.db.execute(
                    """INSERT INTO watch_cursors(source_gallery, target_gallery, last_post_id)
                       VALUES (?, ?, ?)
                       ON CONFLICT(source_gallery, target_gallery) DO UPDATE SET
                       last_post_id = MAX(watch_cursors.last_post_id, excluded.last_post_id)""",
                    (source_gallery, target_gallery, post_id),
                )
        except sqlite3.Error as exc:
            raise DCInsideError(f"로컬 감시 기준점을 저장할 수 없습니다: {exc}") from exc

