"""Authenticated minor-gallery manager tab. Shared by CLI and managed MCP."""
from urllib.parse import parse_qs, urlsplit

import requests

from .admin_moderation import verify_management_access
from .client import Client, USER_AGENT, FRESH_PAGE_HEADERS, validate_gallery
from .errors import DCInsideError
from .moderation import _cached_login, _login, _remember_login, _request
from .parsing import BASE_URL, parse_entries, parse_post, soup_of

BOARD = BASE_URL + "/mgallery/board/"
HEAD = "999"


def _page(session, gallery, operation, **params):
    url = BOARD + operation + "/"
    query = {"id": gallery, "search_head": HEAD, **params}
    response = _request(session, "GET", url, params=query, headers=FRESH_PAGE_HEADERS, context="매니저탭 조회")
    actual = urlsplit(response.url)
    if (response.status_code != 200 or actual._replace(query="", fragment="").geturl() != url
            or parse_qs(actual.query) != {k: [str(v)] for k, v in query.items()}):
        raise DCInsideError("매니저탭 요청이 다른 페이지로 이동했습니다. 로그인과 권한을 확인하세요.")
    soup = soup_of(response.text)
    if not soup.select_one(f'input[name="gallery_id"][value="{gallery}"]'):
        raise DCInsideError("매니저탭의 갤러리 코드를 확인하지 못했습니다.")
    return response, soup


def read(session, action, gallery, *, page=1, post_id=None):
    validate_gallery(gallery)
    if action not in ("list", "post", "comments"):
        raise ValueError("지원하지 않는 매니저탭 조회입니다.")
    if action == "list" and (type(page) is not int or page < 1):
        raise DCInsideError("페이지는 양수여야 합니다.")
    if action != "list" and (type(post_id) is not int or post_id < 1):
        raise DCInsideError("글번호는 양수여야 합니다.")
    verify_management_access(session, gallery)
    if action == "list":
        response, soup = _page(session, gallery, "lists", page=page)
        active = soup.select_one(f'a.on[onclick="listSearchHead({HEAD})"]')
        if not active or active.get_text(strip=True) != "매니저":
            raise DCInsideError("매니저탭이 활성화되지 않았습니다. 관리 권한을 확인하세요.")
        current = soup.select_one(".bottom_paging_box em")
        if (current.get_text(strip=True).replace(",", "") if current else "1") != str(page):
            raise DCInsideError("요청한 매니저탭 페이지를 확인하지 못했습니다.")
        entries = parse_entries(response.text, gallery, page, tolerate_missing_titles=True)
        if any(e.subject != "매니저" and not e.is_notice for e in entries):
            raise DCInsideError("매니저탭에 다른 말머리의 일반 글이 섞여 있어 조회를 중단했습니다.")
        return [dict(e.to_dict(), comment_count=e.comment_count) for e in entries if e.subject == "매니저"]

    response, soup = _page(session, gallery, "view", no=post_id)
    if not soup.select_one(f'input[name="gallery_no"][value="{post_id}"]'):
        raise DCInsideError("요청한 매니저 글번호를 확인할 수 없습니다. 삭제 또는 접근 제한을 확인하세요.")
    post = parse_post(response.text, gallery, post_id)
    if post["subject"] != "매니저" or not soup.select_one(".gallview_head .title_headtext.font_red"):
        raise DCInsideError("매니저탭 게시글이 아닙니다.")
    if action == "post":
        return dict(post, source_url=response.url)
    with Client(session=session) as client:
        rows = client.comments_on_page(gallery, post_id, response, post["comment_count"],
                                       include_user_id=True, resolve_dccons=False)
        if client.comments_truncated:
            raise DCInsideError("매니저 글의 댓글 일부만 확인됐습니다. 다시 조회하세요.")
        return client.with_thread_roots(rows)


def cli_read(args):
    validate_gallery(args.gallery)
    cache, saved = _cached_login(args.login_storage, fresh=args.fresh_login, silent=args.silent)
    try:
        with requests.Session() as session:
            session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "ko-KR"})
            credentials = _login(session, saved.credentials if saved else None)
            data = read(session, args.moderation_action, args.gallery,
                        page=getattr(args, "page", 1), post_id=getattr(args, "post_id", None))
            _remember_login(cache, credentials, saved, args.login_storage)
            return data
    except EOFError:
        raise DCInsideError("계정 입력이 중단되었습니다.") from None
