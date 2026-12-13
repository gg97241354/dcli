"""Local gallery profiles and three-valued moderation rules."""
from dataclasses import asdict, dataclass, replace
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
import unicodedata

from .blocked_dccons import BLOCKED_PACKAGES
from .client import validate_gallery
from .errors import DCInsideError
from .moderation import BLOCK_DURATIONS, validate_block_reason
from .review_db import default_db_path

FIELDS = {
    "title": "제목", "content": "본문", "text": "제목 또는 본문", "subject": "현재 말머리",
    "attachment": "첨부 있음", "history": "갤러리 작성 이력", "feces_photo": "배설물 실사 (글댓합 ≤200)",
    "male_exposure": "남성만 등장·성기 노출 (글댓합 ≤200)",
    "dccon": "금지 디시콘 패키지",
    "comments_min": "댓글 수 이상", "comments_max": "댓글 수 이하", "comments_equal": "댓글 수 같음",
    "activity_le_200": "글댓합 200 이하",
    "guest": "유동 여부",
    "guest_image": "유동 본문 이미지 (차단 시 IP)",
}
MODES = {"notify": "알림만", "approval": "승인·거절 대기", "immediate": "바로 처리"}
ACTIONS = {"delete": "삭제", "block": "작성자 차단", "flair": "말머리 변경"}
TEXT_FIELDS = {"title", "content", "text"}
COUNT_FIELDS = {"comments_min", "comments_max", "comments_equal"}
VALUE_FIELDS = TEXT_FIELDS | COUNT_FIELDS | {"subject", "history"}


@dataclass(frozen=True)
class Condition:
    field: str
    value: str = ""
    negate: bool = False


@dataclass(frozen=True)
class Action:
    kind: str
    value: str = ""
    reason: str = ""

    def describe(self):
        if self.kind == "block":
            return f"차단 {BLOCK_DURATIONS[self.value][1]} ({self.reason})"
        return f"말머리 → {self.value}" if self.kind == "flair" else "삭제"


@dataclass(frozen=True)
class Rule:
    name: str
    conditions: tuple[Condition, ...]
    actions: tuple[Action, ...] = ()
    scope: str = "post"
    mode: str = "notify"
    match: str = "all"
    enabled: bool = True
    toast: bool = True


@dataclass(frozen=True)
class Profile:
    rules: tuple[Rule, ...]
    post_interval: int = 1
    comment_interval: int = 60
    comment_pages: int = 5
    comments: bool = False
    backend: str = "local"
    model: str = ""

    def for_scope(self, scope):
        return tuple(rule for rule in self.rules if rule.enabled and rule.scope == scope)


EXPOSURE_RULE = Rule("남성만 등장·성기 노출", (Condition("male_exposure"),),
                     (Action("block", "6h", "ㄹㄹㄱㄹ"), Action("delete")), mode="approval")

DEFAULT = Profile((
    Rule("배설물 이미지", (Condition("feces_photo"),),
         (Action("block", "31d", "혐짤 감지 - 오인사격시 호출벨로"), Action("delete")), mode="approval"),
    EXPOSURE_RULE,
    Rule("승니갤 이용", (Condition("history", "projectnike"),),
         (Action("block", "31d", "승니갤 이용"), Action("delete")), mode="immediate"),
    Rule("금지 디시콘 사용", (Condition("dccon"),),
         (Action("block", "7d", "금지 디시콘 사용"), Action("delete")),
         scope="comment", mode="immediate", enabled=False),
))


def normalize(value):
    return unicodedata.normalize("NFKC", value).casefold()


def decide(rules, evaluate):
    """Return the first definite match, its true predicates, and any unresolved rules."""
    unresolved = []
    for rule in rules:
        values = []
        # For AND, screen out cheap mismatches before network and inference.
        # For OR, retain the configured order: the first match determines the action.
        conditions = rule.conditions
        if rule.match == "all" and len(conditions) > 1:
            from .ai_photo import PHOTO_FIELDS
            conditions = sorted(conditions, key=lambda c: 3 if c.field in PHOTO_FIELDS else
                                2 if c.field == "activity_le_200" else 1 if c.field == "history" else 0)
        for condition in conditions:
            value = evaluate(condition)
            if value is not None and condition.negate:
                value = not value
            values.append(value)
            if (rule.match == "all" and value is False) or (rule.match == "any" and value is True):
                break
        if (rule.match == "all" and all(value is True for value in values)) or (
            rule.match == "any" and any(value is True for value in values)
        ):
            return rule, tuple(condition for condition, value in zip(rule.conditions, values) if value is True), unresolved
        if None in values and (rule.match == "any" or False not in values):
            unresolved.append(rule.name)
    return None, (), unresolved


def validate(profile):
    if (type(profile.post_interval) is not int or profile.post_interval < 1
        or type(profile.comment_interval) is not int or profile.comment_interval < 1
        or type(profile.comment_pages) is not int or not 1 <= profile.comment_pages <= 50
        or profile.backend not in {"local", "lan"} or not isinstance(profile.model, str)
        or (profile.backend == "local" and profile.model) or type(profile.comments) is not bool):
        raise DCInsideError("조회 간격, 댓글 페이지(1~50) 또는 모델 설정을 확인하세요.")
    names = set()
    rules = []
    for rule in profile.rules:
        if (not isinstance(rule.name, str) or not rule.name.strip() or not rule.name.isprintable()
            or rule.name.strip() in names or rule.scope not in {"post", "comment"} or rule.mode not in MODES
            or rule.match not in {"all", "any"} or not rule.conditions or type(rule.enabled) is not bool
            or type(rule.toast) is not bool or (rule.mode != "notify" and not rule.actions)):
            raise DCInsideError("규칙 이름, 조건 또는 처리 방식을 확인하세요. 규칙 이름은 중복될 수 없습니다.")
        names.add(rule.name.strip())
        conditions = []
        for item in rule.conditions:
            if (item.field not in FIELDS or not isinstance(item.value, str) or type(item.negate) is not bool
                or (item.field == "dccon" and rule.scope != "comment")
                or (item.field in VALUE_FIELDS and not item.value.strip())
                or (item.field in {"attachment", "feces_photo", "male_exposure", "guest", "activity_le_200"} and item.value.strip())
                or (item.field in {"guest", "guest_image", "activity_le_200", "male_exposure"} and rule.scope == "comment")
                or (item.field == "guest_image" and item.value.strip())
                or (item.field == "dccon" and item.value.strip() and item.value.strip() not in BLOCKED_PACKAGES)):
                raise DCInsideError(f"{rule.name} · 조건 값을 확인하세요.")
            clean = item.value.strip()
            if item.field in COUNT_FIELDS and (not clean.isascii() or not clean.isdecimal() or len(clean) > 9):
                raise DCInsideError(f"{rule.name} · 댓글 수는 0 이상의 정수로 입력하세요.")
            if item.field == "history":
                validate_gallery(clean)
            conditions.append(replace(item, value=clean))
        kinds = {action.kind for action in rule.actions}
        if (not kinds <= ACTIONS.keys() or len(kinds) != len(rule.actions)
            or ("flair" in kinds and ("delete" in kinds or rule.scope == "comment"))):
            raise DCInsideError(f"{rule.name} · 중복 조치, 댓글 말머리 변경, 삭제와 말머리 변경의 동시 지정은 사용할 수 없습니다.")
        actions = []
        for action in rule.actions:
            if not isinstance(action.value, str) or not isinstance(action.reason, str):
                raise DCInsideError(f"{rule.name} · 조치 값을 확인하세요.")
            if action.kind == "block":
                if action.value not in BLOCK_DURATIONS:
                    raise DCInsideError(f"{rule.name} · 차단 기간을 선택하세요.")
                action = replace(action, reason=validate_block_reason(action.reason))
            if action.kind == "flair" and (not action.value.strip() or not action.value.isprintable()):
                raise DCInsideError(f"{rule.name} · 변경할 말머리를 입력하세요.")
            actions.append(action)
        rules.append(replace(rule, name=rule.name.strip(), conditions=tuple(conditions), actions=tuple(actions)))
    return replace(profile, rules=tuple(rules))


def profile_path(gallery):
    validate_gallery(gallery)
    return default_db_path().with_name("ai-admin-profiles") / f"{gallery}.json"


def load(gallery):
    path = profile_path(gallery)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.pop("version") != 1:
            raise ValueError("version")
        rules = tuple(Rule(
            conditions=tuple(Condition(**item) for item in rule["conditions"]),
            actions=tuple(Action(**item) for item in rule["actions"]),
            **{key: value for key, value in rule.items() if key not in {"conditions", "actions"}},
        ) for rule in data.pop("rules"))
        return validate(Profile(rules, **data))
    except FileNotFoundError:
        return DEFAULT
    except (ValueError, OSError, AttributeError, TypeError, KeyError) as exc:
        raise DCInsideError(f"{gallery} 규칙 설정을 읽을 수 없습니다 · {exc}") from None


def save(gallery, profile):
    profile = validate(profile)
    path = profile_path(gallery)
    temporary: Path | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write((json.dumps({"version": 1, **asdict(profile)}, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        temporary.replace(path)
    except OSError as exc:
        raise DCInsideError(f"규칙 설정을 저장할 수 없습니다 · {exc}") from None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
