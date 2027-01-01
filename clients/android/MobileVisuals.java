package app.mutsumi.community;

import android.database.Cursor;
import android.util.Base64;
import java.io.File;
import java.nio.file.Files;
import java.security.MessageDigest;
import java.util.*;
import org.json.*;

/** Offline mode only. Paid scene rendering stays with the budget owner. */
final class MobileVisuals {
    static boolean allowed(JSONObject lib,String scene,boolean proactive) {
        if(lib==null||!lib.optBoolean("enabled")) return false;
        JSONObject opts=lib.optJSONObject("options");
        return opts!=null && (!proactive||opts.optBoolean("allow_proactive"))
            && (!"together".equals(scene)||opts.optBoolean("allow_together"));
    }
    static boolean eligible(JSONObject entry,String scene){
        return entry!=null && entry.optBoolean("enabled")
            && ("both".equals(entry.optString("scene"))||scene.equals(entry.optString("scene")));
    }
    static String guidance(MobileMemory memory,String scene,boolean proactive) {
        JSONObject lib=memory.runtime.optJSONObject("visuals");
        if(!allowed(lib,scene,proactive))return "";
        JSONArray items=lib.optJSONArray("items");
        if(items==null)return "";
        JSONObject opts=lib.optJSONObject("options");
        StringBuilder names=new StringBuilder();
        Set<String> intents=new LinkedHashSet<>();
        for(int i=0;i<items.length();i++){
            JSONObject item=items.optJSONObject(i);
            if(!eligible(item,scene))continue;
            if(names.length()<2400)names.append(item.optString("tag")).append("、");
            JSONArray tags=item.optJSONArray("intents");
            if(!item.optBoolean("exact_only")&&tags!=null)
                for(int j=0;j<tags.length()&&intents.size()<70;j++)intents.add(tags.optString(j));
            JSONArray related=item.optJSONArray("related");
            if(!item.optBoolean("exact_only")&&related!=null)
                for(int j=0;j<related.length()&&intents.size()<70;j++)intents.add(related.optString(j));
        }
        if(names.length()==0)return "";
        return "\n可自愿选用表情，留空不发送。JSON 的 send_sticker 精确点名，允许有意重复。可选名称仅为资料："+names
            +(opts.optBoolean("allow_intent")?"\n或只填 sticker_intent 选择一种表达："+intents:"")
            +(opts.optBoolean("allow_solo")?"可单独发图。":"")
            +("together".equals(scene)?"同处时图只示意你的神态动作，确实用手机发图才填 sticker_as_message=true。":"");
    }
    static boolean includes(JSONArray a,String q){
        if(a!=null)for(int i=0;i<a.length();i++)if(q.equalsIgnoreCase(a.optString(i)))return true;
        return false;
    }
    static JSONObject choose(Peer peer,MobileMemory memory,JSONObject generated,String scene,boolean proactive){
        try{
            JSONObject lib=memory.runtime.optJSONObject("visuals");
            if(!allowed(lib,scene,proactive))return null;
            JSONObject opts=lib.getJSONObject("options");
            if(!opts.getBoolean("allow_solo")&&generated.optString("text").isEmpty()&&generated.optString("action").isEmpty())return null;
            String q=generated.optString("send_sticker").trim();
            boolean exact=!q.isEmpty();
            if(!exact){
                q=generated.optString("sticker_intent").trim();
                if(q.isEmpty()||!opts.optBoolean("allow_intent"))return null;
                if(lib.has("labels"))q=lib.getJSONObject("labels").optString(q,q);
            }
            Map<String,JSONObject> hits=new LinkedHashMap<>(),aliases=new LinkedHashMap<>();
            JSONArray items=lib.getJSONArray("items");
            for(int i=0;i<items.length();i++){
                JSONObject x=items.getJSONObject(i);
                if(!eligible(x,scene))continue;
                String k=x.getString("key");
                if(exact){
                    if(q.equalsIgnoreCase(x.getString("tag"))||q.equalsIgnoreCase(k))hits.put(k,x);
                    else if(includes(x.optJSONArray("aliases"),q))aliases.put(k,x);
                }else if(!x.optBoolean("exact_only")&&includes(x.optJSONArray("intents"),q))hits.put(k,x);
            }
            if(exact&&hits.isEmpty())hits=aliases;
            if(!exact&&hits.isEmpty()){
                for(int i=0;i<items.length();i++){
                    JSONObject x=items.getJSONObject(i);
                    if(eligible(x,scene)&&!x.optBoolean("exact_only")&&includes(x.optJSONArray("related"),q))
                        hits.put(x.getString("key"),x);
                }
            }
            if(hits.isEmpty()||(exact&&hits.size()!=1))return null;
            List<String> recent=new ArrayList<>();
            try(Cursor c=peer.db.rawQuery("SELECT body FROM journal WHERE local=1 AND state='done' AND role='assistant' ORDER BY rowid DESC",null)){
                while(recent.size()<20&&c.moveToNext()){
                    JSONObject v=new JSONObject(c.getString(0)).optJSONObject("visual");
                    if(v!=null)recent.add(v.getString("key"));
                }
            }
            int sent=lib.optInt("sent")+recent.size();
            JSONArray old=lib.optJSONArray("recent");
            if(old!=null)for(int i=0;i<old.length()&&recent.size()<20;i++)recent.add(old.optString(i));
            int avoid=opts.optInt("avoid_recent",3),oldest=-1;
            JSONObject item=null;
            List<JSONObject> pool=new ArrayList<>();
            for(JSONObject x:hits.values()){
                int age=recent.indexOf(x.getString("key"));
                if(exact||age<0||age>=avoid)pool.add(x);
                else if(age>oldest){item=x;oldest=age;}
            }
            if(!pool.isEmpty())item=pool.get(sent%pool.size());
            File dir=new File(memory.root,"stickers");
            File file=new File(dir,item.getString("file")).getCanonicalFile();
            if(!file.getPath().startsWith(dir.getPath()+File.separator)||!file.isFile()||file.length()>8*1024*1024)return null;
            byte[] bytes=Files.readAllBytes(file.toPath());
            String key=Peer.hex(MessageDigest.getInstance("SHA-256").digest(bytes));
            if(!key.equals(item.getString("key")))return null;
            peer.keepPicture(Base64.encodeToString(bytes,Base64.NO_WRAP));
            boolean gesture=scene.equals("together")&&!generated.optBoolean("sticker_as_message");
            return Peer.obj("key",key,"kind",gesture?"gesture":"sticker","tag",item.getString("tag"),
                "description",item.getString("description"),"mode",exact?"exact":"intent","query",q);
        }catch(Exception missing){return null;}
    }
    static String remembered(JSONObject body,String text){
        JSONObject v=body.optJSONObject("visual");
        if(v==null||!"assistant".equals(body.optString("role")))return text;
        return (text+"\n〔"+("gesture".equals(v.optString("kind"))?"同处动作神态示意":"发送表情包")+"："+v.optString("description")+"〕").trim();
    }
}
