package app.mutsumi.community;

import android.app.AlertDialog;
import android.database.Cursor;
import android.net.Uri;
import android.provider.OpenableColumns;
import android.text.InputFilter;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.Button;
import android.widget.TextView;
import android.view.View;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Arrays;
import java.util.UUID;
import org.json.JSONObject;

/** Foreground file picker transfer. Only the acknowledgement of finish means queued. */
final class MediaUpload {
    private final CompanionActivity activity;
    private final Uri uri;
    private final String scene;
    private final String id = UUID.randomUUID().toString();
    private volatile boolean cancelled;
    private volatile boolean finishing;
    private LinearLayout row;
    private TextView label;
    private Button stop, retry;
    private String name;
    private long size;
    private JSONObject info;

    MediaUpload(CompanionActivity activity, Uri uri, String scene) {
        this.activity = activity;
        this.uri = uri;
        this.scene = scene;
    }

    private boolean gone() {
        return activity.isFinishing() || activity.isDestroyed();
    }

    void prepare() {
        activity.pictureExecutor.execute(() -> {
            try (Cursor c = activity.getContentResolver().query(uri,
                    new String[]{OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE}, null, null, null)) {
                if (c == null || !c.moveToFirst()) throw new IOException();
                name = c.getString(0);
                size = c.getLong(1);
                if (name == null || size <= 0) throw new IOException();
                if (size > 384L * 1024 * 1024) {
                    activity.notice("文件超过 384 MiB，请截取片段或分享链接");
                    return;
                }
                activity.runOnUiThread(this::prompt);
            } catch (Exception e) {
                activity.notice("无法获取文件名或大小，请先保存到本机再分享");
            }
        });
    }

    private void prompt() {
        if (gone()) return;
        EditText focus = new EditText(activity);
        focus.setHint("想和她说的话，或 09:00 到 11:00 等片段");
        focus.setFilters(new InputFilter[]{new InputFilter.LengthFilter(1000)});
        String destination = "together".equals(scene) ? "主世界" : "聊天软件";
        new AlertDialog.Builder(activity).setTitle("分享至" + destination)
            .setMessage(name + "\n原件保留 15 天，使用影音模型分析并计费。普通语音留言请使用「语音」。")
            .setView(focus).setNegativeButton("取消", null)
            .setPositiveButton("发送", (d, i) -> {
                try {
                    info = Peer.obj("id", id, "name", name, "size", size, "scene", scene,
                                    "at", System.currentTimeMillis()/1000, "focus", focus.getText().toString());
                    start();
                } catch (Exception e) { activity.notice("无法读取附件"); }
            }).show();
    }

    private void start() {
        if (gone()) return;
        if (row == null) {
            row = new LinearLayout(activity);
            label = new TextView(activity);
            label.setMaxLines(2);
            row.addView(label, new LinearLayout.LayoutParams(0, -2, 1f));
            retry = new Button(activity);
            retry.setText("重试");
            retry.setOnClickListener(v -> start());
            row.addView(retry);
            stop = new Button(activity);
            stop.setText("取消");
            stop.setOnClickListener(v -> {
                if (finishing) return;
                cancelled = true;
                activity.mediaOutbox.removeView(row);
                if (retry.getVisibility() == View.VISIBLE) activity.pictureExecutor.execute(this::discard);
            });
            row.addView(stop);
            activity.mediaOutbox.addView(row);
        }
        label.setText(name + " · 等待上传");
        retry.setVisibility(View.GONE);
        stop.setEnabled(true);
        activity.pictureExecutor.execute(this::upload);
    }

    private static final class Refused extends IOException {
        Refused(String message) { super(message); }
    }

    private JSONObject request(String suffix, byte[] block) throws Exception {
        for (int retry = 0; ; retry++) {
            if ((cancelled || gone()) && !suffix.endsWith("/cancel")) throw new IOException();
            try {
                Peer.ConsoleResponse response = activity.peer.proxyConsole("POST", "/api/clients/media-input" + suffix,
                        block == null ? "application/json" : "application/octet-stream",
                        block != null ? block : (suffix.isEmpty() ? info.toString() : "{}").getBytes(StandardCharsets.UTF_8));
                JSONObject data = new JSONObject(new String(response.body, StandardCharsets.UTF_8));
                if (response.status == 200) return data;
                if (response.status >= 500 && response.status != 507) throw new IOException();
                Object detail = data.opt("detail");
                throw new Refused(detail instanceof String ? (String)detail : "文件或参数无效，请重新选择");
            } catch (Refused denied) { throw denied; }
            catch (Exception failed) {
                if (retry >= 2 || cancelled || gone()) throw failed;
                Thread.sleep(500L * (retry + 1));
            }
        }
    }

    private void discard() {
        try { request("/" + id + "/cancel", null); } catch (Exception ignored) {}
    }

    private void progress(String message) {
        activity.runOnUiThread(() -> {
            if (!gone() && !cancelled) {
                label.setText(name + " · " + message);
                stop.setEnabled(!finishing);
            }
        });
    }

    private void transfer(JSONObject session) throws Exception {
        int chunk = session.getInt("chunk");
        long offset = session.getLong("offset");
        if (chunk < 1 || chunk > 2 * 1024 * 1024 || offset < 0 || offset > size) throw new IOException();
        byte[] buf = new byte[chunk];
        MessageDigest prefix = MessageDigest.getInstance("SHA-256");
        try (InputStream in = activity.getContentResolver().openInputStream(uri)) {
            if (in == null) throw new IOException();
            for (long skip = offset; skip > 0;) {
                int n = in.read(buf, 0, (int)Math.min(skip, chunk));
                if (n <= 0 || cancelled || gone()) throw new IOException();
                prefix.update(buf, 0, n);
                skip -= n;
            }
            if (!Peer.hex(prefix.digest()).equals(session.getString("prefix")))
                throw new Refused("文件已变化，请重新选择");
            while (offset < size && !cancelled && !gone()) {
                int length = (int)Math.min(size - offset, chunk);
                for (int pos = 0; pos < length;) {
                    int n = in.read(buf, pos, length - pos);
                    if (n <= 0) throw new Refused("文件大小发生变化，请重新选择");
                    pos += n;
                }
                byte[] block = length == chunk ? buf : Arrays.copyOf(buf, length);
                String digest = Peer.hex(MessageDigest.getInstance("SHA-256").digest(block));
                JSONObject ack = request("/" + id + "/chunk?offset=" + offset + "&digest=" + digest, block);
                offset += length;
                if (ack.getLong("offset") != offset) throw new IOException();
                progress("正在上传 · " + (100 * offset / size) + "%");
            }
            if (cancelled || gone()) throw new IOException();
            if (in.read() != -1) throw new Refused("文件长度发生变化，请重新选择");
        }
        finishing = true;
        progress("验证音视频轨道并提交…");
        if (!request("/" + id + "/finish", null).getBoolean("accepted")) throw new IOException();
    }

    private void upload() {
        try {
            JSONObject session = request("", null);
            if (!session.getBoolean("accepted")) transfer(session);
            activity.runOnUiThread(() -> {
                if (gone()) return;
                activity.mediaOutbox.removeView(row);
                activity.notice("已接收，等待影音理解");
                activity.executor.execute(activity::tick);
            });
        } catch (Exception error) {
            finishing = false;
            if (cancelled || gone() || error instanceof Refused) discard();
            activity.runOnUiThread(() -> {
                if (gone()) return;
                if (cancelled) return;
                stop.setEnabled(true);
                if (error instanceof Refused) {
                    activity.mediaOutbox.removeView(row);
                    activity.notice(error.getMessage());
                    return;
                }
                label.setText(name + " · 未收到确认");
                retry.setVisibility(View.VISIBLE);
            });
        }
    }
}
