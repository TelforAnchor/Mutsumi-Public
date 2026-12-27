package app.mutsumi.community;

import android.app.*;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.database.Cursor;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;
import android.os.SystemClock;
import java.io.*;
import java.util.concurrent.*;
import org.json.*;

/** One worker for the paired session, including when Android pauses its window. */
public final class LinkSessionService extends Service {
    private static final String UPDATE_CHANNEL = "mutsumi-updates";
    static volatile String state="正在连接电脑";
    private Peer peer;
    private volatile boolean closed;
    private final ScheduledThreadPoolExecutor worker=new ScheduledThreadPoolExecutor(1);
    private boolean running;
    private PowerManager.WakeLock connectionWake;
    private volatile long lastAttempt,lastSuccess,attempts;
    private volatile String lastError="";
    private long nextProbe,nextContactCheck;
    private long nextRoutineCheck;
    private volatile String openScene;
    private PendingIntent openApp, openMoments;
    private int updateIcon;
    private final Handler main = new Handler(Looper.getMainLooper());

    @Override public void onCreate(){
        super.onCreate();
        peer=new Peer(this);
        connectionWake=getSystemService(PowerManager.class).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK,"Mutsumi:paired-session");
        connectionWake.setReferenceCounted(false);
        peer.pref.edit().putBoolean("refreshOnConnect",true).commit();
        NotificationManager manager=getSystemService(NotificationManager.class);
        manager.createNotificationChannel(new NotificationChannel("paired-link","伴侣设备连接",NotificationManager.IMPORTANCE_LOW));
        NotificationChannel ch = new NotificationChannel(UPDATE_CHANNEL, "若叶睦消息与动态", NotificationManager.IMPORTANCE_LOW);
        ch.setSound(null, null);
        ch.enableVibration(false);
        ch.setShowBadge(true);
        manager.createNotificationChannel(ch);
        updateIcon = getResources().getIdentifier("ic_stat_mutsumi", "drawable", getPackageName());
        if (updateIcon == 0) updateIcon = android.R.drawable.sym_action_chat;
        Intent open=new Intent(this,CompanionActivity.class).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP);
        openApp=PendingIntent.getActivity(this,0,open,PendingIntent.FLAG_IMMUTABLE|PendingIntent.FLAG_UPDATE_CURRENT);
        Intent moments = new Intent(this, CompanionActivity.class)
                .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP)
                .putExtra("open_tab", "moments");
        openMoments = PendingIntent.getActivity(this, 3, moments, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        startForeground(1,notification("正在核对设备总控"));
    }
    private Notification notification(String text){
        return new Notification.Builder(this,"paired-link").setSmallIcon(android.R.drawable.stat_notify_sync)
            .setContentTitle("若叶睦伴侣").setContentText(text).setOngoing(true).setOnlyAlertOnce(true).setContentIntent(openApp).build();
    }
    private void showState(String text){
        if(state.equals(text))return;
        state=text;
        getSystemService(NotificationManager.class).notify(1,notification(text));
    }
    @Override public int onStartCommand(Intent intent,int flags,int id){
        if(!peer.pref.contains("token")){stopSelf();return START_NOT_STICKY;}
        if(intent!=null){
            peer.usbSession=intent.getBooleanExtra("paired_usb",false);
            String opened=intent.getStringExtra("open_scene");
            if(opened!=null)openScene=opened;
        }
        if(!running){running=true;worker.scheduleWithFixedDelay(this::tick,0,3,TimeUnit.SECONDS);}
        return START_NOT_STICKY;
    }
    private void tick(){
        if(closed)return;
        long now=SystemClock.elapsedRealtime();
        if(peer.pref.getBoolean("lockLink",true))connectionWake.acquire(35000);
        if(now>=nextProbe){
            lastAttempt=now;attempts++;
            try{
                if(peer.pref.getBoolean("syncing",false))showState("正在校验并同步记忆");
                JSONObject status = peer.cycle();
                lastSuccess=SystemClock.elapsedRealtime();lastError="";nextProbe=0;
                checkUpdates(status);
                String opened=openScene;
                if(opened!=null&&!peer.pref.getBoolean("active",false)){
                    try{
                        peer.json("/open",Peer.obj("scene",opened));
                        if(openScene==opened)openScene=null;
                    }catch(IOException pending){/* Retry the foreground event after synchronization. */}
                }
                showState(peer.pref.getBoolean("cloudBrain",false)?"云端大脑 · 已连接":
                    peer.pref.getBoolean("active",false)?"手机总控":"电脑总控 · 已连接");
            }catch(Exception e){
                lastError=e.getClass().getSimpleName();
                nextProbe=SystemClock.elapsedRealtime()+15000;
                showState(peer.pref.getBoolean("cloudBrain",false)?"云端暂失联 · 输入已排队":
                    peer.pref.getBoolean("active",false)?"手机接力 · 电脑离线":
                    peer.pref.getBoolean("syncing",false)?"同步未完成 · 输入已排队":"电脑失联 · 尚未取得总控");
            }
        }
        if(!closed&&hasControl(peer.pref.getLong("epoch",-1))){
            try{runRoutines();emergencyReply();}catch(Exception e){showState("手机接力 · "+e.getMessage());}
        }
        if(!peer.pref.getBoolean("lockLink",true)||
            (!peer.pref.getBoolean("active",false)&&lastSuccess+30000<SystemClock.elapsedRealtime()&&!lastError.isEmpty()))
            releaseWake();
    }
    private void checkUpdates(JSONObject status) {
        long seq = 0;
        String body = null;
        try (Cursor latest = peer.db.rawQuery(
                "SELECT seq,body FROM journal WHERE role='assistant' AND seq IS NOT NULL AND body NOT LIKE '%scene_result%' AND body NOT LIKE '%\"quiet_action\"%' ORDER BY seq DESC LIMIT 1", null)) {
            if (latest.moveToFirst()) {
                seq = latest.getLong(0);
                body = latest.getString(1);
            }
        }
        if (advanceNotice("lastNotifiedSeq", seq) && body != null) {
            try {
                JSONObject reply = new JSONObject(body);
                String speech = CompanionActivity.splitActionSpeech(reply.optString("text", ""), "")[1];
                if (speech.isEmpty()) speech = !reply.isNull("voice") ? "[语音]" : !reply.isNull("picture") ? "[图片]" : "新消息";
                postUpdate(2, "若叶睦", speech);
            } catch (JSONException invalid) {
                postUpdate(2, "若叶睦", "新消息");
            }
        }
        JSONObject moment = status.optJSONObject("moments_notice") == null ? new JSONObject() : peer.momentsNotice();
        long momentSeq = moment.optLong("seq", 0);
        if (advanceNotice("lastNotifiedMomentSeq", momentSeq) && momentSeq > peer.pref.getLong(Peer.SEEN_MOMENT_SEQ, 0)) {
            postUpdate(3, moment.optString("title", "若叶睦的动态"), moment.optString("text", ""));
        }
    }
    private boolean advanceNotice(String key, long seq) {
        boolean initialized = peer.pref.contains(key);
        if (initialized && seq <= peer.pref.getLong(key, 0)) return false;
        peer.pref.edit().putLong(key, seq).apply();
        return initialized;
    }
    private void postUpdate(int id, String title, String text) {
        if (CompanionActivity.foregroundVisible) return;
        main.post(() -> {
            if (closed || CompanionActivity.foregroundVisible) return;
            if (id == 3 && peer.latestMomentSeq() <= peer.pref.getLong(Peer.SEEN_MOMENT_SEQ, 0)) return;
            if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission("android.permission.POST_NOTIFICATIONS")
                    != PackageManager.PERMISSION_GRANTED) return;
            Notification notification = new Notification.Builder(this, UPDATE_CHANNEL)
                    .setSmallIcon(updateIcon).setContentTitle(title).setContentText(text)
                    .setAutoCancel(true).setOnlyAlertOnce(true).setContentIntent(id == 3 ? openMoments : openApp).build();
            getSystemService(NotificationManager.class).notify(id, notification);
        });
    }
    private void runRoutines()throws Exception{
        String opened=openScene;
        long clock=SystemClock.elapsedRealtime();
        if(opened==null&&clock<nextRoutineCheck)return;
        nextRoutineCheck=clock+30000;
        long epoch=peer.pref.getLong("epoch",-1);
        File source=new File(peer.home,"replica/"+peer.pref.getString("version",""));
        try(MobileMemory memory=new MobileMemory(source)){
            MobileRoutines.run(peer,memory,opened,()->hasControl(epoch));
            if(openScene==opened)openScene=null;
        }
    }
    private boolean hasControl(long epoch){
        return !closed&&epoch==peer.pref.getLong("epoch",-1)&&peer.pref.getBoolean("active",false)&&!peer.pref.getBoolean("syncing",false);
    }
    private void releaseWake(){if(connectionWake!=null&&connectionWake.isHeld())connectionWake.release();}
    @Override protected void dump(FileDescriptor fd,PrintWriter out,String[] args){
        long now=SystemClock.elapsedRealtime();
        out.println("attempts="+attempts+" attemptAgeMs="+(now-lastAttempt)+" successAgeMs="+(now-lastSuccess)+" error="+lastError+" wake="+connectionWake.isHeld());
    }
    void emergencyReply()throws Exception{
        String key=peer.secret("api-key");

        String id;JSONObject user;
        try(Cursor c=peer.db.rawQuery("SELECT id,body FROM journal WHERE state='queued' ORDER BY rowid LIMIT 1",null)){
            if(c.moveToFirst()){id=c.getString(0);user=new JSONObject(c.getString(1));}
            else{id="";user=null;}
        }
        if (user != null && user.has("interaction")) {
            peer.markSendFailed(id);
            return;
        }
        if (user != null && !peer.validateQueuedInput(id, user)) return;
        if(user==null&&SystemClock.elapsedRealtime()<nextContactCheck)return;
        if(System.currentTimeMillis()<peer.pref.getLong("retry-"+id,0))return;
        long epoch=peer.pref.getLong("epoch",-1);
        String fallback;
        try(InputStream in=getAssets().open("core_compiled.md")){fallback=new String(Peer.read(in,200000),"UTF-8");}
        try(MobileMemory memory=new MobileMemory(new File(peer.home,"replica/"+peer.pref.getString("version","")))){
            String answer;
            java.time.ZoneId zone=java.time.ZoneId.of(memory.params.optString("timezone","Asia/Shanghai"));
            java.time.LocalTime bedtime=java.time.LocalTime.parse(memory.params.optString("sleep_start","00:30"));
            java.time.LocalTime wake=java.time.LocalTime.parse(memory.params.optString("sleep_end","07:30"));
            if(asleep(java.time.LocalTime.now(zone),bedtime,wake)){
                if(user==null)nextContactCheck=SystemClock.elapsedRealtime()+60000;
                return;
            }
            if(user==null){contactIfDue(memory,epoch,key,fallback);return;}
            if(key.isEmpty())throw new IOException("请先配置应急模型");
            java.time.ZonedDateTime received=java.time.Instant.ofEpochSecond(user.getLong("at")).atZone(zone);
            if(asleep(received.toLocalTime(),bedtime,wake))user.put("wakeup",received.toString());
            MobileAgent agent=new MobileAgent(peer,memory);
            JSONObject generated=MobileAgent.parseReply(agent.answer(user,fallback));
            answer=generated.getString("text");
            String action=generated.getString("action");
            JSONObject visual=MobileVisuals.choose(peer,memory,generated,CompanionActivity.recordedScene(user),false);
            if(!hasControl(epoch))return;
            peer.db.beginTransaction();
            try{
                peer.db.execSQL("UPDATE journal SET state='done',local=1 WHERE id=?",new Object[]{id});
                if(visual!=null||!answer.isEmpty()||!action.isEmpty()){
                    JSONObject reply=Peer.obj("role","assistant","text",answer,"scene",CompanionActivity.recordedScene(user),"at",System.currentTimeMillis()/1000);
                    if(!action.isEmpty())reply.put("cue",Peer.obj("action",action));
                    if(visual!=null)reply.put("visual",visual).put("picture",visual.getString("key"));
                    if(agent.associationId>0)reply.put("association_id",agent.associationId);
                    if(agent.anchorIds.length()>0)reply.put("memory_anchor_ids",agent.anchorIds);
                    peer.db.execSQL("INSERT INTO journal(id,body,state,local,role,impression) VALUES(?,?,'done',1,'assistant',?)",
                        new Object[]{"reply-"+id,reply.toString(),generated.optString("character_impression","")});
                }
                peer.db.setTransactionSuccessful();
            }finally{peer.db.endTransaction();}
            peer.pref.edit().remove("retry-"+id).remove("failures-"+id).apply();
        }catch(Exception e){
            if(id.isEmpty())throw e;
            int failures=Math.min(6,1+peer.pref.getInt("failures-"+id,0));
            peer.pref.edit().putInt("failures-"+id,failures).putLong("retry-"+id,System.currentTimeMillis()+15000L*(1L<<failures)).commit();
            throw e;
        }
    }
    static boolean asleep(java.time.LocalTime now,java.time.LocalTime bedtime,java.time.LocalTime wake){
        return bedtime.isAfter(wake)?!now.isBefore(bedtime)||now.isBefore(wake):!now.isBefore(bedtime)&&now.isBefore(wake);
    }
    private void contactIfDue(MobileMemory memory,long epoch,String key,String persona)throws Exception{
        if(SystemClock.elapsedRealtime()<nextContactCheck)return;
        nextContactCheck=SystemClock.elapsedRealtime()+60000;
        long now=System.currentTimeMillis()/1000;
        JSONObject opportunity=memory.contactOpportunity(now);
        if(opportunity==null)return;
        String chain=epoch+":"+opportunity.getLong("at");
        String ident=chain;
        if(chain.equals(peer.pref.getString("contactChain",""))){
            long next=peer.pref.getLong("contactNext",0);
            if(next<=0 || now<next)return;
            ident=chain+":"+next;
            opportunity.put("reason",peer.pref.getString("contactReason",""));
        }
        if(!memory.hasContactBudget(peer))return;
        if(ident.equals(peer.pref.getString("lastContactOpportunity","")))return;
        if(key.isEmpty())throw new IOException("请先配置应急模型");
        String id="reply-"+java.util.UUID.nameUUIDFromBytes(("phone-contact:"+ident).getBytes(java.nio.charset.StandardCharsets.UTF_8));
        try(Cursor row=peer.db.rawQuery("SELECT 1 FROM journal WHERE id=?",new String[]{id})){
            if(row.moveToFirst())return;
        }
        String scene=memory.contactScene(peer);
        JSONObject generated=new MobileAgent(peer,memory).contact(opportunity.getString("reason"),persona,scene);
        if(!hasControl(epoch)||!scene.equals(memory.contactScene(peer)))return;
        try(Cursor pending=peer.db.rawQuery("SELECT 1 FROM journal WHERE state='queued' LIMIT 1",null)){
            if(pending.moveToFirst())return;
        }
        java.time.LocalTime clock=java.time.LocalTime.now(java.time.ZoneId.of(memory.params.optString("timezone","Asia/Shanghai")));
        if(asleep(clock,java.time.LocalTime.parse(memory.params.optString("sleep_start","00:30")),
                java.time.LocalTime.parse(memory.params.optString("sleep_end","07:30"))))return;
        String answer=generated.getString("text"), action=generated.getString("action");
        JSONObject visual=MobileVisuals.choose(peer,memory,generated,scene,true);
        if(answer.isEmpty() && visual==null && !memory.canShowQuietAction(scene))action="";
        if(visual!=null||!answer.isEmpty()||!action.isEmpty()){
            JSONObject body=Peer.obj("role","assistant","text",answer,"scene",scene,"at",System.currentTimeMillis()/1000,
                                    "source","mobile_contact","expects_reply",!answer.isEmpty() && generated.optBoolean("expects_reply"));
            if(answer.isEmpty() && visual==null)body.put("quiet_action",true);
            if(!action.isEmpty())body.put("cue",Peer.obj("action",action));
            if(visual!=null)body.put("visual",visual).put("picture",visual.getString("key"));
            peer.db.execSQL("INSERT OR IGNORE INTO journal(id,body,state,local,role,impression) VALUES(?,?,'done',1,'assistant',?)",
                new Object[]{id,body.toString(),generated.optString("character_impression","")});
        }
        peer.pref.edit().putString("lastContactOpportunity",ident).putString("contactChain",chain)
            // A missing or invalid scheduling field must not stall this takeover forever.
            .putLong("contactNext",generated.optLong("next_at",System.currentTimeMillis()/1000+1800))
            .putString("contactReason",generated.optString("reason","")).commit();
        nextContactCheck=0;
    }
    @Override public void onDestroy(){
        closed=true;peer.cancelRequests();worker.shutdownNow();releaseWake();stopForeground(STOP_FOREGROUND_REMOVE);
        Peer old=peer;
        new Thread(()->{try{while(!worker.awaitTermination(1,TimeUnit.SECONDS)){}}
                       catch(InterruptedException e){Thread.currentThread().interrupt();}finally{old.db.close();}},"close-companion-session").start();
        super.onDestroy();
    }
    @Override public IBinder onBind(Intent intent){return null;}
}
