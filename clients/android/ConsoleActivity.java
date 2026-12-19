package app.mutsumi.community;

import android.app.Activity;
import android.graphics.Color;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.util.TypedValue;
import android.view.*;
import android.webkit.*;
import android.widget.*;
import java.io.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.util.*;
import java.util.concurrent.*;

public final class ConsoleActivity extends Activity {
    private static final int BG_PAPER = Color.rgb(244, 243, 236);
    private static final int STROKE_LINE = Color.rgb(218, 224, 213);
    private static final int INK_PRIMARY = Color.rgb(33, 52, 43);
    private static final int ACCENT_PINE = Color.rgb(49, 92, 69);

    private Peer peer;
    private WebView web;
    private ServerSocket proxyServer;
    private ExecutorService pool;
    private volatile boolean stopped;

    private int dp(int n) { return (int) (getResources().getDisplayMetrics().density * n + .5f); }

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        peer = new Peer(this);
        peer.usbSession = getIntent().getBooleanExtra("paired_usb", false) && peer.pref.contains("token");

        Window w = getWindow();
        w.addFlags(WindowManager.LayoutParams.FLAG_DRAWS_SYSTEM_BAR_BACKGROUNDS);
        w.setStatusBarColor(BG_PAPER);
        w.setNavigationBarColor(BG_PAPER);
        View decor = w.getDecorView();
        int flags = decor.getSystemUiVisibility() | View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR;
        if (Build.VERSION.SDK_INT >= 27) flags |= View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR;
        decor.setSystemUiVisibility(flags);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(BG_PAPER);

        LinearLayout bar = new LinearLayout(this);
        bar.setOrientation(LinearLayout.HORIZONTAL);
        bar.setGravity(Gravity.CENTER_VERTICAL);
        bar.setPadding(dp(12), dp(6), dp(12), dp(6));
        bar.setBackgroundColor(BG_PAPER);

        Button back = new Button(this);
        back.setAllCaps(false);
        back.setText("← 聊天");
        back.setTextColor(ACCENT_PINE);
        back.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        back.setBackgroundColor(Color.TRANSPARENT);
        back.setPadding(dp(8), dp(4), dp(8), dp(4));
        back.setMinWidth(0); back.setMinimumWidth(0);
        back.setOnClickListener(v -> finish());

        TextView title = new TextView(this);
        title.setText("若叶睦 · 云端控制台");
        title.setTextColor(INK_PRIMARY);
        title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
        title.setTypeface(null, Typeface.BOLD);
        title.setGravity(Gravity.CENTER);
        title.setLayoutParams(new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        Button reload = new Button(this);
        reload.setAllCaps(false);
        reload.setText("刷新");
        reload.setTextColor(ACCENT_PINE);
        reload.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        reload.setBackgroundColor(Color.TRANSPARENT);
        reload.setPadding(dp(8), dp(4), dp(8), dp(4));
        reload.setMinWidth(0); reload.setMinimumWidth(0);
        reload.setOnClickListener(v -> { if (web != null) web.reload(); });

        bar.addView(back);
        bar.addView(title);
        bar.addView(reload);

        View divider = new View(this);
        divider.setBackgroundColor(STROKE_LINE);
        divider.setLayoutParams(new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(1)));

        web = new WebView(this);
        web.setLayoutParams(new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));
        WebSettings ws = web.getSettings();
        ws.setJavaScriptEnabled(true);
        ws.setDomStorageEnabled(true);
        ws.setDatabaseEnabled(true);
        ws.setCacheMode(WebSettings.LOAD_NO_CACHE);
        web.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest req) {
                Uri u = req.getUrl();
                if (u != null && "127.0.0.1".equals(u.getHost())) return false;
                return true;
            }
        });
        web.setWebChromeClient(new WebChromeClient());

        root.addView(bar);
        root.addView(divider);
        root.addView(web);

        root.setOnApplyWindowInsetsListener((v, insets) -> {
            int l = 0, t = 0, r = 0, b = 0;
            if (Build.VERSION.SDK_INT >= 30) {
                android.graphics.Insets sys = insets.getInsets(
                    WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
                l = sys.left; t = sys.top; r = sys.right; b = sys.bottom;
            } else {
                l = insets.getSystemWindowInsetLeft();
                t = insets.getSystemWindowInsetTop();
                r = insets.getSystemWindowInsetRight();
                b = insets.getSystemWindowInsetBottom();
            }
            v.setPadding(l, t, r, b);
            return insets;
        });
        setContentView(root);

        try {
            int port = startLoopbackBridge();
            String hash = getIntent().getStringExtra("hash");
            String suffix = (hash != null && !hash.isEmpty()) ? ("#" + hash) : "";
            web.loadUrl("http://127.0.0.1:" + port + "/" + suffix);
        } catch (Exception e) {
            Toast.makeText(this, "控制台启动失败：" + e.getMessage(), Toast.LENGTH_LONG).show();
            finish();
        }
    }

    private int startLoopbackBridge() throws IOException {
        proxyServer = new ServerSocket(0, 32, InetAddress.getByName("127.0.0.1"));
        int port = proxyServer.getLocalPort();
        pool = Executors.newCachedThreadPool();
        pool.execute(() -> {
            while (!stopped) {
                try {
                    Socket s = proxyServer.accept();
                    pool.execute(() -> handleClient(s));
                } catch (IOException ignored) {
                    if (stopped) break;
                }
            }
        });
        return port;
    }

    private void handleClient(Socket sock) {
        try (Socket s = sock) {
            s.setSoTimeout(30000);
            BufferedInputStream in = new BufferedInputStream(s.getInputStream());
            OutputStream out = s.getOutputStream();
            String requestLine = readLine(in);
            if (requestLine == null || requestLine.isEmpty()) return;
            String[] parts = requestLine.split(" ");
            if (parts.length < 2) return;
            String method = parts[0], path = parts[1];
            if (!path.startsWith("/")) path = "/" + path;
            int contentLength = 0;
            String contentType = "";
            String line;
            while ((line = readLine(in)) != null && !line.isEmpty()) {
                int idx = line.indexOf(':');
                if (idx <= 0) continue;
                String k = line.substring(0, idx).trim().toLowerCase(Locale.ROOT);
                String v = line.substring(idx + 1).trim();
                if ("content-length".equals(k)) contentLength = Integer.parseInt(v);
                else if ("content-type".equals(k)) contentType = v;
            }
            byte[] body = null;
            if (contentLength > 0) {
                if (contentLength > 24 * 1024 * 1024) {
                    writeResponse(out, 413, "text/plain; charset=utf-8", "Payload Too Large".getBytes(StandardCharsets.UTF_8));
                    return;
                }
                body = new byte[contentLength];
                int off = 0;
                while (off < contentLength) {
                    int n = in.read(body, off, contentLength - off);
                    if (n < 0) break;
                    off += n;
                }
            }
            Peer.ConsoleResponse resp = peer.proxyConsole(method, path, contentType, body);
            writeResponse(out, resp.status, resp.contentType, resp.body);
        } catch (Exception e) {
            try {
                byte[] msg = ("{\"detail\":" + org.json.JSONObject.quote("控制台连接异常：" + e.getMessage()) + "}").getBytes(StandardCharsets.UTF_8);
                writeResponse(sock.getOutputStream(), 502, "application/json; charset=utf-8", msg);
            } catch (Exception ignored) {}
        }
    }

    private static String readLine(InputStream in) throws IOException {
        ByteArrayOutputStream buf = new ByteArrayOutputStream();
        int c;
        while ((c = in.read()) != -1) {
            if (c == '\r') {
                in.mark(1);
                if (in.read() != '\n') in.reset();
                break;
            }
            if (c == '\n') break;
            buf.write(c);
        }
        if (c == -1 && buf.size() == 0) return null;
        return new String(buf.toByteArray(), StandardCharsets.ISO_8859_1);
    }

    private static void writeResponse(OutputStream out, int status, String contentType, byte[] body) throws IOException {
        byte[] data = body != null ? body : new byte[0];
        String ct = (contentType != null && !contentType.isEmpty()) ? contentType : "application/octet-stream";
        String head = "HTTP/1.1 " + status + " OK\r\n"
            + "Content-Type: " + ct + "\r\n"
            + "Content-Length: " + data.length + "\r\n"
            + "Cache-Control: no-store\r\n"
            + "Connection: close\r\n\r\n";
        out.write(head.getBytes(StandardCharsets.ISO_8859_1));
        out.write(data);
        out.flush();
    }

    @Override public void onBackPressed() {
        if (web != null && web.canGoBack()) web.goBack();
        else super.onBackPressed();
    }

    @Override protected void onDestroy() {
        stopped = true;
        if (proxyServer != null) { try { proxyServer.close(); } catch (IOException ignored) {} }
        if (pool != null) pool.shutdownNow();
        if (peer != null) peer.cancelRequests();
        if (web != null) { web.destroy(); web = null; }
        super.onDestroy();
    }
}
