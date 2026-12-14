"""Look up block history and submit confirmed direct blocks over HTTPS."""

from __future__ import annotations

import getpass
import os
import re
import sys
import warnings
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from urllib.parse import parse_qs, urljoin, urlsplit

import requests

from .client import FRESH_PAGE_HEADERS, USER_AGENT, validate_gallery
from .errors import DCInsideError, EmptyPageError
from .moderation_login import Credentials, LoginStorage, ModerationLoginCache, SavedLogin
from .parsing import public_user_id, soup_of

LOGIN_URL = "https://sign.dcinside.com/login"
LOGIN_ACTION = LOGIN_URL + "/member_check"
BLOCK_LIST = "https://gall.dcinside.com/mgallery/management/block"
DIRECT_BLOCK = "https://gall.dcinside.com/ajax/managements_ajax/user_code_avoid"
POST_BLOCK = "https://gall.dcinside.com/ajax/minor_manager_board_ajax/update_avoid_list"
POST_DELETE = "https://gall.dcinside.com/ajax/minor_manager_board_ajax/delete_list"
BUMP_ROUTES = {"minor": ("mgallery", "M", "minor"), "mini": ("mini", "MI", "mini")}
POST_DELETE_URLS = {POST_DELETE, "https://gall.dcinside.com/ajax/mini_manager_board_ajax/delete_list"}
COMMENT_DELETE = "https://gall.dcinside.com/ajax/minor_manager_board_ajax/delete_comment"
RELEASE = "https://gall.dcinside.com/ajax/managements_ajax/set_avoid"
CONCEPT = "https://gall.dcinside.com/ajax/minor_manager_board_ajax/set_recommend"
POST_FLAIR = "https://gall.dcinside.com/ajax/minor_manager_board_ajax/chg_headtext"
BUMP_URLS = {
    f"https://gall.dcinside.com/ajax/{prefix}_manager_board_ajax/update_bump"
    for _, _, prefix in BUMP_ROUTES.values()
}
LOGIN_HOSTS = {"sign.dcinside.com", "sso.dcinside.com", "www.dcinside.com"}
REDIRECTS = {301, 302, 303, 307, 308}
BLOCK_DURATIONS = {
    "1h": (1, "1시간"), "6h": (6, "6시간"), "1d": (24, "1일"),
    "7d": (168, "7일"), "14d": (336, "14일"), "31d": (744, "31일"),
}
BLOCK_METHODS = {"direct": "식별 코드 직접 차단", "latest-post": "C의 최신 글로 차단"}
MAX_BATCH_ACCOUNTS = 50
BLOCK_INPUT_LIMIT = 500
BLOCK_SEARCH_PAGE_LIMIT = 10
BLOCK_LIST_PAGE_LIMIT = 1_000
INACTIVE_BLOCK_STATUSES = {
    "만료", "기간만료", "차단만료", "차단종료", "종료",
    "해제", "해제됨", "차단해제", "차단해제됨",
}
BLOCK_REASONS = {
    "음란성": 1, "광고": 2, "욕설": 3, "도배": 4, "혐오 콘텐츠": 5,
    "저작권 침해": 6, "명예훼손": 7,
}
BLOCK_HEADERS = {
    "번호": "record_id",
    "닉네임(식별코드/IP)": "account",
    "게시글/댓글": "subject",
    "사유": "reason",
    "차단기간": "duration",
    "처리일": "processed_at",
    "차단상태": "status",
}


class ModerationLoginRequired(DCInsideError):
    """The server explicitly indicated that authentication is required."""


class ModerationTargetUnavailable(DCInsideError):
    """The selected post could not be verified or no longer exists."""


def _request(
    session: requests.Session, method: str, url: str, *, context="관리 페이지",
    direct_block=False, post_block=False, bump=False, delete_post=False, delete_comment=False, flair=False, release=False, concept=False, **kwargs,
):
    permitted_post = POST_BLOCK if post_block else DIRECT_BLOCK if direct_block else LOGIN_ACTION
    if delete_comment:
        permitted_post = COMMENT_DELETE
    if flair:
        permitted_post = POST_FLAIR
    if release or concept:
        permitted_post = RELEASE if release else CONCEPT
    allowed = BUMP_URLS if bump else POST_DELETE_URLS if delete_post else {permitted_post}
    if method != "GET" and (method != "POST" or url not in allowed):
        raise DCInsideError("허용되지 않은 관리 요청입니다.")
    path = urlsplit(url).path.rstrip("/")
    document = method == "GET" and path.endswith(("/login", "/management/block", "/board/view", "/board/lists"))
    try:
        response = session.request(method, url, timeout=20, allow_redirects=False, **kwargs)
        response.raise_for_status()
        if document and 200 <= response.status_code < 300 and not response.text.strip() and not response.headers.get("cf-mitigated"):
            kwargs["headers"] = {**(kwargs.get("headers") or {}), **FRESH_PAGE_HEADERS}
            response = session.request(method, url, timeout=20, allow_redirects=False, **kwargs)
            response.raise_for_status()
    except requests.HTTPError as exc:
        status = exc.response.status_code if exc.response is not None else "알 수 없는 HTTP 상태"
        if status == 401:
            raise ModerationLoginRequired(f"{context}: HTTP 401. 관리자 로그인이 필요합니다.") from None
        if method == "GET" and status in {404, 410}:
            raise ModerationTargetUnavailable(f"{context}: 게시글을 찾을 수 없습니다 (HTTP {status}).") from None
        if exc.response is not None and exc.response.status_code in {401, 403}:
            raise DCInsideError(f"{context}: HTTP {status}. 관리 권한이 없거나 사이트의 추가 인증이 필요합니다.") from None
        raise DCInsideError(f"{context}: 디시인사이드가 HTTP {status}로 요청을 처리하지 못했습니다.") from None
    except requests.exceptions.SSLError:
        raise DCInsideError(f"{context}: 디시인사이드와 TLS 보안 연결을 맺지 못했습니다.") from None
    except requests.Timeout:
        raise DCInsideError(f"{context}: 20초 안에 응답이 없어 요청 시간이 초과됐습니다.") from None
    except requests.exceptions.ProxyError:
        raise DCInsideError(f"{context}: 프록시 서버에 연결하지 못했습니다. 프록시 설정과 네트워크를 확인하세요.") from None
    except requests.ConnectionError:
        raise DCInsideError(f"{context}: 디시인사이드 서버에 연결하지 못했습니다. DNS·네트워크 상태를 확인하세요.") from None
    except requests.RequestException as exc:
        raise DCInsideError(f"{context}: 통신 오류가 발생했습니다 ({type(exc).__name__}).") from None
    if response.headers.get("cf-mitigated") == "challenge":
        raise DCInsideError(f"{context}: 사이트에서 추가 인증을 요구합니다.")
    if document and 200 <= response.status_code < 300 and not response.text.strip():
        raise EmptyPageError(context, response.status_code)
    response.encoding = "utf-8"
    return response


def _login_redirects(session: requests.Session, response, *, method: str):
    for _ in range(6):
        if response.status_code in REDIRECTS:
            location = response.headers.get("Location")
            if not location:
                raise DCInsideError(f"로그인 서버의 HTTP {response.status_code} 응답에 이동 주소가 없습니다.")
            if method == "POST" and response.status_code in {307, 308}:
                raise DCInsideError(
                    f"로그인 서버가 비밀번호 재전송을 요구했습니다 (HTTP {response.status_code}). "
                    "비밀번호는 이동 주소로 보내지 않았습니다."
                )
        else:
            location = _script_redirect(response.text)
            if not location:
                return response
        url = urljoin(response.url, location)
        host = urlsplit(url)
        if host.scheme != "https" or host.netloc not in LOGIN_HOSTS:
            raise DCInsideError("디시인사이드 로그인 서버 외부로 이동하는 요청을 중지했습니다.")
        method = "GET"
        response = _request(session, method, url, context="로그인 이동 페이지 조회")
    raise DCInsideError("로그인 과정의 페이지 이동이 너무 많습니다.")


def _script_redirect(html: str) -> str | None:
    if len(html) >= 16_384:
        return None
    match = re.fullmatch(
        r"""\s*<script(?:\s[^>]*)?>\s*(?:window\.)?location(?:\.href\s*=\s*(['"])([^'"]+)\1|\.replace\(\s*(['"])([^'"]+)\3\s*\))\s*;?\s*</script>\s*""",
        html, flags=re.IGNORECASE,
    )
    return (match[2] or match[4]) if match else None


def _prompt_credentials() -> Credentials:
    print("매니저 계정 식별 코드: ", end="", file=sys.stderr, flush=True)
    login_id = input().strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,20}", login_id):
        raise DCInsideError("매니저 계정 식별 코드를 확인하세요.")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            password = getpass.getpass("매니저 계정 비밀번호: ", stream=sys.stderr)
        except getpass.GetPassWarning:
            raise DCInsideError("비밀번호를 숨겨서 입력할 수 있는 터미널이 필요합니다.") from None
    if not password:
        raise DCInsideError("비밀번호를 입력하세요.")
    return Credentials(login_id, password)


def _login(session: requests.Session, credentials: Credentials | None = None) -> Credentials:
    credentials, _response = login_session(session, credentials)
    return credentials


def login_session(session: requests.Session, credentials: Credentials | None = None):
    """Use the CLI's login flow and return the final response for GUI verification."""
    page = _login_redirects(
        session, _request(
            session, "GET", LOGIN_URL, params={"s_url": "https://www.dcinside.com/"}, context="로그인 페이지 조회",
        ), method="GET",
    )
    form = soup_of(page.text).select_one("form[name=login]")
    if form is None or urljoin(page.url, form.get("action", "")) != LOGIN_ACTION:
        raise DCInsideError("공식 로그인 양식을 확인할 수 없습니다.")
    if form.select_one("input[name=kcaptcha_code], .cf-turnstile, input[name=otp]"):
        raise DCInsideError("사이트에서 CLI가 처리할 수 없는 추가 인증을 요구합니다.")
    # Keep the login form's server-supplied values in this one session.
    fields = {
        node["name"]: node.get("value", "")
        for node in form.select("input[type=hidden][name]")
        if node["name"] in {"ci_t", "s_url", "tieup", "url", "ssl"}
    }
    csrf = next(
        (cookie.value for cookie in session.cookies
         if cookie.name == "ci_c" and cookie.domain.lstrip(".") in {"dcinside.com", "sign.dcinside.com"}),
        fields.get("ci_t", ""),
    )
    if not csrf:
        raise DCInsideError("로그인 양식의 인증값을 확인할 수 없습니다.")
    credentials = credentials if credentials is not None else _prompt_credentials()
    fields.update(ci_t=csrf, user_id=credentials.user_id, pw=credentials.password, ssl="Y")
    try:
        response = _request(
            session, "POST", LOGIN_ACTION, data=fields,
            headers={"Origin": "https://sign.dcinside.com", "Referer": page.url},
            context="로그인 정보 제출",
        )
    finally:
        fields.pop("pw", None)
    return credentials, _login_redirects(session, response, method="POST")


def _block_identity(account: str):
    return re.search(r"\(\s*([^()\s]+)\s*\)(?:\s*\+\s*IP)?$", account)


def _read_block_rows(html: str, user_id: str | None, nickname: str | None, *, controls=False) -> list[dict]:
    soup = soup_of(html)
    for table in soup.find_all("table"):
        headers = table.find_all("th")
        columns = {
            key: idx
            for idx, cell in enumerate(headers)
            if (key := BLOCK_HEADERS.get(re.sub(r"\s+", "", cell.get_text(strip=True))))
        }
        if set(columns) == set(BLOCK_HEADERS.values()):
            break
    else:
        raise DCInsideError("차단 목록을 읽을 수 없습니다. 로그인·관리 권한 또는 추가 인증을 확인하세요.")

    records = []
    for row in table.find_all("tr"):
        cells = row.find_all("td", recursive=False)
        if not cells:
            continue
        if len(cells) == 1 and cells[0].has_attr("colspan"):
            continue
        if len(cells) != len(headers):
            raise DCInsideError("차단 목록의 열 구성이 바뀌었습니다.")
        if controls:
            buttons = row.select(".blockstate button[onclick]:not([disabled])")
            action = buttons[0]["onclick"] if len(buttons) == 1 else ""
        for cell in cells:
            for control in cell.select("button, input, [role=button]"):
                control.decompose()
        record = {key: cells[idx].get_text(" ", strip=True) for key, idx in columns.items()}
        if not record["record_id"].isdecimal():
            raise DCInsideError("차단 기록 번호를 읽을 수 없습니다.")
        # Search results wrap the account ID in a highlight span. get_text(" ")
        # inserts separators between that span and the surrounding parentheses.
        identity = _block_identity(record["account"])
        if user_id is not None and (identity is None or identity[1].casefold() != user_id.casefold()):
            continue
        displayed_nickname = record["account"][:identity.start()].strip() if identity else record["account"]
        if nickname is not None and displayed_nickname.casefold() != nickname.casefold():
            continue
        record["status"] = re.sub(r"^(차단\s*중)\s*해제$", r"\1", record["status"])
        if controls:
            match = re.fullmatch(r"set_avoid\(this,\s*'R',\s*'([1-9][0-9]*)',\s*0\);?", action.strip())
            record["release"] = match[1] if match else None
        records.append(record)
    return records


def _cached_login(
    storage: LoginStorage | None, *, fresh: bool = False, silent: bool = False,
) -> tuple[ModerationLoginCache | None, SavedLogin | None]:
    if silent and fresh:
        raise DCInsideError("--fresh-login은 계정 입력이 필요해 --silent와 함께 실행할 수 없습니다.")
    if not silent and not sys.stdin.isatty():
        raise DCInsideError("매니저 로그인은 대화형 터미널에서 진행하세요.")
    cache = ModerationLoginCache() if storage is not None or os.name == "nt" else None
    saved = None
    if cache is not None and not fresh:
        try:
            saved = cache.load()
        except DCInsideError as exc:
            if silent:
                raise DCInsideError(f"{exc} --silent로 로그인하려면 유효한 저장 계정이 필요합니다.") from None
            print(f"안내: {exc} 계정 정보를 다시 입력하세요.", file=sys.stderr)
    if silent and saved is None:
        raise DCInsideError("--silent로 로그인하려면 유효한 저장 계정이 필요합니다. 먼저 대화형 관리 명령에서 --remember 또는 --remember-permanent로 저장하세요.")
    return cache, saved


def _remember_login(
    cache: ModerationLoginCache | None, credentials: Credentials,
    saved: SavedLogin | None, storage: LoginStorage | None,
) -> None:
    if cache is None or storage is None or (saved is not None and saved.storage == storage):
        return
    try:
        cache.save(credentials, storage=storage)
    except DCInsideError as exc:
        print(f"안내: {exc}", file=sys.stderr)


def authenticate_account(*, storage: LoginStorage | None = None, fresh: bool = False, silent: bool = False):
    cache, saved = _cached_login(storage, fresh=fresh, silent=silent)

    def has_logout(response):
        url = urlsplit(response.url)
        if response.status_code != 200 or url.scheme != "https" or url.netloc not in LOGIN_HOSTS | {"gall.dcinside.com"}:
            return False
        return soup_of(response.text).select_one(
            'a[href^="https://sign.dcinside.com/logout"], a[href^="//sign.dcinside.com/logout"]'
        ) is not None

    try:
        with requests.Session() as session:
            session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "ko-KR"})
            credentials, page = login_session(session, saved.credentials if saved is not None else None)
            if not has_logout(page):
                page = _request(session, "GET", "https://gall.dcinside.com/", headers=FRESH_PAGE_HEADERS,
                                context="계정 로그인 상태 확인")
                if not has_logout(page):
                    raise DCInsideError("로그인 성공을 확인할 수 없습니다. 계정 정보나 추가 인증 요구를 확인하세요.")
            if storage is not None and (saved is None or saved.storage != storage):
                cache.save(credentials, storage=storage)
    except EOFError:
        raise DCInsideError("로그인 입력이 중단되었습니다.") from None


def _management_page(session: requests.Session, params: dict, *, url: str = BLOCK_LIST):
    page = _request(session, "GET", url, params=params, context="갤러리 차단 내역 조회")
    redirected = page.status_code in REDIRECTS
    location = page.headers.get("Location") if redirected else _script_redirect(page.text)
    if location:
        destination = urlsplit(urljoin(page.url, location))
        if destination.scheme == "https" and destination.netloc in {"sign.dcinside.com", "sso.dcinside.com"}:
            raise ModerationLoginRequired("관리자 로그인 세션이 만료됐습니다. 다시 로그인한 뒤 시도하세요.")
        if destination.scheme == "https" and destination.netloc == "gall.dcinside.com" and destination.path in {"", "/"}:
            # Access denial and a logged-out session can both return a script
            # that sends the browser home. Check the normal board's login UI.
            board_url = url.removesuffix("/management/block") + "/board/lists/"
            board = _request(session, "GET", board_url, params={"id": params["id"]},
                             context="갤러리 로그인 상태 확인")
            soup = soup_of(board.text)
            login = soup.select_one('a[href^="https://sign.dcinside.com/login"], form[name=login]')
            logout = soup.select_one('a[href*="/logout"], #logout, a[onclick*="logout"]')
            if soup.select_one("table.gall_list") is not None and login is not None and logout is None:
                raise ModerationLoginRequired("관리자 로그인 세션이 만료됐습니다. 다시 로그인한 뒤 시도하세요.")
        raise DCInsideError(f"{params['id']} 차단 목록에서 이동 응답을 받았습니다. 해당 갤러리의 차단 목록 조회 권한을 확인하세요.")
    actual = urlsplit(page.url)
    expected = urlsplit(url)
    query = parse_qs(actual.query)
    if (redirected or actual.scheme != expected.scheme or actual.netloc != expected.netloc
            or actual.path.rstrip("/") != expected.path or any(query.get(k) != [str(v)] for k, v in params.items())):
        raise DCInsideError("요청한 갤러리의 차단 목록 페이지를 확인할 수 없습니다.")
    if len(page.text) < 16_384 and soup_of(page.text).select_one("form[name=login]"):
        raise ModerationLoginRequired("차단 목록을 열려면 관리자 계정으로 다시 로그인하세요.")
    return page


def _block_search_params(gallery: str, user_id: str | None, nickname: str | None = None) -> dict:
    return {
        "id": gallery,
        "s_type": "search_user_id" if user_id is not None else "search_nickname",
        "s_keyword": user_id if user_id is not None else nickname,
    }


def lookup_blocks(
    gallery: str, *, user_id: str | None, nickname: str | None, storage: LoginStorage | None = None,
    silent: bool = False,
) -> list[dict]:
    validate_gallery(gallery)
    if (user_id is None) == (nickname is None):
        raise DCInsideError("식별 코드 또는 닉네임 중 하나를 지정하세요.")
    if user_id is not None and not re.fullmatch(r"[A-Za-z0-9_-]{1,20}", user_id):
        raise DCInsideError("조회할 식별 코드는 영문·숫자·밑줄·하이픈 1~20자로 입력하세요.")
    if nickname is not None:
        nickname = nickname.strip()
        if not nickname or not nickname.isprintable():
            raise DCInsideError("조회할 닉네임을 한 줄로 입력하세요.")
    cache, saved = _cached_login(storage, silent=silent)
    params = _block_search_params(gallery, user_id, nickname)
    try:
        with requests.Session() as session:
            session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "ko-KR"})
            credentials = _login(session, saved.credentials if saved is not None else None)
            page = _management_page(session, params)
            rows = _read_block_rows(page.text, user_id, nickname)
            _remember_login(cache, credentials, saved, storage)
            return rows
    except EOFError:
        raise DCInsideError("로그인 입력이 중단되었습니다.") from None


def _check_block_permission(session: requests.Session, page, gallery: str) -> str:
    url = urlsplit(page.url)
    if page.url.split("?", 1)[0] != BLOCK_LIST or parse_qs(url.query).get("id") != [gallery]:
        raise DCInsideError("지정한 마이너 갤러리의 관리 페이지를 확인할 수 없습니다.")
    soup = soup_of(page.text)
    direct_control = soup.select_one(
        '#user_block #public_set_div button.btn_code_block[onclick="user_code_avoid_pop()"]'
    )
    template = soup.select_one('script[id="mng-usercode-avoid-tmpl"]')
    if direct_control is None or template is None:
        raise DCInsideError(f"{gallery} 갤러리에서 이 계정의 직접 차단 권한을 확인하지 못했습니다.")
    if any(
        node.has_attr("hidden")
        or node.has_attr("disabled")
        or node.get("aria-disabled") == "true"
        or node.get("aria-hidden") == "true"
        or re.search(r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", node.get("style", ""), re.I)
        for node in (direct_control, *direct_control.parents)
    ):
        raise DCInsideError(f"{gallery} 갤러리에서 이 계정의 직접 차단 메뉴를 사용할 수 없습니다.")
    modes, gallery_ids = set(), set()
    for script in soup.select("script:not([src])"):
        source = script.string or ""
        modes.update(re.findall(r"""\bvar\s+_GALLERY_TYPE_\s*=\s*['"]([A-Za-z]+)['"]""", source))
        gallery_ids.update(re.findall(r"""\bvar\s+mgall_id\s*=\s*['"]([A-Za-z0-9_-]+)['"]""", source))
    if modes != {"M"} or gallery_ids != {gallery} or "users_avoid_btn" not in (template.string or ""):
        raise DCInsideError("갤러리 식별 정보 또는 직접 차단 양식이 예상과 다릅니다.")
    return _gallery_csrf(session)


def _gallery_csrf(session: requests.Session) -> str:
    tokens = {
        cookie.value for cookie in session.cookies
        if cookie.name == "ci_c" and cookie.domain.lstrip(".") in {"dcinside.com", "gall.dcinside.com"}
        and cookie.path == "/" and not cookie.is_expired() and cookie.value
    }
    if len(tokens) != 1:
        raise DCInsideError("갤러리 관리 페이지의 요청 인증값을 확인할 수 없습니다.")
    return tokens.pop()


def _bump_control(soup, post_id: int | None) -> bool:
    """Return whether the raw HTML contains a matching bump handler hint.

    This is not an authoritative permission check: requests does not execute
    the page's JavaScript or evaluate its computed CSS visibility.
    """
    argument = "" if post_id is None else str(post_id)
    pattern = rf"\s*(?:return\s+)?update_bump\s*\(\s*{argument}\s*\)\s*;?\s*"
    # Match all element types because the site has used styled clickable nodes.
    for button in soup.find_all(attrs={"onclick": True}):
        labels = (
            button.get_text(" ", strip=True),
            button.get("aria-label", ""),
            button.get("title", ""),
            button.get("value", ""),
        )
        if not any(re.sub(r"\s+", "", label) == "끌올" for label in labels):
            continue
        if not re.fullmatch(pattern, button["onclick"]):
            continue
        if not any(
            node.has_attr("disabled") or node.has_attr("hidden")
            or node.get("aria-disabled") == "true" or node.get("aria-hidden") == "true"
            or re.search(r"\b(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", node.get("style", ""), re.I)
            for node in (button, *button.parents)
        ):
            return True
    return False


def _check_gallery_type(soup, expected_type: str, *, allow_missing: bool = False) -> None:
    types = {
        match.upper()
        for script in soup.select("script:not([src])")
        for match in re.findall(r"""\b_GALLERY_TYPE_\s*=\s*['"]([^'"\s]+)['"]""", script.string or "")
    }
    if types != {expected_type} and (types or not allow_missing):
        raise DCInsideError("페이지에서 지정한 갤러리 유형을 확인할 수 없습니다.")


def bump_post(
    gallery: str, post_id: int, *, gallery_type="minor", preview=False, check=False, fresh_login=False,
    storage: LoginStorage | None = None, silent: bool = False,
) -> int:
    validate_gallery(gallery)
    if type(post_id) is not int or post_id <= 0:
        raise DCInsideError("글번호는 양의 정수여야 합니다.")
    route, expected_type, prefix = BUMP_ROUTES[gallery_type]
    url = f"https://gall.dcinside.com/{route}/board/view/"
    summary = f"갤러리 {gallery} · 글번호 {post_id}"
    if preview:
        print(f"끌올 미리보기 · {summary}")
        return 0
    cache, saved = _cached_login(storage, fresh=fresh_login, silent=silent)
    try:
        with requests.Session() as session:
            session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "ko-KR"})
            credentials = _login(session, saved.credentials if saved is not None else None)
            page = _request(
                session, "GET", url, params={"id": gallery, "no": post_id}, headers=FRESH_PAGE_HEADERS,
                context="끌올 대상 게시글 조회",
            )
            query = parse_qs(urlsplit(page.url).query)
            if (page.status_code in REDIRECTS or page.url.split("?", 1)[0] != url
                or query.get("id") != [gallery] or query.get("no") != [str(post_id)]):
                raise DCInsideError("지정한 갤러리와 글번호의 본문을 확인할 수 없습니다.")
            soup = soup_of(page.text)
            title = soup.select_one(".title_subject")
            if title is None:
                raise DCInsideError("게시글 본문을 읽을 수 없습니다. 삭제·숨김 또는 로그인 상태를 확인하세요.")
            _check_gallery_type(soup, expected_type)
            referer = page.url
            menu_hint = _bump_control(soup, post_id)
            login_hint = soup.select_one(
                'a[href^="https://sign.dcinside.com/logout"], a[href^="//sign.dcinside.com/logout"]'
            ) is not None
            csrf = _gallery_csrf(session)
            headline = "".join(c for c in title.get_text(" ", strip=True) if c.isprintable())
            if check:
                if login_hint:
                    _remember_login(cache, credentials, saved, storage)
                login_status = "로그인 표시 있음" if login_hint else "로그인 표시 없음"
                menu_status = "메뉴 처리기 흔적 있음" if menu_hint else "메뉴 처리기 흔적 없음"
                print(
                    f"끌올 사전 점검 · {summary} · {headline} · {login_status} · {menu_status} · 서버 권한 미확인"
                )
                return 0
            if not login_hint or not menu_hint:
                print(
                    "안내: CLI가 받은 HTML에서 로그인·메뉴 흔적을 모두 확인하지 못할 수 있습니다. "
                    "서버가 인증, 권한, 글 상태를 판정합니다.",
                    file=sys.stderr,
                )
            print(f"끌올 예정 · {summary} · {headline}", file=sys.stderr)
            if not silent and input("이 글을 끌올하려면 '끌올' 입력: ").strip() != "끌올":
                print("끌올을 취소했습니다.")
                return 1
            result = _submit_bump(session, referer, prefix, {
                "ci_t": csrf, "id": gallery, "_GALLTYPE_": expected_type, "nos[]": post_id,
            })
            if result == 0:
                _remember_login(cache, credentials, saved, storage)
            return result
    except EOFError:
        raise DCInsideError("입력이 중단되었습니다.") from None


def _submit_bump(session: requests.Session, referer: str, prefix: str, fields: dict) -> int:
    unknown = "끌올 반영 여부를 확인할 수 없습니다. 재시도 전에 갤러리 목록을 확인하세요."
    try:
        response = _request(
            session, "POST", f"https://gall.dcinside.com/ajax/{prefix}_manager_board_ajax/update_bump",
            bump=True, data=fields,
            headers={"Referer": referer, "Origin": "https://gall.dcinside.com", "X-Requested-With": "XMLHttpRequest"},
            context="끌올 반영",
        )
        if response.status_code in REDIRECTS:
            raise ValueError("redirect")
        payload = response.json()
    except (DCInsideError, ValueError):
        raise DCInsideError(unknown) from None
    if not isinstance(payload, dict):
        raise DCInsideError(unknown)
    raw_message = payload.get("msg")
    message = "".join(c for c in raw_message if c.isprintable()).strip()[:300] if isinstance(raw_message, str) else ""
    result = payload.get("result")
    if result in (False, "fail", "error", "false"):
        raise DCInsideError(message or "디시인사이드가 끌올 요청을 거부했습니다.")
    if result in (True, "success", "true"):
        print(message or "끌올되었습니다.")
        return 0
    if message:
        print(f"서버 응답 · {message}")
    print(unknown, file=sys.stderr)
    return 2


class BlockSubmissionUnknown(DCInsideError):
    """A request was sent without a definitive response."""


def _submit_block(session: requests.Session, referer: str, fields: dict, *, from_post=False) -> None:
    try:
        response = _request(
            session, "POST", POST_BLOCK if from_post else DIRECT_BLOCK,
            direct_block=not from_post, post_block=from_post,
            data=fields,
            headers={"Referer": referer, "Origin": "https://gall.dcinside.com", "X-Requested-With": "XMLHttpRequest"},
            context="게시글 기준 차단 반영" if from_post else "직접 차단 반영",
        )
        if response.status_code in REDIRECTS:
            raise ValueError("unexpected redirect")
        payload = response.json()
    except (DCInsideError, ValueError):
        raise BlockSubmissionUnknown(
            "차단 반영 여부를 확인할 수 없습니다. 재시도 전에 관리 내역을 확인하세요."
        ) from None
    if isinstance(payload, dict):
        result = payload.get("result")
        if result == "success":
            return
        raw_message = payload.get("msg")
        if result is False or result in ("fail", "failure", "failed", "error", "false"):
            message = (
                "".join(char for char in raw_message if char.isprintable()).strip()[:300]
                if isinstance(raw_message, str) else ""
            )
            raise DCInsideError(message or "디시인사이드가 차단 요청을 거부했습니다.")
        if isinstance(raw_message, str) and raw_message.strip():
            message = "".join(char for char in raw_message if char.isprintable()).strip()[:300]
            raise BlockSubmissionUnknown(f"서버 안내: {message} · 재시도 전에 관리 내역을 확인하세요.")
    raise BlockSubmissionUnknown(
        "예상과 다른 응답을 받았습니다. 재시도 전에 관리 내역을 확인하세요."
    )


def validate_block_reason(reason: str) -> str:
    reason = reason.strip()
    if not reason or not reason.isprintable() or len(reason.encode("utf-16-le")) > 40:
        raise DCInsideError("차단 사유는 한 줄로 20자 이내여야 합니다.")
    return reason


def _block_fields(gallery: str, csrf: str, codes: str, duration: str, reason: str) -> dict:
    reason_code = BLOCK_REASONS.get(reason, 0)
    return {
        "ci_t": csrf, "gallery_id": gallery, "_GALLTYPE_": "M",
        "user_codes": codes, "avoid_hour": BLOCK_DURATIONS[duration][0], "avoid_reason": reason_code,
        "avoid_reason_txt": "" if reason_code else reason,
    }


def _post_block_fields(gallery: str, csrf: str, post_id: int, duration: str, reason: str, *,
                       delete=False, include_ip=False) -> dict:
    fields = _block_fields(gallery, csrf, "", duration, reason)
    del fields["gallery_id"], fields["user_codes"]
    return {**fields, "id": gallery, "nos[]": post_id, "parent": "",
            "del_chk": int(delete), "avoid_type_chk": int(include_ip)}


def _verify_block_post(session: requests.Session, gallery: str, user_id: str, post_id: int) -> str:
    url = "https://gall.dcinside.com/mgallery/board/view/"
    page = _request(
        session, "GET", url, params={"id": gallery, "no": post_id},
        headers=FRESH_PAGE_HEADERS, context=f"차단 근거 글 {post_id} 조회",
    )
    query = parse_qs(urlsplit(page.url).query)
    if (page.status_code in REDIRECTS or page.url.split("?", 1)[0] != url
            or query.get("id") != [gallery] or query.get("no") != [str(post_id)]):
        raise DCInsideError(f"{user_id}의 C 글 {post_id}을 열 수 없습니다.")
    soup = soup_of(page.text)
    # The exact HTTPS minor-gallery post route was verified above.
    _check_gallery_type(soup, "M", allow_missing=True)
    writer = soup.select_one(".gallview_head .gall_writer")
    if soup.select_one(".title_subject") is None or public_user_id(writer) != user_id:
        raise DCInsideError(f"{user_id}의 C 글 {post_id}에서 작성자 식별 코드를 확인할 수 없습니다.")
    return page.url


def _block_batches(user_ids: tuple[str, ...]) -> list[list[str]]:
    if not 1 <= len(user_ids) <= MAX_BATCH_ACCOUNTS:
        raise DCInsideError(f"한 번에 차단할 식별 코드는 1~{MAX_BATCH_ACCOUNTS}개여야 합니다.")
    if any(not re.fullmatch(r"[A-Za-z0-9_-]{1,20}", user_id) for user_id in user_ids):
        raise DCInsideError("차단할 식별 코드는 영문·숫자·밑줄·하이픈 1~20자만 입력하세요.")
    if len(set(user_ids)) != len(user_ids):
        raise DCInsideError("차단할 식별 코드에 중복이 있습니다.")
    batches: list[list[str]] = [[]]
    length = 0
    for user_id in user_ids:
        additional = len(user_id) + bool(batches[-1])
        if length + additional > BLOCK_INPUT_LIMIT:
            batches.append([])
            additional = len(user_id)
            length = 0
        batches[-1].append(user_id)
        length += additional
    return batches


def _block_history_pages(session, base_params: dict, page_limit: int, *, first_page=None, user_id=None, controls=False):
    expected_url = urlsplit(BLOCK_LIST)
    seen_records = set()
    for number in range(1, page_limit + 1):
        params = {**base_params, "page": number} if number > 1 else base_params
        page = first_page if number == 1 and first_page is not None else _management_page(session, params)
        current_url = urlsplit(page.url)
        query = parse_qs(current_url.query)
        if (
            current_url[:3] != expected_url[:3]
            or any(query.get(key) != [value] for key, value in base_params.items())
            or query.get("page", ["1"]) != [str(number)]
        ):
            raise DCInsideError("요청한 차단 목록 페이지가 열리지 않았습니다.")

        records = _read_block_rows(page.text, user_id, None, **({"controls": True} if controls else {}))
        record_ids = tuple((r["record_id"], r["account"], r["processed_at"]) for r in records)
        if record_ids and record_ids in seen_records:
            raise DCInsideError("차단 목록에서 같은 검색 결과가 반복됩니다.")
        seen_records.add(record_ids)
        yield records

        next_pages = set()
        for link in soup_of(page.text).select(".bottom_paging_box a[href], .bottom_paging_wrap a[href]"):
            target = urlsplit(urljoin(page.url, link["href"]))
            link_params = parse_qs(target.query)
            value = link_params.get("page", [""])[0]
            if target[:3] == expected_url[:3] and re.fullmatch(r"[0-9]{1,9}", value):
                if any(key in link_params and link_params[key] != [expected] for key, expected in base_params.items()):
                    continue
                if int(value) > number:
                    next_pages.add(int(value))
        if not next_pages:
            return
        if number + 1 not in next_pages:
            raise DCInsideError("차단 검색 결과의 다음 페이지를 확인할 수 없습니다.")
    raise DCInsideError(f"차단 목록이 {page_limit:,}페이지를 넘습니다.")


def _is_currently_blocked(session: requests.Session, gallery: str, user_id: str) -> bool:
    params = _block_search_params(gallery, user_id)
    has_unknown_status = False
    for records in _block_history_pages(session, params, BLOCK_SEARCH_PAGE_LIMIT, user_id=user_id):
        statuses = {re.sub(r"\s+", "", record["status"]) for record in records}
        if "차단중" in statuses:
            return True
        has_unknown_status |= bool(statuses - INACTIVE_BLOCK_STATUSES)
    if has_unknown_status:
        raise DCInsideError("차단 목록의 상태 표시를 판별할 수 없습니다.")
    return False


@dataclass(frozen=True)
class BlockSession:
    gallery: str
    session: requests.Session
    page: requests.Response
    csrf: str
    cache: ModerationLoginCache | None
    saved: SavedLogin | None
    credentials: Credentials
    storage: LoginStorage | None

    def remember(self) -> None:
        _remember_login(self.cache, self.credentials, self.saved, self.storage)


@contextmanager
def open_block_session(gallery: str, storage: LoginStorage | None = None, *, silent: bool = False):
    validate_gallery(gallery)
    cache, saved = _cached_login(storage, silent=silent)
    try:
        with requests.Session() as session:
            session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "ko-KR"})
            credentials = _login(session, saved.credentials if saved is not None else None)
            page = _management_page(session, {"id": gallery})
            csrf = _check_block_permission(session, page, gallery)
            yield BlockSession(gallery, session, page, csrf, cache, saved, credentials, storage)
    except EOFError:
        raise DCInsideError("입력이 중단되었습니다.") from None


def _blocked_user_ids(session: requests.Session, gallery: str, user_ids: tuple[str, ...]) -> set[str]:
    excluded = set()
    for index, user_id in enumerate(user_ids, 1):
        try:
            if _is_currently_blocked(session, gallery, user_id):
                excluded.add(user_id)
        except DCInsideError as exc:
            raise DCInsideError(f"{user_id} 차단 상태 확인 실패 · {exc} · 차단 요청 미전송") from None
        if index % 10 == 0 and index < len(user_ids):
            print(f"기존 차단 확인 중 · {index}/{len(user_ids)}개 계정", file=sys.stderr)
    return excluded


def preview_blocked_accounts(auth: BlockSession, user_ids: tuple[str, ...]) -> set[str]:
    print(f"기존 차단 확인 중 · 갤러리 {auth.gallery} · 후보 {len(user_ids):,}개 계정", file=sys.stderr)
    return active_block_ids(auth.session, auth.gallery, auth.page, user_ids,
                            progress=lambda message: print(message, file=sys.stderr))


def active_block_ids(session, gallery, first_page, user_ids, *, progress=lambda _message: None, cancel=None):
    if len(user_ids) <= 10:
        active = set()
        for user_id in user_ids:
            if cancel is not None and cancel.is_set():
                raise DCInsideError("차단 목록 확인을 중지했습니다.")
            if _is_currently_blocked(session, gallery, user_id):
                active.add(user_id)
        return active

    candidate_ids = {user_id.casefold() for user_id in user_ids}
    active: set[str] = set()
    unknown: set[str] = set()
    # Enumerate the gallery's moderation pages once for a large candidate
    # list. Looking up every candidate separately would make far more requests.
    pages = _block_history_pages(
        session, {"id": gallery}, BLOCK_LIST_PAGE_LIMIT, first_page=first_page,
    )
    for number, records in enumerate(pages, 1):
        if cancel is not None and cancel.is_set():
            raise DCInsideError("차단 목록 확인을 중지했습니다.")
        for record in records:
            identity = _block_identity(record["account"])
            if identity is None or (user_id := identity[1].casefold()) not in candidate_ids:
                continue
            status = re.sub(r"\s+", "", record["status"])
            if status == "차단중":
                active.add(user_id)
            elif status not in INACTIVE_BLOCK_STATUSES:
                unknown.add(user_id)
        if active == candidate_ids:
            break
        if number % 20 == 0:
            progress(f"기존 차단 목록 · {number:,}페이지 확인 · {len(active):,}개 계정 차단 중")
    if unknown - active:
        raise DCInsideError("후보 계정의 차단 상태를 판별할 수 없습니다.")
    return {user_id for user_id in user_ids if user_id.casefold() in active}


def block_accounts(
    gallery: str, user_ids: tuple[str, ...], duration: str, reason: str, *,
    confirm_from_flag=False, storage: LoginStorage | None = None, exclude_blocked: bool = False,
    auth: BlockSession | None = None, post_ids: dict[str, int] | None = None, silent: bool = False,
) -> int:
    validate_gallery(gallery)
    reason = validate_block_reason(reason)
    batches = _block_batches(user_ids)
    if post_ids is not None and (
        post_ids.keys() != set(user_ids)
        or any(type(value) is not int or value < 1 for value in post_ids.values())
        or len(set(post_ids.values())) != len(post_ids)
    ):
        raise DCInsideError("차단할 계정과 C의 최신 글번호가 일치하지 않습니다.")
    label = BLOCK_DURATIONS[duration][1]
    try:
        with (open_block_session(gallery, storage, silent=silent) if auth is None else nullcontext(auth)) as current:
            if current.gallery != gallery:
                raise DCInsideError("검토한 차단 목록과 제출 갤러리가 다릅니다.")
            session, page, csrf = current.session, current.page, current.csrf
            if exclude_blocked:
                print(f"기존 차단 확인 중 · 갤러리 {gallery} · 선택 {len(user_ids)}개 계정", file=sys.stderr)
                excluded = _blocked_user_ids(session, gallery, user_ids)
                if excluded:
                    print(
                        f"이미 차단 중인 계정 {len(excluded)}개 제외 · "
                        + ", ".join(user_id for user_id in user_ids if user_id in excluded),
                        file=sys.stderr,
                    )
                else:
                    print("이미 차단 중인 계정 0개", file=sys.stderr)
                user_ids = tuple(user_id for user_id in user_ids if user_id not in excluded)
                if not user_ids:
                    current.remember()
                    print("선택한 계정이 모두 차단 중입니다. 새로 차단할 계정이 없습니다.")
                    return 0
                batches = _block_batches(user_ids)
                csrf = _gallery_csrf(session)
            if post_ids is not None:
                print(f"C의 최신 글 확인 중 · 선택 {len(user_ids)}개 계정", file=sys.stderr)
                referers = {}
                for user_id in user_ids:
                    try:
                        referers[user_id] = _verify_block_post(session, gallery, user_id, post_ids[user_id])
                    except DCInsideError as exc:
                        raise DCInsideError(f"{exc} · 차단 요청 미전송") from None
                batches = [[user_id] for user_id in user_ids]
                csrf = _gallery_csrf(session)
            method = BLOCK_METHODS["direct" if post_ids is None else "latest-post"]
            print(
                f"일괄 차단 예정 · 갤러리 {gallery} · {len(user_ids)}개 계정 · "
                f"{method} · 기간 {label} · 사유 {reason} · {len(batches)}개 요청",
                file=sys.stderr,
            )
            recipients = user_ids if post_ids is None else tuple(f"{uid} (글 {post_ids[uid]})" for uid in user_ids)
            print(f"대상 식별 코드 · {', '.join(recipients)}", file=sys.stderr)
            if silent or confirm_from_flag:
                print("명령 옵션으로 최종 입력을 생략합니다.", file=sys.stderr)
            elif input("이 목록을 차단하려면 '차단' 입력: ").strip() != "차단":
                print("차단을 취소했습니다.")
                return 1
            confirmed = 0
            for index, batch in enumerate(batches, 1):
                try:
                    if post_ids is None:
                        fields = _block_fields(gallery, csrf, "\n".join(batch), duration, reason)
                        _submit_block(session, page.url, fields)
                    else:
                        user_id = batch[0]
                        fields = _post_block_fields(gallery, csrf, post_ids[user_id], duration, reason)
                        _submit_block(session, referers[user_id], fields, from_post=True)
                except (DCInsideError, KeyboardInterrupt) as exc:
                    interrupted = isinstance(exc, KeyboardInterrupt)
                    unknown = interrupted or isinstance(exc, BlockSubmissionUnknown)
                    state = "반영 여부 미확인" if unknown else "서버 거절"
                    pending = len(user_ids) - confirmed - len(batch)
                    print(
                        f"일괄 차단 중단 · 성공 응답 {confirmed}개 계정 · "
                        f"묶음 {index}/{len(batches)} {state} {len(batch)}개 계정 · 미전송 {pending}개 계정",
                        file=sys.stderr,
                    )
                    print(f"중단된 묶음 · {', '.join(batch)}", file=sys.stderr)
                    if interrupted:
                        print("재시도 전에 관리 내역을 확인하세요.", file=sys.stderr)
                        return 130
                    raise
                confirmed += len(batch)
                print(
                    f"서버 성공 응답 · 묶음 {index}/{len(batches)} · {', '.join(batch)}",
                    file=sys.stderr,
                )
            current.remember()
    except EOFError:
        raise DCInsideError("입력이 중단되었습니다.") from None
    print(f"일괄 차단 완료 · 갤러리 {gallery} · {len(user_ids)}개 계정")
    return 0


def block_account(
    gallery: str, user_id: str, duration: str, reason: str, *,
    preview=False, confirm_from_flag=False, storage: LoginStorage | None = None, silent: bool = False,
) -> int:
    validate_gallery(gallery)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,20}", user_id):
        raise DCInsideError("차단할 식별 코드는 영문·숫자·밑줄·하이픈 1~20자로 한 건만 입력하세요.")
    reason = validate_block_reason(reason)
    label = BLOCK_DURATIONS[duration][1]
    summary = f"갤러리 {gallery} · 식별 코드 {user_id} · 기간 {label} · 사유 {reason}"
    if preview:
        print(f"직접 차단 미리보기 · {summary}")
        return 0

    cache, saved = _cached_login(storage, silent=silent)
    confirmed = silent or confirm_from_flag
    try:
        with requests.Session() as session:
            session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "ko-KR"})
            credentials = _login(session, saved.credentials if saved is not None else None)
            page = _management_page(session, {"id": gallery})
            csrf = _check_block_permission(session, page, gallery)
            status = "직접 차단 제출 · 명령 옵션으로 확인" if confirmed else "직접 차단 예정"
            print(f"{status} · {summary}", file=sys.stderr)
            if not confirmed and input("이 계정을 차단하려면 '차단' 입력: ").strip() != "차단":
                print("차단을 취소했습니다.")
                return 1
            # The web form sends no 'nos' field when no rows are selected.
            _submit_block(session, page.url, _block_fields(gallery, csrf, user_id, duration, reason))
            _remember_login(cache, credentials, saved, storage)
    except EOFError:
        raise DCInsideError("입력이 중단되었습니다.") from None
    print(f"차단되었습니다. · {summary}")
    return 0
