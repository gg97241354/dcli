from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import json
from unittest.mock import patch
import unittest

from dcinside_cli.client import Client
from dcinside_cli.cli import main, show_comments, show_entries
from dcinside_cli.comment_format import comment_author
from dcinside_cli.parsing import Entry, parse_comment_payload, parse_entries
from test_cli import Response, Session, fixture


class CommentMetadataTests(unittest.TestCase):
    def test_ad_marker_removed_but_same_display_nickname_preserved(self):
        payload = {"comments":[
            {"no":0,"nicktype":"COMMENT_BOY","name":"광고","memo":"광고 내용"},
            {"no":0,"memo":"<div class='comment_dory'>광고</div>","name":"댓글돌이"},
            {"no":"10","parent":"999","c_no":0,"depth":"0","name":"댓글돌이","memo":"실제 독자"},
            {"no":"11","parent":"999","c_no":"10","depth":"1","name":"답글 작성자","memo":"답변"},
        ]}
        comments = parse_comment_payload(payload,"programming",103)
        self.assertEqual(len(comments),2)
        self.assertFalse(comments[0]["is_reply"])
        self.assertTrue(comments[1]["is_reply"])
        self.assertEqual(comments[1]["parent_comment_id"],"10")
        self.assertEqual(comment_author(comments[1]),"ㄴ 답글 작성자")
        self.assertEqual(comments[0]["author"],"댓글돌이")

    def test_dccon_names_ids_multiple_icons_and_plain_text(self):
        payload={"comments":[{"no":"1","name":"작성자","memo":'안녕<img class="written_dccon" src="https://dcimg5.dcinside.com/dccon.php?no=codeA" alt="1"><img class="written_dccon" src="https://dcimg5.dcinside.com/dccon.php?no=codeB" alt="2">'}]}
        def lookup(code):
            return {"package_name":"만두디시콘","package_id":"9","name":"인사" if code=="codeA" else "반가움","id":"77"}
        result=parse_comment_payload(payload,"programming",103,resolve_dccon=lookup)[0]
        self.assertIn("(만두디시콘/인사)",result["text"])
        self.assertIn("(만두디시콘/반가움)",result["text"])
        self.assertIn("안녕",result["text"])
        self.assertEqual(result["dccons"][0]["id"],"77")
        self.assertTrue(result['is_double_dccon'])
        self.assertFalse(result['dccons'][0]['is_big'])

    def test_double_dccon_preserves_individual_size_order_and_video_source(self):
        memo='<video class="written_dccon bigdccon"><source src="https://dcimg5.dcinside.com/dccon.php?no=left"></video><img class="written_dccon" src="https://dcimg5.dcinside.com/dccon.php?no=right">'
        result=parse_comment_payload({'comments':[{'name':'A','memo':memo}]},'programming',103)[0]
        self.assertTrue(result['is_double_dccon'])
        self.assertEqual([i['code'] for i in result['dccons']],['left','right'])
        self.assertEqual([i['is_big'] for i in result['dccons']],[True,False])
        self.assertTrue(result['dccons'][0]['url'].endswith('no=left'))

    def test_dccon_unavailable_metadata_keeps_label_and_code(self):
        payload={"comments":[{"name":"작성자","memo":'<video class="written_dccon" src="https://dcimg5.dcinside.com/dccon.php?no=codeZ" title="인사"></video>'}]}
        result=parse_comment_payload(payload,"programming",103)[0]
        self.assertEqual(result["text"],"(디시콘/인사)")
        self.assertEqual(result["dccons"][0]["code"],"codeZ")

    def test_filtering_ads_does_not_break_pagination_or_raw_alignment(self):
        ad={"no":0,"nicktype":"COMMENT_BOY","name":"댓글돌이","memo":"광고"}
        session=Session(Response(fixture("post.html")),
            Response(payload={"total_cnt":2,"pagination":"<a>2</a>","comments":[ad,{"no":"1","name":"A","memo":"첫 댓글"}]}),
            Response(payload={"total_cnt":2,"pagination":None,"comments":[ad,{"no":"2","name":"B","memo":"답글","depth":1,"c_no":"1"}]}))
        comments=Client(session).comments("programming",103)
        self.assertEqual([c["author"] for c in comments],["A","B"])
        self.assertTrue(comments[-1]["is_reply"])
        self.assertEqual(len(session.calls),3)

    def test_package_lookup_cached_for_other_icons_in_same_package(self):
        memo=''.join(f'<img class="written_dccon" src="https://dcimg5.dcinside.com/dccon.php?no={code}" alt="1">' for code in ("codeA","codeB"))
        detail={"info":{"title":"만두디시콘","package_idx":"9"},"detail":[{"path":"codeA","title":"인사","idx":"77"},{"path":"codeB","title":"반가움","idx":"78"}]}
        session=Session(Response(fixture("post.html")),Response(payload={"total_cnt":1,"comments":[{"no":"1","name":"A","memo":memo}],"pagination":None}),Response(payload=detail))
        comments=Client(session).comments("programming",103)
        self.assertEqual(len(session.calls),3)
        self.assertEqual(session.calls[-1][1],"https://gall.dcinside.com/dccon/package_detail")
        self.assertIn("(만두디시콘/반가움)",comments[0]["text"])

    def test_reply_prefix_in_cli_without_mutating_nickname(self):
        output=StringIO()
        comment={"author":"독자","text":"답글","is_reply":True}
        with redirect_stdout(output): show_comments([comment])
        self.assertIn("[1] ㄴ 독자",output.getvalue())
        self.assertEqual(comment["author"],"독자")


class SearchClient(Client):
    def entries(self,*_):
        self.scan_stats={"pages_per_second":2}
        return [Entry(1,1,"제목만 Python","Abc123","정보","닉네임A"), Entry(1,2,"다른 글","xyz","일반","닉네임B"),Entry(1,3,"세 번째",None,None,"익명")]
    def post(self,gallery,post_id): return {"content":"내용에 PYTHON 포함" if post_id==2 else "다른 내용"}
    def comments(self,gallery,post_id): return [{"text":"답글에 Python 포함" if post_id==3 else "다른 댓글"}]


class SearchTests(unittest.TestCase):
    def test_all_five_modes_use_case_insensitive_substrings(self):
        with SearchClient() as client:
            cases=[({"title":"PYth"},[1]),({"title_content":"pyth"},[1,2]),({"nickname":"임b"},[2]),({"user_id":"BC1"},[1]),({"comment":"pyth"},[3])]
            for query,expected in cases:
                with self.subTest(query=query):
                    self.assertEqual([e.post_id for e in client.search("programming",**query)],expected)

    def test_page_speed_is_measured_and_reported(self):
        session=Session(Response(fixture("list.html")),Response(fixture("list2.html")))
        client=Client(session)
        messages=[]
        client.progress=messages.append
        with patch("dcinside_cli.client.time.perf_counter",side_effect=[0.0,0.5,1.0]):
            client.entries("programming",1,2)
        self.assertEqual(client.scan_stats["pages_per_second"],2)
        self.assertIn("2/2p",messages[-1])
        self.assertIn("2.00 p/s",messages[-1])

    def test_extended_search_flags_and_json_keep_progress_on_stderr(self):
        for flag,field in [("--title-content","title_content"),("--nickname","nickname"),("--comment","comment"),("--comment-content","comment")]:
            out,err=StringIO(),StringIO()
            with self.subTest(flag=flag),patch("dcinside_cli.cli.Client") as factory,redirect_stdout(out),redirect_stderr(err):
                client=factory.return_value.__enter__.return_value
                def search(*args,**kwargs):
                    self.assertEqual(kwargs[field],"문자")
                    client.progress("목록 1/1p · 2.00 p/s · 0.5초")
                    return []
                client.search.side_effect=search
                self.assertEqual(main(["search","programming",flag,"문자","--json"]),0)
            self.assertEqual(json.loads(out.getvalue()),[])
            self.assertIn("p/s",err.getvalue())

    def test_author_and_title_only_truncated_when_space_is_insufficient(self):
        rows=parse_entries(fixture("list.html"),"programming",1)
        self.assertEqual(rows[1].author,"표시 이름")
        title="긴 제목의 내용이 잘리지 않고 모두 나타납니다 "*8+"마지막부분"
        output=StringIO()
        with redirect_stdout(output):
            show_entries([Entry(1,123,title,"abc123","정보","닉네임").to_dict()])
        rendered=output.getvalue()
        self.assertNotIn("마지막부분",rendered)
        self.assertIn("…",rendered)
        self.assertLess(rendered.index("말머리"),rendered.index("작성자"))
        output=StringIO()
        with patch("dcinside_cli.cli.shutil.get_terminal_size",return_value=__import__('os').terminal_size((1200,40))),redirect_stdout(output):
            show_entries([Entry(1,123,title,"abc123","정보","닉네임").to_dict()])
        self.assertIn("마지막부분",output.getvalue())
        self.assertNotIn("…",output.getvalue())


if __name__=="__main__": unittest.main()

