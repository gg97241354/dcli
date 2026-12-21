package kr.angela.lite;

import static org.junit.Assert.*;
import static kr.angela.lite.Core.*;
import static kr.angela.lite.Pages.*;
import org.junit.Test;
import java.io.*;
import java.util.*;

public class GalleryTest {
    final Map<String,String> catalog=Collections.singletonMap(sha("abc"),"175802");
    final byte[] ranges=new byte[65536];
    final String src="<img class=written_dccon src='https://dcimg1.dcinside.com/dccon.php?no=abc' detail_idx=77>";
    String html(String mode) {
        return "<script>var _GALLERY_TYPE_='M';</script><div class=gallview_head><h3><span class=title_headtext>[질문]</span><span class=title_subject>글</span></h3>"+
            "<div data-nick='닉' data-uid=member class=gall_writer></div><span class=gall_comment>댓글 1</span></div>"+
            "<input id=e_s_n_o value=token><div class=write_div>게임 내용"+src+"</div>"+
            "<script id=minor_block_pop-tmpl></script><script id=minor_manager_commment_del_btn-tmpl></script>"+
            "<script id=minor_manager_view_buttons-tmpl type=text/x-jquery-tmpl>"+
            "<li class=mng_subject_sel><div data-value=2 onclick='chg_headtext(this)'>질문</div><div data-value=9 onclick='chg_headtext(this)'>일반</div></li>"+
            "<button class=btn_user_control onclick=\"update_recom('"+mode+"', 12)\"></button></script>";
    }
    String replyJson="{\"total_cnt\":2,\"comments\":[{\"nicktype\":\"COMMENT_BOY\",\"no\":333,\"name\":\"ad\",\"memo\":\"ad\"},"+
            "{\"name\":\"닉\",\"user_id\":\"member\",\"memo\":\"example\",\"no\":\"800\",\"c_no\":\"0\"},"+
            "{\"name\":\"ㅇㅇ\",\"ip\":\"8.7\",\"memo\":\""+src+"\",\"no\":\"802\",\"c_no\":\"800\"}]}";
    @Test public void readPost(){
        Post p=post(html("SET"),12,catalog,ranges);
        assertEquals(2,p.item.head);assertEquals("일반",p.options.get(9));
        assertEquals("member",p.item.uid);assertTrue(p.item.icons.contains("175802"));
        assertTrue(p.item.icons.contains("77"));assertFalse(p.item.hasMedia);
        assertTrue(post(html("SET").replace(src,"<video data-src='movie.mp4'></video>"),12,catalog,ranges).item.hasMedia);
        assertEquals("SET",p.concept);
    }
    @Test public void readReplies(){
        ranges[256*8+7]=2;
        List<Item> items=comments(Gallery.json(replyJson),12,catalog,ranges);
        assertEquals(2,items.size());Item last=items.get(1);
        assertEquals(802,last.comment);assertEquals(2,last.network);assertTrue(last.icons.contains("175802"));
        assertTrue(items.get(0).ip.isEmpty());
    }
    @Test public void listAndHead(){
        String row="<tr data-no='91'><td class=gall_subject>질문</td><td class=gall_tit><a href='/mgallery/board/view/?id="+GALLERY+"&amp;no=91'>hello</a><span class=reply_num>[14]</span></td><td class=gall_writer data-uid='member'></td></tr>";
        String list="<a href='?id="+GALLERY+"&search_head=12'>질문</a><table class=gall_list>"+row.replace("<tr ","<tr data-type=icon_notice ").replace("91","92")+row+"</table>";
        List<Row> out=listing(list,false);
        assertEquals(1,out.size());assertEquals(14,out.get(0).count);assertEquals(12,out.get(0).head);
        assertThrows(Problem.class,()->listing(list,true));
    }
    @Test public void guard(){
        Post p=post(html("SET"),12,catalog,ranges);
        Plan plan=new Plan();plan.action=Action.SET;
        p.restricted=true;assertThrows(Problem.class,()->Gallery.preflight(p,p.item,plan));
        plan.action=Action.REL;assertThrows(Problem.class,()->Gallery.preflight(p,p.item,plan));
        plan.action=Action.HEAD;plan.head=9;assertEquals("일반",Gallery.preflight(p,p.item,plan));
        p.item.protectedPost=true;assertThrows(Problem.class,()->Gallery.preflight(p,p.item,plan));
        assertThrows(Problem.class,()->post(html("SET").replace("'M'","'MI'"),12,catalog,ranges));
        assertFalse(admin("<table><th>번호</th></table>"));
        assertTrue(admin("<table><tr><th>번호 닉네임(식별 코드/IP) 게시글/댓글 사유 차단 기간 처리일 차단 상태</th></tr></table>"));
    }
    @Test public void blockFields(){
        Item i=new Item();i.post=22;i.comment=345;i.ip="8.8";
        Plan p=new Plan();p.action=Action.BOTH;p.reason="도배";
        for(int h:HOURS) {
            p.hours=h;Map<String,String> fields=Gallery.fields(i,p,"token");
            assertEquals(""+h,fields.get("avoid_hour"));assertEquals("1",fields.get("del_chk"));
            assertEquals("345",fields.get("nos[]"));assertEquals("22",fields.get("parent"));
            assertEquals("1",fields.get("avoid_type_chk"));assertEquals(GALLERY,fields.get("id"));
        }
        p.hours=336;assertThrows(Problem.class,()->Gallery.fields(i,p,"token"));
        p.action=Action.DELETE;assertEquals("345",Gallery.fields(i,p,"token").get("cmt_nos[]"));
        p.action=Action.BUMP;assertThrows(Problem.class,()->Gallery.fields(i,p,"token"));
        i.comment=0;assertEquals("22",Gallery.fields(i,p,"token").get("nos[]"));
    }
    class FakeWire extends Wire {
        int writes=0;boolean lose,flip=true;
        @Override void verify(){}
        @Override String token(String u){return "test";}
        @Override String request(String u,Map<String,String> f,String ref)throws IOException{
            if(u.startsWith(Gallery.API)){
                writes++;assertEquals(GALLERY,f.get("id"));
                if(lose)throw new IOException();
                return "{\"result\":\"success\"}";
            }
            if(u.equals(LIST))return "<button onclick='del_list()'></button>";
            if(u.endsWith("/board/comment/"))return replyJson;
            assertEquals(view(12),u);
            return html(writes>0&&flip?"REL":"SET");
        }
    }
    @Test public void concept()throws Exception{
        FakeWire w=new FakeWire();Gallery g=new Gallery(w,catalog,ranges);
        Item i=g.load(12).item;Plan p=new Plan();p.action=Action.SET;w.lose=true;
        g.apply(i,p,()->true,()->{});assertEquals(1,w.writes);
        assertThrows(Problem.class,()->g.apply(i,p,()->true,()->{}));assertEquals(1,w.writes);
        w.flip=false;assertThrows(Problem.class,()->g.apply(i,p,()->true,()->{}));assertEquals(2,w.writes);
    }
    @Test public void noRepeat()throws Exception{
        FakeWire w=new FakeWire();w.lose=true;Gallery g=new Gallery(w,catalog,ranges);
        Item i=g.load(12).item;Plan p=new Plan();p.action=Action.DELETE;
        assertThrows(Problem.class,()->g.apply(i,p,()->false,()->{}));assertEquals(0,w.writes);
        assertThrows(Problem.class,()->g.apply(i,p,()->true,()->{}));assertEquals(1,w.writes);
        i.body="modified";assertThrows(Problem.class,()->g.apply(i,p,()->true,()->{}));assertEquals(1,w.writes);
    }
    @Test public void accountAndRedirects(){
        Wire w=new Wire(){
            @Override Response exchange(String url,Map<String,String> data,String referer){
                fail("Unexpected external request");return null;
            }
        };
        assertThrows(Problem.class,()->w.follow(new Wire.Response(302,Wire.LOGIN,"","https://outside.invalid"),true));
        assertThrows(Problem.class,()->w.follow(new Wire.Response(307,Wire.LOGIN,"",Wire.CHECK),true));
        assertThrows(Problem.class,()->w.follow(new Wire.Response(200,Wire.LOGIN,"<script>location.href='https://outside.invalid';</script>",null),false));
    }
    @Test public void authGates()throws Exception {
        List<String> seen=new ArrayList<>();
        Wire w=new Wire(){
            @Override String token(String uri){return "test";}
            @Override Response exchange(String url,Map<String,String> data,String ref){
                seen.add(url);
                if(url.startsWith(Wire.LOGIN+"?"))return new Response(200,url,
                        "<form name=login action='/login/member_check'><input type=hidden name=ci_t value=x></form>",null);
                if(url.equals(CHECK)){
                    assertEquals("member",data.get("user_id"));assertEquals("test",data.get("ci_t"));
                    return new Response(302,url,"","https://www.dcinside.com/");
                }
                assertNull(data);
                if(url.equals(MANAGER))return new Response(200,url,"<table><tr><th>번호 닉네임(식별코드/IP) 게시글/댓글 사유 차단기간 처리일 차단상태</th></tr></table>",null);
                return new Response(200,url,"accepted",null);
            }
        };
        w.login("member","test-only");
        assertEquals(4,seen.size());assertEquals(Wire.MANAGER,seen.get(3));
    }
    @Test public void challengeStopsBeforeCredentials(){
        Wire w=new Wire(){
            @Override Response exchange(String url,Map<String,String> data,String ref){
                assertNull(data);
                return new Response(200,url,"<form name=login action='/login/member_check'><div class=cf-turnstile></div></form>",null);
            }
        };
        assertThrows(Problem.class,()->w.login("member","test-only"));
    }
    @Test public void authenticatedHeadCanBeRicher()throws Exception{
        FakeWire w=new FakeWire();Gallery g=new Gallery(w,catalog,ranges);
        Item expected=g.load(12).item;expected.head=-1;
        Plan plan=new Plan();plan.action=Action.BUMP;
        g.apply(expected,plan,()->true,()->{});assertEquals(1,w.writes);
        expected.head=17;
        assertThrows(Problem.class,()->g.apply(expected,plan,()->true,()->{}));
        assertEquals(1,w.writes);
    }
}
