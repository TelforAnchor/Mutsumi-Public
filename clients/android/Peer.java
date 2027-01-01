package app.mutsumi.community;

import android.content.Context;
import android.content.SharedPreferences;
import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import android.net.Uri;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.Base64;
import java.io.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.security.*;
import java.security.cert.X509Certificate;
import java.util.*;
import javax.crypto.*;
import javax.crypto.spec.GCMParameterSpec;
import javax.net.ssl.*;
import org.json.*;

final class Peer {
    static final int MAX_CHAT_CHARS = 100_000;
    static final String SEND_FAILED = "send_failed";
    static final String[] AVATAR_ROLES = {"user", "assistant"};
    static final String MOMENTS_NOTICE = "moments_notice";
    static final String SEEN_MOMENT_SEQ = "seenMomentSeq";
    private static final Object AVATAR_STATE_LOCK = new Object();
    private static long avatarUploadRevision;
    final SharedPreferences pref;
    final File home;
    final SQLiteDatabase db;
    volatile boolean usbSession;
    private boolean stopped;
    private final Set<HttpsURLConnection> requests=new HashSet<>();

    private static final class InvalidInput extends IOException {
        InvalidInput(String message) { super(message); }
    }
    synchronized void track(HttpsURLConnection conn)throws IOException{
        if(stopped)throw new IOException("伴侣已停止");
        requests.add(conn);
    }
    synchronized void release(HttpsURLConnection conn){requests.remove(conn);}
    synchronized void cancelRequests(){
        stopped=true;
        for(HttpsURLConnection conn:requests)conn.disconnect();
        requests.clear();
    }
    Peer(Context ctx){
        home=ctx.getFilesDir(); pref=ctx.getSharedPreferences("identity",0);
        db=ctx.openOrCreateDatabase("events.db",0,null);
        db.beginTransaction();
        try {
            db.execSQL("CREATE TABLE IF NOT EXISTS journal(id TEXT PRIMARY KEY,body TEXT,state TEXT,local INTEGER,role TEXT,seq INTEGER)");
            Set<String> columns = new HashSet<>();
            try (Cursor column = db.rawQuery("PRAGMA table_info(journal)", null)) {
                int name = column.getColumnIndexOrThrow("name");
                while (column.moveToNext()) columns.add(column.getString(name));
            }
            if (!columns.contains("role")) db.execSQL("ALTER TABLE journal ADD COLUMN role TEXT");
            if (!columns.contains("impression")) db.execSQL("ALTER TABLE journal ADD COLUMN impression TEXT");
            if (!columns.contains("seq")) db.execSQL("ALTER TABLE journal ADD COLUMN seq INTEGER");
            db.execSQL("CREATE INDEX IF NOT EXISTS journal_role_seq ON journal(role,seq)");
            db.setTransactionSuccessful();
        } finally {
            db.endTransaction();
        }
    }
    static JSONObject obj(Object... a) throws JSONException {
        JSONObject o=new JSONObject();
        for(int i=0;i<a.length;i+=2)o.put((String)a[i],a[i+1]);
        return o;
    }
    static String hex(byte[] data){
        StringBuilder b=new StringBuilder();
        for(byte v:data)b.append(String.format(Locale.ROOT,"%02x",v&255));
        return b.toString();
    }
    private SecretKey key() throws Exception{
        KeyStore store=KeyStore.getInstance("AndroidKeyStore");store.load(null);
        if(!store.containsAlias("companion-local")){
            KeyGenerator gen=KeyGenerator.getInstance("AES","AndroidKeyStore");
            gen.init(new KeyGenParameterSpec.Builder("companion-local",KeyProperties.PURPOSE_ENCRYPT|KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM).setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).build());
            return gen.generateKey();
        }
        return (SecretKey)store.getKey("companion-local",null);
    }
    void secret(String name,String text) throws Exception{
        Cipher c=Cipher.getInstance("AES/GCM/NoPadding");c.init(Cipher.ENCRYPT_MODE,key());
        pref.edit().putString(name,Base64.encodeToString(c.getIV(),2)+"."+Base64.encodeToString(c.doFinal(text.getBytes("UTF-8")),2)).commit();
    }
    String secret(String name) throws Exception{
        String enc=pref.getString(name,"");
        if(enc.isEmpty())return "";
        String[] a=enc.split("\\.",2);
        Cipher c=Cipher.getInstance("AES/GCM/NoPadding");
        c.init(Cipher.DECRYPT_MODE,key(),new GCMParameterSpec(128,Base64.decode(a[0],2)));
        return new String(c.doFinal(Base64.decode(a[1],2)),"UTF-8");
    }
    static final class SizeLimitException extends IOException {
        SizeLimitException() { super("响应过大"); }
    }
    static byte[] read(InputStream input,int limit) throws IOException{
        try(InputStream in=input; ByteArrayOutputStream out=new ByteArrayOutputStream()){
            byte[] buf=new byte[16384];int n;
            while((n=in.read(buf))!=-1){if(out.size()+n>limit)throw new SizeLimitException();out.write(buf,0,n);}
            return out.toByteArray();
        }
    }
    static final class ConsoleResponse {
        final int status;
        final String contentType;
        final byte[] body;
        ConsoleResponse(int status, String contentType, byte[] body) {
            this.status = status; this.contentType = contentType; this.body = body;
        }
    }
    private String activeEndpoint() throws MalformedURLException {
        String address = pref.getString("url", "");
        if (usbSession) address = "https://127.0.0.1:" + new URL(address).getPort();
        return address;
    }
    private HttpsURLConnection openPinned(String endpoint, String path, int readTimeout) throws Exception {
        String pin = pref.getString("pin", "");
        X509TrustManager trust = new X509TrustManager() {
            public X509Certificate[] getAcceptedIssuers() { return new X509Certificate[0]; }
            public void checkClientTrusted(X509Certificate[] c, String t) throws java.security.cert.CertificateException { throw new java.security.cert.CertificateException(); }
            public void checkServerTrusted(X509Certificate[] chain, String type) throws java.security.cert.CertificateException {
                try {
                    if (chain.length == 0 || !hex(MessageDigest.getInstance("SHA-256").digest(chain[0].getEncoded())).equals(pin)) throw new Exception();
                    chain[0].checkValidity();
                } catch (Exception e) { throw new java.security.cert.CertificateException("电脑设备证书不匹配", e); }
            }
        };
        SSLContext ssl = SSLContext.getInstance("TLS");
        ssl.init(null, new TrustManager[]{trust}, null);
        HttpsURLConnection conn = (HttpsURLConnection) new URL(endpoint + path).openConnection();
        conn.setSSLSocketFactory(ssl.getSocketFactory());
        conn.setHostnameVerifier((h, s) -> h.equals(conn.getURL().getHost()));
        conn.setInstanceFollowRedirects(false);
        conn.setConnectTimeout(7000);
        conn.setReadTimeout(readTimeout);
        return conn;
    }
    byte[] request(String path, JSONObject body) throws Exception {
        return requestAt(activeEndpoint(), path, body);
    }
    private byte[] requestAt(String endpoint, String path, JSONObject body) throws Exception {
        return requestAt(endpoint, path, body == null ? "GET" : "POST", body);
    }
    private byte[] requestAt(String endpoint, String path, String method, JSONObject body) throws Exception {
        HttpsURLConnection conn = openPinned(endpoint, path, (path.equals("/status") || path.startsWith("/feedback")) ? 8500 : 45000);
        track(conn);
        try {
            if (!path.equals("/pair")) conn.setRequestProperty("Authorization", "Bearer " + secret("token"));
            conn.setRequestMethod(method);
            if (body != null) {
                conn.setDoOutput(true); conn.setRequestProperty("Content-Type", "application/json");
                try (OutputStream o = conn.getOutputStream()) { o.write(body.toString().getBytes("UTF-8")); }
            }
            int status = conn.getResponseCode();
            if (status != 200) {
                InputStream err = conn.getErrorStream();
                String error;
                try {
                    error = err == null ? "" : new String(read(err, 4096), StandardCharsets.UTF_8);
                } catch (SizeLimitException large) {
                    throw new IOException("服务器返回 HTTP " + status + "，错误信息过长");
                }
                if (status == 409 && (path.equals("/input") || path.equals("/pictures"))) {
                    JSONObject response = new JSONObject(error);
                    if ("invalid_input".equals(response.optString("code"))) {
                        throw new InvalidInput(response.optString("error", "消息内容无效"));
                    }
                }
                throw new IOException(status + " " + error);
            }
            return read(conn.getInputStream(), 32 * 1024 * 1024);
        } finally { release(conn); conn.disconnect(); }
    }
    ConsoleResponse proxyConsole(String method, String path, String contentType, byte[] body) throws Exception {
        String target = "/console" + (path.startsWith("/") ? path : "/" + path);
        HttpsURLConnection conn = openPinned(activeEndpoint(), target, path.equals("/api/clients/voice-input") ? 120000 : 60000);
        track(conn);
        try {
            conn.setRequestProperty("Authorization", "Bearer " + secret("token"));
            conn.setRequestMethod(method);
            if (body != null && body.length > 0 && !"GET".equals(method) && !"HEAD".equals(method)) {
                conn.setDoOutput(true);
                if (contentType != null && !contentType.isEmpty()) conn.setRequestProperty("Content-Type", contentType);
                try (OutputStream o = conn.getOutputStream()) { o.write(body); }
            }
            int code = conn.getResponseCode();
            String ct = conn.getContentType();
            InputStream stream = code >= 400 ? conn.getErrorStream() : conn.getInputStream();
            byte[] data = stream != null ? read(stream, 32 * 1024 * 1024) : new byte[0];
            return new ConsoleResponse(code, ct != null ? ct : "application/octet-stream", data);
        } finally { release(conn); conn.disconnect(); }
    }
    JSONObject checkAppUpdate() throws Exception {
        return json("/app/version", null);
    }
    File downloadAppUpdate(File cacheDir, String expectedSha256, long expectedSize) throws Exception {
        File dir = new File(cacheDir, "ota");
        dir.mkdirs();
        File part = new File(dir, "update.apk.part");
        File dest = new File(dir, "update.apk");
        HttpsURLConnection conn = openPinned(activeEndpoint(), "/app/apk", 180000);
        track(conn);
        try {
            conn.setRequestProperty("Authorization", "Bearer " + secret("token"));
            if (conn.getResponseCode() != 200) throw new IOException("下载更新失败 (" + conn.getResponseCode() + ")");
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            long total = 0;
            try (InputStream in = conn.getInputStream(); FileOutputStream out = new FileOutputStream(part)) {
                byte[] buf = new byte[32768];
                int n;
                while ((n = in.read(buf)) != -1) {
                    total += n;
                    if (total > 128L * 1024 * 1024) throw new IOException("安装包过大");
                    md.update(buf, 0, n);
                    out.write(buf, 0, n);
                }
                out.getFD().sync();
            }
            if (expectedSize > 0 && total != expectedSize) throw new IOException("安装包大小校验不符");
            String actualSha = hex(md.digest());
            if (expectedSha256 != null && !expectedSha256.isEmpty() && !expectedSha256.equalsIgnoreCase(actualSha))
                throw new IOException("安装包 SHA-256 校验失败");
            if (dest.exists()) dest.delete();
            if (!part.renameTo(dest)) throw new IOException("保存安装包失败");
            return dest;
        } catch (Exception e) {
            part.delete();
            throw e;
        } finally { release(conn); conn.disconnect(); }
    }
    static void cleanupOtaCache(File cacheDir) {
        File dir = new File(cacheDir, "ota");
        File[] files = dir.listFiles();
        if (files != null) for (File f : files) f.delete();
    }
    File stageFile() {
        File direct = new File(home, "stage/companion-stage.html");
        if (direct.isFile()) return direct;
        return new File(home, "replica/" + pref.getString("version", "") + "/companion-stage.html");
    }
    JSONObject stageMeta() throws Exception {
        return json("/stage/meta", null);
    }
    File downloadStage(String expectedSha256) throws Exception {
        File dir = new File(home, "stage");
        dir.mkdirs();
        File part = new File(dir, "companion-stage.html.part");
        File dest = new File(dir, "companion-stage.html");
        HttpsURLConnection conn = openPinned(activeEndpoint(), "/stage", 120000);
        track(conn);
        try {
            conn.setRequestProperty("Authorization", "Bearer " + secret("token"));
            if (conn.getResponseCode() != 200) throw new IOException("下载模型失败 (" + conn.getResponseCode() + ")");
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            long total = 0;
            try (InputStream in = conn.getInputStream(); FileOutputStream out = new FileOutputStream(part)) {
                byte[] buf = new byte[32768];
                int n;
                while ((n = in.read(buf)) != -1) {
                    total += n;
                    if (total > 96L * 1024 * 1024) throw new IOException("模型文件过大");
                    md.update(buf, 0, n);
                    out.write(buf, 0, n);
                }
                out.getFD().sync();
            }
            String actualSha = hex(md.digest());
            if (expectedSha256 != null && !expectedSha256.isEmpty() && !expectedSha256.equalsIgnoreCase(actualSha))
                throw new IOException("模型校验失败");
            if (dest.exists()) dest.delete();
            if (!part.renameTo(dest)) throw new IOException("保存模型失败");
            pref.edit().putString("stageSha", actualSha).apply();
            return dest;
        } catch (Exception e) {
            part.delete();
            throw e;
        } finally { release(conn); conn.disconnect(); }
    }
    JSONObject searchCloudMessages(String query, int limit) throws Exception {
        String encoded = URLEncoder.encode(query, "UTF-8");
        return json("/messages/search?q=" + encoded + "&limit=" + Math.max(1, Math.min(limit, 100)), null);
    }
    JSONObject fetchReadings(int limit) throws Exception {
        return json("/readings?limit=" + Math.max(1, Math.min(limit, 50)), null);
    }
    JSONObject fetchReadingById(long id) throws Exception {
        return json("/readings?id=" + id, null);
    }
    JSONArray fetchFeedback() throws Exception {
        return json("/feedback", null).getJSONArray("items");
    }
    JSONObject saveFeedback(String eventId, String rating, JSONArray tags, String rewrite, String note) throws Exception {
        JSONObject body = obj("event_id", eventId, "rating", rating, "defect_tags", tags,
                "ideal_rewrite", rewrite, "note", note);
        return json("/feedback", body).getJSONObject("item");
    }
    void deleteFeedback(String eventId) throws Exception {
        requestAt(activeEndpoint(), "/feedback?event_id=" + URLEncoder.encode(eventId, "UTF-8"), "DELETE", null);
    }
    JSONObject fetchMoments(int limit, long beforeId) throws Exception {
        return json("/moments?limit=" + Math.max(1, Math.min(limit, 100)) + "&before_id=" + Math.max(0, beforeId), null);
    }
    JSONObject createMoment(String text, JSONArray imageKeys, String location, String requestId) throws Exception {
        return json("/moments", obj("text", text, "images", imageKeys, "location", location, "request_id", requestId));
    }
    JSONObject toggleMomentLike(long postId) throws Exception {
        return json("/moments/" + postId + "/like", new JSONObject());
    }
    JSONObject addMomentComment(long postId, String text, Long replyToId, String requestId) throws Exception {
        return json("/moments/" + postId + "/comments", obj("text", text, "reply_to_id", replyToId, "request_id", requestId));
    }
    void deleteMomentPost(long postId) throws Exception {
        requestAt(activeEndpoint(), "/moments/" + postId, "DELETE", null);
    }
    void deleteMomentComment(long commentId) throws Exception {
        requestAt(activeEndpoint(), "/moments/comments/" + commentId, "DELETE", null);
    }
    JSONObject momentsNotice() {
        try { return new JSONObject(pref.getString(MOMENTS_NOTICE, "{}")); }
        catch (JSONException invalid) { return new JSONObject(); }
    }
    long latestMomentSeq() {
        return momentsNotice().optLong("seq", 0);
    }
    private void saveMomentsNotice(JSONObject notice) {
        if (notice != null && notice.optLong("seq", 0) > latestMomentSeq()) {
            pref.edit().putString(MOMENTS_NOTICE, notice.toString()).apply();
        }
    }
    JSONObject json(String p,JSONObject b)throws Exception{return new JSONObject(new String(request(p,b),"UTF-8"));}
    void pair(String link)throws Exception{
        Uri u=Uri.parse(link.trim());
        String host=u.getQueryParameter("host"), pin=u.getQueryParameter("pin");
        int port=Integer.parseInt(u.getQueryParameter("port"));
        boolean reconnect="reconnect".equals(u.getHost());
        if(!"mutsumi".equals(u.getScheme())||(!reconnect&&!"pair".equals(u.getHost()))||host==null||host.length()>253
           ||!host.matches("[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*")
           ||pin==null||!pin.matches("[0-9a-f]{64}")||port<1||port>65535)
            throw new IOException("配对链接无效");
        if(reconnect){
            if(!pin.equals(pref.getString("pin",""))||!pref.contains("token"))throw new IOException("此二维码仅用于已配对的手机，换机请先在电脑解除旧设备");
            String address="https://"+host+":"+port;
            requestAt(address,"/status",null);
            pref.edit().putString("url",address).putBoolean("refreshOnConnect",true).commit();
            return;
        }
        if(pref.contains("pin")&&!pin.equals(pref.getString("pin","")))throw new IOException("该手机已绑定其他档案");
        pref.edit().putString("pin",pin).putString("url","https://"+host+":"+port).commit();
        JSONObject res=new JSONObject(new String(requestAt("https://"+host+":"+port,"/pair",
            obj("invite",u.getQueryParameter("invite"),"name",android.os.Build.MODEL)),StandardCharsets.UTF_8));
        secret("token",res.getString("token"));
        pref.edit().putBoolean("refreshOnConnect",true).commit();
    }
    void enqueue(String scene, String text) throws JSONException, IOException {
        enqueueBody(obj("role", "user", "scene", scene, "text", text, "at", System.currentTimeMillis() / 1000));
    }
    void enqueueBody(JSONObject body) throws IOException {
        validateChatLength(body);
        db.execSQL("INSERT INTO journal(id,body,state,local,role) VALUES(?,?,'queued',1,'user')",
            new Object[]{UUID.randomUUID().toString(),body.toString()});
    }
    private static void validateChatLength(JSONObject body) throws InvalidInput {
        String text = body.optString("text", "").trim();
        if (text.codePointCount(0, text.length()) > MAX_CHAT_CHARS) {
            throw new InvalidInput("单条消息最多 100000 字，请分开发送");
        }
    }
    void markSendFailed(String id) {
        db.execSQL("UPDATE journal SET state=? WHERE id=? AND local=1 AND state='queued'",
            new Object[]{SEND_FAILED, id});
    }
    void discardSendFailed(String id) {
        db.delete("journal", "id=? AND local=1 AND state=?", new String[]{id, SEND_FAILED});
    }
    boolean validateQueuedInput(String id, JSONObject body) {
        try {
            validateChatLength(body);
            return true;
        } catch (InvalidInput rejected) {
            markSendFailed(id);
            return false;
        }
    }
    private static String avatarPreference(String role) {
        if ("user".equals(role)) return "avatar_user_ver";
        if ("assistant".equals(role)) return "avatar_assistant_ver";
        throw new IllegalArgumentException("头像角色无效");
    }
    private static boolean isAvatarVersion(String version) {
        return version.matches("[a-f0-9]{16}");
    }
    String avatarVersion(String role) {
        return pref.getString(avatarPreference(role), "");
    }
    private void saveAvatarVersions(JSONObject versions) {
        if (versions == null) return;
        SharedPreferences.Editor edit = pref.edit();
        boolean changed = false;
        for (String role : AVATAR_ROLES) {
            String version = versions.optString(role, "");
            if (!version.isEmpty() && !isAvatarVersion(version)) continue;
            if (version.equals(avatarVersion(role))) continue;
            edit.putString(avatarPreference(role), version);
            changed = true;
        }
        if (changed) edit.apply();
    }
    File avatarFile(String role) {
        String version = avatarVersion(role);
        if (!isAvatarVersion(version)) return null;
        File file = new File(home, "avatars/" + role + "_" + version + ".png");
        return file.isFile() ? file : null;
    }
    File fetchAvatar(String role, String version) throws Exception {
        avatarPreference(role);
        if (!isAvatarVersion(version)) throw new IllegalArgumentException("头像版本无效");
        File directory = new File(home, "avatars");
        File file = new File(directory, role + "_" + version + ".png");
        if (file.isFile()) return file;
        byte[] png = request("/avatars/" + role + "?v=" + version, null);
        if (!hex(MessageDigest.getInstance("SHA-256").digest(png)).startsWith(version))
            throw new IOException("头像已更新，请重试");
        synchronized (AVATAR_STATE_LOCK) {
            if (!version.equals(avatarVersion(role))) return null;
            if (file.isFile()) return file;
            if (!directory.isDirectory() && !directory.mkdirs()) throw new IOException("无法保存头像");
            File part = File.createTempFile("avatar-", ".tmp", directory);
            try {
                Files.write(part.toPath(), png);
                Files.move(part.toPath(), file.toPath(), java.nio.file.StandardCopyOption.ATOMIC_MOVE);
            } finally {
                part.delete();
            }
            File[] older = directory.listFiles((dir, name) -> name.matches(role + "_[a-f0-9]{16}\\.png"));
            if (older != null) for (File cached : older) if (!cached.equals(file)) cached.delete();
        }
        return file;
    }
    void uploadAvatar(String role, byte[] pngOrJpeg) throws Exception {
        avatarPreference(role);
        JSONObject result = json("/avatars/" + role, obj("data", Base64.encodeToString(pngOrJpeg, Base64.NO_WRAP)));
        synchronized (AVATAR_STATE_LOCK) {
            saveAvatarVersions(result.getJSONObject("avatars"));
            avatarUploadRevision++;
        }
    }
    File picture(String key)throws IOException{
        if(!key.matches("[0-9a-f]{64}"))throw new IOException("无效图片编号");
        File file=new File(home,"pictures/"+key);
        if(file.exists())return file;
        return new File(home,"replica/"+pref.getString("version","")+"/media/companion-pictures/"+key);
    }
    File pictureForDisplay(String key) throws Exception {
        File local = picture(key);
        if (local.isFile() && pictureMatches(local, key)) return local;

        File cached = new File(home, "picture-cache/" + key);
        if (cached.isFile() && pictureMatches(cached, key)) return cached;

        byte[] bytes = request("/pictures/" + key, null);
        if (!key.equals(hex(MessageDigest.getInstance("SHA-256").digest(bytes)))) {
            throw new IOException("图片校验失败");
        }
        File dir = cached.getParentFile();
        if (!dir.isDirectory() && !dir.mkdirs() && !dir.isDirectory()) throw new IOException("无法创建图片缓存");
        File tmp = File.createTempFile("pic", ".tmp", dir);
        try {
            Files.write(tmp.toPath(), bytes);
            Files.move(tmp.toPath(), cached.toPath(), java.nio.file.StandardCopyOption.REPLACE_EXISTING);
            return cached;
        } finally {
            tmp.delete();
        }
    }
    private boolean pictureMatches(File file, String key) throws GeneralSecurityException {
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        try (InputStream in = new DigestInputStream(new FileInputStream(file), digest)) {
            byte[] buffer = new byte[16384];
            while (in.read(buffer) != -1) { /* The stream updates the digest. */ }
            return key.equals(hex(digest.digest()));
        } catch (IOException e) {
            return false;
        }
    }
    void removeSticker(String path)throws Exception{
        if (!path.matches("/my-stickers/u-[0-9a-f]{64}")) throw new IOException("无法删除这张表情");
        requestAt(activeEndpoint(),path,"DELETE",null);
    }
    String keepPicture(String encoded)throws Exception{
        if(encoded.length()>11184812)throw new IOException("原图超过 8 MiB");
        byte[] bytes=Base64.decode(encoded,Base64.DEFAULT);
        String key=hex(MessageDigest.getInstance("SHA-256").digest(bytes));
        File dir=new File(home,"pictures");dir.mkdirs();
        File dest=new File(dir,key);
        if(!dest.isFile()){
            File tmp=File.createTempFile("pic",".tmp",dir);
            try{Files.write(tmp.toPath(),bytes);Files.move(tmp.toPath(),dest.toPath(),java.nio.file.StandardCopyOption.REPLACE_EXISTING);}
            finally{tmp.delete();}
        }
        return key;
    }
    void uploadPictures(JSONObject body)throws Exception{
        for(String field:new String[]{"picture","original"}){
            if(!body.has(field))continue;
            String key=body.getString(field);
            if (!key.matches("[0-9a-f]{64}")) throw new InvalidInput("无效图片编号");
            String marker="photo-upload-"+key;
            if(pref.getBoolean(marker,false))continue;
            File localPicture = picture(key);
            if (!localPicture.isFile()) throw new InvalidInput("待发送的照片已不可用");
            byte[] bytes=Files.readAllBytes(localPicture.toPath());
            String received=uploadPicture(bytes);
            if(!key.equals(received))throw new IOException("电脑接收的图片校验失败");
            pref.edit().putBoolean(marker,true).commit();
        }
    }
    String uploadPicture(byte[] bytes) throws Exception {
        String received = json("/pictures", obj("data", Base64.encodeToString(bytes, Base64.NO_WRAP))).getString("picture");
        if (!received.equals(hex(MessageDigest.getInstance("SHA-256").digest(bytes)))) {
            throw new IOException("电脑接收的图片校验失败");
        }
        return received;
    }
    void pull() throws Exception{
        long cursor=pref.getLong("cursor",0);
        while(true){
            JSONArray events=json("/events?after="+cursor,null).getJSONArray("events");
            for(int i=0;i<events.length();i++){
                JSONObject e=events.getJSONObject(i);
                JSONObject body=e.getJSONObject("body");
                String id=e.getString("id"), state=e.getString("state"), role=body.optString("role");
                cursor=e.getLong("seq");
                db.execSQL("INSERT OR IGNORE INTO journal(id,body,state,local) VALUES(?,?,?,0)",
                    new Object[]{id,body.toString(),state});
                db.execSQL("UPDATE journal SET body=?,state=?,local=0,role=?,seq=CASE WHEN ?>0 AND seq>0 THEN seq ELSE ? END,impression=NULL WHERE id=?",
                    new Object[]{body.toString(),state,role,body.optInt("media_version"),cursor,id});
            }
            pref.edit().putLong("cursor",cursor).commit();
            if(events.length()<200)break;
        }
    }
    void synchronize(JSONObject status)throws Exception{
        // Stop independent generation durably BEFORE transmitting any return records.
        pref.edit().putBoolean("active",false).putBoolean("syncing",true).commit();
        JSONArray pending=new JSONArray();
        try(Cursor c=db.rawQuery("SELECT id,body,state,impression FROM journal WHERE local=1 AND state IN ('queued','done') ORDER BY rowid",null)){
            while(c.moveToNext()) {
                String id = c.getString(0), state = c.getString(2);
                JSONObject body = new JSONObject(c.getString(1));
                if ("queued".equals(state)) {
                    if (!prepareQueuedInput(id, body)) continue;
                } else {
                    uploadPictures(body);
                }
                JSONObject event = obj("id", id, "body", body, "state", state);
                if ("done".equals(state) && "assistant".equals(body.optString("role"))
                        && !c.isNull(3) && !c.getString(3).isEmpty())
                    event.put("character_impression", c.getString(3));
                pending.put(event);
            }
        }
        JSONObject job=json("/sync",obj("events",pending,"epoch",pref.getLong("epoch",-1)));
        JSONObject snap=job.getJSONObject("snapshot"), files=snap.getJSONObject("files");
        String version=snap.getString("id");
        if(!version.matches("[a-f0-9]{64}"))throw new IOException("快照标识无效");
        ReplicaFiles.verify(files,version);
        File chunks=new File(home,"chunks");chunks.mkdirs();
        File base=new File(home,"replica/"+version);base.mkdirs();
        String previous=pref.getString("version","");
        File oldBase=new File(home,"replica/"+previous);
        JSONObject oldFiles=previous.isEmpty()?new JSONObject():MobileMemory.readJson(new File(oldBase,".layout"));
        long missing=ReplicaFiles.missingDownload(files,chunks),available=home.getUsableSpace();
        pref.edit().putLong("missingBytes",missing).putLong("freeBytes",available).apply();
        if(available<missing)throw new IOException("存储空间不足，待传 "+(missing/1048576)+" MiB，可用 "+(available/1048576)+" MiB");
        for(Iterator<String> keys=files.keys();keys.hasNext();){
            String name=keys.next();File dest=new File(base,name);
            if(!dest.getCanonicalPath().startsWith(base.getCanonicalPath()+File.separator))throw new IOException("无效文件路径");
            dest.getParentFile().mkdirs();
            JSONObject item=files.getJSONObject(name);
            if(expired(item)){if(dest.exists())dest.delete();continue;}
            if(!name.endsWith(".db")&&ReplicaFiles.reuse(new File(oldBase,name),dest,oldFiles.optJSONObject(name),item))continue;
            JSONArray parts=item.getJSONArray("parts");
            File tmp=new File(dest.getParentFile(),dest.getName()+".part");
            try(FileOutputStream out=new FileOutputStream(tmp)){
                for(int j=0;j<parts.length();j++){
                    String hash=parts.getString(j);
                    if(!hash.matches("[a-f0-9]{64}"))throw new IOException("无效分块");
                    File cached=new File(chunks,hash);
                    byte[] bytes=cached.isFile()?Files.readAllBytes(cached.toPath()):new byte[0];
                    if(!hex(MessageDigest.getInstance("SHA-256").digest(bytes)).equals(hash)){
                        bytes=request("/chunks/"+hash,null);
                        if(!hex(MessageDigest.getInstance("SHA-256").digest(bytes)).equals(hash))throw new IOException("文件校验失败");
                        Files.write(cached.toPath(),bytes);
                    }
                    out.write(bytes);
                }
                out.getFD().sync();
            }
            if(tmp.length()!=item.getLong("size")||!tmp.renameTo(dest))throw new IOException("文件保存失败");
        }
        // Prove this Android SQLite build can read the installed baseline before accepting control.
        JSONObject counts=new JSONObject();
        try(SQLiteDatabase memory=SQLiteDatabase.openDatabase(new File(base,"mutsumi.db").getPath(),null,SQLiteDatabase.OPEN_READONLY)){
            for(String table:new String[]{"messages","episodes","evidence"}){
                try(Cursor c=memory.rawQuery("SELECT count(*) FROM "+table,null)){c.moveToFirst();counts.put(table,c.getLong(0));}
            }
        }
        JSONArray queued=new JSONArray();
        for(int n=0;n<pending.length();n++)if("queued".equals(pending.getJSONObject(n).getString("state")))queued.put(pending.getJSONObject(n));
        pull();
        JSONObject receipt=obj("proof",job.getString("proof"),"id",version,"events",queued,"counts",counts);
        File layout=new File(base,".layout.tmp");
        Files.write(layout.toPath(),files.toString().getBytes("UTF-8"));
        Files.move(layout.toPath(),new File(base,".layout").toPath(),java.nio.file.StandardCopyOption.REPLACE_EXISTING);
        pref.edit().putString("pendingGrant",receipt.toString()).commit();
        installGrant(receipt,status.getString("boot"));
        pull();
        cleanReplica(base,files,chunks);
    }
    void installGrant(JSONObject receipt,String boot)throws Exception{
        String version=receipt.getString("id");
        JSONObject committed=json("/commit",receipt);
        boolean active="phone".equals(committed.getString("owner"));
        long epoch=committed.getLong("epoch");
        if(!pref.edit().putString("version",version).putLong("epoch",epoch).putLong("ackPending",epoch)
           .putString("boot",boot).putBoolean("syncing",false).putBoolean("active",active).remove("pendingGrant").commit())
            throw new IOException("保存交接回执失败");
        acknowledge(epoch);
    }
    private void acknowledge(long epoch)throws Exception{
        json("/ack",obj("epoch",epoch));
        pref.edit().remove("ackPending").commit();
    }
    void cleanReplica(File base,JSONObject files,File chunks)throws Exception{
        // The fully installed snapshot is now authoritative. Remove superseded file versions.
        File[] old=base.getParentFile().listFiles();
        if(old!=null)for(File file:old)if(!file.equals(base))discardTree(file,base.getParentFile());
        Set<String> needed=new HashSet<>();
        for(Iterator<String> it=files.keys();it.hasNext();){
            String name=it.next();
            JSONObject entry=files.getJSONObject(name);
            if(expired(entry)&&name.matches("media/shared-originals/[a-f0-9]{64}")){
                Files.deleteIfExists(new File(base,name).toPath());continue;
            }
            JSONArray parts=entry.getJSONArray("parts");
            for(int n=0;n<parts.length();n++)needed.add(parts.getString(n));
        }
        File[] blocks=chunks.listFiles();
        if(blocks!=null)for(File block:blocks)if(!needed.contains(block.getName()))block.delete();
    }
    static boolean expired(JSONObject item){return item.has("expires")&&item.optLong("expires",0)<=System.currentTimeMillis()/1000;}
    long nextPrune=0;
    void pruneExpired()throws Exception{
        long now=System.currentTimeMillis();
        if(now<nextPrune||pref.getBoolean("syncing",false))return;
        File base=new File(home,"replica/"+pref.getString("version",""));
        File layout=new File(base,".layout");
        if(layout.isFile())cleanReplica(base,new JSONObject(new String(Files.readAllBytes(layout.toPath()),"UTF-8")),new File(home,"chunks"));
        nextPrune=now+60000;
    }
    static void discardTree(File file,File parent)throws IOException{
        if(!file.getCanonicalPath().startsWith(parent.getCanonicalPath()+File.separator))throw new IOException("无效快照路径");
        File[] children=file.listFiles();
        if(children!=null)for(File child:children)discardTree(child,parent);
        if(!file.delete()&&file.exists())throw new IOException("旧快照清理失败");
    }
    private boolean prepareQueuedInput(String id, JSONObject body) throws Exception {
        if (!validateQueuedInput(id, body)) return false;
        try {
            uploadPictures(body);
            return true;
        } catch (InvalidInput rejected) {
            markSendFailed(id);
            return false;
        }
    }
    JSONObject cycle()throws Exception{
        pruneExpired();
        JSONObject status;
        long revision;
        synchronized (AVATAR_STATE_LOCK) { revision = avatarUploadRevision; }
        try{status=json("/status",null);}catch(Exception e){
            if(!pref.getBoolean("refreshOnConnect",false))pref.edit().putBoolean("refreshOnConnect",true).commit();
            throw e;
        }
        synchronized (AVATAR_STATE_LOCK) {
            if (revision == avatarUploadRevision) saveAvatarVersions(status.optJSONObject("avatars"));
        }
        String zone = status.optString("timezone", "");
        if (!zone.isEmpty() && !zone.equals(pref.getString("lifeZone", "")))
            pref.edit().putString("lifeZone", zone).apply();
        String presence = status.optString("presence", "");
        String glance = status.optString("outward", "");
        if (!glance.equals(pref.getString("outward", ""))) pref.edit().putString("outward",glance).apply();
        if (!presence.equals(pref.getString("livePresence", ""))) {
            pref.edit().putString("livePresence", presence).apply();
        }
        saveMomentsNotice(status.optJSONObject(MOMENTS_NOTICE));
        boolean cloudBrain="cloud_brain".equals(status.optString("mode","local"))&&!status.optBoolean("sync_required",true);
        if(pref.getBoolean("cloudBrain",false)!=cloudBrain)pref.edit().putBoolean("cloudBrain",cloudBrain).commit();
        boolean hasLocalDone=false;
        if(cloudBrain){
            try(Cursor c=db.rawQuery("SELECT 1 FROM journal WHERE local=1 AND state='done' LIMIT 1",null)){
                hasLocalDone=c.moveToFirst();
            }
            if(!hasLocalDone){
                pref.edit().putLong("epoch",status.getLong("epoch")).putString("boot",status.getString("boot"))
                    .putBoolean("active",false).putBoolean("syncing",false).putBoolean("refreshOnConnect",false)
                    .remove("pendingGrant").remove("ackPending").commit();
            }
        }
        if(pref.contains("ackPending")){
            long pending=pref.getLong("ackPending",-1),epoch=status.getLong("epoch");
            if(pending==epoch&&"ready".equals(status.getString("phase")))acknowledge(epoch);
            else if(pending!=epoch)pref.edit().remove("ackPending").commit();
        }
        if(pref.contains("pendingGrant")){
            JSONObject grant=new JSONObject(pref.getString("pendingGrant",""));
            if(status.getString("snapshot").equals(grant.getString("id"))){
                installGrant(grant,pref.getString("boot",""));
                pull();
                return status;
            }
            pref.edit().remove("pendingGrant").commit();
        }
        boolean newBoot=!status.getString("boot").equals(pref.getString("boot",""));
        boolean follow="pc".equals(status.getString("owner"));
        boolean refresh=pref.getBoolean("refreshOnConnect",false)||
            (follow&&System.currentTimeMillis()-pref.getLong("lastBaseline",0)>15*60*1000);
        boolean needSync=cloudBrain?hasLocalDone:
            (newBoot||refresh||pref.getBoolean("syncing",false)||!"ready".equals(status.getString("phase"))||pref.getLong("epoch",-1)!=status.getLong("epoch"));
        if(needSync){
            synchronize(status);
            pref.edit().putLong("lastBaseline",System.currentTimeMillis()).putBoolean("refreshOnConnect",false).commit();
            return status;
        }
        if(pref.getBoolean("active",false))return status;
        if(!"pc".equals(status.getString("owner")))throw new IOException("请先核对总控");
        try(Cursor c=db.rawQuery("SELECT id,body FROM journal WHERE local=1 AND state='queued' ORDER BY rowid",null)){
            while(c.moveToNext()){
                String id = c.getString(0);
                JSONObject body=new JSONObject(c.getString(1));
                if (!prepareQueuedInput(id, body)) continue;
                try {
                    json("/input", obj("id", id, "body", body));
                } catch (InvalidInput rejected) {
                    pref.edit().remove("photo-upload-" + body.optString("picture"))
                        .remove("photo-upload-" + body.optString("original")).apply();
                    markSendFailed(id);
                }
            }
        }
        pull();
        return status;
    }
}
