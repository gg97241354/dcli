package kr.angela.lite;

import static kr.angela.lite.Core.*;
import android.content.*;
import android.security.keystore.*;
import android.util.Base64;
import java.security.KeyStore;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import javax.crypto.*;
import javax.crypto.spec.GCMParameterSpec;

final class Vault {
    private static final String ALIAS="angela.manager.v1", PROVIDER="AndroidKeyStore";
    private final SharedPreferences prefs;
    Vault(Context c){prefs=c.getSharedPreferences("vault",Context.MODE_PRIVATE);}
    boolean saved(){return prefs.contains("box");}
    private static KeyStore store()throws Exception{
        KeyStore s=KeyStore.getInstance(PROVIDER);s.load(null);return s;
    }
    private static SecretKey key(boolean create)throws Exception{
        SecretKey k=(SecretKey)store().getKey(ALIAS,null);
        if(k==null&&create) {
            KeyGenerator g=KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES,PROVIDER);
            g.init(new KeyGenParameterSpec.Builder(ALIAS,KeyProperties.PURPOSE_ENCRYPT|KeyProperties.PURPOSE_DECRYPT)
                .setKeySize(256).setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).setRandomizedEncryptionRequired(true).build());
            return g.generateKey();
        }
        check(k!=null,"저장된 키가 없습니다. 다시 인증하세요.");return k;
    }
    synchronized void save(String uid,String pw)throws Exception{
        byte[] clear=(uid+"\n"+pw).getBytes(StandardCharsets.UTF_8);
        try {
            Cipher c=Cipher.getInstance("AES/GCM/NoPadding");c.init(Cipher.ENCRYPT_MODE,key(true));
            c.updateAAD(GALLERY.getBytes(StandardCharsets.UTF_8));
            String box=Base64.encodeToString(c.getIV(),Base64.NO_WRAP)+"."+Base64.encodeToString(c.doFinal(clear),Base64.NO_WRAP);
            check(prefs.edit().putString("box",box).commit(),"인증 정보 저장에 실패했습니다.");
        } finally {Arrays.fill(clear,(byte)0);}
    }
    synchronized String[] read()throws Exception{
        check(saved(),"관리자 계정을 인증하세요.");
        String[] box=prefs.getString("box","").split("\\.");
        Cipher c=Cipher.getInstance("AES/GCM/NoPadding");
        c.init(Cipher.DECRYPT_MODE,key(false),new GCMParameterSpec(128,Base64.decode(box[0],Base64.NO_WRAP)));
        c.updateAAD(GALLERY.getBytes(StandardCharsets.UTF_8));
        byte[] clear=c.doFinal(Base64.decode(box[1],Base64.NO_WRAP));
        try{return new String(clear,StandardCharsets.UTF_8).split("\n",2);}
        finally{Arrays.fill(clear,(byte)0);}
    }
    synchronized void forget()throws Exception{
        boolean removed=prefs.edit().clear().commit();store().deleteEntry(ALIAS);
        check(removed,"기기 저장소를 확인하세요.");
    }
}
