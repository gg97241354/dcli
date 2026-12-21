package kr.angela.lite;

import static kr.angela.lite.Core.*;
import static org.junit.Assert.*;
import static kr.angela.lite.Pages.*;
import static kr.angela.lite.Core.Kind.*;
import org.junit.Test;
import java.util.*;
import java.time.*;
import java.io.*;
import com.google.gson.Gson;

public class CoreTest {
    static class Data implements Facts {
        int reads;
        Long total=200L;
        public Long total(Item i){reads++;return total;}
        public Boolean history(Item i){return i.uid.equals("member");}
        public Boolean hasIcon(Item i,Set<String> ids){return !Collections.disjoint(i.icons,ids);}
    }
    private final Data data=new Data();
    private final Item i=new Item();
    { i.post=123;i.title="Welcome 공략";i.body="추천 내용";i.uid="member";i.nick="파랑";i.head=7;i.hasMedia=true;i.icons.add("3"); }
    private void both(Kind k,String v,int expected){
        Condition c=new Condition(k,v);c.validate(0);
        assertEquals(k.label,expected,c.evaluate(i,data));c.positive=false;
        assertEquals(k.label,expected==UNKNOWN?UNKNOWN:1-expected,c.evaluate(i,data));
    }
    @Test public void posts(){
        both(TITLE,"WeLcome",YES);both(BODY,"추천",YES);both(EITHER,"공략",YES);
        both(EITHER,"추천",YES);both(HEAD,"7",YES);both(MEDIA,"",YES);
        both(OVER,"200",NO);both(AT_MOST,"200",YES);both(HISTORY_ID,"",YES);
        both(GUEST,"",NO);both(ICON,"2, 3",YES);both(NICK,"노랑",NO);
    }
    @Test public void replies(){
        i.comment=55;both(TITLE,"공략",UNKNOWN);both(BODY,"추천",YES);
        both(NICK,"파랑",YES);both(HISTORY_ID,"",YES);both(ICON,"3",YES);both(OVER,"199",YES);both(GUEST,"",NO);
        Condition c=new Condition(BODY,"추천");c.exact=true;assertEquals(NO,c.evaluate(i,data));
    }
    @Test public void unknownIsNotFalse(){
        i.head=-1;both(HEAD,"0",UNKNOWN);data.total=null;both(AT_MOST,"100",UNKNOWN);
        i.uid="";both(HISTORY_ID,"",UNKNOWN);both(GUEST,"",UNKNOWN);
        i.ip="1.2";both(GUEST,"",YES);both(LOCAL,"",UNKNOWN);both(FOREIGN,"",UNKNOWN);
        i.network=2;both(FOREIGN,"",YES);both(LOCAL,"",NO);
    }
    @Test public void priorityAndShortCircuit(){
        Rule r=new Rule();r.name="test";r.conditions.add(new Condition(OVER,"10"));
        r.conditions.add(new Condition(TITLE,"absent"));r.validate();
        assertEquals(NO,r.evaluate(i,data));assertEquals(0,data.reads);
        r.all=false;assertEquals(YES,r.evaluate(i,data));assertEquals(1,data.reads);
        r.enabled=false;assertEquals(NO,r.evaluate(i,data));
        r.scope=2;assertThrows(Problem.class,r::validate);
    }
    @Test public void emptyAndInvalid(){
        Rule r=new Rule();r.name="x";assertThrows(Problem.class,r::validate);
        assertThrows(Problem.class,()->new Condition(TITLE,"  ").validate(0));
        assertThrows(Problem.class,()->new Condition(ICON,"*,50").validate(0));
        Rule d=defaults().get(0);d.validate();assertFalse(d.immediate);
    }
    @Test public void allTimes(){
        Schedule s=new Schedule();s.post=23;
        for(int n:new int[]{0,6,16,26,38,46})s.slots.add(n);s.validate();
        long before=ZonedDateTime.of(2026,12,21,23,59,0,0,ZONE).toInstant().toEpochMilli();
        long midnight=s.next(before);assertEquals(60000,midnight-before);
        assertEquals(midnight,s.due(midnight+1));assertEquals(-1,s.due(midnight+16*60000));
        s.created=midnight+2;assertEquals(-1,s.due(midnight+10));
        assertEquals("00:00",Schedule.slot(0));assertEquals("23:30",Schedule.slot(47));
        s.slots.add(1);assertThrows(Problem.class,s::validate);
    }
    @Test public void index()throws Exception{
        History h=new History();assertNull(h.has(i));
        h.hashes.add(digest("member"));h.last=1;
        assertTrue(History.parse(new ByteArrayInputStream(h.bytes())).has(i));
        assertFalse(new String(h.bytes()).contains("member"));
        i.uid="other";assertFalse(h.has(i));h.resume=8;assertNull(h.has(i));
        assertThrows(Problem.class,()->History.parse(new ByteArrayInputStream("{}".getBytes())));
    }
    @Test public void galleryCursor() throws Exception {
        Gallery reader=new Gallery(null,null,null){
            @Override List<Row> list(int page,boolean history){
                List<Row> out=new ArrayList<>();
                for(int n=0;n<50;n++){
                    Row r=new Row();r.uid="member";r.post=4500-(page-1)*50-n;out.add(r);
                }
                return out;
            }
        };
        History h=new History();h.last=3000;h.hashes.add(digest("old"));
        History h1=h.update(reader);assertEquals(21,h1.resume);assertEquals(3000,h1.last);
        History h2=h1.update(reader);assertEquals(1,h2.resume);assertEquals(4500,h2.last);assertEquals(2,h2.hashes.size());
    }
    @Test public void bridgeNumbers(){
        Schedule t=new Gson().fromJson("{\"post\":\"534\",\"slots\":[0,5,12]}",Schedule.class);
        t.validate();assertEquals(534,t.post);
    }
    static class Fake extends Gallery {
        List<Row> rows=new ArrayList<>();int loads;long newest=420;
        Fake(){super(null,null,null);add(10,12);}
        void add(int post,int count){Row r=new Row();r.post=post;r.count=count;r.subject="";rows.add(r);}
        @Override List<Row> list(int n,boolean history){return rows;}
        @Override Post load(long id){loads++;Post p=new Post();p.item=new Item();p.item.post=id;p.item.uid="member";return p;}
        @Override List<Item> replies(Post p,int needed,long target){
            List<Item> out=new ArrayList<>();
            for(int n=0;n<12;n++){Item i=new Item();i.post=p.item.post;i.comment=newest-n;out.add(i);}return out;
        }
    }
    @Test public void scanner()throws Exception{
        Scanner scan=new Scanner();Fake f=new Fake();List<String> ids=new ArrayList<>();
        Scanner.Sink sink=i->ids.add(i.key());
        scan.cycle(f,defaults(),()->true,sink);scan.cycle(f,defaults(),()->true,sink);assertEquals(0,f.loads);
        f.rows.get(0).count=14;f.add(11,0);scan.cycle(f,defaults(),()->true,sink);
        assertEquals(Arrays.asList("10/419","10/420","11/0"),ids);
        scan.cycle(f,defaults(),()->true,sink);assertEquals(3,ids.size());
        f.rows.get(0).count=15;f.newest=421;scan.cycle(f,defaults(),()->true,sink);assertEquals("10/421",ids.get(3));
        f.add(12,0);scan.cycle(f,defaults(),()->false,sink);assertEquals(4,ids.size());
    }
}
