package kr.angela.lite;

public final class Angela extends android.app.Application {
    private Engine engine;
    synchronized Engine engine(){
        if(engine==null)engine=new Engine(this);
        return engine;
    }
}
