"""Collection operations shared by the console and the desktop administrator."""

from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path

from .client import Client, validate_gallery
from .errors import DCInsideError
from .review_db import MAX_REVIEW_POSTS, ReviewStore, default_db_path


class CollectionBusy(DCInsideError):
    """Another process holds the collection lock."""


@contextmanager
def collection_lock(db, gallery):
    validate_gallery(gallery)
    path = (Path(db) if db is not None else default_db_path()).resolve()
    name = sha256(os.path.normcase(str(path)).encode("utf-8") + b"\0" + gallery.encode("ascii")).hexdigest()[:32]
    lock_dir = path.parent / ".review-locks"
    try:
        lock_dir.mkdir(parents=True, exist_ok=True)
        handle = (lock_dir / name).open("a+b")
    except OSError as exc:
        raise DCInsideError(f"review 수집 잠금을 열 수 없습니다: {exc}") from None
    with handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise CollectionBusy(f"{gallery}의 review 수집이 다른 작업에서 실행 중입니다.") from None
        # Closing the handle also releases the operating system lock after a crash.
        yield


def update_review(db, gallery, max_posts, *, incremental=False, skip_errors=False,
                  progress=lambda _message: None, cancel=None, client_factory=Client):
    with collection_lock(db, gallery), ReviewStore(db) as store:
        pending = store.review_update_progress(gallery)
        if incremental and pending:
            raise DCInsideError(f"{gallery}의 전체 수집 체크포인트가 있습니다. 수집 재개를 먼저 실행하세요.")
        cursor = store.collection_cursor(gallery)
        if cursor is None:
            cursor = store.latest_stored_post_id(gallery)
        with client_factory() as client:
            client.cancel_event = cancel
            if incremental and cursor is not None:
                # A post-number gap is not a count. Only show the observed count.
                client.progress = lambda message: progress(message.split("/")[0] + "개 확인")
                entries = client.review_entries_after(gallery, cursor, max_entries=MAX_REVIEW_POSTS, max_pages=50_000)
                if cancel is not None and cancel.is_set():
                    raise DCInsideError("수집을 중지했습니다.")
                scanned, added, trimmed, stored = store.append_gallery(gallery, entries, max_posts)
                return dict(mode="incremental", scanned=scanned, added=added, trimmed=trimmed,
                            stored=stored, cursor=store.collection_cursor(gallery) or cursor)
            state = store.begin_review_update(gallery, max_posts)
            client.progress = progress
            client.review_entries(
                gallery, limit=state["max_posts"], start_page=state["next_page"],
                initial_count=state["scanned"], skip_page_errors=skip_errors,
                on_page=lambda page, entries, skipped, fallbacks: store.save_review_page(
                    gallery, page, entries, skipped_page=skipped, title_fallbacks=fallbacks,
                ),
            )
            if cancel is not None and cancel.is_set():
                raise DCInsideError("수집을 중지했습니다. 완료한 페이지는 체크포인트에 저장됐습니다.")
        result = store.finish_review_update(gallery)
        return {**result, "mode": "baseline" if incremental else "replace", "resumed": state["resumed"]}


def compare_review(db, source, target, *, count, progress, cancel, watch=False, client_factory=Client):
    validate_gallery(source)
    validate_gallery(target)
    if source == target:
        raise DCInsideError("비교할 갤러리는 서로 달라야 합니다.")
    with ReviewStore(db) as store, client_factory() as client:
        client.cancel_event = cancel
        client.progress = progress
        if watch:
            cursor = store.watch_cursor(source, target)
            if cursor is None:
                entries = client.review_entries(target, limit=1)
                store.set_watch_cursor(source, target, max((entry.post_id for entry in entries), default=0))
                return []
            entries = client.review_entries_after(target, cursor)
        else:
            entries = client.review_entries(target, limit=count)
        if cancel is not None and cancel.is_set():
            raise DCInsideError("비교를 중지했습니다.")
        grouped = {}
        missing = set()
        seen = set()
        for entry in entries:
            uid = (entry.user_id or "").strip()
            if not uid or uid in missing or entry.post_id in seen:
                continue
            if uid not in grouped:
                source_posts = store.for_user(source, uid)
                if not source_posts:
                    missing.add(uid)
                    continue
                grouped[uid] = dict(user_id=uid, source_gallery=source,
                                    source_post_ids=[r["post_id"] for r in source_posts],
                                    target_gallery=target, target_posts=[])
            grouped[uid]["target_posts"].append(dict(post_id=entry.post_id, title=entry.title))
            seen.add(entry.post_id)
        if watch and entries:
            store.set_watch_cursor(source, target, max(cursor, *(entry.post_id for entry in entries)))
        return list(grouped.values())
