import asyncio
from argparse import Namespace
from dataclasses import replace
from pathlib import Path
from queue import SimpleQueue
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

import requests

from dcinside_cli import ai_rules, moderation_flair
from dcinside_cli.ai_admin_tui import AIAdminApp, RuleEditor
from dcinside_cli.ai_automation import Scan, run
from dcinside_cli.ai_rule_runner import RuleRunner
from dcinside_cli.ai_rules import Action, Condition, Profile, Rule
from dcinside_cli.cli import make_parser
from dcinside_cli.client import BoardReadGate, Client
from dcinside_cli.errors import DCInsideError, EmptyPageError
from dcinside_cli.moderation import POST_FLAIR
from dcinside_cli.parsing import parse_entries


class FlairTests(TestCase):
    def page(self, *, current="일반", controls=True):
        return Mock(
            url=moderation_flair.VIEW + "?id=test&no=10", status_code=200,
            text=f'<script>var _GALLERY_TYPE_ = "M";</script><div class="gallview_head">'
                 f'<span class="title_headtext">[{current}]</span><span class="title_subject">글</span></div>'
                 + ('<script id="minor_manager_view_buttons-tmpl" type="text/x-jquery-tmpl">'
                    '<div class="mng_subject_sel"><ul style="display:none">'
                    '<li data-value="2" onclick="chg_headtext(this)">질문</li></ul></div></script>' if controls else ""),
        )

    def test_check_is_read_only_even_when_destination_exists(self):
        args = make_parser().parse_args("moderation flair test 10 --to 질문 --check --silent".split())
        with (
            patch.object(moderation_flair, "_cached_login", return_value=(None, Mock())),
            patch.object(moderation_flair, "_login"),
            patch.object(moderation_flair, "_request", return_value=self.page()) as request,
        ):
            self.assertEqual(moderation_flair.run(args), 0)
        self.assertEqual([call.args[1] for call in request.call_args_list], ["GET"])

    def test_no_permission_signal_prevents_writes(self):
        with patch.object(moderation_flair, "_request", return_value=self.page(controls=False)):
            with self.assertRaisesRegex(DCInsideError, "권한"):
                moderation_flair.inspect_flair(Mock(), "test", 10)

    def test_opaque_response_is_checked_without_retransmission(self):
        opaque = Mock(status_code=200)
        opaque.json.side_effect = ValueError()
        with (
            patch.object(moderation_flair, "_request", side_effect=[self.page(), self.page(), opaque,
                                                                 self.page(current="질문")]) as request,
            patch.object(moderation_flair, "_gallery_csrf", return_value="token"),
        ):
            session = Mock()
            before = moderation_flair.inspect_flair(session, "test", 10)
            self.assertIn("재조회 확인", moderation_flair.change_flair(session, "test", 10, before, before.option("질문")))
        posts = [call for call in request.call_args_list if call.args[1] == "POST"]
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0].args[2], POST_FLAIR)
        self.assertEqual(posts[0].kwargs["data"],
                         {"ci_t": "token", "id": "test", "no": 10, "headtext": "2", "_GALLTYPE_": "M"})


class RuleTests(TestCase):
    def setUp(self):
        self.post = {"title": "ＡBC 공략", "content": "첫 번째 문장", "subject": "일반", "content_blocks": [],
                     "user_id": None, "source_url": "https://gall.dcinside.com/mgallery/board/view/?id=test&no=10"}

    def test_normalized_keyword_wins_and_missing_history_does_not_match_negation(self):
        rules = (
            Rule("미확인", (Condition("history", "example", True),)),
            Rule("제목", (Condition("title", "abc"),)),
            Rule("본문", (Condition("content", "문장"),)),
        )
        emitted = Mock()
        runner = RuleRunner("test", Profile(rules), None, None, None, emitted, Event())
        runner.evaluate_post(Scan(10, self.post))
        self.assertEqual(emitted.call_count, 1)
        self.assertEqual(emitted.call_args.kwargs["rule"], "제목")

    def test_guest_history_is_quiet_and_zero_comments_is_a_valid_condition(self):
        self.post.update(is_guest=True, comment_count=0)
        history = Rule("기록 없음", (Condition("history", "example", True),))
        count = Rule("댓글 없음", (Condition("comments_equal", "0"), Condition("guest")))
        emitted = Mock()
        runner = RuleRunner("test", Profile((history,)), None, None, None, emitted, Event())
        runner.evaluate_post(Scan(10, self.post))
        emitted.assert_not_called()
        runner.profile = Profile((count,))
        runner.evaluate_post(Scan(10, self.post))
        self.assertEqual(emitted.call_args.kwargs["rule"], "댓글 없음")

    def test_list_counts_do_not_change_public_json(self):
        html = ('<table class="gall_list"><tr><td class="gall_tit">'
                '<a href="/mgallery/board/view/?id=test&no=10">글</a>'
                '<a class="reply_numbox"><span class="reply_num">[1,024]</span></a></td></tr>'
                '<tr><td class="gall_tit"><a href="/mgallery/board/view/?id=test&no=11">글</a>'
                '</td></tr></table>')
        first, second = parse_entries(html, "test", 1)
        self.assertEqual((first.comment_count, second.comment_count), (1024, 0))
        self.assertNotIn("comment_count", first.to_dict())

    def test_preview_does_not_apply_and_interactive_approval_requires_explicit_decision(self):
        rule = Rule("승인 규칙", (Condition("title", "abc"),), (Action("delete"),), mode="approval")
        for manager in (None, Mock()):
            if manager is not None:
                manager.log.previous.return_value = False
            decisions = SimpleQueue()
            runner = RuleRunner("test", Profile((rule,)), None, None, manager, Mock(), Event(), decisions)
            runner.apply = Mock()
            runner.evaluate_post(Scan(10, self.post))
            runner.apply.assert_not_called()
            decisions.put(("10:post", True))
            runner.poll_decisions()
            self.assertEqual(runner.apply.call_count, int(manager is not None))

    def test_profile_round_trip_and_conflicting_actions(self):
        with TemporaryDirectory() as directory, patch.object(ai_rules, "default_db_path",
                                                             return_value=Path(directory) / "review.sqlite3"):
            profile = replace(ai_rules.DEFAULT, comment_pages=8, comments=True)
            ai_rules.save("test", profile)
            self.assertEqual(ai_rules.load("test"), profile)
            self.assertEqual(ai_rules.load("other"), ai_rules.DEFAULT)
        with self.assertRaises(DCInsideError):
            ai_rules.validate(Profile((Rule("충돌", (Condition("title", "abc"),),
                                            (Action("delete"), Action("flair", "질문"))),)))

    def test_dashboard_opens_rule_editor(self):
        async def check():
            with (
                patch("dcinside_cli.ai_admin_tui.load", return_value=ai_rules.DEFAULT),
                patch("dcinside_cli.ai_admin_tui.run", return_value=0),
                patch("dcinside_cli.ai_admin_tui.history_rows", return_value=[]),
            ):
                args = Namespace(gallery=None, gallery_option=None, apply=False)
                app = AIAdminApp(args)
                async with app.run_test(size=(100, 34)) as pilot:
                    app.query_one("TabbedContent").active = "rules"
                    await pilot.pause()
                    await pilot.click("#add-rule")
                    self.assertIsInstance(app.screen, RuleEditor)
                    await pilot.press("escape")
                    self.assertNotIsInstance(app.screen, RuleEditor)

        asyncio.run(check())


class WatchTrafficTests(TestCase):
    def test_comment_start_waits_for_interval_and_healthy_listing(self):
        profile = Profile((Rule("댓글 검사", (Condition("content", "test"),), scope="comment"),),
                          comments=True, comment_interval=600)
        args = make_parser().parse_args(["ai-admin", "--silent", "--plain"])
        clock = [10.0]
        with (patch("dcinside_cli.ai_automation.time.monotonic", side_effect=lambda: clock[0]),
              patch("dcinside_cli.ai_automation.ThreadPoolExecutor") as executor,
              patch("dcinside_cli.ai_automation.watch_new_posts") as watch):
            lane = executor.return_value.__enter__.return_value

            def exercise(_client, _gallery, _interval, _enqueue, tick, _emit, _stop, *, on_listing):
                tick()
                on_listing(True)
                clock[0] = 609
                tick()
                on_listing(False)
                clock[0] = 610
                tick()
                lane.submit.assert_not_called()
                on_listing(True)
                tick()
                lane.submit.assert_called_once()

            watch.side_effect = exercise
            self.assertEqual(run(args, profile=profile), 0)

    def test_blank_list_has_no_immediate_retry_and_cools_other_reader(self):
        clock = [10.0]
        stopping = Mock()
        stopping.is_set.return_value = False

        def advance(seconds):
            clock[0] += seconds

        stopping.wait.side_effect = advance
        url = "https://gall.dcinside.com/mgallery/board/lists/?id=test&page=1"
        empty, healthy = requests.Response(), requests.Response()
        for response in (empty, healthy):
            response.status_code, response.url = 200, url
        empty._content, healthy._content = b"", b"ok"
        first = Mock()
        first.request.return_value = empty
        second = Mock()
        second.request.side_effect = lambda *args, **kwargs: (self.assertEqual(clock[0], 70.0) or healthy)
        gate = BoardReadGate(stopping)
        with patch("dcinside_cli.client.time.monotonic", side_effect=lambda: clock[0]):
            with self.assertRaises(EmptyPageError):
                Client(first, read_gate=gate).entries("test")
            first.request.assert_called_once()
            self.assertEqual(Client(second, read_gate=gate)._request("GET", url).content, b"ok")
