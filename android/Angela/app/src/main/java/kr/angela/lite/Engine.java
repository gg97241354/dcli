package kr.angela.lite;

import static kr.angela.lite.Core.*;
import static kr.angela.lite.Pages.*;
import android.content.*;
import android.util.AtomicFile;
import com.google.gson.*;
import java.io.*;
import java.util.*;
import java.util.concurrent.*;
import java.util.function.BooleanSupplier;
import java.time.*;
import java.time.format.DateTimeFormatter;

/** The app, foreground service and jobs share one serialized stream of network operations. */
final class Engine {
    static final Gson JSON=new Gson();
    static Engine get(Context c) {return ((Angela)c.getApplicationContext()).engine();}
    final Context ctx;
    final Vault vault;
    final Ledger ledger;
    final Alerts alerts;
    final SharedPreferences prefs;
    final ScheduledThreadPoolExecutor worker=new ScheduledThreadPoolExecutor(1);
    final AtomicFile index;
    volatile History history=new History();
    final byte[] ranges=new byte[65536];
    final Map<String,String> catalog=new HashMap<>();
    final Gallery reader=new Gallery(new Wire(),catalog,ranges);
    Gallery manager;
    long authPauseUntil;
    volatile boolean running, visible, updating, service,ready;
    volatile int epoch;
    volatile String info="기기 데이터를 불러오고 있습니다.";
    volatile Runnable onChange;
    ScheduledFuture<?> nextCycle;
    Scanner scanner;
    int failures;
    static class Log {
        long post,comment;
        String title,text,time;
    }
    Engine(Context c){
        ctx=c;vault=new Vault(c);ledger=new Ledger(c);alerts=new Alerts(c);
        prefs=c.getSharedPreferences("angela",Context.MODE_PRIVATE);
        index=new AtomicFile(new File(ctx.getNoBackupFilesDir(),"index.json"));
        worker.setRemoveOnCancelPolicy(true);
        worker.execute(()->{
            try {
                try(DataInputStream in=new DataInputStream(c.getAssets().open("ranges.bin"))){in.readFully(ranges);}
                try(BufferedReader in=new BufferedReader(new InputStreamReader(c.getAssets().open("icons.tsv")))){
                    String line;
                    while((line=in.readLine())!=null){String[] pair=line.split("\t");catalog.put(pair[0],pair[1]);}
                }
                if(index.getBaseFile().exists())history=History.parse(index.openRead());
                else if(Arrays.asList(c.getAssets().list("")).contains("seed.angela"))
                    saveIndex(History.parse(c.getAssets().open("seed.angela")));
                info="";ready=true;
            }catch(Exception e){info="대조 자료를 불러오지 못했습니다. 파일을 다시 가져오세요.";}
            changed();
        });
    }
    void changed(){Runnable r=onChange;if(r!=null)r.run();}
    boolean background(){return prefs.getBoolean("background",false);}
    int interval(){return prefs.getInt("interval",30);}
    List<Rule> rules(){
        if(!prefs.contains("rules"))return defaults();
        return new ArrayList<>(Arrays.asList(JSON.fromJson(prefs.getString("rules","[]"),Rule[].class)));
    }
    List<Schedule> schedules(){return new ArrayList<>(Arrays.asList(JSON.fromJson(prefs.getString("times","[]"),Schedule[].class)));}
    static String time(long ms,String format){
        return DateTimeFormatter.ofPattern(format,Locale.KOREA).withZone(ZONE).format(Instant.ofEpochMilli(ms));
    }
    long nextTime(List<Schedule> times,long now){
        long next=Long.MAX_VALUE;
        if(vault.saved())for(Schedule sc:times)next=Math.min(next,sc.next(now));
        return next;
    }
    synchronized String state(){
        List<Schedule> times=schedules();
        long now=System.currentTimeMillis(),next=nextTime(times,now);
        Map<String,Object> s=new LinkedHashMap<>();
        s.put("running",running);s.put("auth",vault.saved());s.put("bg",background());s.put("interval",interval());
        s.put("notifications",alerts.enabled());s.put("info",info);s.put("busy",updating);
        s.put("rules",rules());s.put("schedules",times);
        s.put("logs",JsonParser.parseString(prefs.getString("logs","[]")));
        boolean today=prefs.getString("day","").equals(time(now,"yyyyMMdd"));
        for(String k:new String[]{"matches","done"})s.put(k,today?prefs.getInt(k,0):0);
        History h=history;
        s.put("ids",h.hashes.size());
        s.put("indexInfo",h.hashes.isEmpty()?"파일을 가져오거나 갱신하면 최근 3페이지부터 시작합니다.":
                time(h.updated,"yyyy.MM.dd HH:mm")+" 기준  "+(h.resume==1?"글 #"+h.last+"까지":"다음 갱신은 "+h.resume+"페이지부터 이어집니다."));
        if(next!=Long.MAX_VALUE)for(Schedule t:times)if(t.next(now)==next){s.put("next",time(next,"MM.dd HH:mm")+"   글 #"+t.post);break;}
        return JSON.toJson(s);
    }
    synchronized void log(Item item,String title,String details,boolean match,boolean done){
        long now=System.currentTimeMillis();
        Log l=new Log();l.title=title;l.text=(item==null?"":item.label()+"  ")+details;l.time=time(now,"MM.dd HH:mm:ss");
        if(item!=null){l.post=item.post;l.comment=item.comment;}
        ArrayList<Log> entries=new ArrayList<>(Arrays.asList(JSON.fromJson(prefs.getString("logs","[]"),Log[].class)));
        entries.add(0,l);if(entries.size()>80)entries.remove(entries.size()-1);
        String key=time(now,"yyyyMMdd");boolean today=key.equals(prefs.getString("day",""));
        prefs.edit().putString("logs",JSON.toJson(entries)).putString("day",key)
                .putInt("matches",(today?prefs.getInt("matches",0):0)+(match?1:0))
                .putInt("done",(today?prefs.getInt("done",0):0)+(done?1:0)).apply();
        alerts.post(l.title,l.text);changed();
    }
    synchronized void invalidate(){
        epoch++;
        if(running)begin();
    }
    void saveIndex(History h)throws IOException {
        FileOutputStream out=index.startWrite();
        try{out.write(h.bytes());index.finishWrite(out);}
        catch(Exception e){index.failWrite(out);throw e;}
        history=h;
    }
    void refreshIndex(android.net.Uri uri) {
        check(!updating,"이미 갱신 중입니다.");
        updating=true;changed();
        worker.execute(()->{
            try {
                History h;
                if(uri!=null) {
                    InputStream file=ctx.getContentResolver().openInputStream(uri);
                    check(file!=null,"파일을 열 수 없습니다.");
                    h=History.parse(file);h.resume=1;h.nextAnchor=0;
                } else h=history.update(reader);
                int delta=h.hashes.size()-history.hashes.size();
                saveIndex(h);ready=true;invalidate();
                log(null,"승니갤 대조 자료 갱신",h.hashes.size()+"개 저장  "+(uri==null?delta+"개 추가":"파일 가져오기 완료"),false,false);
            } catch(Exception e){log(null,"대조 자료 갱신 중단",message(e),false,false);}
            finally{updating=false;changed();}
        });
    }
    void authenticate(String uid,String pwd)throws Exception {
        Wire w=new Wire();w.login(uid,pwd);vault.save(uid,pwd);manager=new Gallery(w,catalog,ranges);authPauseUntil=0;
        changed();
    }
    void logout(){
        stop();
        List<Rule> rules=rules();for(Rule r:rules)if(r.immediate)r.enabled=false;
        List<Schedule> times=schedules();for(Schedule t:times)t.enabled=false;
        prefs.edit().putString("rules",JSON.toJson(rules)).putString("times",JSON.toJson(times)).apply();
        ScheduleJob.plan(this);
        worker.execute(()->{
            manager=null;
            try {vault.forget();info="계정 정보를 삭제하고 자동 처리를 중지했습니다.";}
            catch(Exception e){info=message(e);}
            changed();
        });
    }
    Gallery authorized()throws Exception {
        check(vault.saved(),"관리 계정으로 인증하세요.");
        if(manager==null) {
            check(System.nanoTime()>=authPauseUntil,"로그인 재시도 대기 중입니다. 설정에서 계정을 확인하세요.");
            String[] pair=vault.read();
            Wire w=new Wire();
            try{w.login(pair[0],pair[1]);}
            catch(Exception failure){authPauseUntil=System.nanoTime()+300_000_000_000L;throw failure;}
            finally{Arrays.fill(pair,null);}
            manager=new Gallery(w,catalog,ranges);
        }
        return manager;
    }
    synchronized void begin(){
        check(ready,"기기 데이터를 확인하고 있습니다.");
        if(nextCycle!=null)nextCycle.cancel(false);
        running=true;int token=++epoch;
        scanner=new Scanner();failures=0;
        info="현재 목록을 기준으로 새 글과 댓글을 기다립니다.";
        nextCycle=worker.schedule(()->cycle(token),0,TimeUnit.MILLISECONDS);
        changed();
    }
    synchronized void stop(){
        running=false;epoch++;
        if(nextCycle!=null)nextCycle.cancel(false);
        ctx.stopService(new Intent(ctx,WatchService.class));
        info="";changed();
    }
    boolean active(int token){return running && token==epoch && (visible||background()&&service);}
    void cycle(int token){
        if(!active(token))return;
        int seconds=interval();
        try {
            Scanner scan=scanner;
            List<Rule> rules=rules();
            int inspected=scan.cycle(reader,rules,()->active(token),i->examine(token,i,rules));
            if(!active(token))return;
            failures=0;
            info=time(System.currentTimeMillis(),"HH:mm:ss")+" 확인   "+(inspected==0?"새 항목 대기 중":inspected+"건 검사")+
                 "   "+seconds+"초 간격";
        } catch(Exception e) {
            if(!active(token))return;
            failures++;
            seconds=Math.max(seconds,Math.min(1800,(e instanceof Wire.Throttled?300:60)<<Math.min(failures-1,5)));
            info=message(e)+" "+seconds+"초 뒤에 확인합니다.";
            if(failures==1)log(null,"감시 일시 대기",info,false,false);
        }
        synchronized(this){
            if(active(token))nextCycle=worker.schedule(()->cycle(token),seconds,TimeUnit.SECONDS);
        }
        changed();
    }
    class Lookup implements Facts {
        Long sum; boolean loaded;
        public Long total(Item i){
            if(!loaded) {
                loaded=true;
                try{sum=reader.total(i.uid);}
                catch(IOException|Wire.Gone ignored){}
            }
            return sum;
        }
        public Boolean history(Item i){return history.has(i);}
        public Boolean hasIcon(Item i,Set<String> ids){
            try{return reader.icon(i,ids);}
            catch(IOException|Wire.Gone ignored){return null;}
        }
    }
    void examine(int token,Item i,List<Rule> rules){
        Lookup facts=new Lookup();
        for(Rule r:rules){
            if(!active(token))return;
            if(r.evaluate(i,facts)!=YES)continue;
            String subject=i.reply()?i.body:i.title;
            subject=subject.substring(0,Math.min(65,subject.length()));
            if(!r.immediate){log(i,r.name,subject,true,false);return;}
            if(i.manager||i.protectedPost||i.uid.isEmpty()&&i.ip.isEmpty()){
                log(i,r.name,"보호 대상이거나 작성자 정보가 없어 알림만 보냈습니다.",true,false);return;
            }
            String key="rule/"+i.key();
            if(ledger.has(key))return;
            run(i,r.plan,r.name,key,()->active(token)&&r.evaluate(i,new Lookup())==YES,true);
            return;
        }
    }
    void run(Item i,Plan p,String label,String key,BooleanSupplier valid,boolean match){
        try {
            check(valid.getAsBoolean(),"조건이나 실행 상태가 변경되었습니다.");
            Gallery g=authorized();
            g.apply(i,p,valid,()->check(ledger.claim(key),"이미 보낸 작업입니다."));
            log(i,label,p.label()+" 요청을 서버가 수락했습니다.",match,true);
        } catch(Exception e){
            manager=null;
            log(i,label+" 처리 중단",p.label()+"  "+message(e),match,false);
        }
    }
    void processSchedules(BooleanSupplier valid) {
        if(!ready||!vault.saved()||!valid.getAsBoolean())return;
        for(Schedule t:schedules()){
            if(!valid.getAsBoolean())return;
            long at=t.due(System.currentTimeMillis());
            String key="timer/"+t.post+"/"+at;
            if(at<0||ledger.has(key))continue;
            BooleanSupplier current=()->valid.getAsBoolean() && t.due(System.currentTimeMillis())==at
                    && schedules().stream().anyMatch(sc->sc.post==t.post && sc.due(System.currentTimeMillis())==at);
            if(!ledger.claim(key))continue;
            Item i=new Item();i.post=t.post;
            try {
                Gallery g=authorized();
                i=g.load(t.post).item;
                Plan p=new Plan();p.action=Action.BUMP;
                g.apply(i,p,current,()->{});
                log(i,"예약 끌올","서버가 요청을 수락했습니다.",false,true);
            }catch(Exception e){
                manager=null;
                log(i,"예약 끌올 중단",message(e),false,false);
            }
        }
    }
    void checkClock(){
        if(visible||service)worker.execute(()->processSchedules(()->visible||background()&&service));
    }
}
