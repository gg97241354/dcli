package kr.angela.lite;

import android.app.*;
import android.content.*;
import android.os.Build;
import static android.app.NotificationManager.*;

final class Alerts {
    static final String RUN="watch", EVENTS="events";
    static final int SERVICE=31;
    final Context ctx;
    final NotificationManager mgr;
    Alerts(Context c){
        ctx=c;mgr=c.getSystemService(NotificationManager.class);
        mgr.createNotificationChannel(new NotificationChannel(RUN,"백그라운드 감시",IMPORTANCE_LOW));
        mgr.createNotificationChannel(new NotificationChannel(EVENTS,"규칙 감지와 처리 결과",IMPORTANCE_DEFAULT));
    }
    boolean enabled(){return mgr.areNotificationsEnabled() && mgr.getNotificationChannel(EVENTS).getImportance()!=IMPORTANCE_NONE;}
    Notification.Builder base(String channel,String title,String body) {
        PendingIntent open=PendingIntent.getActivity(ctx,0,new Intent(ctx,MainActivity.class)
                .setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP|Intent.FLAG_ACTIVITY_CLEAR_TOP),PendingIntent.FLAG_IMMUTABLE);
        return new Notification.Builder(ctx,channel).setSmallIcon(R.drawable.notify).setContentTitle(title)
            .setColor(0xff295bcc).setContentText(body).setContentIntent(open)
            .setVisibility(Notification.VISIBILITY_PRIVATE).setAutoCancel(true);
    }
    Notification service(){
        PendingIntent stop=PendingIntent.getService(ctx,1,new Intent(ctx,WatchService.class).setAction("stop"),PendingIntent.FLAG_IMMUTABLE);
        return base(RUN,"앤젤라 감시 중","로보토미 코퍼레이션 갤러리").setOngoing(true).setAutoCancel(false)
            .addAction(new Notification.Action.Builder(null,"감시 중지",stop).build()).build();
    }
    void post(String title,String body) {
        if(enabled())try {
            mgr.notify(1000+(int)(System.currentTimeMillis()%1000000),base(EVENTS,title,body)
                .setStyle(new Notification.BigTextStyle().bigText(body)).build());
        } catch(SecurityException ignored){}
    }
}
