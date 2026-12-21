package kr.angela.lite;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.text.Normalizer;
import java.time.*;
import java.util.*;
import java.util.regex.Pattern;

final class Core {
    static final String GALLERY = "lobotomycorporation", HISTORY = "projectnike";
    static final String[] SCOPES = {"게시글", "댓글", "게시글과 댓글"};
    static final String[] DURATIONS = {"1시간","6시간","1일","7일","31일"};
    static final int[] HOURS = {1,6,24,168,744};
    static final ZoneId ZONE = ZoneId.of("Asia/Seoul");
    static final Pattern UID = Pattern.compile("[a-zA-Z0-9_-]{1,64}");
    static final int UNKNOWN = -1, NO = 0, YES = 1;

    static String sha(String s) {
        try {
            byte[] hash = MessageDigest.getInstance("SHA-256").digest(s.getBytes(StandardCharsets.UTF_8));
            char[] chars = new char[64];
            String hex = "0123456789abcdef";
            for (int i = 0; i < 32; i++) {
                chars[i*2] = hex.charAt((hash[i] & 255) >>> 4);
                chars[i*2+1] = hex.charAt(hash[i] & 15);
            }
            return new String(chars);
        } catch (Exception e) { throw new IllegalStateException(e); }
    }

    static String digest(String uid) { return sha(HISTORY + "\0" + uid); }
    static String norm(String s) {
        return Normalizer.normalize(s, Normalizer.Form.NFKC).toLowerCase(Locale.ROOT)
                .replaceAll("[\\u200b-\\u200d\\ufeff]", "").replaceAll("\\s+"," ").trim();
    }
    static void check(boolean ok, String s) { if (!ok) throw new Problem(s); }
    static class Problem extends RuntimeException { Problem(String s) { super(s); } }
    static String message(Throwable e) {
        if (e instanceof Problem) return e.getMessage();
        if (e instanceof java.io.IOException) return "서버 연결을 확인하세요. 요청을 반복하지 않습니다.";
        return "작업을 완료하지 못했습니다. 설정과 응답 형식을 확인하세요.";
    }

    static class Item {
        long post, comment;
        String title="", body="", nick="", uid="", ip="", media="", subject="";
        int head=-1, network;
        boolean protectedPost, manager, hasMedia;
        Set<String> icons = new LinkedHashSet<>(), codes = new LinkedHashSet<>();
        boolean reply() { return comment > 0; }
        String key() { return post+"/"+comment; }
        String label() { return "글 #"+post+(reply()?"  댓글 #"+comment:""); }
        String version() {
            return sha(String.join("\0",key(),reply()?"":title,body,nick,uid,ip,subject,media,
                    ""+hasMedia,icons.toString(),codes.toString(),""+manager,""+protectedPost));
        }
    }
    enum Kind {
        TITLE("제목",true,true), BODY("본문",false,true), EITHER("제목 또는 본문",true,true),
        HEAD("말머리 ID",true,true), MEDIA("이미지 또는 동영상 첨부",true,false),
        OVER("글댓합 초과",false,true), AT_MOST("글댓합 이하",false,true),
        HISTORY_ID("승리의 니케 갤러리 이력",false,false),
        GUEST("비회원 전체",false,false), FOREIGN("해외 또는 VPN 추정 비회원",false,false),
        LOCAL("일반 비회원 추정",false,false), ICON("디시콘 ID",false,true),
        NICK("닉네임",false,true);
        final String label;
        final boolean postOnly, input;
        Kind(String l,boolean p,boolean i) { label=l; postOnly=p; input=i; }
        boolean text() { return this==TITLE||this==BODY||this==EITHER||this==NICK; }
        @Override public String toString() { return label; }
    }

    interface Facts {
        Long total(Item i);
        Boolean history(Item i);
        Boolean hasIcon(Item i, Set<String> ids);
    }
    static class Condition {
        Kind kind;
        String value;
        boolean positive=true, exact;
        Condition(Kind kind, String value) { this.kind=kind; this.value=value.trim(); }
        void validate(int scope) {
            check(kind!=null && (scope==0 || !kind.postOnly),"댓글에 적용할 수 없는 조건입니다.");
            if (kind.input) check(!norm(value).isEmpty() && value.length()<=512, "조건 값을 확인하세요.");
            if (kind==Kind.ICON) check(value.matches("[1-9][0-9]{0,9}(?:[,\\s]+[1-9][0-9]{0,9})*"),"디시콘 번호를 쉼표나 공백으로 구분하세요.");
            else if (!kind.text() && kind.input) check(value.matches("[0-9]{1,9}"),"조건에 0 이상의 정수를 입력하세요.");
        }
        boolean match(String s) { return exact ? norm(s).equals(norm(value)) : norm(s).contains(norm(value)); }
        int evaluate(Item i, Facts data) {
            if (i.reply() && kind.postOnly) return UNKNOWN;
            Boolean result = switch(kind) {
                case TITLE -> match(i.title);
                case BODY -> match(i.body);
                case EITHER -> match(i.title) || match(i.body);
                case HEAD -> i.head<0 ? null : i.head==Integer.parseInt(value);
                case MEDIA -> i.hasMedia;
                case OVER, AT_MOST -> {
                    Long sum = i.uid.isEmpty()?null:data.total(i);
                    yield sum==null ? null : kind==Kind.OVER ? sum>Long.parseLong(value) : sum<=Long.parseLong(value);
                }
                case HISTORY_ID -> i.uid.isEmpty()?null:data.history(i);
                case GUEST -> !i.uid.isEmpty()?Boolean.FALSE:i.ip.isEmpty()?null:Boolean.TRUE;
                case FOREIGN, LOCAL -> {
                    if (!i.uid.isEmpty()) yield false;
                    yield i.network==0 ? null : i.network==(kind==Kind.FOREIGN?2:1);
                }
                case ICON -> data.hasIcon(i,new HashSet<>(Arrays.asList(value.split("[,\\s]+"))));
                case NICK -> i.nick.isEmpty()?null:match(i.nick);
            };
            return result==null?UNKNOWN:result==positive?YES:NO;
        }
        int cost() { return kind==Kind.OVER || kind==Kind.AT_MOST?2:kind==Kind.ICON?1:0; }
        String summary() {
            return kind.label+(kind.input?" "+value:"")+(kind.text()?(exact?" 일치":" 포함"):"")+(positive?"":" (아님)");
        }
    }

    enum Action {
        DELETE("삭제"), BLOCK("차단"), BOTH("차단 후 삭제"), BUMP("끌올"),
        HEAD("말머리 변경"), SET("개념글 등록"), REL("개념글 해제");
        final String label;
        Action(String l) { label=l; }
        boolean postOnly() { return this!=DELETE && this!=BLOCK && this!=BOTH; }
        boolean blocks() { return this==BLOCK || this==BOTH; }
        @Override public String toString() { return label; }
    }
    static class Plan {
        Action action=Action.DELETE;
        int hours=1, head=-1;
        String reason="";
        void validate(boolean comment) {
            check(action!=null && !(comment && action.postOnly()), "게시글에만 가능한 작업입니다.");
            if (action.blocks()) {
                check(Arrays.stream(HOURS).anyMatch(n->n==hours),"차단 기간을 선택하세요.");
                check(!reason.trim().isEmpty() && reason.length()<=20 && !Pattern.compile("\\p{C}").matcher(reason).find(),
                        "차단 사유는 한 줄로 1~20자까지 입력하세요.");
            }
            if (action==Action.HEAD) check(head>=0,"변경할 말머리 ID를 입력하세요.");
        }
        String label() {
            if (action.blocks()) return (hours>=24?hours/24+"일":hours+"시간")+" "+action.label+" ("+reason+")";
            return action.label+(action==Action.HEAD?" #"+head:"");
        }
    }

    static class Rule {
        String id=UUID.randomUUID().toString(), name="";
        boolean enabled=true, all=true, immediate;
        int scope;
        List<Condition> conditions=new ArrayList<>();
        Plan plan=new Plan();
        void validate() {
            check(!name.trim().isEmpty() && name.length()<=64,"규칙 이름은 1~64자로 입력하세요.");
            check(scope>=0 && scope<3 && !conditions.isEmpty(), "조건을 하나 이상 지정하세요.");
            for (Condition c:conditions) c.validate(scope);
            if (immediate) plan.validate(scope!=0);
        }
        boolean accepts(boolean comment) { return enabled && (scope==2 || scope==(comment?1:0)); }
        int evaluate(Item i,Facts f) {
            if (!accepts(i.reply()) || conditions.isEmpty()) return NO;
            List<Condition> sorted = new ArrayList<>(conditions);
            sorted.sort(Comparator.comparingInt(Condition::cost));
            boolean unknown=false;
            for (Condition c:sorted) {
                int r=c.evaluate(i,f);
                if (r==UNKNOWN) unknown=true;
                else if (all && r==NO || !all && r==YES) return r;
            }
            return unknown ? UNKNOWN : all?YES:NO;
        }
        String label() { return immediate?plan.label():"알림만"; }
    }
    static List<Rule> defaults() {
        Rule r=new Rule();
        r.name="지정 디시콘 알림"; r.scope=2;
        r.conditions.add(new Condition(Kind.ICON,"175802, 173164, 173163"));
        return new ArrayList<>(Collections.singletonList(r));
    }
    static class Schedule {
        long post;
        boolean enabled=true;
        TreeSet<Integer> slots=new TreeSet<>();
        long created;
        void validate() {
            check(post>0 && !slots.isEmpty() && slots.size()<=6 && slots.first()>=0 && slots.last()<48,
                    "글번호와 하루 1~6개의 시각을 선택하세요.");
        }
        static String slot(int n) { return String.format(Locale.US,"%02d:%02d",n/2,n%2*30); }
        long next(long now) {
            if (!enabled || slots.isEmpty()) return Long.MAX_VALUE;
            ZonedDateTime t=Instant.ofEpochMilli(now).atZone(ZONE);
            ZonedDateTime base=t.toLocalDate().atStartOfDay(ZONE);
            for (int s:slots) {
                long at=base.plusMinutes(30L*s).toInstant().toEpochMilli();
                if (at>now) return at;
            }
            return base.plusDays(1).plusMinutes(30L*slots.first()).toInstant().toEpochMilli();
        }
        long due(long now) {
            long at=next(now-15*60000L);
            return at>created && at<=now ? at : -1;
        }
    }
}
