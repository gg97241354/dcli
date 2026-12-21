package kr.angela.lite;

import static kr.angela.lite.Core.*;
import static kr.angela.lite.Pages.*;
import java.util.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.io.*;
import java.util.regex.*;
import org.jsoup.Jsoup;
import org.jsoup.nodes.*;
import javax.net.ssl.HttpsURLConnection;

class Wire {
    static final String SIGN="https://sign.dcinside.com", LOGIN=SIGN+"/login", CHECK=LOGIN+"/member_check";
    static final String MANAGER=SITE+"/mgallery/management/block?id="+GALLERY;
    static final Set<String> hosts=new HashSet<>(Arrays.asList("sign.dcinside.com","sso.dcinside.com","www.dcinside.com"));
    private final CookieManager jar=new CookieManager(null,CookiePolicy.ACCEPT_ORIGINAL_SERVER);
    static class Response {
        int status;
        String url,body,location;
        Response(int status,String url,String body,String location) {
            this.status=status;this.url=url;this.body=body;this.location=location;
        }
    }
    static class Throttled extends Problem { Throttled(){super("사이트 응답이 비어 있거나 접근이 제한되어 잠시 쉽니다.");} }
    static class Gone extends Problem { Gone(){super("삭제되었거나 접근할 수 없는 글입니다.");} }
    static long next;
    static synchronized void pace() throws IOException {
        try {long wait=next-System.nanoTime();if(wait>0)Thread.sleep(wait/1_000_000L+1);}
        catch (InterruptedException e){Thread.currentThread().interrupt();throw new InterruptedIOException();}
        next=System.nanoTime()+700_000_000L;
    }
    static Map<String,String> form(Object... kv) {
        Map<String,String> data=new LinkedHashMap<>();
        for(int i=0;i<kv.length;i+=2)data.put(kv[i].toString(),String.valueOf(kv[i+1]));
        return data;
    }
    static String encode(Map<String,String> data)throws IOException {
        StringJoiner s=new StringJoiner("&");
        for(Map.Entry<String,String> f:data.entrySet())s.add(URLEncoder.encode(f.getKey(),"UTF-8")+"="+URLEncoder.encode(f.getValue(),"UTF-8"));
        return s.toString();
    }
    static String read(InputStream in,int max)throws IOException {
        try(InputStream stream=in;ByteArrayOutputStream out=new ByteArrayOutputStream()) {
            byte[] buf=new byte[16384];int n;
            while((n=stream.read(buf))!=-1){check(out.size()+n<=max,"응답 크기가 너무 큽니다.");out.write(buf,0,n);}
            return out.toString("UTF-8");
        }
    }
    String token(String uri) {
        Set<String> values=new HashSet<>();
        for(HttpCookie c:jar.getCookieStore().get(URI.create(uri))) if("ci_c".equals(c.getName())&&!c.hasExpired()
                &&!c.getValue().isEmpty()&&"/".equals(c.getPath()))values.add(c.getValue());
        return values.size()==1?values.iterator().next():"";
    }
    Response exchange(String url,Map<String,String> fields,String referer)throws IOException {
        URI uri=URI.create(url);
        check("https".equals(uri.getScheme())&&uri.getPort()==-1&&uri.getUserInfo()==null&&
            (hosts.contains(uri.getHost())||"gall.dcinside.com".equals(uri.getHost())||"gallog.dcinside.com".equals(uri.getHost())),"허용되지 않은 주소입니다.");
        check(fields==null || url.equals(CHECK) || url.startsWith(SITE+"/") && !fields.containsKey("pw"),"전송 대상을 확인하세요.");
        pace();
        HttpsURLConnection c=(HttpsURLConnection)uri.toURL().openConnection();
        c.setInstanceFollowRedirects(false);c.setUseCaches(false);
        c.setConnectTimeout(6500);c.setReadTimeout(10000);
        c.setRequestProperty("Accept-Language","ko-KR");
        c.setRequestProperty("User-Agent","Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36");
        c.setRequestProperty("Cache-Control","no-cache");
        if(referer!=null)c.setRequestProperty("Referer",referer);
        for(Map.Entry<String,List<String>> h:jar.get(uri,Collections.emptyMap()).entrySet())
            if(!h.getValue().isEmpty())c.setRequestProperty(h.getKey(),String.join("; ",h.getValue()));
        try {
            if(fields!=null) {
                byte[] payload=encode(fields).getBytes(StandardCharsets.UTF_8);
                c.setRequestMethod("POST");c.setDoOutput(true);
                c.setFixedLengthStreamingMode(payload.length);
                c.setRequestProperty("Content-Type","application/x-www-form-urlencoded; charset=UTF-8");
                c.setRequestProperty("Origin",url.equals(CHECK)?SIGN:SITE);
                if(!url.equals(CHECK))c.setRequestProperty("X-Requested-With","XMLHttpRequest");
                try(OutputStream out=c.getOutputStream()){out.write(payload);}
                finally{Arrays.fill(payload,(byte)0);}
            }
            int status=c.getResponseCode();
            jar.put(uri,c.getHeaderFields());
            if(status==429||status==403||status>=500||c.getHeaderField("cf-mitigated")!=null)throw new Throttled();
            if(status==404||status==410)throw new Gone();
            if(status>=300&&status<400)return new Response(status,url,"",c.getHeaderField("Location"));
            check(status==200,"서버가 요청을 거절했습니다. HTTP "+status);
            String body=read(c.getInputStream(),6*1024*1024);
            if(body.trim().isEmpty())throw new Throttled();
            return new Response(status,url,body,null);
        } finally {c.disconnect();}
    }
    String request(String url,Map<String,String> data,String referer)throws IOException {
        Response r=exchange(url,data,referer);
        check(r.status==200,"페이지가 이동했습니다. 접근 권한과 인증을 확인하세요.");
        return r.body;
    }
    String get(String url)throws IOException {return request(url,null,null);}
    static final Pattern SCRIPT=Pattern.compile("(?is)\\s*<script(?:\\s[^>]*)?>\\s*(?:window\\.)?location(?:\\.href\\s*=\\s*|\\.replace\\(\\s*)['\"]([^'\"]+)['\"]\\s*\\)?\\s*;?\\s*</script>\\s*");
    Response follow(Response r,boolean password)throws IOException {
        for(int hop=0;hop<6;hop++) {
            String dest=r.location;
            if(r.status==200) {
                Matcher m=SCRIPT.matcher(r.body);
                if(r.body.length()>=16384||!m.matches())return r;
                dest=m.group(1);
            }
            check(dest!=null && !(password&&(r.status==307||r.status==308)),"로그인 이동을 안전하게 확인하지 못했습니다.");
            URI next=URI.create(r.url).resolve(dest);
            check(hosts.contains(next.getHost()) && "https".equals(next.getScheme())&&next.getPort()==-1&&next.getUserInfo()==null,
                "로그인 서버 외부로 이동할 수 없습니다.");
            r=exchange(next.toString(),null,null);password=false;
        }
        throw new Problem("로그인 과정에서 이동이 너무 많습니다.");
    }
    void login(String uid,String password)throws IOException {
        check(UID.matcher(uid).matches()&&!password.isEmpty(),"식별 코드와 비밀번호를 확인하세요.");
        Response r=follow(exchange(LOGIN+"?s_url=https%3A%2F%2Fwww.dcinside.com%2F",null,null),false);
        Element f=Jsoup.parse(r.body,r.url).selectFirst("form[name=login]");
        check(f!=null&&CHECK.equals(f.absUrl("action")),"공식 로그인 양식을 찾지 못했습니다.");
        check(f.selectFirst("input[name=kcaptcha_code], .cf-turnstile, input[name=otp]")==null,"추가 인증이 필요해서 로그인을 중단했습니다.");
        Map<String,String> data=new LinkedHashMap<>();
        for(Element e:f.select("input[type=hidden][name]"))if(e.attr("name").matches("ci_t|s_url|tieup|url|ssl"))data.put(e.attr("name"),e.val());
        String csrf=token(LOGIN);
        if(csrf.isEmpty())csrf=data.getOrDefault("ci_t","");
        check(!csrf.isEmpty(),"로그인 인증값을 확인할 수 없습니다.");
        data.putAll(form("ci_t",csrf,"user_id",uid,"pw",password,"ssl","Y"));
        try{follow(exchange(CHECK,data,r.url),true);}
        finally{data.clear();}
        verify();
    }
    void verify()throws IOException {
        check(admin(get(MANAGER))&&!token(LIST).isEmpty(),"롭갤 관리 권한을 확인하지 못했습니다. 계정이나 추가 인증을 확인하세요.");
    }
}
