package kr.angela.lite;

import static kr.angela.lite.Core.*;
import static kr.angela.lite.Pages.*;
import static kr.angela.lite.Engine.JSON;
import android.app.*;
import android.content.*;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.net.Uri;
import android.os.*;
import android.provider.Settings;
import android.text.InputType;
import android.view.*;
import android.webkit.*;
import android.widget.*;
import com.google.gson.*;
import java.io.*;
import java.util.*;

public final class MainActivity extends Activity {
    private static final String ROOT="https://appassets.androidplatform.net/";
    private Engine engine;
    private WebView ui;
    private boolean loaded,waiting;
    private final Handler handler=new Handler(Looper.getMainLooper());
    private final Runnable refresh=()->{if(loaded)script("receive("+engine.state()+")");};
    private final Runnable clock=new Runnable(){
        public void run(){
            engine.checkClock();redraw();handler.postDelayed(this,30000);
        }
    };
    private void script(String js){if(!isDestroyed()&&!isFinishing()&&ui!=null)ui.evaluateJavascript(js,null);}
    private void redraw(){handler.removeCallbacks(refresh);handler.postDelayed(refresh,100);}
    private void toast(String s){script("toast("+JSON.toJson(s)+")");}
    private void saved(){script("saved()");redraw();}
    @Override public void onCreate(Bundle b){
        super.onCreate(b);
        engine=Engine.get(this);
        ui=new WebView(this);
        ui.setBackgroundColor(Color.rgb(244,246,251));
        FrameLayout root=new FrameLayout(this);
        root.addView(ui);
        if(Build.VERSION.SDK_INT>=30) {
            getWindow().setDecorFitsSystemWindows(false);
            root.setOnApplyWindowInsetsListener((v,in)->{
                android.graphics.Insets pad=in.getInsets(WindowInsets.Type.systemBars()|WindowInsets.Type.displayCutout()|WindowInsets.Type.ime());
                v.setPadding(pad.left,pad.top,pad.right,pad.bottom);
                return WindowInsets.CONSUMED;
            });
        }
        WebSettings cfg=ui.getSettings();
        cfg.setJavaScriptEnabled(true);cfg.setAllowFileAccess(false);cfg.setAllowContentAccess(false);
        cfg.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        cfg.setSupportMultipleWindows(false);cfg.setDomStorageEnabled(false);cfg.setCacheMode(WebSettings.LOAD_NO_CACHE);
        ui.setWebViewClient(new WebViewClient(){
            @Override public void onPageFinished(WebView v,String url){
                if((ROOT+"index.html").equals(url)){loaded=true;redraw();}
            }
            @Override public boolean shouldOverrideUrlLoading(WebView v,WebResourceRequest r){return true;}
            @Override public WebResourceResponse shouldInterceptRequest(WebView v,WebResourceRequest r){
                String url=r.getUrl().toString();
                if(url.startsWith(ROOT)&&"GET".equals(r.getMethod())) {
                    String file=url.substring(ROOT.length());
                    String mime=switch(file){case "index.html"->"text/html";case "app.js"->"application/javascript";case "app.css"->"text/css";default->"";};
                    if(!mime.isEmpty())try{return new WebResourceResponse(mime,"UTF-8",getAssets().open(file));}catch(IOException ignored){}
                }
                return new WebResourceResponse("text/plain","utf-8",403,"Denied",Collections.emptyMap(),new ByteArrayInputStream(new byte[0]));
            }
        });
        ui.addJavascriptInterface(new Bridge(),"Android");
        setContentView(root);
        ui.loadUrl(ROOT+"index.html");
        if(Build.VERSION.SDK_INT>=33)getOnBackInvokedDispatcher().registerOnBackInvokedCallback(0,()->script("back()"));
    }
    @Override public boolean onKeyUp(int key,KeyEvent event){
        if(Build.VERSION.SDK_INT<33 && key==KeyEvent.KEYCODE_BACK && loaded){script("back()");return true;}
        return super.onKeyUp(key,event);
    }
    @Override public void onStart(){
        super.onStart();engine.visible=true;engine.onChange=this::redraw;
        handler.removeCallbacks(clock);handler.post(clock);
    }
    @Override public void onStop(){
        engine.visible=false;engine.onChange=null;handler.removeCallbacks(clock);
        if(engine.running&&!engine.background())engine.stop();
        super.onStop();
    }
    @Override public void onDestroy(){
        handler.removeCallbacksAndMessages(null);
        ui.removeJavascriptInterface("Android");
        ((ViewGroup)ui.getParent()).removeView(ui);ui.destroy();ui=null;
        super.onDestroy();
    }
    final class Bridge {
        @JavascriptInterface public void send(String json){
            if(json.length()>262144)return;
            runOnUiThread(()->{
                if(isDestroyed()||isFinishing()||ui==null||!(ROOT+"index.html").equals(ui.getUrl()))return;
                try{command(JsonParser.parseString(json).getAsJsonObject());}
                catch(Exception e){toast(message(e));}
            });
        }
    }
    private void ask(String title,String body,String ok,Runnable accept){
        if(!engine.visible||isDestroyed())return;
        new AlertDialog.Builder(this).setTitle(title).setMessage(body).setNegativeButton("취소",null)
            .setPositiveButton(ok,(dlg,which)->{try{accept.run();}catch(Exception e){toast(message(e));}}).show();
    }
    private void command(JsonObject m) {
        switch(val(m,"type")){
            case "ready" -> {loaded=true;redraw();}
            case "exit" -> finish();
            case "login" -> login();
            case "logout" -> ask("계정 삭제","감시를 중단하고 즉시 처리 규칙과 예약을 끕니다. 이 기기에 저장된 계정과 키를 삭제합니다.","로그아웃",()->{engine.logout();redraw();});
            case "start" -> {
                if(!engine.alerts.enabled()){waiting=true;notifications();return;}
                startWatch();
            }
            case "stop" -> engine.stop();
            case "notifications" -> notifications();
            case "background" -> {
                boolean on=m.get("on").getAsBoolean();
                Runnable toggle=()->{
                    engine.prefs.edit().putBoolean("background",on).apply();
                    if(on&&engine.running)attachService();
                    if(!on)stopService(new Intent(this,WatchService.class));
                    ScheduleJob.plan(engine);redraw();
                };
                if(on)ask("백그라운드 실행","감시 중에는 알림이 표시됩니다. 감시를 멈춰도 활성 예약은 실행됩니다. Android의 절전 설정에 따라 지연되거나 중단될 수 있습니다.","사용",toggle);
                else toggle.run();
            }
            case "interval" -> {
                int seconds=m.get("seconds").getAsInt();
                check(Arrays.asList(15,30,60,180).contains(seconds),"조회 간격을 확인하세요.");
                engine.prefs.edit().putInt("interval",seconds).apply();redraw();
            }
            case "rules" -> rules(m);
            case "times" -> schedules(m);
            case "manual" -> manual(m);
            case "open" -> {
                long id=num(val(m,"post"));check(id>0,"글번호를 확인하세요.");
                startActivity(new Intent(Intent.ACTION_VIEW,Uri.parse(view(id))));
            }
            case "update" -> engine.refreshIndex(null);
            case "import" -> ask("대조 파일 가져오기","현재 이력을 선택한 .angela 파일로 교체합니다. 신뢰하는 PC에서 직접 만든 파일만 사용하세요.","파일 선택",
                    ()->startActivityForResult(new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE).setType("*/*"),31));
        }
    }
    private void startWatch(){
        check(engine.ready,"기기 데이터를 확인하고 있습니다.");
        List<Rule> r=engine.rules();
        check(r.stream().anyMatch(rule->rule.enabled),"규칙을 먼저 켜세요.");
        if(engine.background())attachService();else engine.begin();
    }
    private void attachService(){
        try{startForegroundService(new Intent(this,WatchService.class));}
        catch(RuntimeException e){engine.stop();toast("백그라운드 제한을 확인하고 앱에서 다시 시작하세요.");}
    }
    private void notifications(){
        if(Build.VERSION.SDK_INT>=33&&checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS)!=PackageManager.PERMISSION_GRANTED
                && !engine.prefs.getBoolean("asked",false)){
            engine.prefs.edit().putBoolean("asked",true).apply();
            requestPermissions(new String[]{android.Manifest.permission.POST_NOTIFICATIONS},39);
        }else{
            waiting=false;
            startActivity(new Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE,getPackageName()));
        }
    }
    @Override public void onRequestPermissionsResult(int code,String[] p,int[] grants){
        super.onRequestPermissionsResult(code,p,grants);
        boolean start=waiting;waiting=false;
        if(code==39&&start&&engine.alerts.enabled())try{startWatch();}catch(Exception e){toast(message(e));}
        redraw();
    }
    @Override protected void onActivityResult(int code,int result,Intent intent){
        super.onActivityResult(code,result,intent);
        if(code==31 && result==RESULT_OK && intent!=null&&intent.getData()!=null&&"content".equals(intent.getData().getScheme())){
            Uri file=intent.getData();
            try{engine.refreshIndex(file);}catch(Exception e){toast(message(e));}
        }
    }
    private void rules(JsonObject m) {
        Rule[] list=JSON.fromJson(m.get("list"),Rule[].class);
        List<Rule> before=engine.rules();Set<String> ids=new HashSet<>();
        boolean immediate=false;
        for(Rule r:list) {
            if(r.id.isEmpty())r.id=UUID.randomUUID().toString();
            check(ids.add(r.id),"중복 규칙을 확인하세요.");r.validate();
            if(r.enabled&&r.immediate) {
                check(engine.vault.saved(),"먼저 관리 계정을 인증하세요.");
                immediate=true;
            }
        }
        Runnable save=()->{
            engine.prefs.edit().putString("rules",JSON.toJson(list)).apply();
            engine.invalidate();saved();
        };
        if(list.length<before.size())ask("규칙 삭제","선택한 규칙을 삭제할까요?","삭제",save);
        else if(immediate)ask("즉시 처리 사용","활성화한 즉시 처리 규칙은 일치하는 새 글과 댓글에 추가 확인 없이 적용됩니다. 비회원 차단은 IP에 적용됩니다. 규칙과 우선순위를 확인하세요.","저장",save);
        else save.run();
    }
    private void schedules(JsonObject m){
        Schedule[] list=JSON.fromJson(m.get("list"),Schedule[].class);
        List<Schedule> old=engine.schedules();Set<Long> ids=new HashSet<>();
        for(Schedule t:list) {
            t.validate();check(ids.add(t.post),"이미 예약된 글입니다. 기존 예약을 편집하세요.");
            if(t.enabled)check(engine.vault.saved(),"먼저 관리 계정을 인증하세요.");
            t.created=System.currentTimeMillis();
            for(Schedule prev:old)if(prev.post==t.post&&prev.enabled==t.enabled&&prev.slots.equals(t.slots))t.created=prev.created;
        }
        boolean deleting=list.length<old.size();
        ask(deleting?"예약 삭제":"예약 저장",deleting?"선택한 예약을 삭제할까요?":"지정한 한국 시각에 매일 자동으로 끌올합니다. 감시를 중단해도 예약은 별도로 작동합니다.",
          deleting?"삭제":"저장",()->{
            engine.prefs.edit().putString("times",JSON.toJson(list)).apply();ScheduleJob.plan(engine);saved();
          });
    }
    private boolean inFlight;
    private void manual(JsonObject m){
        check(!inFlight,"대상을 확인하고 있습니다.");
        long pid=num(val(m,"post")),cid=num(val(m,"comment"));
        check(pid>0 && (cid>0 || (cid==0 && m.get("comment").getAsJsonPrimitive().isNumber())),"글번호와 댓글 번호를 확인하세요.");
        Plan plan=JSON.fromJson(m.get("plan"),Plan.class);plan.validate(cid>0);
        int token=engine.epoch;
        inFlight=true;toast("게시물과 관리 권한을 확인하고 있습니다.");
        engine.worker.execute(()->{
            try{
                Gallery g=engine.authorized();g.wire.verify();
                Post p=g.load(pid);Item i=g.target(p,cid);
                String option=Gallery.preflight(p,i,plan);
                String text=i.reply()?i.body:i.title;
                String details=i.label()+"\n"+i.nick+"\n"+text.substring(0,Math.min(120,text.length()))+
                        "\n\n"+plan.label()+" "+option+(!i.ip.isEmpty()&&plan.action.blocks()?"\n비회원 IP에 적용됩니다.":"");
                runOnUiThread(()->{
                    inFlight=false;
                    ask("관리 작업 확인",details,"실행",()->{
                        saved();
                        engine.worker.execute(()->engine.run(i,plan,"직접 관리","manual/"+UUID.randomUUID(),()->token==engine.epoch,false));
                    });
                });
            }catch(Exception e){engine.manager=null;runOnUiThread(()->{inFlight=false;toast(message(e));});}
        });
    }
    private void login(){
        check(!inFlight,"진행 중인 작업을 기다려 주세요.");
        LinearLayout form=new LinearLayout(this);form.setOrientation(LinearLayout.VERTICAL);
        int pad=(int)(24*getResources().getDisplayMetrics().density);form.setPadding(pad,pad/2,pad,0);
        form.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO_EXCLUDE_DESCENDANTS);
        TextView hint=new TextView(this);
        hint.setText("로그인은 선택 사항이며 권장하지 않습니다. 롭갤 관리 권한을 확인한 계정만 이 기기에 암호화해 저장합니다.");
        EditText uid=new EditText(this),pw=new EditText(this);
        uid.setHint("식별 코드");pw.setHint("비밀번호");uid.setSingleLine();pw.setSingleLine();
        uid.setInputType(InputType.TYPE_CLASS_TEXT|InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        pw.setInputType(InputType.TYPE_CLASS_TEXT|InputType.TYPE_TEXT_VARIATION_PASSWORD);
        uid.setSaveEnabled(false);pw.setSaveEnabled(false);
        form.addView(hint);form.addView(uid);form.addView(pw);
        AlertDialog dlg=new AlertDialog.Builder(this).setTitle("관리 계정 인증").setView(form)
            .setNegativeButton("취소",null).setPositiveButton("권한 확인",null).create();
        dlg.getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        dlg.setOnDismissListener(x->{uid.setText("");pw.setText("");});
        dlg.setOnShowListener(x->dlg.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v->{
            String id=uid.getText().toString().trim(),password=pw.getText().toString();
            if(!UID.matcher(id).matches()||password.isEmpty()){hint.setText("식별 코드와 비밀번호를 입력하세요.");return;}
            dlg.dismiss();inFlight=true;toast("롭갤 관리 권한을 확인하고 있습니다.");
            engine.worker.execute(()->{
                String result;
                try {engine.authenticate(id,password);result="계정 인증과 권한 확인을 마쳤습니다.";}
                catch(Exception e){result=message(e);}
                String output=result;
                runOnUiThread(()->{inFlight=false;toast(output);redraw();});
            });
        }));
        dlg.show();
    }
}
