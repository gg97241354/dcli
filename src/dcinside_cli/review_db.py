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


@dataclass(frozen=True, slots=True)
class BlockCandidate:
    user_id: str
    post_a: int
    post_b: int
    post_c: int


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
    """Store public-ID records and local per-gallery collection/watch cursors."""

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
                "CREATE INDEX IF NOT EXISTS records_by_user_gallery_post "
                "ON records(user_id, gallery, post_id DESC)"
            )
            self.db.execute(
                """CREATE TABLE IF NOT EXISTS collection_cursors (
                    gallery TEXT PRIMARY KEY,
                    last_post_id INTEGER NOT NULL CHECK(last_post_id >= 0)
                ) WITHOUT ROWID"""
            )
            self.db.execute(
                """CREATE TABLE IF NOT EXISTS watch_cursors (
                    source_gallery TEXT NOT NULL,
                    target_gallery TEXT NOT NULL,
                    last_post_id INTEGER NOT NULL CHECK(last_post_id >= 0),
                    PRIMARY KEY (source_gallery, target_gallery)
                ) WITHOUT ROWID"""
            )
            self.db.execute(
                """CREATE TABLE IF NOT EXISTS review_update_jobs (
                    gallery TEXT PRIMARY KEY,
                    max_posts INTEGER NOT NULL CHECK(max_posts > 0),
                    next_page INTEGER NOT NULL CHECK(next_page > 0),
                    scanned INTEGER NOT NULL DEFAULT 0 CHECK(scanned >= 0),
                    skipped_pages INTEGER NOT NULL DEFAULT 0 CHECK(skipped_pages >= 0),
                    title_fallbacks INTEGER NOT NULL DEFAULT 0 CHECK(title_fallbacks >= 0)
                ) WITHOUT ROWID"""
            )
            self.db.execute(
                """CREATE TABLE IF NOT EXISTS review_update_stage (
                    gallery TEXT NOT NULL,
                    post_id INTEGER NOT NULL CHECK(post_id > 0),
                    user_id TEXT,
                    PRIMARY KEY (gallery, post_id)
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

    def review_update_progress(self, gallery: str) -> dict | None:
        try:
            row = self.db.execute(
                "SELECT gallery, max_posts, next_page, scanned, skipped_pages, title_fallbacks "
                "FROM review_update_jobs WHERE gallery = ?",
                (gallery,),
            ).fetchone()
            return dict(row) if row is not None else None
        except sqlite3.Error as exc:
            raise DCInsideError(f"로컬 review 수집 진행 상태를 읽을 수 없습니다: {exc}") from exc

    def list_review_checkpoints(self, gallery: str | None = None) -> list[dict]:
        try:
            query = """SELECT j.gallery, j.max_posts, j.next_page, j.scanned,
                              j.skipped_pages, j.title_fallbacks,
                              COUNT(s.post_id) AS staged_posts,
                              COALESCE(SUM(CASE WHEN s.user_id IS NOT NULL THEN 1 ELSE 0 END), 0)
                                  AS staged_ids
                       FROM review_update_jobs AS j
                       LEFT JOIN review_update_stage AS s ON s.gallery = j.gallery"""
            params: tuple = ()
            if gallery is not None:
                query += " WHERE j.gallery = ?"
                params = (gallery,)
            query += " GROUP BY j.gallery ORDER BY j.gallery"
            return [dict(row) for row in self.db.execute(query, params).fetchall()]
        except sqlite3.Error as exc:
            raise DCInsideError(f"로컬 review 체크포인트를 읽을 수 없습니다: {exc}") from exc

    def begin_review_update(self, gallery: str, max_posts: int, *, resume: bool = False) -> dict:
        if type(max_posts) is not int or not 1 <= max_posts <= MAX_REVIEW_POSTS:
            raise DCInsideError(f"수집 상한은 1~{MAX_REVIEW_POSTS:,} 사이여야 합니다.")
        progress = self.review_update_progress(gallery)
        if progress is not None:
            progress["resumed"] = True
            return progress
        try:
            with self.db:
                self.db.execute("DELETE FROM review_update_stage WHERE gallery = ?", (gallery,))
                self.db.execute(
                    """INSERT INTO review_update_jobs(gallery, max_posts, next_page, scanned)
                       VALUES (?, ?, 1, 0)""",
                    (gallery, max_posts),
                )
        except sqlite3.Error as exc:
            raise DCInsideError(f"로컬 review 수집을 시작할 수 없습니다: {exc}") from exc
        return {
            "gallery": gallery,
            "max_posts": max_posts,
            "next_page": 1,
            "scanned": 0,
            "skipped_pages": 0,
            "title_fallbacks": 0,
            "resumed": False,
        }

    def save_review_page(
        self,
        gallery: str,
        page: int,
        entries,
        *,
        skipped_page: bool = False,
        title_fallbacks: int = 0,
    ) -> int:
        if type(page) is not int or page < 1:
            raise DCInsideError("수집 페이지 번호가 올바르지 않습니다.")
        if type(title_fallbacks) is not int or title_fallbacks < 0:
            raise DCInsideError("제목 대체 건수가 올바르지 않습니다.")
        try:
            with self.db:
                job = self.db.execute(
                    "SELECT max_posts, next_page, scanned FROM review_update_jobs WHERE gallery = ?",
                    (gallery,),
                ).fetchone()
                if job is None:
                    raise DCInsideError("저장 중인 review 수집 작업을 찾을 수 없습니다.")
                if int(job["next_page"]) != page:
                    raise DCInsideError(
                        f"수집 체크포인트는 {job['next_page']}페이지를 기다리고 있지만 {page}페이지가 도착했습니다."
                    )
                scanned = int(job["scanned"])
                max_posts = int(job["max_posts"])
                for entry in entries:
                    if scanned >= max_posts:
                        break
                    post_id = int(entry.post_id)
                    user_id = entry.user_id.strip() if entry.user_id and entry.user_id.strip() else None
                    before = self.db.total_changes
                    self.db.execute(
                        """INSERT OR IGNORE INTO review_update_stage(gallery, post_id, user_id)
                           VALUES (?, ?, ?)
                           """,
                        (gallery, post_id, user_id),
                    )
                    if self.db.total_changes > before:
                        scanned += 1
                    elif user_id:
                        self.db.execute(
                            """UPDATE review_update_stage SET user_id = ?
                               WHERE gallery = ? AND post_id = ? AND user_id IS NULL""",
                            (user_id, gallery, post_id),
                        )
                self.db.execute(
                    """UPDATE review_update_jobs
                       SET next_page = ?, scanned = ?,
                           skipped_pages = skipped_pages + ?,
                           title_fallbacks = title_fallbacks + ?
                       WHERE gallery = ?""",
                    (page + 1, scanned, int(skipped_page), title_fallbacks, gallery),
                )
            return scanned
        except DCInsideError:
            raise
        except sqlite3.Error as exc:
            raise DCInsideError(f"{page}페이지 수집분을 로컬 체크포인트에 저장할 수 없습니다: {exc}") from exc

    def finish_review_update(self, gallery: str) -> dict:
        try:
            with self.db:
                job = self.db.execute(
                    """SELECT max_posts, scanned, skipped_pages, title_fallbacks
                       FROM review_update_jobs WHERE gallery = ?""",
                    (gallery,),
                ).fetchone()
                if job is None:
                    raise DCInsideError("완료할 review 수집 작업을 찾을 수 없습니다.")
                latest = self.db.execute(
                    "SELECT MAX(post_id) FROM review_update_stage WHERE gallery = ?",
                    (gallery,),
                ).fetchone()[0]
                self.db.execute("DELETE FROM records WHERE gallery = ?", (gallery,))
                self.db.execute(
                    """INSERT INTO records(gallery, post_id, user_id)
                       SELECT gallery, post_id, TRIM(user_id)
                       FROM review_update_stage
                       WHERE gallery = ? AND user_id IS NOT NULL AND length(TRIM(user_id)) > 0""",
                    (gallery,),
                )
                self.db.execute(
                    """INSERT INTO collection_cursors(gallery, last_post_id) VALUES (?, ?)
                       ON CONFLICT(gallery) DO UPDATE SET
                       last_post_id=MAX(collection_cursors.last_post_id, excluded.last_post_id)""",
                    (gallery, int(latest or 0)),
                )
                stored = int(self.db.execute(
                    "SELECT COUNT(*) FROM records WHERE gallery = ?", (gallery,)
                ).fetchone()[0])
                result = {
                    "scanned": int(job["scanned"]),
                    "stored": stored,
                    "max_posts": int(job["max_posts"]),
                    "skipped_pages": int(job["skipped_pages"]),
                    "title_fallbacks": int(job["title_fallbacks"]),
                    "last_post_id": int(latest or 0),
                }
                self.db.execute("DELETE FROM review_update_stage WHERE gallery = ?", (gallery,))
                self.db.execute("DELETE FROM review_update_jobs WHERE gallery = ?", (gallery,))
            return result
        except DCInsideError:
            raise
        except sqlite3.Error as exc:
            raise DCInsideError(f"로컬 review 목록을 완료 처리할 수 없습니다: {exc}") from exc

    def replace_gallery(self, gallery: str, entries) -> tuple[int, int]:
        """Atomically replace a gallery window after a complete network scan."""
        unique_entries = {}
        for entry in entries:
            post_id = int(entry.post_id)
            current = unique_entries.get(post_id)
            current_has_id = bool(current and current.user_id and current.user_id.strip())
            entry_has_id = bool(entry.user_id and entry.user_id.strip())
            if current is None or (not current_has_id and entry_has_id):
                unique_entries[post_id] = entry
        records = [
            (gallery, post_id, entry.user_id.strip())
            for post_id, entry in unique_entries.items()
            if entry.user_id and entry.user_id.strip()
        ]
        latest_post_id = max(unique_entries, default=0)
        try:
            with self.db:
                self.db.execute("DELETE FROM records WHERE gallery = ?", (gallery,))
                self.db.executemany(
                    "INSERT INTO records(gallery, post_id, user_id) VALUES (?, ?, ?)", records
                )
                self.db.execute(
                    """INSERT INTO collection_cursors(gallery, last_post_id) VALUES (?, ?)
                       ON CONFLICT(gallery) DO UPDATE SET
                       last_post_id=MAX(collection_cursors.last_post_id, excluded.last_post_id)""",
                    (gallery, latest_post_id),
                )
        except sqlite3.Error as exc:
            raise DCInsideError(f"로컬 식별 코드 DB를 갱신할 수 없습니다: {exc}") from exc
        return len(unique_entries), len(records)

    def collection_cursor(self, gallery: str) -> int | None:
        try:
            row = self.db.execute(
                "SELECT last_post_id FROM collection_cursors WHERE gallery = ?", (gallery,)
            ).fetchone()
            return int(row["last_post_id"]) if row is not None else None
        except sqlite3.Error as exc:
            raise DCInsideError(f"로컬 수집 기준점을 읽을 수 없습니다: {exc}") from exc

    def set_collection_cursor(self, gallery: str, post_id: int) -> None:
        if type(post_id) is not int or post_id < 0:
            raise DCInsideError("수집 기준 글번호가 올바르지 않습니다.")
        try:
            with self.db:
                self.db.execute(
                    """INSERT INTO collection_cursors(gallery, last_post_id) VALUES (?, ?)
                       ON CONFLICT(gallery) DO UPDATE SET
                       last_post_id=MAX(collection_cursors.last_post_id, excluded.last_post_id)""",
                    (gallery, post_id),
                )
        except sqlite3.Error as exc:
            raise DCInsideError(f"로컬 수집 기준점을 저장할 수 없습니다: {exc}") from exc

    def latest_stored_post_id(self, gallery: str) -> int | None:
        try:
            row = self.db.execute(
                "SELECT MAX(post_id) AS post_id FROM records WHERE gallery = ?", (gallery,)
            ).fetchone()
            return int(row["post_id"]) if row["post_id"] is not None else None
        except sqlite3.Error as exc:
            raise DCInsideError(f"저장된 최신 글번호를 읽을 수 없습니다: {exc}") from exc

    def append_gallery(self, gallery: str, entries, max_records: int) -> tuple[int, int, int, int]:
        """Add a complete newer window and trim oldest saved records to the configured cap."""
        if type(max_records) is not int or not 1 <= max_records <= MAX_REVIEW_POSTS:
            raise DCInsideError(f"저장 상한은 1~{MAX_REVIEW_POSTS:,} 사이여야 합니다.")
        unique_entries = {}
        for entry in entries:
            post_id = int(entry.post_id)
            current = unique_entries.get(post_id)
            current_has_id = bool(current and current.user_id and current.user_id.strip())
            entry_has_id = bool(entry.user_id and entry.user_id.strip())
            if current is None or (not current_has_id and entry_has_id):
                unique_entries[post_id] = entry
        records = [
            (gallery, post_id, entry.user_id.strip())
            for post_id, entry in unique_entries.items()
            if entry.user_id and entry.user_id.strip()
        ]
        if len(records) > max_records:
            records = sorted(records, key=lambda item: item[1], reverse=True)[:max_records]
        latest_post_id = max(unique_entries, default=None)
        try:
            with self.db:
                before = self.db.total_changes
                self.db.executemany(
                    "INSERT OR IGNORE INTO records(gallery, post_id, user_id) VALUES (?, ?, ?)", records
                )
                added = self.db.total_changes - before
                if latest_post_id is not None:
                    self.db.execute(
                        """INSERT INTO collection_cursors(gallery, last_post_id) VALUES (?, ?)
                           ON CONFLICT(gallery) DO UPDATE SET
                           last_post_id=MAX(collection_cursors.last_post_id, excluded.last_post_id)""",
                        (gallery, latest_post_id),
                    )
                count = self.db.execute(
                    "SELECT COUNT(*) AS count FROM records WHERE gallery = ?", (gallery,)
                ).fetchone()["count"]
                excess = max(0, int(count) - max_records)
                trimmed = 0
                if excess:
                    cursor = self.db.execute(
                        """DELETE FROM records WHERE gallery = ? AND post_id IN (
                               SELECT post_id FROM records WHERE gallery = ?
                               ORDER BY post_id ASC LIMIT ?
                           )""",
                        (gallery, gallery, excess),
                    )
                    trimmed = cursor.rowcount
                remaining = int(self.db.execute(
                    "SELECT COUNT(*) AS count FROM records WHERE gallery = ?", (gallery,)
                ).fetchone()["count"])
        except sqlite3.Error as exc:
            raise DCInsideError(f"로컬 식별 코드 DB를 증분 갱신할 수 없습니다: {exc}") from exc
        return len(unique_entries), added, trimmed, remaining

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

    def find_user(self, user_id: str, gallery: str | None = None) -> list[dict]:
        try:
            if gallery is None:
                rows = self.db.execute(
                    "SELECT gallery, post_id, user_id FROM records "
                    "WHERE user_id = ? ORDER BY gallery, post_id DESC",
                    (user_id,),
                )
            else:
                rows = self.db.execute(
                    "SELECT gallery, post_id, user_id FROM records "
                    "WHERE gallery = ? AND user_id = ? ORDER BY post_id DESC",
                    (gallery, user_id),
                )
            return [dict(row) for row in rows]
        except sqlite3.Error as exc:
            raise DCInsideError(f"저장된 식별 코드를 찾을 수 없습니다: {exc}") from exc

    def compare_gallery_ids(self, gallery1: str, gallery2: str, limit: int = 100) -> dict:
        try:
            total1 = int(self.db.execute(
                "SELECT COUNT(DISTINCT user_id) FROM records WHERE gallery = ?", (gallery1,)
            ).fetchone()[0])
            total2 = int(self.db.execute(
                "SELECT COUNT(DISTINCT user_id) FROM records WHERE gallery = ?", (gallery2,)
            ).fetchone()[0])
            common_count = int(self.db.execute(
                """SELECT COUNT(*) FROM (
                       SELECT DISTINCT a.user_id FROM records a
                       JOIN records b ON b.user_id = a.user_id
                       WHERE a.gallery = ? AND b.gallery = ?
                   )""",
                (gallery1, gallery2),
            ).fetchone()[0])

            def values(query: str, first: str, second: str) -> list[str]:
                return [row[0] for row in self.db.execute(query, (first, second, limit))]

            common = values(
                """SELECT DISTINCT a.user_id FROM records a
                   WHERE a.gallery = ? AND EXISTS (
                       SELECT 1 FROM records b WHERE b.gallery = ? AND b.user_id = a.user_id
                   ) ORDER BY a.user_id COLLATE NOCASE LIMIT ?""",
                gallery1,
                gallery2,
            )
            only1 = values(
                """SELECT DISTINCT a.user_id FROM records a
                   WHERE a.gallery = ? AND NOT EXISTS (
                       SELECT 1 FROM records b WHERE b.gallery = ? AND b.user_id = a.user_id
                   ) ORDER BY a.user_id COLLATE NOCASE LIMIT ?""",
                gallery1,
                gallery2,
            )
            only2 = values(
                """SELECT DISTINCT b.user_id FROM records b
                   WHERE b.gallery = ? AND NOT EXISTS (
                       SELECT 1 FROM records a WHERE a.gallery = ? AND a.user_id = b.user_id
                   ) ORDER BY b.user_id COLLATE NOCASE LIMIT ?""",
                gallery2,
                gallery1,
            )
            return {
                "gallery1": gallery1,
                "gallery2": gallery2,
                "counts": {
                    "common": common_count,
                    "only_gallery1": total1 - common_count,
                    "only_gallery2": total2 - common_count,
                },
                "common_ids": common,
                "only_gallery1_ids": only1,
                "only_gallery2_ids": only2,
                "limit_per_group": limit,
            }
        except sqlite3.Error as exc:
            raise DCInsideError(f"로컬 review 목록을 비교할 수 없습니다: {exc}") from exc

    def block_candidates(
        self, gallery_a: str, gallery_b: str, gallery_c: str, recent_posts: int,
    ) -> tuple[int, list[BlockCandidate]]:
        if type(recent_posts) is not int or not 1 <= recent_posts <= MAX_REVIEW_POSTS:
            raise DCInsideError(f"최신 글 범위는 1~{MAX_REVIEW_POSTS:,}개여야 합니다.")
        # Limit posts before grouping so several posts by one author still
        # count individually toward the gallery C window.
        query = """
            WITH recent AS MATERIALIZED (
                SELECT post_id, user_id
                FROM records WHERE gallery = ?
                ORDER BY post_id DESC LIMIT ?
            ), c_authors AS (
                SELECT user_id, MAX(post_id) AS post_c FROM recent GROUP BY user_id
            ), matched AS MATERIALIZED (
                SELECT c.*,
                    (SELECT MAX(a.post_id) FROM records AS a
                     WHERE a.gallery = ? AND a.user_id = c.user_id) AS post_a,
                    (SELECT MAX(b.post_id) FROM records AS b
                     WHERE b.gallery = ? AND b.user_id = c.user_id) AS post_b
                FROM c_authors AS c
            )
            SELECT m.user_id, m.post_a, m.post_b, m.post_c, counts.post_count
            FROM (SELECT COUNT(*) AS post_count FROM recent) AS counts
            LEFT JOIN matched AS m ON m.post_a IS NOT NULL AND m.post_b IS NOT NULL
            ORDER BY m.post_c DESC
        """
        try:
            rows = self.db.execute(query, (gallery_c, recent_posts, gallery_a, gallery_b))
            first = rows.fetchone()
            if first["user_id"] is None:
                return first["post_count"], []
            candidates = [BlockCandidate(first["user_id"], first["post_a"], first["post_b"], first["post_c"])]
            candidates.extend(BlockCandidate(row["user_id"], row["post_a"], row["post_b"], row["post_c"]) for row in rows)
            return first["post_count"], candidates
        except sqlite3.Error as exc:
            raise DCInsideError(f"로컬 review 차단 후보를 읽을 수 없습니다: {exc}") from exc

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
