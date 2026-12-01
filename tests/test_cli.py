from __future__ import annotations

from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import requests

from dcinside_cli.cli import main, safe_text
from dcinside_cli.client import Client
from dcinside_cli.errors import DCInsideError
from dcinside_cli.parsing import Entry, parse_entries, parse_post

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


class Response:
    def __init__(self, text="", *, payload=None, url=None, status=200):
        self.text, self.payload, self.url, self.status_code = text, payload, url, status
        self.encoding = None

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(response=self)

    def json(self):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class Session:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []
        self.headers = {}

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if not self.responses:
            raise AssertionError("Unexpected extra network request")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        if response.url is None:
            response.url = requests.Request(method, url, params=kwargs.get("params")).prepare().url
        return response


class ParsingTests(unittest.TestCase):
    def test_list_extracts_public_ids_and_ignores_ads(self):
        rows = parse_entries(fixture("list.html"), "programming", 1)
        self.assertEqual([r.post_id for r in rows], [900, 103, 102, 101])
        self.assertEqual(rows[1].title, "Python 이야기")
        self.assertEqual(rows[1].user_id, "abc123")
        self.assertIsNone(rows[2].user_id)  # Even though its displayed nickname equals abc123.
        self.assertEqual(set(rows[1].to_dict()), {"page", "post_id", "title", "user_id", "subject", "author"})

    def test_subject_comes_from_dedicated_cells_and_preserves_site_order(self):
        rows = parse_entries(fixture("list.html"), "programming", 1)
        self.assertEqual([r.subject for r in rows], ["공지", "일반", "정보", None])
        self.assertEqual(rows[0].post_id, 900)
        self.assertEqual(rows[1].title, "Python 이야기")
        html = fixture("list.html").replace('class="gall_subject">일반', 'class="gall_subject"> [ ] ')
        self.assertIsNone(parse_entries(html, "programming", 1)[1].subject)

    def test_title_brackets_are_not_guessed_as_subject(self):
        html = '<span class="title_subject">[직접 쓴 제목] 이야기</span><div class="write_div">내용</div>'
        post = parse_post(html, "programming", 103)
        self.assertIsNone(post["subject"])
        self.assertEqual(post["title"], "[직접 쓴 제목] 이야기")

    def test_list_subject_ignores_hidden_full_name_and_uses_short_label(self):
        html=fixture('list.html').replace('class="gall_subject">일반',
            'class="gall_subject"><span class="subject_short">일반</span><span class="subject_full">일반 게시판</span>')
        self.assertEqual(parse_entries(html,'programming',1)[1].subject,'일반')
        html=fixture('list.html').replace('class="gall_subject">일반',
            'class="gall_subject">일반<span style="display:none">일반 게시판</span>')
        self.assertEqual(parse_entries(html,'programming',1)[1].subject,'일반')

    def test_valid_empty_list(self):
        html = '<table class="gall_list"><tbody><tr><td>등록된 글이 없습니다</td></tr></tbody></table>'
        self.assertEqual(parse_entries(html, "programming", 1), [])

    def test_changed_or_blocked_page_is_not_an_empty_success(self):
        for html in ("<p>접근 제한</p>", '<table class="gall_list"><tbody><td class="gall_tit"><a href="/new">글</a></td></tbody></table>'):
            with self.subTest(html=html), self.assertRaises(DCInsideError):
                parse_entries(html, "programming", 1)

    def test_post_reads_current_html_selectors_and_ignores_old_content_selector(self):
        post = parse_post(fixture("post.html"), "programming", 103)
        self.assertEqual(post["user_id"], "abc123")
        self.assertEqual(post["views"], 1234)
        self.assertEqual(post["comment_count"], 2)
        self.assertEqual(post["content"], "첫 줄\n둘째 줄\n본문")
        self.assertEqual(post["member_upvotes"], 3)
        self.assertEqual(post["subject"], "일반")
        self.assertEqual(post["title"], "예시 게시글")

    def test_missing_post_and_unavailable_optional_counters(self):
        with self.assertRaises(DCInsideError):
            parse_post("<p>삭제된 글</p>", "programming", 103)
        post = parse_post('<span class="title_subject">사진 글</span><div class="write_div"><img src="image.jpg"></div>', "programming", 103)
        self.assertEqual(post["content"], "")
        self.assertIsNone(post["views"])
        self.assertIsNone(post["user_id"])
        self.assertIsNone(post["subject"])


class ClientTests(unittest.TestCase):
    def test_pages_deduplicate_notices_and_keep_page_number(self):
        session = Session(Response(fixture("list.html")), Response(fixture("list2.html")))
        entries = Client(session).entries("programming", 1, 2)
        self.assertEqual([e.post_id for e in entries], [900, 103, 102, 101, 100, 99])
        self.assertEqual(entries[-1].page, 2)
        self.assertEqual([call[2]["params"]["page"] for call in session.calls], [1, 2])
        self.assertTrue(all(call[2]["timeout"] == 20 for call in session.calls))

    def test_title_and_user_id_search_are_case_insensitive_substrings(self):
        def client():
            return Client(Session(Response(fixture("list.html")), Response(fixture("list2.html"))))
        self.assertEqual([e.post_id for e in client().search("programming", title="pYtHoN", end_page=2)], [103, 102, 100])
        self.assertEqual([e.post_id for e in client().search("programming", user_id="abc123", end_page=2)], [103, 100])
        self.assertEqual([e.post_id for e in client().search("programming", user_id="BC1", end_page=2)], [103, 100])
        self.assertEqual(client().search("programming", title="없는 제목", end_page=2), [])

    def test_minor_redirect_restores_requested_page(self):
        html = fixture("list.html").replace("programming", "aoegame").replace("/board/view/", "/mgallery/board/view/")
        session = Session(
            Response(html, url="https://gall.dcinside.com/mgallery/board/lists/?id=aoegame"), Response(html)
        )
        entries = Client(session).entries("aoegame", 2, 2)
        self.assertEqual(entries[0].page, 2)
        self.assertIn("/mgallery/board/lists/", session.calls[1][1])
        self.assertEqual(session.calls[1][2]["params"]["page"], 2)

    def test_network_errors_and_http_failure(self):
        for error in (requests.Timeout(), requests.ConnectionError(), Response(status=403)):
            with self.subTest(error=error), self.assertRaises(DCInsideError):
                Client(Session(error)).entries("programming")

    def test_input_validation_prevents_network_request(self):
        client = Client(Session())
        for gallery in ("https://example.com", "../foo", "x&id=y", ""):
            with self.subTest(gallery=gallery), self.assertRaises(DCInsideError):
                client.entries(gallery)
        with self.assertRaises(DCInsideError):
            client.entries("programming", 2, 1)
        with self.assertRaises(DCInsideError):
            client.post("programming", 0)
        with self.assertRaises(DCInsideError):
            client.search("programming", title="", user_id=None)

    def test_current_comments_are_parsed_locally_and_follow_pages(self):
        session = Session(
            Response(fixture("post.html")),
            Response(payload=json.loads(fixture("comments1.json"))),
            Response(payload=json.loads(fixture("comments2.json"))),
        )
        comments = Client(session).comments("programming", 103)
        self.assertEqual(len(comments), 3)
        self.assertEqual(comments[0]["text"], comments[1]["text"])  # Identical text on distinct IDs is retained.
        self.assertNotEqual(comments[0]["comment_id"], comments[1]["comment_id"])
        self.assertEqual(comments[-1]["text"], "안녕 & 반가워요\n디시콘")
        self.assertEqual([call[0] for call in session.calls], ["GET", "POST", "POST"])
        self.assertEqual(session.calls[1][1], "https://gall.dcinside.com/board/comment/")
        self.assertEqual(session.calls[2][2]["data"]["comment_page"], 2)

    def test_zero_comments_needs_no_ajax(self):
        html = fixture("post.html").replace('댓글 <a>2</a>', '댓글 <a>0</a>')
        session = Session(Response(html))
        self.assertEqual(Client(session).comments("programming", 103), [])
        self.assertEqual(len(session.calls), 1)

    def test_old_mobile_comments_are_parsed_locally(self):
        html = fixture("post.html").replace('</html>', '<span class="point-red">2</span><li class="comment"><a class="nick">A</a><p class="txt">하나</p></li><li class="comment"><a class="nick">B</a><p class="txt">둘</p></li></html>')
        comments = Client(Session(Response(html))).comments("programming", 103)
        self.assertEqual([{key:c[key] for key in ("author","text")} for c in comments], [
            {"author": "A", "text": "하나"}, {"author": "B", "text": "둘"},
        ])

    def test_bad_comment_payload_and_repeating_pages_fail(self):
        cases = [
            [Response(payload=ValueError("bad JSON"))],
            [Response(payload={"total_cnt": 2})],
            [Response(payload={"total_cnt": 2, "comments": [{"name": None, "memo": "x"}]})],
            [Response(payload=json.loads(fixture("comments1.json"))), Response(payload=json.loads(fixture("comments1.json")))],
        ]
        for replies in cases:
            with self.subTest(replies=replies), self.assertRaises(DCInsideError):
                Client(Session(Response(fixture("post.html")), *replies)).comments("programming", 103)


class CLITests(unittest.TestCase):
    def invoke(self, args, *, entries=None, post=None, comments=None, error=None):
        out, err = StringIO(), StringIO()
        with patch("dcinside_cli.cli.Client") as factory, redirect_stdout(out), redirect_stderr(err):
            client = factory.return_value.__enter__.return_value
            client.entries.return_value = entries or []
            client.search.return_value = entries or []
            client.post.return_value = post
            client.comments.return_value = comments or []
            if error:
                client.entries.side_effect = error
            code = main(args)
        return code, out.getvalue(), err.getvalue()

    def test_json_is_clean_and_preserves_null(self):
        code, out, err = self.invoke(["list", "programming", "--json"], entries=[Entry(1, 3, "한글", None)])
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertEqual(json.loads(out), [{"page": 1, "post_id": 3, "title": "한글", "user_id": None, "subject": None, "author": None}])

    def test_subject_in_list_search_and_post_output(self):
        entries = [Entry(1, 3, "제목", "abc123", subject="정보")]
        for args in (["list", "programming"], ["search", "programming", "--title", "제목"]):
            with self.subTest(args=args):
                text = self.invoke(args, entries=entries)[1]
                self.assertIn("말머리", text)
                self.assertIn("정보", text)
                self.assertEqual(json.loads(self.invoke([*args, "--json"], entries=entries)[1])[0]["subject"], "정보")
        post = parse_post(fixture("post.html"), "programming", 103)
        self.assertIn("말머리: 일반", self.invoke(["post", "programming", "103"], post=post)[1])
        self.assertEqual(json.loads(self.invoke(["post", "programming", "103", "--json"], post=post)[1])["subject"], "일반")

    def test_text_output_post_comments_and_empty_search(self):
        self.assertIn("글번호", self.invoke(["list", "programming"], entries=[Entry(1, 3, "제목", "abc123")])[1])
        post = parse_post(fixture("post.html"), "programming", 103)
        self.assertIn("첫 줄", self.invoke(["post", "programming", "103"], post=post)[1])
        self.assertIn("[1] 작성자", self.invoke(["comments", "programming", "103"], comments=[{"author":"작성자", "text":"본문"}])[1])
        self.assertIn("댓글이 없습니다", self.invoke(["comments", "programming", "103"])[1])
        self.assertEqual(json.loads(self.invoke(["search", "programming", "--title", "없는 글", "--json"])[1]), [])

    def test_error_only_on_stderr(self):
        code, out, err = self.invoke(["list", "programming", "--json"], error=DCInsideError("실패"))
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("실패", err)

    def test_newest_sort_moves_old_notice_and_keeps_source_page(self):
        entries = [
            Entry(2, 1, "오래된 공지글", "staff", subject="공지"),
            Entry(2, 20, "최신 글", None, subject="일반"),
            Entry(3, 10, "이전 글", None, subject="일반"),
        ]
        for args in (["list", "programming"], ["search", "programming", "--title", "글"]):
            with self.subTest(args=args):
                site = json.loads(self.invoke([*args, "--json"], entries=entries)[1])
                explicit_site = json.loads(self.invoke([*args, "--sort", "site", "--json"], entries=entries)[1])
                newest = json.loads(self.invoke([*args, "--sort", "newest", "--json"], entries=entries)[1])
                self.assertEqual([r["post_id"] for r in site], [1, 20, 10])
                self.assertEqual(site, explicit_site)
                self.assertEqual([r["post_id"] for r in newest], [20, 10, 1])
                self.assertEqual([r["page"] for r in newest], [2, 3, 2])
                self.assertEqual(newest[-1]["subject"], "공지")

    def test_page_aliases_are_passed_to_list_and_search(self):
        cases = [
            (["list", "programming", "--start", "2", "--end", "4"], "entries"),
            (["search", "programming", "--title", "제목", "--start", "2", "--end", "4"], "search"),
            (["list", "programming", "--start-page", "2", "--end", "4"], "entries"),
        ]
        for args, method in cases:
            with self.subTest(args=args), patch("dcinside_cli.cli.Client") as factory, redirect_stdout(StringIO()):
                client = factory.return_value.__enter__.return_value
                getattr(client, method).return_value = []
                self.assertEqual(main(args), 0)
                if method == "entries":
                    client.entries.assert_called_once_with("programming", 2, 4)
                else:
                    client.search.assert_called_once_with("programming", title="제목", user_id=None, title_content=None, nickname=None, comment=None, start_page=2, end_page=4)

    def test_help_and_invalid_arguments_do_not_contact_site(self):
        for args, expected in [(["--help"], 0), (["list", "--help"], 0), (["post", "programming", "0"], 2),
                               (["search", "programming"], 2), (["search", "programming", "--title", "a", "--user-id", "b"], 2),
                               (["list", "programming", "--start-page", "2"], 2),
                               (["list", "programming", "--start", "3", "--end", "2"], 2),
                               (["list", "programming", "--sort", "invalid"], 2)]:
            with self.subTest(args=args), patch("dcinside_cli.cli.Client") as factory, redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit) as exc:
                    main(args)
                self.assertEqual(exc.exception.code, expected)
                factory.assert_not_called()

    def test_terminal_controls_are_removed(self):
        self.assertNotIn("\x1b", safe_text("\x1b[31m제목\x00"))


if __name__ == "__main__":
    unittest.main()

