package kr.angela.lite;

import static kr.angela.lite.Core.*;
import static kr.angela.lite.Pages.*;
import java.io.IOException;
import java.util.*;
import java.util.function.BooleanSupplier;

/** One session starts at the current listing. The cursor only moves after a complete read. */
final class Scanner {
    interface Sink { void examine(Item item); }
    static final class Mark {
        int count;
        long comment;
        Mark(int count){this.count=count;}
    }
    final LinkedHashMap<Long,Mark> marks=new LinkedHashMap<>();
    final Set<Long> sent=new HashSet<>();
    long highest;
    boolean initial=true;
    int rotate;
    int cycle(Gallery reader,List<Rule> rules,BooleanSupplier active,Sink sink)throws IOException {
        boolean posts=rules.stream().anyMatch(r->r.accepts(false)), comments=rules.stream().anyMatch(r->r.accepts(true));
        if(!posts&&!comments)return 0;
        List<Row> rows=new ArrayList<>(reader.list(1,false));
        Set<Long> ids=new HashSet<>();
        for(Row row:rows)ids.add(row.post);
        long max=rows.stream().mapToLong(r->r.post).max().orElse(0);
        if(initial){
            for(Row r:rows)marks.put(r.post,new Mark(r.count));
            highest=max;initial=false;
            return 0;
        }
        // Catch a burst on adjacent pages without acting on a whole pre-existing gallery.
        for(int page=2;page<=4 && rows.stream().noneMatch(r->r.post<=highest);page++){
            if(!active.getAsBoolean())return 0;
            int before=rows.size();
            for(Row r:reader.list(page,false))if(ids.add(r.post))rows.add(r);
            if(rows.size()==before)break;
        }
        rows.sort(Comparator.comparingLong(r->r.post));
        long checkAgain=-1;
        if(comments && ++rotate%6==0) {
            List<Row> nonempty=new ArrayList<>();
            for(Row r:rows)if(r.count>0)nonempty.add(r);
            if(!nonempty.isEmpty())checkAgain=nonempty.get((rotate/6-1)%nonempty.size()).post;
        }
        int visited=0;
        for(Row row:rows){
            if(!active.getAsBoolean())return visited;
            boolean fresh=row.post>highest;
            Mark mark=marks.get(row.post);
            if(mark==null) {
                mark=new Mark(fresh?0:row.count);
                marks.put(row.post,mark);
            }
            boolean need=comments && row.count!=0 && (row.count!=mark.count || row.post==checkAgain || fresh);
            if(!need && (!fresh||!posts||sent.contains(row.post))){
                mark.count=row.count;continue;
            }
            Post p;
            try { p=reader.load(row.post); }
            catch(Wire.Gone gone){sent.add(row.post);continue;}
            if(!active.getAsBoolean())return visited;
            if(p.item.head<0 && row.head>=0 && row.subject.equals(p.subject))p.item.head=row.head;
            if(fresh&&posts&&sent.add(row.post)){
                sink.examine(p.item);visited++;
            }
            if(need&&active.getAsBoolean()){
                int delta=mark.count<0?0:Math.max(0,row.count-mark.count);
                List<Item> replies=reader.replies(p, Math.max(1,delta),0);
                if(replies.isEmpty()&&row.count>0)continue;
                int limit=mark.comment>0?replies.size():Math.min(replies.size(),delta);
                for(int n=limit-1;n>=0;n--) {
                    if(!active.getAsBoolean())return visited;
                    Item i=replies.get(n);
                    if(i.comment<=mark.comment)continue;
                    sink.examine(i);visited++;mark.comment=i.comment;
                }
                if(!replies.isEmpty())mark.comment=Math.max(mark.comment,replies.get(0).comment);
            }
            mark.count=row.count;
        }
        highest=Math.max(max,highest);sent.clear();
        while(marks.size()>500)marks.remove(marks.keySet().iterator().next());
        return visited;
    }
}
