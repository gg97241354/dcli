package kr.angela.lite;

import android.app.Service;
import android.content.Intent;
import android.os.*;

public final class WatchService extends Service {
    private Engine engine;
    private final Handler handler=new Handler(Looper.getMainLooper());
    private final Runnable timer=new Runnable(){
        public void run(){
            if(!engine.running || !engine.background()){stopSelf();return;}
            engine.checkClock();handler.postDelayed(this,30000);
        }
    };
    @Override public void onCreate(){super.onCreate();engine=Engine.get(this);}
    @Override public int onStartCommand(Intent intent,int flags,int id) {
        if(intent==null||"stop".equals(intent.getAction())||!engine.background()){
            engine.stop();stopSelf();return START_NOT_STICKY;
        }
        startForeground(Alerts.SERVICE,engine.alerts.service());
        engine.service=true;
        if(!engine.running)engine.begin();
        handler.removeCallbacks(timer);handler.post(timer);
        return START_NOT_STICKY;
    }
    @Override public void onTimeout(int id,int type) {
        engine.stop();engine.log(null,"백그라운드 감시 종료","기기의 실행 시간 제한에 도달했습니다. 앱에서 다시 시작하세요.",false,false);
        stopSelf();
    }
    @Override public void onDestroy(){
        handler.removeCallbacks(timer);engine.service=false;
        if(engine.running&&!engine.visible)engine.stop();
        super.onDestroy();
    }
    @Override public IBinder onBind(Intent intent){return null;}
}
