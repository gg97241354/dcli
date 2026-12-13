from __future__ import annotations

import asyncio
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from textual.widgets import Button, Checkbox, Input, Select, Static

from dcinside_cli.batch_review import (
    BatchReviewApp, BatchSelection, BatchSetupApp, BlockedCandidatesScreen, EvidenceScreen,
)
from dcinside_cli.cli import main
from dcinside_cli.errors import DCInsideError
from dcinside_cli.moderation import (
    BLOCK_HEADERS, BLOCK_LIST, POST_BLOCK, _block_batches, _is_currently_blocked, block_accounts,
    preview_blocked_accounts,
)
from dcinside_cli.review_db import BlockCandidate, ReviewStore


class CandidateTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "test.sqlite3"
        with ReviewStore(self.path) as store, store.db:
            store.db.executemany("INSERT INTO records VALUES (?, ?, ?)", [
                ("a", 10, "common"), ("a", 20, "common"), ("a", 30, "older"),
                ("b", 40, "common"), ("b", 50, "common"), ("b", 60, "older"),
                ("c", 99, "common"), ("c", 98, "common"), ("c", 97, "only_c"),
                ("c", 96, "older"),
            ])

    def test_latest_posts_and_limit_before_grouping(self):
        with ReviewStore(self.path) as store:
            self.assertEqual(store.block_candidates("a", "b", "c", 3), (
                3, [BlockCandidate("common", 20, 50, 99)],
            ))
            self.assertEqual(store.block_candidates("a", "b", "c", 100), (
                4, [BlockCandidate("common", 20, 50, 99), BlockCandidate("older", 30, 60, 96)],
            ))
            self.assertEqual(store.block_candidates("a", "b", "missing", 3), (0, []))
            self.assertEqual(store.block_candidates("a", "missing", "c", 3), (3, []))

    def test_cli_passes_only_reviewed_selection_to_submission(self):
        stderr = StringIO()
        auth = object()
        with patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True), patch(
            "dcinside_cli.cli.open_block_session", return_value=nullcontext(auth),
        ), patch("dcinside_cli.cli.preview_blocked_accounts", return_value={"common"}) as preview, patch(
            "dcinside_cli.batch_review.BatchReviewApp",
        ) as review, patch("dcinside_cli.cli.block_accounts", return_value=0) as submit, redirect_stderr(stderr):
            review.return_value.run.return_value = BatchSelection(("older",), 1, 0, "latest-post")
            result = main([
                "moderation", "block-batch", "c", "--gallery-a", "a", "--gallery-b", "b",
                "--recent-posts", "100", "--db", str(self.path), "--duration", "7d",
                "--reason", "도배", "--bypasscheck-ckeks", "--exclude-blocked", "--method", "latest-post",
            ])
        self.assertEqual(result, 0)
        self.assertIn("후보 1 · 포함 1 · 제외 0 · 기존 차단으로 제외 1", stderr.getvalue())
        self.assertIn("미리보기 미확인 1", stderr.getvalue())
        preview.assert_called_once_with(auth, ("common", "older"))
        self.assertEqual(review.call_args.args[1], [BlockCandidate("older", 30, 60, 96)])
        self.assertEqual(review.call_args.kwargs["blocked_ids"], ("common",))
        submit.assert_called_once_with(
            "c", ("older",), "7d", "도배", confirm_from_flag=True, storage=None, exclude_blocked=True,
            auth=auth, post_ids={"older": 96}, silent=False,
        )

    def test_short_command_opens_form_or_review(self):
        with redirect_stdout(StringIO()), patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True), patch(
            "dcinside_cli.batch_review.BatchSetupApp",
        ) as setup, patch("dcinside_cli.batch_review.BatchReviewApp") as review, patch(
            "dcinside_cli.cli.block_accounts",
        ) as submit:
            setup.return_value.run.return_value = None
            review.return_value.run.return_value = None
            self.assertEqual(main(["bb", "c", "-a", "a"]), 1)
            setup.assert_called_once_with(
                ("a", None, "c"), recent_posts=None, duration=None, reason=None, db=None,
                exclude_blocked=False, method="direct",
            )
            for prefix in (["bb"], ["moderation", "bb"]):
                self.assertEqual(main([
                    *prefix, "c", "-a", "a", "-b", "b", "-n", "3", "-d", "7d", "-r", "도배",
                    "--db", str(self.path),
                ]), 1)
            self.assertEqual(review.call_count, 2)
            self.assertEqual(review.call_args.args[1], [BlockCandidate("common", 20, 50, 99)])
            submit.assert_not_called()

    def test_silent_batch_requires_and_submits_only_selected_candidates(self):
        command = [
            "bb", "c", "-a", "a", "-b", "b", "-n", "100", "-d", "7d", "-r", "도배", "--db", str(self.path),
        ]
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()), patch(
            "dcinside_cli.batch_review.BatchSetupApp",
        ) as setup, patch("dcinside_cli.batch_review.BatchReviewApp") as review, patch(
            "dcinside_cli.cli.block_accounts", return_value=0,
        ) as submit:
            self.assertEqual(main(["--silent", "bb"]), 1)
            self.assertEqual(main([*command, "--silent"]), 1)
            self.assertEqual(main([*command, "--silent", "--user-id", "missing"]), 1)
            submit.assert_not_called()
            self.assertEqual(main([
                "--silent", *command, "--user-id", "older", "--exclude-blocked", "--method", "latest-post",
            ]), 0)
            submit.assert_called_once_with(
                "c", ("older",), "7d", "도배", confirm_from_flag=False, storage=None,
                exclude_blocked=True, auth=None, post_ids={"older": 96}, silent=True,
            )
            setup.assert_not_called()
            review.assert_not_called()


def codes(count):
    return tuple(f"account{index:013}" for index in range(count))


def history_page(user_id, statuses, *, number=1, next_page=False):
    url = f"{BLOCK_LIST}?id=c&s_type=search_user_id&s_keyword={user_id}"
    headings = "".join(f"<th>{title}</th>" for title in BLOCK_HEADERS)
    rows = "".join(
        f"<tr><td>{index}</td><td>닉네임 (<span>{account}</span>)</td>"
        f"<td>글</td><td>도배</td><td>1일</td><td>처리일</td><td>{status}</td></tr>"
        for index, (account, status) in enumerate(statuses, number * 100)
    )
    paging = (
        f'<div class="bottom_paging_box"><a href="?page={number + 1}">다음</a></div>' if next_page else ""
    )
    return SimpleNamespace(url=f"{url}&page={number}", text=f"<table><tr>{headings}</tr>{rows}</table>{paging}")


class BlockHistoryTests(unittest.TestCase):
    def test_large_candidate_lists_scan_gallery_once(self):
        auth = SimpleNamespace(session=object(), gallery="c", page=object())
        with patch("dcinside_cli.moderation._block_history_pages", return_value=iter([[
            {"account": "닉 (active) + IP", "status": "차단 중"},
            {"account": "닉 (expired)", "status": "기간 만료"},
            {"account": "닉 (other)", "status": "차단 중"},
        ]])), patch("dcinside_cli.moderation._is_currently_blocked") as per_account, redirect_stderr(StringIO()):
            self.assertEqual(preview_blocked_accounts(auth, (*codes(10), "active", "expired")), {"active"})
        per_account.assert_not_called()

    def test_checks_exact_account_and_a_later_page(self):
        with patch("dcinside_cli.moderation._management_page", side_effect=[
            history_page("account", [("account", "차단 만료"), ("account2", "차단 중")], next_page=True),
            history_page("account", [("account", "차단 중 <a>해제</a>")], number=2),
        ]) as request:
            self.assertTrue(_is_currently_blocked(None, "c", "account"))
        self.assertEqual(request.call_args.kwargs, {})
        self.assertEqual(request.call_args.args[1]["page"], 2)

    def test_inactive_or_empty_and_unknown_status(self):
        for records in ([], [("account", "차단 만료"), ("account", "차단 해제")]):
            with patch("dcinside_cli.moderation._management_page", return_value=history_page("account", records)):
                self.assertFalse(_is_currently_blocked(None, "c", "account"))
        with patch("dcinside_cli.moderation._management_page", return_value=history_page("account", [
            ("account", "예상 외 상태"),
        ])):
            with self.assertRaisesRegex(DCInsideError, "판별"):
                _is_currently_blocked(None, "c", "account")


class SubmissionTests(unittest.TestCase):
    def setUp(self):
        for name, value in (
            ("_cached_login", (None, None)), ("_login", None),
            ("_management_page", SimpleNamespace(url="https://example.invalid")), ("_check_block_permission", "token"),
        ):
            mock = self.enterContext(patch(f"dcinside_cli.moderation.{name}", return_value=value))
            if name == "_check_block_permission":
                self.permission = mock
        self.request = self.enterContext(patch("dcinside_cli.moderation._request"))
        self.stdout = self.enterContext(redirect_stdout(StringIO()))
        self.stderr = self.enterContext(redirect_stderr(StringIO()))

    def test_500_character_boundary_and_cap(self):
        ids = (*codes(23), "x" * 17, "y")
        batches = ["\n".join(batch) for batch in _block_batches(ids)]
        self.assertEqual([len(batch) for batch in batches], [500, 1])
        with self.assertRaises(DCInsideError):
            block_accounts("c", codes(51), "1h", "도배", confirm_from_flag=True)
        self.permission.assert_not_called()
        self.request.assert_not_called()

    def test_permission_denied_and_confirmation_cancel_send_nothing(self):
        self.permission.side_effect = DCInsideError("권한 없음")
        with self.assertRaisesRegex(DCInsideError, "권한 없음"):
            block_accounts("c", codes(2), "1h", "도배", confirm_from_flag=True)
        self.permission.side_effect = None
        with patch("builtins.input", return_value="취소"):
            self.assertEqual(block_accounts("c", codes(2), "1h", "도배"), 1)
        self.request.assert_not_called()

    def test_success_and_split_fields(self):
        self.request.return_value = SimpleNamespace(status_code=200, json=lambda: {"result": "success"})
        with patch("builtins.input") as confirm:
            self.assertEqual(block_accounts("c", codes(50), "7d", "도배", confirm_from_flag=True), 0)
        confirm.assert_not_called()
        self.permission.assert_called_once()
        fields = [call.kwargs["data"] for call in self.request.call_args_list]
        self.assertEqual([len(field["user_codes"].splitlines()) for field in fields], [23, 23, 4])
        self.assertTrue(all(field["gallery_id"] == "c" and field["avoid_hour"] == 168 for field in fields))
        self.assertEqual(tuple(code for field in fields for code in field["user_codes"].splitlines()), codes(50))

    def test_exclusion_filters_before_confirmation_and_submission(self):
        self.request.return_value = SimpleNamespace(status_code=200, json=lambda: {"result": "success"})
        with patch("dcinside_cli.moderation._is_currently_blocked", side_effect=[True, False]), patch(
            "dcinside_cli.moderation._gallery_csrf", return_value="token",
        ), patch("builtins.input", return_value="차단") as confirm:
            self.assertEqual(block_accounts("c", ("old", "new"), "7d", "도배", exclude_blocked=True), 0)
        confirm.assert_called_once()
        self.request.assert_called_once()
        self.assertEqual(self.request.call_args.kwargs["data"]["user_codes"], "new")
        self.assertIn("1개 제외 · old", self.stderr.getvalue())
        self.assertIn("대상 식별 코드 · new", self.stderr.getvalue())

    def test_latest_post_sends_only_verified_post_without_delete_or_ip(self):
        url = "https://gall.dcinside.com/mgallery/board/view/?id=c&no=96"
        article = SimpleNamespace(
            status_code=200, url=url,
            text='<script>var _GALLERY_TYPE_="M";</script><div class="gallview_head">'
                 '<span class="title_subject">제목</span><div class="gall_writer" data-uid="account"></div></div>',
        )
        self.request.side_effect = [article, SimpleNamespace(status_code=200, json=lambda: {"result": "success"})]
        with patch("dcinside_cli.moderation._gallery_csrf", return_value="token"):
            self.assertEqual(block_accounts("c", ("account",), "7d", "도배", confirm_from_flag=True,
                                            post_ids={"account": 96}), 0)
        get, post = self.request.call_args_list
        self.assertEqual(get.args[1], "GET")
        self.assertEqual(post.args[1:], ("POST", POST_BLOCK))
        self.assertEqual(post.kwargs["headers"]["Referer"], url)
        self.assertEqual(post.kwargs["data"], {
            "id": "c", "ci_t": "token", "_GALLTYPE_": "M", "nos[]": 96, "parent": "",
            "avoid_hour": 168, "avoid_reason": 4, "avoid_reason_txt": "", "del_chk": 0, "avoid_type_chk": 0,
        })
        self.request.reset_mock()
        article.text = article.text.replace('data-uid="account"', 'data-uid="another"')
        self.request.side_effect = [article]
        with self.assertRaisesRegex(DCInsideError, "작성자 식별 코드"):
            block_accounts("c", ("account",), "7d", "도배", confirm_from_flag=True, post_ids={"account": 96})
        self.assertEqual(self.request.call_count, 1)

    def test_all_excluded_or_lookup_failure_send_nothing(self):
        with patch("dcinside_cli.moderation._is_currently_blocked", return_value=True), patch("builtins.input") as confirm:
            self.assertEqual(block_accounts("c", ("old",), "7d", "도배", exclude_blocked=True), 0)
            confirm.assert_not_called()
        with patch("dcinside_cli.moderation._is_currently_blocked", side_effect=DCInsideError("조회 실패")):
            with self.assertRaisesRegex(DCInsideError, "차단 요청 미전송"):
                block_accounts("c", ("old",), "7d", "도배", exclude_blocked=True, confirm_from_flag=True)
        self.request.assert_not_called()

    def test_rejection_and_unknown_stop_after_second_request(self):
        success = SimpleNamespace(status_code=200, json=lambda: {"result": "success"})
        for fail, label in (
            (SimpleNamespace(status_code=200, json=lambda: {"result": "fail", "msg": "거절"}), "서버 거절"),
            (SimpleNamespace(status_code=200, json=lambda: {"result": "other", "msg": "unknown"}), "반영 여부 미확인"),
            (DCInsideError("연결 시간 초과"), "반영 여부 미확인"),
        ):
            with self.subTest(label=label):
                self.request.reset_mock()
                self.stderr.seek(0)
                self.stderr.truncate()
                self.request.side_effect = [success, fail]
                with patch("builtins.input", return_value="차단"), self.assertRaises(DCInsideError):
                    block_accounts("c", codes(50), "7d", "도배")
                self.assertEqual(self.request.call_count, 2)
                self.assertIn(f"성공 응답 23개 계정 · 묶음 2/3 {label} 23개 계정 · 미전송 4개 계정",
                              self.stderr.getvalue())


class BatchReviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_blocked_accounts_are_displayed_before_candidate_review(self):
        app = BatchReviewApp(
            ("a", "b", "c"), [BlockCandidate("eligible", 1, 2, 3)], requested=10, available=8,
            duration_label="7일", reason="도배", exclude_blocked=True, blocked_ids=("already",),
        )
        async with app.run_test(size=(90, 28)) as pilot:
            self.assertIsInstance(app.screen, BlockedCandidatesScreen)
            self.assertEqual(app.screen.blocked_ids, ("already",))
            app.screen.query_one("#blocked-method", Select).value = "latest-post"
            await pilot.click("#blocked-continue")
            self.assertNotIsInstance(app.screen, BlockedCandidatesScreen)
            await pilot.click("#review")
        self.assertEqual(app.return_value, BatchSelection(("eligible",), 1, 0, "latest-post"))

    async def test_form_validates_and_keeps_inputs_when_no_candidates(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "setup.sqlite3"
            with ReviewStore(path) as store, store.db:
                store.db.executemany("INSERT INTO records VALUES (?, ?, ?)", [
                    ("a", 1, "common"), ("b", 2, "common"), ("c", 3, "common"),
                ])
            app = BatchSetupApp(("a", None, "c"), db=str(path))
            async with app.run_test(size=(80, 25)) as pilot:
                await pilot.press("f5")
                self.assertIn("갤러리 B", str(app.query_one("#setup-status", Static).content))
                app.query_one("#setup-b", Input).value = "empty"
                app.query_one("#setup-duration", Select).value = "7d"
                app.query_one("#setup-method", Select).value = "latest-post"
                app.query_one("#setup-reason", Input).value = "도배"
                await pilot.click("#find-candidates")
                async with asyncio.timeout(3):
                    while app.loading:
                        await pilot.pause(0.01)
                self.assertIn("일치하는 후보가 없습니다", str(app.query_one("#setup-status", Static).content))
                app.query_one("#setup-b", Input).value = "b"
                await pilot.click("#setup-exclude-blocked")
                await pilot.press("f5")
                async with asyncio.timeout(3):
                    while app.return_value is None:
                        await asyncio.sleep(0.01)
            options, available, candidates = app.return_value
            self.assertEqual((options.galleries, options.recent_posts, options.duration), (("a", "b", "c"), 100, "7d"))
            self.assertTrue(options.exclude_blocked)
            self.assertEqual(options.method, "latest-post")
            self.assertEqual((available, candidates), (1, [BlockCandidate("common", 1, 2, 3)]))

    async def test_preview_on_demand_toggle_and_submission_counts(self):
        calls = []

        class FakeClient:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def post(self, gallery, post_id):
                calls.append((gallery, post_id))
                if gallery == "b":
                    raise DCInsideError("삭제된 글")
                return {"user_id": "common", "title": "글 제목", "content": "본문 [red]"}

        app = BatchReviewApp(
            ("a", "b", "c"), [
                BlockCandidate("common", 1, 2, 3), BlockCandidate("second", 4, 5, 6),
                BlockCandidate("third", 7, 8, 9),
            ], requested=10, available=8, duration_label="7일", reason="도배", client_factory=FakeClient,
        )
        async with app.run_test(size=(100, 30)) as pilot:
            self.assertEqual(calls, [])
            await pilot.press("enter")
            self.assertIsInstance(app.screen, EvidenceScreen)
            async with asyncio.timeout(3):
                while len(app.previews[0]) < 3:
                    await pilot.pause(0.01)
            self.assertEqual(calls, [("a", 1), ("b", 2), ("c", 3)])
            self.assertEqual(app.previews[0], {0: True, 1: False, 2: True})
            await pilot.press("escape", "down", "space")
            await pilot.click("#review")
        self.assertEqual(app.return_value, BatchSelection(("common", "third"), 1, 1))

    async def test_cap_paging_and_exclude_all(self):
        app = BatchReviewApp(
            ("a", "b", "c"), [BlockCandidate(str(i), i, i, i) for i in range(1, 102)],
            requested=101, available=101, duration_label="7일", reason="도배",
        )
        async with app.run_test(size=(80, 25)) as pilot:
            self.assertTrue(app.query_one("#review", Button).disabled)
            await pilot.click("#next")
            self.assertEqual(app.page, 1)
            await pilot.click("#exclude-all")
            self.assertTrue(app.query_one("#review", Button).disabled)
            await pilot.press("space")
            self.assertFalse(app.query_one("#review", Button).disabled)
            await pilot.click("#review")
        self.assertEqual(app.return_value, BatchSelection(("101",), 1, 0))
