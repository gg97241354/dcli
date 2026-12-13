"""Interactive review of local evidence before a batch moderation request."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from threading import Event
from urllib.parse import parse_qs, urlsplit

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, DataTable, Footer, Input, Label, Select, Static

from .client import Client, validate_gallery
from .errors import DCInsideError
from .moderation import BLOCK_DURATIONS, BLOCK_METHODS, MAX_BATCH_ACCOUNTS, validate_block_reason
from .review_db import BlockCandidate, DEFAULT_REVIEW_POSTS, ReviewStore


@dataclass(frozen=True)
class BatchOptions:
    galleries: tuple[str, str, str]
    recent_posts: int
    duration: str
    reason: str
    db: str | None
    exclude_blocked: bool = False
    method: str = "direct"

    def load(self) -> tuple[BatchOptions, int, list[BlockCandidate]]:
        for name, gallery in zip("ABC", self.galleries):
            try:
                validate_gallery(gallery)
            except DCInsideError as exc:
                raise DCInsideError(f"갤러리 {name} · {exc}") from None
        if self.galleries[0] == self.galleries[1]:
            raise DCInsideError("비교할 갤러리 A와 B는 서로 달라야 합니다.")
        options = replace(self, reason=validate_block_reason(self.reason))
        with ReviewStore(self.db) as store:
            available, candidates = store.block_candidates(*self.galleries, self.recent_posts)
        return options, available, candidates


class BatchSetupApp(App[tuple[BatchOptions, int, list[BlockCandidate]] | None]):
    TITLE = "일괄 차단 조건"
    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        Binding("f5", "find", "후보 찾기"),
        Binding("escape", "cancel", "취소"),
    ]
    CSS = """
    #setup-title, #setup-status { height: auto; padding: 0 1; }
    #setup-scroll { height: 1fr; padding: 0 1; }
    #setup-fields { height: auto; layout: grid; grid-size: 2; grid-rows: 4; grid-gutter: 0 1; }
    #setup-fields Vertical { height: 4; }
    #setup-exclude-blocked { margin: 0 1; }
    #setup-actions { height: 3; padding: 0 1; }
    #setup-actions Button { margin-right: 1; }
    #setup-status.error { color: $error; }
    """

    def __init__(self, galleries, *, recent_posts=None, duration=None, reason=None, db=None,
                 exclude_blocked=False, method="direct"):
        super().__init__()
        self.galleries = galleries
        self.recent_posts = recent_posts if recent_posts is not None else DEFAULT_REVIEW_POSTS
        self.duration = duration
        self.reason = reason or ""
        self.db = db or ""
        self.exclude_blocked = exclude_blocked
        self.method = method
        self.loading = False

    def compose(self) -> ComposeResult:
        a, b, c = self.galleries
        yield Static("일괄 차단 조건", id="setup-title")
        with VerticalScroll(id="setup-scroll"):
            with Vertical(id="setup-fields"):
                with Vertical():
                    yield Label("비교 갤러리 A")
                    yield Input(a or "", placeholder="갤러리 코드", id="setup-a")
                with Vertical():
                    yield Label("비교 갤러리 B")
                    yield Input(b or "", placeholder="갤러리 코드", id="setup-b")
                with Vertical():
                    yield Label("차단 갤러리 C")
                    yield Input(c or "", placeholder="마이너 갤러리 코드", id="setup-c")
                with Vertical():
                    yield Label("C에서 확인할 최신 로컬 식별 글 수")
                    yield Input(str(self.recent_posts), type="integer", id="setup-recent")
                with Vertical():
                    yield Label("차단 기간")
                    yield Select(
                        [(label, key) for key, (_, label) in BLOCK_DURATIONS.items()],
                        value=self.duration if self.duration is not None else Select.NULL,
                        prompt="기간 선택", id="setup-duration",
                    )
                with Vertical():
                    yield Label("공통 차단 사유")
                    yield Input(self.reason, placeholder="예: 도배", id="setup-reason")
                with Vertical():
                    yield Label("로컬 review DB 경로")
                    yield Input(self.db, placeholder="비워 두면 기본 DB", id="setup-db")
                with Vertical():
                    yield Label("차단 방식")
                    yield Select([(label, key) for key, label in BLOCK_METHODS.items()],
                                 value=self.method, allow_blank=False, id="setup-method")
        yield Checkbox("이미 차단 중인 계정 제외", self.exclude_blocked, id="setup-exclude-blocked")
        yield Static("", id="setup-status", markup=False)
        with Horizontal(id="setup-actions"):
            yield Button("후보 찾기 (F5)", id="find-candidates", variant="primary")
            yield Button("취소", id="cancel-setup")
        yield Footer()

    def _status(self, message: str, *, error: bool = False) -> None:
        status = self.query_one("#setup-status", Static)
        status.set_class(error, "error")
        status.update(message)

    @on(Button.Pressed, "#find-candidates")
    def action_find(self) -> None:
        if self.loading:
            return
        a, b, c, count, reason, db = (
            self.query_one(f"#setup-{field}", Input).value.strip()
            for field in ("a", "b", "c", "recent", "reason", "db")
        )
        for key, label, value in (("a", "A", a), ("b", "B", b), ("c", "C", c)):
            if not value:
                self._status(f"갤러리 {label} 코드를 입력하세요.", error=True)
                self.query_one(f"#setup-{key}", Input).focus()
                return
        try:
            recent_posts = int(count)
        except ValueError:
            self._status("최신 글 수를 정수로 입력하세요.", error=True)
            self.query_one("#setup-recent", Input).focus()
            return
        duration = self.query_one("#setup-duration", Select)
        if not isinstance(duration.value, str):
            self._status("차단 기간을 선택하세요.", error=True)
            duration.focus()
            return
        self.loading = True
        exclude_blocked = self.query_one("#setup-exclude-blocked", Checkbox)
        exclude_blocked.disabled = True
        self.query_one("#setup-fields", Vertical).disabled = True
        self.query_one("#find-candidates", Button).disabled = True
        self._status("로컬 DB에서 후보를 찾는 중…")
        self.load_candidates(BatchOptions(
            (a, b, c), recent_posts, duration.value, reason, db or None, exclude_blocked.value,
            str(self.query_one("#setup-method", Select).value),
        ))

    @work
    async def load_candidates(self, options: BatchOptions) -> None:
        try:
            result = await asyncio.to_thread(options.load)
        except DCInsideError as exc:
            self._status(str(exc), error=True)
        else:
            _, available, candidates = result
            if candidates:
                self.exit(result)
                return
            self._status(f"일치하는 후보가 없습니다. · C 로컬 식별 글 {available:,}/{options.recent_posts:,}개")
        self.loading = False
        self.query_one("#setup-exclude-blocked", Checkbox).disabled = False
        self.query_one("#setup-fields", Vertical).disabled = False
        self.query_one("#find-candidates", Button).disabled = False

    @on(Button.Pressed, "#cancel-setup")
    def action_cancel(self) -> None:
        self.exit()


@dataclass(frozen=True)
class BatchSelection:
    user_ids: tuple[str, ...]
    unreviewed: int
    unavailable: int
    method: str = "direct"


def _text(value: object) -> str:
    return "".join(c for c in str(value) if c.isprintable() or c in "\n\t")


class EvidenceScreen(ModalScreen[None]):
    BINDINGS = [Binding("escape", "close", "닫기")]
    CSS = """
    EvidenceScreen { align: center middle; background: $background 75%; }
    #evidence-dialog { width: 96%; height: 94%; padding: 0 1; background: $surface; border: round $accent; }
    #evidence-body { height: 1fr; }
    #evidence-body Static { height: auto; margin-bottom: 1; }
    #close-evidence { margin-top: 1; }
    """

    def __init__(self, candidate, galleries, statuses, client_factory):
        super().__init__()
        self.user_id = candidate.user_id
        self.posts = tuple(zip(galleries, (candidate.post_a, candidate.post_b, candidate.post_c)))
        self.statuses = statuses
        self.client_factory = client_factory
        self.stop = Event()

    def compose(self) -> ComposeResult:
        with Vertical(id="evidence-dialog"):
            yield Static(Text(f"글 미리보기 · {_text(self.user_id)}"))
            with VerticalScroll(id="evidence-body"):
                for index, (gallery, post_id) in enumerate(self.posts):
                    yield Static(
                        Text(f"{'ABC'[index]} · {gallery} #{post_id}\n불러오는 중…"),
                        id=f"evidence-{index}",
                    )
            yield Button("닫기 (Esc)", id="close-evidence")

    def on_mount(self) -> None:
        self.load_posts()

    def on_unmount(self) -> None:
        self.stop.set()

    def _read_post(self, gallery: str, post_id: int) -> dict:
        with self.client_factory() as client:
            client.cancel_event = self.stop
            result = client.post(gallery, post_id)
        if result.get("source_url"):
            params = parse_qs(urlsplit(result["source_url"]).query)
            if params.get("id") != [gallery] or params.get("no") != [str(post_id)]:
                raise DCInsideError("요청한 게시글과 다른 페이지가 열렸습니다.")
        if result.get("user_id") and result["user_id"] != self.user_id:
            raise DCInsideError("현재 게시글의 식별 코드가 저장된 기록과 다릅니다.")
        return result

    @work
    async def load_posts(self) -> None:
        posts: dict[tuple[str, int], dict | DCInsideError] = {}
        for index, (gallery, post_id) in enumerate(self.posts):
            key = (gallery, post_id)
            if key not in posts:
                try:
                    posts[key] = await asyncio.to_thread(self._read_post, gallery, post_id)
                except DCInsideError as exc:
                    posts[key] = exc
            if self.stop.is_set():
                return
            result = posts[key]
            found = isinstance(result, dict)
            text = Text(f"{'ABC'[index]} · {gallery} #{post_id}\n", style="bold")
            if found:
                text.append(_text(result["title"]) + "\n\n", style="bold")
                text.append(_text(result["content"]) or "(텍스트 본문 없음)", style="not bold")
            else:
                text.append(f"미리보기 불가 · {_text(result)}", style="not bold")
            self.query_one(f"#evidence-{index}", Static).update(text)
            self.statuses[index] = found

    @on(Button.Pressed, "#close-evidence")
    def action_close(self) -> None:
        self.stop.set()
        self.dismiss()


class BlockedCandidatesScreen(ModalScreen[str]):
    BINDINGS = [Binding("escape", "cancel", "취소")]
    CSS = """
    BlockedCandidatesScreen { align: center middle; background: $background 75%; }
    #blocked-dialog { width: 64; max-width: 96%; height: 80%; padding: 0 1; background: $surface; border: round $accent; }
    #blocked-summary { height: auto; }
    #blocked-list { height: 1fr; }
    #blocked-list Static { height: auto; }
    #blocked-actions { height: 3; }
    #blocked-actions Button { margin-right: 1; }
    """

    def __init__(self, gallery: str, blocked_ids: tuple[str, ...], remaining: int, method: str):
        super().__init__()
        self.gallery = gallery
        self.blocked_ids = blocked_ids
        self.remaining = remaining
        self.method = method

    def compose(self) -> ComposeResult:
        with Vertical(id="blocked-dialog"):
            yield Static(Text(
                f"{self.gallery} · 현재 차단 중 {len(self.blocked_ids):,}개 계정\n"
                f"기존 차단으로 제외 {len(self.blocked_ids):,} · 검토할 후보 {self.remaining:,}"
            ), id="blocked-summary")
            with VerticalScroll(id="blocked-list"):
                ids = "\n".join(_text(user_id) for user_id in self.blocked_ids)
                yield Static(Text(ids or "이미 차단 중인 후보가 없습니다."))
            if self.remaining:
                yield Label("차단 방식")
                yield Select([(label, key) for key, label in BLOCK_METHODS.items()],
                             value=self.method, allow_blank=False, id="blocked-method")
            with Horizontal(id="blocked-actions"):
                yield Button("후보 검토로" if self.remaining else "닫기", id="blocked-continue", variant="primary")
                if self.remaining:
                    yield Button("취소", id="blocked-cancel")

    @on(Button.Pressed, "#blocked-continue")
    def continue_to_review(self) -> None:
        method = self.query_one("#blocked-method", Select).value if self.remaining else self.method
        self.dismiss(str(method))

    @on(Button.Pressed, "#blocked-cancel")
    def action_cancel(self) -> None:
        self.dismiss()


class BatchReviewApp(App[BatchSelection | None]):
    TITLE = "일괄 차단 검토"
    ENABLE_COMMAND_PALETTE = False
    PAGE_SIZE = 100
    BINDINGS = [
        Binding("space", "toggle", "포함·제외"),
        Binding("ctrl+left", "previous", "이전"),
        Binding("ctrl+right", "next", "다음"),
        Binding("ctrl+q", "cancel", "취소"),
    ]
    CSS = """
    #candidate-table { height: 1fr; }
    #batch-context, #batch-status, #batch-page { height: auto; padding: 0 1; }
    #batch-actions { height: auto; layout: grid; grid-size: 4 2; grid-rows: 3; }
    #batch-actions Button { width: 1fr; min-width: 1; }
    """

    def __init__(
        self, galleries: tuple[str, str, str], candidates: list[BlockCandidate], *,
        requested: int, available: int, duration_label: str, reason: str,
        exclude_blocked: bool = False, blocked_ids: tuple[str, ...] = (),
        method: str = "direct", client_factory=Client,
    ):
        super().__init__()
        self.galleries = galleries
        self.candidates = candidates
        self.requested = requested
        self.available = available
        self.duration_label = duration_label
        self.reason = reason
        self.exclude_blocked = exclude_blocked
        self.blocked_ids = blocked_ids
        self.method = method
        self.client_factory = client_factory
        self.page = 0
        self.page_count = max(1, (len(candidates) + self.PAGE_SIZE - 1) // self.PAGE_SIZE)
        self.default_included = True
        self.toggled: set[int] = set()
        self.previews: dict[int, dict[int, bool]] = {}

    def _context_text(self) -> Text:
        a, b, c = self.galleries
        return Text(
            f"비교 A {a} · B {b} · 차단 C {c}\n"
            f"C 로컬 식별 글 {self.available:,}/{self.requested:,}개 · "
            f"기간 {self.duration_label} · 사유 {self.reason}\n방식 {BLOCK_METHODS[self.method]}"
            + (f"\n기존 차단으로 제외 {len(self.blocked_ids):,}개 계정" if self.exclude_blocked else "")
        )

    def compose(self) -> ComposeResult:
        yield Static(self._context_text(), id="batch-context")
        yield DataTable(id="candidate-table", cursor_type="row")
        yield Static(id="batch-page")
        yield Static(id="batch-status")
        with Horizontal(id="batch-actions"):
            yield Button("이전", id="previous")
            yield Button("다음", id="next")
            yield Button("미리보기", id="preview")
            yield Button("포함·제외", id="toggle")
            yield Button("전체 제외", id="exclude-all")
            yield Button("취소", id="cancel")
            yield Button("제출 검토", id="review", variant="primary")
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one(DataTable)
        table.add_column("선택", key="included")
        table.add_columns("식별코드", "A 최신 글", "B 최신 글", "C 범위 내 글")
        self._render_page()
        table.focus()
        if self.exclude_blocked:
            self.push_screen(
                BlockedCandidatesScreen(self.galleries[2], self.blocked_ids, len(self.candidates), self.method),
                self._after_blocked_preview,
            )

    def _after_blocked_preview(self, method: str | None) -> None:
        if method is None or not self.candidates:
            self.exit()
            return
        self.method = method
        self.query_one("#batch-context", Static).update(self._context_text())

    def _included(self, index: int) -> bool:
        return self.default_included != (index in self.toggled)

    def _included_count(self) -> int:
        return len(self.candidates) - len(self.toggled) if self.default_included else len(self.toggled)

    def _update_status(self) -> None:
        selected = self._included_count()
        eligible = 1 <= selected <= MAX_BATCH_ACCOUNTS
        limit = f" · 최대 {MAX_BATCH_ACCOUNTS}개까지 제출 가능" if not eligible else ""
        self.query_one("#batch-status", Static).update(
            f"포함 {selected:,} · 제외 {len(self.candidates) - selected:,}{limit}"
        )
        self.query_one("#review", Button).disabled = not eligible

    def _render_page(self) -> None:
        table = self.query_one(DataTable)
        table.clear()
        start = self.page * self.PAGE_SIZE
        for index, candidate in enumerate(self.candidates[start:start + self.PAGE_SIZE], start):
            table.add_row(
                "포함" if self._included(index) else "제외", Text(_text(candidate.user_id)),
                str(candidate.post_a), str(candidate.post_b), str(candidate.post_c), key=str(index),
            )
        if table.row_count:
            table.move_cursor(row=0)
        self.query_one("#batch-page", Static).update(f"{self.page + 1:,}/{self.page_count:,} 페이지")
        self.query_one("#previous", Button).disabled = self.page == 0
        self.query_one("#next", Button).disabled = self.page + 1 >= self.page_count
        self._update_status()

    @on(DataTable.RowSelected, "#candidate-table")
    def show_evidence(self, event: DataTable.RowSelected) -> None:
        self._open_evidence(int(event.row_key.value))

    def _open_evidence(self, index: int) -> None:
        statuses = self.previews.setdefault(index, {})
        self.push_screen(EvidenceScreen(self.candidates[index], self.galleries, statuses, self.client_factory))

    def action_toggle(self) -> None:
        table = self.query_one(DataTable)
        if not table.row_count:
            return
        index = self.page * self.PAGE_SIZE + table.cursor_row
        self.toggled.symmetric_difference_update({index})
        table.update_cell(str(index), "included", "포함" if self._included(index) else "제외")
        self._update_status()

    def action_previous(self) -> None:
        if self.page > 0:
            self.page -= 1
            self._render_page()

    def action_next(self) -> None:
        if self.page + 1 < self.page_count:
            self.page += 1
            self._render_page()

    def action_cancel(self) -> None:
        self.exit()

    @on(Button.Pressed)
    def handle_button(self, event: Button.Pressed) -> None:
        button = event.button.id
        if button == "review":
            if not 1 <= self._included_count() <= MAX_BATCH_ACCOUNTS:
                return
            included = (
                [i for i in range(len(self.candidates)) if i not in self.toggled]
                if self.default_included else sorted(self.toggled)
            )
            self.exit(BatchSelection(
                tuple(self.candidates[i].user_id for i in included),
                sum(len(self.previews.get(i, {})) < 3 for i in included),
                sum(False in self.previews.get(i, {}).values() for i in included),
                self.method,
            ))
            return
        if button == "cancel":
            self.action_cancel()
            return
        if button == "preview":
            table = self.query_one(DataTable)
            if table.row_count:
                self._open_evidence(self.page * self.PAGE_SIZE + table.cursor_row)
            return
        if button == "exclude-all":
            self.default_included = False
            self.toggled.clear()
            self._render_page()
        elif button == "previous":
            self.action_previous()
        elif button == "next":
            self.action_next()
        elif button == "toggle":
            self.action_toggle()
        self.query_one(DataTable).focus()
