from __future__ import annotations

from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from threading import Event
import time
import unittest
from unittest.mock import patch

from textual.widgets import DataTable, Input, Select, Static

from dcinside_cli.cli import main
from dcinside_cli.client import Client
from dcinside_cli.errors import DCInsideError
from dcinside_cli.parsing import Entry
from dcinside_cli.tui import DCInsideApp, HelpScreen, run_ui


class Store:
    def __init__(self):
        self.calls = []
        self.fail = False
        self.empty = False
        self.delay = False
        self.rows = None

    def factory(self):
        return FakeClient(self)


class FakeClient:
    def __init__(self, store):
        self.store = store

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def entries(self, gallery, start=1, end=1):
        self.store.calls.append(("entries", gallery, start, end))
        if self.store.delay and gallery == "slow":
            time.sleep(0.25)
        if self.store.fail:
            raise DCInsideError("모의 연결 실패")
        if self.store.empty:
            return []
        self.scan_stats = {"pages": end-start+1, "elapsed": 0.5, "pages_per_second": (end-start+1)/0.5}
        if getattr(self,"progress",None):
            self.progress("목록 1/1p · 2.00 p/s · 0.5초")
        if self.store.rows is not None:
            return self.store.rows
        return [
            Entry(start, 1, f"{gallery} 공지 · 이용 안내", "staff", "공지", "관리자"),
            Entry(start, 103, "Python 터미널에서 읽는 갤러리", "reader123", "정보", "파이썬 독자"),
            Entry(start, 102, "[red]제목 문구[/red]는 그대로 표시", None, "일반", "익명"),
        ]

    def search(self, gallery, *, title=None, user_id=None, title_content=None, nickname=None, comment=None, start_page=1, end_page=1):
        self.store.calls.append(("search", gallery, title, user_id, start_page, end_page))
        rows = self.entries(gallery, start_page, end_page)
        options = {"title":title,"user_id":user_id,"title_content":title_content,"nickname":nickname,"comment":comment}
        mode,query=next((k,v.casefold()) for k,v in options.items() if v is not None)
        def text(row):
            if mode=="title": return row.title
            if mode=="user_id": return row.user_id or ""
            if mode=="nickname": return row.author or ""
            if mode=="title_content": return row.title+" "+self.post(gallery,row.post_id)["content"]
            return " ".join(c["text"] for c in self.comments(gallery,row.post_id))
        return [row for row in rows if query in text(row).casefold()]

    def post(self, gallery, post_id):
        self.store.calls.append(("post", gallery, post_id))
        return {"post_id": post_id, "title": f"선택한 게시글 {post_id}", "subject": "정보", "author": "예시 작성자",
                "user_id": "reader123", "time": "2026-11-01 12:00", "views": 42, "upvotes": 3, "comment_count": 2,
                "content": "본문입니다.\n[red]이 문구도 실제 텍스트입니다.[/red]\n두 번째 문단"}

    def comments(self, gallery, post_id):
        self.store.calls.append(("comments", gallery, post_id))
        return [{"author": "첫 독자", "text": "클릭으로 댓글을 읽습니다.", "is_reply":False}, {"author": "다른 독자", "text": "반갑습니다.", "is_reply":True}]


class DispatchTests(unittest.TestCase):
    def test_ui_dispatch_and_default_command(self):
        with patch("dcinside_cli.tui.run_ui", return_value=0) as ui:
            self.assertEqual(main([]), 0)
            ui.assert_called_once_with()
        with patch("dcinside_cli.tui.run_ui", return_value=0) as ui:
            self.assertEqual(main(["ui", "aoegame", "--start", "2", "--end", "3", "--sort", "newest", "--user-id", "reader123"]), 0)
            ui.assert_called_once_with("aoegame", 2, 3, "newest", title=None, user_id="reader123", title_content=None, nickname=None, comment=None)

    def test_noninteractive_ui_has_clear_error(self):
        with patch("sys.stdin", StringIO()), redirect_stdout(StringIO()), redirect_stderr(StringIO()) as err:
            self.assertEqual(run_ui(), 2)
        self.assertIn("대화형 터미널", err.getvalue())

    def test_cancelled_client_stops_before_request(self):
        stop = Event()
        stop.set()
        with Client(cancel_event=stop) as client, patch.object(client.session, "request") as request:
            with self.assertRaisesRegex(DCInsideError, "취소"):
                client.entries("programming")
            request.assert_not_called()


class InteractionTests(unittest.IsolatedAsyncioTestCase):
    async def settle(self, app, pilot):
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()

    async def type_into(self, pilot, selector, text):
        await pilot.click(selector)
        await pilot.press("ctrl+a")
        await pilot.press(*text)

    async def test_click_post_comments_and_cached_body(self):
        store = Store()
        app = DCInsideApp(client_factory=store.factory)
        async with app.run_test(size=(140, 44)) as pilot:
            await self.settle(app, pilot)
            self.assertEqual(app.query_one("#posts", DataTable).row_count, 3)
            await pilot.click("#posts", offset=(20, 2))
            await self.settle(app, pilot)
            self.assertIsNotNone(app.selected)
            self.assertIn("본문입니다", str(app.query_one("#reader", Static).content))
            await pilot.click("#show-comments")
            await self.settle(app, pilot)
            self.assertIn("댓글 2개", str(app.query_one("#reader", Static).content))
            self.assertIn("ㄴ 다른 독자", str(app.query_one("#reader", Static).content))
            await pilot.click("#show-post")
            await self.settle(app, pilot)
            self.assertEqual(sum(call[0] == "post" for call in store.calls), 1)
            self.assertIn("[red]이 문구", str(app.query_one("#reader", Static).content))

    async def test_real_typing_title_search_and_clear(self):
        store = Store()
        app = DCInsideApp(client_factory=store.factory)
        async with app.run_test(size=(140, 44)) as pilot:
            await self.settle(app, pilot)
            await self.type_into(pilot, "#query", "python")
            await pilot.press("enter")
            await self.settle(app, pilot)
            self.assertEqual([row.post_id for row in app.entries], [103])
            self.assertIn(("search", "programming", "python", None, 1, 1), store.calls)
            await pilot.click("#clear-search")
            await self.settle(app, pilot)
            self.assertEqual(len(app.entries), 3)

    async def test_member_id_dropdown_and_search_button(self):
        store = Store()
        app = DCInsideApp(client_factory=store.factory)
        async with app.run_test(size=(140, 44)) as pilot:
            await self.settle(app, pilot)
            await pilot.click("#mode")
            await pilot.press("down", "down", "down", "enter")
            self.assertEqual(app.query_one("#mode", Select).value, "user-id")
            await self.type_into(pilot, "#query", "reader123")
            await pilot.click("#search")
            await self.settle(app, pilot)
            self.assertEqual([row.post_id for row in app.entries], [103])

    async def test_page_fields_navigation_and_sort_dropdown(self):
        store = Store()
        app = DCInsideApp(client_factory=store.factory)
        async with app.run_test(size=(140, 44)) as pilot:
            await self.settle(app, pilot)
            await self.type_into(pilot, "#start", "2")
            await self.type_into(pilot, "#end", "3")
            await pilot.click("#sort")
            await pilot.press("down", "enter")
            await pilot.click("#load")
            await self.settle(app, pilot)
            self.assertEqual([row.post_id for row in app.entries], [103, 102, 1])
            self.assertEqual(app.loaded_query.start, 2)
            await pilot.click("#next")
            await self.settle(app, pilot)
            self.assertEqual((app.loaded_query.start, app.loaded_query.end), (4, 5))
            await pilot.click("#previous")
            await self.settle(app, pilot)
            self.assertEqual((app.loaded_query.start, app.loaded_query.end), (2, 3))

    async def test_slash_commands_help_and_invalid_input(self):
        store = Store()
        app = DCInsideApp(client_factory=store.factory)
        async with app.run_test(size=(140, 44)) as pilot:
            await self.settle(app, pilot)
            for command in ("/range 2 4", "/sort newest", "/gallery aoegame"):
                await self.type_into(pilot, "#query", command)
                await pilot.press("enter")
                await self.settle(app, pilot)
            self.assertEqual(app.loaded_query.gallery, "aoegame")
            self.assertEqual((app.loaded_query.start, app.loaded_query.end), (1, 1))
            await self.type_into(pilot, "#query", "/range 4 2")
            await pilot.press("enter")
            await pilot.pause()
            self.assertTrue(app.query_one("#status").has_class("error"))
            self.assertEqual(app.loaded_query.start, 1)
            await pilot.press("f1")
            await pilot.pause()
            self.assertIsInstance(app.screen, HelpScreen)
            await pilot.click("#close-help")
            await pilot.pause()
            self.assertNotIsInstance(app.screen, HelpScreen)

    async def test_error_retry_empty_results_and_keyboard_open(self):
        store = Store()
        store.fail = True
        app = DCInsideApp(client_factory=store.factory)
        async with app.run_test(size=(140, 44)) as pilot:
            await self.settle(app, pilot)
            self.assertIn("모의 연결 실패", str(app.query_one("#reader", Static).content))
            store.fail = False
            await pilot.click("#load")
            await self.settle(app, pilot)
            app.query_one("#posts", DataTable).focus()
            await pilot.press("down", "enter")
            await self.settle(app, pilot)
            self.assertIsNotNone(app.post_data)
            await pilot.press("ctrl+l")
            self.assertEqual(app.focused.id, "query")
            await self.type_into(pilot, "#query", "missing")
            await pilot.press("enter")
            await self.settle(app, pilot)
            self.assertEqual(len(app.entries), 0)
            self.assertIn("검색 결과가 없습니다", str(app.query_one("#reader", Static).content))

    async def test_late_old_gallery_does_not_replace_new_gallery(self):
        store = Store()
        store.delay = True
        app = DCInsideApp("slow", client_factory=store.factory)
        async with app.run_test(size=(140, 44)) as pilot:
            await pilot.pause(0.03)
            app.query_one("#gallery", Input).value = "newgallery"
            await pilot.click("#load")
            await self.settle(app, pilot)
            await pilot.pause(0.3)
            self.assertEqual(app.loaded_query.gallery, "newgallery")
            self.assertIn("newgallery", app.entries[0].title)

    async def test_compact_layout_input_and_scroll_regions(self):
        app = DCInsideApp(client_factory=Store().factory)
        async with app.run_test(size=(80, 30)) as pilot:
            await self.settle(app, pilot)
            self.assertTrue(app.has_class("compact"))
            self.assertGreater(app.query_one("#reader-pane").region.y, app.query_one("#list-pane").region.y)
            self.assertGreater(app.query_one("#posts").size.height, 2)
            await pilot.click("#query")
            self.assertEqual(app.focused.id, "query")

    async def test_all_search_modes_dropdown_and_progress_speed(self):
        app = DCInsideApp(client_factory=Store().factory)
        modes = [("title", "PYth", [103]), ("title-content", "본문", [1,103,102]),
                 ("nickname", "독자", [103]), ("user-id", "DER", [103]), ("comment", "반갑", [1,103,102])]
        async with app.run_test(size=(160, 48)) as pilot:
            await self.settle(app,pilot)
            self.assertIn("p/s", str(app.query_one("#status", Static).content))
            for index,(mode,query,expected) in enumerate(modes):
                with self.subTest(mode=mode):
                    app.query_one("#mode", Select).value="title"
                    await pilot.pause()
                    await pilot.click("#mode")
                    if index: await pilot.press(*(["down"]*index))
                    await pilot.press("enter")
                    await self.type_into(pilot,"#query",query)
                    await pilot.press("enter")
                    await self.settle(app,pilot)
                    self.assertEqual(app.loaded_query.mode,mode)
                    self.assertEqual([row.post_id for row in app.entries],expected)

    async def test_long_title_is_one_line_and_uses_new_width_on_resize(self):
        store=Store()
        title="긴 제목을 줄이지 않고 끝까지 표시합니다 "*16+"제목끝"
        store.rows=[Entry(1,7,title,"reader123","정보","닉네임")]
        app=DCInsideApp(client_factory=store.factory)
        async with app.run_test(size=(140,44)) as pilot:
            await self.settle(app,pilot)
            table=app.query_one("#posts",DataTable)
            columns=table.ordered_columns
            self.assertEqual([column.label.plain for column in columns], ["글번호","말머리","작성자(식별코드)","제목"])
            self.assertEqual(table.get_cell("7",columns[-1].key).plain,title)
            self.assertEqual(table.get_cell("7",columns[-2].key).plain,"닉네임(reader123)")
            self.assertEqual(table.ordered_rows[0].height,1)
            self.assertTrue(table.get_cell("7",columns[-1].key).no_wrap)
            self.assertEqual(table.get_cell("7",columns[-1].key).overflow,"ellipsis")
            original_width=columns[-1].width
            await pilot.resize_terminal(220,48)
            await pilot.pause()
            self.assertGreater(table.ordered_columns[-1].width,original_width)
            self.assertEqual(table.get_cell("7",table.ordered_columns[-1].key).plain,title)


if __name__ == "__main__":
    unittest.main()

