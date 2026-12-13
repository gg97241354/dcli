from __future__ import annotations

import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from unittest.mock import Mock, patch

import requests

from dcinside_cli.cli import SearchProgress, main, make_parser
from dcinside_cli.errors import DCInsideError, EmptyPageError
from dcinside_cli.moderation import (
    BLOCK_LIST, DIRECT_BLOCK, LOGIN_URL, _bump_control, _cached_login, _request,
    authenticate_account, block_account, bump_post,
)
from dcinside_cli.moderation_login import Credentials, SavedLogin
from dcinside_cli.parsing import soup_of


class Response:
    def __init__(self, status=200, *, text="", url="https://gall.dcinside.com/"):
        self.status_code = status
        self.headers = {}
        self.encoding = None
        self.text = text
        self.url = url

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(response=self)


class Session:
    def __init__(self, result):
        self.result = result

    def request(self, *args, **kwargs):
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class ModerationRequestTests(unittest.TestCase):
    def test_account_login_saves_only_after_official_login_marker(self):
        cache = Mock()
        credentials = Credentials("manager", "mock")
        logged_out = Response(text='<a href="https://sign.dcinside.com/login">로그인</a>')
        logged_in = Response(text='<a href="//sign.dcinside.com/logout">로그아웃</a>')
        with (patch("dcinside_cli.moderation._cached_login", return_value=(cache, None)) as cached,
              patch("dcinside_cli.moderation.login_session", return_value=(credentials, logged_out)),
              patch("dcinside_cli.moderation._request", side_effect=[logged_out, logged_in]) as request):
            with self.assertRaisesRegex(DCInsideError, "로그인 성공"):
                authenticate_account(storage="permanent", fresh=True)
            cache.save.assert_not_called()
            authenticate_account(storage="permanent", fresh=True)
        cached.assert_called_with("permanent", fresh=True, silent=False)
        self.assertTrue(all(call.args[1:] == ("GET", "https://gall.dcinside.com/") for call in request.call_args_list))
        cache.save.assert_called_once_with(credentials, storage="permanent")

    def test_moderation_login_cli_takes_no_gallery(self):
        with patch("dcinside_cli.cli.authenticate_account") as auth, redirect_stdout(StringIO()) as output:
            self.assertEqual(main(["moderation", "login", "--remember", "--fresh-login"]), 0)
        auth.assert_called_once_with(storage="temporary", fresh=True, silent=False)
        self.assertIn("로컬 암호화 저장", output.getvalue())

    def test_empty_management_read_is_retried_but_submission_is_not(self):
        session = Session(Response())
        with patch.object(session, "request", wraps=session.request) as request:
            with self.assertRaises(EmptyPageError):
                _request(session, "GET", BLOCK_LIST, params={"id": "gallery"})
            self.assertEqual(request.call_count, 2)
            request.reset_mock()
            _request(session, "POST", DIRECT_BLOCK, direct_block=True)
            request.assert_called_once()

    def test_silent_flag_at_any_cli_level_and_no_interactive_ui(self):
        for args in (
            ["--silent", "moderation", "bump", "gallery", "123"],
            ["moderation", "--silent", "bump", "gallery", "123"],
            ["moderation", "bump", "gallery", "123", "--silent"],
        ):
            self.assertTrue(make_parser().parse_args(args).silent)
        with redirect_stderr(StringIO()), patch("dcinside_cli.tui.run_ui") as ui:
            self.assertEqual(main(["--silent"]), 2)
            self.assertEqual(main(["ui", "--silent"]), 2)
        ui.assert_not_called()

    def test_silent_progress_does_not_write_to_a_terminal(self):
        with redirect_stderr(StringIO()) as output, patch("sys.stderr.isatty", return_value=True):
            progress = SearchProgress(silent=True)
            progress("상태")
            progress.finish()
        self.assertEqual(output.getvalue(), "")

    def test_silent_requires_saved_login_without_reading_stdin(self):
        with patch("sys.stdin.isatty", side_effect=AssertionError), patch(
            "dcinside_cli.moderation.ModerationLoginCache",
        ) as cache:
            cache.return_value.load.return_value = None
            with self.assertRaisesRegex(DCInsideError, "저장 계정"):
                _cached_login("temporary", silent=True)
            with self.assertRaisesRegex(DCInsideError, "--fresh-login"):
                _cached_login("temporary", fresh=True, silent=True)
            saved = SavedLogin(Credentials("manager", "mock"), "temporary")
            cache.return_value.load.return_value = saved
            self.assertEqual(_cached_login("temporary", silent=True), (cache.return_value, saved))

    def test_silent_block_and_bump_skip_confirmation_and_keep_post_paths(self):
        calls, request = self._missing_menu_pages()
        saved = SavedLogin(Credentials("manager", "mock"), "temporary")
        with patch("dcinside_cli.moderation._cached_login", return_value=(None, saved)) as cache, patch(
            "dcinside_cli.moderation._login", return_value=saved.credentials,
        ) as login, patch("dcinside_cli.moderation._request", side_effect=request), patch(
            "dcinside_cli.moderation._gallery_csrf", return_value="test-token",
        ), patch("dcinside_cli.moderation._check_block_permission", return_value="test-token"), patch(
            "dcinside_cli.moderation._submit_bump", return_value=0,
        ) as bump, patch("dcinside_cli.moderation._submit_block") as block, patch(
            "builtins.input", side_effect=AssertionError,
        ), redirect_stderr(StringIO()), redirect_stdout(StringIO()):
            self.assertEqual(block_account("lobotomycorporation", "account", "1h", "도배", silent=True), 0)
            self.assertEqual(bump_post("lobotomycorporation", 1234567, silent=True), 0)
        self.assertTrue(all(call.kwargs["silent"] for call in cache.call_args_list))
        self.assertTrue(all(call.args[1] == saved.credentials for call in login.call_args_list))
        bump.assert_called_once()
        block.assert_called_once()

    def test_bump_button_parsing_accepts_styled_clickable_elements(self):
        page = soup_of(
            '<div role="button" onclick="update_bump(1234567)"> '
            '<span>끌올</span> </div>'
        )
        self.assertTrue(_bump_control(page, 1234567))

    def test_bump_button_parsing_rejects_other_ids_and_hidden_controls(self):
        wrong_post = soup_of('<button onclick="update_bump(99)">끌올</button>')
        hidden = soup_of(
            '<div style="display:none"><button onclick="update_bump(1234567)">끌올</button></div>'
        )
        self.assertFalse(_bump_control(wrong_post, 1234567))
        self.assertFalse(_bump_control(hidden, 1234567))

    def test_connection_failure_names_request_stage_without_echoing_url(self):
        with self.assertRaises(DCInsideError) as caught:
            _request(
                Session(requests.ConnectionError("private URL details")),
                "GET",
                LOGIN_URL,
                context="로그인 페이지 조회",
            )
        self.assertIn("로그인 페이지 조회", str(caught.exception))
        self.assertIn("연결하지 못했습니다", str(caught.exception))
        self.assertNotIn("private URL details", str(caught.exception))

    def test_timeout_tls_and_proxy_errors_are_actionable(self):
        cases = (
            (requests.Timeout(), "요청 시간이 초과"),
            (requests.exceptions.SSLError(), "TLS 보안 연결"),
            (requests.exceptions.ProxyError(), "프록시 서버"),
        )
        for error, expected in cases:
            with self.subTest(error=type(error).__name__), self.assertRaises(DCInsideError) as caught:
                _request(Session(error), "GET", LOGIN_URL, context="로그인 정보 제출")
            self.assertIn("로그인 정보 제출", str(caught.exception))
            self.assertIn(expected, str(caught.exception))

    def test_http_error_includes_status_and_stage(self):
        with self.assertRaises(DCInsideError) as caught:
            _request(Session(Response(403)), "GET", LOGIN_URL, context="갤러리 관리 권한 조회")
        self.assertIn("HTTP 403", str(caught.exception))
        self.assertIn("갤러리 관리 권한 조회", str(caught.exception))

    def test_check_reports_menu_hint_and_unverified_permission_without_submitting(self):
        calls, request = self._missing_menu_pages()
        output = StringIO()
        with patch("dcinside_cli.moderation._cached_login", return_value=(None, None)), patch(
            "dcinside_cli.moderation._login", return_value=Credentials("manager", "test-only")
        ), patch("dcinside_cli.moderation._request", side_effect=request), patch(
            "dcinside_cli.moderation._gallery_csrf", return_value="test-token"
        ), redirect_stdout(output):
            result = bump_post("lobotomycorporation", 1234567, check=True, fresh_login=True)
        self.assertEqual(result, 0)
        self.assertIn("메뉴 처리기 흔적 없음", output.getvalue())
        self.assertIn("서버 권한 미확인", output.getvalue())
        self.assertEqual([method for method, _ in calls], ["GET"])

    def test_normal_bump_can_rely_on_server_check_after_explicit_prompt(self):
        calls, request = self._missing_menu_pages()
        warning = StringIO()
        with patch("dcinside_cli.moderation._cached_login", return_value=(None, None)), patch(
            "dcinside_cli.moderation._login", return_value=Credentials("manager", "test-only")
        ), patch("dcinside_cli.moderation._request", side_effect=request), patch(
            "dcinside_cli.moderation._gallery_csrf", return_value="test-token"
        ), patch("builtins.input", return_value="취소"), redirect_stderr(warning):
            result = bump_post("lobotomycorporation", 1234567, fresh_login=True)
        self.assertEqual(result, 1)
        self.assertIn("서버가 인증, 권한, 글 상태를 판정합니다", warning.getvalue())
        self.assertEqual([method for method, _ in calls], ["GET"])

    @staticmethod
    def _missing_menu_pages():
        calls = []
        post = Response(
            text=(
                "<script>var _GALLERY_TYPE_='M';</script>"
                '<a href="https://sign.dcinside.com/logout">로그아웃</a>'
                '<span class="title_subject">대상 글</span>'
            ),
            url="https://gall.dcinside.com/mgallery/board/view/?id=lobotomycorporation&no=1234567",
        )
        listing = Response(
            text="<script>var _GALLERY_TYPE_='M';</script>",
            url="https://gall.dcinside.com/mgallery/board/lists/?id=lobotomycorporation",
        )
        management = Response(
            text="<script>var _GALLERY_TYPE_='M';</script>",
            url=f"{BLOCK_LIST}?id=lobotomycorporation",
        )

        def request(_session, method, url, **_kwargs):
            calls.append((method, url))
            if url == BLOCK_LIST:
                return management
            return post if "/board/view/" in url else listing

        return calls, request


if __name__ == "__main__":
    unittest.main()
