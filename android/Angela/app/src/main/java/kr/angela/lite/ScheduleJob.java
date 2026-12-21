package kr.angela.lite;

import android.app.job.*;
import android.content.ComponentName;
import java.util.concurrent.atomic.AtomicBoolean;

/** One persisted job for the next half-hour slot, shared by all posts. */
public final class ScheduleJob extends JobService {
    static final int JOB=3705;
    static void plan(Engine e){
        JobScheduler scheduler=e.ctx.getSystemService(JobScheduler.class);
        long now=System.currentTimeMillis(),next=e.nextTime(e.schedules(),now);
        if(!e.background()||next==Long.MAX_VALUE){scheduler.cancel(JOB);return;}
        long wait=Math.max(1000,next-now);
        JobInfo job=new JobInfo.Builder(JOB,new ComponentName(e.ctx,ScheduleJob.class))
            .setMinimumLatency(wait).setOverrideDeadline(wait+60000L)
            .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY).setPersisted(true).build();
        if(scheduler.schedule(job)!=JobScheduler.RESULT_SUCCESS)e.log(null,"예약 대기 실패","기기의 백그라운드 설정을 확인하세요.",false,false);
    }
    private volatile AtomicBoolean current;
    @Override public boolean onStartJob(JobParameters params) {
        Engine e=Engine.get(this);
        AtomicBoolean live=new AtomicBoolean(true);current=live;
        e.worker.execute(()->{
            try{e.processSchedules(()->live.get()&&e.background());}
            finally{
                new android.os.Handler(getMainLooper()).post(()->{
                    if(live.compareAndSet(true,false)){jobFinished(params,false);plan(e);}
                });
            }
        });
        return true;
    }
    @Override public boolean onStopJob(JobParameters params){
        if(current!=null)current.set(false);
        return true;
    }
}
