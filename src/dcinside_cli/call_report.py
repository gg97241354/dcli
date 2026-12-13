"""Build a local text draft from the live target and the stored comparison gallery."""

from contextlib import closing, suppress
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile
from urllib.parse import urlencode

import requests

from .client import Client, validate_gallery
from .errors import DCInsideError
from .parsing import BASE_URL
from .public_blocks import ranked_blocks
from .review_db import MAX_REVIEW_POSTS, default_db_path, default_settings_path

GALLERY_ROUTES = {"major": "", "minor": "/mgallery", "mini": "/mini"}
USER_ID = re.compile(r"[A-Za-z0-9_-]{1,20}")
BLOCK_LEVELS = {1: "매우 낮음", 2: "낮음", 3: "보통", 4: "높음", 5: "매우 높음"}


@dataclass(frozen=True)
class CallSettings:
    target_gallery: str = "lobotomycorporation"
    target_type: str = "minor"
    source_gallery: str = "projectnike"
    source_type: str = "major"
    default_count: int = 1_000


def config_path() -> Path:
    return default_settings_path().with_name("call-config.json")


def load_settings(path: Path) -> CallSettings:
    try:
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            defaults = json.dumps(asdict(CallSettings()), ensure_ascii=False, indent=2)
            try:
                with path.open("x", encoding="utf-8") as output:
                    output.write(defaults + "\n")
            except FileExistsError:
                pass
        settings = CallSettings(**json.loads(path.read_text(encoding="utf-8-sig")))
        for gallery in (settings.target_gallery, settings.source_gallery):
            if not isinstance(gallery, str):
                raise ValueError("갤러리 코드를 문자열로 지정하세요.")
            validate_gallery(gallery)
        if settings.target_gallery == settings.source_gallery:
            raise ValueError("대상 갤러리와 대조 갤러리는 서로 달라야 합니다.")
        for gallery_type in (settings.target_type, settings.source_type):
            if not isinstance(gallery_type, str) or gallery_type not in GALLERY_ROUTES:
                raise ValueError("갤러리 유형은 major, minor, mini 중 하나여야 합니다.")
        if type(settings.default_count) is not int or not 1 <= settings.default_count <= MAX_REVIEW_POSTS:
            raise ValueError(f"기본 조회 수는 1~{MAX_REVIEW_POSTS:,} 사이여야 합니다.")
        return settings
    except (OSError, TypeError, ValueError, DCInsideError) as exc:
        raise DCInsideError(f"호출 설정 파일을 읽을 수 없습니다. {path}\n{exc}") from None


def _post_url(gallery: str, route: str, post_id: int) -> str:
    return f"{BASE_URL}{route}/board/view/?{urlencode({'id': gallery, 'no': post_id})}"


def collect_report(
    settings: CallSettings,
    count: int,
    *,
    progress,
    db_path: Path | None = None,
    target_gallery_override: str | None = None,
    batch_candidates: dict[str, int] | None = None,
) -> tuple[str, int, int, int | None]:
    target_gallery = target_gallery_override or settings.target_gallery
    validate_gallery(target_gallery)
    if target_gallery == settings.source_gallery:
        raise DCInsideError("차단 대상 갤러리와 대조 갤러리는 서로 달라야 합니다.")
    path = (db_path if db_path is not None else default_db_path()).resolve()
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
            if db.execute("SELECT 1 FROM records WHERE gallery = ? LIMIT 1", (settings.source_gallery,)).fetchone() is None:
                raise DCInsideError(f"{settings.source_gallery}의 저장된 Review 기록이 없습니다.")
            with Client() as client:
                client.progress = progress
                configured_route = GALLERY_ROUTES[settings.target_type]
                if target_gallery == settings.target_gallery:
                    client._routes[target_gallery] = configured_route
                entries = client.review_entries(target_gallery, limit=count, include_nickname_kind=True)
                target_route = client._routes.get(target_gallery, configured_route if target_gallery == settings.target_gallery else "")
                if batch_candidates is not None and target_route != "/mgallery":
                    raise DCInsideError("완장 호출에서 일괄 차단은 마이너 갤러리만 지원합니다.")
            target_latest = {}
            for entry in sorted(entries, key=lambda row: row.post_id, reverse=True):
                if entry.user_id and USER_ID.fullmatch(entry.user_id):
                    target_latest.setdefault(entry.user_id, entry)
            db.execute("BEGIN")
            blocks = {}
            source_route = GALLERY_ROUTES[settings.source_type]
            for user_id, entry in target_latest.items():
                source = db.execute(
                    "SELECT post_id FROM records WHERE gallery = ? AND user_id = ? ORDER BY post_id DESC LIMIT 1",
                    (settings.source_gallery, user_id),
                ).fetchone()
                if source:
                    if batch_candidates is not None:
                        batch_candidates[user_id] = entry.post_id
                    blocks[user_id] = "\n".join((
                        user_id,
                        _post_url(target_gallery, target_route, entry.post_id),
                        _post_url(settings.source_gallery, source_route, source[0]),
                    ))
    except sqlite3.Error as exc:
        raise DCInsideError(f"Review DB를 읽을 수 없습니다. {path}\n{exc}") from None

    if batch_candidates is not None:
        # Submission checks the authenticated block list instead of the masked public history.
        return "", len(blocks), len(entries), None

    try:
        from .call_reasons import CallReasonClassifier, LABELS

        with requests.Session() as session:
            flagged = ranked_blocks(target_gallery, target_route, (target_latest[uid] for uid in blocks), progress,
                                    classify_reason=CallReasonClassifier(session, progress), source_gallery=settings.source_gallery)
        flagged_count = len(flagged)
    except DCInsideError as exc:
        progress(f"공개 차단 내역 확인 실패 · {exc}")
        flagged = {}
        flagged_count = None
    ordered = [block for uid, block in blocks.items() if uid not in flagged]
    for uid in sorted(flagged, key=lambda uid: (flagged[uid].level, -target_latest[uid].post_id)):
        assessment = flagged[uid]
        reason = json.dumps(assessment.reason, ensure_ascii=False) if assessment.reason else "사유 미표시"
        category = f" · {LABELS[assessment.category]}" if assessment.category in LABELS else ""
        period = f" · {assessment.period.duration} 차단" if assessment.period else ""
        if assessment.period and assessment.period.may_have_expired:
            period += " · 만료 가능"
        ordered.append(f"{blocks[uid]}\n(이전 차단 가능성: {reason} · {BLOCK_LEVELS[assessment.level]} 신뢰도{category}{period})")
    return "\n\n".join(ordered) + ("\n" if ordered else ""), len(blocks), len(entries), flagged_count


def save_report(path: Path, text: str) -> None:
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as output:
            temporary = Path(output.name)
            output.write(text)
        temporary.replace(path)
    except OSError as exc:
        raise DCInsideError(f"TXT 파일을 저장할 수 없습니다. {path}\n{exc}") from None
    finally:
        if temporary is not None:
            with suppress(OSError):
                temporary.unlink(missing_ok=True)
