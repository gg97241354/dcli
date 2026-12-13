"""Moderation operations for a caller-owned, signed-in session. No terminal I/O."""

from dataclasses import dataclass
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from .client import validate_gallery
from .errors import DCInsideError
from .moderation import (
    BUMP_ROUTES, FRESH_PAGE_HEADERS, MAX_BATCH_ACCOUNTS, REDIRECTS,
    BlockSubmissionUnknown, ModerationLoginRequired, ModerationTargetUnavailable,
    _block_batches, _block_fields, _check_block_permission,
    _check_gallery_type, _gallery_csrf, _is_currently_blocked, _management_page, _post_block_fields,
    _read_block_rows, _request, _submit_block, _block_search_params, active_block_ids,
    validate_block_reason,
)
from .parsing import public_user_id, soup_of


@dataclass(frozen=True)
class Target:
    post_id: int
    user_id: str | None
    title: str
    anonymous: bool
    protected: bool
    url: str
    single_delete: bool = False


DELETE_ONE_TYPES = {"icon_notice", "icon_recomimg"}


@dataclass(frozen=True)
class ModerationResult:
    confirmed: tuple[str, ...]
    skipped: tuple[str, ...] = ()
    error: str = ""
    unknown: tuple[str, ...] = ()
    unsent: tuple[str, ...] = ()
    invalid: tuple[str, ...] = ()

    def message(self):
        success = f"성공 응답 {len(self.confirmed)}건"
        if self.confirmed:
            success += f" ({', '.join(self.confirmed)})"
        parts = [success]
        for label, ids in (("기존 차단 제외", self.skipped), ("반영 미확인", self.unknown), ("미전송", self.unsent)):
            if ids:
                parts.append(f"{label} {len(ids)}건 ({', '.join(ids)})")
        if self.error:
            parts.append(self.error)
        summary = " · ".join(parts)
        if self.invalid:
            summary += f"\n\n글 확인 실패로 제외 {len(self.invalid)}건\n" + "\n".join(self.invalid)
        return summary


def lookup(session, gallery, *, user_id=None, nickname=None):
    validate_gallery(gallery)
    page = _management_page(session, _block_search_params(gallery, user_id, nickname))
    return _read_block_rows(page.text, user_id, nickname)


def blocked_candidates(session, gallery, candidates, *, progress, cancel):
    validate_gallery(gallery)
    page = _management_page(session, {"id": gallery})
    return active_block_ids(session, gallery, page, tuple(c.user_id for c in candidates), progress=progress, cancel=cancel)


def _cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise DCInsideError("작업을 중지했습니다.")


def _validate_page(page, url, query):
    actual = urlsplit(page.url)
    if (page.status_code in REDIRECTS or page.url.split("?", 1)[0].rstrip("/") != url.rstrip("/")
            or any(parse_qs(actual.query).get(key) != [str(value)] for key, value in query.items())):
        raise DCInsideError("지정한 갤러리 또는 게시글을 열 수 없습니다.")


def verify_management_access(session, gallery, gallery_type="minor"):
    """Verify the protected table read by CLI moderation lookup, without submitting anything."""
    validate_gallery(gallery)
    route, _code, _prefix = BUMP_ROUTES[gallery_type]
    url = f"https://gall.dcinside.com/{route}/management/block"
    page = _management_page(session, {"id": gallery}, url=url)
    _read_block_rows(page.text, None, None)


def inspect_target(session, gallery, post_id, gallery_type="minor"):
    target, _ = read_target_page(session, gallery, post_id, gallery_type)
    return target


def read_target_page(session, gallery, post_id, gallery_type="minor"):
    validate_gallery(gallery)
    if type(post_id) is not int or post_id <= 0:
        raise DCInsideError("글번호는 1 이상이어야 합니다.")
    route, code, _prefix = BUMP_ROUTES[gallery_type]
    url = f"https://gall.dcinside.com/{route}/board/view/"
    query = {"id": gallery, "no": post_id}
    page = _request(session, "GET", url, params=query, headers=FRESH_PAGE_HEADERS, context="관리 대상 게시글 조회")
    if page.status_code in REDIRECTS:
        destination = urlsplit(urljoin(page.url, page.headers.get("Location", "")))
        if destination.scheme == "https" and destination.hostname in {"sign.dcinside.com", "sso.dcinside.com"}:
            raise ModerationLoginRequired("게시글 확인 중 관리자 로그인 세션이 만료됐습니다.")
    try:
        _validate_page(page, url, query)
    except DCInsideError as exc:
        raise ModerationTargetUnavailable(str(exc)) from None
    soup = soup_of(page.text)
    if soup.select_one("form[name=login]") and not soup.select_one(".gallview_head .title_subject"):
        raise ModerationLoginRequired("게시글을 확인하려면 관리자 계정으로 로그인해야 합니다.")
    writer = soup.select_one(".gallview_head .gall_writer")
    title = soup.select_one(".gallview_head .title_subject, .title_subject")
    if title is None or writer is None:
        raise ModerationTargetUnavailable(f"게시글 {post_id}의 제목 또는 작성자 정보를 읽을 수 없습니다.")
    try:
        # Validated path, gallery and post number are sufficient if the page omitted its JS type.
        _check_gallery_type(soup, code, allow_missing=True)
    except DCInsideError as exc:
        raise ModerationTargetUnavailable(str(exc)) from None
    user_id = public_user_id(writer)
    anonymous = bool(writer and not user_id and (writer.get("data-ip") or writer.select_one(".ip")))
    row = soup.select_one(f'tr[data-no="{post_id}"][data-type]')
    kind = row.get("data-type") if row is not None else None
    return Target(post_id, user_id, title.get_text(" ", strip=True), anonymous,
                  kind in {"icon_notice", "icon_slow"}, page.url, kind in DELETE_ONE_TYPES), page


def _result_request(session, url, referer, fields, *, bump=False, delete=False):
    try:
        response = _request(
            session, "POST", url, bump=bump, delete_post=delete, data=fields,
            context="끌올" if bump else "게시글 삭제",
            headers={"Referer": referer, "Origin": "https://gall.dcinside.com", "X-Requested-With": "XMLHttpRequest"},
        )
        payload = response.json() if response.status_code not in REDIRECTS else None
    except (DCInsideError, ValueError):
        raise BlockSubmissionUnknown("서버 반영 여부를 확인할 수 없습니다. 관리 내역을 확인하세요.") from None
    result = payload.get("result") if isinstance(payload, dict) else None
    if result is True or result in ("success", "true"):
        return
    if result is False or result in ("fail", "failed", "error", "false"):
        raise DCInsideError("서버가 관리 작업을 거절했습니다.")
    raise BlockSubmissionUnknown("서버 반영 여부를 확인할 수 없습니다. 관리 내역을 확인하세요.")


def _post_ids(post_ids):
    ids = tuple(post_ids)
    if (not 1 <= len(ids) <= MAX_BATCH_ACCOUNTS or any(type(pid) is not int or pid <= 0 for pid in ids)
            or len(set(ids)) != len(ids)):
        raise DCInsideError(f"1 이상의 글번호를 중복 없이 최대 {MAX_BATCH_ACCOUNTS}개 지정하세요.")
    return ids


def _submit_posts(session, gallery, ids, gallery_type, *, delete=False):
    route, code, prefix = BUMP_ROUTES[gallery_type]
    path = "delete_list" if delete else "update_bump"
    _result_request(
        session, f"https://gall.dcinside.com/ajax/{prefix}_manager_board_ajax/{path}",
        f"https://gall.dcinside.com/{route}/board/lists/?id={gallery}",
        {"ci_t": _gallery_csrf(session), "id": gallery, "_GALLTYPE_": code, "nos[]": list(ids)},
        **({"delete": True} if delete else {"bump": True}),
    )


def bump_posts(session, gallery, post_ids, *, gallery_type="minor", progress, cancel):
    validate_gallery(gallery)
    ids = _post_ids(post_ids)
    _cancel(cancel)
    verify_management_access(session, gallery, gallery_type)
    for index, pid in enumerate(ids, 1):
        _cancel(cancel)
        progress(f"끌올 대상 확인 {index}/{len(ids)} · 글 {pid}")
        target = inspect_target(session, gallery, pid, gallery_type)
        if target.protected:
            raise DCInsideError(f"공지 또는 고정글 {pid}은 끌올할 수 없습니다.")
    _cancel(cancel)
    progress(f"끌올 요청 제출 중 · {len(ids)}개")
    _submit_posts(session, gallery, ids, gallery_type)
    return ModerationResult(tuple(map(str, ids)))


def delete_posts(session, gallery, post_ids, *, gallery_type="minor", progress, cancel):
    validate_gallery(gallery)
    ids = _post_ids(post_ids)
    _cancel(cancel)
    verify_management_access(session, gallery, gallery_type)
    valid, invalid = [], []
    for index, pid in enumerate(ids, 1):
        _cancel(cancel)
        progress(f"삭제 대상 확인 {index}/{len(ids)} · 글 {pid}")
        try:
            target = inspect_target(session, gallery, pid, gallery_type)
        except ModerationTargetUnavailable as exc:
            invalid.append(f"글 {pid} · {exc}")
            continue
        if target.single_delete and len(ids) > 1:
            raise DCInsideError(f"개념글 또는 공지인 글 {pid}은 한 건씩 삭제할 수 있습니다.")
        valid.append(pid)
    if not valid:
        return ModerationResult((), invalid=tuple(invalid))
    _cancel(cancel)
    labels = tuple(map(str, valid))
    progress(f"삭제 요청 제출 중 · {len(valid)}개")
    try:
        _submit_posts(session, gallery, valid, gallery_type, delete=True)
    except BlockSubmissionUnknown as exc:
        return ModerationResult((), error=str(exc), unknown=labels, invalid=tuple(invalid))
    return ModerationResult(labels, invalid=tuple(invalid))


def block_targets(session, gallery, targets, duration, reason, *, method="direct", exclude_blocked=False,
                  include_ip=False, delete=False, progress, cancel):
    validate_gallery(gallery)
    reason = validate_block_reason(reason)
    targets = tuple(targets)
    if not 1 <= len(targets) <= MAX_BATCH_ACCOUNTS:
        raise DCInsideError(f"대상은 1~{MAX_BATCH_ACCOUNTS}개를 선택하세요.")
    if method not in {"direct", "latest-post"}:
        raise DCInsideError("지원하지 않는 차단 방식입니다.")
    if method == "direct" and (delete or include_ip):
        raise DCInsideError("IP 차단과 글 삭제는 글 기준 차단에서 선택할 수 있습니다.")
    accounts = tuple(uid for uid, _pid in targets if uid)
    if accounts:
        _block_batches(accounts)
    if method == "direct" and len(accounts) != len(targets):
        raise DCInsideError("직접 차단할 식별 코드가 없습니다.")
    if method != "direct" and len({pid for _, pid in targets}) != len(targets):
        raise DCInsideError("같은 게시글이 두 번 선택되었습니다.")
    if method == "direct":
        page = _management_page(session, {"id": gallery})
        _check_block_permission(session, page, gallery)
    else:
        verify_management_access(session, gallery)
    skipped = []
    invalid = []
    prepared = []
    remaining_ids = []
    for index, (uid, pid) in enumerate(targets, 1):
        _cancel(cancel)
        progress(f"차단 대상 확인 {index}/{len(targets)}")
        if exclude_blocked and uid and _is_currently_blocked(session, gallery, uid):
            skipped.append(uid)
            continue
        if method == "direct":
            remaining_ids.append(uid)
        else:
            try:
                source = inspect_target(session, gallery, pid)
                if (uid and source.user_id != uid) or (not uid and (not include_ip or not source.anonymous)):
                    raise ModerationTargetUnavailable("게시글 작성자가 선택한 대상과 다릅니다.")
            except ModerationTargetUnavailable as exc:
                if len(targets) == 1:
                    raise DCInsideError(f"글 {pid} · {exc} · 차단 요청 미전송") from None
                invalid.append(f"{uid or '유동'} · 글 {pid} · {exc}")
                continue
            prepared.append(((uid or str(pid),), source.url, source.post_id))
    if remaining_ids:
        prepared = [(tuple(batch), page.url, None) for batch in _block_batches(tuple(remaining_ids))]
    invalid = tuple(invalid)
    confirmed = []
    for index, (labels, referer, post_id) in enumerate(prepared):
        unsent = tuple(item for keys, _, _ in prepared[index + 1:] for item in keys)
        if cancel is not None and cancel.is_set():
            return ModerationResult(tuple(confirmed), tuple(skipped), "작업을 중지했습니다.", unsent=labels + unsent, invalid=invalid)
        try:
            csrf = _gallery_csrf(session)
        except DCInsideError as exc:
            return ModerationResult(tuple(confirmed), tuple(skipped), str(exc), unsent=labels + unsent, invalid=invalid)
        try:
            progress(f"차단 제출 {index + 1}/{len(prepared)} · 글 확인 제외 {len(invalid)}건")
            if post_id is None:
                _submit_block(session, referer, _block_fields(gallery, csrf, "\n".join(labels), duration, reason))
            else:
                fields = _post_block_fields(gallery, csrf, post_id, duration, reason, delete=delete, include_ip=include_ip)
                _submit_block(session, referer, fields, from_post=True)
        except BlockSubmissionUnknown as exc:
            return ModerationResult(tuple(confirmed), tuple(skipped), str(exc), labels, unsent, invalid)
        except DCInsideError as exc:
            return ModerationResult(tuple(confirmed), tuple(skipped), f"거절 ({', '.join(labels)}) · {exc}",
                                    unsent=unsent, invalid=invalid)
        confirmed.extend(labels)
    return ModerationResult(tuple(confirmed), tuple(skipped), invalid=invalid)
