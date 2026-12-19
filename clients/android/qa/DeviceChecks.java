package app.mutsumi.community;

import android.app.*;
import android.content.*;
import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import android.os.Bundle;
import android.view.View;
import android.view.ViewGroup;
import android.widget.ImageView;
import android.webkit.WebView;
import java.io.File;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.file.Files;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicReference;
import org.json.*;

public final class DeviceChecks extends Instrumentation {
    boolean checkStage;
    Bundle arguments,report;
    @Override public void onCreate(Bundle b){super.onCreate(b);arguments=b;checkStage="true".equals(b.getString("stage"));start();}
    void check(boolean passed,String name){if(!passed)throw new AssertionError(name);}
    void handoff(Context ctx,String invitation)throws Exception{
        File testHome=Files.createTempDirectory(ctx.getCacheDir().toPath(),"handoff").toFile();
        Context isolated=new ContextWrapper(ctx){
            @Override public File getFilesDir(){return testHome;}
            @Override public SharedPreferences getSharedPreferences(String name,int mode){
                return super.getSharedPreferences(testHome.getName()+name,mode);
            }
            @Override public SQLiteDatabase openOrCreateDatabase(String name,int mode,SQLiteDatabase.CursorFactory factory){
                return SQLiteDatabase.openOrCreateDatabase(new File(testHome,name),factory);
            }
        };
        Peer phone=new Peer(isolated);
        try{
            phone.pair(invitation);
            long deadline=android.os.SystemClock.elapsedRealtime()+30000;
            JSONObject status=null;
            while(android.os.SystemClock.elapsedRealtime()<deadline){
                try{status=phone.json("/status",null);break;}
                catch(java.io.IOException pending){Thread.sleep(200);}
            }
            check(status!=null,"test pairing approved");
            phone.cycle();
            check(!phone.pref.getBoolean("active",false),"computer controls after first sync");
            phone.enqueue("remote","合成验收：握手时排队");
            deadline=android.os.SystemClock.elapsedRealtime()+30000;
            while(android.os.SystemClock.elapsedRealtime()<deadline){
                status=phone.json("/status",null);
                if("phone".equals(status.optString("target")))break;
                Thread.sleep(200);
            }
            check("phone".equals(status.optString("target"))&&!phone.pref.getBoolean("active",false),"no local control during sync");
            phone.cycle();
            check(phone.pref.getBoolean("active",false),"phone obtained authority after commit");
            phone.db.execSQL("UPDATE journal SET state='done',local=1 WHERE state='queued'");
            phone.synchronize(phone.json("/status",null));
            check(!phone.pref.getBoolean("active",false)&&"pc".equals(phone.json("/status",null).getString("owner")),"single authority returned to computer");
            report.putString("handoff","pc -> phone -> pc; queued input imported");
        }finally{
            phone.db.close();
            Peer.discardTree(testHome,ctx.getCacheDir());
            ctx.deleteSharedPreferences(testHome.getName()+"identity");
        }
    }
    String js(WebView page,String script)throws Exception{
        CountDownLatch done=new CountDownLatch(1);AtomicReference<String> out=new AtomicReference<>();
        runOnMainSync(()->page.evaluateJavascript(script,value->{out.set(value);done.countDown();}));
        check(done.await(30,TimeUnit.SECONDS),"webview response: "+script.substring(0,Math.min(45,script.length())));return out.get();
    }
    void memory(Context ctx)throws Exception{
        File dir=Files.createTempDirectory(ctx.getCacheDir().toPath(),"synthetic").toFile();
        Files.write(new File(dir,"owner-binding.json").toPath(),"{\"world_id\":\"test\"}".getBytes("UTF-8"));
        try(SQLiteDatabase db=SQLiteDatabase.openOrCreateDatabase(new File(dir,"mutsumi.db"),null)){
            String cols="id INTEGER,world_id TEXT,importance REAL,pinned INTEGER,created_at TEXT,hit_count INTEGER,embedding BLOB,archived INTEGER";
            db.execSQL("CREATE TABLE facts("+cols+",text TEXT)");db.execSQL("CREATE TABLE episodes("+cols+",title TEXT,summary TEXT,day TEXT)");
            db.execSQL("CREATE TABLE pinned(world_id TEXT,title TEXT,body TEXT,id INTEGER,priority INTEGER)");db.execSQL("CREATE TABLE life_day_plans(world_id TEXT,date TEXT,plan_json TEXT)");
            db.execSQL("CREATE TABLE messages(id INTEGER,world_id TEXT,role TEXT,content TEXT,epoch INTEGER,meta_json TEXT)");
            db.execSQL("CREATE TABLE contact_chain(world_id TEXT,next_at REAL,reason TEXT,last_sent REAL,lease_until REAL)");
            db.execSQL("INSERT INTO contact_chain VALUES('test',10000,'fixture',9999,0)");
            db.execSQL("INSERT INTO contact_chain VALUES('other',9000,'wrong owner',0,0)");
            byte[] vec=ByteBuffer.allocate(8).order(ByteOrder.LITTLE_ENDIAN).putFloat(1f).putFloat(0f).array();
            db.execSQL("INSERT INTO episodes VALUES(1,'test',0.6,0,'2026-10-01',1,?,0,'温室','黄瓜又长新叶','2026-10-01')",new Object[]{vec});
            db.execSQL("INSERT INTO episodes VALUES(2,'other',1,1,'2026-10-01',99,?,0,'温室','其他身份','2026-10-01')",new Object[]{vec});
            db.execSQL("INSERT INTO episodes VALUES(3,'test',1,1,'2026-10-01',99,?,1,'温室','已归档','2026-10-01')",new Object[]{vec});
        }
        try(MobileMemory m=new MobileMemory(dir)){
            check(m.search("你还记得温室里的黄瓜吗",null).length()==1,"lexical");
            JSONArray r=m.search("新话题",new double[]{1,0});check(r.length()==1&&r.getJSONObject(0).getLong("id")==1,"vector and owner");
            check(!m.read("episode",2).optBoolean("found",true),"cross-owner read");
            check(m.contactOpportunity(9999)==null&&"fixture".equals(m.contactOpportunity(10000).getString("reason")),"contact due time and owner");
            m.params.put("proactive_enabled",false);
            check(m.contactOpportunity(10000)==null,"proactive switch");
            association(ctx,m);
            java.time.LocalTime bedtime=java.time.LocalTime.of(23,0),wake=java.time.LocalTime.of(7,30);
            check(LinkSessionService.asleep(java.time.LocalTime.of(7,29),bedtime,wake)
                && !LinkSessionService.asleep(wake,bedtime,wake),"wake boundary");
            if(arguments.containsKey("qa_port"))provider(ctx,m);
        }
    }
    void association(Context ctx,MobileMemory memory)throws Exception{
        try(java.io.InputStream in=ctx.getAssets().open("association-policy.json")){
            memory.runtime.put("association_policy",new JSONObject(new String(Peer.read(in,8192),"UTF-8")));
        }
        Peer test=new Peer(ctx);
        try{
            int[] calls={0};
            MobileAgent agent=new MobileAgent(test,memory){
                @Override double[] embedding(String query,boolean optional){
                    calls[0]++;
                    return new double[]{1,0};
                }
            };
            check(MobileAssociation.find(agent,"你午饭吃萝卜了吗？")==null&&calls[0]==0,"current meal skips vector lookup");
            String clue="还记得上次玻璃房里刚冒出的嫩叶吗？";
            MobileAssociation hit=MobileAssociation.find(agent,clue);
            check(hit!=null&&hit.id==1&&calls[0]==1,"semantic association scopes candidate to the owner");
            String message="reply-qa-association-"+java.util.UUID.randomUUID();
            test.db.execSQL("INSERT INTO journal(id,body,state,local,role) VALUES(?,?,'done',1,'assistant')",new Object[]{message,
                Peer.obj("role","assistant","text","我想起来了。","association_id",hit.id).toString()});
            try{check(MobileAssociation.find(agent,clue)==null,"recent associated ID is skipped");}
            finally{test.db.delete("journal","id=?",new String[]{message});}
        }finally{test.db.close();}
    }
    void provider(Context ctx,MobileMemory memory)throws Exception{
        Peer device=new Peer(ctx);
        try{
            String chat=arguments.getString("chat_model"),vision=arguments.getString("vision_model"),embedding=arguments.getString("embedding_model");
            memory.params.put("companion_memory_mode","ondemand").put("llm_embedding_model",embedding).put("llm_chat_model",chat).put("llm_vision_model",vision).put("llm_chat_max_tokens",512);
            MobileAgent agent=new MobileAgent(device,memory){
                @Override JSONObject call(String slot,String route,JSONObject payload)throws Exception{
                    JSONObject message=Peer.obj("ticket",arguments.getString("ticket"),"slot",slot,"route",route,"payload",payload);
                    try(java.net.Socket wire=new java.net.Socket("127.0.0.1",Integer.parseInt(arguments.getString("qa_port")))){
                        wire.setSoTimeout(100000);
                        byte[] bytes=message.toString().getBytes("UTF-8");
                        java.io.DataOutputStream sink=new java.io.DataOutputStream(wire.getOutputStream());
                        sink.writeInt(bytes.length);sink.write(bytes);sink.flush();
                        java.io.DataInputStream source=new java.io.DataInputStream(wire.getInputStream());
                        int n=source.readInt();if(n<2||n>4*1024*1024)throw new java.io.IOException("invalid fixture response");
                        byte[] raw=new byte[n];source.readFully(raw);
                        JSONObject value=new JSONObject(new String(raw,"UTF-8"));
                        if(value.has("error"))throw new java.io.IOException(value.getString("error"));
                        return value;
                    }
                }
            };
            android.graphics.Bitmap bmp=android.graphics.Bitmap.createBitmap(112,112,android.graphics.Bitmap.Config.ARGB_8888);
            bmp.eraseColor(android.graphics.Color.rgb(12,170,35));
            java.io.ByteArrayOutputStream encoded=new java.io.ByteArrayOutputStream();
            bmp.compress(android.graphics.Bitmap.CompressFormat.PNG,100,encoded);bmp.recycle();
            String picture=device.keepPicture(android.util.Base64.encodeToString(encoded.toByteArray(),android.util.Base64.NO_WRAP));
            String answer=agent.answer(Peer.obj("text","温室里长了新叶的是什么？我发的色卡是什么颜色？请用一句话回答。","picture",picture,"scene","remote"),"你是温室的主人，根据自己的记忆和实际观察回答。");
            check(answer.contains("黄瓜")&&answer.contains("绿"),"real reply grounded in image and memory");
            report.putString("real_api","synthetic memory and green image both identified");
        }finally{device.db.close();}
    }
    void photo(Context ctx)throws Exception{
        ctx.getSharedPreferences("identity",0).edit().putBoolean("askedNotifyPerm",true).commit();
        CompanionActivity chat=(CompanionActivity)startActivitySync(new Intent()
            .setClassName(ctx,CompanionActivity.class.getName()).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
        try { checkPhotoAttachment(ctx, chat); }
        finally { runOnMainSync(chat::finish); }
    }
    void checkPhotoAttachment(Context ctx,CompanionActivity chat)throws Exception{
        ActivityMonitor monitor=addMonitor(PhotoActivity.class.getName(),null,false);
        runOnMainSync(()->{
            chat.scene="together";
            tapButton(chat,"照片与合照");
        });
        PhotoActivity activity=(PhotoActivity)monitor.waitForActivityWithTimeout(15000);
        removeMonitor(monitor);
        check(activity!=null,"foreground editor launch");
        WebView page=(WebView)((ViewGroup)activity.findViewById(android.R.id.content)).getChildAt(0);
        for(int i=0;i<60&&!"true".equals(js(page,"typeof loadPicture==='function'"));i++)Thread.sleep(100);
        String setup="(async()=>{async function inject(id,color,w,h){const c=document.createElement('canvas');c.width=w;c.height=h;const g=c.getContext('2d');g.fillStyle=color;g.fillRect(0,0,w,h);const blob=await new Promise(ok=>c.toBlob(ok));const dt=new DataTransfer();dt.items.add(new File([blob],id+'.png',{type:'image/png'}));const input=document.getElementById(id);input.files=dt.files;await loadPicture(input)} await inject('base','white',100,80);document.getElementById('composite').click();await inject('mask','green',16,28);window.qaReady=true})()";
        js(page,setup);
        for(int i=0;i<60&&!"true".equals(js(page,"window.qaReady===true"));i++)Thread.sleep(100);
        check("true".equals(js(page,"(()=>{const p=document.getElementById('preview').getContext('2d').getImageData(50,42,1,1).data;return p[1]>p[0]&&p[1]>p[2]})()")),"composite pixels");
        check(String.valueOf(ctx.getAssets().list("masks").length).equals(js(page,"document.getElementById('presets').children.length")),"all bundled masks");
        js(page,"document.querySelector('#presets button').click()");
        for(int i=0;i<60&&!"true".equals(js(page,"document.querySelector('#presets button').getAttribute('aria-pressed')==='true'"));i++)Thread.sleep(100);
        check("true".equals(js(page,"mask.image.src.startsWith('data:image/png;base64,') && mask.image.naturalHeight>1000 && output().startsWith('data:image/jpeg;base64,')")),"bundled mask canvas export");
        check("true".equals(js(page,"document.querySelector('#presets img').naturalWidth>0")),"bundled mask thumbnail");
        Peer peer=new Peer(ctx);try{
            String last;
            try(Cursor c=peer.db.rawQuery("SELECT coalesce(max(rowid),0) FROM journal",null)){
                c.moveToFirst();last=c.getString(0);
            }
            js(page,"document.getElementById('send').click()");
            for(int i=0;i<60;i++){
                java.util.concurrent.atomic.AtomicBoolean staged=new java.util.concurrent.atomic.AtomicBoolean();
                runOnMainSync(()->staged.set(!chat.stagedPicture.isEmpty()&&!chat.stagedOriginal.isEmpty()));
                if(staged.get())break;
                Thread.sleep(100);
            }
            runOnMainSync(()->check(!chat.stagedPicture.isEmpty()&&!chat.stagedOriginal.isEmpty()
                &&chat.picturePreview.getVisibility()==android.view.View.VISIBLE,"photo preview is staged"));
            try(Cursor c=peer.db.rawQuery("SELECT 1 FROM journal WHERE rowid>?",new String[]{last})){
                check(!c.moveToFirst(),"photo editor waits for composer send");
            }
            runOnMainSync(()->tapButton(chat,"发送"));
            for(int i=0;i<60;i++){
                try(Cursor c=peer.db.rawQuery("SELECT body FROM journal WHERE rowid>? ORDER BY rowid DESC LIMIT 1",new String[]{last})){
                    if(c.moveToFirst()){JSONObject b=new JSONObject(c.getString(0));check("together".equals(b.getString("scene")),"scene");
                        check(b.getString("text").isEmpty(),"bare image has empty text");
                        String a=b.getString("original"),p=b.getString("picture");check(!a.equals(p)&&peer.picture(a).isFile()&&peer.picture(p).isFile(),"original and composite");
                        checkAssistantPicture(chat, peer, p);
                        return;
                    }
                }
                Thread.sleep(100);
            }
            throw new AssertionError("native queue");
        }finally{peer.db.close();runOnMainSync(activity::finish);}
    }
    private View described(View root, String label) {
        if (label.contentEquals(root.getContentDescription() == null ? "" : root.getContentDescription())) return root;
        if (root instanceof ViewGroup) {
            ViewGroup group = (ViewGroup) root;
            for (int i = 0; i < group.getChildCount(); i++) {
                View found = described(group.getChildAt(i), label);
                if (found != null) return found;
            }
        }
        return null;
    }

    private void checkAssistantPicture(CompanionActivity chat, Peer peer, String key) throws Exception {
        String id = "delivery-" + java.util.UUID.randomUUID();
        JSONObject body = Peer.obj("role", "assistant", "scene", "remote", "text", "还热着。",
                "picture", key, "at", System.currentTimeMillis() / 1000);
        peer.db.execSQL("INSERT INTO journal(id,body,state,local,role) VALUES(?,?,'done',0,'assistant')",
                new Object[]{id, body.toString()});
        ActivityMonitor monitor = addMonitor(PhotoActivity.class.getName(), null, false);
        PhotoActivity viewer = null;
        try {
            runOnMainSync(() -> {
                tapButton(chat, "对话");
                View row = chat.messageRows.get(id);
                check(row != null && "线上发送".contentEquals(chat.sendBtn.getText()), "all view routes by scene");
                java.util.ArrayList<View> caption = new java.util.ArrayList<>();
                row.findViewsWithText(caption, "还热着。", View.FIND_VIEWS_WITH_TEXT);
                check(!caption.isEmpty(), "assistant photo caption");
                check(described(row, "赞") != null && described(row, "踩") != null, "assistant feedback");
                tapButton(chat, "面对面");
                check(!chat.messageRows.containsKey(id), "remote photo filtered");
                tapButton(chat, "线上");
            });
            java.util.concurrent.atomic.AtomicBoolean opened = new java.util.concurrent.atomic.AtomicBoolean();
            for (int i = 0; i < 60 && !opened.get(); i++) {
                runOnMainSync(() -> {
                    ViewGroup frame = (ViewGroup) described(chat.messageRows.get(id), "查看图片");
                    check(frame != null && frame.getClipToOutline(), "rounded chat photo");
                    for (int j = 0; j < frame.getChildCount(); j++) {
                        View child = frame.getChildAt(j);
                        if (child instanceof ImageView && ((ImageView) child).getDrawable() != null) {
                            opened.set(frame.performClick());
                        }
                    }
                });
                if (!opened.get()) Thread.sleep(100);
            }
            check(opened.get(), "decoded assistant thumbnail");
            viewer = (PhotoActivity) monitor.waitForActivityWithTimeout(10000);
            check(viewer != null && key.equals(viewer.getIntent().getStringExtra(PhotoActivity.VIEW_PICTURE)),
                    "chat photo opens viewer with same picture key");
            PhotoActivity shown = viewer;
            java.util.concurrent.atomic.AtomicBoolean ready = new java.util.concurrent.atomic.AtomicBoolean();
            for (int i = 0; i < 60 && !ready.get(); i++) {
                runOnMainSync(() -> {
                    ImageView image = (ImageView) described(shown.findViewById(android.R.id.content), "聊天图片");
                    ready.set(image != null && image.getDrawable() != null);
                });
                if (!ready.get()) Thread.sleep(100);
            }
            check(ready.get(), "decoded full-size chat photo");
            report.putString("assistant_photo", "caption, feedback, scene filter, thumbnail and viewer");
        } finally {
            removeMonitor(monitor);
            if (viewer != null) runOnMainSync(viewer::finish);
            peer.db.delete("journal", "id=?", new String[]{id});
        }
    }

    private void tapButton(CompanionActivity chat,String label){
        java.util.ArrayList<android.view.View> matches=new java.util.ArrayList<>();
        chat.frame.findViewsWithText(matches,label,android.view.View.FIND_VIEWS_WITH_TEXT);
        for(android.view.View match:matches){
            if(match instanceof android.widget.Button && label.contentEquals(((android.widget.Button)match).getText())){
                match.performClick();
                return;
            }
        }
        throw new AssertionError("missing button: "+label);
    }
    void expiry(Context ctx)throws Exception{
        Peer peer=new Peer(ctx);
        File folder=java.nio.file.Files.createTempDirectory(ctx.getCacheDir().toPath(),"expiry").toFile();
        try{
            File root=new File(folder,"replica/test"), blocks=new File(folder,"chunks");
            String hash=Peer.hex(java.security.MessageDigest.getInstance("SHA-256").digest(new byte[]{1}));
            String name="media/shared-originals/"+hash;
            File expired=new File(root,name),notes=new File(root,"mutsumi.db"),chunk=new File(blocks,hash);
            expired.getParentFile().mkdirs();blocks.mkdirs();
            for(File f:new File[]{expired,notes,chunk})java.nio.file.Files.write(f.toPath(),new byte[]{1});
            JSONObject layout=Peer.obj(name,Peer.obj("parts",new JSONArray().put(hash),"expires",1),
                    "mutsumi.db",Peer.obj("parts",new JSONArray()));
            peer.cleanReplica(root,layout,blocks);
            check(!expired.exists()&&!chunk.exists()&&notes.exists(),"expired media and chunks, impressions retained");
            String sha="ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad";
            JSONObject entry=Peer.obj("parts",new JSONArray().put(sha),"size",3);
            JSONObject files=Peer.obj("media/🌿/绿.png",entry,"mutsumi.db",Peer.obj("parts",new JSONArray(),"size",0));
            ReplicaFiles.verify(files,"fca9c7bd7911fcd5d87bbeb33709569a48cfc4b39a065884c047ae9f7ec30491");
            check(ReplicaFiles.missingDownload(files,blocks)==3,"only missing chunk bytes counted");
            File oldFile=new File(folder,"old"),nextFile=new File(folder,"next");
            Files.write(oldFile.toPath(),"abd".getBytes("UTF-8"));
            check(!ReplicaFiles.reuse(oldFile,nextFile,entry,entry),"corrupt baseline refused");
            Files.write(oldFile.toPath(),"abc".getBytes("UTF-8"));
            boolean linked=ReplicaFiles.reuse(oldFile,nextFile,entry,entry);
            if(linked)check(android.system.Os.stat(oldFile.getPath()).st_ino==android.system.Os.stat(nextFile.getPath()).st_ino,"hard link identity");
            else{
                try{android.system.Os.link(oldFile.getPath(),nextFile.getPath());throw new AssertionError("matching file incorrectly skipped");}
                catch(android.system.ErrnoException denied){report.putString("file_reuse","filesystem disallows hard links, ordinary verified blocks reused; errno="+denied.errno);}
            }
        }finally{peer.db.close();Peer.discardTree(folder,ctx.getCacheDir());}
    }
    void stage(Context ctx,Bundle result)throws Exception{
        Peer peer=new Peer(ctx);
        File version=new File(peer.home,"replica/avatar-qa");version.mkdirs();
        File saved=new File(version,"companion-stage.html");
        File source=new File(ctx.getExternalFilesDir(null),"companion-stage.html");
        String previous=peer.pref.getString("version","");
        try{
            Files.copy(source.toPath(),saved.toPath(),java.nio.file.StandardCopyOption.REPLACE_EXISTING);
            peer.pref.edit().putString("version","avatar-qa").commit();
            ActivityMonitor mon=addMonitor(CompanionActivity.class.getName(),null,false);
            try(android.os.ParcelFileDescriptor started=getUiAutomation().executeShellCommand(
                    "am start -n app.mutsumi.community.qa/app.mutsumi.community.CompanionActivity")){
                new java.io.FileInputStream(started.getFileDescriptor()).read(new byte[2048]);
            }
            CompanionActivity activity=(CompanionActivity)mon.waitForActivityWithTimeout(15000);
            check(activity!=null,"companion foreground");
            try{
                runOnMainSync(()->{activity.scene="together";activity.render();});
                WebView view=activity.avatar;check(view!=null,"real world avatar view");
                for(int i=0;i<150;i++){
                    String err=js(view,"document.documentElement.dataset.error||''");
                    check("\"\"".equals(err)||"null".equals(err),"model: "+err);
                    if("true".equals(js(view,"typeof stageStats==='function'")))break;
                    Thread.sleep(200);
                }
                Thread.sleep(3500);
                JSONObject stats=new JSONObject(js(view,"stageStats()"));
                check(stats.getInt("visible")>100&&stats.getInt("frames")>30,"model pixels and animation");
                js(view,"pauseActor(true)");int stopped=new JSONObject(js(view,"stageStats()")).getInt("frames");
                Thread.sleep(400);check(stopped==new JSONObject(js(view,"stageStats()")).getInt("frames"),"pause rendering");
                runOnMainSync(()->{activity.scene="remote";activity.render();});check(activity.avatar==null,"left world releases WebView");
                // Decode a silent PC-generated WAV on the device, without synthesizing speech.
                int count=32000;
                ByteBuffer wav=ByteBuffer.allocate(44+2*count).order(ByteOrder.LITTLE_ENDIAN);
                wav.put("RIFF".getBytes("US-ASCII")).putInt(36+count*2).put("WAVEfmt ".getBytes("US-ASCII")).putInt(16).putShort((short)1).putShort((short)1).putInt(16000).putInt(32000).putShort((short)2).putShort((short)16).put("data".getBytes("US-ASCII")).putInt(count*2);
                String key=Peer.hex(java.security.MessageDigest.getInstance("SHA-256").digest(wav.array()));
                File sound=new File(version,"media/shared-originals/"+key);sound.getParentFile().mkdirs();Files.write(sound.toPath(),wav.array());
                try{
                    JSONObject body=Peer.obj("voice",key,"expires",System.currentTimeMillis()/1000L+120);
                    runOnMainSync(()->activity.playVoice(body));
                    java.util.concurrent.atomic.AtomicBoolean playing=new java.util.concurrent.atomic.AtomicBoolean();
                    for(int i=0;i<30&&!playing.get();i++){Thread.sleep(100);runOnMainSync(()->{if(activity.voicePlayer!=null){try{playing.set(activity.voicePlayer.isPlaying());}catch(IllegalStateException e){}}});}
                    check(playing.get(),"native WAV playback");result.putString("voice","verified silent PCM playback");
                }finally{sound.delete();}
                result.putString("stage",stats.toString());
            }finally{runOnMainSync(activity::finish);}
        }finally{peer.pref.edit().putString("version",previous).commit();peer.db.close();saved.delete();source.delete();}
    }
    @Override public void onStart(){Bundle result=new Bundle();report=result;try{
        Context ctx=getTargetContext();check(ctx.getPackageName().equals("app.mutsumi.community.qa"),"isolated package");
        String invitation=arguments.getString("handoff");
        if(invitation!=null)handoff(ctx,invitation);
        else{
            memory(ctx);photo(ctx);expiry(ctx);if(checkStage)stage(ctx,result);
            result.putString("checks","lexical, vector, identity, archive, WebView composite pixels, new native original and result queue, expired media and chunks");
        }
        finish(Activity.RESULT_OK,result);
    }catch(Throwable failure){result.putString("failure",failure.toString());finish(Activity.RESULT_CANCELED,result);}}
}
