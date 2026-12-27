package app.mutsumi.community;

import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import android.database.sqlite.SQLiteException;
import java.io.*;
import java.nio.*;
import java.nio.file.Files;
import java.text.Normalizer;
import java.time.*;
import java.util.*;
import java.util.regex.*;
import org.json.*;

final class MobileMemory implements AutoCloseable {
    final SQLiteDatabase db;
    final JSONObject runtime,params;
    final String world;
    final File root;
    final ZoneId zone;
    private static final Pattern terms=Pattern.compile("[\\u4e00-\\u9fff\\u3040-\\u30ff]+|[A-Za-z0-9_+#]+");
    MobileMemory(File dir)throws Exception{
        root=dir.getCanonicalFile();
        runtime=readJson(new File(dir,"runtime.json"));
        params=runtime.optJSONObject("params")!=null?runtime.getJSONObject("params"):new JSONObject();
        world=readJson(new File(dir,"owner-binding.json")).getString("world_id");
        zone=ZoneId.of(params.optString("timezone","Asia/Shanghai"));
        db=SQLiteDatabase.openDatabase(new File(dir,"mutsumi.db").getPath(),null,SQLiteDatabase.OPEN_READONLY);
    }
    static JSONObject readJson(File file)throws Exception{return file.isFile()?new JSONObject(new String(Files.readAllBytes(file.toPath()),"UTF-8")):new JSONObject();}
    public void close(){db.close();}
    JSONObject contactOpportunity(long now)throws JSONException{
        if(!params.optBoolean("proactive_enabled",true))return null;
        try(Cursor rows=db.rawQuery("SELECT next_at,reason FROM contact_chain WHERE world_id=?"
                +" AND next_at<=? AND lease_until<=? ORDER BY next_at LIMIT 1",
                new String[]{world,Long.toString(now),Long.toString(now)})){
            if(rows.moveToFirst())return Peer.obj("at",rows.getLong(0),"reason",rows.getString(1));
        }catch(SQLiteException missing){return null;}
        return null;
    }
    static Set<String> grams(String text){
        Set<String> result=new LinkedHashSet<>();
        Matcher m=terms.matcher(Normalizer.normalize(text,Normalizer.Form.NFKC).toLowerCase(Locale.ROOT));
        while(m.find()){
            String term=m.group();
            if(term.charAt(0)>127){for(int i=0;i<term.length()-1;i++)result.add(term.substring(i,i+2));}
            else if(term.length()>1)result.add(term);
        }
        return result;
    }
    static double cosine(byte[] blob,double[] query){
        if(query==null||blob==null||query.length*4!=blob.length)return 0;
        FloatBuffer v=ByteBuffer.wrap(blob).order(ByteOrder.LITTLE_ENDIAN).asFloatBuffer();
        double dot=0,n=0,q=0;
        for(double t:query){double x=v.get();dot+=x*t;n+=x*x;q+=t*t;}
        double score=dot/Math.sqrt(n*q);return Double.isFinite(score)?Math.max(0,score):0;
    }
    Map<Long,Double> lexical(String kind,String table,Set<String> words){
        Map<Long,Double> scores=new HashMap<>();
        if(words.isEmpty())return scores;
        List<String> quoted=new ArrayList<>();for(String w:words)quoted.add("\""+w+"\"");
        try(Cursor c=db.rawQuery("SELECT row_id,bm25(search_fts) FROM search_fts WHERE search_fts MATCH ? AND kind=? AND row_id IN (SELECT id FROM "+table+" WHERE world_id=?) ORDER BY 2 LIMIT ?",new String[]{String.join(" OR ",quoted),kind,world,kind.equals("fact")?"80":"40"})){
            if(!c.moveToFirst())return scores;
            double best=c.getDouble(1);c.moveToLast();double span=c.getDouble(1)-best;
            c.moveToPosition(-1);while(c.moveToNext())scores.put(c.getLong(0),1-(c.getDouble(1)-best)/(span==0?1:span));
        }catch(SQLiteException unsupported){return null;} // Some Android SQLite builds omit the FTS5 module.
        return scores;
    }
    static double lexicalFallback(Set<String> words,String query,String text){
        if(words.isEmpty())return !query.isEmpty()&&text.contains(query)?1:0;
        int hits=0;for(String w:words)if(text.contains(w))hits++;
        return (double)hits/words.size();
    }
    double freshness(String value){
        try{
            String iso=value.replace(' ','T');
            Instant at;
            try{at=OffsetDateTime.parse(iso).toInstant();}catch(java.time.format.DateTimeParseException e){at=LocalDateTime.parse(iso).atZone(zone).toInstant();}
            return Math.exp(-Math.max(0,Duration.between(at,Instant.now()).toHours())/720.0);
        }catch(Exception unavailable){return 0;}
    }
    static final class Hit {
        long id;String text;double score;
        Hit(long id,String text,double score){this.id=id;this.text=text;this.score=score;}
    }
    JSONArray search(String query,double[] vector)throws Exception{
        return search(query,vector,false);
    }
    JSONArray search(String query,double[] vector,boolean relevantFactsOnly)throws Exception{
        JSONArray out=new JSONArray();
        Set<String> words=grams(query);
        int remaining=(int)(params.optInt("recall_budget_tokens",1600)*1.5);
        for(String kind:relevantFactsOnly?new String[]{"fact"}:new String[]{"fact","episode"}){
            boolean fact=kind.equals("fact");
            String table=fact?"facts":"episodes";
            Map<Long,Double> ranks=lexical(kind,table,words);
            PriorityQueue<Hit> hits=new PriorityQueue<>(Comparator.comparingDouble(h->h.score));
            String value=fact?"text":"title||' '||summary";
            String sql="SELECT id,"+value+",importance,pinned,created_at,hit_count,"+(vector==null?"NULL":"embedding")+" FROM "+table+" WHERE world_id=? AND archived=0";
            try(Cursor c=db.rawQuery(sql,new String[]{world})){
                while(c.moveToNext()){
                    long id=c.getLong(0);String text=c.getString(1);
                    double lex=(ranks==null||words.isEmpty())?lexicalFallback(words,query,text):ranks.getOrDefault(id,0d);
                    double sem=vector==null?0:cosine(c.getBlob(6),vector);
                    if(relevantFactsOnly&&sem<.57&&lexicalFallback(words,query,text)<=0)continue;
                    if(lex<=0&&sem<=0&&c.getInt(3)==0)continue;
                    double score=relevantFactsOnly?.72*sem+.24*lex+.025*c.getDouble(2)+.015*freshness(c.getString(4))
                        :.35*sem+.20*lex+.20*c.getDouble(2)+.15*freshness(c.getString(4))+.10*Math.min(1,Math.log1p(c.getInt(5))/Math.log(21))+10*c.getInt(3);
                    hits.add(new Hit(id,text,score));if(hits.size()>(relevantFactsOnly?4:fact?6:4))hits.remove();
                }
            }
            List<Hit> sorted=new ArrayList<>(hits);sorted.sort((a,b)->Double.compare(b.score,a.score));
            for(Hit h:sorted){if(remaining<=0)break;String text=h.text.substring(0,Math.min(h.text.length(),remaining));out.put(Peer.obj("kind",kind,"id",h.id,"text",text));remaining-=text.length();}
        }
        return out;
    }
    JSONObject read(String kind,long id)throws Exception{
        return read(kind,id,0);
    }
    JSONObject read(String kind,long id,int offset)throws Exception{
        return read(kind,id,offset,true);
    }
    JSONObject read(String kind,long id,int offset,boolean original)throws Exception{
        boolean episode="episode".equals(kind);
        if(!episode&&!"fact".equals(kind))throw new IOException("记忆类型无效");
        String sql=episode?"SELECT title,summary,day,sensory,raw_archive_ref FROM episodes":"SELECT '',text,created_at FROM facts";
        try(Cursor c=db.rawQuery(sql+" WHERE id=? AND world_id=? AND archived=0",new String[]{Long.toString(id),world})){
            if(c.moveToFirst()){
                JSONObject result=Peer.obj("title",c.getString(0),"text",c.getString(1),"date",c.getString(2));
                if(episode){
                    result.put("sensory",c.getString(3)).put("original_available",!c.getString(4).isEmpty());
                    if(original)appendOriginal(result,id,offset);
                    result.put("detail_source",result.has("original_messages")?"original_record":"memory_summary");
                }
                return result;
            }
        }
        return Peer.obj("found",false);
    }
    void appendOriginal(JSONObject result,long id,int offset)throws Exception{
        String ref;
        try(Cursor c=db.rawQuery("SELECT raw_archive_ref FROM episodes WHERE id=? AND world_id=?",new String[]{Long.toString(id),world})){
            if(!c.moveToFirst()||c.isNull(0)||c.getString(0).isEmpty())return;
            ref=c.getString(0);
        }catch(SQLiteException unavailable){return;}
        File source=new File(root,ref).getCanonicalFile();
        if(!source.toPath().startsWith(new File(root,"archives").toPath())||!source.isFile()){
            result.put("original_status","unavailable");
            return;
        }
        JSONArray rows=new JSONArray();
        try(BufferedReader reader=new BufferedReader(new InputStreamReader(new java.util.zip.GZIPInputStream(new FileInputStream(source)),"UTF-8"))){
            String line;
            int n=0;
            while((line=reader.readLine())!=null){
                if(line.isEmpty())continue;
                if(n++<offset)continue;
                if(rows.length()==30){result.put("next_offset",offset+30);break;}
                rows.put(new JSONObject(line));
            }
        }
        result.put("original_messages",rows);
    }
    JSONObject life()throws Exception{
        ZonedDateTime now=ZonedDateTime.now(zone);String date=now.toLocalDate().toString();
        JSONObject out=Peer.obj("as_of",now.toString());
        try(Cursor c=db.rawQuery("SELECT plan_json FROM life_day_plans WHERE world_id='default' AND date=?",new String[]{date})){
            if(c.moveToFirst()){
                JSONArray phases=new JSONObject(c.getString(0)).optJSONArray("phases");String t=String.format(Locale.ROOT,"%02d:%02d",now.getHour(),now.getMinute());
                if(phases!=null)for(int i=0;i<phases.length();i++){JSONObject p=phases.getJSONObject(i);if(t.compareTo(p.optString("start"))>=0&&t.compareTo(p.optString("end"))<0){out.put("activity",p.optString("event"));out.put("location",p.optString("location"));break;}}
            }
        }
        try(Cursor c=db.rawQuery("SELECT value FROM meta WHERE key=?",new String[]{"companion:"+world})){
            if(c.moveToFirst()){
                JSONObject saved=new JSONObject(c.getString(0));
                JSONObject override=saved.optJSONObject("web_override");
                boolean overrideActive=override!=null && now.isBefore(ZonedDateTime.parse(override.getString("until")));
                if(overrideActive)saved=override;
                String scene=saved.optString("scene",saved.optString("presence","uncertain"));
                JSONObject binding=saved.optJSONObject("binding");
                if(binding!=null&&!binding.optBoolean("active",true))scene="remote";
                if(!overrideActive && binding!=null && "together".equals(scene)){
                    String place=binding.optString("location"), current=out.optString("location");
                    if(!place.isEmpty()&&!current.isEmpty()&&!place.equals(current))scene="remote";
                }
                out.put("scene",scene);
                out.put("proximity",saved.optString("proximity"));
                out.put("override_active",overrideActive);
                if(overrideActive&&!saved.optString("location").isEmpty())out.put("location",saved.getString("location"));
            }
        }catch(SQLiteException unavailable){}
        JSONArray events=new JSONArray();
        try(Cursor c=db.rawQuery("SELECT at,kind,note FROM life_events WHERE substr(at,1,10)=? AND kind IN ('personal_moment','meal_detail','reading_found','practice_started','practice_finished') AND json_extract(details_json,'$.world_id')=? ORDER BY id DESC LIMIT 16",new String[]{date,world})){
            while(c.moveToNext())events.put(Peer.obj("at",c.getString(0),"kind",c.getString(1),"note",c.getString(2)));
        }catch(SQLiteException unavailable){}
        out.put("recorded_events",events);
        return out;
    }
    boolean canShowQuietAction(String scene)throws Exception{
        if(!"together".equals(scene)||!params.optBoolean("contact_gesture_enabled",true))return false;
        String position=life().optString("proximity");
        return "身旁".equals(position)||"同一房间".equals(position);
    }
    boolean hasContactBudget(Peer peer)throws Exception{
        long start=LocalDate.now(zone).atStartOfDay(zone).toEpochSecond();
        int left=params.optInt("proactive_daily_max",3);
        try(Cursor row=db.rawQuery("SELECT COUNT(*) FROM proactive_log WHERE world_id=? AND decision='sent' AND trigger!='定时会话' AND epoch>=?",
            new String[]{world,Long.toString(start)})){
            if(row.moveToFirst())left-=row.getInt(0);
        }
        try(Cursor rows=peer.db.rawQuery("SELECT body FROM journal WHERE local=1 AND role='assistant' AND state='done'",null)){
            while(left>0 && rows.moveToNext()){
                JSONObject body=new JSONObject(rows.getString(0));
                if("mobile_contact".equals(body.optString("source")) && body.optLong("at")>=start)left--;
            }
        }
        return left>0;
    }
    String contactScene(Peer peer)throws Exception{
        JSONObject state=life();
        if(!state.optBoolean("override_active")){
            try(Cursor last=peer.db.rawQuery("SELECT body FROM journal WHERE local=1 AND role='user' AND state='done' ORDER BY rowid DESC LIMIT 1",null)){
                if(last.moveToFirst()){
                    JSONObject message=new JSONObject(last.getString(0));
                    if(Instant.ofEpochSecond(message.optLong("at")).atZone(zone).toLocalDate().equals(LocalDate.now(zone)))
                        return CompanionActivity.recordedScene(message);
                }
            }
        }
        return CompanionActivity.recordedScene(state);
    }
    JSONObject todayPlan()throws Exception{
        try(Cursor row=db.rawQuery("SELECT plan_json FROM life_day_plans WHERE world_id='default' AND date=?",
                new String[]{LocalDate.now(zone).toString()})){
            if(row.moveToFirst())return new JSONObject(row.getString(0));
        }
        return new JSONObject();
    }
    String context(String query)throws Exception{return context(query,"");}
    String context(String query,String scene)throws Exception{
        JSONObject current=life();
        if(!scene.isEmpty())current.put("scene",scene);
        if(!query.isEmpty() && runtime.has("recollection_policy")){
            JSONObject policy=runtime.getJSONObject("recollection_policy");
            for(String key:new String[]{"date","past","meal_question"}){
                if(Pattern.compile(policy.optString(key,"(?!)")).matcher(query).find()){
                    current.remove("recorded_events");
                    break;
                }
            }
        }
        JSONObject out=Peer.obj("life",current,"opening",runtime.optString("opening"));
        JSONArray fixed=new JSONArray();
        try(Cursor c=db.rawQuery("SELECT title,body FROM pinned WHERE world_id=? ORDER BY priority DESC,id",new String[]{world})){
            while(c.moveToNext())fixed.put(c.getString(0)+" "+c.getString(1));
        }
        out.put("pinned",fixed);
        Set<String> words=grams(query);JSONArray habits=runtime.optJSONArray("habits"),selected=new JSONArray();
        if(habits!=null){List<Hit> hits=new ArrayList<>();for(int i=0;i<habits.length();i++){JSONObject h=habits.getJSONObject(i);double s=lexicalFallback(words,query,h.optString("trigger"));if(s>.15)hits.add(new Hit(i,h.optString("behavior"),s));}
            hits.sort((a,b)->Double.compare(b.score,a.score));for(int i=0;i<Math.min(2,hits.size());i++)selected.put(hits.get(i).text);}
        out.put("habits",selected);return out.toString();
    }
}
