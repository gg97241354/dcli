"""Sequential, read-only access to public DCInside pages."""

from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import re
import time
from html import unescape
from threading import Event, Lock
from urllib.parse import parse_qs, urlparse

import requests

from .errors import DCInsideError, EmptyPageError, EndOfGalleryError
from .comment_format import is_comment_ad
from .parsing import (
    BASE_URL, Entry, legacy_comments, number, parse_comment_payload,
    parse_entries, parse_post, soup_of,
)
from .review_db import MAX_REVIEW_POSTS

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
)
FRESH_PAGE_HEADERS = {"Cache-Control": "no-cache", "Pragma": "no-cache"}


def format_eta(seconds: float) -> str:
    seconds = max(0, int(seconds))
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours}시간 {minutes}분"
    if minutes:
        return f"{minutes}분 {seconds}초"
    return f"{seconds}초"


def validate_gallery(gallery: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", gallery):
        raise DCInsideError("갤러리는 URL 대신 영문·숫자·밑줄·하이픈으로 된 코드를 입력하세요.")


class BoardReadGate:
    """Share request spacing and a server-response cooldown across watcher lanes."""

    def __init__(self, stopping: Event):
        self.stopping = stopping
        self.lock = Lock()
        self.next_request = 0.0
        self.cooldown_until = 0.0

    def remaining(self):
        return max(0.0, self.cooldown_until - time.monotonic())

    def request(self, session, method, url, **kwargs):
        while not self.stopping.is_set():
            with self.lock:
                now = time.monotonic()
                wait = max(self.next_request, self.cooldown_until) - now
                if wait <= 0 and not self.stopping.is_set():
                    self.next_request = now + 1
                    response = session.request(method, url, **kwargs)
                    if (response.status_code in {403, 429, 503}
                        or response.headers.get("cf-mitigated") == "challenge"
                        or (response.status_code == 200 and not response.content.strip())):
                        delay = max(60, self.retry_after(response.headers.get("Retry-After")))
                        self.cooldown_until = time.monotonic() + delay
                    return response
            self.stopping.wait(max(0, wait))
        raise DCInsideError("조회를 취소했습니다.")

    @staticmethod
    def retry_after(value):
        if not value:
            return 0
        try:
            return int(value)
        except ValueError:
            try:
                expiry = parsedate_to_datetime(value)
                if expiry.tzinfo is None:
                    expiry = expiry.replace(tzinfo=timezone.utc)
                return (expiry - datetime.now(timezone.utc)).total_seconds()
            except (ValueError, TypeError, OverflowError):
                return 0


class Client:
    def __init__(self, session: requests.Session | None = None, timeout: float = 20, cancel_event: Event | None = None,
                 read_gate: BoardReadGate | None = None):
        self.session = session if session is not None else requests.Session()
        self._owns_session = session is None
        self.timeout = timeout
        self.cancel_event = cancel_event
        self.read_gate = read_gate
        self.progress = None
        self.scan_stats = {}
        self.comments_truncated = False
        self.watch_page = ()
        self._dccon_cache = {}
        self.session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "ko-KR,ko;q=0.9"})
        self._routes: dict[str, str] = {}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        if self._owns_session:
            self.session.close()

    def report(self, message):
        if self.progress is not None:
            self.progress(message)

    def _request(self, method: str, url: str, **kwargs):
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise DCInsideError("조회를 취소했습니다.")
        try:
            if self.read_gate is None:
                response = self.session.request(method, url, timeout=self.timeout, **kwargs)
            else:
                response = self.read_gate.request(self.session, method, url, timeout=self.timeout, **kwargs)
            response.raise_for_status()
        except requests.Timeout as exc:
            raise DCInsideError("요청 시간이 초과되었습니다. 잠시 후 다시 시도하세요.") from exc
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else "알 수 없음"
            raise DCInsideError(f"서버가 HTTP {status} 오류를 반환했습니다. 삭제 또는 접근 제한을 확인하세요.") from exc
        except requests.RequestException as exc:
            raise DCInsideError("디시인사이드에 연결할 수 없습니다. 네트워크와 DNS 설정을 확인하세요.") from exc
        if urlparse(response.url).hostname != "gall.dcinside.com":
            raise DCInsideError("공개 갤러리 밖으로 이동되어 요청을 중단했습니다. 접근 제한을 확인하세요.")
        if response.headers.get("cf-mitigated") == "challenge":
            raise DCInsideError("디시인사이드에서 추가 인증을 요구합니다.")
        response.encoding = "utf-8"
        return response

    def _page(self, gallery: str, operation: str, **params):
        validate_gallery(gallery)
        route = self._routes.get(gallery, "")
        request_params = {"id": gallery, **params}
        empty_retry = redirected = False
        headers = {}
        while True:
            url = f"{BASE_URL}{route}/board/{operation}/"
            response = self._request("GET", url, params=request_params, **headers)
            parsed = urlparse(response.url)
            match = re.fullmatch(r"(/mgallery|/mini)?/board/(lists|view)/", parsed.path)
            if parsed.scheme != "https" or not match or match.group(2) != operation:
                raise DCInsideError(f"{gallery} 갤러리의 요청한 페이지를 열 수 없습니다.")
            actual = parse_qs(parsed.query)
            if actual.get("id") != [gallery]:
                raise DCInsideError(f"{gallery} 갤러리 대신 다른 페이지가 열렸습니다.")
            resolved = match.group(1) or ""
            # A normal gallery redirect can omit the requested page or post number.
            if any(actual.get(key, ["1"] if key == "page" else []) != [str(value)] for key, value in params.items()):
                if redirected:
                    requested_page = int(params.get("page", 1))
                    actual_pages = actual.get("page", ["1"])
                    actual_page = int(actual_pages[0]) if len(actual_pages) == 1 and actual_pages[0].isdigit() else None
                    if (operation == "lists" and requested_page > 1
                            and actual_page is not None and actual_page < requested_page):
                        raise EndOfGalleryError(
                            f"{gallery} 갤러리의 마지막 페이지에 도달했습니다."
                        )
                    raise DCInsideError(f"{gallery} 갤러리에서 요청한 페이지 또는 글번호를 확인할 수 없습니다.")
                redirected = True
                route = resolved
                continue
            if not response.text.strip():
                if empty_retry or self.read_gate is not None:
                    detail = f"{params['page']:,}페이지 목록" if operation == "lists" else f"글 {params['no']}"
                    raise EmptyPageError(f"{gallery} · {detail}", response.status_code, retried=empty_retry)
                empty_retry = True
                route = resolved
                headers = {"headers": FRESH_PAGE_HEADERS}
                continue
            self._routes[gallery] = resolved
            return response

    def entries(self, gallery: str, start_page: int = 1, end_page: int = 1) -> list[Entry]:
        validate_gallery(gallery)
        if start_page < 1 or end_page < start_page:
            raise DCInsideError("페이지 범위는 1 이상이며 시작 페이지가 끝 페이지보다 크면 안 됩니다.")
        entries: list[Entry] = []
        seen: set[int] = set()
        started = time.perf_counter()
        total_pages = end_page - start_page + 1
        for page in range(start_page, end_page + 1):
            self.report(f"목록 {page - start_page + 1}/{total_pages}p 조회 중…")
            response = self._page(gallery, "lists", page=page)
            for entry in parse_entries(response.text, gallery, page):
                if entry.post_id not in seen:
                    entries.append(entry)
                    seen.add(entry.post_id)
            done = page - start_page + 1
            elapsed = max(time.perf_counter() - started, 0.000001)
            self.scan_stats = {"pages": done, "elapsed": elapsed, "pages_per_second": done / elapsed}
            self.report(f"목록 {done}/{total_pages}p · {done / elapsed:.2f} p/s · {elapsed:.1f}초")
        return entries

    def review_entries(
        self,
        gallery: str,
        limit: int = 100,
        *,
        start_page: int = 1,
        initial_count: int = 0,
        on_page=None,
        skip_page_errors: bool = False,
        include_nickname_kind: bool = False,
    ) -> list[Entry]:
        """Read a bounded newest window and checkpoint each completed page."""
        validate_gallery(gallery)
        if limit < 1 or limit > MAX_REVIEW_POSTS:
            raise DCInsideError(f"수집 범위는 1~{MAX_REVIEW_POSTS:,}개 글이어야 합니다.")
        if type(start_page) is not int or start_page < 1:
            raise DCInsideError("이어갈 페이지 번호가 올바르지 않습니다.")
        if type(initial_count) is not int or not 0 <= initial_count <= limit:
            raise DCInsideError("이어갈 수집 글 수가 올바르지 않습니다.")
        if initial_count == limit:
            return []
        entries: list[Entry] = []
        seen: set[int] = set()
        collected_total = initial_count
        started = time.perf_counter()
        max_pages = min(50_000, max(500, (limit + 19) // 20))
        stalled_pages = 0
        skipped_pages = 0
        title_fallback_count = 0
        self.scan_stats = {"pages": 0, "elapsed": 0.0, "pages_per_second": 0.0,
                           "title_fallbacks": 0, "skipped_pages": 0, "stop_reason": None}
        for page in range(start_page, max_pages + 1):
            if self.cancel_event is not None and self.cancel_event.is_set():
                raise DCInsideError("조회를 취소했습니다.")
            self.report(f"최근 글 목록 {page}페이지 조회 중…")
            try:
                response = self._page(gallery, "lists", page=page)
            except EndOfGalleryError:
                elapsed = max(time.perf_counter() - started, 0.000001)
                self.scan_stats = {
                    "pages": page - start_page,
                    "elapsed": elapsed,
                    "pages_per_second": (page - start_page) / elapsed,
                    "title_fallbacks": title_fallback_count,
                    "skipped_pages": skipped_pages,
                    "stop_reason": "end_of_gallery",
                }
                self.report(
                    f"갤러리 글 목록 끝에 도달했습니다 · 체크포인트 {collected_total:,}/{limit:,}개 · 저장 후 종료"
                )
                break
            title_fallbacks: list[int] = []
            try:
                page_entries = parse_entries(
                    response.text,
                    gallery,
                    page,
                    tolerate_missing_titles=True,
                    title_fallbacks=title_fallbacks,
                    include_nickname_kind=include_nickname_kind,
                )
            except DCInsideError:
                if not skip_page_errors:
                    raise
                skipped_pages += 1
                if on_page is not None:
                    on_page(page, [], True, 0)
                self.report(f"{page:,}페이지 파싱 오류를 건너뛰고 다음 페이지로 이동")
                continue
            if not page_entries:
                break
            page_posts = [entry for entry in page_entries if not entry.is_notice]
            if not page_posts:
                break
            added_this_page = 0
            page_added: list[Entry] = []
            for entry in page_posts:
                if entry.post_id in seen:
                    continue
                entries.append(entry)
                page_added.append(entry)
                seen.add(entry.post_id)
                added_this_page += 1
                if collected_total + len(page_added) >= limit:
                    break
            title_fallback_count += len(title_fallbacks)
            if on_page is not None:
                previous_total = collected_total
                checkpoint_count = on_page(page, page_added, False, len(title_fallbacks))
                collected_total = checkpoint_count if type(checkpoint_count) is int else collected_total + added_this_page
                page_progress = max(0, collected_total - previous_total)
            else:
                collected_total += added_this_page
                page_progress = added_this_page
            if page_progress:
                stalled_pages = 0
            else:
                stalled_pages += 1
                if stalled_pages >= 2:
                    elapsed = max(time.perf_counter() - started, 0.000001)
                    pages_done = page - start_page + 1
                    self.scan_stats = {
                        "pages": pages_done,
                        "elapsed": elapsed,
                        "pages_per_second": pages_done / elapsed,
                        "title_fallbacks": title_fallback_count,
                        "skipped_pages": skipped_pages,
                        "stop_reason": "no_new_posts",
                    }
                    self.report(
                        f"연속 {stalled_pages}페이지에서 새 글을 확인하지 못해 탐색을 멈춥니다 · "
                        f"체크포인트 {collected_total:,}/{limit:,}개 · {page:,}페이지"
                    )
                    break
            elapsed = max(time.perf_counter() - started, 0.000001)
            pages_done = page - start_page + 1
            self.scan_stats = {
                "pages": pages_done,
                "elapsed": elapsed,
                "pages_per_second": pages_done / elapsed,
                "title_fallbacks": title_fallback_count,
                "skipped_pages": skipped_pages,
                "stop_reason": None,
            }
            remaining = max(0, limit - collected_total)
            posts_per_second = len(entries) / elapsed
            eta = format_eta(remaining / posts_per_second) if posts_per_second else "계산 중"
            self.report(
                f"수집 {collected_total:,}/{limit:,}개 · 남은 글 {remaining:,}개 · 예상 {eta} · "
                f"{page:,}페이지 · {pages_done / elapsed:.2f} p/s"
            )
            if collected_total >= limit:
                break
        else:
            raise DCInsideError(
                f"최근 글 수집이 {max_pages:,}페이지 한도에 도달했습니다. "
                "요청 수를 채우지 못했습니다. 완료된 페이지는 로컬 체크포인트에 보관했습니다."
            )
        return entries[:limit]

    def watch_first_page(self, gallery):
        validate_gallery(gallery)
        page = self._page(gallery, "lists", page=1)
        rows = parse_entries(page.text, gallery, 1, tolerate_missing_titles=True)
        self.watch_page = tuple(rows)
        return rows

    def review_entries_after(
        self,
        gallery: str,
        after_post_id: int,
        *,
        max_entries: int = 100_000,
        max_pages: int = 5_000,
        overlap_after_post_id: int | None = None,
    ) -> list[Entry]:
        """Read non-notice posts newer than a saved post-number cursor."""
        validate_gallery(gallery)
        if type(after_post_id) is not int or after_post_id < 0:
            raise DCInsideError("감시 기준 글번호가 올바르지 않습니다.")
        if overlap_after_post_id is not None and (
            type(overlap_after_post_id) is not int or not 0 <= overlap_after_post_id <= after_post_id
        ):
            raise DCInsideError("감시 재확인 범위가 올바르지 않습니다.")
        if type(max_entries) is not int or not 1 <= max_entries <= MAX_REVIEW_POSTS:
            raise DCInsideError(f"증분 조회 상한은 1~{MAX_REVIEW_POSTS:,}개 글이어야 합니다.")
        if type(max_pages) is not int or max_pages < 1:
            raise DCInsideError("증분 조회 페이지 한도는 1 이상이어야 합니다.")
        scan_started = time.perf_counter()
        entries: list[Entry] = []
        seen: set[int] = set()
        first = self.watch_first_page(gallery)
        # A post may appear on the first page after a higher number is already visible.
        overlap = [] if overlap_after_post_id is None else [
            entry for entry in first if not entry.is_notice and overlap_after_post_id < entry.post_id <= after_post_id
        ]
        first_ids = [entry.post_id for entry in first if not entry.is_notice]
        observed_latest = max(first_ids, default=0)
        estimated_total = max(0, observed_latest - after_post_id)
        if not first:
            return entries
        # Quiet polls only inspect the first list page. Older pages are read
        # only when that page contains posts newer than the saved cursor.
        if not any(post_id > after_post_id for post_id in first_ids):
            return overlap
        completed = False
        last_page_ids: tuple[int, ...] | None = None
        repeated_page_count = 0
        for page in range(1, max_pages + 1):
            if self.cancel_event is not None and self.cancel_event.is_set():
                raise DCInsideError("조회를 취소했습니다.")
            page_entries = first if page == 1 else parse_entries(
                self._page(gallery, "lists", page=page).text, gallery, page, tolerate_missing_titles=True
            )
            if not page_entries:
                completed = True
                break
            page_posts = [entry for entry in page_entries if not entry.is_notice]
            if not page_posts:
                completed = True
                break
            page_ids = tuple(entry.post_id for entry in page_posts)
            if page_ids == last_page_ids:
                repeated_page_count += 1
                if repeated_page_count >= 2:
                    raise DCInsideError(
                        "새 글 조회에서 같은 목록 페이지가 반복되어 중단했습니다. "
                        "기준 글번호와 기존 DB는 갱신하지 않았습니다."
                    )
            else:
                repeated_page_count = 0
            last_page_ids = page_ids
            has_older_post = False
            for entry in page_posts:
                if entry.post_id <= after_post_id:
                    has_older_post = True
                elif entry.post_id not in seen:
                    entries.append(entry)
                    seen.add(entry.post_id)
                    if len(entries) > max_entries:
                        raise DCInsideError(
                            f"새 게시글이 {max_entries:,}개를 넘어 증분 조회 한도를 초과했습니다. "
                            "기준 글번호와 기존 DB는 갱신하지 않았습니다."
                        )
            if has_older_post:
                completed = True
            elapsed = max(time.perf_counter() - scan_started, 0.000001)
            estimated_total = max(estimated_total, len(entries))
            remaining = max(0, estimated_total - len(entries))
            rate = len(entries) / elapsed
            eta = format_eta(remaining / rate) if rate else "계산 중"
            self.report(
                f"새 글 {len(entries):,}/{estimated_total:,}개(추정) · 남은 글 약 {remaining:,}개 · "
                f"예상 {eta} · {page:,}페이지"
            )
            if completed:
                break
        if not completed:
            raise DCInsideError(
                f"새 게시글을 찾는 중 {max_pages:,}페이지 한도에 도달했습니다. "
                "기준 글번호는 갱신하지 않았습니다."
            )
        # List pages use offsets. New posts can change page 1 while a multi-page
        # scan is running. Return the IDs read this cycle; the saved max cursor
        # leaves any still-newer posts for the next poll instead of rescanning
        # the entire range until the first page happens to stay unchanged.
        return entries + overlap

    def search(self, gallery: str, *, title: str | None = None, user_id: str | None = None,
               title_content: str | None = None, nickname: str | None = None, comment: str | None = None,
               start_page: int = 1, end_page: int = 1) -> list[Entry]:
        options = {"title": title, "user_id": user_id, "title_content": title_content, "nickname": nickname, "comment": comment}
        chosen = [(key, value) for key, value in options.items() if value is not None]
        if len(chosen) != 1:
            raise DCInsideError("검색 방식은 제목·제목+내용·닉네임·식별 코드·댓글 내용 중 하나를 지정하세요.")
        mode, query = chosen[0]
        if not query.strip():
            raise DCInsideError("검색어는 비어 있을 수 없습니다.")
        query = query.casefold()
        search_started = time.perf_counter()
        entries = self.entries(gallery, start_page, end_page)

        def finished(matches):
            elapsed = time.perf_counter() - search_started
            self.scan_stats["search_elapsed"] = elapsed
            self.report(f"검색 완료 · {len(matches)}개 글 · 목록 {self.scan_stats.get('pages_per_second', 0):.2f} p/s · 전체 {elapsed:.1f}초")
            return matches

        if mode in {"title", "nickname", "user_id"}:
            field = {"title": "title", "nickname": "author", "user_id": "user_id"}[mode]
            return finished([entry for entry in entries if query in (getattr(entry, field) or "").casefold()])
        matches = []
        started = time.perf_counter()
        for index, entry in enumerate(entries, 1):
            if self.cancel_event is not None and self.cancel_event.is_set():
                raise DCInsideError("조회를 취소했습니다.")
            label = "제목+내용" if mode == "title_content" else "댓글 내용"
            self.report(f"{label} 검색 {index}/{len(entries)}개 글 확인 중…")
            if mode == "title_content":
                matched = query in entry.title.casefold() or query in self.post(gallery, entry.post_id)["content"].casefold()
            else:
                matched = any(query in item["text"].casefold() for item in self.comments(gallery, entry.post_id))
            if matched:
                matches.append(entry)
            elapsed = max(time.perf_counter() - started, 0.000001)
            rate = self.scan_stats.get("pages_per_second", 0)
            self.report(f"{label} {index}/{len(entries)}개 글 · {index / elapsed:.2f} 글/s · 목록 {rate:.2f} p/s · {elapsed:.1f}초")
        return finished(matches)

    def resolve_dccon(self, code, referer):
        if code in self._dccon_cache:
            return self._dccon_cache[code]
        cookies = getattr(self.session, "cookies", {})
        cookies = cookies.get_dict() if hasattr(cookies, "get_dict") else cookies
        try:
            response = self._request("POST", f"{BASE_URL}/dccon/package_detail",
                                     data={"ci_t": cookies.get("ci_c", ""), "package_idx": "", "code": code},
                                     headers={"Referer": referer, "X-Requested-With": "XMLHttpRequest"})
            payload = response.json()
            info, details = payload.get("info"), payload.get("detail")
            if isinstance(info, dict) and isinstance(details, list):
                for item in details:
                    if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                        continue
                    self._dccon_cache[item["path"]] = {
                        "package_name": unescape(str(info.get("title") or "")) or None,
                        "package_id": str(info.get("package_idx") or "") or None,
                        "name": unescape(str(item.get("title") or "")) or None,
                        "id": str(item.get("idx") or "") or None,
                    }
        except (DCInsideError, ValueError, AttributeError, TypeError):
            if self.cancel_event is not None and self.cancel_event.is_set():
                raise DCInsideError("조회를 취소했습니다.")
        self._dccon_cache.setdefault(code, None)
        return self._dccon_cache[code]

    @staticmethod
    def _post_id(post_id: int) -> None:
        if not isinstance(post_id, int) or post_id < 1:
            raise DCInsideError("글번호는 1 이상의 정수로 입력하세요.")

    def post(self, gallery: str, post_id: int, *, public_signals: bool = False) -> dict:
        self._post_id(post_id)
        response = self._page(gallery, "view", no=post_id)
        result = parse_post(response.text, gallery, post_id, public_signals=public_signals)
        result["source_url"] = response.url
        return result

    def image(self, url: str, referer: str) -> bytes:
        # Image CDNs use different hosts from the board, so keep the board
        # request policy intact and validate every image redirect separately.
        from .images import download_image
        return download_image(self.session, url, referer, self.timeout, self.cancel_event)

    def comments(self, gallery: str, post_id: int, *, identities=False, page_limit=None) -> list[dict]:
        self._post_id(post_id)
        response = self._page(gallery, "view", no=post_id)
        details = parse_post(response.text, gallery, post_id)
        if not identities and page_limit is None:
            return self.comments_on_page(gallery, post_id, response, details["comment_count"])
        rows = self.comments_on_page(gallery, post_id, response, details["comment_count"], include_user_id=identities,
                                     page_limit=page_limit, resolve_dccons=page_limit is None)
        if not identities:
            return rows
        return self.with_thread_roots(rows)

    @staticmethod
    def with_thread_roots(rows):
        by_id = {row["comment_id"]: row for row in rows if row["comment_id"]}
        for row in rows:
            root = by_id.get(row["parent_comment_id"]) if row["is_reply"] else None
            row["user_id"] = row.get("user_id")
            row["thread_root"] = ({"comment_id": root["comment_id"], "author": root["author"],
                                   "user_id": root.get("user_id")} if root and root is not row else None)
        return rows

    def comments_on_page(self, gallery, post_id, response, count, *, resolve_dccons=True, strict=False,
                         include_user_id=False, page_limit=None):
        self.comments_truncated = False
        old = legacy_comments(response.text, gallery, post_id)
        if old is not None:
            if strict and old:
                raise DCInsideError("구형 댓글 페이지에서 디시콘 식별 정보를 확인할 수 없습니다.")
            return old
        if count == 0:
            return []
        soup = soup_of(response.text)
        token = soup.select_one("#e_s_n_o")
        galltype = soup.select_one("#_GALLTYPE_")
        if token is None or not token.get("value"):
            raise DCInsideError("댓글 조회 토큰을 읽을 수 없습니다. 접근 제한 또는 페이지 구조 변경을 확인하세요.")
        data = {
            "id": gallery, "no": post_id, "cmt_id": gallery, "cmt_no": post_id,
            "e_s_n_o": token["value"], "_GALLTYPE_": galltype.get("value", "G") if galltype else "G",
            "focus_cno": "", "focus_pno": "", "sort": "D", "prevCnt": "",
        }
        output: list[dict] = []
        seen_ids: set[str] = set()
        seen_pages: set[tuple] = set()
        page = 1
        while True:
            # This POST is the site's comment *read* endpoint; it does not create comments.
            reply = self._request(
                "POST", f"{BASE_URL}/board/comment/", data={**data, "comment_page": page},
                headers={"Referer": response.url, "X-Requested-With": "XMLHttpRequest"},
            )
            if self.read_gate is not None and not reply.content.strip():
                raise EmptyPageError(f"{gallery} · 글 {post_id} 댓글 {page}페이지", reply.status_code, retried=False)
            try:
                payload = reply.json()
            except ValueError as exc:
                raise DCInsideError("서버의 댓글 응답이 JSON 형식이 아닙니다. 접근 제한을 확인하세요.") from exc
            if not isinstance(payload, dict):
                raise DCInsideError("댓글 응답이 객체 형식이 아닙니다.")
            resolve = (lambda code: self.resolve_dccon(code, response.url)) if resolve_dccons else None
            parsed = parse_comment_payload(payload, gallery, post_id, resolve_dccon=resolve,
                                           include_user_id=strict or include_user_id)
            raw = [item for item in payload.get("comments") or [] if not is_comment_ad(item)]
            total = number(payload.get("total_cnt"))
            if total is None:
                raise DCInsideError("댓글 응답의 전체 개수를 읽을 수 없습니다.")
            if not raw:
                if page == 1 and total > 0:
                    raise DCInsideError("댓글이 있다고 표시되지만 본문을 가져오지 못했습니다.")
                if strict and len(output) < total:
                    raise DCInsideError("서버가 표시한 댓글 개수보다 적게 조회됐습니다.")
                self.comments_truncated = len(output) < total
                return output
            signature = tuple((str(item.get("no", item.get("c_no", ""))), item["name"], item["memo"]) for item in raw)
            if signature in seen_pages:
                raise DCInsideError("댓글 페이지가 반복되어 전체 댓글을 읽을 수 없습니다.")
            seen_pages.add(signature)
            for item, comment in zip(raw, parsed):
                identifier = item.get("no", item.get("c_no"))
                if identifier is not None and str(identifier) in seen_ids:
                    continue
                if identifier is not None:
                    seen_ids.add(str(identifier))
                output.append(comment)
            if len(output) >= total or not payload.get("pagination"):
                if strict and len(output) < total:
                    raise DCInsideError("서버가 표시한 댓글 개수보다 적게 조회됐습니다.")
                self.comments_truncated = len(output) < total
                return output
            if page_limit is not None and page >= page_limit:
                self.comments_truncated = True
                return output
            page += 1
