package kr.angela.lite;

import static kr.angela.lite.Core.*;
import com.google.gson.*;
import java.net.URI;
import java.util.*;
import java.util.regex.*;
import org.jsoup.Jsoup;
import org.jsoup.nodes.*;

final class Pages {
    static final String SITE="https://gall.dcinside.com", LIST=SITE+"/mgallery/board/lists/?id="+GALLERY;
    static String view(long pid) { return SITE+"/mgallery/board/view/?id="+GALLERY+"&no="+pid; }
    static class Row {
        long post;
        int count;
        String uid,subject;
        int head=-1;
    }
    static class Post {
        Document doc;
        Item item;
        String token,subject;
        int count;
        Map<Integer,String> options=new HashMap<>();
        Set<Integer> obstruct=new HashSet<>();
        String concept="";
        boolean restricted;
    }
    static long num(String s) {
        return s.matches("[0-9]{1,15}") ? Long.parseLong(s) : -1;
    }
    static String text(Element e) { return e==null?"":e.text().trim(); }
    static String attr(Element e,String key) { return e==null?"":e.attr(key).trim(); }
    static int count(Element e) {
        Matcher m=Pattern.compile("[0-9][0-9,]*").matcher(text(e));
        return m.find()?(int)num(m.group().replace(",","")):-1;
    }
    static String param(String raw,String name) {
        try {
            String query=URI.create(raw).getRawQuery(),found=null;
            if (query!=null) for (String pair:query.split("&")) if (pair.startsWith(name+"=")) {
                if (found!=null) return "";
                found=pair.substring(name.length()+1);
            }
            return found==null?"":found;
        } catch (IllegalArgumentException e) { return ""; }
    }
    static boolean enabled(Element e) {
        for (;e!=null;e=e.parent()) if (e.hasAttr("disabled")||e.hasAttr("hidden")
            ||e.attr("aria-disabled").equals("true")||e.attr("aria-hidden").equals("true")) return false;
        return true;
    }
    static String val(JsonObject o,String key) {
        JsonElement v=o.get(key);
        return v!=null && v.isJsonPrimitive()?v.getAsString().trim():"";
    }
    static String strip(String s) { return s.replaceAll("^\\[|\\]$","").trim(); }
    static int heading(Document doc,Element e,String subject) {
        for (String a:new String[]{"data-head","data-headtext","data-id","data-value"}) {
            int n=(int)num(attr(e,a)); if(n>=0)return n;
        }
        if (subject.isEmpty()) return -1;
        Set<Integer> ids=new HashSet<>();
        for(Element link:doc.select("a[href*=search_head],.minor_subject_box [data-value],.gall_subject [data-value],.subject_list [data-value],.subject_inner [data-value],.subject_select [data-value],.subject_box [data-value],.gall_subject [data-head]")) {
            if(link.closest(".write_div, .comment_box, .gall_tit")!=null || !strip(link.text()).equals(subject))continue;
            int n=(int)num(link.hasAttr("data-head")?link.attr("data-head"):link.hasAttr("data-value")?link.attr("data-value"):param(link.attr("href"),"search_head"));
            if(n>=0)ids.add(n);
        }
        return ids.size()==1?ids.iterator().next():-1;
    }
    static boolean pinned(Element row) {
        return row!=null && (row.attr("data-type").matches("icon_(notice|slow)") ||
            row.selectFirst(".icon_notice,.icon_slow")!=null || text(row.selectFirst(".gall_num")).contains("공지"));
    }
    static List<Row> listing(String html,boolean history) {
        String gallery=history?HISTORY:GALLERY;
        Document doc=Jsoup.parse(html);
        Element table=doc.selectFirst("table.gall_list");
        check(table!=null,"글 목록을 확인하지 못했습니다.");
        Map<Long,Row> rows=new LinkedHashMap<>();
        for(Element tr:table.select("tr")) {
            if(pinned(tr))continue;
            Element link=tr.selectFirst(".gall_tit a[href*=/board/view]");
            String href=attr(link,"href");
            if(!gallery.equals(param(href,"id")))continue;
            long pid=num(param(href,"no"));
            if(pid<=0 || tr.hasAttr("data-no") && num(tr.attr("data-no"))!=pid)continue;
            Element writer=tr.selectFirst(".gall_writer"),head=tr.selectFirst(".gall_subject");
            Row row=new Row();row.post=pid;
            row.uid=attr(writer,"data-ip").isEmpty()?attr(writer,"data-uid"):"";
            Element badge=tr.selectFirst(".reply_numbox,.reply_num");
            row.count=badge==null?0:count(badge);
            row.subject=strip(text(head));
            if(!history)row.head=heading(doc,head,row.subject);
            rows.put(pid,row);
        }
        check(!rows.isEmpty(),"현재 페이지에서 일반 게시글을 확인할 수 없습니다.");
        return new ArrayList<>(rows.values());
    }
    static void author(Item i,String uid,String ip,String nick,String badge,byte[] ranges) {
        i.nick=nick;
        i.manager=badge.contains("managernik.") && badge.contains("nstatic.dcinside.com");
        if (ip.isEmpty() && UID.matcher(uid).matches()) i.uid=uid;
        else if(uid.isEmpty() && ip.matches("\\d{1,3}(\\.\\d{1,3}){1,3}")) {
            String[] p=ip.split("\\.");
            int a=Integer.parseInt(p[0]),b=Integer.parseInt(p[1]);
            if(a<256&&b<256) { i.ip=a+"."+b; i.network=ranges[a*256+b]; }
        }
    }
    static void content(Item i,Element root,Map<String,String> catalog) {
        root.select("script,style,.appending,.og_loading").remove();
        StringBuilder media=new StringBuilder();
        for(Element e:root.select("img,video,iframe,embed")) {
            String url="";
            for(String key:new String[]{"data-original","data-src","src"})if(!attr(e,key).isEmpty()) {url=attr(e,key);break;}
            if (url.isEmpty())url=attr(e.selectFirst("source"),"src");
            media.append(url).append('\n');
            if(e.hasClass("written_dccon") || url.contains("/dccon.php")) {
                try {
                    URI u=URI.create(url);
                    String code=param(url,"no");
                    if (u.getHost()!=null && u.getHost().matches("dcimg[0-9]*\\.dcinside\\.com")
                            && "/dccon.php".equals(u.getPath()) && u.getUserInfo()==null && code.matches("[A-Za-z0-9._~-]{1,300}")) {
                        i.codes.add(code);
                        String pkg=catalog.get(sha(code));if(pkg!=null)i.icons.add(pkg);
                        for (String a:new String[]{"detail","detail_idx","package_idx"}) if(num(attr(e,a))>0)i.icons.add(attr(e,a));
                    } else i.codes.add("?");
                } catch(IllegalArgumentException bad){i.codes.add("?");}
            } else if(!url.isEmpty() && (!e.tagName().equals("iframe") || url.matches(".*(youtu|vimeo|dcinside|video|kakao|naver).*")))i.hasMedia=true;
        }
        i.media=sha(media.toString());i.body=root.text();
    }
    static void gallery(Document doc) {
        Pattern type=Pattern.compile("\\b_GALLERY_TYPE_\\s*=\\s*['\"](\\w+)['\"]");
        Pattern id=Pattern.compile("\\bmgall_id\\s*=\\s*['\"]([\\w-]+)['\"]");
        for(Element script:doc.select("script:not([src])")) {
            Matcher m=type.matcher(script.data());while(m.find())check("M".equals(m.group(1)),"갤러리 유형을 확인하세요.");
            m=id.matcher(script.data());while(m.find())check(GALLERY.equals(m.group(1)),"갤러리가 다릅니다.");
        }
        String gall=attr(doc.selectFirst("input#_GALLTYPE_"),"value");
        check(gall.isEmpty()||gall.equals("M"),"갤러리 유형을 확인하세요.");
    }
    static Post post(String html,long post,Map<String,String> catalog,byte[] ranges) {
        Document doc=Jsoup.parse(html);
        gallery(doc);
        Element title=doc.selectFirst(".gallview_head .title_subject, span.title_subject");
        Element writer=doc.selectFirst(".gallview_head .gall_writer"),body=doc.selectFirst(".write_div");
        check(title!=null&&body!=null,"게시글을 열 수 없습니다. 삭제 여부를 확인하세요.");
        Element canonical=doc.selectFirst("link[rel=canonical]");
        if(canonical!=null) {
            String url=attr(canonical,"href");
            if(!param(url,"no").isEmpty())check(num(param(url,"no"))==post && GALLERY.equals(param(url,"id")),"다른 게시글입니다.");
        }
        Item i=new Item();i.post=post;i.title=title.text();
        author(i,attr(writer,"data-uid"),attr(writer,"data-ip"),attr(writer,"data-nick"),writer==null?"":writer.html(),ranges);
        Element h=title.parent().selectFirst(".title_headtext");
        Post p=new Post();p.doc=doc;p.item=i;i.subject=p.subject=strip(text(h));
        Element row=doc.selectFirst("table.gall_list tr[data-no="+post+"]");
        i.protectedPost=pinned(row)||p.subject.matches("공지|필독|매니저");
        i.head=heading(doc,h,p.subject);
        p.token=attr(doc.selectFirst("input#e_s_n_o"),"value");
        p.count=count(doc.selectFirst(".gallview_head .gall_comment"));
        content(i,body.clone(),catalog);
        // Only site controls outside the message can authorize an operation.
        body.remove();doc.select(".comment_box,.comment_wrap").remove();
        List<Element> menus=new ArrayList<>();menus.add(doc);
        for(Element t:doc.select("script#minor_manager_view_buttons-tmpl")) {
            Document menu=Jsoup.parse(t.data());menus.add(menu);
            for(Element e:menu.select("button.btn_user_control[onclick]")) {
                Matcher m=Pattern.compile("update_recom\\(['\"](SET|REL)['\"],\\s*"+post+"\\);?").matcher(e.attr("onclick").trim());
                if(enabled(e)&&m.matches()) {
                    p.concept=p.concept.isEmpty()?m.group(1):"?";
                    p.restricted="obstruct".equals(e.attr("data-headtype"));
                }
            }
        }
        for(Element menu:menus)for(Element e:menu.select(".mng_subject_sel [data-value][onclick]")) {
            int n=(int)num(e.attr("data-value"));
            if(n>=0&&enabled(e)&&e.attr("onclick").matches("\\s*(?:return\\s+)?chg_headtext\\(\\s*this\\s*\\)\\s*;?\\s*")) {
                p.options.put(n,e.text());
                if("obstruct".equals(e.attr("data-type")))p.obstruct.add(n);
            }
        }
        if(i.head<0)for(Map.Entry<Integer,String> entry:p.options.entrySet())if(entry.getValue().equals(p.subject))i.head=entry.getKey();
        return p;
    }
    static List<Item> comments(JsonObject obj,long pid,Map<String,String> catalog,byte[] ranges) {
        List<Item> result=new ArrayList<>();
        long total=num(val(obj,"total_cnt"));check(total>=0,"댓글 수를 읽지 못했습니다.");
        if(total==0)return result;
        check(obj.has("comments") && obj.get("comments").isJsonArray(),"댓글 목록을 확인하세요.");
        for(JsonElement v:obj.getAsJsonArray("comments")) {
            if (!v.isJsonObject())continue;
            JsonObject j=v.getAsJsonObject();
            if (val(j,"nicktype").equalsIgnoreCase("COMMENT_BOY") || val(j,"del_yn").equals("Y"))continue;
            long id=num(val(j,"no"));
            if(id<=0 || !j.has("memo") || j.get("memo").isJsonNull())continue;
            Item i=new Item();i.post=pid;i.comment=id;
            author(i,val(j,"user_id"),val(j,"ip"),val(j,"name"),val(j,"gallog_icon"),ranges);
            content(i,Jsoup.parseBodyFragment(val(j,"memo")).body(),catalog);
            result.add(i);
        }
        return result;
    }
    static boolean admin(String html) {
        Document doc=Jsoup.parse(html);gallery(doc);
        for(Element table:doc.select("table")) {
            String t=table.select("th").text().replaceAll("\\s+","");
            if(t.contains("닉네임(식별코드/IP)") && t.contains("게시글/댓글") && t.contains("차단상태")
                &&t.contains("차단기간") && t.contains("처리일") && t.contains("사유") && t.contains("번호"))return true;
        }
        return false;
    }
    static boolean canDelete(String html) {
        Document doc=Jsoup.parse(html);gallery(doc);
        for(Element template:doc.select("script#minor_buttons-tmpl"))doc.append(template.data());
        for(Element e:doc.select("button[onclick],a[onclick],input[onclick]"))
            if(enabled(e)&&e.attr("onclick").matches("\\s*(?:return\\s+)?del_list\\(\\s*\\)\\s*;?\\s*"))return true;
        return false;
    }
}
