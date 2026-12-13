"""Change one post's heading using the options offered to the signed-in account."""
from dataclasses import dataclass
import re

import requests

from .admin_moderation import _validate_page
from .client import FRESH_PAGE_HEADERS, USER_AGENT, validate_gallery
from .errors import DCInsideError
from .moderation import (
    POST_FLAIR, REDIRECTS, BlockSubmissionUnknown, _cached_login, _check_gallery_type, _gallery_csrf,
    _login, _remember_login, _request,
)
from .parsing import soup_of, subject_text

VIEW = "https://gall.dcinside.com/mgallery/board/view/"


@dataclass(frozen=True)
class FlairOption:
    id: str
    label: str
    clears_recommendation: bool


@dataclass(frozen=True)
class FlairTarget:
    url: str
    title: str
    subject: str
    options: tuple[FlairOption, ...]
    protected: bool

    def option(self, label):
        matches = [option for option in self.options if option.label == label]
        if len(matches) != 1:
            raise DCInsideError("사용 가능한 말머리 이름을 하나로 확인할 수 없습니다. --list로 확인하세요.")
        return matches[0]


def enabled_control(element):
    return not any(node.has_attr("disabled") or node.get("aria-disabled") == "true"
                   for node in (element, *element.parents))


def inspect_flair(session, gallery, post_id):
    validate_gallery(gallery)
    if type(post_id) is not int or post_id <= 0:
        raise DCInsideError("글번호는 양의 정수여야 합니다.")
    query = {"id": gallery, "no": post_id}
    page = _request(session, "GET", VIEW, params=query, headers=FRESH_PAGE_HEADERS, context="말머리 대상 조회")
    _validate_page(page, VIEW, query)
    soup = soup_of(page.text)
    _check_gallery_type(soup, "M", allow_missing=True)
    title = soup.select_one(".gallview_head .title_subject, .title_subject")
    heading = title.parent.select_one(".title_headtext") if title is not None else None
    if heading is None or not (subject := subject_text(heading)):
        raise DCInsideError("대상 글의 현재 말머리를 확인하지 못했습니다.")
    template = soup.select_one('script#minor_manager_view_buttons-tmpl[type="text/x-jquery-tmpl"]')
    menu = soup_of(template.string).select_one(".mng_subject_sel") if template and template.string else None
    rendered_menu = soup.select_one(".mng_subject_sel")
    options = []
    elements = []
    for container in (menu, rendered_menu):
        if container is not None:
            elements.extend(container.select("[onclick][data-value]"))
    for element in elements:
        if not re.fullmatch(r"\s*(?:return\s+)?chg_headtext\s*\(\s*this\s*\)\s*;?\s*", element["onclick"]):
            continue
        if not enabled_control(element):
            continue
        ident = element["data-value"]
        label = element.get_text(" ", strip=True)
        if not re.fullmatch(r"\d+", ident) or not label or not label.isprintable():
            continue
        option = FlairOption(ident, label, element.get("data-type") == "obstruct")
        if option not in options:
            options.append(option)
    if not options:
        raise DCInsideError("이 글의 말머리 변경 메뉴를 확인하지 못했습니다. 매니저·부매니저 권한을 확인하세요.")
    protected = soup.select_one(f'tr[data-no="{post_id}"][data-type="icon_notice"], '
                                f'tr[data-no="{post_id}"][data-type="icon_slow"]') is not None
    return FlairTarget(page.url, title.get_text(" ", strip=True), subject, tuple(options), protected)


def change_flair(session, gallery, post_id, before, option, *, stopping=None):
    current = inspect_flair(session, gallery, post_id)
    if current.protected or current.title != before.title or current.subject != before.subject or current.option(option.label) != option:
        raise DCInsideError("게시글 상태 또는 말머리 옵션이 달라져 변경을 보류합니다.")
    if current.subject == option.label:
        return "이미 지정된 말머리"
    if stopping is not None and stopping.is_set():
        raise DCInsideError("말머리 변경이 중단되었습니다.")
    fields = {"ci_t": _gallery_csrf(session), "id": gallery, "no": post_id, "headtext": option.id, "_GALLTYPE_": "M"}
    try:
        response = _request(session, "POST", POST_FLAIR, flair=True, data=fields, context="말머리 반영",
                            headers={"Referer": current.url, "Origin": "https://gall.dcinside.com",
                                     "X-Requested-With": "XMLHttpRequest"})
        payload = response.json() if response.status_code not in REDIRECTS else None
    except (DCInsideError, ValueError):
        payload = None
    result = payload.get("result") if isinstance(payload, dict) else None
    if result in (False, "fail", "failed", "error", "false"):
        raise DCInsideError("서버가 말머리 변경을 거절했습니다.")
    if result == "success":
        return f"{current.subject} → {option.label}"
    try:
        after = inspect_flair(session, gallery, post_id)
    except DCInsideError:
        after = None
    if after and after.title == current.title and after.subject == option.label:
        return f"{current.subject} → {option.label} (재조회 확인)"
    raise BlockSubmissionUnknown("말머리 변경 반영 여부를 확인할 수 없습니다. 게시글을 확인하세요.")


def run(args):
    validate_gallery(args.gallery)
    cache, saved = _cached_login(args.login_storage, fresh=args.fresh_login, silent=args.silent)
    try:
        with requests.Session() as session:
            session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "ko-KR"})
            credentials = _login(session, saved.credentials if saved else None)
            target = inspect_flair(session, args.gallery, args.post_id)
            _remember_login(cache, credentials, saved, args.login_storage)
            print(f"{args.gallery} #{args.post_id} · {target.subject} · 말머리 변경 메뉴 확인")
            if args.list:
                for option in target.options:
                    note = " · 개념글 해제 가능" if option.clears_recommendation else ""
                    print(f"{option.id}  {option.label}{note}")
                return 0
            option = target.option(args.to)
            print(f"{target.subject} → {option.label}")
            if option.clears_recommendation:
                print("이 말머리로 옮기면 개념글이 해제될 수 있습니다.")
            if target.protected:
                raise DCInsideError("공지·고정글 말머리 변경을 보류합니다.")
            if args.check or target.subject == option.label:
                return 0
            if not args.silent and input("말머리를 바꾸려면 '변경' 입력: ").strip() != "변경":
                return 1
            print(change_flair(session, args.gallery, args.post_id, target, option))
            return 0
    except EOFError:
        raise DCInsideError("계정 또는 확인 입력이 중단되었습니다.") from None
