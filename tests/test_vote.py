from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from requests.cookies import RequestsCookieJar

from dcinside_cli.errors import DCInsideError
from dcinside_cli.vote import read_vote_form, run


URL = "https://gall.dcinside.com/mgallery/board/view/?id=sample&no=12"
HTML = """
<form id="_view_form_">
 <input id="id" type="hidden" name="gallery_id" value="sample">
 <input type="hidden" name="_GALLTYPE_" value="M">
 <input type="hidden" name="e_s_n_o" value="fixture">
</form>
<button class="btn_recom_up" data-no="12"></button>
<button class="btn_recom_down" data-no="12"></button>
<input id="recommend_code_use_yn_12" value="Y" data-use-type="non_recommend">
<img id="kcaptcha_recommend_12" data-type="recommend">
"""


class VoteTests(unittest.TestCase):
    def test_code_requirement_depends_on_direction(self):
        self.assertIsNone(read_vote_form(HTML, "sample", 12, "U")[2])
        self.assertEqual(read_vote_form(HTML, "sample", 12, "D")[2], "recommend")

    def test_post_identity_and_member_gate(self):
        with self.assertRaises(DCInsideError):
            read_vote_form(HTML, "different", 12, "U")
        with self.assertRaisesRegex(DCInsideError, "로그인"):
            read_vote_form(HTML + '<input id="entrust_vote" value="1">', "sample", 12, "U")

    def test_preview_captcha_and_submit_use_same_client_without_retry(self):
        client = Mock()
        client._page.return_value = SimpleNamespace(text=HTML, url=URL)
        client.session.cookies = RequestsCookieJar()
        client.session.cookies.set("ci_c", "fixture-csrf", domain=".dcinside.com", path="/")
        client._request.side_effect = [
            SimpleNamespace(status_code=200, content=b"image"),
            SimpleNamespace(status_code=200, headers={}, text="false||잘못된 코드입니다."),
        ]
        args = SimpleNamespace(gallery="sample", post_id=12, direction="D", check=True, silent=False)
        with (patch("dcinside_cli.vote.Client") as factory, patch("dcinside_cli.vote.Console"),
              patch("dcinside_cli.vote.sys.stdin.isatty", return_value=True),
              patch("dcinside_cli.vote.show_captcha", return_value=None) as render, patch("builtins.input", side_effect=["y", "abcd"])):
            factory.return_value.__enter__.return_value = client
            self.assertEqual(run(args), 0)
            client._request.assert_not_called()
            args.check = False
            with self.assertRaisesRegex(DCInsideError, "잘못된 코드"):
                run(args)
        render.assert_called_once()
        get, post = client._request.call_args_list
        self.assertEqual((get.args[0], post.args[0]), ("GET", "POST"))
        self.assertIn(("code_recommend", "abcd"), post.kwargs["data"])
        self.assertFalse(post.kwargs["allow_redirects"])

    def test_window_keeps_source_resolution_and_cancel(self):
        from io import BytesIO
        from PIL import Image
        from dcinside_cli.vote import show_captcha
        buffer = BytesIO()
        Image.new("RGB", (183, 42), "white").save(buffer, "PNG")
        with patch("dcinside_cli.vote.sys.platform", "win32"), patch("dcinside_cli.vote._manual_dialog", return_value="") as dialog:
            self.assertEqual(show_captcha(Mock(), buffer.getvalue()), "")
            self.assertEqual(dialog.call_args.args[0].size, (183, 42))

    def test_window_cancel_never_posts(self):
        client = Mock()
        client._page.return_value = SimpleNamespace(text=HTML, url=URL)
        client.session.cookies = RequestsCookieJar()
        client.session.cookies.set("ci_c", "fixture", domain=".dcinside.com", path="/")
        client._request.return_value = SimpleNamespace(status_code=200, content=b"image")
        args = SimpleNamespace(gallery="sample", post_id=12, direction="D", check=False, silent=False)
        with (patch("dcinside_cli.vote.Client") as factory, patch("dcinside_cli.vote.Console"),
              patch("dcinside_cli.vote.sys.stdin.isatty", return_value=True),
              patch("dcinside_cli.vote.show_captcha", return_value=""), patch("builtins.input", side_effect=["y"])):
            factory.return_value.__enter__.return_value = client
            self.assertEqual(run(args), 0)
        self.assertEqual([c.args[0] for c in client._request.call_args_list], ["GET"])
