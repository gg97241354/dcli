package kr.angela.lite;

import static kr.angela.lite.Core.*;
import static kr.angela.lite.Pages.*;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.util.*;
import java.util.regex.Pattern;
import com.google.gson.Gson;

final class History {
    int format=1;
    String gallery=HISTORY;
    long last,updated;
    int resume=1;
    long nextAnchor;
    Set<String> hashes=new HashSet<>();
    static History parse(InputStream input)throws IOException {
        String json=Wire.read(input,16*1024*1024);
        check(json.contains("\"format\"") && json.contains("\"gallery\"") && json.contains("\"hashes\""),"대조 파일 형식을 확인하세요.");
        History h=new Gson().fromJson(json,History.class);
        Pattern hash=Pattern.compile("[0-9a-f]{64}");
        check(h!=null&&h.format==1&&HISTORY.equals(h.gallery)&&h.last>0&&h.last<1_000_000_000_000L
                &&h.hashes!=null&&!h.hashes.isEmpty()&&h.hashes.size()<=240000&&h.resume>=1&&h.resume<100000
                &&h.hashes.stream().allMatch(v->v!=null&&hash.matcher(v).matches()),"승리의 니케 대조 파일이 아닙니다.");
        return h;
    }
    byte[] bytes(){return new Gson().toJson(this).getBytes(StandardCharsets.UTF_8);}
    Boolean has(Item i) {
        if(i.uid.isEmpty()||hashes.isEmpty())return null;
        if(hashes.contains(digest(i.uid)))return true;
        return resume==1 ? Boolean.FALSE:null;
    }
    History update(Gallery reader)throws IOException {
        History h=new History();
        h.hashes.addAll(hashes);h.last=last;h.nextAnchor=nextAnchor;
        int start=Math.max(1,resume-1);
        long prev=Long.MAX_VALUE;
        for(int page=start;page<start+20;page++) {
            List<Row> rows=reader.list(page,true);
            long low=Long.MAX_VALUE;
            for(Row row:rows){
                low=Math.min(low,row.post);
                if(resume==1)h.nextAnchor=Math.max(h.nextAnchor,row.post);
                if(UID.matcher(row.uid).matches())h.hashes.add(digest(row.uid));
            }
            check(low<prev,"같은 목록이 반복되어 갱신을 중단했습니다.");
            prev=low;
            if(low<=last || rows.size()<10 || (last==0 && page>=3)){
                h.resume=1;h.last=h.nextAnchor;h.nextAnchor=0;break;
            }
            h.resume=page+1;
        }
        check(!h.hashes.isEmpty() && h.hashes.size()<=240000,"대조 파일 크기를 확인하세요.");
        h.updated=System.currentTimeMillis();
        return h;
    }
}
