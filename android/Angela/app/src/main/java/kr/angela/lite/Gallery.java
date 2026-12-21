package kr.angela.lite;

import static kr.angela.lite.Core.*;
import static kr.angela.lite.Pages.*;
import static kr.angela.lite.Wire.form;
import com.google.gson.*;
import java.io.*;
import java.util.*;
import java.util.function.BooleanSupplier;
import java.util.regex.*;
import org.jsoup.Jsoup;
import org.jsoup.nodes.*;

class Gallery {
    final Wire wire;
    final Map<String,String> catalog;
    final byte[] ranges;
    final Map<String,Set<String>> resolved=new HashMap<>();
    static final String API=SITE+"/ajax/minor_manager_board_ajax/";
    Gallery(Wire w,Map<String,String> catalog,byte[] ranges) {wire=w;this.catalog=catalog;this.ranges=ranges;}

    List<Row> list(int page,boolean history)throws IOException {
        String base=history?SITE+"/board/lists/?id="+HISTORY:LIST;
        return listing(wire.get(base+"&page="+page),history);
    }
    Post load(long id)throws IOException {
        check(id>0,"글번호를 입력하세요.");
        return post(wire.get(view(id)),id,catalog,ranges);
    }
    static JsonObject json(String body){
        try{return JsonParser.parseString(body).getAsJsonObject();}
        catch(RuntimeException e){throw new Problem("사이트 응답 형식이 달라 작업을 중단했습니다.");}
    }
    List<Item> replies(Post p,int needed,long target)throws IOException {
        check(!p.token.isEmpty(),"댓글 조회 정보를 읽지 못했습니다.");
        long pid=p.item.post;
        Map<Long,Item> result=new TreeMap<>(Collections.reverseOrder());
        for(int page=1;page<=50;page++){
            String raw=wire.request(SITE+"/board/comment/",form("id",GALLERY,"no",pid,"cmt_id",GALLERY,"cmt_no",pid,
                "e_s_n_o",p.token,"_GALLTYPE_","M","focus_cno","","focus_pno","","sort","D","prevCnt","","comment_page",page),view(pid));
            JsonObject j=json(raw);
            int old=result.size();
            for(Item i:comments(j,pid,catalog,ranges))result.put(i.comment,i);
            long total=num(val(j,"total_cnt"));
            if(result.size()>=total || result.size()==old || (target>0 ? result.containsKey(target) : result.size()>=needed))break;
        }
        return new ArrayList<>(result.values());
    }
    Item target(Post p,long cid)throws IOException {
        if(cid==0)return p.item;
        for(Item i:replies(p,0,cid))if(i.comment==cid)return i;
        throw new Problem("이 글에 해당 댓글이 없습니다.");
    }
    Long total(String uid)throws IOException {
        if(!UID.matcher(uid).matches())return null;
        String token=wire.token(LIST);
        if(!token.isEmpty()) {
            String raw=wire.request(SITE+"/api/gallog_user_layer/gallog_content_reple/",form("ci_t",token,"user_id",uid),SITE+"/").trim();
            if(raw.matches("[0-9]{1,10},[0-9]{1,10}"))return num(raw.split(",")[0])+num(raw.split(",")[1]);
        }
        Long posts=null,replies=null;
        for(Element e:Jsoup.parse(wire.get("https://gallog.dcinside.com/"+uid)).select("h2,h3,h4,.tab_tit,.tit")) {
            Matcher m=Pattern.compile("(게시글|게시물|댓글)\\s*\\(\\s*([0-9,]+)\\s*\\)").matcher(e.text());
            if(m.matches()) {
                long n=num(m.group(2).replace(",",""));
                if(n<0)return null;
                if(m.group(1).equals("댓글"))replies=n;else posts=n;
            }
        }
        return posts!=null && replies!=null?posts+replies:null;
    }
    Boolean icon(Item item,Set<String> ids)throws IOException {
        if(!Collections.disjoint(ids,item.icons))return true;
        boolean uncertain=false;
        for(String code:item.codes){
            if(code.equals("?")){uncertain=true;continue;}
            if(catalog.containsKey(sha(code)) && Arrays.asList("175802","173164","173163").containsAll(ids))continue;
            if(!resolved.containsKey(code)) {
                JsonObject j=json(wire.request(SITE+"/dccon/package_detail",form("ci_t",wire.token(LIST),
                        "package_idx","","code",code),view(item.post)));
                if(resolved.size()>4096)resolved.clear();
                if(j.has("info")&&j.get("info").isJsonObject()&&j.has("detail")&&j.get("detail").isJsonArray()){
                    String pkg=val(j.getAsJsonObject("info"),"package_idx");
                    for(JsonElement v:j.getAsJsonArray("detail"))if(v.isJsonObject()) {
                        JsonObject o=v.getAsJsonObject();
                        String idx=val(o,"idx");
                        if(num(idx)>0 && num(pkg)>0)resolved.put(val(o,"path"),new HashSet<>(Arrays.asList(pkg,idx)));
                    }
                }
            }
            if(!resolved.containsKey(code))uncertain=true;
            else if(!Collections.disjoint(ids,resolved.get(code)))return true;
        }
        return uncertain?null:Boolean.FALSE;
    }

    static String preflight(Post p,Item item,Plan plan) {
        plan.validate(item.reply());
        check(!p.item.protectedPost,"공지나 고정 글은 보호됩니다.");
        check(item.post==p.item.post,"대상 글번호가 다릅니다.");
        if(plan.action.blocks()) {
            check(!item.uid.isEmpty() || !item.ip.isEmpty(),"작성자를 확인하지 못했습니다.");
            check(!item.manager,"관리자 작성자는 차단하지 않습니다.");
            check(p.doc.selectFirst("#minor_block_pop-tmpl")!=null,"차단 권한을 확인하지 못했습니다.");
        }
        if(plan.action==Action.DELETE && item.reply())check(p.doc.selectFirst("#minor_manager_commment_del_btn-tmpl,#minor_manager_comment_del_btn-tmpl")!=null,"댓글 삭제 메뉴가 없습니다.");
        if(plan.action==Action.HEAD){
            check(p.options.containsKey(plan.head),"선택한 말머리 ID가 현재 메뉴에 없습니다.");
            check(!p.obstruct.contains(plan.head),"개념글이 해제될 수 있는 말머리는 변경하지 않습니다.");
            check(!p.options.get(plan.head).equals(p.subject),"이미 같은 말머리입니다.");
            return p.options.get(plan.head);
        }
        if(plan.action==Action.SET||plan.action==Action.REL) {
            check(p.concept.equals(plan.action.name()),"이미 같은 개념글 상태이거나 권한을 확인할 수 없습니다.");
            check(plan.action!=Action.SET||!p.restricted,"이 말머리는 개념글로 등록할 수 없습니다.");
        }
        return "";
    }
    static String endpoint(Item i,Plan p) {
        return switch(p.action) {
            case BLOCK,BOTH -> "update_avoid_list";
            case DELETE -> i.reply()?"delete_comment":"delete_list";
            case HEAD -> "chg_headtext";
            case SET,REL -> "set_recommend";
            case BUMP -> "update_bump";
        };
    }
    static Map<String,String> fields(Item i, Plan p, String csrf) {
        p.validate(i.reply());check(!csrf.isEmpty(),"관리 인증값이 없습니다.");
        Map<String,String> f=form("ci_t",csrf,"id",GALLERY,"_GALLTYPE_","M");
        switch(p.action) {
            case BLOCK,BOTH -> f.putAll(form("nos[]",i.reply()?i.comment:i.post,"parent",i.reply()?Long.toString(i.post):"",
                    "avoid_hour",p.hours,"avoid_reason",0,"avoid_reason_txt",p.reason.trim(),
                    "del_chk",p.action==Action.BOTH?1:0,"avoid_type_chk",i.ip.isEmpty()?0:1));
            case DELETE -> { if(i.reply())f.putAll(form("pno",i.post,"cmt_nos[]",i.comment));else f.put("nos[]",""+i.post); }
            case BUMP -> f.put("nos[]",""+i.post);
            case HEAD -> f.putAll(form("no",i.post,"headtext",p.head));
            case SET,REL -> f.putAll(form("nos[]",i.post,"mode",p.action.name()));
        }
        return f;
    }
    static final String UNKNOWN_RESULT="반영 여부를 확인하지 못했습니다. 재전송하지 않습니다. 관리 내역을 확인하세요.";
    // Re-read on the authenticated connection, bind to the specific reply and content, send once.
    void apply(Item expected, Plan plan,BooleanSupplier allowed,Runnable claim)throws IOException {
        wire.verify();
        Post p=load(expected.post);
        Item now=target(p,expected.comment);
        check(now.version().equals(expected.version()) && (expected.head<0 || now.head==expected.head),
                "게시물 또는 작성자가 바뀌어 처리를 중단했습니다.");
        String option=preflight(p,now,plan);
        boolean remove=plan.action==Action.DELETE&&!now.reply();
        if(remove) {
            String listing=wire.get(LIST);
            check(canDelete(listing)&&!pinned(Jsoup.parse(listing).selectFirst("tr[data-no="+now.post+"]")),"삭제 메뉴나 공지 여부를 확인할 수 없습니다.");
        }
        Map<String,String> data=fields(now,plan,wire.token(LIST));
        check(allowed.getAsBoolean(),"설정이 변경되어 중단했습니다.");
        claim.run();
        String result="";
        try {result=val(json(wire.request(API+endpoint(now,plan),data,remove?LIST:view(now.post))),"result");}
        catch(Exception failure){
            if(plan.action!=Action.SET && plan.action!=Action.REL && plan.action!=Action.HEAD)throw new Problem(UNKNOWN_RESULT);
        }
        if(result.matches("fail|failed|error|false|failure"))throw new Problem("서버가 요청을 거절했습니다. 권한과 대상 상태를 확인하세요.");
        if(plan.action==Action.SET||plan.action==Action.REL||plan.action==Action.HEAD) {
            try {
                Post after=load(now.post);
                if(plan.action==Action.HEAD?after.subject.equals(option):after.concept.equals(plan.action==Action.SET?"REL":"SET"))return;
            }catch(Exception ignored){}
            throw new Problem(UNKNOWN_RESULT);
        }
        check(result.equals("success") || (!plan.action.blocks() && result.equals("true")),UNKNOWN_RESULT);
    }
}
