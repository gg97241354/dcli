"""Review a single AI-admin alert using the existing manager session."""

from dataclasses import dataclass, field
import ctypes
from ctypes import wintypes
import re

from .errors import DCInsideError
from .moderation import (
    BLOCK_DURATIONS, BLOCK_SEARCH_PAGE_LIMIT, INACTIVE_BLOCK_STATUSES,
    _block_history_pages, _block_search_params, _check_block_permission, _gallery_csrf,
    _management_page, _post_block_fields, _submit_block, _verify_block_post, open_block_session,
)

BLOCK_POLICIES = {
    "explicit_photo": ("31d", "음란성"),
    "feces_photo": ("31d", "혐오 콘텐츠"),
    "projectnike": ("31d", "승니갤 이용"),
    "same_sex_suggestive_photo": ("6h", "ㄹㄹㄱㄹ"),
}


def clean(value, limit=140):
    return "".join(char for char in str(value) if char.isprintable()).strip()[:limit]


@dataclass(frozen=True)
class Candidate:
    gallery: str
    post_id: int
    user_id: str | None
    title: str
    url: str
    category: str
    detail: str = ""
    evidence_url: str | None = None
    thumbnail: tuple = field(default=(), repr=False, compare=False)

    @property
    def policy(self):
        return BLOCK_POLICIES[self.category]

    @property
    def duration(self):
        return BLOCK_DURATIONS[self.policy[0]][1]

    @property
    def eligible(self):
        return bool(self.user_id and re.fullmatch(r"[A-Za-z0-9_-]{1,20}", self.user_id)
                    and self.url.startswith("https://gall.dcinside.com/mgallery/board/view/"))


def manager_history(auth, candidate):
    params = _block_search_params(candidate.gallery, candidate.user_id)
    rows = [row for page in _block_history_pages(auth.session, params, BLOCK_SEARCH_PAGE_LIMIT,
                                               user_id=candidate.user_id) for row in page]
    statuses = {re.sub(r"\s+", "", row["status"]) for row in rows}
    active = "차단중" in statuses
    if not active and statuses - INACTIVE_BLOCK_STATUSES:
        raise DCInsideError("공식 차단 목록의 상태를 확인할 수 없습니다.")
    return rows, active


def history_text(rows):
    if not rows:
        return "공식 차단 내역 없음"
    short = [" · ".join(clean(row[key], 50) for key in ("status", "processed_at", "duration", "reason"))
             for row in rows[:4]]
    if len(rows) > len(short):
        short.append(f"외 {len(rows) - len(short)}건")
    return "\n".join(short)


def manager_dialog(message, *, confirm=False):
    box = ctypes.WinDLL("user32", use_last_error=True).MessageBoxW
    box.argtypes = (wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT)
    box.restype = ctypes.c_int
    # Foreground, question icon, Yes/No, and No as the default button.
    flags = 0x10000 | (0x124 if confirm else 0x40)
    return box(None, message, "AI 관리자 · 차단 검토", flags) == 6


def review_candidate(candidate, *, approve, stopping, show=manager_dialog):
    if not candidate.eligible:
        raise DCInsideError("공식 차단 내역과 대조할 마이너 갤러리 글 및 작성자 식별 코드를 확인할 수 없습니다.")
    uid = candidate.user_id
    duration, reason = candidate.policy
    with open_block_session(candidate.gallery, silent=True) as auth:
        rows, active = manager_history(auth, candidate)
        if stopping():
            return "검토 종료", False
        heading = f"{candidate.gallery} #{candidate.post_id} · {uid}\n{clean(candidate.title)}"
        history = history_text(rows)
        if active:
            show(f"{heading}\n\n이미 차단 중\n{history}")
            return "이미 차단 중", True
        if not approve:
            show(f"{heading}\n\n{history}")
            return "공식 차단 내역 확인 완료", False
        _verify_block_post(auth.session, candidate.gallery, uid, candidate.post_id)
        if stopping():
            return "검토 종료", False
        prompt = (f"{heading}\n\n{candidate.duration} · {reason}\n{clean(candidate.detail)}"
                  f"\n\n{history}\n\n이 글의 작성자 차단을 승인하시겠습니까?")
        if not show(prompt, confirm=True):
            return "차단 승인 취소", False
        if stopping():
            return "검토 종료", False
        page = _management_page(auth.session, {"id": candidate.gallery})
        _check_block_permission(auth.session, page, candidate.gallery)
        _, active = manager_history(auth, candidate)
        if active:
            return "이미 차단 중", True
        referer = _verify_block_post(auth.session, candidate.gallery, uid, candidate.post_id)
        if stopping():
            return "검토 종료", False
        fields = _post_block_fields(candidate.gallery, _gallery_csrf(auth.session), candidate.post_id,
                                    duration, reason)
        _submit_block(auth.session, referer, fields, from_post=True)
        return f"{candidate.duration} 차단 완료 · {reason}", True
