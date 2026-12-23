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
    private boolean darkTheme;
    private int cPaper() { return darkTheme ? 0xff141b18 : 0xfffaf9f3; }
    private int cSurface() { return darkTheme ? 0xff1c2521 : 0xfffffefa; }
    private int cStroke() { return darkTheme ? 0xff35463d : 0xffdce2d7; }
    private int cInk() { return darkTheme ? 0xffe6ede5 : 0xff21342b; }
    private int cAccent() { return darkTheme ? 0xff9bc7a8 : 0xff315c45; }

    private Peer peer;
    private WebView web;
    private ServerSocket proxyServer;
    private ExecutorService pool;
    private volatile boolean stopped;

    private int dp(int n) { return (int) (getResources().getDisplayMetrics().density * n + .5f); }

    private void styleSystemBars() {
        Window w = getWindow();
        w.addFlags(WindowManager.LayoutParams.FLAG_DRAWS_SYSTEM_BAR_BACKGROUNDS);
        w.setStatusBarColor(cPaper());
        w.setNavigationBarColor(cPaper());
        View decor = w.getDecorView();
        int mask = View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR;
        if (Build.VERSION.SDK_INT >= 27) mask |= View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR;
        int flags = decor.getSystemUiVisibility() & ~mask;
        if (!darkTheme) flags |= mask;
        decor.setSystemUiVisibility(flags);
    }

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        peer = new Peer(this);
        peer.usbSession = getIntent().getBooleanExtra("paired_usb", false) && peer.pref.contains("token");

        darkTheme = peer.pref.getBoolean("darkTheme", false);
        if (darkTheme) setTheme(android.R.style.Theme_Material_NoActionBar);
        styleSystemBars();

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(cPaper());

        LinearLayout bar = new LinearLayout(this);
        bar.setOrientation(LinearLayout.HORIZONTAL);
        bar.setGravity(Gravity.CENTER_VERTICAL);
        bar.setPadding(dp(12), dp(6), dp(12), dp(6));
        bar.setBackgroundColor(cSurface());

        Button back = new Button(this);
        back.setAllCaps(false);
        back.setText("← 聊天");
        back.setTextColor(cAccent());
        back.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        back.setBackgroundColor(Color.TRANSPARENT);
        back.setPadding(dp(8), dp(4), dp(8), dp(4));
        back.setMinWidth(0); back.setMinimumWidth(0);
        back.setOnClickListener(v -> finish());

        TextView title = new TextView(this);
        title.setText("若叶睦 · 云端控制台");
        title.setTextColor(cInk());
        title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
        title.setTypeface(null, Typeface.BOLD);
        title.setSingleLine(true);
        title.setEllipsize(android.text.TextUtils.TruncateAt.END);
        title.setGravity(Gravity.CENTER);
        title.setLayoutParams(new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        Button reload = new Button(this);
        reload.setAllCaps(false);
        reload.setText("刷新");
        reload.setTextColor(cAccent());
        reload.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        reload.setBackgroundColor(Color.TRANSPARENT);
        reload.setPadding(dp(8), dp(4), dp(8), dp(4));
        reload.setMinWidth(0); reload.setMinimumWidth(0);
        reload.setOnClickListener(v -> { if (web != null) web.reload(); });

        bar.addView(back);
        bar.addView(title);
        bar.addView(reload);

        View divider = new View(this);
        divider.setBackgroundColor(cStroke());
        divider.setLayoutParams(new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(1)));

        web = new WebView(this);
        web.setBackgroundColor(cPaper());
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
            // Set the console preference on this ephemeral origin before Vue initializes.
            String origin = "http://127.0.0.1:" + port + "/";
            String target = org.json.JSONObject.quote(origin + suffix).replace("<", "\\u003c");
            String bootstrap = "<script>try{localStorage.setItem('mutsumi.theme','"
                    + (darkTheme ? "dark" : "light") + "')}catch(e){}location.replace(" + target + ")</script>";
            web.loadDataWithBaseURL(origin + "theme-init", bootstrap, "text/html", "UTF-8", null);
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
