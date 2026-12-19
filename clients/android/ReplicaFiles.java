package app.mutsumi.community;

import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.security.MessageDigest;
import java.util.*;
import org.json.*;

final class ReplicaFiles {
    static final int BLOCK = 1024*1024;
    private static String quoted(String s) {
        StringBuilder out=new StringBuilder("\"");
        for(int i=0;i<s.length();i++){
            char c=s.charAt(i);
            switch(c){
                case '"':case '\\':out.append('\\').append(c);break;
                case '\b':out.append("\\b");break;case '\f':out.append("\\f");break;
                case '\n':out.append("\\n");break;case '\r':out.append("\\r");break;case '\t':out.append("\\t");break;
                default:if(c<32)out.append(String.format(Locale.ROOT,"\\u%04x",(int)c));else out.append(c);
            }
        }
        return out.append('"').toString();
    }
    private static int compareNames(String a,String b){
        int i=0,j=0;
        while(i<a.length()&&j<b.length()){
            int ac=a.codePointAt(i),bc=b.codePointAt(j);if(ac!=bc)return Integer.compare(ac,bc);
            i+=Character.charCount(ac);j+=Character.charCount(bc);
        }
        return Integer.compare(a.length()-i,b.length()-j);
    }
    static void verify(JSONObject files,String expected)throws Exception{
        List<String> names=new ArrayList<>();files.keys().forEachRemaining(names::add);names.sort(ReplicaFiles::compareNames);
        StringBuilder canonical=new StringBuilder("{");
        for(String name:names){
            if(canonical.length()>1)canonical.append(',');
            JSONObject entry=files.getJSONObject(name);
            canonical.append(quoted(name)).append(":{");
            if(entry.has("expires"))canonical.append("\"expires\":").append(entry.getLong("expires")).append(',');
            canonical.append("\"parts\":[");
            long size=entry.getLong("size");JSONArray parts=entry.getJSONArray("parts");
            if(size<0||parts.length()!=(size==0?0:1+(size-1)/BLOCK))throw new IOException("快照文件分块数不符");
            for(int i=0;i<parts.length();i++){
                String hash=parts.getString(i);
                if(!hash.matches("[0-9a-f]{64}"))throw new IOException("快照分块摘要无效");
                if(i>0)canonical.append(',');
                canonical.append(quoted(hash));
            }
            canonical.append("],\"size\":").append(size).append('}');
        }
        String hash=Peer.hex(MessageDigest.getInstance("SHA-256").digest(canonical.append('}').toString().getBytes(StandardCharsets.UTF_8)));
        if(!hash.equals(expected))throw new IOException("整份同步清单校验失败，继续保留原档案");
    }
    static long missingDownload(JSONObject files,File chunks)throws Exception{
        Set<String> seen=new HashSet<>();long missing=0;
        for(Iterator<String> it=files.keys();it.hasNext();){
            JSONObject entry=files.getJSONObject(it.next());if(Peer.expired(entry))continue;
            JSONArray parts=entry.getJSONArray("parts");long left=entry.getLong("size");
            for(int i=0;i<parts.length();i++){
                String hash=parts.getString(i);long size=Math.min(left,BLOCK);left-=size;
                if(seen.add(hash)&&new File(chunks,hash).length()!=size)missing+=size;
            }
        }
        return missing;
    }
    static boolean reuse(File previous,File dest,JSONObject old,JSONObject entry)throws Exception{
        if(old==null||!previous.isFile()||previous.length()!=entry.getLong("size")||
            !old.getJSONArray("parts").toString().equals(entry.getJSONArray("parts").toString()))return false;
        if(dest.equals(previous))return false;
        if(dest.exists())return false;
        JSONArray parts=entry.getJSONArray("parts");
        try(DataInputStream in=new DataInputStream(new BufferedInputStream(new FileInputStream(previous)))){
            long left=previous.length();byte[] block=new byte[(int)Math.min(left,BLOCK)];
            MessageDigest sha=MessageDigest.getInstance("SHA-256");
            for(int i=0;i<parts.length();i++){
                int length=(int)Math.min(left,BLOCK);in.readFully(block,0,length);
                sha.update(block,0,length);
                if(!Peer.hex(sha.digest()).equals(parts.getString(i)))return false;
                left-=length;
            }
            if(left!=0||in.read()!=-1)return false;
        }catch(IOException unavailable){return false;}
        try{android.system.Os.link(previous.getPath(),dest.getPath());return true;}
        catch(android.system.ErrnoException unavailable){return false;}
    }
}
