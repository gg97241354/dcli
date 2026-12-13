from __future__ import annotations

from contextlib import redirect_stdout, redirect_stderr
from datetime import datetime
from io import StringIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import requests

from dcinside_cli.call_report import CallSettings, collect_report
from dcinside_cli.call_reasons import CallReasonClassifier, GALLERY_ACTIVITY, OTHER_GALLERY, PROJECT_NIKE
from dcinside_cli.cli import main, safe_text
from dcinside_cli.client import Client
from dcinside_cli.errors import DCInsideError, EmptyPageError
from dcinside_cli.parsing import Entry, parse_entries, parse_post
from dcinside_cli.public_blocks import (
    BlockAssessment, BlockPeriod, KOREA, PublicBlock, _parse_page, _public_block_period, possible_blocks, ranked_blocks,
)

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


class CallReportTests(unittest.TestCase):
    def test_call_block_submits_selected_latest_post_and_excludes_active_blocks(self):
        def collect(*_args, batch_candidates, **_kwargs):
            batch_candidates.update(demo=202, other=203)
            return "", 2, 100, None

        with patch("dcinside_cli.call_report.load_settings", return_value=CallSettings()), patch(
            "dcinside_cli.call_report.collect_report", side_effect=collect,
        ), patch("builtins.input", side_effect=["100", "demo demo"]), patch(
            "dcinside_cli.cli.block_accounts", return_value=0,
        ) as submit, redirect_stdout(StringIO()):
            self.assertEqual(main(["call", "--block", "--duration", "7d", "--reason", "도배"]), 0)
        submit.assert_called_once_with("lobotomycorporation", ("demo",), "7d", "도배",
                                       exclude_blocked=True, post_ids={"demo": 202})

    def test_one_block_per_exact_id_using_latest_post_in_each_gallery(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "review.sqlite3"
            db = sqlite3.connect(path)
            try:
                db.execute("CREATE TABLE records (gallery TEXT, post_id INTEGER, user_id TEXT)")
                db.executemany("INSERT INTO records VALUES (?, ?, ?)", [
                    ("projectnike", 50, "demo"), ("projectnike", 61, "demo"), ("projectnike", 90, "other"),
                    ("different", 99, "demo"),
                ])
                db.commit()
            finally:
                db.close()
            with patch("dcinside_cli.call_report.Client") as client:
                current = client.return_value.__enter__.return_value
                current._routes = {}
                current.review_entries.return_value = [
                    Entry(1, 200, "old", "demo"), Entry(1, 202, "latest", "demo"),
                    Entry(1, 204, "anonymous", None), Entry(1, 205, "not a match", "Other"),
                    Entry(1, 203, "second author", "other"),
                ]
                with patch("dcinside_cli.call_report.ranked_blocks", return_value={
                    "other": BlockAssessment(3, "승니갤 이용-오인사격시 호출벨", PROJECT_NIKE, BlockPeriod("31일", False)),
                }):
                    text, matches, scanned, flagged = collect_report(CallSettings(), 1000, db_path=path, progress=lambda _: None)
                current.review_entries.assert_called_once_with("lobotomycorporation", limit=1000, include_nickname_kind=True)
            self.assertEqual((matches, scanned, flagged), (2, 5, 1))
            self.assertEqual(text.splitlines(), [
                "demo",
                "https://gall.dcinside.com/mgallery/board/view/?id=lobotomycorporation&no=202",
                "https://gall.dcinside.com/board/view/?id=projectnike&no=61",
                "",
                "other",
                "https://gall.dcinside.com/mgallery/board/view/?id=lobotomycorporation&no=203",
                "https://gall.dcinside.com/board/view/?id=projectnike&no=90",
                '(이전 차단 가능성: "승니갤 이용-오인사격시 호출벨" · 보통 신뢰도 · 승니갤 이용 사유 · 31일 차단)',
            ])

    def test_count_prompt_and_selected_text_file(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)
            destination = path / "출력.txt"
            config = path / "call-config.json"
            content = "demo\nhttps://example.invalid/one\nhttps://example.invalid/two\n"
            with patch("dcinside_cli.call_report.config_path", return_value=config), patch(
                "builtins.input", return_value="1500",
            ), patch("dcinside_cli.call_report.collect_report", return_value=(content, 1, 1500, 0)) as collect, patch(
                "dcinside_cli.save_dialog.ask_text_destination", return_value=destination,
            ), redirect_stdout(StringIO()):
                self.assertEqual(main(["호출"]), 0)
            self.assertEqual(collect.call_args.args[1], 1500)
            self.assertEqual(json.loads(config.read_text(encoding="utf-8"))["default_count"], 1000)
            self.assertEqual(destination.read_text(encoding="utf-8"), content)

    def test_silent_fails_before_input_or_config_creation(self):
        with patch("builtins.input", side_effect=AssertionError), patch(
            "dcinside_cli.call_report.load_settings", side_effect=AssertionError,
        ), redirect_stderr(StringIO()):
            self.assertEqual(main(["call", "--silent"]), 1)

    def test_masked_history_rejects_expired_and_ip_rows(self):
        html = """<table class="minor_block_list">
        <thead><tr><th>닉네임(식별 코드/IP)</th><th>기간</th><th>처리일</th></tr></thead>
        <tbody><tr><td>닉** (ab**) + IP</td><td>31일</td><td>2026.12.04</td></tr>
        <tr><td>ㅇ** (12.12**)</td><td>31일</td><td>2026.12.04</td></tr>
        <tr><td>초** (xz**)</td><td>1시간</td><td>2026.12.01</td></tr></tbody></table>
        <div class="bottom_paging_box"><em>1</em>
        <a href="javascript:get_manage_report('block','',123)">끝</a></div>"""
        now = datetime(2026, 12, 5, tzinfo=KOREA)
        self.assertEqual(_parse_page(html, 1, now), ([PublicBlock("ab", "닉**", "", BlockPeriod("31일", False))], 123))
        separate = html.replace(
            '<tr><td>ㅇ** (12.12**)</td><td>31일</td><td>2026.12.04</td></tr>',
            '<tr><td>다** (cd**)</td><td>31일</td><td>2026.12.04</td></tr>',
        )
        self.assertEqual(_parse_page(separate, 1, now), ([PublicBlock("ab", "닉**", "", BlockPeriod("31일", False)),
                                                        PublicBlock("cd", "다**", "", BlockPeriod("31일", False))], 123))
        with_reason = html.replace("<th>기간", "<th>사유</th><th>기간")
        with_reason = with_reason.replace("<td>31일", "<td>도배</td><td>31일").replace("<td>1시간", "<td>광고</td><td>1시간")
        self.assertEqual(_parse_page(with_reason, 1, now), ([PublicBlock("ab", "닉**", "도배", BlockPeriod("31일", False))], 123))

    def test_block_check_forwards_nickname_and_requires_it_in_silent_mode(self):
        with patch("dcinside_cli.public_blocks.possible_blocks", return_value={"sample"}) as check, redirect_stdout(
            StringIO(),
        ), redirect_stderr(StringIO()):
            self.assertEqual(main(["block-check", "sample", "--nickname", "예시", "--silent"]), 0)
            self.assertEqual(main(["block-check", "sample", "--silent"]), 1)
            check.assert_called_once()
            self.assertEqual(check.call_args.kwargs, {"nickname": "예시"})

    def test_shared_prefix_flags_every_matching_candidate(self):
        candidates = {"ab123", "AB999", "xy123", "xy456", "zz123"}
        with patch("dcinside_cli.public_blocks.Client") as client, patch(
            "dcinside_cli.public_blocks._parse_page", side_effect=[
                ([PublicBlock("xy", "닉**", "도배")], 2),
                ([PublicBlock("ab", "닉**", "광고")], 2),
            ],
        ):
            active = client.return_value.__enter__.return_value
            active._page.return_value.text = '<button class="btn_mngadmin_report" onclick="get_manage_report()"></button>'
            flagged = possible_blocks("target", "/mgallery", candidates, lambda _: None)
        self.assertEqual(flagged, {"ab123", "AB999", "xy123", "xy456"})
        self.assertEqual([c.kwargs["data"]["p"] for c in active._request.call_args_list], [1, 2])

    def test_block_check_requires_same_row_for_code_and_nickname(self):
        rows = [PublicBlock("ab", "첫**", "도배"), PublicBlock("xy", "두**", "광고")]
        with patch("dcinside_cli.public_blocks._block_history", return_value=iter([rows])):
            self.assertEqual(possible_blocks("target", "", ["ab1"], lambda _: None, nickname="두번째"), set())

    def test_report_ranks_account_metadata_and_uses_best_matching_record(self):
        candidates = [
            Entry(1, 1, "fixed", "ab123", author="예시닉", fixed_nickname=True),
            Entry(1, 2, "semi", "cd123", author="예시닉", fixed_nickname=False),
            Entry(1, 3, "common", "ef123", author="ㅇ ㅇ", fixed_nickname=True),
            Entry(1, 4, "common semi", "gh123", author="ㅇㅇ", fixed_nickname=False),
            Entry(1, 5, "missing", "ij123"),
            Entry(1, 6, "mismatch", "kl123", author="다른이름"),
            Entry(1, 7, "longer prefix mismatch", "mn123", author="예시닉"),
        ]
        records = [
            PublicBlock("ab", "예**", "약한 근거"), PublicBlock("ab1", "예시**", "더 강한 근거"),
            PublicBlock("cd", "예시**", "도배"), PublicBlock("ef", "ㅇ**", "광고"),
            PublicBlock("gh", "ㅇㅇ**", "광고"), PublicBlock("ij", "예시**", "연결되지 않는 사유"),
            PublicBlock("kl", "예시**", "닉네임 불일치"), PublicBlock("mn2", "예시**", "코드 불일치"),
        ]
        with patch("dcinside_cli.public_blocks._block_history", return_value=iter([records[:1], records[1:]])):
            matches = ranked_blocks("target", "", candidates, lambda _: None)
        self.assertEqual(matches, {
            "ab123": BlockAssessment(3, "더 강한 근거"), "cd123": BlockAssessment(2, "도배"),
            "ef123": BlockAssessment(1, "광고"), "gh123": BlockAssessment(1, "광고"), "ij123": BlockAssessment(1),
        })

    def test_gallery_reason_supports_a_unique_nickname_match_but_not_a_collision(self):
        candidate = Entry(1, 1, "common semi", "ab123", author="ㅇㅇ", fixed_nickname=False)
        collision = Entry(1, 2, "common semi", "ab999", author="ㅇㅇ", fixed_nickname=False)
        records = [PublicBlock("ab", "ㅇ**", "ㅅㄴㄱ")]
        classify = CallReasonClassifier(requests.Session(), lambda _: None)
        for others, level, gallery in (([], 3, "projectnike"), ([collision], 1, "projectnike"), ([], 1, "another")):
            with self.subTest(others=others, gallery=gallery), patch(
                "dcinside_cli.public_blocks._block_history", return_value=iter([records]),
            ):
                matches = ranked_blocks("target", "", [candidate, *others], lambda _: None,
                                        classify_reason=classify, source_gallery=gallery)
                self.assertEqual(matches[candidate.user_id], BlockAssessment(level, "ㅅㄴㄱ", PROJECT_NIKE))

    def test_call_reason_uses_rules_and_sends_only_sanitized_reason_to_local_model(self):
        classifier = CallReasonClassifier(requests.Session(), lambda _: None)
        for reason in ("승리의 니케 갤러리", "승니갤", "ㅅㄴㄱ"):
            self.assertEqual(classifier(reason), PROJECT_NIKE)
        self.assertEqual(classifier("분탕 갤러리 이용"), GALLERY_ACTIVITY)
        with patch.object(classifier.model, "classify", return_value="uncertain") as model:
            self.assertIsNone(classifier("code999 승니갤 이용인지 검토 1.2.3.4"))
            self.assertIsNone(classifier("other123 승니갤 이용인지 검토 10.11.1.5"))
            self.assertEqual(model.call_args.kwargs, {"text": "승니갤 이용인지 검토"})
            model.assert_called_once()

    def test_reason_negation_and_plain_mentions_cannot_change_confidence(self):
        classifier = CallReasonClassifier(requests.Session(), lambda _: None)
        with patch.object(classifier.model, "classify", return_value=OTHER_GALLERY) as model:
            self.assertIsNone(classifier("도배로 차단. 이터널리턴 갤러리는 관계 없음"))
            model.assert_not_called()
            self.assertIsNone(classifier("이유에 이터널리턴 갤러리 언급"))
            self.assertEqual(classifier("이터널리턴 갤러리에서 활동한 이력 때문에 차단"), OTHER_GALLERY)

    def test_call_reason_falls_back_to_rules_after_local_model_failure(self):
        progress = []
        classifier = CallReasonClassifier(requests.Session(), progress.append)
        with patch.object(classifier.model, "classify", side_effect=DCInsideError("offline")) as model:
            self.assertIsNone(classifier("연관 갤러리 활동으로 처리"))
            self.assertIsNone(classifier("다른 사유로 처리"))
            self.assertEqual(classifier("ㅅㄴㄱ"), PROJECT_NIKE)
            model.assert_called_once()
        self.assertEqual(len(progress), 1)

    def test_public_block_duration_creates_an_expiry_window_and_lowers_rank(self):
        candidate = Entry(1, 1, "fixed", "ab123", author="예시", fixed_nickname=True)
        for day, hour, period, level in ((5, 0, BlockPeriod("1시간", False), 3),
                                         (5, 1, BlockPeriod("1시간", True), 1), (6, 1, None, None)):
            with self.subTest(day=day, hour=hour):
                now = datetime(2026, 12, day, hour, tzinfo=KOREA)
                self.assertEqual(_public_block_period("2026.12.05.", "1시간", now), period)
                if period:
                    with patch("dcinside_cli.public_blocks._block_history", return_value=iter([[PublicBlock("ab", "예시**", "도배", period)]])):
                        ranked = ranked_blocks("target", "", [candidate], lambda _: None)
                    self.assertEqual(ranked["ab123"], BlockAssessment(level, "도배", period=period))

    def test_strong_reason_period_and_identity_affect_confidence_independently(self):
        candidate = Entry(1, 1, "fixed", "abc123", author="예시키", fixed_nickname=True)
        collision = Entry(1, 2, "other", "abc456", author="예시코", fixed_nickname=True)
        cases = (
            (PROJECT_NIKE, BlockPeriod("31일", False), [], 5),
            (PROJECT_NIKE, BlockPeriod("7일", False), [], 4),
            (PROJECT_NIKE, BlockPeriod("31일", True), [], 3),
            (PROJECT_NIKE, BlockPeriod("31일", False), [collision], 2),
            (OTHER_GALLERY, BlockPeriod("31일", False), [], 1),
            (GALLERY_ACTIVITY, BlockPeriod("31일", False), [], 4),
        )
        for category, period, others, level in cases:
            record = PublicBlock("abc", "예시**", "테스트 사유", period)
            with self.subTest(category=category, period=period, others=others), patch(
                "dcinside_cli.public_blocks._block_history", return_value=iter([[record]]),
            ):
                ranked = ranked_blocks("target", "", [candidate, *others], lambda _: None,
                                       classify_reason=lambda _: category, source_gallery="projectnike")
            self.assertEqual(ranked["abc123"], BlockAssessment(level, "테스트 사유", category, period))


class Response:
    def __init__(self, text="", *, payload=None, url=None, status=200):
        self.text, self.payload, self.url, self.status_code = text, payload, url, status
        self.encoding = None
        self.headers = {}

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
    def test_list_reads_fixed_and_semi_nickname_badges_without_changing_json(self):
        original = fixture("list.html")
        for name, fixed in (("fix_nik.gif", True), ("nik.gif", False), ("unknown.png", None)):
            with self.subTest(name=name):
                html = original.replace('data-nick="표시 이름"></td>',
                                        f'data-nick="표시 이름"><span class="writer_nikcon"><img src="/{name}"></span></td>')
                rows = parse_entries(html, "programming", 1, include_nickname_kind=True)
                row = next(entry for entry in rows if entry.user_id == "abc123")
                self.assertIs(row.fixed_nickname, fixed)
                self.assertNotIn("fixed_nickname", row.to_dict())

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

    def test_empty_list_retries_the_same_page_before_parsing(self):
        session = Session(Response(" \n"), Response(fixture("list2.html")))
        entries = Client(session).entries("programming", 2, 2)
        self.assertEqual(entries[0].page, 2)
        self.assertEqual([call[2]["params"]["page"] for call in session.calls], [2, 2])
        self.assertEqual(session.calls[1][2]["headers"]["Cache-Control"], "no-cache")

    def test_persistent_empty_list_preserves_review_checkpoint(self):
        session = Session(Response(fixture("list.html")), Response(""), Response(""))
        saved = []
        with self.assertRaisesRegex(EmptyPageError, "2페이지 목록.*HTTP 200"):
            Client(session).review_entries("programming", on_page=lambda page, *_: saved.append(page),
                                          skip_page_errors=True)
        self.assertEqual(saved, [1])
        self.assertEqual(len(session.calls), 3)

    def test_challenge_is_not_retried(self):
        response = Response("")
        response.headers["cf-mitigated"] = "challenge"
        session = Session(response)
        with self.assertRaisesRegex(DCInsideError, "추가 인증"):
            Client(session).entries("programming")
        self.assertEqual(len(session.calls), 1)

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


class WatchScanTests(unittest.TestCase):
    def test_overlap_returns_late_first_page_posts_without_fetching_another_page(self):
        client = Client(Session())
        first = [Entry(1, 120, "seen", None), Entry(1, 119, "late", None),
                 Entry(1, 118, "pinned", None, is_notice=True), Entry(1, 110, "baseline", None)]
        with patch.object(client, "_page", return_value=SimpleNamespace(text="list")) as request, patch(
            "dcinside_cli.client.parse_entries", return_value=first,
        ):
            entries = client.review_entries_after("target", 120, overlap_after_post_id=110)
        self.assertEqual([entry.post_id for entry in entries], [120, 119])
        request.assert_called_once_with("target", "lists", page=1)

    def test_new_posts_during_catchup_are_left_for_next_poll(self):
        client = Client(Session())
        requested_pages = []
        page_one_reads = 0

        def get_page(_gallery, _operation, **params):
            requested_pages.append(params["page"])
            return SimpleNamespace(text=str(params["page"]))

        def parse_page(_html, _gallery, page, *, tolerate_missing_titles=False):
            self.assertTrue(tolerate_missing_titles)
            nonlocal page_one_reads
            if page == 1:
                page_one_reads += 1
                return [Entry(1, 110 + page_one_reads, "new", None)]
            return [Entry(page, 108, "catch up", None), Entry(page, 100, "cursor", None)]

        with patch.object(client, "_page", side_effect=get_page), patch(
            "dcinside_cli.client.parse_entries", side_effect=parse_page
        ):
            first_poll = client.review_entries_after("target", 100)
            second_poll = client.review_entries_after("target", 111)

        self.assertEqual([entry.post_id for entry in first_poll], [111, 108])
        self.assertEqual([entry.post_id for entry in second_poll], [112])
        self.assertEqual(requested_pages, [1, 2, 1, 2])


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
