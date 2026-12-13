"""New-post monitoring, periodic comment scans, and automatic manager actions."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from hashlib import sha256
from itertools import islice
import json
from math import ceil
import os
from pathlib import Path
from queue import SimpleQueue
import re
import sqlite3
from threading import Event, Lock
import time
from urllib.parse import urlsplit

from PIL import Image
import requests

from .admin_moderation import _submit_posts, _validate_page
from .ai_action_log import ActionDetails, ActionLog, action_message
from .ai_admin import DEFAULT_GALLERY, LAN_MODEL, LLAMA_API, LLAMA_KEY_ENV, PUBLIC_ID, SOURCE_GALLERY, WATCH_OVERLAP_POSTS
from .ai_admin import LocalModel, model_image, model_jpeg, readable, review_priority
from .ai_gif import frame_sheet, gif_samples
from .ai_photo import PHOTO_FIELDS, classify_photo, finding_for
from .ai_runtime import LOCAL_MODEL, SharedLlama
from .blocked_dccons import BLOCKED_ICON_HASHES, BLOCKED_PACKAGES
from .client import BoardReadGate, Client, USER_AGENT, validate_gallery
from .errors import DCInsideError, EndOfGalleryError
from .moderation import (
    COMMENT_DELETE, FRESH_PAGE_HEADERS, REDIRECTS, BlockSubmissionUnknown, ModerationTargetUnavailable,
    _cached_login, _check_gallery_type, _gallery_csrf, _is_currently_blocked, _login, _post_block_fields,
    _request, _submit_block, open_block_session, validate_block_reason,
)
from .parsing import parse_entries, parse_post, soup_of
from .review_db import default_db_path
from .review_service import CollectionBusy, collection_lock
from .windows_notifications import WindowsNotifier

PAGE_COUNT = 5
READ_WORKERS = 4
COMMENT_FAILURE_LIMIT = READ_WORKERS * 2
POLICIES = {
    "feces_photo": ("31d", "혐짤 감지 - 오인사격시 호출벨로"),
    "projectnike": ("31d", "승니갤 이용"),
    "blocked_dccon": ("7d", "금지 디시콘 사용"),
}
MINOR_VIEW = "https://gall.dcinside.com/mgallery/board/view/"


def verified_icons(comment):
    """Accept catalog codes from official DCcon CDN URLs, including double and video icons."""
    for icon in comment["dccons"]:
        code = icon.get("code")
        try:
            location = urlsplit(icon["url"])
            host = location.hostname or ""
        except ValueError:
            continue
        if (not code or not code.isascii() or location.scheme not in ("", "https", "http") or location.username is not None
                or not re.fullmatch(r"dcimg[0-9]*\.dcinside\.com", host) or location.path != "/dccon.php"):
            continue
        package = BLOCKED_ICON_HASHES.get(sha256(code.encode("ascii")).hexdigest())
        if package:
            yield package, icon


def banned_icons(comment):
    return {package for package, _ in verified_icons(comment)}


def icon_labels(comment, packages, client, referer):
    labels = []
    for package, icon in verified_icons(comment):
        if packages and package not in packages:
            continue
        code = icon["code"]
        name = readable(icon.get("name") or "")
        identifier = icon.get("id")
        if not name and client is not None:
            try:
                info = client.resolve_dccon(code, referer)
            except (DCInsideError, OSError):
                info = None
            if isinstance(info, dict) and info.get("package_id") == package:
                name = readable(info.get("name") or "")
                identifier = info.get("id") or identifier
        item = name[:48] or (f"ID {identifier}" if identifier else f"코드 {code[-12:]}")
        label = f"({BLOCKED_PACKAGES[package]}/{item})"
        if label not in labels:
            labels.append(label)
    return tuple(labels)


def attached_images(post):
    return tuple(dict.fromkeys(block["url"] for block in post["content_blocks"]
                              if block["type"] == "image" and block.get("kind") != "dccon"))


class MediaReview:
    def __init__(self, client, model=None, *, start_model=None, classifier=classify_photo):
        self.classifier = classifier
        self.client = client
        self.model = model
        self.start_model = start_model
        self.start_retry_at = 0
        self.classify = lru_cache(maxsize=1024)(self.classify)

    def activity(self, uid):
        from .ai_admin import public_activity
        if not uid or not PUBLIC_ID.fullmatch(uid):
            return None
        try:
            response = self.client.read_gate.request(
                self.client.session, "GET", f"https://gallog.dcinside.com/{uid}",
                timeout=(4, 8), allow_redirects=False)
            if response.status_code == 200 and not response.headers.get("cf-mitigated"):
                response.encoding = "utf-8"
                return public_activity(response.text)
        except (requests.RequestException, DCInsideError):
            pass
        return None

    def classify(self, referer, url):
        if self.model is None:
            if time.monotonic() < self.start_retry_at:
                raise DCInsideError("배설물 판정 모델 재시작 대기 중입니다.")
            try:
                self.model = self.start_model()
            except (DCInsideError, OSError) as exc:
                self.start_retry_at = time.monotonic() + 60
                raise DCInsideError(f"배설물 판정 모델 시작 실패 · {exc}") from None
        data = self.client.image(url, referer)
        if data.startswith((b"GIF87a", b"GIF89a")):
            frames, _ = gif_samples(data)
            picture = model_jpeg(frame_sheet([frames]))
        else:
            picture = model_image(data, max_side=1024, jpeg_quality=93)
        return self.classifier(self.model, picture)


class Manager:
    def __init__(self, session, gallery, log, *, notify=None, stopping=None):
        self.session = session
        self.gallery = gallery
        self.log = log
        self.client = Client(session)
        self.notify = notify
        self.stopping = stopping
        self.lock = Lock()

    def live_page(self, post_id, *, require_manager_template=True):
        query = {"id": self.gallery, "no": post_id}
        page = _request(self.session, "GET", MINOR_VIEW, params=query, headers=FRESH_PAGE_HEADERS,
                        context="AI 관리자 관리 대상 확인")
        _validate_page(page, MINOR_VIEW, query)
        soup = soup_of(page.text)
        _check_gallery_type(soup, "M", allow_missing=True)
        if require_manager_template and soup.select_one('script[id="minor_manager_checkbox-tmpl"]') is None:
            raise DCInsideError("대상 글에서 매니저 관리 메뉴를 확인하지 못했습니다.")
        return page, soup, parse_post(page.text, self.gallery, post_id, public_signals=True)

    def write(self, post_id, kind, targets, send):
        if self.stopping is not None and self.stopping.is_set():
            return (), "검사 중단"
        claimed = self.log.claim(post_id, kind, targets)
        if not claimed:
            return (), "기존 전송 기록 있음"
        try:
            message = send(claimed)
        except (KeyboardInterrupt, BlockSubmissionUnknown) as exc:
            self.log.record(post_id, kind, claimed, "unknown", str(exc) or "중단됨")
            raise
        except DCInsideError as exc:
            self.log.record(post_id, kind, claimed, "rejected", str(exc))
            raise
        self.log.record(post_id, kind, claimed, "confirmed", message)
        if self.notify:
            for target in claimed:
                self.notify({"gallery": self.gallery, "post_id": post_id, "kind": kind, "target_id": target,
                             "state": "confirmed", "result": message, **asdict(targets[target]),
                             "block_status": "confirmed" if targets[target].block_days else targets[target].block_status})
        return tuple(claimed), message

    def moderate_comments(self, post_id, candidates):
        pending = {key: value for key, value in candidates.items() if not self.log.previous(post_id, "comment", key)}
        if not pending:
            return (), (), "기존 전송 기록 있음"
        page, soup, post = self.live_page(post_id)
        if soup.select_one('script[id="minor_manager_commment_del_btn-tmpl"]') is None:
            raise DCInsideError("댓글 삭제 메뉴를 확인하지 못했습니다.")
        comments = self.client.comments_on_page(self.gallery, post_id, page, post["comment_count"],
                                               resolve_dccons=False, strict=True)
        current = {}
        for comment in comments:
            key = comment["comment_id"]
            if key and (cid := int(key)) in pending:
                packages, uid = pending[cid]
                if comment["user_id"] == uid and banned_icons(comment) & packages:
                    current[cid] = (uid, comment["author"])
        if not current:
            return (), (), "댓글 없음 또는 확인한 작성자·디시콘과 달라짐"
        csrf = _gallery_csrf(self.session)

        def submit(ids):
            try:
                response = _request(self.session, "POST", COMMENT_DELETE, delete_comment=True,
                                    headers={"Referer": page.url, "Origin": "https://gall.dcinside.com",
                                             "X-Requested-With": "XMLHttpRequest"},
                                    data={"ci_t": csrf, "id": self.gallery, "_GALLTYPE_": "M",
                                          "pno": post_id, "cmt_nos[]": ids}, context="금지 디시콘 댓글 삭제")
                payload = response.json() if response.status_code not in REDIRECTS else None
            except (DCInsideError, ValueError):
                payload = None
            if isinstance(payload, dict) and payload.get("result") in (False, "fail", "failed", "error", "false"):
                raise DCInsideError("서버가 댓글 삭제를 거절했습니다.")
            try:
                after_page, _, after = self.live_page(post_id)
                remaining = self.client.comments_on_page(self.gallery, post_id, after_page, after["comment_count"],
                                                         resolve_dccons=False, strict=True)
            except DCInsideError:
                remaining = None
            expected = {str(cid) for cid in ids}
            if remaining is None or any(
                item["comment_id"] in expected and item["dccons"] for item in remaining
            ):
                raise BlockSubmissionUnknown("댓글 삭제 결과를 확인할 수 없습니다. 관리 내역을 확인하세요.")
            return "댓글 삭제 확인"

        completed, blocked, delete_only = [], [], []
        checked_accounts = set()
        duration, reason = POLICIES["blocked_dccon"]
        for cid, (uid, nickname) in current.items():
            already_checked = uid in checked_accounts
            active = bool(uid and not already_checked and _is_currently_blocked(self.session, self.gallery, uid))
            if not uid or already_checked or active:
                status = "duplicate" if already_checked else "active" if active else "no_id"
                delete_only.append((cid, ActionDetails(post.get("title", ""), page.url, uid, nickname, reason, None, status)))
            else:
                if soup.select_one('script[id="minor_block_pop-tmpl"]') is None:
                    raise DCInsideError("댓글 차단 메뉴를 확인하지 못했습니다.")
                # The site's comment action sends the comment number in nos[] and its post in parent.
                fields = _post_block_fields(self.gallery, csrf, cid, duration, reason, delete=True)
                fields["parent"] = post_id
                info = ActionDetails(post.get("title", ""), page.url, uid, nickname, reason, 7, "requested")

                def submit_block(_ids, fields=fields):
                    _submit_block(self.session, page.url, fields, from_post=True)
                    return "댓글 삭제·7일 차단 성공 응답"

                ids, _ = self.write(post_id, "comment", {cid: info}, submit_block)
                completed.extend(ids)
                blocked.extend(ids)
            if uid:
                checked_accounts.add(uid)
        for offset in range(0, len(delete_only), 20):
            ids, _ = self.write(post_id, "comment", dict(delete_only[offset:offset + 20]), submit)
            completed.extend(ids)
        return tuple(completed), tuple(blocked), f"댓글 삭제 {len(completed)}건 · 7일 차단 성공 응답 {len(blocked)}건"

    def remove_post(self, scanned, rule, evidence):
        post_id = scanned["post_id"]
        if self.log.previous(post_id, "post", 0):
            return (), "기존 전송 기록 있음"
        page, soup, current = self.live_page(post_id)
        uid = scanned["user_id"]
        if not scanned["time"] or uid != current["user_id"] or scanned["time"] != current["time"]:
            return (), "작성자 또는 작성 시간이 달라져 보류"
        if rule == "feces_photo" and evidence not in attached_images(current):
            return (), "첨부가 달라져 보류"
        if soup.select_one(f'tr[data-no="{post_id}"][data-type="icon_notice"], '
                           f'tr[data-no="{post_id}"][data-type="icon_slow"]') is not None:
            return (), "공지·고정글 삭제 보류"
        duration, reason = POLICIES[rule]
        active = bool(uid and PUBLIC_ID.fullmatch(uid) and _is_currently_blocked(self.session, self.gallery, uid))
        can_block = bool(uid and PUBLIC_ID.fullmatch(uid) and not active)
        if can_block:
            fields = _post_block_fields(self.gallery, _gallery_csrf(self.session), post_id,
                                        duration, validate_block_reason(reason), delete=True)

        def submit(_ids):
            if can_block:
                _submit_block(self.session, page.url, fields, from_post=True)
                return f"삭제·차단 성공 응답 ({duration})"
            _submit_posts(self.session, self.gallery, (post_id,), "minor", delete=True)
            return "삭제 성공 응답 · 기존 차단 유지" if active else "삭제 성공 응답 · 공개 식별 코드 없음"

        status = "requested" if can_block else "active" if active else "no_id"
        details = ActionDetails(current["title"], page.url, uid, current.get("author"), reason,
                                int(duration[:-1]) if can_block else None, status)
        return self.write(post_id, "post", {0: details}, submit)


@dataclass
class Scan:
    post_id: int
    post: dict | None = None
    comments: list | None = None
    error: str | None = None
    protected: bool = False


def read_target(client, gallery, post_id, protected, *, check_comments=True):
    scan = Scan(post_id, protected=protected)
    try:
        page = client._page(gallery, "view", no=post_id)
        scan.post = parse_post(page.text, gallery, post_id, public_signals=True)
        scan.post["source_url"] = page.url
        if check_comments:
            scan.comments = client.comments_on_page(gallery, post_id, page, scan.post["comment_count"],
                                                    resolve_dccons=False, strict=True)
    except DCInsideError as exc:
        scan.error = str(exc)
    return scan


def targets(client, gallery, post_id, pages=PAGE_COUNT, *, with_counts=False):
    if post_id:
        return {post_id: False}
    by_id = {}
    for page in range(1, pages + 1):
        try:
            response = client._page(gallery, "lists", page=page)
        except EndOfGalleryError:
            break
        for entry in parse_entries(response.text, gallery, page, tolerate_missing_titles=True):
            protected = entry.is_notice or entry.row_kind == "icon_slow"
            if with_counts:
                previous = by_id.get(entry.post_id)
                if previous is None or protected:
                    by_id[entry.post_id] = (protected, entry.comment_count)
            else:
                by_id[entry.post_id] = by_id.get(entry.post_id, False) or protected
    return by_id


class CommentScanInterrupted(DCInsideError):
    def __init__(self, message, matches):
        super().__init__(message)
        self.matches = matches


def review_cycle(pool, readers, gallery, requested, has_history, media, manager, emit, seen,
                 *, scan_posts=True, scan_comments=True, summary=True, stopping=None):
    counts = Counter()
    matches = set()
    periodic_comments = scan_comments and not scan_posts
    consecutive_errors = 0
    last_error = None

    def read(target):
        if stopping is not None and stopping.is_set():
            return Scan(target[0])
        reader = readers.get()
        try:
            return read_target(reader, gallery, *target, check_comments=scan_comments)
        finally:
            readers.put(reader)

    def found(scan, rule, *, comment_id=None, detail, url):
        key = (scan.post_id, rule, comment_id)
        matches.add(key)
        if key not in seen:
            emit("match", detail, post_id=scan.post_id, rule=rule, comment_id=comment_id, url=url)

    def apply_comments(post_id, comments, url):
        if not comments:
            return
        with manager.lock:
            if stopping is not None and stopping.is_set():
                return
            try:
                done, blocked, message = manager.moderate_comments(post_id, comments)
            except ModerationTargetUnavailable as exc:
                emit("hold", str(exc), post_id=post_id, url=url)
                return
            except (DCInsideError, sqlite3.Error):
                if stopping is not None:
                    stopping.set()
                raise
        counts["comment_actions"] += len(done)
        counts["comment_blocks"] += len(blocked)
        if not done and message != "기존 전송 기록 있음":
            emit("hold", message, post_id=post_id, url=url)

    def batches():
        items = iter(requested.items())
        while batch := tuple(islice(items, READ_WORKERS)):
            if stopping is not None and stopping.is_set():
                break
            yield from pool.map(read, batch) if pool is not None else map(read, batch)

    results = batches() if periodic_comments else (pool.map(read, requested.items()) if pool is not None
                                                    else map(read, requested.items()))
    for scan in results:
        if stopping is not None and stopping.is_set():
            break
        if scan.error:
            counts["held"] += 1
            if periodic_comments:
                last_error = scan.error
                consecutive_errors += 1
                if consecutive_errors >= COMMENT_FAILURE_LIMIT:
                    break
            else:
                emit("hold", scan.error, post_id=scan.post_id)
        else:
            consecutive_errors = 0
        post = scan.post
        if post is None:
            continue
        counts["posts"] += 1
        url = post["source_url"]
        comments = {}
        for comment in (scan.comments or ()) if scan_comments else ():
            counts["comments"] += 1
            packages = banned_icons(comment)
            if packages and comment["comment_id"]:
                cid = int(comment["comment_id"])
                uid = comment["user_id"]
                comments[cid] = (packages, uid)
                names = ", ".join(BLOCKED_PACKAGES[package] for package in sorted(packages))
                action = "삭제 및 7일 차단" if uid else "삭제 대상 · 공개 식별 코드 없음"
                found(scan, "blocked_dccon", comment_id=cid, detail=f"금지 디시콘 댓글 {cid} · {names} · {action}", url=url)

        rule, evidence = None, None
        uid = post["user_id"]
        if scan_posts and uid and PUBLIC_ID.fullmatch(uid) and has_history(uid):
            rule = "projectnike"
        images = attached_images(post) if scan_posts and media is not None and not scan.protected else ()
        for attachment in images:
            if stopping is not None and stopping.is_set():
                break
            try:
                finding = finding_for(media.classify(url, attachment), "feces_photo")
                if finding is True:
                    rule, evidence = "feces_photo", attachment
                    break
                if finding is None:
                    counts["media_held"] += 1
            except (DCInsideError, OSError, ValueError, Image.DecompressionBombWarning, Image.DecompressionBombError) as exc:
                counts["media_held"] += 1
                if counts["media_held"] == 1:
                    emit("hold", f"첨부 검사 보류 · {exc}", post_id=scan.post_id)
        waiting = {}
        apply_post = manager and rule and not scan.protected
        if manager:
            if apply_post and uid:
                waiting = {cid: match for cid, match in comments.items() if match[1] == uid}
            # A post deletion would make another user's offending comment unavailable for moderation.
            apply_comments(scan.post_id, {cid: match for cid, match in comments.items() if cid not in waiting}, url)
        if rule:
            duration, reason = POLICIES[rule]
            detail = f"{reason} · 삭제 및 {duration[:-1]}일 차단"
            if scan.protected:
                detail += " · 공지·고정글 처리 보류"
            elif not uid or not PUBLIC_ID.fullmatch(uid):
                detail = f"{reason} · 삭제 대상 · 공개 식별 코드 없음"
            found(scan, rule, detail=detail, url=url)
            if apply_post:
                with manager.lock:
                    if stopping is not None and stopping.is_set():
                        break
                    try:
                        done, message = manager.remove_post(post, rule, evidence)
                    except ModerationTargetUnavailable as exc:
                        emit("hold", str(exc), post_id=scan.post_id, url=url)
                        continue
                    except (DCInsideError, sqlite3.Error):
                        if stopping is not None:
                            stopping.set()
                        raise
                removed = bool(done)
                counts["post_actions"] += removed
                if not removed and message != "기존 전송 기록 있음":
                    emit("hold", message, post_id=scan.post_id, rule=rule, url=url)
                if not removed:
                    apply_comments(scan.post_id, waiting, url)

    if summary:
        detail = f"글 {counts['posts']}/{len(requested)}개 · 댓글 {counts['comments']}개 · 일치 {len(matches)}건"
        if scan_posts:
            detail += f" · 게시글 처리 {counts['post_actions']}건 · 첨부 보류 {counts['media_held']}건"
        if not scan_comments:
            detail = f"글 {counts['posts']}/{len(requested)}개 · 일치 {len(matches)}건 · 게시글 처리 {counts['post_actions']}건 · 첨부 보류 {counts['media_held']}건"
        comment_actions = (f" · 댓글 삭제 {counts['comment_actions']}건 · 댓글 작성자 차단 {counts['comment_blocks']}건"
                           if scan_comments else "")
        emit("summary", detail + comment_actions + f" · 조회 보류 {counts['held']}건",
             scan=("combined" if scan_comments else "posts") if scan_posts else "comments",
             checked_posts=counts["posts"], requested_posts=len(requested), checked_comments=counts["comments"],
             matches=len(matches), holds=counts["held"], media_holds=counts["media_held"],
             post_actions=counts["post_actions"], comment_actions=counts["comment_actions"], comment_blocks=counts["comment_blocks"])
    if consecutive_errors >= COMMENT_FAILURE_LIMIT:
        raise CommentScanInterrupted(f"댓글 조회가 {consecutive_errors}건 연속 실패 · 최근 오류 {last_error}", matches)
    return matches, bool(counts["held"] or counts["media_held"])


def scan_periodically(client, gallery, interval, scan, emit, stopping):
    seen = set()
    failures = 0
    while not stopping.is_set():
        started = time.monotonic()
        try:
            requested = targets(client, gallery, None)
        except DCInsideError as exc:
            error = f"댓글 목록 조회 · {exc}"
        else:
            try:
                seen, _ = scan(requested, seen)
            except CommentScanInterrupted as exc:
                seen |= exc.matches
                error = str(exc)
            else:
                failures = 0
                stopping.wait(max(0, interval - (time.monotonic() - started)))
                continue
        failures += 1
        delay = max(interval, min(300, 30 * 2 ** min(failures - 1, 4)))
        emit("hold", f"{error} · {delay}초 후 댓글 검사 재시도")
        stopping.wait(delay)


class CommentWatch:
    """Keep counts separately from comment IDs. Yield after each network unit."""

    def __init__(self, rows):
        self.initial = max((row.post_id for row in rows if not row.is_notice), default=0)
        self.cache = {row.post_id: (row.comment_count, set()) for row in rows if not row.is_notice}

    def cycle(self, reader, runner, gallery, pages, first):
        seen = set()
        for page in range(1, pages + 1):
            if page == 1:
                rows = first
            else:
                try:
                    response = reader._page(gallery, "lists", page=page)
                except EndOfGalleryError:
                    break
                rows = parse_entries(response.text, gallery, page, tolerate_missing_titles=True)
                yield
            if not rows:
                break
            for row in rows:
                pid, count = row.post_id, row.comment_count
                if pid in seen or row.is_notice or row.row_kind in {"icon_notice", "icon_slow"}:
                    continue
                seen.add(pid)
                if pid not in self.cache and pid <= self.initial:
                    # An older page seen for the first time is a baseline, not a new event.
                    self.cache[pid] = (count, set())
                    continue
                previous, known = self.cache.get(pid, (0, set()))
                if count == 0:
                    self.cache[pid] = (0, set())
                    continue
                if count is not None and count == previous:
                    continue
                runner.seen_comments = known
                ok, identifiers = runner.process(reader, pid, False, posts=False, comments=True, monitor=True)
                runner.poll_decisions()
                if not ok:
                    return False
                self.cache[pid] = (count, identifiers)
                yield
        self.cache = {pid: value for pid, value in self.cache.items() if pid in seen}
        return True


def watch_new_posts(client, gallery, interval, enqueue, check_workers, emit, stopping, *, on_listing=None):
    initial = cursor = None
    submitted = set()
    failures = 0
    while not stopping.is_set():
        started = time.monotonic()
        try:
            if initial is None:
                first = client.watch_first_page(gallery)
                initial = cursor = max((entry.post_id for entry in first if not entry.is_notice), default=0)
                entries = ()
            else:
                entries = client.review_entries_after(gallery, cursor,
                                                      overlap_after_post_id=max(initial, cursor - WATCH_OVERLAP_POSTS))
        except DCInsideError as exc:
            if stopping.is_set():
                return
            if on_listing:
                on_listing(False)
            check_workers()
            failures += 1
            delay = max(interval, min(60, 2 ** min(failures, 6)))
            gate = getattr(client, "read_gate", None)
            if isinstance(gate, BoardReadGate):
                delay = max(delay, ceil(gate.remaining()))
            if failures == 1 or failures % 5 == 0:
                emit("hold", f"새 글 목록 조회 · {exc} · {delay}초 후 재시도")
            stopping.wait(delay)
            continue
        failures = 0
        if on_listing:
            on_listing(True)
        for entry in sorted(entries, key=review_priority):
            if entry.is_notice or entry.post_id <= initial:
                continue
            if entry.post_id not in submitted:
                enqueue(entry)
                submitted.add(entry.post_id)
            cursor = max(cursor, entry.post_id)
        submitted = {pid for pid in submitted if pid > max(initial, cursor - WATCH_OVERLAP_POSTS)}
        check_workers()
        stopping.wait(max(0, interval - (time.monotonic() - started)))


def history_rows(path, gallery, limit):
    try:
        if path.is_file():
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
                rows = ActionLog(db, gallery, initialize=False).latest(limit)
        else:
            rows = []
    except (OSError, sqlite3.Error) as exc:
        raise DCInsideError(f"자동 조치 기록을 읽을 수 없습니다 · {exc}") from None
    return rows


def show_history(path, gallery, limit, output_json):
    rows = history_rows(path, gallery, limit)
    if not rows and not output_json:
        print(f"{gallery} 갤러리의 자동 조치 기록이 없습니다.")
    for row in rows:
        recorded = datetime.fromisoformat(row.get("finished") or row["recorded"]).replace(tzinfo=timezone.utc)
        local_stamp = recorded.astimezone(timezone(timedelta(hours=9)))
        if output_json:
            print(json.dumps({**row, "timestamp": local_stamp.isoformat(timespec="seconds")}, ensure_ascii=False))
        else:
            print(f"{local_stamp:%Y-%m-%d %H:%M:%S} · {readable(action_message(row))}")
    return 0


def run(args, *, profile=None, stopping=None, sink=None, decisions=None):
    from dataclasses import replace

    from .ai_rule_runner import RuleRunner
    from .ai_rules import load, validate

    gallery = args.gallery_option or args.gallery or DEFAULT_GALLERY
    validate_gallery(gallery)
    log_path = default_db_path().with_name("ai-admin-actions.sqlite3")
    if args.history is not None:
        return show_history(log_path, gallery, args.history, args.json)
    if args.apply and gallery == SOURCE_GALLERY:
        raise DCInsideError("이력 대조의 원본 갤러리에서는 자동 조치를 실행할 수 없습니다.")
    profile = profile if profile is not None else load(gallery)
    backend = args.backend or ("lan" if args.model else profile.backend)
    model_name = args.model or (profile.model if backend == "lan" else "")
    profile = validate(replace(profile, backend=backend, model=model_name,
                               post_interval=args.post_interval or profile.post_interval,
                               comment_interval=args.interval or profile.comment_interval))
    new_only = getattr(args, "new_only", False) and not (args.post or args.once)
    if new_only:
        profile = replace(profile, comments=False)
    notifier = WindowsNotifier() if os.name == "nt" and not (args.no_toast or args.silent or args.json) else None
    stopping = stopping if stopping is not None else Event()
    toasts = None
    stats = Counter()
    output_lock = Lock()
    prefixes = {"match": "감지", "applied": "반영", "hold": "보류", "summary": "요약", "start": "시작",
                "approval": "승인", "decision": "검토"}

    def emit(event, detail, *, toast=None, **fields):
        with output_lock:
            report(event, detail, toast, fields)

    def report(event, detail, toast, fields):
        if event == "scanned":
            stats["posts"] += bool(fields["post_scan"])
            stats["comments"] += fields["comments"]
        if event in ("match", "applied", "hold", "approval"):
            stats[event] += 1
        if sink:
            sink(dict(fields, event=event, gallery=gallery, detail=detail, totals=dict(stats)))
        elif event not in {"scanned", "queue", "progress"}:
            if args.json:
                print(json.dumps(dict(fields, event=event, gallery=gallery, detail=detail), ensure_ascii=False), flush=True)
            else:
                target = f" #{fields['post_id']} ·" if "post_id" in fields and event != "applied" else ""
                print(f"[{prefixes[event]}]{target} {readable(detail)}", flush=True)
        if (toasts and fields.get("toast_enabled", True)
            and (event == "applied" or (event == "match" and (not args.apply or fields["mode"] != "immediate")))):
            toasts.submit(notifier.send, f"{gallery} #{fields['post_id']}", readable(toast or detail), fields.get("url"))

    def report_action(row):
        emit("applied", action_message(row), toast=action_message(row, include_title=False),
             toast_enabled=manager.notify_rule, **row)

    with ExitStack() as stack:
        if notifier:
            stack.callback(notifier.close)
            toasts = stack.enter_context(ThreadPoolExecutor(max_workers=1))
        gate = BoardReadGate(stopping)
        client = stack.enter_context(Client(timeout=12, cancel_event=stopping, read_gate=gate))
        reader = stack.enter_context(Client(timeout=12, cancel_event=stopping, read_gate=gate))
        manager = None
        if args.apply:
            try:
                stack.enter_context(collection_lock(log_path, gallery))
            except CollectionBusy:
                raise DCInsideError(f"{gallery} 갤러리에서 이미 자동 조치가 실행 중입니다.") from None
            if os.name == "nt":
                _, saved = _cached_login(None, silent=True)
                credentials = saved.credentials
            else:
                credentials = getattr(args, "session_credentials", None)
                if credentials is None:
                    raise DCInsideError("파이의 관리 모드로 다시 시작해 세션용 계정을 입력하세요.")
            session = stack.enter_context(requests.Session())
            session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "ko-KR"})
            _login(session, credentials)
            log_path.parent.mkdir(parents=True, exist_ok=True)
            journal = stack.enter_context(closing(sqlite3.connect(log_path, timeout=10, check_same_thread=False)))
            manager = Manager(session, gallery, ActionLog(journal, gallery), notify=report_action, stopping=stopping)

        db_path = (Path(args.db) if args.db else default_db_path()).resolve()
        db = None
        scopes = profile.for_scope("post") + (profile.for_scope("comment") if profile.comments else ())
        if any(item.field == "history" for rule in scopes for item in rule.conditions):
            try:
                db = stack.enter_context(closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=5,
                                                                check_same_thread=False)))
                db.execute("SELECT 1 FROM records LIMIT 1")
            except sqlite3.Error:
                db = None
                emit("hold", "Review DB를 읽을 수 없습니다. 작성 이력 조건을 보류합니다.")

        runtime = stack.enter_context(ExitStack())

        def start_model():
            local = profile.backend == "local"
            with ExitStack() as startup:
                engine = SharedLlama() if local else None
                session = startup.enter_context(requests.Session())
                session.trust_env = False
                if engine:
                    startup.callback(engine.close)
                    engine.start()
                key = engine.key if engine else os.environ.get(LLAMA_KEY_ENV, "").strip()
                if key:
                    session.headers["Authorization"] = f"Bearer {key}"
                model = LocalModel(session, profile.model or (LOCAL_MODEL if local else LAN_MODEL),
                                   api=engine.api if engine else LLAMA_API,
                                   request_timeout=(3, 90 if local else getattr(args, 'lan_read_timeout', 90)))
                model.check_ready()
                runtime.enter_context(startup.pop_all())
                return model

        if args.rules_only:
            profile = replace(profile, rules=tuple(rule for rule in profile.rules
                                                   if all(item.field not in PHOTO_FIELDS for item in rule.conditions)))
        media = MediaReview(reader, start_model=None if args.rules_only else start_model)
        runner = RuleRunner(gallery, profile, db, media, manager, emit, stopping, decisions)
        post_scan = bool(profile.for_scope("post"))
        comment_scan = profile.comments and bool(profile.for_scope("comment"))
        mode = "실제 적용" if manager else "감지 미리보기"
        scope = (f"글 #{args.post} 1회" if args.post else f"최신 {PAGE_COUNT}페이지 1회" if args.once
                 else f"새 글만 {profile.post_interval}초" if new_only
                 else f"새 글 {profile.post_interval}초 · 수정 확인 1/5/15분" if post_scan else "댓글 전용")
        if comment_scan and not (args.post or args.once):
            scope += f" · 댓글 {profile.comment_interval}초 뒤 시작, 최신 {profile.comment_pages}페이지"
        emit("start", f"{gallery} · {scope} · {mode}")
        try:
            if args.once or args.post:
                requested = targets(client, gallery, args.post)
                incomplete = False
                for post_id, protected in requested.items():
                    success, _ = runner.process(reader, post_id, protected, comments=comment_scan)
                    incomplete |= not success
                emit("summary", f"글 {stats['posts']}개 · 일치 {stats['match']}건 · 보류 {stats['hold']}건", **dict(stats))
                return int(incomplete or (args.apply and stats["approval"] > 0))

            pending = set()
            comment_job = None
            comment_next = time.monotonic() + profile.comment_interval
            comment_failures = 0
            comment_watch = None
            comment_cycle = None
            listing_ready = False

            def listing_status(ready):
                nonlocal listing_ready, comment_watch
                listing_ready = ready
                if ready and comment_scan and comment_watch is None:
                    comment_watch = CommentWatch(client.watch_page)

            def step_comments(cycle):
                try:
                    next(cycle)
                except StopIteration as done:
                    return done.value
                return None

            def scan(entry):
                if not stopping.is_set():
                    runner.process(reader, entry.post_id, entry.row_kind in {"icon_slow", "icon_notice"}, monitor=not new_only)
                    runner.poll_decisions()

            edit_next = 0.0

            def recheck():
                nonlocal edit_next
                pid = runner.edits.due(time.monotonic())
                if pid is not None and not stopping.is_set():
                    runner.process(reader, pid, False, posts=False, monitor=True)
                edit_next = time.monotonic() + (10 if pid is not None else 3)

            with ThreadPoolExecutor(max_workers=1) as lane:
                def enqueue(entry):
                    if post_scan:
                        pending.add(lane.submit(scan, entry))

                def check_workers():
                    nonlocal comment_job, comment_next, comment_failures, comment_cycle
                    for job in tuple(pending):
                        if job.done():
                            pending.remove(job)
                            job.result()
                    if comment_job and comment_job.done():
                        try:
                            success = comment_job.result()
                        except DCInsideError as exc:
                            success = False
                            emit("hold", f"댓글 목록 확인 보류 · {exc}")
                        comment_job = None
                        if success is not None:
                            comment_cycle = None
                            comment_failures = 0 if success else comment_failures + 1
                            delay = max(profile.comment_interval, min(300, 30 * 2 ** min(comment_failures, 4))) if not success else profile.comment_interval
                            comment_next = time.monotonic() + delay
                    if not pending and comment_job is None and decisions is not None and not decisions.empty():
                        pending.add(lane.submit(runner.poll_decisions))
                    if not pending and comment_job is None and listing_ready and not gate.remaining():
                        now = time.monotonic()
                        if not new_only and post_scan and now >= edit_next and runner.edits.due(now) is not None:
                            pending.add(lane.submit(recheck))
                        elif comment_scan and now >= comment_next:
                            if comment_cycle is None:
                                comment_cycle = comment_watch.cycle(reader, runner, gallery, profile.comment_pages,
                                                                    client.watch_page)
                            comment_job = lane.submit(step_comments, comment_cycle)
                    if sink:
                        emit("queue", "검사 대기열", queued=len(pending), comment_scan=comment_cycle is not None)

                try:
                    watch_new_posts(client, gallery, profile.post_interval, enqueue, check_workers, emit, stopping,
                                    on_listing=listing_status)
                finally:
                    stopping.set()
            return 0
        except (DCInsideError, OSError, sqlite3.Error) as exc:
            raise DCInsideError(f"검사 중단 · {exc}") from None
