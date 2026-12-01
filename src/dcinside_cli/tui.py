"""Interactive, mouse-enabled terminal reader inspired by Codex CLI's composer."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import shlex
import sys
from threading import Event
from itertools import zip_longest
from urllib.parse import urljoin

from rich.text import Text
from textual import on, work
from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Footer, Input, Select, Static

from . import __version__
from .client import Client, validate_gallery
from .errors import DCInsideError
from .parsing import author_label
from .comment_format import comment_author
from .images import ImageCache, image_to_ascii

SEARCH_MODES = [("제목", "title"), ("제목+내용", "title-content"), ("닉네임", "nickname"),
                ("식별 코드", "user-id"), ("댓글 내용", "comment")]
SEARCH_FIELDS = {"title": "title", "title-content": "title_content", "nickname": "nickname", "user-id": "user_id", "comment": "comment"}


HELP = """DCINSIDE · 터미널 리더

갤러리·시작·끝·정렬을 지정하고 [조회]를 누르세요.
글을 클릭하거나 목록에서 ↑↓로 이동 후 Enter를 누르면 본문이 열립니다.
오른쪽 [댓글] 버튼으로 선택한 글의 댓글을 읽습니다.
본문 텍스트를 먼저 표시하고, 이미지 자리는 로드중... 이후 ASCII 그림으로 자동 교체합니다.

하단에 제목을 입력하고 Enter 또는 [검색]을 누르세요.
검색 방식은 제목·제목+내용·닉네임·식별 코드·댓글 내용입니다.
모든 검색은 대소문자 구분 없이 입력 문자열이 포함되면 일치합니다.
[전체 목록]으로 검색을 해제합니다. 이전·다음은 현재 페이지 범위만큼 이동합니다.

/gallery aoegame    갤러리 변경, 검색·페이지 초기화
/page 3             3페이지만 조회
/range 2 5          2~5페이지 조회
/sort newest        최신순 (글번호 내림차순)
/sort site          웹사이트 순서
/open 123456        글번호로 본문 열기
/comments           선택한 글의 댓글 열기
/help               이 도움말
/quit               종료

Ctrl+L 입력창  ·  F5 새로고침  ·  Alt+←/→ 페이지 이동  ·  Ctrl+Q 종료
Windows: Ctrl을 누른 채 휠로 터미널 글자 크기 조절, 놓으면 UI 마우스 복구
UI는 공개 글·댓글 조회만 제공합니다.
"""


def plain(value) -> str:
    return "".join(c for c in str(value) if c.isprintable() or c in "\n\t")


@dataclass(frozen=True)
class Query:
    gallery: str
    start: int
    end: int
    sort: str
    mode: str
    text: str


class ReaderInput(Input):
    # Familiar Windows editing behavior instead of readline's Ctrl+A = Home.
    BINDINGS = [Binding("ctrl+a", "select_all", show=False)]


class PostTable(DataTable):
    def on_resize(self, event):
        if self.app.entries:
            self.call_after_refresh(self.app.render_entries)

    async def _on_click(self, event):
        meta = event.style.meta
        row, column = meta.get("row", -1), meta.get("column", -1)
        already_selected = (row, column) == (self.cursor_coordinate.row, self.cursor_coordinate.column)
        await super()._on_click(event)
        if not already_selected and row >= 0 and column >= 0 and not self.disabled and row < self.row_count:
            # DataTable normally needs a second click after moving the cursor.
            # A reader opens the clicked row immediately; keyboard selection is unchanged.
            self._post_selected_message()


class ReaderContent(Static):
    def on_resize(self, event):
        self.call_after_refresh(self.app.resize_images)


class HelpScreen(ModalScreen):
    BINDINGS = [("escape", "dismiss", "닫기")]

    def compose(self) -> ComposeResult:
        with Vertical(id="help-dialog"):
            with VerticalScroll():
                yield Static(HELP, markup=False)
            yield Button("닫기 · Esc", id="close-help", variant="primary")

    @on(Button.Pressed, "#close-help")
    def close_help(self):
        self.dismiss()


class DCInsideApp(App):
    TITLE = "DCINSIDE"
    SUB_TITLE = ""
    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        Binding("ctrl+l", "composer", "검색 입력", priority=True),
        Binding("f5", "refresh", "새로고침"),
        Binding("alt+left", "previous", "이전"),
        Binding("alt+right", "next", "다음"),
        Binding("f1", "help", "도움말"),
        Binding("ctrl+q", "quit", "종료", priority=True),
        Binding("ctrl+c", "quit", "종료", show=False, priority=True),
    ]
    CSS = """
    Screen { background: #0d1119; color: #d5deec; }
    #brand { height: 1; padding: 0 2; color: #8fe3d3; background: #121925; content-align: left middle; }
    #controls { height: 3; padding: 0 1; }
    Input, Select { margin: 0 1 0 0; }
    Input { background: #101721; border: round #344356; }
    Input:focus { border: round #8fe3d3; }
    #gallery { width: 1fr; max-width: 28; min-width: 12; }
    #start, #end { width: 11; }
    #sort { width: 22; }
    Button { min-width: 8; height: 3; margin: 0 1 0 0; border: none; background: #233045; color: #d5deec; }
    Button:hover { background: #364b62; }
    Button.-primary { background: #8fe3d3; color: #0d1119; }
    Button:focus { text-style: bold; }
    #actions { height: 1; padding: 0 1; }
    #actions Button { height: 1; min-height: 1; padding: 0 1; }
    #list-summary { width: 1fr; content-align: left middle; color: #93a4bc; padding-left: 1; }
    #workspace { height: 1fr; padding: 0 1; }
    #list-pane { width: 55%; height: 1fr; border: round #2e3e54; margin-right: 1; }
    #list-pane:focus-within { border: round #8fe3d3; }
    #posts { height: 1fr; background: #0d1119; }
    DataTable > .datatable--header { background: #182234; color: #9cb4d2; text-style: bold; }
    DataTable > .datatable--cursor { background: #1d4351; color: #e5fffa; }
    #reader-pane { width: 1fr; height: 1fr; border: round #2e3e54; }
    #reader-actions { height: 3; padding: 0 1; }
    #reader-scroll { height: 1fr; padding: 0 2 1 2; overflow-y: scroll; }
    #reader { height: auto; }
    #composer { height: auto; margin: 0 1; border-top: solid #344356; }
    #composer-row { height: 3; }
    #prompt { width: 3; content-align: center middle; color: #8fe3d3; text-style: bold; }
    #query { width: 1fr; }
    #mode { width: 22; }
    #status { height: 1; color: #8fe3d3; padding-left: 1; }
    #status.error { color: #ffa7a2; }
    Footer { height: 1; background: #121925; }
    .compact #workspace { layout: vertical; }
    .compact #list-pane { width: 100%; height: 1fr; margin-right: 0; }
    .compact #reader-pane { width: 100%; height: 1fr; }
    .compact #list-summary { display: none; }
    HelpScreen { align: center middle; background: #000000 60%; }
    #help-dialog { width: 76; max-width: 95%; height: 90%; padding: 1 2; background: #121925; border: round #8fe3d3; }
    #help-dialog VerticalScroll { height: 1fr; }
    #close-help { width: 100%; margin-top: 1; }
    """

    def __init__(self, gallery="programming", start=1, end=1, sort="site", *,
                 title=None, user_id=None, title_content=None, nickname=None, comment=None, client_factory=Client):
        super().__init__()
        options = {"title": title, "user-id": user_id, "title-content": title_content, "nickname": nickname, "comment": comment}
        mode, text = next(((key, value) for key, value in options.items() if value is not None), ("title", ""))
        self.initial = Query(gallery, start, end, sort, mode, text)
        self.client_factory = client_factory
        self.loaded_query: Query | None = None
        self.entries = []
        self.selected: tuple[str, int] | None = None
        self.post_data: dict | None = None
        self.comment_data: list | None = None
        self.list_generation = 0
        self.detail_generation = 0
        self.list_busy = False
        self.detail_busy = False
        self.list_stop = Event()
        self.detail_stop = Event()
        self.scan_stats = {}
        self._table_layout = None
        self.detail_view = None
        self.image_stop = Event()
        self.image_cache = ImageCache()
        self.image_results = {}
        self.image_errors = {}
        self.image_width = 0
        self.image_active_stop = None
        self._image_update_timer = None
        self._image_resize_timer = None
        self._zoom_bridge = None
        self._zoom_timer = None
        self._console_zoom = None

    def compose(self) -> ComposeResult:
        yield Static(f"DCINSIDE  {__version__}", id="brand", markup=False)
        with Horizontal(id="controls"):
            yield ReaderInput(self.initial.gallery, placeholder="갤러리 코드", id="gallery")
            yield ReaderInput(str(self.initial.start), type="integer", id="start")
            yield ReaderInput(str(self.initial.end), type="integer", id="end")
            yield Select([("사이트 순서", "site"), ("최신순", "newest")], value=self.initial.sort, allow_blank=False, id="sort")
            yield Button("조회", id="load", variant="primary")
        with Horizontal(id="actions"):
            yield Button("◀ 이전", id="previous")
            yield Button("다음 ▶", id="next")
            yield Button("전체 목록", id="clear-search")
            yield Static("글을 클릭하거나 Enter로 열기", id="list-summary", markup=False)
        with Horizontal(id="workspace"):
            with Vertical(id="list-pane"):
                yield PostTable(id="posts", cursor_type="row", zebra_stripes=True, show_row_labels=False)
            with Vertical(id="reader-pane"):
                with Horizontal(id="reader-actions"):
                    yield Button("본문", id="show-post", disabled=True)
                    yield Button("댓글", id="show-comments", disabled=True)
                    yield Button("도움말", id="help")
                with VerticalScroll(id="reader-scroll"):
                    yield ReaderContent("", id="reader", markup=False)
        with Vertical(id="composer"):
            with Horizontal(id="composer-row"):
                yield Static("›", id="prompt")
                yield ReaderInput(self.initial.text, placeholder="검색어 입력 · Enter로 검색", id="query")
                yield Select(SEARCH_MODES, value=self.initial.mode, allow_blank=False, id="mode")
                yield Button("검색", id="search", variant="primary")
            yield Static("준비 중…", id="status", markup=False)
        yield Footer()

    def on_mount(self):
        if sys.platform == "win32" and not self.is_headless:
            from .terminal_zoom import windows_zoom_bridge, native_console_zoom
            self._console_zoom = native_console_zoom()
            self._zoom_bridge = None if self._console_zoom else windows_zoom_bridge(self._driver)
            if self._zoom_bridge is not None:
                self._zoom_timer = self.set_interval(0.02, self.poll_terminal_zoom)
        self.theme = "textual-dark"
        for identifier, label in (("gallery", "갤러리"), ("start", "시작"), ("end", "끝"), ("query", "검색 · 명령")):
            self.query_one(f"#{identifier}", Input).border_title = label
        self.query_one("#list-pane").border_title = "POSTS"
        self.query_one("#reader-pane").border_title = "READER"
        table = self.query_one("#posts", DataTable)
        self.show_welcome()
        self.query_one("#query", Input).focus()
        self.action_refresh()

    def poll_terminal_zoom(self):
        if self._zoom_bridge is not None:
            self._zoom_bridge.poll(self.app_focus)

    async def on_event(self, event):
        # Intercept before dispatch to scrollable widgets, which otherwise
        # consume the wheel and never let an App handler see it.
        if (self._console_zoom is not None and isinstance(event, (events.MouseScrollUp, events.MouseScrollDown))
                and event.ctrl and not event.shift and not event.meta):
            event.stop()
            event.prevent_default()
            try:
                size = self._console_zoom.adjust(1 if isinstance(event, events.MouseScrollUp) else -1)
                self.status(f"콘솔 글자 크기 {size}px · Ctrl+휠 · 6–48px")
            except OSError as exc:
                self.status(str(exc), error=True)
            return
        await super().on_event(event)

    def on_resize(self, event):
        self.set_class(event.size.width < 110, "compact")
        if self.entries:
            self.call_after_refresh(self.render_entries)

    def render_entries(self):
        table = self.query_one("#posts", DataTable)
        available = max(45, table.size.width - 2)
        layout = (available, id(self.entries))
        if layout == self._table_layout:
            return
        self._table_layout = layout
        row = table.cursor_row
        table.clear(columns=True)
        number_width = max(6, max((len(str(e.post_id)) for e in self.entries), default=6))
        subject_width = 6
        author_width = min(30, max(14, available // 3))
        title_width = max(10, available - number_width - subject_width - author_width - 8)
        table.add_column("글번호", width=number_width)
        table.add_column("말머리", width=subject_width)
        table.add_column("작성자(식별코드)", width=author_width)
        table.add_column("제목", width=title_width)
        for entry in self.entries:
            table.add_row(*(Text(" ".join(plain(value).split()), no_wrap=True, overflow="ellipsis") for value in (
                entry.post_id, entry.subject or "-", author_label(entry.author, entry.user_id), entry.title,
            )), key=str(entry.post_id), height=1)
        if self.entries:
            table.move_cursor(row=min(row, len(self.entries) - 1))

    def status(self, message, *, error=False):
        widget = self.query_one("#status", Static)
        widget.update(plain(message))
        widget.set_class(error, "error")
        widget.display = bool(message)

    def reader(self, text, *, reset_scroll=True):
        widget = self.query_one("#reader", Static)
        content = plain(text)
        if widget.content != content:
            widget.update(content)
        if reset_scroll:
            self.query_one("#reader-scroll", VerticalScroll).scroll_home(animate=False)

    def show_welcome(self):
        self.reader("갤러리에서 읽고, 검색하고, 살펴보세요.\n\n"
                    "목록의 글을 클릭하면 이곳에 본문이 열립니다.\n"
                    "하단에서 검색 방식을 고르고 검색어를 입력하세요.\n\n"
                    "Ctrl+L 검색 입력 · F1 도움말")

    def form_query(self):
        gallery = self.query_one("#gallery", Input).value.strip()
        validate_gallery(gallery)
        try:
            start, end = (int(self.query_one(f"#{key}", Input).value) for key in ("start", "end"))
        except ValueError as exc:
            raise DCInsideError("시작·끝 페이지에 정수를 입력하세요.") from exc
        if start < 1 or end < start:
            raise DCInsideError("페이지는 1 이상, 시작 ≤ 끝이어야 합니다.")
        return Query(gallery, start, end, str(self.query_one("#sort", Select).value),
                     str(self.query_one("#mode", Select).value), self.query_one("#query", Input).value.strip())

    def action_refresh(self):
        if self.query_one("#query", Input).value.strip().startswith("/"):
            self.submit_composer()
            return
        try:
            state = self.form_query()
        except DCInsideError as exc:
            self.status(str(exc), error=True)
            return
        self.list_generation += 1
        self.detail_generation += 1
        self.list_stop.set()
        self.detail_stop.set()
        self.image_stop.set()
        self.detail_view = None
        self.list_stop = Event()
        self.selected = None
        self.post_data = self.comment_data = None
        self.loaded_query = None
        self.entries = []
        self._table_layout = None
        self.detail_busy = False
        self.list_busy = True
        table = self.query_one("#posts", DataTable)
        table.clear()
        table.disabled = True
        for button in ("show-post", "show-comments"):
            self.query_one(f"#{button}", Button).disabled = True
        self.status(f"◌ {state.gallery} · {state.start}–{state.end}페이지 조회 중…")
        self.reader("조회 중…\n\n입력창과 다른 메뉴는 계속 사용할 수 있습니다.")
        self.load_entries(state, self.list_generation, self.list_stop)

    def fetch_entries(self, state, stop):
        with self.client_factory() as client:
            client.cancel_event = stop
            client.progress = lambda message: self.thread_progress(stop, message)
            if state.text:
                key = SEARCH_FIELDS[state.mode]
                entries = client.search(state.gallery, **{key: state.text}, start_page=state.start, end_page=state.end)
            else:
                entries = client.entries(state.gallery, state.start, state.end)
            stats = getattr(client, "scan_stats", {})
        return (sorted(entries, key=lambda entry: entry.post_id, reverse=True) if state.sort == "newest" else entries), stats

    def thread_progress(self, stop, message):
        if not stop.is_set():
            try:
                self.call_from_thread(self.apply_progress, stop, message)
            except RuntimeError:
                pass

    def apply_progress(self, stop, message):
        if stop is self.list_stop and not stop.is_set():
            self.status(message)

    @work(exclusive=True, group="listing")
    async def load_entries(self, state, generation, stop):
        try:
            entries, stats = await asyncio.to_thread(self.fetch_entries, state, stop)
        except Exception as exc:
            if generation == self.list_generation:
                self.list_busy = False
                self.query_one("#posts", DataTable).disabled = False
                self.status(f"조회 실패: {exc}", error=True)
                self.reader(f"목록을 가져오지 못했습니다.\n\n{exc}\n\n설정을 확인하고 조회 또는 F5로 다시 시도하세요.")
            return
        if generation != self.list_generation:
            return
        self.list_busy = False
        self.entries, self.loaded_query = entries, state
        self.scan_stats = stats
        table = self.query_one("#posts", DataTable)
        table.disabled = False
        self.render_entries()
        summary = f"{state.gallery} · {state.start}–{state.end}p · {len(entries)}개"
        self.query_one("#list-summary", Static).update(summary)
        speed = f" · 목록 {stats['pages_per_second']:.2f} p/s · {stats.get('search_elapsed', stats['elapsed']):.1f}초" if stats else ""
        self.status(f"● {summary} · {'최신순' if state.sort == 'newest' else '웹사이트 순서'}" +
                    (f" · {dict((key, label) for label, key in SEARCH_MODES)[state.mode]} 검색" if state.text else "") + speed)
        if entries:
            self.show_welcome()
        else:
            self.reader("검색 결과가 없습니다.\n\n검색어 또는 페이지 범위를 바꿔보세요.\n[전체 목록]을 누르면 검색을 해제합니다.")

    @on(DataTable.RowSelected, "#posts")
    def select_entry(self, event):
        if self.loaded_query is not None:
            self.open_detail(self.loaded_query.gallery, int(event.row_key.value))

    def open_detail(self, gallery, post_id, view="post"):
        self.image_stop.set()
        self.detail_view = view
        if self.selected != (gallery, post_id):
            self.selected = (gallery, post_id)
            self.post_data = self.comment_data = None
            self.image_results = {}
            self.image_errors = {}
            self.image_width = 0
        self.detail_generation += 1
        self.detail_stop.set()
        self.detail_stop = Event()
        for button in ("show-post", "show-comments"):
            self.query_one(f"#{button}", Button).disabled = False
        cached = self.post_data if view == "post" else self.comment_data
        if cached is not None:
            self.detail_busy = False
            self.display_detail(view, cached)
            return
        self.detail_busy = True
        self.reader(f"{'본문' if view == 'post' else '댓글'}을 불러오는 중…")
        self.status(f"{'본문' if view == 'post' else '댓글'} 조회 중…")
        self.load_detail(gallery, post_id, view, self.detail_generation, self.detail_stop)

    def fetch_detail(self, gallery, post_id, view, stop):
        with self.client_factory() as client:
            client.cancel_event = stop
            return client.post(gallery, post_id) if view == "post" else client.comments(gallery, post_id)

    @work(exclusive=True, group="detail")
    async def load_detail(self, gallery, post_id, view, generation, stop):
        try:
            result = await asyncio.to_thread(self.fetch_detail, gallery, post_id, view, stop)
        except Exception as exc:
            if generation == self.detail_generation:
                self.detail_busy = False
                self.status(f"조회 실패: {exc}", error=True)
                self.reader(f"{'본문' if view == 'post' else '댓글'}을 읽지 못했습니다.\n\n{exc}\n\n위 버튼으로 다시 시도할 수 있습니다.")
            return
        if generation != self.detail_generation:
            return
        self.detail_busy = False
        if view == "post":
            self.post_data = result
        else:
            self.comment_data = result
        self.display_detail(view, result)

    def display_detail(self, view, result):
        self.detail_view = view
        if view == "post":
            text = self.post_text(result)
        else:
            text = f"댓글 {len(result)}개\n\n" + self.blocks_text(self.media_blocks())
        self.reader(text)
        self.status("")
        self.call_after_refresh(self.start_images)

    def media_blocks(self):
        if self.detail_view == "post":
            blocks = (self.post_data or {}).get("content_blocks", [])
        else:
            blocks = []
            for i, comment in enumerate(self.comment_data or [], 1):
                blocks.append({"type":"text", "text":f"{i}. {comment_author(comment)}\n{comment['text']}"})
                icons = [{"type":"image", "kind":"dccon", "url":urljoin('https://gall.dcinside.com', icon['url']),
                          "is_big":icon.get('is_big',False)} for icon in comment.get('dccons',[]) if icon.get('url')]
                blocks.extend(icons)
            if not blocks:
                blocks = [{"type":"text", "text":"댓글이 없습니다."}]
        grouped = []
        for block in blocks:
            if (block.get('kind') == 'dccon' and grouped and grouped[-1].get('kind') == 'dccon'):
                first = grouped.pop()
                grouped.append({'type':'dccon_group','items':[first,block]})
            else:
                grouped.append(block)
        return grouped

    def image_blocks(self):
        result = []
        for i, block in enumerate(self.media_blocks()):
            if block['type'] == 'image':
                result.append(block)
            elif block['type'] == 'dccon_group':
                available = max(2,self.image_columns()-2)
                desired = [27 if item.get('is_big') else 18 for item in block['items']]
                scale = min(1,available/sum(desired))
                for slot,(item,width) in enumerate(zip(block['items'],desired)):
                    result.append({**item,'_slot':(i,slot),'_max_width':max(1,int(width*scale))})
        return result

    def blocks_text(self, blocks):
        parts = []
        image_number = 0
        columns = self.image_columns()
        group_images = {b.get('_slot'):b for b in self.image_blocks() if '_slot' in b}
        def cell_line(value, width):
            text = Text(value)
            text.truncate(width, overflow='ellipsis')
            return text.plain + ' ' * max(0,width-text.cell_len)
        for index, block in enumerate(blocks):
            if block['type'] == 'text':
                parts.append(block['text'])
            elif block['type'] == 'dccon_group':
                panels = []
                for slot in range(2):
                    item = group_images[(index,slot)]
                    key = self.image_key(item)
                    width = item['_max_width']
                    rendered = self.image_results.get(key)
                    label = '대왕콘' if item.get('is_big') else '일반콘'
                    art = rendered[1] if rendered else '로드 실패' if key in self.image_errors else '로드중...'
                    panels.append((width,[label]+art.split('\n')))
                parts.append('[더블콘 · 왼쪽 / 오른쪽]\n'+'\n'.join(
                    cell_line(left,panels[0][0])+'  '+cell_line(right,panels[1][0])
                    for left,right in zip_longest(panels[0][1],panels[1][1],fillvalue='')))
            elif block['type'] == 'image':
                image_number += 1
                key = self.image_key(block)
                rendered = self.image_results.get(key)
                label = '대왕콘' if block.get('is_big') else '디시콘' if block.get('kind') == 'dccon' else '이미지'
                if key in self.image_errors:
                    parts.append(f'[{label} {image_number}] 로드 실패: {self.image_errors[key]}')
                elif rendered is not None:
                    art = '\n'.join(line[:columns] for line in rendered[1].split('\n'))
                    parts.append(f'[{label} {image_number}]\n{art}')
                else:
                    parts.append(f'[{label} {image_number}] 로드중...')
        return '\n\n'.join(parts)

    def post_text(self, result):
        body = self.blocks_text(self.media_blocks()) or result.get("content") or "(텍스트 본문 없음)"
        return (f"{result['title']}\n\n"
                    f"{result.get('subject') or '-'} · {result.get('author') or '-'}\n"
                    f"식별 코드 {result.get('user_id') or '-'}\n"
                    f"{result.get('time') or '-'}\n"
                    f"조회 {result.get('views')} · 추천 {result.get('upvotes')} · 댓글 {result.get('comment_count')}\n\n"
                    f"{body}")

    def image_columns(self):
        # Reserve one cell for a scrollbar appearing after the image grows.
        return max(1, min(120, self.query_one("#reader").content_size.width - 1))

    def resize_images(self):
        if self.detail_view is not None and (self.post_data or self.comment_data) and self.image_width != self.image_columns():
            if self._image_resize_timer is not None:
                self._image_resize_timer.stop()
            self._image_resize_timer = self.set_timer(0.12, self.start_images)

    @staticmethod
    def image_key(block):
        # A single asset may appear as both a regular and a giant DCcon.
        if '_slot' in block:
            return (block['url'],bool(block.get('is_big')),block['_slot'])
        return (block["url"], bool(block.get("is_big"))) if block.get("kind") == "dccon" else block["url"]

    def image_target_width(self, block):
        return min(self.image_width, block.get('_max_width',27 if block.get("is_big") else 18)) if block.get("kind") == "dccon" else self.image_width

    def update_image_reader(self):
        self._image_update_timer = None
        if self.query("#reader") and self.detail_view is not None and not self.detail_busy:
            text = self.post_text(self.post_data) if self.detail_view == 'post' and self.post_data else f'댓글 {len(self.comment_data or [])}개\n\n'+self.blocks_text(self.media_blocks())
            self.reader(text, reset_scroll=False)

    def schedule_image_update(self):
        if self._image_update_timer is None:
            self._image_update_timer = self.set_timer(0.08, self.update_image_reader)

    def start_images(self):
        if not self.query("#reader") or self.detail_view is None or not (self.post_data or self.comment_data):
            return
        blocks = {self.image_key(b): b for b in self.image_blocks()}
        if not blocks:
            return
        self.image_width = self.image_columns()
        self.update_image_reader()
        # A scrollbar or terminal resize can change width during a download.
        # Let that download finish and then reconvert its cached bytes.
        if self.image_active_stop is self.image_stop and not self.image_stop.is_set():
            return
        pending = [block for key, block in blocks.items() if key not in self.image_errors and
                   self.image_results.get(key, (None,))[0] != self.image_target_width(block)]
        if pending:
            if self.image_stop.is_set():
                self.image_stop = Event()
            self.image_active_stop = self.image_stop
            referer = (self.post_data or {}).get("source_url") or f"https://gall.dcinside.com/board/view/?id={self.selected[0]}&no={self.selected[1]}"
            self.load_images(pending, referer, self.image_width, self.detail_generation, self.image_stop)

    def fetch_image(self, url, referer, stop):
        with self.client_factory() as client:
            client.cancel_event = stop
            return client.image(url, referer)

    @work(exclusive=True, group="images")
    async def load_images(self, urls, referer, width, generation, stop):
        try:
            await self.render_images(urls, referer, width, generation, stop)
        finally:
            if self.image_active_stop is stop:
                self.image_active_stop = None
            if not stop.is_set() and generation == self.detail_generation:
                self.call_after_refresh(self.start_images)

    async def render_images(self, blocks, referer, width, generation, stop):
        for block in blocks:
            url = block["url"]
            key = self.image_key(block)
            target = min(width, block.get('_max_width',27 if block.get("is_big") else 18)) if block.get("kind") == "dccon" else width
            if stop.is_set():
                return
            try:
                data = self.image_cache.get(url)
                if data is None:
                    data = await asyncio.to_thread(self.fetch_image, url, referer, stop)
                if stop.is_set():
                    return
                self.image_cache.put(url, data)
                art = await asyncio.to_thread(image_to_ascii, data, target)
            except Exception as exc:
                if stop.is_set() or generation != self.detail_generation:
                    return
                self.image_errors[key] = plain(exc)
            else:
                if stop.is_set() or generation != self.detail_generation:
                    return
                self.image_results[key] = (target, art)
            self.schedule_image_update()

    def move_pages(self, direction):
        try:
            state = self.form_query()
        except DCInsideError as exc:
            self.status(str(exc), error=True)
            return
        span = state.end - state.start + 1
        if direction < 0 and state.start == 1:
            self.status("첫 페이지입니다.")
            return
        start = max(1, state.start + direction * span)
        self.query_one("#start", Input).value = str(start)
        self.query_one("#end", Input).value = str(start + span - 1)
        self.action_refresh()

    def action_previous(self):
        self.move_pages(-1)

    def action_next(self):
        self.move_pages(1)

    def action_composer(self):
        self.query_one("#query", Input).focus()

    def action_help(self):
        self.push_screen(HelpScreen())

    def action_quit(self):
        self.list_stop.set()
        self.detail_stop.set()
        self.image_stop.set()
        self.exit()

    def on_unmount(self):
        if self._console_zoom is not None:
            self._console_zoom.close()
        if self._zoom_timer is not None:
            self._zoom_timer.stop()
        # Application shutdown disables all reporting through the driver.
        self._zoom_bridge = None
        self.list_stop.set()
        self.detail_stop.set()
        self.image_stop.set()

    @on(Button.Pressed)
    def button_pressed(self, event):
        identifier = event.button.id
        if identifier in {"load", "search"}:
            self.submit_composer()
        elif identifier == "previous":
            self.action_previous()
        elif identifier == "next":
            self.action_next()
        elif identifier == "clear-search":
            self.query_one("#query", Input).value = ""
            self.action_refresh()
        elif identifier == "help":
            self.action_help()
        elif identifier in {"show-post", "show-comments"} and self.selected:
            self.open_detail(*self.selected, "post" if identifier == "show-post" else "comments")

    @on(Input.Submitted)
    def input_submitted(self, event):
        if event.input.id == "query":
            self.submit_composer()
        else:
            self.action_refresh()

    def submit_composer(self):
        field = self.query_one("#query", Input)
        value = field.value.strip()
        if not value.startswith("/"):
            self.action_refresh()
            return
        field.value = self.loaded_query.text if self.loaded_query else ""
        try:
            args = shlex.split(value)
            command, values = args[0], args[1:]
            if command == "/help" and not values:
                self.action_help()
                return
            if command == "/quit" and not values:
                self.action_quit()
                return
            if command == "/comments" and not values:
                if not self.selected:
                    raise DCInsideError("먼저 목록에서 글을 선택하세요.")
                self.open_detail(*self.selected, "comments")
                return
            if command == "/open" and len(values) == 1:
                post_id = int(values[0])
                if post_id < 1:
                    raise ValueError()
                gallery = self.loaded_query.gallery if self.loaded_query else self.form_query().gallery
                self.open_detail(gallery, post_id)
                return
            if command == "/gallery" and len(values) == 1:
                validate_gallery(values[0])
                self.query_one("#gallery", Input).value = values[0]
                self.query_one("#start", Input).value = self.query_one("#end", Input).value = "1"
                field.value = ""
            elif command in {"/page", "/range"} and len(values) == (1 if command == "/page" else 2):
                start, end = int(values[0]), int(values[-1])
                if start < 1 or end < start:
                    raise ValueError()
                self.query_one("#start", Input).value = str(start)
                self.query_one("#end", Input).value = str(end)
            elif command == "/sort" and values in (["newest"], ["site"]):
                self.query_one("#sort", Select).value = values[0]
            else:
                raise DCInsideError("알 수 없는 명령 또는 인자입니다. /help로 사용법을 확인하세요.")
            self.action_refresh()
        except (ValueError, DCInsideError) as exc:
            self.status(str(exc) or "페이지·글번호는 올바른 양의 정수로 입력하세요.", error=True)


def run_ui(gallery="programming", start=1, end=1, sort="site", *, title=None, user_id=None, title_content=None, nickname=None, comment=None):
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print("UI는 대화형 터미널에서 실행하세요. 예: dcinside ui aoegame", file=sys.stderr)
        return 2
    DCInsideApp(gallery, start, end, sort, title=title, user_id=user_id, title_content=title_content, nickname=nickname, comment=comment).run()
    return 0


def main():
    from .cli import main as cli_main
    return cli_main(["ui", *sys.argv[1:]])

