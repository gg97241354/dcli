"""Textual dashboard and local rule editor for ai-admin."""
from argparse import Namespace
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from queue import SimpleQueue
from threading import Event
import webbrowser

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, DataTable, Footer, Input, Label, RichLog, Select, Static, TabbedContent, TabPane

from .ai_action_log import action_message
from .ai_automation import history_rows, run
from .ai_rules import BLOCKED_PACKAGES, COUNT_FIELDS, FIELDS, MODES, TEXT_FIELDS, VALUE_FIELDS, Action, Condition, Profile, Rule, load, save, validate
from .ai_admin import DEFAULT_GALLERY
from .errors import DCInsideError
from .moderation import BLOCK_DURATIONS
from .review_db import default_db_path


def select(values, value, widget_id):
    return Select([(label, code) for code, label in values.items()], value=value, allow_blank=False, id=widget_id)


class RuleEditor(ModalScreen):
    BINDINGS = [("escape", "dismiss", "닫기")]

    def __init__(self, rule):
        super().__init__()
        self.rule = rule
        self.conditions = list(rule.conditions)

    def compose(self) -> ComposeResult:
        actions = {action.kind: action for action in self.rule.actions}
        block = actions.get("block", Action("block", "7d", ""))
        with VerticalScroll(classes="dialog"):
            yield Label("규칙 편집")
            yield Input(self.rule.name, placeholder="규칙 이름", id="name")
            with Horizontal(classes="row"):
                yield select({"post": "게시글", "comment": "댓글"}, self.rule.scope, "scope")
                yield select({"all": "조건 모두 일치", "any": "조건 하나 이상"}, self.rule.match, "logic")
                yield select(MODES, self.rule.mode, "mode")
            with Horizontal(classes="row"):
                yield Checkbox("규칙 사용", self.rule.enabled, id="enabled")
                yield Checkbox("Windows 알림", self.rule.toast, id="toast")
            yield DataTable(id="conditions", cursor_type="row")
            with Horizontal(classes="row"):
                yield select(FIELDS, "title", "field")
                yield select({"yes": "이다 / 포함", "no": "아니다 / 미포함"}, "yes", "operator")
                yield Input(placeholder="키워드 / 말머리 / 갤러리", id="condition-value")
                yield select({"": "금지콘 전체", **BLOCKED_PACKAGES}, "", "package")
            with Horizontal(classes="row"):
                yield Button("조건 추가", id="add-condition")
                yield Button("선택 조건 불러오기", id="load-condition")
                yield Button("선택 조건 제거", id="remove-condition")
            with Horizontal(classes="row"):
                yield Checkbox("삭제", "delete" in actions, id="delete")
                yield Checkbox("작성자 차단", "block" in actions, id="block")
                yield Checkbox("말머리 변경", "flair" in actions, id="flair")
            with Horizontal(classes="row"):
                yield select({code: info[1] for code, info in BLOCK_DURATIONS.items()}, block.value, "duration")
                yield Input(block.reason, placeholder="차단 사유", id="reason")
                yield Input(actions.get("flair", Action("flair")).value, placeholder="변경할 말머리 이름", id="flair-value")
            yield Static("", id="editor-status", markup=False)
            yield Button("저장", id="save", variant="primary")

    def on_mount(self):
        self.query_one("#conditions", DataTable).add_columns("조건", "연산", "값")
        self.refresh_conditions()

    def refresh_conditions(self):
        table = self.query_one("#conditions", DataTable)
        table.clear()
        for condition in self.conditions:
            operation = ("미포함" if condition.negate else "포함") if condition.field in TEXT_FIELDS else (
                "아니다" if condition.negate else "이다")
            table.add_row(FIELDS[condition.field], operation, Text(BLOCKED_PACKAGES.get(condition.value, condition.value)))

    @on(Select.Changed, "#field")
    def field_changed(self, event):
        self.query_one("#package").display = event.value == "dccon"
        argument = self.query_one("#condition-value", Input)
        argument.display = event.value in VALUE_FIELDS
        argument.placeholder = "0 이상의 댓글 수" if event.value in COUNT_FIELDS else "키워드 / 말머리 / 갤러리"

    @on(Button.Pressed)
    def button(self, event):
        def value(widget_id, widget_type):
            return self.query_one("#" + widget_id, widget_type).value

        if event.button.id == "add-condition":
            field = value("field", Select)
            argument = ""
            if field == "dccon":
                argument = value("package", Select)
            elif field in VALUE_FIELDS:
                argument = value("condition-value", Input).strip()
                if not argument:
                    self.query_one("#editor-status", Static).update("조건 값을 입력하세요.")
                    return
            self.conditions.append(Condition(field, argument, value("operator", Select) == "no"))
            self.refresh_conditions()
        elif event.button.id in {"remove-condition", "load-condition"}:
            table = self.query_one("#conditions", DataTable)
            if self.conditions and event.button.id == "remove-condition":
                self.conditions.pop(table.cursor_row)
                self.refresh_conditions()
            elif self.conditions:
                item = self.conditions[table.cursor_row]
                self.query_one("#field", Select).value = item.field
                self.query_one("#operator", Select).value = "no" if item.negate else "yes"
                self.query_one("#condition-value", Input).value = item.value
                if item.field == "dccon":
                    self.query_one("#package", Select).value = item.value
        elif event.button.id == "save":
            actions = []
            if value("delete", Checkbox):
                actions.append(Action("delete"))
            if value("block", Checkbox):
                actions.append(Action("block", value("duration", Select), value("reason", Input)))
            if value("flair", Checkbox):
                actions.append(Action("flair", value("flair-value", Input).strip()))
            rule = Rule(value("name", Input), tuple(self.conditions), tuple(actions), value("scope", Select),
                        value("mode", Select), value("logic", Select), value("enabled", Checkbox), value("toast", Checkbox))
            try:
                self.dismiss(validate(Profile((rule,))).rules[0])
            except DCInsideError as exc:
                self.query_one("#editor-status", Static).update(str(exc))


class AIAdminApp(App):
    TITLE = "dcinside · AI 관리자"
    BINDINGS = [("ctrl+q", "quit", "종료")]
    CSS = """
    Screen { background: $surface; }
    #heading { height: 2; padding: 0 2; text-style: bold; color: $accent; }
    #status { height: auto; min-height: 1; color: $warning; padding: 0 1; }
    .row { height: auto; min-height: 3; layout: grid; grid-size: 4; grid-gutter: 0 1; }
    .row > * { width: 1fr; min-width: 0; }
    .buttons { height: 3; }
    .buttons Button { min-width: 8; margin-right: 1; }
    #metrics, #approval-detail { height: auto; padding: 1; }
    #scan-progress { height: 1; padding: 0 1; color: $accent; }
    #events, #history-log { height: 1fr; border: round $secondary; }
    #rules-table, #approval-table { height: 1fr; }
    #conditions { height: 8; }
    .dialog { width: 90%; height: 90%; border: round $accent; background: $surface; padding: 1 2; }
    ModalScreen { align: center middle; }
    """

    def __init__(self, args):
        super().__init__()
        self.args = args
        self.gallery = args.gallery_option or args.gallery or DEFAULT_GALLERY
        self.profile = None
        self.run_stop = None
        self.test_stop = None
        self.decisions = None
        self.approvals = {}
        self.reviewing = set()
        self.apply_default = args.apply

    def compose(self) -> ComposeResult:
        yield Static("AI 관리자 · Pi · Ctrl+A D 분리 / Ctrl+Q 모드 선택" if getattr(self.args, "pi_session", False)
                         else "AI 관리자", id="heading")
        yield Static("", id="status", markup=False)
        with TabbedContent():
            with TabPane("감시", id="monitor"):
                with Horizontal(classes="row"):
                    yield Input(self.gallery, placeholder="갤러리 코드", id="gallery")
                    yield Checkbox("실제 적용", self.apply_default, id="apply")
                    yield Button("시작", id="start", variant="primary")
                    yield Button("중지", id="stop", disabled=True)
                yield Static("", id="metrics", markup=False)
                yield Static("", id="scan-progress", markup=False)
                yield RichLog(id="events", wrap=True, max_lines=250)
            with TabPane("규칙", id="rules"):
                with Horizontal(classes="buttons"):
                    yield Button("추가", id="add-rule")
                    yield Button("편집", id="edit-rule")
                    yield Button("복제", id="copy-rule")
                    yield Button("켜기/끄기", id="toggle-rule")
                    yield Button("제거", id="remove-rule")
                    yield Button("↑", id="raise-rule")
                    yield Button("↓", id="lower-rule")
                yield DataTable(id="rules-table", cursor_type="row")
                yield Label("새 글 간격 / 댓글 간격 / 댓글 페이지")
                with Horizontal(classes="row"):
                    yield Input("1", type="integer", id="post-interval")
                    yield Input("60", type="integer", id="comment-interval")
                    yield Input("5", type="integer", id="comment-pages")
                    yield Checkbox("댓글 검사", id="comments")
                with Horizontal(classes="row"):
                    yield select({"local": "로컬 CUDA", "lan": "LAN"}, "local", "backend")
                    yield Input(placeholder="LAN 모델 (선택)", id="model")
                    yield Button("설정 저장", id="save-settings")
                with Horizontal(classes="row"):
                    yield Input(placeholder="시험할 글번호", type="integer", id="test-id")
                    yield Button("규칙 시험", id="test-rule")
            with TabPane("승인 대기", id="approval"):
                yield DataTable(id="approval-table", cursor_type="row")
                yield Static("", id="approval-detail", markup=False)
                with Horizontal(classes="buttons"):
                    yield Button("승인", id="approve", variant="primary")
                    yield Button("거절", id="reject")
                    yield Button("글 열기", id="open-post")
            with TabPane("기록", id="history"):
                yield Button("새로고침", id="refresh-history")
                yield RichLog(id="history-log", wrap=True, max_lines=100)
        yield Footer()

    def on_mount(self):
        self.query_one("#rules-table", DataTable).add_columns("우선", "규칙", "대상", "처리", "상태")
        self.query_one("#approval-table", DataTable).add_columns("대상", "규칙", "예정 조치")
        if self.load_gallery():
            self.start_watch()

    def status(self, detail):
        self.query_one("#status", Static).update(detail)

    def load_gallery(self):
        gallery = self.query_one("#gallery", Input).value.strip()
        if gallery == self.gallery and self.profile is not None:
            return True
        try:
            profile = load(gallery)
        except DCInsideError as exc:
            self.status(str(exc))
            return False
        self.gallery, self.profile = gallery, profile
        for name, value in {"post-interval": profile.post_interval, "comment-interval": profile.comment_interval,
                            "comment-pages": profile.comment_pages, "model": profile.model}.items():
            self.query_one(f"#{name}", Input).value = str(value)
        self.query_one("#backend", Select).value = profile.backend
        self.query_one("#comments", Checkbox).value = profile.comments
        self.refresh_rules()
        self.refresh_history()
        return True

    @on(Input.Submitted, "#gallery")
    def select_gallery(self):
        if self.load_gallery():
            self.status(f"{self.gallery} · 프로필 열림")

    def refresh_rules(self):
        table = self.query_one("#rules-table", DataTable)
        position = table.cursor_row
        table.clear()
        for number, rule in enumerate(self.profile.rules, 1):
            table.add_row(str(number), Text(rule.name), "글" if rule.scope == "post" else "댓글",
                          MODES[rule.mode], "사용" if rule.enabled else "끔")
        if table.row_count:
            table.move_cursor(row=min(position, table.row_count - 1))

    def save_profile(self, profile):
        try:
            profile = validate(profile)
            save(self.gallery, profile)
        except DCInsideError as exc:
            self.status(str(exc))
            return False
        self.profile = profile
        self.refresh_rules()
        self.status("저장했습니다. 감시 중이면 다음 시작부터 반영됩니다.")
        return True

    def refresh_history(self):
        log = self.query_one("#history-log", RichLog)
        log.clear()
        try:
            rows = history_rows(default_db_path().with_name("ai-admin-actions.sqlite3"), self.gallery, 100)
        except DCInsideError as exc:
            log.write(Text(str(exc)))
            return
        for row in rows:
            stamp = datetime.fromisoformat(row.get("finished") or row["recorded"]).replace(tzinfo=timezone.utc)
            kst = stamp.astimezone(timezone(timedelta(hours=9)))
            log.write(Text(f"{kst:%Y-%m-%d %H:%M:%S} · {action_message(row)}"))
        if not rows:
            log.write("기록이 없습니다.")

    def start_watch(self):
        if self.run_stop is not None or not self.load_gallery():
            return
        self.run_stop = Event()
        self.decisions = SimpleQueue()
        self.approvals.clear()
        self.reviewing.clear()
        self.queue_depth = 0
        self.query_one("#approval-table", DataTable).clear()
        self.query_one("#approval-detail", Static).update("")
        self.query_one("#events", RichLog).clear()
        self.query_one("#scan-progress", Static).update("새 글 대기 중")
        for name in ("start", "gallery", "apply"):
            self.query_one(f"#{name}").disabled = True
        self.query_one("#stop").disabled = False
        self.status("")
        self.launch(self.gallery, self.profile, self.run_stop, self.decisions, self.query_one("#apply", Checkbox).value)

    @work(thread=True, group="ai-admin-watch")
    def launch(self, gallery, profile, stop, decisions, apply, post=None):
        args = Namespace(**vars(self.args))
        args.gallery, args.gallery_option, args.apply, args.post = gallery, None, apply, post
        if post:
            args.no_toast = True
        try:
            run(args, profile=profile, stopping=stop, decisions=decisions,
                sink=lambda event: self.call_from_thread(self.receive, stop, event))
        except (DCInsideError, OSError) as exc:
            self.call_from_thread(self.receive, stop, {"event": "hold", "detail": str(exc), "totals": {}})
        finally:
            self.call_from_thread(self.finished, stop)

    def finished(self, stop):
        if stop is self.test_stop:
            self.test_stop = None
            self.query_one("#test-rule").disabled = False
            return
        if stop is not self.run_stop:
            return
        self.run_stop = None
        self.query_one("#scan-progress", Static).update("")
        self.approvals.clear()
        self.reviewing.clear()
        self.query_one("#approval-table", DataTable).clear()
        self.query_one("#approval-detail", Static).update("")
        for name in ("start", "gallery", "apply"):
            self.query_one(f"#{name}").disabled = False
        self.query_one("#stop").disabled = True
        self.refresh_history()

    def receive(self, stop, event):
        if stop not in (self.run_stop, self.test_stop):
            return
        kind = event["event"]
        if kind == "progress":
            if stop is self.run_stop:
                detail = event["detail"]
                line = f"#{event['post_id']} · {detail}" if detail else "새 글 대기 중"
                self.query_one("#scan-progress", Static).update(line)
            return
        if stop is self.run_stop:
            counts = event["totals"]
            mode = "적용" if self.query_one("#apply", Checkbox).value else "미리보기"
            metrics = self.query_one("#metrics", Static)
            if kind == "queue":
                self.queue_depth = event.get("queued", 0)
            metrics.update(f"{self.gallery} · {mode} · 대기 {getattr(self, 'queue_depth', 0)} · "
                           f"검사 {counts.get('posts', 0)}글/{counts.get('comments', 0)}댓글 · "
                           f"일치 {counts.get('match', 0)} · 보류 {counts.get('hold', 0)} · 반영 {counts.get('applied', 0)}")
        if kind not in {"scanned", "queue"}:
            prefix = "시험 · " if stop is self.test_stop else ""
            target = f"#{event['post_id']} · " if event.get("post_id") else ""
            style = {"hold": "yellow", "match": "cyan", "applied": "green", "approval": "bright_yellow"}.get(kind, "")
            self.query_one("#events", RichLog).write(Text(prefix + target + event["detail"], style=style))
        if kind == "approval" and event.get("actionable"):
            key = event["approval_id"]
            if key not in self.approvals:
                self.approvals[key] = event
                label = f"#{event['post_id']}"
                if event["comment_id"]:
                    label += f" / 댓글 {event['comment_id']}"
                self.query_one("#approval-table", DataTable).add_row(label, Text(event["rule"]), Text(event["actions"]), key=key)
        if kind == "decision":
            key = event["approval_id"]
            self.reviewing.discard(key)
            if self.approvals.pop(key, None) is not None:
                table = self.query_one("#approval-table", DataTable)
                table.remove_row(key)
                if not table.row_count:
                    self.query_one("#approval-detail", Static).update(event["detail"])
            self.status(event["detail"])
        if kind in {"applied", "decision"}:
            self.refresh_history()

    @on(DataTable.RowHighlighted, "#approval-table")
    def highlight_approval(self, event):
        item = self.approvals.get(event.row_key.value)
        if item:
            self.query_one("#approval-detail", Static).update(
                f"{item['title']}\n{item['conditions']} · {item['actions']}\n{item['url']}")

    def review_approval(self, action):
        table = self.query_one("#approval-table", DataTable)
        if not table.row_count or self.run_stop is None or self.run_stop.is_set():
            return
        key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
        if action == "open-post":
            webbrowser.open(self.approvals[key]["url"])
            return
        if key in self.reviewing:
            return
        self.reviewing.add(key)
        self.decisions.put((key, action == "approve"))
        self.status("검토 결과 처리 중")

    @on(Button.Pressed)
    def button(self, event):
        button = event.button.id
        if button == "start":
            self.start_watch()
        elif button == "stop":
            if self.run_stop is not None:
                self.run_stop.set()
                self.status("감시 중지 중")
        elif button in {"approve", "reject", "open-post"}:
            self.review_approval(button)
        elif button == "refresh-history":
            self.refresh_history()
        elif not self.load_gallery():
            return
        elif button == "save-settings":
            try:
                self.save_profile(replace(self.profile, post_interval=int(self.query_one("#post-interval", Input).value),
                                          comment_interval=int(self.query_one("#comment-interval", Input).value),
                                          comment_pages=int(self.query_one("#comment-pages", Input).value),
                                          comments=self.query_one("#comments", Checkbox).value,
                                          backend=self.query_one("#backend", Select).value,
                                          model=self.query_one("#model", Input).value.strip()))
            except ValueError:
                self.status("조회 간격과 페이지 수는 정수로 입력하세요.")
        elif button == "test-rule" and self.test_stop is None:
            raw = self.query_one("#test-id", Input).value
            if not raw.isascii() or not raw.isdigit() or not int(raw):
                self.status("시험할 글번호를 입력하세요.")
                return
            self.test_stop = Event()
            self.query_one("#test-rule").disabled = True
            self.query_one(TabbedContent).active = "monitor"
            self.launch(self.gallery, self.profile, self.test_stop, None, False, int(raw))
        else:
            self.edit_rules(button)

    def edit_rules(self, button):
        rules = list(self.profile.rules)
        table = self.query_one("#rules-table", DataTable)
        row = table.cursor_row
        if button == "add-rule" or (button in {"edit-rule", "copy-rule"} and rules):
            def changed(rule):
                if rule is not None:
                    if button in {"add-rule", "copy-rule"}:
                        rules.append(rule)
                    else:
                        rules[row] = rule
                    self.save_profile(replace(self.profile, rules=tuple(rules)))

            initial = Rule("", ()) if button == "add-rule" else rules[row]
            if button == "copy-rule":
                initial = replace(initial, name=f"{initial.name} 복사", mode="notify")
            self.push_screen(RuleEditor(initial), changed)
        elif button == "toggle-rule" and rules:
            rules[row] = replace(rules[row], enabled=not rules[row].enabled)
            self.save_profile(replace(self.profile, rules=tuple(rules)))
        elif button == "remove-rule" and rules:
            rules.pop(row)
            self.save_profile(replace(self.profile, rules=tuple(rules)))
        elif button in {"raise-rule", "lower-rule"} and rules:
            destination = row + (-1 if button == "raise-rule" else 1)
            if 0 <= destination < len(rules):
                rules[row], rules[destination] = rules[destination], rules[row]
                if self.save_profile(replace(self.profile, rules=tuple(rules))):
                    table.move_cursor(row=destination)

    def on_unmount(self):
        for stop in (self.run_stop, self.test_stop):
            if stop is not None:
                stop.set()
