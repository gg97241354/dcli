"""Single-record manager changes with fresh preflight and read-back."""
import re
from urllib.parse import parse_qs, urlsplit

from . import moderation as m
from .errors import DCInsideError


def history(auth, uid):
    pages = m._block_history_pages(auth.session, m._block_search_params(auth.gallery, uid),
                                   m.BLOCK_SEARCH_PAGE_LIMIT, user_id=uid, controls=True)
    return [r for page in pages for r in page if m._block_identity(r["account"])[1] == uid]


def active(rows):
    return [r for r in rows if "".join(r["status"].split()) == "차단중"]


def inspect_post(auth, pid):
    url = "https://gall.dcinside.com/mgallery/board/view/"
    page = m._request(auth.session, "GET", url, params={"id": auth.gallery, "no": pid},
                      headers=m.FRESH_PAGE_HEADERS)
    query = parse_qs(urlsplit(page.url).query)
    if (page.status_code != 200 or page.url.split("?")[0] != url or
            query.get("id") != [auth.gallery] or query.get("no") != [str(pid)]):
        raise DCInsideError("요청한 게시글을 확인할 수 없습니다.")
    soup = m.soup_of(page.text)
    m._check_gallery_type(soup, "M")
    title = soup.select_one(".title_subject")
    controls = []
    for script in soup.select("script#minor_manager_view_buttons-tmpl"):
        for button in m.soup_of(script.decode_contents()).select("button.btn_user_control[onclick]:not([disabled])"):
            match = re.fullmatch(r"update_recom\('([A-Z]+)',\s*" + str(pid) + r"\);?", button["onclick"].strip())
            if match and match[1] in ("SET", "REL"):
                controls.append((match[1], button.get("data-headtype")))
    if len(controls) != 1 or title is None:
        raise DCInsideError("개념글 관리 버튼 또는 권한을 확인할 수 없습니다.")
    return (*controls[0], "".join(c for c in title.get_text(strip=True) if c.isprintable()), page.url)


def submit(auth, url, referer, fields):
    try:
        response = m._request(auth.session, "POST", url, release=url == m.RELEASE, concept=url == m.CONCEPT,
                              data={**fields, "ci_t": m._gallery_csrf(auth.session), "_GALLTYPE_": "M"},
                              headers={"Referer": referer, "X-Requested-With": "XMLHttpRequest",
                                       "Origin": "https://gall.dcinside.com"})
        data = response.json()
    except (DCInsideError, ValueError):
        return  # Read back even after a lost response. Never send twice.
    if isinstance(data, dict) and data.get("result") in ("fail", "error", False):
        raise DCInsideError("서버가 요청을 거부했습니다. 관리 권한과 대상을 확인하세요.")


def run(args):
    g = args.gallery
    release = args.moderation_action == "unblock"
    with m.open_block_session(g, silent=args.silent) as auth:
        if release:
            uid = args.user_id
            rows = active(history(auth, uid))
            if len(rows) != 1 or not rows[0]["release"]:
                raise DCInsideError("해제 가능한 활성 계정 차단이 정확히 한 건이어야 합니다.")
            row = rows[0]
            label = f"{g} · {uid} · 기록 {row['record_id']} · {row['duration']} · {row['reason']} · 차단 해제"
        else:
            pid = args.post_id
            before = inspect_post(auth, pid)
            if before[0] != args.mode:
                raise DCInsideError("이미 요청한 개념글 상태입니다.")
            if args.mode == "SET" and before[1] == "obstruct":
                raise DCInsideError("개념글을 허용하지 않는 말머리입니다.")
            label = f"{g} · #{pid} · {before[2]} · 개념글 " + ("등록" if args.mode == "SET" else "해제")
        print("사전 확인 · " + "".join(c for c in label if c.isprintable()))
        if args.check:
            return 0
        if not args.silent and input("실행하려면 '확인' 입력 > ").strip() != "확인":
            return 1
        if release:
            if active(history(auth, uid)) != rows:
                raise DCInsideError("차단 내역이 바뀌어 중단했습니다.")
            submit(auth, m.RELEASE, auth.page.url, {"gallery_id": g, "avoid_type": "R",
                                                    "nos[]": row["release"], "ano": 0})
        else:
            if inspect_post(auth, pid) != before:
                raise DCInsideError("대상 글 또는 메뉴가 변경되었습니다.")
            submit(auth, m.CONCEPT, before[3], {"id": g, "nos[]": pid, "mode": args.mode})
        try:
            if release:
                after = history(auth, uid)
                ok = not active(after) and any(r["record_id"] == row["record_id"] and
                    "".join(r["status"].split()) in ("해제", "해제됨", "차단해제", "차단해제됨") for r in after)
            else:
                ok = inspect_post(auth, pid)[0] != args.mode
        except DCInsideError:
            ok = False
        if not ok:
            raise DCInsideError("반영 여부 미확인 · 재전송 전 관리 내역을 확인하세요.")
        print("반영 확인 완료")
        return 0
