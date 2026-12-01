"""Sequential, read-only access to public DCInside pages."""

from __future__ import annotations

import re
import time
from html import unescape
from threading import Event
from urllib.parse import parse_qs, urlparse

import requests

from .errors import DCInsideError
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


def validate_gallery(gallery: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", gallery):
        raise DCInsideError("갤러리는 URL 대신 영문·숫자·밑줄·하이픈으로 된 코드를 입력하세요.")


class Client:
    def __init__(self, session: requests.Session | None = None, timeout: float = 20, cancel_event: Event | None = None):
        self.session = session if session is not None else requests.Session()
        self._owns_session = session is None
        self.timeout = timeout
        self.cancel_event = cancel_event
        self.progress = None
        self.scan_stats = {}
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
            response = self.session.request(method, url, timeout=self.timeout, **kwargs)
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
        response.encoding = "utf-8"
        return response

    def _page(self, gallery: str, operation: str, **params):
        validate_gallery(gallery)
        route = self._routes.get(gallery, "")
        request_params = {"id": gallery, **params}
        response = self._request("GET", f"{BASE_URL}{route}/board/{operation}/", params=request_params)
        parsed = urlparse(response.url)
        match = re.fullmatch(r"(/(?:m|mini)gallery)?/board/(lists|view)/", parsed.path)
        if match:
            self._routes[gallery] = match.group(1) or ""
            # DCInside's major -> minor redirect can discard page/no parameters.
            # Reapply them to the resolved route before parsing a different page.
            actual = parse_qs(parsed.query)
            if match.group(2) == operation and any(actual.get(key, [None])[0] != str(value) for key, value in request_params.items()):
                response = self._request(
                    "GET", f"{BASE_URL}{self._routes[gallery]}/board/{operation}/", params=request_params
                )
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

    def review_entries(self, gallery: str, limit: int = 100) -> list[Entry]:
        """Read the newest bounded window, excluding pinned notice rows."""
        validate_gallery(gallery)
        if limit < 1 or limit > MAX_REVIEW_POSTS:
            raise DCInsideError(f"수집 범위는 1~{MAX_REVIEW_POSTS:,}개 글이어야 합니다.")
        entries: list[Entry] = []
        seen: set[int] = set()
        started = time.perf_counter()
        max_pages = min(50_000, max(500, (limit + 19) // 20))
        for page in range(1, max_pages + 1):
            if self.cancel_event is not None and self.cancel_event.is_set():
                raise DCInsideError("조회를 취소했습니다.")
            self.report(f"최근 글 목록 {page}페이지 조회 중…")
            response = self._page(gallery, "lists", page=page)
            page_entries = parse_entries(response.text, gallery, page)
            if not page_entries:
                break
            for entry in page_entries:
                if entry.is_notice or entry.post_id in seen:
                    continue
                entries.append(entry)
                seen.add(entry.post_id)
                if len(entries) == limit:
                    break
            elapsed = max(time.perf_counter() - started, 0.000001)
            self.scan_stats = {"pages": page, "elapsed": elapsed, "pages_per_second": page / elapsed}
            self.report(f"최근 글 {len(entries)}/{limit}개 · {page}페이지 · {page / elapsed:.2f} p/s · {elapsed:.1f}초")
            if len(entries) == limit:
                break
        else:
            raise DCInsideError(
                f"최근 글 수집이 {max_pages:,}페이지 한도에 도달했습니다. "
                "요청 수를 채우지 못해 기존 로컬 DB는 갱신하지 않았습니다."
            )
        return entries[:limit]

    def review_entries_after(self, gallery: str, after_post_id: int) -> list[Entry]:
        """Read non-notice posts newer than a saved post-number cursor."""
        validate_gallery(gallery)
        if type(after_post_id) is not int or after_post_id < 0:
            raise DCInsideError("감시 기준 글번호가 올바르지 않습니다.")
        max_pages = 5_000
        for attempt in range(3):
            entries: list[Entry] = []
            seen: set[int] = set()
            first = parse_entries(self._page(gallery, "lists", page=1).text, gallery, 1)
            first_ids = [entry.post_id for entry in first if not entry.is_notice]
            observed_latest = max(first_ids, default=0)
            if not first:
                return entries
            # Quiet polls only inspect the first list page. Older pages are read
            # only when that page contains posts newer than the saved cursor.
            if not any(post_id > after_post_id for post_id in first_ids):
                return entries
            completed = False
            for page in range(1, max_pages + 1):
                if self.cancel_event is not None and self.cancel_event.is_set():
                    raise DCInsideError("조회를 취소했습니다.")
                page_entries = first if page == 1 else parse_entries(
                    self._page(gallery, "lists", page=page).text, gallery, page
                )
                if not page_entries:
                    completed = True
                    break
                has_older_post = False
                for entry in page_entries:
                    if entry.is_notice:
                        continue
                    if entry.post_id <= after_post_id:
                        has_older_post = True
                    elif entry.post_id not in seen:
                        entries.append(entry)
                        seen.add(entry.post_id)
                        if len(entries) > 100_000:
                            raise DCInsideError("새 게시글이 100,000개를 넘어 안전한 감시 조회 한도를 초과했습니다.")
                if has_older_post:
                    completed = True
                    break
            if not completed:
                raise DCInsideError(
                    "새 게시글을 찾는 중 5,000페이지 한도에 도달했습니다. 기준 글번호는 갱신하지 않았습니다."
                )
            if page == 1:
                return entries
            # New posts can shift offset-based pages during a multi-page catch-up.
            # Retry the whole scan if the first-page high-watermark moved meanwhile.
            current = parse_entries(self._page(gallery, "lists", page=1).text, gallery, 1)
            current_latest = max((entry.post_id for entry in current if not entry.is_notice), default=0)
            if current_latest == observed_latest:
                return entries
        raise DCInsideError("새 글이 계속 올라와 감시 페이지를 안정적으로 읽지 못했습니다. 다음 주기에 다시 확인하세요.")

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

    def post(self, gallery: str, post_id: int) -> dict:
        self._post_id(post_id)
        response = self._page(gallery, "view", no=post_id)
        result = parse_post(response.text, gallery, post_id)
        result["source_url"] = response.url
        return result

    def image(self, url: str, referer: str) -> bytes:
        # Image CDNs use different hosts from the board, so keep the board
        # request policy intact and validate every image redirect separately.
        from .images import download_image
        return download_image(self.session, url, referer, self.timeout, self.cancel_event)

    def comments(self, gallery: str, post_id: int) -> list[dict]:
        self._post_id(post_id)
        response = self._page(gallery, "view", no=post_id)
        details = parse_post(response.text, gallery, post_id)
        old = legacy_comments(response.text, gallery, post_id)
        if old is not None:
            return old
        if details["comment_count"] == 0:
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
            try:
                payload = reply.json()
            except ValueError as exc:
                raise DCInsideError("서버의 댓글 응답이 JSON 형식이 아닙니다. 접근 제한을 확인하세요.") from exc
            if not isinstance(payload, dict):
                raise DCInsideError("댓글 응답이 객체 형식이 아닙니다.")
            parsed = parse_comment_payload(payload, gallery, post_id,
                                           resolve_dccon=lambda code: self.resolve_dccon(code, response.url))
            raw = [item for item in payload.get("comments") or [] if not is_comment_ad(item)]
            total = number(payload.get("total_cnt"))
            if total is None:
                raise DCInsideError("댓글 응답의 전체 개수를 읽을 수 없습니다.")
            if not raw:
                if page == 1 and total > 0:
                    raise DCInsideError("댓글이 있다고 표시되지만 본문을 가져오지 못했습니다.")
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
                return output
            page += 1

