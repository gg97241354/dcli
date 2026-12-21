package kr.angela.lite;

import android.content.*;
import android.database.sqlite.*;
import static kr.angela.lite.Core.*;
import java.util.*;

final class Ledger extends SQLiteOpenHelper {
    Ledger(Context c){super(c,"receipts.db",null,1);}
    @Override public void onCreate(SQLiteDatabase db) {
        db.execSQL("CREATE TABLE dispatched(id TEXT PRIMARY KEY, stamp INTEGER NOT NULL)");
    }
    @Override public void onUpgrade(SQLiteDatabase db,int from,int to){}
    boolean claim(String id) {
        SQLiteDatabase db=getWritableDatabase();
        long now=System.currentTimeMillis();
        db.delete("dispatched","stamp<?",new String[]{String.valueOf(now-35L*86400000L)});
        ContentValues values=new ContentValues();
        values.put("id",sha(id));values.put("stamp",now);
        return db.insertWithOnConflict("dispatched",null,values,SQLiteDatabase.CONFLICT_IGNORE)!=-1;
    }
    boolean has(String id){
        try(android.database.Cursor c=getReadableDatabase().rawQuery("SELECT 1 FROM dispatched WHERE id=?",new String[]{sha(id)})){return c.moveToFirst();}
    }
}
