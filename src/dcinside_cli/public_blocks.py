"""Match only the visible parts of DCInside's public block-history entries."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import re
import unicodedata

from .client import Client
from .errors import DCInsideError
from .parsing import BASE_URL, soup_of

KOREA = timezone(timedelta(hours=9))
IDENTITY = re.compile(r"\(([A-Za-z0-9_-]{2,})\*+\)(?:\s*\+\s*IP)?$")
PAGING = re.compile(r"javascript:get_manage_report\('block','',(\d+)\)")
COMMON_NICKNAME = unicodedata.normalize("NFKC", "ㅇㅇ")
MINUTES_PER_UNIT = {"일": 1440, "시간": 60, "분": 1}
MINUTES_PER_DAY = MINUTES_PER_UNIT["일"]


@dataclass(frozen=True)
class BlockPeriod:
    duration: str
    may_have_expired: bool

    @property
    def minutes(self) -> int:
        unit = next((unit for unit in MINUTES_PER_UNIT if self.duration.endswith(unit)), None)
        return int(self.duration.removesuffix(unit)) * MINUTES_PER_UNIT[unit] if unit else 0


@dataclass(frozen=True)
class PublicBlock:
    prefix: str
    nickname: str
    reason: str
    period: BlockPeriod | None = None


@dataclass(frozen=True)
class BlockAssessment:
    level: int
    reason: str = ""
    category: str | None = None
    period: BlockPeriod | None = None


def _public_block_period(date_text, duration_text, now) -> BlockPeriod | None:
    duration = re.fullmatch(r"(\d{1,4})\s*(일|시간|분)", duration_text)
    if not duration or int(duration[1]) == 0:
        return None
    try:
        day = date.fromisoformat(re.sub(r"[./]", "-", date_text.rstrip(".")))
    except ValueError:
        return None
    # The public record omits the time of day, so expiry is a one-day window.
    start = datetime(day.year, day.month, day.day, tzinfo=KOREA)
    earliest_end = start + timedelta(minutes=int(duration[1]) * MINUTES_PER_UNIT[duration[2]])
    if not start <= now < earliest_end + timedelta(days=1):
        return None
    return BlockPeriod(f"{int(duration[1])}{duration[2]}", now >= earliest_end)


def _normalize_nickname(text):
    return unicodedata.normalize("NFC", " ".join(text.split())).casefold()


def _nickname_matches(mask, nickname):
    mask, nickname = _normalize_nickname(mask), _normalize_nickname(nickname)
    if mask.endswith("*"):
        prefix = mask.rstrip("*")
        return bool(prefix) and nickname.startswith(prefix)
    return bool(mask) and mask == nickname


def _common_nickname(nickname):
    return unicodedata.normalize("NFKC", "".join(nickname.split())) == COMMON_NICKNAME


def _parse_page(html, page, now):
    soup = soup_of(html)
    table = soup.select_one("table.minor_block_list:not(.del)")
    if table is None:
        raise DCInsideError("공개 차단 내역 표를 읽을 수 없습니다.")
    columns = {re.sub(r"\s+", "", cell.get_text()): i
               for i, cell in enumerate(table.select("thead th"))}
    try:
        identity, duration, treated = (columns[k] for k in ("닉네임(식별코드/IP)", "기간", "처리일"))
    except KeyError:
        raise DCInsideError("공개 차단 내역의 열 구성이 바뀌었습니다.") from None
    records = []
    reason_column = columns.get("사유", columns.get("차단사유"))
    for row in table.select("tbody tr"):
        cells = row.find_all("td", recursive=False)
        if len(cells) == 1 and cells[0].has_attr("colspan"):
            continue
        if len(cells) <= max(identity, duration, treated):
            raise DCInsideError("공개 차단 내역의 행을 읽을 수 없습니다.")
        label = cells[identity].get_text(" ", strip=True)
        match = IDENTITY.search(label)
        period = _public_block_period(cells[treated].get_text(strip=True), cells[duration].get_text(strip=True), now)
        if match and period:
            reason = cells[reason_column].get_text(" ", strip=True) if reason_column is not None and reason_column < len(cells) else ""
            records.append(PublicBlock(match[1].lower(), label[:match.start()].strip(), " ".join(reason.split()), period))
    paging = soup.select_one(".bottom_paging_box")
    if paging is None:
        if page > 1:
            raise DCInsideError("요청한 공개 차단 내역 페이지를 확인할 수 없습니다.")
        return records, 1
    current = paging.select_one("em")
    if current is None or current.get_text(strip=True) != str(page):
        raise DCInsideError("요청한 공개 차단 내역 페이지를 확인할 수 없습니다.")
    linked = [int(match[1]) for a in paging.select("a[href]") if (match := PAGING.fullmatch(a["href"]))]
    return records, max([page, *linked])


def _block_history(gallery, route, progress):
    now = datetime.now(KOREA)
    with Client() as client:
        client._routes[gallery] = route
        listing = client._page(gallery, "lists", page=1)
        soup = soup_of(listing.text)
        button = soup.select_one(".btn_mngadmin_report")
        if button is None or "get_manage_report" not in button.get("onclick", ""):
            raise DCInsideError("이 갤러리에 공개 차단 내역이 없습니다.")
        kind_field = soup.select_one("#_GALLTYPE_")
        gall_type = kind_field.get("value", "M") if kind_field else ("MI" if "/mini/" in listing.url else "M")
        maximum = 1
        page = 1
        while page <= maximum:
            reply = client._request(
                "POST", BASE_URL + "/ajax/minor_ajax/manage_report",
                data={"ci_t": client.session.cookies.get("ci_c", ""), "gall_id": gallery,
                      "_GALLTYPE_": gall_type, "type": "block", "search": "", "p": page},
                headers={"Referer": listing.url, "X-Requested-With": "XMLHttpRequest"},
            )
            records, last = _parse_page(reply.text, page, now)
            maximum = max(page, last)
            if page == 1 or page % 10 == 0 or page == maximum:
                progress(f"공개 차단 내역 확인 · {page:,}/{maximum:,}페이지")
            yield records
            page += 1


def possible_blocks(gallery, route, candidates, progress, *, nickname=None, with_reasons=False):
    by_prefix = defaultdict(set)
    for uid in candidates:
        if len(uid) >= 2:
            by_prefix[uid[:2].lower()].add(uid)
    flagged = {}
    if not by_prefix:
        return flagged if with_reasons else set()
    for records in _block_history(gallery, route, progress):
        for record in records:
            if nickname is None or _nickname_matches(record.nickname, nickname):
                flagged.update(dict.fromkeys(by_prefix.pop(record.prefix[:2], ()), record.reason))
        if not by_prefix:
            break
    return flagged if with_reasons else set(flagged)


def _assess_block(entry, record: PublicBlock) -> BlockAssessment | None:
    if not entry.user_id.lower().startswith(record.prefix):
        return None
    nickname = _normalize_nickname(entry.author or "")
    visible = _normalize_nickname(record.nickname).rstrip("*")
    if not nickname or not visible:
        return BlockAssessment(1)
    if not _nickname_matches(record.nickname, nickname):
        return None
    level = 3 if len(visible) >= 2 else 2
    if _common_nickname(nickname):
        level -= 1
    if entry.fixed_nickname is False:
        level -= 1
    if len(record.prefix) >= 3:
        level += 1
    return BlockAssessment(min(3, max(1, level)), record.reason, period=record.period)


def _contextual_level(entry, record, assessment, category, source_gallery, *, shared) -> int:
    period = assessment.period
    expired = period is not None and period.may_have_expired
    days = period.minutes / MINUTES_PER_DAY if period and not expired else 0
    supports_comparison = category == "projectnike" and source_gallery == "projectnike"
    conflicts_with_comparison = category == "other_gallery" and source_gallery == "projectnike"
    level = assessment.level
    if not shared and supports_comparison:
        level += 2
    if conflicts_with_comparison or expired:
        level -= 2 * (int(conflicts_with_comparison) + int(expired))

    visible_nickname = _normalize_nickname(record.nickname).rstrip("*")
    strong_identity = (entry.fixed_nickname is True and len(record.prefix) >= 3
                       and len(visible_nickname) >= 2 and not _common_nickname(entry.author or ""))
    if not shared and not conflicts_with_comparison:
        if supports_comparison and days >= 14:
            level += 2
        elif (supports_comparison or strong_identity) and days >= 7:
            level += 1

    if shared:
        ceiling = 2
    elif len(record.prefix) < 3 and (entry.fixed_nickname is False or _common_nickname(entry.author or "")):
        ceiling = 3
    else:
        ceiling = 5 if strong_identity and supports_comparison and days >= 14 else 4
    return max(1, min(level, ceiling))


def ranked_blocks(gallery, route, candidates, progress, *, classify_reason=None, source_gallery=None) -> dict[str, BlockAssessment]:
    by_prefix = defaultdict(list)
    for entry in candidates:
        if entry.user_id and len(entry.user_id) >= 2:
            by_prefix[entry.user_id[:2].lower()].append(entry)
    flagged = {}
    ranks = {}
    if not by_prefix:
        return flagged
    for records in _block_history(gallery, route, progress):
        for record in records:
            matched = [(entry, result) for entry in by_prefix.get(record.prefix[:2], ())
                       if (result := _assess_block(entry, record)) is not None]
            for entry, result in matched:
                category = classify_reason(result.reason) if classify_reason and result.reason else None
                may_have_expired = result.period is not None and result.period.may_have_expired
                level = _contextual_level(entry, record, result, category, source_gallery, shared=len(matched) > 1)
                result = BlockAssessment(level, result.reason, category, result.period)
                rank = (result.level, not may_have_expired, bool(source_gallery and result.category == source_gallery),
                        bool(result.category), bool(result.reason))
                if entry.user_id not in ranks or rank > ranks[entry.user_id]:
                    ranks[entry.user_id] = rank
                    flagged[entry.user_id] = result
    return flagged
