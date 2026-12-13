from unittest import TestCase
from unittest.mock import Mock, patch
from types import SimpleNamespace
from urllib.parse import urlencode

from dcinside_cli import agent_mcp, manager_tab
from dcinside_cli.agent_moderation import AdminTools, TAB_READS, admin_tools
from dcinside_cli.cli import make_parser
from dcinside_cli.errors import DCInsideError

COMMON = '<input name="gallery_id" value="test">'
LIST = COMMON + """
<a class="font_red on" onclick="listSearchHead(999)">매니저</a>
<table class="gall_list"><tbody><tr><td class="gall_num">70</td>
<td class="gall_subject">매니저</td>
<td class="gall_tit"><a href="/mgallery/board/view/?id=test&no=70&search_head=999">테스트</a></td>
</tr></tbody></table><div class="bottom_paging_box"><em>2</em></div>"""
POST = COMMON + """
<input name="gallery_no" value="70"><div class="gallview_head">
<span class="title_headtext font_red">[매니저]</span><span class="title_subject">테스트</span>
<span class="gall_comment">2</span></div><div class="write_div">본문</div>"""


class ManagerTabTests(TestCase):
    def setUp(self):
        self.session = Mock()
        self.access = self.enterContext(patch.object(manager_tab, 'verify_management_access'))
        self.get = self.enterContext(patch.object(manager_tab, '_request', side_effect=self.response))
        self.html = POST

    def response(self, session, method, url, *, params, **kw):
        self.assertIs(session, self.session)
        self.assertEqual(method, 'GET')
        self.assertEqual(params['search_head'], '999')
        return SimpleNamespace(url=url+'?'+urlencode(params), status_code=200, text=self.html)

    def test_list(self):
        self.html = LIST
        result = manager_tab.read(self.session,'list','test',page=2)
        self.assertEqual([r['post_id'] for r in result],[70])
        self.access.assert_called_once_with(self.session,'test')
        with self.assertRaises(DCInsideError):
            manager_tab.read(self.session,'list','test',page=1)
        self.html = LIST.replace('font_red on','font_red')
        with self.assertRaises(DCInsideError):
            manager_tab.read(self.session,'list','test',page=2)

    def test_no_access(self):
        self.access.side_effect = DCInsideError("권한 없음")
        with self.assertRaises(DCInsideError):
            manager_tab.read(self.session,'post','test',post_id=70)
        self.get.assert_not_called()

    def test_post_and_wrong_target(self):
        self.assertEqual(manager_tab.read(self.session,'post','test',post_id=70)['content'],'본문')
        with patch.object(manager_tab.Client,'comments_on_page') as fetch:
            for bad in [POST.replace('[매니저]','[일반]'),POST.replace('70','71'),POST.replace('test','other')]:
                self.html=bad
                with self.assertRaises(DCInsideError):
                    manager_tab.read(self.session,'comments','test',post_id=70)
            fetch.assert_not_called()

    def test_comments_and_pagination(self):
        rows = [dict(author='A',comment_id='1',is_reply=False),
                dict(author='B',comment_id='2',parent_comment_id='1',is_reply=True)]
        with patch.object(manager_tab.Client,'comments_on_page',return_value=rows), patch.object(
                AdminTools,'session',return_value=self.session), patch.object(AdminTools,'write') as write:
            result=AdminTools().call('moderation_read_comments',dict(gallery='test',post_id=70,limit=1,offset=1))
            self.assertEqual(result['items'][0]['thread_root']['author'],'A')
            self.assertIsNone(result['next_offset'])
            write.assert_not_called()
            self.get.assert_called_once()

    def test_cli_and_schema(self):
        parser=make_parser()
        methods=admin_tools(agent_mcp.tool,agent_mcp.GALLERY,agent_mcp.POST,agent_mcp.LIMIT)
        for name,action in TAB_READS.items():
            args=parser.parse_args(['moderation',action,'test','--silent','--json']+([] if action=='list' else ['70']))
            self.assertTrue(args.silent and args.json)
            self.assertNotIn(name,agent_mcp.TOOLS)
            self.assertTrue(methods[name]['annotations']['readOnlyHint'])
            with self.assertRaises(ValueError):
                agent_mcp.arguments(name,{'gallery':'test','post_id':70,'delete':True},methods)
