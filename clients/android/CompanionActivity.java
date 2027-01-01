package app.mutsumi.community;

import android.Manifest;
import android.app.*;
import android.os.*;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.content.res.ColorStateList;
import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Matrix;
import android.graphics.Outline;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.Rect;
import android.graphics.RectF;
import android.graphics.Typeface;
import android.graphics.drawable.BitmapDrawable;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.RippleDrawable;
import android.text.TextUtils;
import android.util.LruCache;
import android.util.Size;
import android.util.TypedValue;
import android.view.*;
import android.widget.*;
import org.json.*;
import javax.net.ssl.HttpsURLConnection;
import java.io.*;
import java.net.URL;
import java.text.SimpleDateFormat;
import java.time.LocalDateTime;
import java.time.OffsetDateTime;
import java.time.ZoneId;
import java.time.format.DateTimeFormatter;
import java.time.format.DateTimeParseException;
import java.util.ArrayList;
import java.util.Date;
import java.util.HashMap;
import java.util.Locale;
import java.util.Objects;
import java.util.concurrent.*;

public final class CompanionActivity extends Activity {
    static volatile boolean foregroundVisible = false;
    private static final int PICK_USER_AVATAR = 21, PICK_ASSISTANT_AVATAR = 22, PICK_MOMENT_IMAGES = 23;
    private static final int MAX_MOMENT_IMAGES = 9;
    private boolean darkTheme;
    private int cPaper() { return darkTheme ? 0xff141b18 : 0xfffaf9f3; }
    private int cSurface() { return darkTheme ? 0xff1c2521 : 0xfffffefa; }
    private int cSoft() { return darkTheme ? 0xff222e28 : 0xfff2f5ee; }
    private int cTrack() { return darkTheme ? 0xff1d2923 : 0xffe4ebe0; }
    private int cUser() { return darkTheme ? 0xff243b2e : 0xffdce9d5; }
    private int cUserStroke() { return darkTheme ? 0xff3a5a46 : 0xffc1d6b8; }
    private int cStroke() { return darkTheme ? 0xff35463d : 0xffdce2d7; }
    private int cStrokeStrong() { return darkTheme ? 0xff496354 : 0xffc4d0be; }
    private int cInk() { return darkTheme ? 0xffe6ede5 : 0xff21342b; }
    private int cInkSoft() { return darkTheme ? 0xffcad5ca : 0xff364b40; }
    private int cMuted() { return darkTheme ? 0xffa3b6a8 : 0xff617267; }
    private int cAccent() { return darkTheme ? 0xff9bc7a8 : 0xff315c45; }
    private int cAccentInk() { return darkTheme ? 0xff122019 : 0xffffffff; }
    private int cAmber() { return darkTheme ? 0xffdfb765 : 0xffc89a42; }
    private int cTint() { return darkTheme ? 0xff293f32 : 0xffe4efe0; }
    private int cAmberSoft() { return darkTheme ? 0xff403524 : 0xfffbf2db; }
    private int cAmberInk() { return darkTheme ? 0xffdfb765 : 0xff8c631c; }
    private int cDanger() { return darkTheme ? 0xffffaa99 : 0xffa64632; }
    private int cDangerSoft() { return darkTheme ? 0xff462b27 : 0xfffcedea; }
    private int cUnread() { return darkTheme ? 0xffff8876 : 0xffb86450; }
    private int cMomentSoft() { return darkTheme ? 0xff222e28 : 0xffeef3ec; }
    private int cMomentInk() { return darkTheme ? 0xffcad5ca : 0xff3f5a47; }
    private int cRipple() { return darkTheme ? 0x329bc7a8 : 0x26315c45; }

    private LinearLayout navRow;
    private ScrollView drawer;
    private Button plus, chatTab;

    Peer peer;
    TextView status, history;
    EditText draft;
    // "all" is only a history filter. Journal entries always carry a concrete scene.
    String scene = "all";
    LinearLayout encounterBar;
    TextView outwardLine;
    String privateThought = "";
    private String latestScene = "remote";
    private String livePresence = "";
    volatile boolean started, closed;
    ScheduledExecutorService executor = Executors.newSingleThreadScheduledExecutor();
    final ExecutorService pictureExecutor = Executors.newSingleThreadExecutor();
    final ScheduledExecutorService avatarExecutor = Executors.newSingleThreadScheduledExecutor();
    private final ExecutorService momentsExecutor = Executors.newSingleThreadExecutor();
    final LruCache<String, Bitmap> pictureThumbnails = new LruCache<String, Bitmap>(16 * 1024 * 1024) {
        @Override protected int sizeOf(String key, Bitmap bitmap) { return bitmap.getAllocationByteCount(); }
    };
    final LruCache<String, Size> pictureSizes = new LruCache<>(700);
    final LruCache<String, Long> pictureRetryTimes = new LruCache<>(350);
    final ArrayList<InlinePicture> inlinePictures = new ArrayList<>();
    final ArrayList<ChatAvatar> chatAvatars = new ArrayList<>();
    final HashMap<String, View> messageRows = new HashMap<>();
    final HashMap<String, File> chatAvatarFiles = new HashMap<>();
    final HashMap<String, Bitmap> chatAvatarBitmaps = new HashMap<>();
    private AlertDialog avatarCropDialog;
    boolean pictureLoading, picturesNeedRefresh;
    ScrollView scroll;
    LinearLayout frame, chatList;
    LinearLayout picturePreview, quotePreview;
    String stagedPicture = "", stagedOriginal = "";
    JSONObject activeQuote;
    boolean stickyBottom = true;
    FrameLayout avatarCard;
    Button allTab, remoteTab, togetherTab, momentsTab, sendBtn;
    private View momentsUnread, chatDivider, chatComposer, chatSearchButton;
    private ScrollView momentsScroll;
    private LinearLayout momentsFeed, momentOutbox;
    LinearLayout mediaOutbox;
    private final ExecutorService publishingQueue = Executors.newSingleThreadExecutor();
    private static final String OUTGOING = "outgoingMoment.";

    private TextView momentsStatus;
    private boolean momentsVisible, momentsLoading, momentsReload, searchVisibleBeforeMoments;
    private long momentsFetchedAt, momentsLoadedSeq;
    private String momentsSignature;
    private MomentComposer momentComposer;
    private final ArrayList<ChatAvatar> momentCoverAvatars = new ArrayList<>();
    private final ArrayList<ChatAvatar> momentFeedAvatars = new ArrayList<>();
    private final ArrayList<InlinePicture> momentPictures = new ArrayList<>();
    private final SharedPreferences.OnSharedPreferenceChangeListener momentNoticeListener = (preferences, key) -> {
        if (Peer.MOMENTS_NOTICE.equals(key)) runOnUiThread(this::syncMomentNotice);
    };
    TextView updateBanner, searchCountView;
    LinearLayout searchBar;
    EditText searchInput;
    String searchQuery = "";
    final Runnable bottomScroll = () -> {
        if (!closed && stickyBottom && searchQuery.isEmpty()) scroll.scrollTo(0, bottomScrollY());
    };
    int searchIndex = -1;
    private View highlightedCard;
    java.util.ArrayList<View> searchMatchViews = new java.util.ArrayList<>();
    java.util.HashSet<String> toggledCues = new java.util.HashSet<>();
    JSONObject pendingRelease;
    long promptedVersionCode;
    volatile boolean otaBusy, stageBusy, stageReady;
    String lastRenderKey = "";
    String lastReactedEventId = "";
    JSONObject pendingReaction;
    android.webkit.WebView avatar;
    String avatarFile = "";
    android.media.MediaPlayer voicePlayer;
    private Button playingVoiceButton;

    int dp(int n) { return (int) (getResources().getDisplayMetrics().density * n + .5f); }

    GradientDrawable roundedBg(int fill, int stroke, int strokeDp, int radiusDp) {
        GradientDrawable d = new GradientDrawable();
        d.setColor(fill);
        d.setCornerRadius(dp(radiusDp));
        if (strokeDp > 0) d.setStroke(dp(strokeDp), stroke);
        return d;
    }

    GradientDrawable bubbleBg(boolean mine) {
        GradientDrawable d = new GradientDrawable();
        if (mine) {
            d.setOrientation(GradientDrawable.Orientation.TL_BR);
            if (darkTheme) d.setColor(cUser());
            else d.setColors(new int[]{0xffe1eed9, 0xffd7e7cf});
        } else d.setColor(cSurface());
        d.setStroke(dp(1), mine ? cUserStroke() : cStroke());
        float big = dp(18), tail = dp(5);
        d.setCornerRadii(mine
                ? new float[]{big, big, big, big, tail, tail, big, big}
                : new float[]{big, big, big, big, big, big, tail, tail});
        return d;
    }

    Drawable interactiveBg(int fill, int stroke, int strokeDp, int radiusDp) {
        GradientDrawable content = roundedBg(fill, stroke, strokeDp, radiusDp);
        GradientDrawable mask = roundedBg(Color.WHITE, 0, 0, radiusDp);
        return new RippleDrawable(ColorStateList.valueOf(cRipple()), content, mask);
    }

    Drawable loadIcon(String name, int sizeDp) {
        if (name == null) return null;
        try (InputStream stream = getAssets().open("icons/" + name + ".png")) {
            BitmapFactory.Options options = new BitmapFactory.Options();
            options.inSampleSize = 2;
            Bitmap bitmap = BitmapFactory.decodeStream(stream, null, options);
            if (bitmap != null) {
                Drawable art = new BitmapDrawable(getResources(), bitmap);
                int px = dp(sizeDp);
                art.setBounds(0, 0, px, px);
                return art;
            }
        } catch (IOException ignored) {}
        return null;
    }

    Button makePillButton(String title, String icon, int iconDp, int fill, int stroke, int textColor, int heightDp, Runnable tap) {
        return makePillButton(title, icon, iconDp, fill, stroke, textColor, heightDp, view -> tap.run());
    }

    private Button makePillButton(String title, String icon, int iconDp, int fill, int stroke, int textColor,
                                  int heightDp, View.OnClickListener tap) {
        Button button = new Button(this);
        button.setAllCaps(false);
        button.setText(title);
        button.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        button.setTextColor(textColor);
        button.setGravity(Gravity.CENTER);
        button.setMinWidth(0);
        button.setMinimumWidth(0);
        button.setMinHeight(dp(heightDp));
        button.setMinimumHeight(dp(heightDp));
        button.setPadding(dp(10), dp(4), dp(10), dp(4));
        button.setBackground(interactiveBg(fill, stroke, stroke != 0 ? 1 : 0, heightDp / 2));
        button.setStateListAnimator(null);
        Drawable art = loadIcon(icon, iconDp);
        if (art != null) {
            if (darkTheme) art.setTint(textColor);
            button.setCompoundDrawables(art, null, null, null);
            button.setCompoundDrawablePadding(dp(5));
        }
        button.setOnClickListener(tap);
        return button;
    }

    private AlertDialog.Builder dialogBuilder() {
        return new AlertDialog.Builder(this) {
            @Override public AlertDialog create() {
                AlertDialog dialog = super.create();
                dialog.setOnShowListener(ignored -> {
                    dialog.getWindow().setBackgroundDrawable(roundedBg(cSurface(), cStroke(), 1, 18));
                    for (int id : new int[]{AlertDialog.BUTTON_POSITIVE, AlertDialog.BUTTON_NEGATIVE,
                            AlertDialog.BUTTON_NEUTRAL}) {
                        Button action = dialog.getButton(id);
                        if (action != null) action.setTextColor(cAccent());
                    }
                    TextView message = dialog.findViewById(android.R.id.message);
                    if (message != null) message.setTextColor(cInkSoft());
                });
                return dialog;
            }
        };
    }

    void styleSystemBars() {
        Window window = getWindow();
        window.addFlags(WindowManager.LayoutParams.FLAG_DRAWS_SYSTEM_BAR_BACKGROUNDS);
        window.setStatusBarColor(cPaper());
        window.setNavigationBarColor(cSurface());
        View decor = window.getDecorView();
        int mask = View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR;
        if (Build.VERSION.SDK_INT >= 27) mask |= View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR;
        int flags = decor.getSystemUiVisibility() & ~mask;
        if (!darkTheme) flags |= mask;
        decor.setSystemUiVisibility(flags);
    }

    private String sendScene() {
        if (!"all".equals(scene)) return scene;
        return livePresence.isEmpty() ? latestScene : livePresence;
    }

    private void updateDestination() {
        String presence = peer.pref.getString("livePresence", "");
        livePresence = !peer.pref.getBoolean("active", false) && !peer.pref.getBoolean("refreshOnConnect", false)
                && ("remote".equals(presence) || "together".equals(presence)) ? presence : "";
        String destination = "together".equals(sendScene()) ? "面对面" : "线上";
        sendBtn.setContentDescription("发送到" + destination);
        draft.setHint("面对面".equals(destination) ? "对她说…" : "发消息…");
        allTab.setText("all".equals(scene) ? "自动 · " + destination : "自动");
        allTab.setContentDescription("全部对话，自动选择发送场景，当前" + destination);
        if (encounterBar != null) {
            boolean face = "together".equals(sendScene());
            encounterBar.setVisibility(face ? View.VISIBLE : View.GONE);
            String line = "together".equals(livePresence) ? peer.pref.getString("outward","") : "";
            outwardLine.setText(line);
            outwardLine.setVisibility(face && !line.isEmpty() ? View.VISIBLE : View.GONE);
        }
    }

    void updateSceneTabs() {
        styleSceneTab(allTab, !momentsVisible && "all".equals(scene));
        styleSceneTab(remoteTab, !momentsVisible && "remote".equals(scene));
        styleSceneTab(togetherTab, !momentsVisible && "together".equals(scene));
        styleSceneTab(momentsTab, momentsVisible);
        styleSceneTab(chatTab, !momentsVisible);
    }

    private void styleSceneTab(Button tab, boolean selected) {
        tab.setBackground(interactiveBg(selected ? cAccent() : Color.TRANSPARENT, 0, 0, 18));
        tab.setTextColor(selected ? cAccentInk() : cInkSoft());
        tab.setTypeface(null, selected ? Typeface.BOLD : Typeface.NORMAL);
        tab.setSelected(selected);
        tab.setElevation(selected ? dp(2) : 0);
    }

    private void switchScene(String next) {
        if (momentsVisible) setMomentsVisible(false);
        if (next.equals(scene)) return;
        ("all".equals(next) ? allTab : "remote".equals(next) ? remoteTab : togetherTab)
            .performHapticFeedback(android.view.HapticFeedbackConstants.VIRTUAL_KEY);
        scene = next;
        searchIndex = -1;
        render();
        scrollToBottom(true);
    }

    private int bottomScrollY() {
        return Math.max(0, chatList.getHeight() - scroll.getHeight());
    }

    private void scrollToBottom(boolean force) {
        if (closed || !searchQuery.isEmpty() || (!force && !stickyBottom)) return;
        stickyBottom = true;
        scroll.removeCallbacks(bottomScroll);
        scroll.post(bottomScroll);
        scroll.postDelayed(bottomScroll, 120);
    }

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        peer = new Peer(this);
        darkTheme = peer.pref.getBoolean("darkTheme", false);
        if (darkTheme) setTheme(android.R.style.Theme_Material_NoActionBar);
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission("android.permission.POST_NOTIFICATIONS")
                != PackageManager.PERMISSION_GRANTED && !peer.pref.getBoolean("askedNotifyPerm", false)) {
            peer.pref.edit().putBoolean("askedNotifyPerm", true).apply();
            requestPermissions(new String[]{"android.permission.POST_NOTIFICATIONS"}, 301);
        }
        if (state != null) scene = state.getString("scene", "all");
        Peer.cleanupOtaCache(getCacheDir());
        peer.usbSession = getIntent().getBooleanExtra("paired_usb", false) && peer.pref.contains("token");
        styleSystemBars();

        frame = new LinearLayout(this);
        frame.setOrientation(LinearLayout.VERTICAL);
        frame.setBackgroundColor(cPaper());
        frame.setOnApplyWindowInsetsListener((v, i) -> {
            v.setPadding(0, i.getSystemWindowInsetTop(), 0, i.getSystemWindowInsetBottom());
            return i;
        });
        setContentView(frame);

        // Top AppBar
        LinearLayout topShell = new LinearLayout(this);
        topShell.setOrientation(LinearLayout.VERTICAL);
        topShell.setBackgroundColor(cSurface());
        topShell.setElevation(dp(1));
        frame.addView(topShell, new LinearLayout.LayoutParams(-1, -2));

        LinearLayout header = new LinearLayout(this);
        header.setGravity(Gravity.CENTER_VERTICAL);
        header.setPadding(dp(12), dp(10), dp(12), dp(10));
        boolean compact = getResources().getConfiguration().screenWidthDp < 420;
        topShell.addView(header, new LinearLayout.LayoutParams(-1, -2));

        FrameLayout avatarWrap = new FrameLayout(this);
        avatarWrap.setBackground(roundedBg(cSurface(), cAmber(), 2, 14));
        avatarWrap.setElevation(dp(2));
        avatarWrap.setPadding(dp(2), dp(2), dp(2), dp(2));
        ImageView badge = new ImageView(this);
        badge.setImageResource(getApplicationInfo().icon);
        badge.setScaleType(ImageView.ScaleType.CENTER_CROP);
        badge.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        badge.setClipToOutline(true);
        badge.setOutlineProvider(new ViewOutlineProvider() {
            @Override public void getOutline(View view, Outline outline) {
                outline.setRoundRect(0, 0, view.getWidth(), view.getHeight(), dp(11));
            }
        });
        avatarWrap.addView(badge, new FrameLayout.LayoutParams(-1, -1));
        header.addView(avatarWrap, new LinearLayout.LayoutParams(dp(42), dp(42)));

        LinearLayout titleBox = new LinearLayout(this);
        titleBox.setOrientation(LinearLayout.VERTICAL);
        titleBox.setPadding(dp(10), 0, dp(8), 0);
        TextView title = new TextView(this);
        title.setText("若叶睦");
        title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 22);
        title.setSingleLine(true);
        title.setLetterSpacing(.04f);
        title.setAutoSizeTextTypeUniformWithConfiguration(15, 22, 1, TypedValue.COMPLEX_UNIT_SP);
        title.setTypeface(Typeface.SERIF, Typeface.BOLD);
        title.setTextColor(cInk());
        titleBox.addView(title);
        status = new TextView(this);
        status.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        status.setTextColor(cMuted());
        status.setSingleLine(true);
        status.setPadding(0, dp(1), 0, 0);
        status.setGravity(Gravity.CENTER_VERTICAL);
        status.setEllipsize(TextUtils.TruncateAt.END);
        notice("打开「连接」扫码配对");
        titleBox.addView(status);
        titleBox.setContentDescription("若叶睦 · 查看今日生活");
        titleBox.setMinimumHeight(dp(48));
        titleBox.setOnClickListener(v -> schedule());
        header.addView(titleBox, new LinearLayout.LayoutParams(0, -2, 1));

        chatSearchButton = makePillButton("搜索", null, 0, cSoft(), 0, cInkSoft(), 38, this::toggleSearchBar);
        Button theme = makePillButton(darkTheme ? "日间" : "夜间", null, 0, cTint(), 0, cAccent(), 38, () -> {
            peer.pref.edit().putBoolean("darkTheme", !darkTheme).apply();
            recreate();
        });
        Button link = makePillButton("连接", null, 0, cSurface(), cStroke(), cInkSoft(), 38, this::connectMenu);
        for (View control : new View[]{chatSearchButton, theme, link}) {
            int pad = dp(compact ? 7 : 12);
            control.setPadding(pad, 0, pad, 0);
            control.setMinimumHeight(dp(48));
            control.setMinimumWidth(dp(48));
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-2, -2);
            lp.setMarginStart(dp(5));
            header.addView(control, lp);
        }

        navRow = new LinearLayout(this);
        navRow.setGravity(Gravity.CENTER_VERTICAL);
        LinearLayout.LayoutParams navLp = new LinearLayout.LayoutParams(-1, -2);
        navRow.setBackgroundColor(cSoft());
        navRow.setPadding(dp(12), dp(8), dp(12), dp(8));

        LinearLayout switcher = new LinearLayout(this);
        switcher.setBackground(roundedBg(cTrack(), cStroke(), 1, 22));
        switcher.setPadding(dp(3), dp(3), dp(3), dp(3));
        allTab = makePillButton("对话", null, 0, cAccent(), 0, cAccentInk(), 36, () -> switchScene("all"));
        remoteTab = makePillButton("线上", null, 0, Color.TRANSPARENT, 0, cInkSoft(), 36, () -> switchScene("remote"));
        togetherTab = makePillButton("面对面", null, 0, Color.TRANSPARENT, 0, cInkSoft(), 36, () -> switchScene("together"));
        momentsTab = makePillButton("空间", null, 0, Color.TRANSPARENT, 0, cInkSoft(), 36, () -> setMomentsVisible(true));
        FrameLayout momentsTabFrame = new FrameLayout(this);
        momentsTabFrame.addView(momentsTab, new FrameLayout.LayoutParams(-1, -1));
        momentsUnread = new View(this);
        momentsUnread.setBackground(roundedBg(cUnread(), 0, 0, 3));
        momentsUnread.setVisibility(View.GONE);
        FrameLayout.LayoutParams unreadLp = new FrameLayout.LayoutParams(dp(6), dp(6), Gravity.TOP | Gravity.END);
        unreadLp.setMargins(0, dp(4), dp(5), 0);
        momentsTabFrame.addView(momentsUnread, unreadLp);
        for (Button tab : new Button[]{allTab, remoteTab, togetherTab, momentsTab}) {
            tab.setMinHeight(dp(48));
            tab.setPadding(dp(1), dp(4), dp(1), dp(4));
            tab.setAutoSizeTextTypeUniformWithConfiguration(10, 14, 1, TypedValue.COMPLEX_UNIT_SP);
            tab.setSingleLine(true);
        }
        switcher.addView(allTab, new LinearLayout.LayoutParams(0, -2, 1.65f));
        switcher.addView(remoteTab, new LinearLayout.LayoutParams(0, -2, 1));
        switcher.addView(togetherTab, new LinearLayout.LayoutParams(0, -2, 1.35f));
        LinearLayout.LayoutParams swLp = new LinearLayout.LayoutParams(0, -2, 1);
        swLp.setMargins(0, 0, dp(8), 0);
        navRow.addView(switcher, swLp);

        Button live2dBtn = makePillButton("模型", compact ? null : "together", 16, cSurface(), cStroke(), cInkSoft(), 38, this::openLive2dMenu);
        LinearLayout.LayoutParams l2dLp = new LinearLayout.LayoutParams(-2, -2);
        l2dLp.setMargins(0, 0, dp(6), 0);
        navRow.addView(live2dBtn, l2dLp);

        // Collapsible Telegram-style Chat Search Bar
        searchBar = new LinearLayout(this);
        searchBar.setVisibility(View.GONE);
        searchBar.setGravity(Gravity.CENTER_VERTICAL);
        searchBar.setPadding(dp(12), 0, dp(12), dp(8));
        searchInput = new EditText(this);
        searchInput.setHint("搜索当前对话");
        searchInput.setHintTextColor(cMuted());
        searchInput.setTextColor(cInk());
        searchInput.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        searchInput.setSingleLine(true);
        searchInput.setPadding(dp(12), dp(7), dp(12), dp(7));
        searchInput.setBackground(roundedBg(cSurface(), cStrokeStrong(), 1, 11));
        searchInput.setOnFocusChangeListener((v, focused) -> v.setBackground(
                roundedBg(cSurface(), focused ? cAmber() : cStrokeStrong(), focused ? 2 : 1, 11)));
        searchInput.addTextChangedListener(new android.text.TextWatcher() {
            public void beforeTextChanged(CharSequence s, int a, int b, int c) {}
            public void onTextChanged(CharSequence s, int a, int b, int c) {}
            public void afterTextChanged(android.text.Editable s) {
                searchQuery = s.toString().trim();
                searchIndex = -1;
                lastRenderKey = "";
                render();
            }
        });
        LinearLayout.LayoutParams siLp = new LinearLayout.LayoutParams(0, -2, 1);
        siLp.setMargins(0, 0, dp(6), 0);
        searchBar.addView(searchInput, siLp);
        searchCountView = new TextView(this);
        searchCountView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11.5f);
        searchCountView.setTextColor(cMuted());
        searchCountView.setPadding(0, 0, dp(6), 0);
        searchBar.addView(searchCountView, new LinearLayout.LayoutParams(-2, -2));
        Button prevBtn = makePillButton("↑", null, 0, cSoft(), cStroke(), cInkSoft(), 32, () -> stepSearchMatch(-1));
        Button nextBtn = makePillButton("↓", null, 0, cSoft(), cStroke(), cInkSoft(), 32, () -> stepSearchMatch(1));
        Button cloudSearchBtn = makePillButton("全库", null, 0, cTint(), cUserStroke(), cAccent(), 32, this::searchCloudHistory);
        LinearLayout.LayoutParams sbLp = new LinearLayout.LayoutParams(-2, -2);
        sbLp.setMargins(0, 0, dp(4), 0);
        searchBar.addView(prevBtn, sbLp);
        searchBar.addView(nextBtn, sbLp);
        searchBar.addView(cloudSearchBtn, new LinearLayout.LayoutParams(-2, -2));
        topShell.addView(searchBar, new LinearLayout.LayoutParams(-1, -2));
        topShell.addView(navRow, navLp);

        // Divider hairline
        View topLine = new View(this);
        topLine.setBackgroundColor(cStroke());
        frame.addView(topLine, new LinearLayout.LayoutParams(-1, Math.max(1, dp(1))));

        // Collapsible Server OTA Update Banner
        updateBanner = new TextView(this);
        updateBanner.setVisibility(View.GONE);
        updateBanner.setBackgroundColor(cAmberSoft());
        updateBanner.setTextColor(cAmberInk());
        updateBanner.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        updateBanner.setTypeface(null, Typeface.BOLD);
        updateBanner.setGravity(Gravity.CENTER);
        updateBanner.setPadding(dp(12), dp(8), dp(12), dp(8));
        updateBanner.setOnClickListener(v -> confirmAndInstallUpdate());
        frame.addView(updateBanner, new LinearLayout.LayoutParams(-1, -2));

        // Scrollable Message Stream
        scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        frame.addView(scroll, new LinearLayout.LayoutParams(-1, 0, 1));

        chatList = new LinearLayout(this);
        chatList.setOrientation(LinearLayout.VERTICAL);
        chatList.setPadding(dp(14), dp(18), dp(14), dp(22));
        scroll.addView(chatList, new FrameLayout.LayoutParams(-1, -2));
        scroll.setOnScrollChangeListener((view, x, y, oldX, oldY) -> {
            if (searchQuery.isEmpty()) {
                stickyBottom = bottomScrollY() - y <= dp(140);
                if (y < oldY && y < bottomScrollY()) scroll.removeCallbacks(bottomScroll);
            }
            picturesNeedRefresh = true;
        });
        View.OnLayoutChangeListener chatLayout = (view, l, t, r, b, oldL, oldT, oldR, oldB) -> {
            picturesNeedRefresh = true;
            if (b - t != oldB - oldT) scrollToBottom(false);
        };
        scroll.addOnLayoutChangeListener(chatLayout);
        chatList.addOnLayoutChangeListener(chatLayout);
        scroll.getViewTreeObserver().addOnPreDrawListener(() -> {
            if (picturesNeedRefresh) {
                picturesNeedRefresh = false;
                refreshInlinePictures();
            }
            return true;
        });
        history = new TextView(this); // retained field reference
        buildMomentsView();

        // Docked Composer
        View botLine = new View(this);
        chatDivider = botLine;
        botLine.setBackgroundColor(cStroke());
        frame.addView(botLine, new LinearLayout.LayoutParams(-1, Math.max(1, dp(1))));

        LinearLayout composer = new LinearLayout(this);
        chatComposer = composer;
        mediaOutbox = readingColumn(0, 0);
        composer.addView(mediaOutbox);
        composer.setOrientation(LinearLayout.VERTICAL);
        composer.setBackgroundColor(cSurface());
        composer.setPadding(dp(10), dp(8), dp(10), dp(8));
        frame.addView(composer, new LinearLayout.LayoutParams(-1, -2));

        outwardLine = new TextView(this);
        outwardLine.setTextSize(13);
        outwardLine.setTextColor(cInkSoft());
        outwardLine.setMaxLines(2);
        encounterBar = new LinearLayout(this);
        encounterBar.setVisibility(View.GONE);
        encounterBar.setOrientation(LinearLayout.VERTICAL);
        encounterBar.setBackground(roundedBg(cTint(), 0, 0, 15));
        encounterBar.setPadding(dp(6), dp(5), dp(6), dp(5));
        outwardLine.setPadding(dp(6), 0, dp(6), dp(4));
        encounterBar.addView(outwardLine);
        LinearLayout actions = new LinearLayout(this);
        encounterBar.addView(actions);
        String[] labels = {"动作", "观察", "位置", "内心"};
        for (String label : labels) {
            actions.addView(makePillButton(label, null, 0, cSoft(), cStroke(), cInkSoft(), 32,
                    () -> encounterDialog(label)), new LinearLayout.LayoutParams(0,dp(34),1));
        }
        LinearLayout.LayoutParams strip = new LinearLayout.LayoutParams(-1, -2);
        strip.bottomMargin = dp(6);
        composer.addView(encounterBar, strip);
        quotePreview = composerPreview(composer);
        picturePreview = composerPreview(composer);
        LinearLayout inputRow = new LinearLayout(this);
        inputRow.setGravity(Gravity.BOTTOM);
        composer.addView(inputRow, new LinearLayout.LayoutParams(-1, -2));
        voiceInput = makePillButton("语音", null, 0, cSoft(), 0, cAccent(), 48, this::voiceDraft);
        inputRow.addView(voiceInput);
        draft = new EditText(this);
        draft.setHint("说点什么…");
        draft.setHintTextColor(cMuted());
        draft.setTextColor(cInk());
        draft.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15.5f);
        draft.setMaxLines(4);
        draft.setMinHeight(dp(48));
        draft.setPadding(dp(12), dp(8), dp(12), dp(8));
        draft.setBackground(roundedBg(cSoft(), cStroke(), 1, 20));
        draft.setOnFocusChangeListener((v, focused) -> {
            if (focused) setDrawer(false);
            v.setBackground(roundedBg(cSoft(), focused ? cAccent() : cStroke(), 1, 20));
        });
        LinearLayout.LayoutParams draftLp = new LinearLayout.LayoutParams(0, -2, 1);
        draftLp.setMargins(dp(6), 0, dp(6), 0);
        inputRow.addView(draft, draftLp);

        plus = makePillButton("＋", null, 0, cSoft(), 0, cAccent(), 48,
                () -> setDrawer(drawer.getVisibility() != View.VISIBLE));
        plus.setTextSize(20);
        plus.setPadding(0, 0, 0, 0);
        plus.setContentDescription("展开附件");
        LinearLayout.LayoutParams plusLp = new LinearLayout.LayoutParams(dp(48), dp(48));
        plusLp.setMarginEnd(dp(6));
        inputRow.addView(plus, plusLp);
        sendBtn = makePillButton("发送", null, 0, cAccent(), 0, cAccentInk(), 48, this::sendDraft);
        sendBtn.setTypeface(null, Typeface.BOLD);
        sendBtn.setPadding(dp(12), dp(6), dp(12), dp(6));
        sendBtn.setElevation(dp(2));
        inputRow.addView(sendBtn, new LinearLayout.LayoutParams(-2, -2));
        buildDrawer(composer);

        View divider = new View(this);
        divider.setBackgroundColor(cStroke());
        frame.addView(divider, new LinearLayout.LayoutParams(-1, dp(1)));
        LinearLayout bottom = new LinearLayout(this);
        bottom.setBackgroundColor(cSurface());
        bottom.setPadding(dp(8), 0, dp(8), 0);
        bottom.setGravity(Gravity.CENTER_VERTICAL);
        chatTab = makePillButton("对话", null, 0, 0, 0, cInkSoft(), 48, () -> setMomentsVisible(false));
        Button life = makePillButton("生活", null, 0, 0, 0, cInkSoft(), 48, this::schedule);
        Button console = makePillButton("控制台", null, 0, 0, 0, cInkSoft(), 48, () -> openConsole("dashboard"));
        Button share = makePillButton("一起", null, 0, 0, 0, cInkSoft(), 48, this::sharedActivities);
        for (View item : new View[]{chatTab, life, share, momentsTabFrame, console}) {
            if(item instanceof Button) ((Button)item).setPadding(0, 0, 0, 0);
            bottom.addView(item, new LinearLayout.LayoutParams(0, dp(48), 1));
        }
        frame.addView(bottom, new LinearLayout.LayoutParams(-1, dp(56)));

        if (state != null) {
            draft.setText(state.getString("draft", ""));
            stagePhoto(state.getString("picture", ""), state.getString("original", ""));
            String quote = state.getString("quote");
            if (quote != null) try { stageQuote(new JSONObject(quote), false); } catch (JSONException ignored) {}
        }
        if ("moments".equals(getIntent().getStringExtra("open_tab")) || (state != null && state.getBoolean("momentsVisible"))) {
            getIntent().removeExtra("open_tab");
            setMomentsVisible(true);
        } else {
            render();
            scrollToBottom(true);
        }
        executor.scheduleWithFixedDelay(this::tick, 0, 3, TimeUnit.SECONDS);
        executor.scheduleWithFixedDelay(() -> {
            if (foregroundVisible && !closed && !otaBusy) checkServerUpdate(false);
        }, 2, 60, TimeUnit.SECONDS);
        avatarExecutor.scheduleWithFixedDelay(() -> {
            if (started && !closed && peer.pref.contains("token")) fetchChatAvatars();
        }, 0, 3, TimeUnit.SECONDS);
    }

    @Override public void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        if ("moments".equals(intent.getStringExtra("open_tab"))) {
            intent.removeExtra("open_tab");
            setMomentsVisible(true);
        }
    }

    private void buildMomentsView() {
        int inset = Math.max(12, (getResources().getConfiguration().screenWidthDp - 680) / 2);
        LinearLayout content = readingColumn(inset, 12);
        momentsScroll = readingScroll(content);
        momentsScroll.setBackgroundColor(cPaper());
        momentsScroll.setVisibility(View.GONE);
        frame.addView(momentsScroll, new LinearLayout.LayoutParams(-1, 0, 1));
        momentsScroll.setOnScrollChangeListener((view, x, y, oldX, oldY) -> picturesNeedRefresh = true);
        content.addOnLayoutChangeListener((v, l, t, r, b, ol, ot, or, ob) -> picturesNeedRefresh = true);

        LinearLayout cover = readingColumn(20, 18);
        GradientDrawable wash = new GradientDrawable(GradientDrawable.Orientation.TL_BR,
                new int[]{cTint(), cMomentSoft(), cAmberSoft()});
        wash.setCornerRadius(dp(16));
        wash.setStroke(dp(1), cStroke());
        cover.setBackground(wash);
        addReadingText(cover, "空间动态", 22, cMomentInk(), true, false, 0);
        LinearLayout faces = momentRow(cover, 8);
        for (String role : new String[]{"assistant", "user"}) {
            faces.addView(new ChatAvatar(role, 20, momentCoverAvatars), new LinearLayout.LayoutParams(dp(40), dp(40)));
            TextView name = new TextView(this);
            name.setText(momentName(role));
            name.setTextColor(cInkSoft());
            name.setTextSize(13);
            name.setPadding(dp(6), 0, dp(14), 0);
            faces.addView(name);
        }
        LinearLayout actions = momentRow(cover, 10);
        addMomentButton(actions, "发动态", true, v -> openMomentComposer());
        addMomentButton(actions, "刷新", false, v -> refreshMoments(true));
        content.addView(cover);
        momentsStatus = addReadingText(content, "", 13, cMuted(), false, false, 8);
        momentsStatus.setVisibility(View.GONE);
        momentsStatus.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        momentOutbox = readingColumn(0, 0);
        content.addView(momentOutbox);
        // Never auto-send old drafts on reconnect or after a process restart.
        for (java.util.Map.Entry<String, ?> entry : peer.pref.getAll().entrySet()) {
            if (!entry.getKey().startsWith(OUTGOING)) continue;
            try {
                new MomentTask(new JSONObject((String)entry.getValue())).failed("上次发送中断");
            } catch (Exception ignored) { setMomentsStatus("有未完成的动态无法读取"); }
        }
        momentsFeed = readingColumn(0, 0);
        content.addView(momentsFeed);
    }

    private LinearLayout momentRow(LinearLayout parent, int topDp) {
        LinearLayout row = new LinearLayout(this);
        row.setGravity(Gravity.CENTER_VERTICAL);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, -2);
        lp.topMargin = dp(topDp);
        parent.addView(row, lp);
        return row;
    }

    private Button addMomentButton(LinearLayout row, String label, boolean primary, View.OnClickListener action) {
        Button button = makePillButton(label, null, 0, primary ? cAccent() : cSoft(),
                primary ? 0 : cStroke(), primary ? cAccentInk() : cAccent(), 48, action);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-2, -2);
        lp.setMarginEnd(dp(6));
        row.addView(button, lp);
        return button;
    }

    private static String momentName(String role) {
        return "user".equals(role) ? "我" : "若叶睦";
    }

    private void setMomentsVisible(boolean show) {
        if (show != momentsVisible) {
            momentsVisible = show;
            int chatVisibility = show ? View.GONE : View.VISIBLE;
            for (View view : new View[]{scroll, chatDivider, chatComposer, chatSearchButton, navRow}) {
                view.setVisibility(chatVisibility);
            }
            if (show) {
                setDrawer(false);
                searchVisibleBeforeMoments = searchBar.getVisibility() == View.VISIBLE;
                searchBar.setVisibility(View.GONE);
                ((android.view.inputmethod.InputMethodManager) getSystemService(INPUT_METHOD_SERVICE))
                        .hideSoftInputFromWindow(draft.getWindowToken(), 0);
            } else {
                searchBar.setVisibility(searchVisibleBeforeMoments ? View.VISIBLE : View.GONE);
            }
            for (InlinePicture picture : show ? inlinePictures : momentPictures) picture.releaseBitmap();
            if (avatarCard != null) avatarCard.setVisibility(chatVisibility);
            if (avatar != null) avatar.evaluateJavascript("window.pauseActor?.(" + show + ")", null);
            momentsScroll.setVisibility(show ? View.VISIBLE : View.GONE);
            picturesNeedRefresh = true;
        }
        if (show) refreshMoments(true);
        syncMomentNotice();
        render();
    }

    private void syncMomentNotice() {
        if (closed || momentsUnread == null) return;
        long latestMomentSeq = peer.latestMomentSeq();
        long seenMomentSeq = peer.pref.getLong(Peer.SEEN_MOMENT_SEQ, 0);
        if (momentsVisible && foregroundVisible) {
            if (latestMomentSeq > seenMomentSeq) {
                peer.pref.edit().putLong(Peer.SEEN_MOMENT_SEQ, latestMomentSeq).apply();
                seenMomentSeq = latestMomentSeq;
            }
            NotificationManager notifications = getSystemService(NotificationManager.class);
            notifications.cancel(3);
        }
        boolean unread = latestMomentSeq > seenMomentSeq;
        momentsUnread.setVisibility(unread ? View.VISIBLE : View.GONE);
        momentsTab.setContentDescription(unread ? "空间，有未读动态" : "空间");
        if (foregroundVisible && momentsVisible && latestMomentSeq > momentsLoadedSeq) refreshMoments(false);
    }

    private void setMomentsStatus(String text) {
        if (TextUtils.equals(momentsStatus.getText(), text)) return;
        momentsStatus.setText(text);
        momentsStatus.setVisibility(text.isEmpty() ? View.GONE : View.VISIBLE);
    }

    private void refreshMoments(boolean force) {
        if (closed || !momentsVisible) return;
        if (!peer.pref.contains("token")) {
            setMomentsStatus("连接服务器后查看空间动态。");
            return;
        }
        if (momentsLoading) {
            momentsReload |= force;
            return;
        }
        long now = SystemClock.elapsedRealtime(), noticeSeq = peer.latestMomentSeq();
        if (!force && now - momentsFetchedAt < (noticeSeq > momentsLoadedSeq ? 2500 : 12000)) return;
        momentsLoading = true;
        momentsFetchedAt = now;
        if (momentsSignature == null) setMomentsStatus("正在加载空间动态…");
        momentsExecutor.execute(() -> {
            JSONArray result = null;
            try { result = peer.fetchMoments(30, 0).getJSONArray("items"); }
            catch (Exception ignored) { /* Retry on the next feed poll. */ }
            JSONArray items = result;
            runOnUiThread(() -> {
                if (closed) return;
                momentsLoading = false;
                boolean reload = momentsReload || (items != null && peer.latestMomentSeq() > noticeSeq);
                momentsReload = false;
                if (items == null) {
                    if (momentsSignature == null || force) setMomentsStatus("暂时无法读取动态，请稍后刷新。");
                } else {
                    momentsLoadedSeq = noticeSeq;
                    setMomentsStatus("");
                    renderMoments(items);
                }
                if (reload) refreshMoments(true);
            });
        });
    }

    private void renderMoments(JSONArray items) {
        String signature = items.toString();
        if (signature.equals(momentsSignature)) return;
        momentsSignature = signature;
        int scrollY = momentsScroll.getScrollY();
        momentsFeed.removeAllViews();
        momentFeedAvatars.clear();
        momentPictures.clear();
        for (int i = 0; i < items.length(); i++) {
            JSONObject post = items.optJSONObject(i);
            if (post != null) addMomentPost(post);
        }
        if (items.length() == 0) {
            TextView empty = addReadingText(momentsFeed, "空间还没有动态，发一条或等小睦分享日常吧。", 14, cMuted(), false, false, 28);
            empty.setGravity(Gravity.CENTER);
        }
        momentsScroll.post(() -> { if (!closed) momentsScroll.scrollTo(0, scrollY); });
        picturesNeedRefresh = true;
    }

    private void addMomentPost(JSONObject post) {
        long postId = post.optLong("id");
        LinearLayout card = readingColumn(16, 16);
        card.setBackground(roundedBg(cSurface(), cStroke(), 1, 20));
        card.setElevation(dp(1));
        LinearLayout.LayoutParams cardLp = new LinearLayout.LayoutParams(-1, -2);
        cardLp.topMargin = dp(12);
        momentsFeed.addView(card, cardLp);

        LinearLayout heading = momentRow(card, 0);
        String role = post.optString("author");
        heading.addView(new ChatAvatar(role, 20, momentFeedAvatars), new LinearLayout.LayoutParams(dp(40), dp(40)));
        LinearLayout byline = readingColumn(9, 0);
        heading.addView(byline, new LinearLayout.LayoutParams(0, -2, 1));
        addReadingText(byline, momentName(role), 15, cMomentInk(), true, false, 0);
        long createdAt = post.optLong("created_at");
        String time = formatDayDivider(createdAt) + " " + lifeFormat("HH:mm").format(new Date(createdAt * 1000));
        addReadingText(byline, time, 12, cMuted(), false, false, 1);
        addMomentButton(heading, "删除", false, v -> confirmMomentDelete("删除这条动态？", () -> peer.deleteMomentPost(postId)));

        String mood = post.optString("mood"), location = post.optString("location");
        if (!mood.isEmpty() || !location.isEmpty()) {
            LinearLayout tags = momentRow(card, 5);
            for (String value : new String[]{mood, location}) {
                if (value.isEmpty()) continue;
                TextView tag = new TextView(this);
                tag.setText(value);
                tag.setTextSize(12);
                tag.setTextColor(cMuted());
                tag.setPadding(dp(8), dp(2), dp(8), dp(2));
                tag.setBackground(roundedBg(cMomentSoft(), 0, 0, 12));
                if (!mood.isEmpty() && !location.isEmpty()) {
                    tag.setMaxWidth(Math.min(dp(300), (getResources().getDisplayMetrics().widthPixels - dp(64)) / 2));
                }
                LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-2, -2);
                lp.setMarginEnd(dp(5));
                tags.addView(tag, lp);
            }
        }
        String text = post.optString("text");
        if (!text.isEmpty()) addReadingText(card, text, 15, cInk(), false, false, 10);

        long readingId = post.optLong("reading_id", 0);
        String title = post.optString("reading_title"), url = post.optString("reading_url");
        if (readingId > 0 || !title.isEmpty() || !url.isEmpty()) {
            String label = title.isEmpty() ? "📖 阅读原文" : "📖 《" + title + "》";
            android.net.Uri uri = android.net.Uri.parse(url);
            TextView chip = addReadingText(card, label, 13, cAccent(), true, false, 8);
            chip.setPadding(dp(9), dp(6), dp(9), dp(6));
            chip.setBackground(roundedBg(cMomentSoft(), cStroke(), 1, 8));
            if (readingId > 0) chip.setOnClickListener(v -> openReadingShelf(readingId));
            else if ("https".equalsIgnoreCase(uri.getScheme()) && !TextUtils.isEmpty(uri.getHost())) {
                chip.setOnClickListener(v -> openReadingLink(uri));
            }
        }
        addMomentPhotos(card, post.optJSONArray("images"));

        JSONArray likes = post.optJSONArray("likes");
        ArrayList<String> names = new ArrayList<>();
        boolean liked = false;
        if (likes != null) for (int i = 0; i < likes.length(); i++) {
            String actor = likes.optString(i);
            liked |= "user".equals(actor);
            names.add(momentName(actor));
        }
        LinearLayout actions = momentRow(card, 10);
        Button like = addMomentButton(actions, liked ? "♥ 赞" : "♡ 赞", false, v -> {
            v.setEnabled(false);
            runMomentChange(() -> peer.toggleMomentLike(postId), () -> v.setEnabled(true));
        });
        like.setSelected(liked);
        if (liked) {
            like.setBackground(interactiveBg(cDangerSoft(), cStroke(), 1, 18));
            like.setTextColor(cDanger());
        }
        addMomentButton(actions, "评论", false, v -> openMomentComment(postId, null));
        addMomentDiscussion(card, postId, names, post.optJSONArray("comments"));
    }

    private void addMomentPhotos(LinearLayout card, JSONArray images) {
        if (images == null || images.length() == 0) return;
        if (images.length() == 1) {
            int maxWidth = Math.min(dp(340), getResources().getDisplayMetrics().widthPixels - dp(56));
            InlinePicture image = new InlinePicture(images.optString(0), maxWidth, false, true, false);
            card.addView(image);
            momentPictures.add(image);
            return;
        }
        int columns = images.length() >= 5 ? 3 : 2;
        for (int start = 0; start < images.length(); start += columns) {
            LinearLayout row = momentRow(card, start == 0 ? 10 : 6);
            if (getResources().getConfiguration().screenWidthDp >= 476) row.getLayoutParams().width = dp(420);
            for (int slot = 0; slot < columns; slot++) {
                int index = start + slot;
                View tile;
                if (index < images.length()) {
                    InlinePicture image = new InlinePicture(images.optString(index), 0, false, true, true);
                    tile = image;
                    momentPictures.add(image);
                } else tile = new View(this);
                LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(0, -2, 1);
                if (slot < columns - 1) lp.setMarginEnd(dp(6));
                row.addView(tile, lp);
            }
        }
    }

    private void addMomentDiscussion(LinearLayout card, long postId, ArrayList<String> names, JSONArray comments) {
        if (names.isEmpty() && (comments == null || comments.length() == 0)) return;
        LinearLayout footer = readingColumn(10, 6);
        footer.setBackground(roundedBg(cMomentSoft(), 0, 0, 10));
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, -2);
        lp.topMargin = dp(8);
        card.addView(footer, lp);
        if (!names.isEmpty()) {
            addReadingText(footer, "♥ " + TextUtils.join("、", names), 13, cMomentInk(), true, false, 0);
            if (comments != null && comments.length() > 0) {
                View rule = new View(this);
                rule.setBackgroundColor(cStroke());
                LinearLayout.LayoutParams divider = new LinearLayout.LayoutParams(-1, dp(1));
                divider.topMargin = dp(5);
                footer.addView(rule, divider);
            }
        }
        if (comments == null) return;
        for (int i = 0; i < comments.length(); i++) {
            JSONObject comment = comments.optJSONObject(i);
            if (comment == null) continue;
            String recipient = comment.optString("reply_to_author");
            String author = momentName(comment.optString("author"));
            String prefix = author + (recipient.isEmpty() ? "" : " 回复 " + momentName(recipient)) + "：";
            TextView row = addReadingText(footer, prefix + comment.optString("text"), 14, cInkSoft(), false, false, 1);
            android.text.SpannableString line = new android.text.SpannableString(row.getText());
            line.setSpan(new android.text.style.StyleSpan(Typeface.BOLD), 0, prefix.length(), android.text.Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
            line.setSpan(new android.text.style.ForegroundColorSpan(cMomentInk()), 0, prefix.length(), android.text.Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
            row.setText(line);
            row.setPadding(0, dp(5), 0, dp(5));
            row.setOnClickListener(v -> openMomentComment(postId, comment));
            row.setOnLongClickListener(v -> {
                confirmMomentDelete("删除这条评论？", () -> peer.deleteMomentComment(comment.optLong("id")));
                return true;
            });
        }
    }

    private interface MomentWork { void run() throws Exception; }

    private void confirmMomentDelete(String title, MomentWork work) {
        dialogBuilder().setMessage(title).setNegativeButton("取消", null)
                .setPositiveButton("删除", (dialog, which) -> runMomentChange(work, () -> {})).show();
    }

    private void runMomentChange(MomentWork work, Runnable finished) {
        momentsExecutor.execute(() -> {
            try {
                work.run();
                runOnUiThread(() -> {
                    if (closed) return;
                    finished.run();
                    refreshMoments(true);
                });
            } catch (Exception error) {
                runOnUiThread(() -> {
                    if (closed) return;
                    finished.run();
                    Toast.makeText(this, error.getMessage(), Toast.LENGTH_SHORT).show();
                });
            }
        });
    }

    private EditText momentField(String hint, int limit, boolean multiline) {
        EditText field = new EditText(this);
        field.setHint(hint);
        field.setTextColor(cInk());
        field.setHintTextColor(cMuted());
        field.setTextSize(15);
        field.setFilters(new android.text.InputFilter[]{new android.text.InputFilter.LengthFilter(limit)});
        field.setBackground(roundedBg(cSurface(), cStroke(), 1, 10));
        field.setPadding(dp(10), dp(8), dp(10), dp(8));
        if (multiline) {
            field.setInputType(android.text.InputType.TYPE_CLASS_TEXT | android.text.InputType.TYPE_TEXT_FLAG_MULTI_LINE);
            field.setGravity(Gravity.TOP | Gravity.START);
            field.setMinLines(3);
            field.setMaxLines(6);
        } else field.setSingleLine(true);
        return field;
    }

    private void openMomentComment(long postId, JSONObject reply) {
        LinearLayout content = readingColumn(16, 10);
        String replyName = reply == null ? "" : momentName(reply.optString("author"));
        if (reply != null) addReadingText(content, replyName + "：" + clipQuote(reply.optString("text"), 120),
                13, cMuted(), false, false, 0);
        EditText input = momentField(reply == null ? "写评论…" : "回复 " + replyName + "…", 1000, true);
        content.addView(input);
        AlertDialog dialog = dialogBuilder().setTitle(reply == null ? "评论" : "回复 " + replyName)
                .setView(content).setNegativeButton("取消", null).setPositiveButton("发送", null).create();
        dialog.show();
        Button send = dialog.getButton(AlertDialog.BUTTON_POSITIVE);
        send.setOnClickListener(view -> {
            String text = input.getText().toString().trim();
            if (text.isEmpty()) { input.setError("请输入评论"); return; }
            Long replyToId = reply == null ? null : reply.optLong("id");
            send.setEnabled(false);
            queueMoment(dialog, text, "", new ArrayList<>(), postId, replyToId);
        });
    }

    private void queueMoment(AlertDialog dialog, String value, String place, ArrayList<MomentImage> images,
                             long post, Long reply) {
        try {
            JSONArray uris = new JSONArray();
            for (MomentImage image : images) {
                uris.put(image.uri.toString());
                try { getContentResolver().takePersistableUriPermission(image.uri, Intent.FLAG_GRANT_READ_URI_PERMISSION); }
                catch (SecurityException ignored) {} // Some providers grant only transient access.
            }
            JSONObject data = Peer.obj("id", java.util.UUID.randomUUID().toString(), "text", value,
                "place", place, "uris", uris, "post", post, "reply", reply, "keys", new JSONArray());
            MomentTask task = new MomentTask(data);
            peer.pref.edit().putString(task.key, data.toString()).apply();
            dialog.dismiss();
            task.start();
        } catch (org.json.JSONException e) {
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setEnabled(true);
            setMomentsStatus("无法保存待发内容");
        }
    }

    private final class MomentTask {
        final JSONObject data;
        final String key, label;
        final LinearLayout row;
        final TextView status;
        final Button retry, remove;
        boolean running;

        MomentTask(JSONObject task) {
            data = task;
            key = OUTGOING + data.optString("id");
            label = (data.optLong("post") > 0 ? "评论" : "动态") + " · "
                + (data.optString("text").isEmpty() ? "图片" : clipQuote(data.optString("text"), 22));
            row = momentRow(momentOutbox, 4);
            status = new TextView(CompanionActivity.this);
            status.setTextColor(cInkSoft());
            status.setTextSize(13);
            row.addView(status, new LinearLayout.LayoutParams(0, -2, 1f));
            retry = addMomentButton(row, "重试", true, v -> start());
            remove = addMomentButton(row, "移除", false, v ->
                dialogBuilder().setTitle("移除待发内容？").setMessage(data.optString("text"))
                    .setPositiveButton("移除", (d,i) -> clear()).setNegativeButton("取消", null).show());
        }

        void forget() {
            peer.pref.edit().remove(key).apply();
            JSONArray images = data.optJSONArray("uris");
            for (int n=0; images != null && n<images.length(); n++) {
                String uri = images.optString(n);
                boolean inUse = false;
                for (java.util.Map.Entry<String, ?> entry : peer.pref.getAll().entrySet()) {
                    if (entry.getKey().startsWith(OUTGOING) && String.valueOf(entry.getValue()).contains(JSONObject.quote(uri))) {
                        inUse = true;
                        break;
                    }
                }
                if (!inUse) try {
                    getContentResolver().releasePersistableUriPermission(android.net.Uri.parse(uri), Intent.FLAG_GRANT_READ_URI_PERMISSION);
                } catch (SecurityException ignored) {}
            }
        }

        void clear() {
            forget();
            momentOutbox.removeView(row);
        }

        void failed(String reason) {
            running = false;
            status.setText(label + "\n" + reason);
            status.setOnClickListener(v -> dialogBuilder().setTitle("待发内容").setMessage(data.optString("text")
                + "\n" + data.optString("place")).setPositiveButton("关闭", null).show());
            retry.setVisibility(View.VISIBLE);
            remove.setVisibility(View.VISIBLE);
        }

        void start() {
            if (running) return;
            running = true;
            status.setText(label + " · 发送中");
            retry.setVisibility(View.GONE);
            remove.setVisibility(View.GONE);
            publishingQueue.execute(() -> {
                try {
                    String id = data.getString("id"), value = data.getString("text");
                    long postId = data.getLong("post");
                    if (postId > 0) {
                        Long replyToId = data.isNull("reply") ? null : data.getLong("reply");
                        peer.addMomentComment(postId, value, replyToId, id);
                    } else {
                        JSONArray uris = data.getJSONArray("uris"), keys = data.getJSONArray("keys");
                        while (keys.length() < uris.length()) {
                            if (closed || Thread.currentThread().isInterrupted()) return;
                            int n = keys.length();
                            runOnUiThread(() -> status.setText(label + " · 上传 " + (n+1) + "/" + uris.length()));
                            android.net.Uri uri = android.net.Uri.parse(uris.getString(n));
                            keys.put(peer.uploadPicture(momentPayload(uri)));
                            peer.pref.edit().putString(key, data.toString()).apply();
                        }
                        if (closed || Thread.currentThread().isInterrupted()) return;
                        peer.createMoment(value, keys, data.getString("place"), id);
                    }
                    forget();
                    runOnUiThread(() -> {
                        if (closed) return;
                        momentOutbox.removeView(row);
                        Toast.makeText(CompanionActivity.this, postId > 0 ? "评论已发送" : "已发布", Toast.LENGTH_SHORT).show();
                        refreshMoments(true);
                    });
                } catch (Exception error) {
                    runOnUiThread(() -> {
                        if (!closed) failed("未确认 · " + (error.getMessage() == null ? "请检查连接" : error.getMessage()));
                    });
                }
            });
        }
    }

    private void openMomentComposer() {
        if (!peer.pref.contains("token")) {
            setMomentsStatus("连接服务器后即可发动态。");
            return;
        }
        if (momentComposer == null) {
            momentComposer = new MomentComposer();
            momentComposer.show();
        }
    }

    private static final class MomentImage {
        final android.net.Uri uri;
        Bitmap thumbnail;
        MomentImage(android.net.Uri uri) { this.uri = uri; }
    }

    private final class MomentComposer {
        final ArrayList<MomentImage> images = new ArrayList<>();
        final EditText text = momentField("记下此刻想分享的话…", 6000, true);
        final EditText location = momentField("所在地点，选填", 100, false);
        final LinearLayout previews = new LinearLayout(CompanionActivity.this);
        final AlertDialog dialog;
        final Button pick;

        MomentComposer() {
            LinearLayout content = readingColumn(16, 10);
            content.addView(text);
            LinearLayout.LayoutParams locationLp = new LinearLayout.LayoutParams(-1, -2);
            locationLp.topMargin = dp(8);
            content.addView(location, locationLp);
            HorizontalScrollView strip = new HorizontalScrollView(CompanionActivity.this);
            strip.addView(previews, new FrameLayout.LayoutParams(-2, -2));
            content.addView(strip);
            TextView hint = new TextView(CompanionActivity.this);
            hint.setText("大于 8 MiB 的照片会压缩后上传，原图不变。超大动图只发静帧。");
            hint.setTextSize(12);
            content.addView(hint);
            pick = addMomentButton(momentRow(content, 8), "选图", false, v -> {
                Intent select = new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
                        .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION)
                        .setType("image/*").putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
                startActivityForResult(select, PICK_MOMENT_IMAGES);
            });
            dialog = dialogBuilder().setTitle("发动态").setView(readingScroll(content))
                    .setNegativeButton("取消", null).setPositiveButton("发布", null).create();
            dialog.setOnDismissListener(value -> { if (momentComposer == this) momentComposer = null; });
        }

        void show() {
            dialog.show();
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(view -> publish());
        }

        void addImages(Intent data) {
            android.content.ClipData selected = data.getClipData();
            int count = selected == null ? 1 : selected.getItemCount();
            for (int i = 0; i < count; i++) {
                if (images.size() == MAX_MOMENT_IMAGES) {
                    Toast.makeText(CompanionActivity.this, "每条动态最多 9 张图片", Toast.LENGTH_SHORT).show();
                    break;
                }
                android.net.Uri uri = selected == null ? data.getData() : selected.getItemAt(i).getUri();
                if (uri == null) continue;
                MomentImage image = new MomentImage(uri);
                images.add(image);
                pictureExecutor.execute(() -> loadMomentPreview(image));
            }
            renderPreviews();
        }

        void loadMomentPreview(MomentImage image) {
            try {
                BitmapFactory.Options options = new BitmapFactory.Options();
                options.inJustDecodeBounds = true;
                try (InputStream stream = getContentResolver().openInputStream(image.uri)) {
                    BitmapFactory.decodeStream(stream, null, options);
                }
        options.inSampleSize = avatarSample(options.outWidth, options.outHeight, 360);
                options.inJustDecodeBounds = false;
                Bitmap thumb;
                try (InputStream stream = getContentResolver().openInputStream(image.uri)) {
                    thumb = BitmapFactory.decodeStream(stream, null, options);
                }
                runOnUiThread(() -> {
                    if (closed || momentComposer != this || !images.contains(image)) return;
                    image.thumbnail = thumb;
                    renderPreviews();
                });
            } catch (IOException | SecurityException ignored) { /* Keep the removable preview available. */ }
        }

        void renderPreviews() {
            previews.removeAllViews();
            for (MomentImage image : images) {
                FrameLayout tile = new FrameLayout(CompanionActivity.this);
                tile.setBackground(roundedBg(cSoft(), cStroke(), 1, 8));
                tile.setClipToOutline(true);
                ImageView preview = new ImageView(CompanionActivity.this);
                preview.setScaleType(ImageView.ScaleType.CENTER_CROP);
                preview.setImageBitmap(image.thumbnail);
                tile.addView(preview, new FrameLayout.LayoutParams(-1, -1));
                TextView remove = new TextView(CompanionActivity.this);
                remove.setText("×");
                remove.setTextColor(cInk());
                remove.setGravity(Gravity.CENTER);
                remove.setBackground(roundedBg(cSurface(), 0, 0, 10));
                tile.addView(remove, new FrameLayout.LayoutParams(dp(22), dp(22), Gravity.TOP | Gravity.END));
                tile.setContentDescription("移除此图片");
                tile.setOnClickListener(v -> {
                    images.remove(image); renderPreviews();
                });
                LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(dp(62), dp(62));
                lp.setMargins(0, dp(8), dp(6), 0);
                previews.addView(tile, lp);
            }
            pick.setEnabled(images.size() < MAX_MOMENT_IMAGES);
        }

        void publish() {
            String value = text.getText().toString().trim(), place = location.getText().toString().trim();
            if (value.isEmpty() && images.isEmpty()) { text.setError("请输入正文或选择图片"); return; }
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setEnabled(false);
            queueMoment(dialog, value, place, images, 0, null);
        }
    }

    private void submitEncounter(String kind, String text) {
        if (!"together".equals(sendScene())) { notice("请从主世界操作"); return; }
        if (peer.pref.getBoolean("active", false)) { notice("现场操作需连接主控服务"); return; }
        try {
            peer.enqueueBody(Peer.obj("role","user","scene","together","interaction",kind,
                    "text",text,"at",System.currentTimeMillis()/1000));
            render();
            scrollToBottom(true);
        } catch(Exception e) { notice("现场操作未发送"); }
    }

    private void gestureDialog() {
        String[] options = {"垂下眼睛", "轻轻抿了抿唇", "指尖停了停", "把杯子往她那边推近了一点", "自己写一个动作"};
        dialogBuilder().setTitle("选个动作，再决定是否发出")
                .setNegativeButton("什么都不表现", null)
                .setItems(options, (dialog, index) -> {
                    EditText action = new EditText(this);
                    action.setSaveEnabled(false);
                    action.setSingleLine();
                    action.setFilters(new android.text.InputFilter[]{new android.text.InputFilter.LengthFilter(100)});
                    action.setHint("只写能看见的动作");
                    if (index < options.length - 1) action.setText(options[index]);
                    AlertDialog preview = dialogBuilder().setTitle("她可能看到的动作")
                            .setMessage("只发下方动作。内心留在本页。同室时她也可能没看见。")
                            .setView(action).setNegativeButton("取消", null)
                            .setPositiveButton("只发这个动作", null).show();
                    preview.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v -> {
                        String value = action.getText().toString().trim();
                        if (value.isEmpty() || value.matches("(?s).*(?:[（）()\\r\\n]|内心|心里|心想|暗自|打算).*")) {
                            action.setError("只写动作，不加对白、括号或心理描述");
                            return;
                        }
                        preview.dismiss();
                        submitEncounter("gesture", value);
                    });
                }).show();
    }

    private void encounterDialog(String label) {
        if ("位置".equals(label)) {
            String[] choices = {"去找她","坐到身旁","暂时离开","回到身边","已分开","叫醒她"};
            String[] keys = {"visit","near","away","back","leave","wake"};
            dialogBuilder().setTitle("主世界 · 位置与互动")
                    .setItems(choices, (d,i) -> submitEncounter(keys[i],choices[i])).show();
            return;
        }
        boolean thought = "内心".equals(label), observe = "观察".equals(label);
        EditText entry = new EditText(this);
        entry.setHint(thought ? "只留在当前页面，不发送" : observe ? "留空看看此刻的她" : "递给她一杯水，或（递过水）喝一点？");
        if (thought) {
            entry.setSaveEnabled(false);
            entry.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO);
            entry.setImeOptions(entry.getImeOptions() | android.view.inputmethod.EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING);
            entry.setText(privateThought);
        }
        entry.setFilters(new android.text.InputFilter[]{new android.text.InputFilter.LengthFilter(600)});
        AlertDialog.Builder prompt = dialogBuilder().setTitle(label).setView(entry).setNegativeButton("取消",null);
        if (thought) prompt.setNeutralButton("让她有机会注意到", (d,i) -> {
            privateThought = entry.getText().toString();
            gestureDialog();
        });
        prompt
                .setPositiveButton(thought ? "仅本页保留" : label, (d,i) -> {
                    String value = entry.getText().toString().trim();
                    if (thought) { privateThought = value; return; }
                    if (observe) submitEncounter("observe", value.isEmpty() ? "看看她" : value);
                    else if (!value.isEmpty()) submitEncounter("action", value);
                }).show();
    }

    private void addShortcut(LinearLayout row, String label, Runnable action) {
        Button button = makePillButton(label, null, 0, cSoft(), 0, cAccent(), 48, action);
        button.setPadding(dp(2), 0, dp(2), 0);
        button.setSingleLine(true);
        button.setAutoSizeTextTypeUniformWithConfiguration(10, 13, 1, TypedValue.COMPLEX_UNIT_SP);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(0, dp(48), 1);
        lp.setMargins(dp(2), 0, dp(2), 0);
        row.addView(button, lp);
    }

    private void sharedActivities() {
        AlertDialog menu = dialogBuilder().setTitle("一起做点什么").setItems(new String[]{
            "一起看视频或玩游戏", "一起阅读", "拍照与合照", "共同相册", "兴趣与进展"
        }, (d, which) -> {
            switch (which) {
                case 0: openConsole("watch"); break;
                case 1: openReadingShelf(-1); break;
                case 2: startActivityForResult(new Intent(this, PhotoActivity.class), 12); break;
                case 3: openConsole("desk?tab=album"); break;
                case 4: openConsole("life?section=interests"); break;
            }
        }).setNegativeButton("取消", null).create();
        menu.show();
    }

    private void buildDrawer(LinearLayout composer) {
        LinearLayout grid = readingColumn(0, 0);
        drawer = readingScroll(grid);
        drawer.setBackgroundColor(cSurface());
        drawer.setVisibility(View.GONE);
        int height = Math.min(276, getResources().getConfiguration().screenHeightDp / 3);
        composer.addView(drawer, new LinearLayout.LayoutParams(-1, dp(height)));

        addReadingText(grid, "发送与分享", 12, cMuted(), true, false, 8);
        LinearLayout share = momentRow(grid, 4);
        addTool(share, "我的表情", "photo", this::openStickers);
        addTool(share, "照片与合照", "photo", () -> startActivityForResult(new Intent(this, PhotoActivity.class), 12));
        addTool(share, "音乐与视频", "remote", () -> startActivityForResult(new Intent(Intent.ACTION_OPEN_DOCUMENT)
                .addCategory(Intent.CATEGORY_OPENABLE).setType("*/*")
                .putExtra(Intent.EXTRA_MIME_TYPES, new String[]{"audio/*","video/*"}), 14));
        addTool(share, "发送文档", "records", () -> startActivityForResult(new Intent(Intent.ACTION_OPEN_DOCUMENT)
                .addCategory(Intent.CATEGORY_OPENABLE).setType("*/*"), 13));


        addReadingText(grid, "日常与空间", 12, cMuted(), true, false, 8);
        LinearLayout daily = momentRow(grid, 4);
        addTool(daily, "一起阅读", "together", () -> openReadingShelf(-1));
        addTool(daily, "事务与提醒", "records", () -> openConsole("desk?tab=tasks"));
        addTool(daily, "陪伴与播放", "remote", () -> openConsole("watch"));

        addTool(daily, "共同相册", "photo", () -> openConsole("desk?tab=album"));
        LinearLayout extra = momentRow(grid, 6);
        addTool(extra, "兴趣与进展", "life", () -> openConsole("life?section=interests"));
        addTool(extra, "认识与记忆", "settings", () -> openConsole("cognition"));
        addTool(extra, "手机闹钟", "action", () -> dayClock.show(true));
        addTool(extra, "Live2D 模型", "together", this::openLive2dMenu);
        Button more = makePillButton("更多工具  ＋", null, 0, cSoft(), 0, cAccent(), 48, () -> {});
        grid.addView(more, new LinearLayout.LayoutParams(-1, dp(48)));
        LinearLayout diagnostics = momentRow(grid, 4);
        diagnostics.setVisibility(View.GONE);
        more.setOnClickListener(v -> {
            boolean expand = diagnostics.getVisibility() != View.VISIBLE;
            diagnostics.setVisibility(expand ? View.VISIBLE : View.GONE);
            more.setText(expand ? "收起工具  −" : "更多工具  ＋");
            if (expand) diagnostics.post(() -> diagnostics.requestRectangleOnScreen(
                new android.graphics.Rect(0,0,diagnostics.getWidth(),diagnostics.getHeight())));
        });
        addTool(diagnostics, "物品与环境", "tools", () -> openConsole("desk?tab=objects"));
        addTool(diagnostics, "记忆核验", "records", () -> openConsole("packets"));
        addTool(diagnostics, "回忆盲测", "settings", () -> openConsole("packets?tab=blind"));
        addTool(diagnostics, "现场画面", "photo", () -> openConsole("image-gen"));
    }

    private void addTool(LinearLayout row, String label, String icon, Runnable action) {
        Button tile = makePillButton(label, null, 0, cSoft(), 0, cInkSoft(), 64, () -> {
            setDrawer(false);
            action.run();
        });
        tile.setBackground(interactiveBg(cSoft(), cStroke(), 1, 14));
        tile.setPadding(dp(2), dp(5), dp(2), dp(5));
        Drawable art = loadIcon(icon, 24);
        if (art != null && darkTheme) art.setTint(cAccent());
        tile.setCompoundDrawables(null, art, null, null);
        tile.setCompoundDrawablePadding(dp(4));
        tile.setSingleLine(true);
        tile.setAutoSizeTextTypeUniformWithConfiguration(9, 12, 1, TypedValue.COMPLEX_UNIT_SP);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(0, dp(64), 1);
        lp.setMargins(dp(3), 0, dp(3), 0);
        row.addView(tile, lp);
    }

    private void setDrawer(boolean open) {
        if (drawer == null || open == (drawer.getVisibility() == View.VISIBLE)) return;
        drawer.setVisibility(open ? View.VISIBLE : View.GONE);
        plus.setText(open ? "×" : "＋");
        plus.setContentDescription(open ? "收起附件" : "展开附件");
        plus.setBackground(interactiveBg(open ? cTint() : cSoft(), 0, 0, 22));
        if (open) {
            draft.clearFocus();
            searchInput.clearFocus();
            getSystemService(android.view.inputmethod.InputMethodManager.class)
                    .hideSoftInputFromWindow(draft.getWindowToken(), 0);
            drawer.scrollTo(0, 0);
            drawer.setAlpha(0f);
            drawer.setTranslationY(dp(12));
            drawer.animate().alpha(1f).translationY(0).setDuration(160).start();
        }
    }

    @Override public void onBackPressed() {
        if (drawer.getVisibility() == View.VISIBLE) setDrawer(false);
        else super.onBackPressed();
    }

    private void sendDraft() {
        String text = draft.getText().toString().trim();
        if (text.isEmpty() && stagedPicture.isEmpty()) return;
        try {
            JSONObject body = Peer.obj("role", "user", "scene", sendScene(), "text", text, "at", System.currentTimeMillis() / 1000);
            if ("all".equals(scene)) body.put("scene_mode", "auto");
            if (!stagedPicture.isEmpty()) body.put("picture", stagedPicture);
            if (!stagedOriginal.isEmpty()) body.put("original", stagedOriginal);
            if (activeQuote != null) body.put("quote", activeQuote);
            peer.enqueueBody(body);
            setDrawer(false);
            getSystemService(android.view.inputmethod.InputMethodManager.class)
                    .hideSoftInputFromWindow(draft.getWindowToken(), 0);
            draft.clearFocus();
            draft.setText("");
            stagePhoto("", "");
            stageQuote(null, false);
            render();
            scrollToBottom(true);
        } catch (Exception e) { notice(e.getMessage()); }
    }

    private void showFailedMessage(String id, JSONObject body) {
        dialogBuilder().setTitle("消息未发送")
                .setMessage("可以将原消息复制到输入框修改。仍在本机的照片会一并带入。")
                .setNegativeButton("关闭", null)
                .setNeutralButton("移除", (dialog, which) -> {
                    dialogBuilder().setMessage("移除这条未发送的消息？")
                            .setNegativeButton("取消", null)
                            .setPositiveButton("移除", (confirm, button) -> {
                                peer.discardSendFailed(id);
                                render();
                            }).show();
                })
                .setPositiveButton("复制到输入框", (dialog, which) -> {
                    if (draft.length() > 0 || !stagedPicture.isEmpty() || activeQuote != null) {
                        notice("请先处理当前草稿");
                        return;
                    }
                    draft.setText(body.optString("text", ""));
                    String picture = retainedDraftPhoto(body.optString("picture", ""));
                    String original = picture.isEmpty() ? "" : retainedDraftPhoto(body.optString("original", ""));
                    stagePhoto(picture, original);
                    stageQuote(body.optJSONObject("quote"), false);
                    draft.requestFocus();
                }).show();
    }

    private String retainedDraftPhoto(String key) {
        try { return !key.isEmpty() && peer.picture(key).isFile() ? key : ""; }
        catch (IOException unavailable) { return ""; }
    }

    private LinearLayout composerPreview(LinearLayout composer) {
        LinearLayout bar = new LinearLayout(this);
        bar.setGravity(Gravity.CENTER_VERTICAL);
        bar.setBackground(roundedBg(cSoft(), cStroke(), 1, 10));
        bar.setPadding(dp(11), dp(5), dp(6), dp(5));
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, -2);
        lp.bottomMargin = dp(6);
        composer.addView(bar, lp);
        bar.setVisibility(View.GONE);
        return bar;
    }

    private void previewContents(LinearLayout bar, String title, String snippet, String clearLabel, Runnable clear) {
        LinearLayout lines = readingColumn(0, 0);
        TextView label = addReadingText(lines, title, 12, cAccent(), true, false, 0);
        label.setSingleLine(true);
        label.setEllipsize(TextUtils.TruncateAt.END);
        if (!snippet.isEmpty()) {
            TextView detail = addReadingText(lines, snippet, 12.5f, cMuted(), false, false, 1);
            detail.setSingleLine(true);
            detail.setEllipsize(TextUtils.TruncateAt.END);
        }
        bar.addView(lines, new LinearLayout.LayoutParams(0, -2, 1));
        TextView remove = new TextView(this);
        remove.setText("×");
        remove.setTextSize(18);
        remove.setTextColor(cInkSoft());
        remove.setGravity(Gravity.CENTER);
        remove.setContentDescription(clearLabel);
        remove.setBackground(interactiveBg(cSurface(), cStrokeStrong(), 1, 14));
        remove.setOnClickListener(v -> clear.run());
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(dp(28), dp(28));
        lp.leftMargin = dp(8);
        bar.addView(remove, lp);
        bar.setVisibility(View.VISIBLE);
    }

    private static final int PICK_STICKER = 74;
    private void openStickers() {
        LinearLayout panel = new LinearLayout(this);
        panel.setOrientation(LinearLayout.VERTICAL);
        panel.setPadding(dp(16), dp(8), dp(16), dp(8));
        addReadingText(panel, "可选睦的表情，点选后预览，发送前可取消。长按移除自己的表情。", 13, cMuted(), false, false, 4);
        EditText query = new EditText(this);
        query.setHint("搜索表情名称");
        query.setMinHeight(dp(48));
        query.setTextColor(cInk());
        query.setHintTextColor(cMuted());
        query.setSingleLine(true);
        panel.addView(query);
        LinearLayout controls = momentRow(panel, 4);
        LinearLayout pictures = new LinearLayout(this);
        pictures.setOrientation(LinearLayout.VERTICAL);
        panel.addView(pictures);
        AlertDialog dialog = dialogBuilder().setTitle("我的表情").setView(readingScroll(panel))
            .setNegativeButton("关闭", null).setPositiveButton("添加", (d,w) ->
                startActivityForResult(new Intent(Intent.ACTION_OPEN_DOCUMENT)
                    .addCategory(Intent.CATEGORY_OPENABLE).setType("image/*"), PICK_STICKER)).show();
        class Shelf {
            int page;
            volatile int version;
            boolean loaded;
            int selection;
            final android.util.LruCache<String, Bitmap> thumbs = new android.util.LruCache<>(32);
            JSONArray items = new JSONArray();
            boolean mine;
            Button mineButton, prev, next;
            void draw() {
                if (!loaded || !dialog.isShowing()) return;
                int stamp = ++version;
                String term = query.getText().toString().trim().toLowerCase(java.util.Locale.ROOT);
                java.util.List<JSONObject> list = new java.util.ArrayList<>();
                for (int i=0;i<items.length();i++) {
                    JSONObject it = items.optJSONObject(i);
                    if (it != null && (!mine || it.optBoolean("mine")) && it.optString("name").toLowerCase(java.util.Locale.ROOT).contains(term)) list.add(it);
                }
                pictures.removeAllViews();
                int pages = Math.max(1, (list.size()+11)/12);
                page = Math.min(pages-1, Math.max(0,page));
                prev.setEnabled(page>0);
                next.setEnabled(page+1<pages);
                mineButton.setText(mine ? "看全部" : "只看我的");
                if (list.isEmpty()) {
                    addReadingText(pictures, term.isEmpty() ? "暂无表情，点「添加」收藏第一张。" : "没有匹配的表情，换个词试试。", 14, cMuted(), false, false, 12);
                    return;
                }
                addReadingText(pictures, (page+1)+" / "+pages+"  ·  "+list.size()+" 张",12,cMuted(),false,false,4);
                LinearLayout line = null;
                for (int i=page*12;i<Math.min(list.size(),page*12+12);i++) {
                    if (i%4==0) { line=momentRow(pictures,6); line.setWeightSum(4); }
                    JSONObject it=list.get(i);
                    String path="/my-stickers/"+it.optString("key");
                    ImageView tile=new ImageView(CompanionActivity.this);
                    tile.setContentDescription(it.optString("name")+"，第"+(i+1)+"张，点按预览"+(it.optBoolean("mine")?"，长按移除":""));
                    tile.setScaleType(ImageView.ScaleType.FIT_CENTER);
                    tile.setBackground(interactiveBg(cSoft(),cStroke(),1,10));
                    LinearLayout.LayoutParams cell = new LinearLayout.LayoutParams(0,dp(68),1);
                    cell.setMargins(dp(2),0,dp(2),0);
                    tile.setPadding(dp(4),dp(4),dp(4),dp(4));
                    line.addView(tile,cell);
                    tile.setOnClickListener(v -> {
                        if (!tile.isEnabled()) return;
                        tile.setEnabled(false);
                        tile.setAlpha(.55f);
                        final int selected = ++selection;
                        pictureExecutor.execute(() -> {
                            try {
                                byte[] data = peer.request(path,null);
                                String key=peer.keepPicture(android.util.Base64.encodeToString(data,android.util.Base64.NO_WRAP));
                                runOnUiThread(() -> {
                                    tile.setEnabled(true);
                                    tile.setAlpha(1f);
                                    if (stamp!=version || selected!=selection || !dialog.isShowing()) return;
                                    v.performHapticFeedback(android.view.HapticFeedbackConstants.VIRTUAL_KEY);
                                    dialog.dismiss();
                                    stagePhoto(key,"");
                                });
                            } catch(Exception e) { runOnUiThread(() -> {
                                tile.setEnabled(true);
                                tile.setAlpha(1f);
                                if (stamp==version && selected==selection) notice("表情读取失败，点按重试");
                            }); }
                        });
                    });
                    if(it.optBoolean("mine")) tile.setOnLongClickListener(v -> {
                        dialogBuilder().setMessage("从我的表情移除？已发消息不受影响。").setNegativeButton("取消",null)
                        .setPositiveButton("移除",(d,w) -> pictureExecutor.execute(() -> {
                            try {
                                peer.removeSticker(path);
                                runOnUiThread(() -> {if(dialog.isShowing()){
                                    for(int n=0;n<items.length();n++) if(items.optJSONObject(n)==it){items.remove(n);break;}
                                    thumbs.remove(path);
                                    draw();
                                }});
                            } catch(Exception e) { notice("表情移除失败"); }
                        })).show();
                        return true;
                    });
                    Bitmap cached = thumbs.get(path);
                    if (cached != null) { tile.setImageBitmap(cached); continue; }
                    pictureExecutor.execute(() -> {
                        if (stamp!=version) return;
                        try {
                            byte[] b=peer.request(path+"?thumb=1",null);
                            Bitmap bitmap=BitmapFactory.decodeByteArray(b,0,b.length);
                            if (bitmap==null) throw new java.io.IOException("缩略图为空");
                            thumbs.put(path, bitmap);
                            runOnUiThread(() -> { if (stamp==version) tile.setImageBitmap(bitmap); });
                        } catch(Exception e) { runOnUiThread(() -> { if (stamp==version) tile.setImageResource(android.R.drawable.ic_menu_report_image); }); }
                    });
                }
            }
        }
        Shelf shelf=new Shelf();
        dialog.setOnDismissListener(d -> shelf.version++);
        shelf.mineButton=addMomentButton(controls,"只看我的",false,v -> {shelf.mine=!shelf.mine;shelf.page=0;shelf.draw();});
        shelf.prev=addMomentButton(controls,"上一页",false,v -> {shelf.page--;shelf.draw();});
        shelf.next=addMomentButton(controls,"下一页",false,v -> {shelf.page++;shelf.draw();});
        for (Button b : new Button[]{shelf.mineButton,shelf.prev,shelf.next}) {
            b.setPadding(dp(2),0,dp(2),0);
            b.setLayoutParams(new LinearLayout.LayoutParams(0,dp(48),1));
            b.setEnabled(false);
            b.setSingleLine(true);
            b.setAutoSizeTextTypeUniformWithConfiguration(10,13,1,TypedValue.COMPLEX_UNIT_SP);
        }
        Runnable filter = () -> { shelf.page=0; shelf.draw(); };
        query.addTextChangedListener(new android.text.TextWatcher() {
            public void beforeTextChanged(CharSequence s,int start,int count,int after) {}
            public void onTextChanged(CharSequence s,int start,int before,int count) {}
            public void afterTextChanged(android.text.Editable s) {
                query.removeCallbacks(filter);
                query.postDelayed(filter,180);
            }
        });
        addReadingText(pictures,"正在读取…",14,cMuted(),false,false,8);
        pictureExecutor.execute(() -> {
            try {
                JSONArray items=peer.json("/my-stickers",null).getJSONArray("items");
                runOnUiThread(() -> { if(dialog.isShowing()){shelf.items=items;shelf.loaded=true;shelf.mineButton.setEnabled(true);shelf.draw();} });
            } catch (Exception e) { runOnUiThread(() -> {dialog.dismiss();notice("连接到服务后才能使用表情库");}); }
        });
    }

    private void uploadSticker(android.net.Uri uri) {
        pictureExecutor.execute(() -> {
            try (InputStream input=getContentResolver().openInputStream(uri)) {
                String data=android.util.Base64.encodeToString(Peer.read(input,8388608),android.util.Base64.NO_WRAP);
                peer.json("/my-stickers",Peer.obj("data",data));
                runOnUiThread(this::openStickers);
            } catch(Exception e) { notice("未能添加，请检查连接和图片格式，最大 8 MiB"); }
        });
    }

    void stagePhoto(String picture, String original) {
        stagedPicture = picture == null ? "" : picture;
        stagedOriginal = stagedPicture.isEmpty() || original == null ? "" : original;
        picturePreview.removeAllViews();
        picturePreview.setVisibility(View.GONE);
        if (stagedPicture.isEmpty()) return;
        String key = stagedPicture;
        ImageView thumbnail = new ImageView(this);
        thumbnail.setScaleType(ImageView.ScaleType.CENTER_CROP);
        thumbnail.setBackground(roundedBg(cTrack(), 0, 0, 7));
        thumbnail.setClipToOutline(true);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(dp(38), dp(38));
        lp.rightMargin = dp(8);
        picturePreview.addView(thumbnail, lp);
        previewContents(picturePreview, stagedOriginal.isEmpty() ? "照片" : "合照", "", "移除照片",
                () -> stagePhoto("", ""));
        pictureExecutor.execute(() -> {
            try {
                Bitmap bitmap = decodePicture(peer.picture(key), dp(76));
                runOnUiThread(() -> {
                    if (!closed && key.equals(stagedPicture)) thumbnail.setImageBitmap(bitmap);
                });
            } catch (IOException ignored) { /* The staged attachment can still be removed. */ }
        });
    }

    private void stageQuote(JSONObject quote, boolean focus) {
        activeQuote = quote;
        quotePreview.removeAllViews();
        quotePreview.setVisibility(View.GONE);
        if (quote == null) return;
        String author = quote.optString("author", "引用消息"), title = quote.optString("title", "");
        previewContents(quotePreview, title.isEmpty() ? author : author + " · " + title,
                quote.optString("snippet", ""), "移除引用", () -> stageQuote(null, false));
        if (focus) draft.requestFocus();
    }
    private final DayClock dayClock = new DayClock(this);

    void openConsole(String hash) {
        if (!peer.pref.contains("token")) { notice("请先在「连接」中扫码配对"); return; }
        Intent intent = new Intent(this, ConsoleActivity.class);
        intent.putExtra("paired_usb", peer.usbSession);
        if (hash != null && !hash.isEmpty()) intent.putExtra("hash", hash);
        startActivity(intent);
    }
    long currentVersionCode() {
        try {
            android.content.pm.PackageInfo info = getPackageManager().getPackageInfo(getPackageName(), 0);
            return Build.VERSION.SDK_INT >= 28 ? info.getLongVersionCode() : info.versionCode;
        } catch (Exception e) { return 0; }
    }
    void checkServerUpdate(boolean manual) {
        if (!peer.pref.contains("token")) { if (manual) notice("请先连接服务器"); return; }
        executor.execute(() -> {
            try {
                JSONObject rel = peer.checkAppUpdate();
                if (!rel.optBoolean("available", false)) {
                    if (manual) notice("服务器暂未发布新版安装包");
                    return;
                }
                long remoteCode = rel.optLong("version_code", 0);
                long localCode = currentVersionCode();
                if (remoteCode > localCode) {
                    String vName = rel.optString("version_name", "v" + remoteCode);
                    runOnUiThread(() -> {
                        if (closed) return;
                        pendingRelease = rel;
                        updateBanner.setText("发现新版本 " + vName + " · 点击从服务器更新");
                        updateBanner.setVisibility(View.VISIBLE);
                        if (foregroundVisible && !otaBusy && (manual || promptedVersionCode != remoteCode)) {
                            promptedVersionCode = remoteCode;
                            confirmAndInstallUpdate();
                        }
                    });
                } else if (manual) {
                    notice("当前已是最新版本 (build " + localCode + ")");
                }
            } catch (Exception e) {
                if (manual) notice("检查更新失败 · " + e.getMessage());
            }
        });
    }
    void confirmAndInstallUpdate() {
        JSONObject rel = pendingRelease;
        if (rel == null || otaBusy) return;
        String vName = rel.optString("version_name", "新版本");
        long sizeMb = Math.max(1, (rel.optLong("size", 0) + 1048575) / 1048576);
        String notes = rel.optString("notes", "").trim();
        String msg = "将通过加密连接从你的云服务器下载 " + vName + "（约 " + sizeMb + " MB），下载后自动校验 SHA-256 并覆盖安装（保留全部本地数据）。"
                + (notes.isEmpty() ? "" : "\n\n更新说明：\n" + notes);
        dialogBuilder().setTitle("从服务器更新 App").setMessage(msg)
                .setPositiveButton("立即下载安装", (d, w) -> startOtaDownload(rel))
                .setNegativeButton("稍后", null).show();
    }
    void startOtaDownload(JSONObject rel) {
        if (otaBusy) return;
        if (Build.VERSION.SDK_INT >= 26 && !getPackageManager().canRequestPackageInstalls()) {
            dialogBuilder().setTitle("开启应用内安装权限")
                    .setMessage("首次从服务器更新需要允许「若叶睦伴侣」安装应用，开启后返回再点顶部更新条即可。")
                    .setPositiveButton("去开启", (d, w) -> startActivity(new Intent(
                            android.provider.Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                            android.net.Uri.parse("package:" + getPackageName()))))
                    .setNegativeButton("取消", null).show();
            return;
        }
        otaBusy = true;
        runOnUiThread(() -> { if (!closed) updateBanner.setText("正在从服务器加密下载更新并校验…"); });
        executor.execute(() -> {
            try {
                peer.downloadAppUpdate(getCacheDir(), rel.optString("sha256", ""), rel.optLong("size", 0));
                android.net.Uri apkUri = android.net.Uri.parse("content://" + getPackageName() + ".update/update.apk");
                Intent install = new Intent(Intent.ACTION_VIEW);
                install.setDataAndType(apkUri, "application/vnd.android.package-archive");
                install.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
                runOnUiThread(() -> {
                    otaBusy = false;
                    if (!closed) updateBanner.setText("下载校验完成 · 点击重新调起安装");
                    startActivity(install);
                });
            } catch (Exception e) {
                otaBusy = false;
                runOnUiThread(() -> {
                    if (!closed) updateBanner.setText("更新失败 · 点击重试");
                    notice("更新失败 · " + e.getMessage());
                });
            }
        });
    }
    void notice(String s) {
        runOnUiThread(() -> {
            if (closed || s == null || s.contentEquals(status.getText())) return;
            boolean warn = s.contains("失联") || s.contains("失败") || s.contains("离线") || s.contains("未完成");
            boolean ready = s.contains("已连接") || s.contains("手机总控");
            GradientDrawable dot = roundedBg(warn ? cDanger() : ready ? (darkTheme ? cAccent() : 0xff6ea471) : cAmber(), 0, 0, 4);
            dot.setBounds(0, 0, dp(7), dp(7));
            status.setCompoundDrawables(dot, null, null, null);
            status.setCompoundDrawablePadding(dp(5));
            status.setTextColor(warn ? cDanger() : cMuted());
            status.setText(s);
        });
    }
    private java.util.TimeZone lifeZone() {
        String zone = peer.pref.getString("lifeZone", "");
        return zone.isEmpty() ? java.util.TimeZone.getDefault() : java.util.TimeZone.getTimeZone(zone);
    }
    private SimpleDateFormat lifeFormat(String pattern) {
        SimpleDateFormat f = new SimpleDateFormat(pattern, Locale.CHINA);
        f.setTimeZone(lifeZone());
        return f;
    }
    String formatDayKey(long epochSec) {
        if (epochSec <= 0) return "";
        return lifeFormat("yyyy-MM-dd").format(new Date(epochSec * 1000L));
    }
    String formatDayDivider(long epochSec) {
        if (epochSec <= 0) return "";
        java.util.Calendar now = java.util.Calendar.getInstance(lifeZone());
        java.util.Calendar msg = java.util.Calendar.getInstance(lifeZone());
        msg.setTimeInMillis(epochSec * 1000L);
        if (now.get(java.util.Calendar.YEAR) == msg.get(java.util.Calendar.YEAR)
                && now.get(java.util.Calendar.DAY_OF_YEAR) == msg.get(java.util.Calendar.DAY_OF_YEAR)) {
            return "今天";
        }
        String pat = now.get(java.util.Calendar.YEAR) == msg.get(java.util.Calendar.YEAR) ? "M月d日" : "yyyy年M月d日";
        return lifeFormat(pat).format(msg.getTime());
    }
    String formatBubbleTime(long epochSec) {
        if (epochSec <= 0) return "";
        java.util.Calendar now = java.util.Calendar.getInstance(lifeZone());
        java.util.Calendar msg = java.util.Calendar.getInstance(lifeZone());
        msg.setTimeInMillis(epochSec * 1000L);
        if (now.get(java.util.Calendar.YEAR) == msg.get(java.util.Calendar.YEAR)
                && now.get(java.util.Calendar.DAY_OF_YEAR) == msg.get(java.util.Calendar.DAY_OF_YEAR)) {
            return lifeFormat("HH:mm").format(msg.getTime());
        }
        String pat = now.get(java.util.Calendar.YEAR) == msg.get(java.util.Calendar.YEAR) ? "M月d日 HH:mm" : "yyyy年M月d日 HH:mm";
        return lifeFormat(pat).format(msg.getTime());
    }
    private View sceneDivider(String label) {
        LinearLayout row = new LinearLayout(this);
        row.setGravity(Gravity.CENTER);
        row.setPadding(0, dp(3), 0, dp(15));
        TextView title = new TextView(this);
        title.setText(label);
        title.setTextSize(12);
        title.setLetterSpacing(.05f);
        title.setTextColor(cInkSoft());
        title.setPadding(dp(12), 0, dp(12), 0);
        for (int i = 0; i < 2; i++) {
            View rule = new View(this);
            rule.setBackgroundColor(cStroke());
            row.addView(rule, new LinearLayout.LayoutParams(dp(44), dp(1)));
            if (i == 0) row.addView(title);
        }
        return row;
    }

    View makeDateDivider(String label) {
        LinearLayout wrap = new LinearLayout(this);
        wrap.setGravity(Gravity.CENTER);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, -2);
        lp.setMargins(0, dp(6), 0, dp(10));
        wrap.setLayoutParams(lp);
        TextView pill = new TextView(this);
        pill.setText(label);
        pill.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11.5f);
        pill.setTextColor(cMuted());
        pill.setBackground(roundedBg(cSoft(), cStroke(), 1, 12));
        pill.setPadding(dp(12), dp(3), dp(12), dp(3));
        wrap.addView(pill, new LinearLayout.LayoutParams(-2, -2));
        return wrap;
    }
    CharSequence highlightText(String text, String query) {
        if (query == null || query.isEmpty() || text == null || text.isEmpty()) return text == null ? "" : text;
        String lower = text.toLowerCase(Locale.ROOT), q = query.toLowerCase(Locale.ROOT);
        int idx = lower.indexOf(q);
        if (idx < 0) return text;
        android.text.SpannableString sp = new android.text.SpannableString(text);
        while (idx >= 0) {
            sp.setSpan(new android.text.style.BackgroundColorSpan(darkTheme ? 0xff705524 : 0xfff5df9f), idx, idx + q.length(), android.text.Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
            sp.setSpan(new android.text.style.ForegroundColorSpan(cInk()), idx, idx + q.length(), android.text.Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
            idx = lower.indexOf(q, idx + q.length());
        }
        return sp;
    }
    private static String unwrapAction(String text) {
        return text.trim().replaceAll("^[（(]+|[）)]+$", "").trim();
    }

    static String[] splitActionSpeech(String rawText, String explicitAction) {
        java.util.Set<String> actions = new java.util.LinkedHashSet<>();
        if (explicitAction != null) {
            for (String part : explicitAction.split("；")) {
                String action = unwrapAction(part);
                if (!action.isEmpty()) actions.add(action);
            }
        }
        String src = rawText == null ? "" : rawText;
        java.util.regex.Matcher m = java.util.regex.Pattern.compile("[（(]+([^（）()]{1,400})[）)]+").matcher(src);
        StringBuffer speechBuf = new StringBuffer();
        int end = 0;
        while (m.find()) {
            String inner = m.group(1).trim();
            String before = src.substring(end, m.start());
            boolean leading = before.substring(before.lastIndexOf('\n') + 1).trim().isEmpty();
            if (actions.contains(inner) || leading || inner.matches("^(?:她|若叶睦|动作[:：]).*")) {
                actions.add(inner);
                m.appendReplacement(speechBuf, "");
                end = m.end();
            }
        }
        m.appendTail(speechBuf);
        String speech = speechBuf.toString().replaceAll("[ \t]*\n{2,}[ \t]*", "\n").trim();
        return new String[]{String.join("；", actions), speech};
    }

    private static String clipQuote(String text, int limit) {
        String trimmed = text.trim();
        return trimmed.substring(0, trimmed.offsetByCodePoints(0, Math.min(limit, trimmed.codePointCount(0, trimmed.length()))));
    }

    private void quoteMessage(String id, JSONObject message, String speech) {
        String snippet = speech.trim();
        if (snippet.isEmpty()) {
            if (!message.isNull("picture") || !message.isNull("picture_key")) snippet = "[图片]";
            else if (!message.isNull("voice")) snippet = "[语音]";
            else snippet = "[消息]";
        }
        try {
            stageQuote(Peer.obj("kind", "message", "id", id,
                    "author", "user".equals(message.optString("role")) ? "我" : "若叶睦",
                    "snippet", clipQuote(snippet, 240)), true);
        } catch (JSONException ignored) {}
    }

    private void messageActions(View anchor, Runnable reply) {
        PopupMenu menu = new PopupMenu(this, anchor);
        menu.getMenu().add("引用回复");
        menu.setOnMenuItemClickListener(item -> { reply.run(); return true; });
        menu.show();
    }

    private void openQuotedMessage(JSONObject quote, String author, String preview) {
        View target = messageRows.get(quote.optString("id"));
        if (target != null) {
            scroll.removeCallbacks(bottomScroll);
            scroll.smoothScrollTo(0, Math.max(0, target.getTop() - dp(8)));
            return;
        }
        showText(author, preview);
    }

    static String recordedScene(JSONObject body) {
        String value = body.optString("scene");
        if ("remote".equals(value) || "together".equals(value)) return value;
        return "together".equals(body.optString("presence")) ? "together" : "remote";
    }

    private static final String[][] DEFECT_TAGS = {
        {"ai_counselor", "AI客服/咨询腔"}, {"turning_word", "转折腔"},
        {"over_talk", "话太多"}, {"scene_leak", "场景/位置穿帮"},
        {"ooc_sweet", "出戏甜宠"}, {"sycophancy", "迎合吹捧"},
        {"memory_hallucination", "记错事实"}
    };

    // Serialize network operations independently of sync, voice and image work. Only
    // the UI thread owns feedback state. Never persist training data in the replica.
    private final ExecutorService feedbackExecutor = Executors.newSingleThreadExecutor();
    private final HashMap<String, JSONObject> ratings = new HashMap<>();
    private final LruCache<String, JSONObject> feedbackDrafts = new LruCache<>(8);
    private final HashMap<String, Button[]> feedbackButtons = new HashMap<>();
    private final java.util.HashSet<String> savingFeedback = new java.util.HashSet<>();
    private boolean fetchingFeedback;
    private long nextFeedbackRefresh;

    private void refreshFeedback() {
        if (!foregroundVisible || fetchingFeedback || feedbackButtons.isEmpty() || !peer.pref.contains("token")
                || SystemClock.elapsedRealtime() < nextFeedbackRefresh) return;
        fetchingFeedback = true;
        feedbackExecutor.execute(() -> {
            try {
                JSONArray rows = peer.fetchFeedback();
                HashMap<String, JSONObject> fresh = new HashMap<>();
                for (int i = 0; i < rows.length(); i++) {
                    JSONObject item = rows.getJSONObject(i);
                    String key = item.getString("message_key");
                    if (key.startsWith("ev:")) fresh.put(key.substring(3), item);
                }
                runOnUiThread(() -> {
                    if (closed) return;
                    ratings.clear();
                    ratings.putAll(fresh);
                    for (String id : feedbackButtons.keySet()) paintFeedback(id);
                });
            } catch (Exception ignored) {
                // Keep the last confirmed state when offline. Only user actions show a toast.
            } finally {
                runOnUiThread(() -> {
                    fetchingFeedback = false;
                    nextFeedbackRefresh = SystemClock.elapsedRealtime() + 60000;
                });
            }
        });
    }

    private void addFeedback(LinearLayout foot, String id) {
        Button up = makePillButton("👍", null, 0, 0, 0, cMuted(), 32, () -> {
            JSONObject old = ratings.get(id);
            boolean remove = old != null && "up".equals(old.optString("rating"));
            submitFeedback(id, remove ? null : "up", new JSONArray(), "", null);
        });
        Button down = makePillButton("👎", null, 0, 0, 0, cMuted(), 32, () -> editFeedback(id));
        Button[] pair = {up, down};
        feedbackButtons.put(id, pair);
        for (Button button : pair) {
            button.setPadding(0, 0, 0, 0);
            button.setTextSize(12);
            button.setIncludeFontPadding(false);
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(dp(36), dp(32));
            lp.leftMargin = dp(button == up ? 6 : 4);
            foot.addView(button, lp);
        }
        paintFeedback(id);
    }

    private void paintFeedback(String id) {
        Button[] pair = feedbackButtons.get(id);
        if (pair == null) return;
        JSONObject item = ratings.get(id);
        String rating = item == null ? "" : item.optString("rating");
        boolean busy = savingFeedback.contains(id);
        for (int i = 0; i < pair.length; i++) {
            boolean up = i == 0, selected = (up ? "up" : "down").equals(rating);
            Button button = pair[i];
            button.setSelected(selected);
            button.setEnabled(!busy);
            button.setAlpha(busy ? .35f : selected ? 1f : .76f);
            button.setContentDescription(up ? (selected ? "取消赞" : "赞") : (selected ? "编辑或取消踩" : "踩"));
            button.setBackground(interactiveBg(selected ? (up ? cTint() : cAmberSoft()) : cSoft(), 0, 0, 16));
        }
    }

    private void editFeedback(String id) {
        JSONObject old = ratings.get(id);
        JSONObject values = feedbackDrafts.get(id);
        if (values == null) values = old;
        JSONArray tags = values == null ? null : values.optJSONArray("defect_tags");
        LinearLayout panel = readingColumn(18, 14);
        addReadingText(panel, "这条回复哪里不合适？", 17, cInk(), true, false, 0);
        addReadingText(panel, "标签和补充内容都可以留空", 12, cMuted(), false, false, 3);
        ArrayList<CheckBox> boxes = new ArrayList<>();
        LinearLayout tagRow = null;
        for (String[] tag : DEFECT_TAGS) {
            if (boxes.size() % 2 == 0) {
                tagRow = momentRow(panel, 0);
                tagRow.setWeightSum(2);
            }
            CheckBox box = new CheckBox(this);
            box.setText(tag[1]);
            box.setTextSize(13);
            box.setTextColor(cInkSoft());
            box.setButtonTintList(ColorStateList.valueOf(cAccent()));
            if (tags != null) for (int j = 0; j < tags.length(); j++) {
                if (tag[0].equals(tags.optString(j))) box.setChecked(true);
            }
            boxes.add(box);
            tagRow.addView(box, new LinearLayout.LayoutParams(0, -2, 1));
        }
        EditText rewrite = momentField("希望睦这样回复…", 8000, true);
        EditText note = momentField("补充说明（可选）", 4000, false);
        if (values != null) {
            rewrite.setText(values.optString("ideal_rewrite"));
            note.setText(values.optString("note"));
        }
        panel.addView(rewrite);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, -2);
        lp.topMargin = dp(8);
        panel.addView(note, lp);
        AlertDialog.Builder builder = dialogBuilder().setView(readingScroll(panel))
                .setNegativeButton("取消", null)
                .setPositiveButton("保存", (dialog, which) -> {
                    JSONArray chosen = new JSONArray();
                    for (int i = 0; i < boxes.size(); i++) {
                        if (boxes.get(i).isChecked()) chosen.put(DEFECT_TAGS[i][0]);
                    }
                    submitFeedback(id, "down", chosen, rewrite.getText().toString().trim(), note.getText().toString().trim());
                });
        if (old != null && "down".equals(old.optString("rating"))) {
            builder.setNeutralButton("取消踩", (dialog, which) -> submitFeedback(id, null, null, null, null));
        }
        builder.show();
    }

    private void submitFeedback(String id, String rating, JSONArray tags, String rewrite, String note) {
        if (!savingFeedback.add(id)) return;
        paintFeedback(id);
        feedbackExecutor.execute(() -> {
            try {
                if (rating == null) peer.deleteFeedback(id);
                JSONObject saved = rating == null ? null : peer.saveFeedback(id, rating, tags, rewrite, note);
                runOnUiThread(() -> {
                    if (closed) return;
                    feedbackDrafts.remove(id);
                    if (saved == null) ratings.remove(id);
                    else ratings.put(id, saved);
                    savingFeedback.remove(id);
                    paintFeedback(id);
                });
            } catch (Exception unavailable) {
                runOnUiThread(() -> {
                    if (closed) return;
                    savingFeedback.remove(id);
                    paintFeedback(id);
                    if ("down".equals(rating)) {
                        try {
                            feedbackDrafts.put(id, Peer.obj("defect_tags", tags, "ideal_rewrite", rewrite, "note", note));
                        } catch (JSONException ignored) {}
                    }
                    nextFeedbackRefresh = 0;
                    Toast.makeText(this, "反馈未同步，请连接后重试", Toast.LENGTH_SHORT).show();
                });
            }
        });
    }

    private Drawable insetNote(int stripe) {
        android.graphics.drawable.LayerDrawable layers = new android.graphics.drawable.LayerDrawable(
                new Drawable[]{roundedBg(cAccent(), 0, 0, 11), roundedBg(cSoft(), 0, 0, 11)});
        layers.setLayerInset(1, dp(stripe), 0, 0, 0);
        return layers;
    }

    private static String moodLabel(String emotion) {
        switch (emotion) {
            case "calm": return "平静";
            case "happy": return "开心";
            case "sad": return "难过";
            case "shy": return "害羞";
            case "worried": return "担心";
            case "surprised": return "惊讶";
            case "tired": return "有点累";
            case "annoyed": return "烦闷";
            default: return emotion;
        }
    }

    View makeBubble(String eventId, JSONObject b, String rowState, int maxWidth) {
        boolean mine = "user".equals(b.optString("role"));
        boolean isTogether = "together".equals(recordedScene(b));
        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.VERTICAL);
        row.setGravity(mine ? Gravity.END : Gravity.START);
        LinearLayout.LayoutParams rowLp = new LinearLayout.LayoutParams(-1, -2);
        rowLp.bottomMargin = dp(12);
        row.setLayoutParams(rowLp);

        String rawText = b.optString("text", "");
        if (b.has("interaction") || "scene_result".equals(b.optString("source"))) {
            TextView caption = new TextView(this);
            caption.setTextColor(cInkSoft());
            caption.setGravity(Gravity.CENTER);
            caption.setTextSize(14);
            String kind = b.optString("interaction");
            String prefix = mine ? ("observe".equals(kind) ? "观察 · " : "gesture".equals(kind) ? "小动作 · " : "action".equals(kind) ? "动作 · " : "位置 · ") : "";
            String status = Peer.SEND_FAILED.equals(rowState) ? "（未执行，需在线重试）" :
                    "queued".equals(rowState) ? "（待处理）" : "interrupted".equals(rowState) ? "（未完成）" : "";
            caption.setText(prefix + rawText + status);
            row.setGravity(Gravity.CENTER);
            row.addView(caption);
            if (Peer.SEND_FAILED.equals(rowState)) caption.setOnClickListener(v -> {
                peer.discardSendFailed(eventId);
                render();
            });
            return row;
        }
        JSONObject cueObj = b.optJSONObject("cue");
        String cueAction = cueObj != null ? cueObj.optString("action", "").trim() : "";
        String cueMood = cueObj != null ? cueObj.optString("mood", "").trim() : "";
        if (cueMood.isEmpty() && cueObj != null) cueMood = moodLabel(cueObj.optString("emotion"));
        String displayAction = "";
        String displaySpeech = rawText;
        if (!mine) {
            String[] split = splitActionSpeech(rawText, cueAction);
            displayAction = split[0];
            displaySpeech = split[1];
        }
        boolean hasCue = !mine && (!displayAction.isEmpty() || (!isTogether && !cueMood.isEmpty()));
        StringBuilder cueFull = new StringBuilder();
        if (!cueMood.isEmpty()) cueFull.append("心情 · ").append(cueMood);
        if (!displayAction.isEmpty()) {
            if (cueFull.length() > 0) cueFull.append("\n");
            cueFull.append("动作 · ").append(displayAction);
        }

        LinearLayout lineWrap = new LinearLayout(this);
        lineWrap.setOrientation(LinearLayout.HORIZONTAL);
        lineWrap.setGravity(mine ? (Gravity.END | Gravity.BOTTOM) : (Gravity.START | Gravity.BOTTOM));
        View face = new ChatAvatar(mine ? "user" : "assistant");
        LinearLayout.LayoutParams faceParams = new LinearLayout.LayoutParams(dp(34), dp(34));
        faceParams.gravity = Gravity.TOP;
        faceParams.setMargins(mine ? dp(5) : 0, 0, mine ? 0 : dp(5), 0);
        if (!mine) lineWrap.addView(face, faceParams);

        JSONObject quote = b.optJSONObject("quote");
        String picKey = b.isNull("picture") ? "" : b.optString("picture");
        if (picKey.isEmpty() && !b.isNull("picture_key")) picKey = b.optString("picture_key", "");
        String origKey = b.isNull("original") ? "" : b.optString("original");
        boolean hasVoice = !b.isNull("voice") && !b.optString("voice").isEmpty();
        long readingId = mine ? 0 : b.optLong("reading_id", 0);
        boolean imageOnly = mine && !picKey.isEmpty() && displaySpeech.trim().isEmpty()
                && displayAction.isEmpty() && !hasVoice && readingId <= 0 && quote == null;
        String speech = displaySpeech;
        Runnable reply = () -> quoteMessage(eventId, b, speech);
        LinearLayout card = new LinearLayout(this);
        card.setOrientation(LinearLayout.VERTICAL);
        if (!imageOnly) {
            card.setBackground(bubbleBg(mine));
            card.setPadding(dp(15), dp(11), dp(15), dp(11));
            card.setMinimumWidth(dp(72));
            card.setElevation(mine ? 0 : dp(1));
        }
        card.setOnClickListener(v -> messageActions(v, reply));
        card.setOnLongClickListener(v -> { messageActions(v, reply); return true; });

        int bubbleTextWidth = Math.max(dp(64), maxWidth - card.getPaddingLeft() - card.getPaddingRight());
        if (quote != null) {
            boolean readingQuote = "reading".equals(quote.optString("kind"));
            String author = quote.optString("author", readingQuote ? "一起阅读" : "对话");
            String title = quote.optString("title", ""), snippet = quote.optString("snippet", "");
            String detail = title.isEmpty() ? snippet : snippet.isEmpty() ? title : title + " · " + snippet;
            LinearLayout excerpt = readingColumn(10, 7);
            long quotedReadingId = readingQuote ? quote.optLong("id", 0) : 0;
            excerpt.setBackground(insetNote(3));
            TextView source = addReadingText(excerpt, author, 12, cAccent(), true, false, 0);
            TextView preview = addReadingText(excerpt, detail.isEmpty() ? "引用消息" : detail,
                    12.5f, cMuted(), false, false, 2);
            for (TextView line : new TextView[]{source, preview}) {
                line.setMaxWidth(bubbleTextWidth - dp(20));
                line.setSingleLine(true);
                line.setEllipsize(TextUtils.TruncateAt.END);
            }
            excerpt.setOnClickListener(v -> {
                if (quotedReadingId > 0) openReadingShelf(quotedReadingId);
                else openQuotedMessage(quote, author, detail);
            });
            excerpt.setOnLongClickListener(v -> { messageActions(v, reply); return true; });
            LinearLayout.LayoutParams quoteParams = new LinearLayout.LayoutParams(-2, -2);
            quoteParams.bottomMargin = dp(7);
            card.addView(excerpt, quoteParams);
        }
        TextView narration = null;
        if (!mine && isTogether && !displayAction.isEmpty()) {
            TextView actView = new TextView(this);
            narration = actView;
            actView.setText(highlightText(displayAction, searchQuery));
            actView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
            actView.setTypeface(null, Typeface.ITALIC);
            actView.setLineSpacing(dp(3), 1.0f);
            actView.setTextColor(cMuted());
            actView.setBackground(insetNote(2));
            actView.setPadding(dp(10), dp(7), dp(10), dp(7));
            actView.setMaxWidth(bubbleTextWidth);
            LinearLayout.LayoutParams aLp = new LinearLayout.LayoutParams(-2, -2);
            aLp.setMargins(0, 0, 0, displaySpeech.isEmpty() ? 0 : dp(8));
            card.addView(actView, aLp);
        }
        if (!displaySpeech.trim().isEmpty()) {
            TextView body = new TextView(this);
            body.setText(highlightText(displaySpeech, searchQuery));
            body.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
            body.setLineSpacing(dp(5), 1.0f);
            body.setIncludeFontPadding(true);
            body.setTextColor(cInk());
            body.setTextIsSelectable(true);
            body.setMaxWidth(bubbleTextWidth);
            body.setOnClickListener(v -> { if (!body.hasSelection()) messageActions(v, reply); });
            body.setCustomSelectionActionModeCallback(new ActionMode.Callback() {
                @Override public boolean onCreateActionMode(ActionMode mode, Menu menu) {
                    menu.add(0, Menu.FIRST, 0, "引用回复");
                    return true;
                }
                @Override public boolean onPrepareActionMode(ActionMode mode, Menu menu) { return false; }
                @Override public boolean onActionItemClicked(ActionMode mode, MenuItem item) {
                    if (item.getItemId() != Menu.FIRST) return false;
                    mode.finish();
                    reply.run();
                    return true;
                }
                @Override public void onDestroyActionMode(ActionMode mode) {}
            });
            card.addView(body, new LinearLayout.LayoutParams(-2, -2));
        }

        if (!picKey.isEmpty()) {
            InlinePicture picture = new InlinePicture(picKey, bubbleTextWidth, !origKey.isEmpty());
            if (card.getChildCount() == 0) ((LinearLayout.LayoutParams) picture.getLayoutParams()).topMargin = 0;
            picture.setOnLongClickListener(v -> { messageActions(v, reply); return true; });
            inlinePictures.add(picture);
            card.addView(picture);
        }
        LinearLayout imageMeta = imageOnly ? readingColumn(0, 0) : null;
        if (!origKey.isEmpty() || hasVoice || readingId > 0) {
            LinearLayout mediaBar = new LinearLayout(this);
            mediaBar.setOrientation(LinearLayout.VERTICAL);
            if (!origKey.isEmpty()) {
                Button origBtn = makePillButton("查看底图", null, 0,
                        mine ? cSurface() : cSoft(), cStroke(), cInkSoft(), 32, () -> viewPicture(origKey));
                mediaBar.addView(origBtn, bubbleContentParams(6));
            }
            if (hasVoice) {
                Button voiceBtn = makePillButton("▶  播放语音", null, 0,
                        mine ? cSurface() : cSoft(), cStrokeStrong(), cAccent(), 36, v -> {
                            if (v == playingVoiceButton) stopVoice();
                            else playVoice(b, (Button) v);
                        });
                voiceBtn.setTextSize(12.5f);
                mediaBar.addView(voiceBtn, bubbleContentParams(6));
                String voiceText = b.optString("voice_text", "").trim();
                if (!b.isNull("voice_text") && !voiceText.isEmpty() && !displaySpeech.contains(voiceText)) {
                    TextView transcript = new TextView(this);
                    transcript.setText(voiceText);
                    transcript.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14.5f);
                    transcript.setTextColor(cInk());
                    transcript.setLineSpacing(dp(3), 1.0f);
                    transcript.setTextIsSelectable(true);
                    transcript.setMaxWidth(bubbleTextWidth);
                    mediaBar.addView(transcript, bubbleContentParams(5));
                }
            }
            if (readingId > 0) {
                Button readingBtn = makePillButton("查看这篇文章", null, 0,
                        cSoft(), cStroke(), cAccent(), 32, () -> openReadingShelf(readingId));
                mediaBar.addView(readingBtn, bubbleContentParams(6));
            }
            (imageOnly ? imageMeta : card).addView(mediaBar, bubbleContentParams(0));
        }

        if (hasCue && narration == null) {
            narration = new TextView(this);
            narration.setText(highlightText(cueFull.toString(), searchQuery));
            narration.setTextSize(13);
            narration.setLineSpacing(dp(3), 1f);
            narration.setTextColor(cMuted());
            narration.setBackground(roundedBg(cSoft(), 0, 0, 9));
            narration.setPadding(dp(9), dp(6), dp(9), dp(6));
            narration.setMaxWidth(bubbleTextWidth);
            card.addView(narration, bubbleContentParams(7));
        }

        String clock = formatBubbleTime(b.optLong("at", 0));
        boolean sendFailed = mine && Peer.SEND_FAILED.equals(rowState);
        boolean pending = "queued".equals(rowState) || "interrupted".equals(rowState) || sendFailed;
        boolean canRate = "assistant".equals(b.optString("role"));
        if (!clock.isEmpty() || pending || canRate) {
            LinearLayout foot = new LinearLayout(this);
            foot.setGravity(Gravity.CENTER_VERTICAL);
            LinearLayout.LayoutParams footLp = new LinearLayout.LayoutParams(-2, -2);
            footLp.gravity = mine ? Gravity.END : Gravity.START;
            footLp.setMargins(0, dp(canRate ? 2 : 7), 0, 0);
            if (!clock.isEmpty()) {
                TextView timeView = new TextView(this);
                timeView.setText(clock);
                timeView.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11.5f);
                timeView.setFontFeatureSettings("tnum");
                if (canRate) timeView.setMaxWidth(Math.max(dp(48), bubbleTextWidth - dp(80)));
                timeView.setTextColor(cMuted());
                foot.addView(timeView, new LinearLayout.LayoutParams(-2, -2));
            }
            if (pending) {
                TextView badge = new TextView(this);
                badge.setText(sendFailed ? "未发送 · 处理" : "queued".equals(rowState) ? "待处理" : "待核对");
                badge.setTextSize(TypedValue.COMPLEX_UNIT_SP, 10.5f);
                badge.setTextColor(cAmberInk());
                badge.setBackground(roundedBg(cAmberSoft(), 0, 0, 10));
                badge.setPadding(dp(7), dp(2), dp(7), dp(2));
                if (sendFailed) badge.setOnClickListener(v -> showFailedMessage(eventId, b));
                LinearLayout.LayoutParams bLp = new LinearLayout.LayoutParams(-2, -2);
                bLp.setMargins(clock.isEmpty() ? 0 : dp(6), 0, 0, 0);
                foot.addView(badge, bLp);
            }
            if (canRate) addFeedback(foot, eventId);
            (imageOnly ? imageMeta : card).addView(foot, footLp);
        }

        lineWrap.addView(card, new LinearLayout.LayoutParams(-2, -2));
        if (mine) lineWrap.addView(face, faceParams);

        if (narration != null) {
            boolean opened = isTogether != toggledCues.contains(eventId);
            TextView detail = narration;
            detail.setVisibility(opened ? View.VISIBLE : View.GONE);

            TextView tinyPill = new TextView(this);
            tinyPill.setText(opened ? "×" : "·");
            tinyPill.setContentDescription(isTogether ? "动作" : "动作与心情");
            tinyPill.setSelected(opened);
            tinyPill.setTextSize(TypedValue.COMPLEX_UNIT_SP, 17);
            tinyPill.setIncludeFontPadding(false);
            tinyPill.setTypeface(null, Typeface.BOLD);
            tinyPill.setTextColor(opened ? cAccent() : cMuted());
            tinyPill.setGravity(Gravity.CENTER);
            tinyPill.setBackground(interactiveBg(opened ? cTint() : cSoft(), cStroke(), 1, 12));
            LinearLayout.LayoutParams pLp = new LinearLayout.LayoutParams(dp(24), dp(24));
            pLp.setMargins(dp(6), 0, 0, dp(4));
            tinyPill.setOnClickListener(v -> {
                boolean show = detail.getVisibility() != View.VISIBLE;
                if (show != isTogether) toggledCues.add(eventId);
                else toggledCues.remove(eventId);
                detail.setVisibility(show ? View.VISIBLE : View.GONE);
                tinyPill.setText(show ? "×" : "·");
                tinyPill.setSelected(show);
                tinyPill.setTextColor(show ? cAccent() : cMuted());
                tinyPill.setBackground(interactiveBg(show ? cTint() : cSoft(), cStroke(), 1, 12));
            });
            lineWrap.addView(tinyPill, pLp);
        }

        row.setTag(card);
        row.addView(lineWrap, new LinearLayout.LayoutParams(-2, -2));
        if (imageMeta != null && imageMeta.getChildCount() > 0) {
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-2, -2);
            lp.setMargins(mine ? 0 : dp(39), 0, mine ? dp(39) : 0, 0);
            row.addView(imageMeta, lp);
        }
        return row;
    }

    private LinearLayout.LayoutParams bubbleContentParams(int topDp) {
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-2, -2);
        lp.topMargin = dp(topDp);
        return lp;
    }

    private final class ChatAvatar extends FrameLayout {
        final String role;
        final ImageView image;
        final TextView fallback;

        ChatAvatar(String role) {
            this(role, 17, chatAvatars);
        }

        ChatAvatar(String role, int radius, ArrayList<ChatAvatar> avatars) {
            super(CompanionActivity.this);
            this.role = role;
            boolean mine = "user".equals(role);
            setBackground(interactiveBg(cUser(), cStrokeStrong(), 1, radius));
            setPadding(dp(1), dp(1), dp(1), dp(1));
            setClipToOutline(true);
            String label = mine ? "点击更换我的头像" : "点击更换若叶睦头像";
            setContentDescription(label);
            setTooltipText(label);
            setOnClickListener(v -> pickAvatar(mine ? PICK_USER_AVATAR : PICK_ASSISTANT_AVATAR));

            image = new ImageView(CompanionActivity.this);
            image.setScaleType(ImageView.ScaleType.CENTER_CROP);
            addView(image, new FrameLayout.LayoutParams(-1, -1));
            fallback = mine ? new TextView(CompanionActivity.this) : null;
            if (fallback != null) {
                fallback.setText("我");
                fallback.setTextSize(13);
                fallback.setTextColor(cAccent());
                fallback.setGravity(Gravity.CENTER);
                fallback.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
                addView(fallback, new FrameLayout.LayoutParams(-1, -1));
            }
            avatars.add(this);
            updateImage();
        }

        void updateImage() {
            Bitmap photo = chatAvatarBitmaps.get(role);
            if (photo == null && fallback == null) image.setImageResource(getApplicationInfo().icon);
            else image.setImageBitmap(photo);
            if (fallback != null) fallback.setVisibility(photo == null ? View.VISIBLE : View.GONE);
        }
    }

    private void refreshChatAvatarViews() {
        if (closed) return;
        boolean changed = false;
        for (String role : Peer.AVATAR_ROLES) {
            File file = peer.avatarFile(role);
            if (file == null && !peer.avatarVersion(role).isEmpty()) continue;
            if (Objects.equals(file, chatAvatarFiles.get(role))) continue;
            Bitmap photo = file == null ? null : BitmapFactory.decodeFile(file.getPath());
            chatAvatarFiles.put(role, file);
            chatAvatarBitmaps.put(role, photo);
            changed = true;
        }
        if (changed) {
            for (ChatAvatar face : chatAvatars) face.updateImage();
            for (ChatAvatar face : momentCoverAvatars) face.updateImage();
            for (ChatAvatar face : momentFeedAvatars) face.updateImage();
        }
    }

    private void fetchChatAvatars() {
        for (String role : Peer.AVATAR_ROLES) {
            String version = peer.avatarVersion(role);
            if (closed || version.isEmpty() || peer.avatarFile(role) != null) continue;
            try {
                if (peer.fetchAvatar(role, version) != null) runOnUiThread(this::refreshChatAvatarViews);
            } catch (Exception ignored) { /* Retry during the next avatar poll. */ }
        }
    }

    private void pickAvatar(int requestCode) {
        if (!peer.pref.contains("token")) { notice("请先连接服务器"); return; }
        try {
            startActivityForResult(new Intent(Intent.ACTION_GET_CONTENT).addCategory(Intent.CATEGORY_OPENABLE)
                    .setType("image/*"), requestCode);
        } catch (android.content.ActivityNotFoundException unavailable) { notice("无法打开照片选择器"); }
    }

    private void openAvatarCrop(String role, android.net.Uri uri) {
        try {
            Bitmap source = decodeAvatar(uri);
            runOnUiThread(() -> {
                if (closed || isFinishing()) source.recycle();
                else showAvatarCrop(role, source);
            });
        } catch (Exception e) {
            showAvatarError(e);
        }
    }

    private void showAvatarCrop(String role, Bitmap source) {
        if (avatarCropDialog != null) avatarCropDialog.dismiss();
        LinearLayout content = new LinearLayout(this);
        content.setOrientation(LinearLayout.VERTICAL);
        content.setPadding(dp(18), dp(8), dp(18), 0);

        SeekBar zoom = new SeekBar(this);
        zoom.setMax(300);
        zoom.setContentDescription("头像缩放");
        AvatarCropView crop = new AvatarCropView(source, zoom);
        LinearLayout.LayoutParams stage = new LinearLayout.LayoutParams(-2, -2);
        stage.gravity = Gravity.CENTER_HORIZONTAL;
        content.addView(crop, stage);
        zoom.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override public void onProgressChanged(SeekBar bar, int progress, boolean fromUser) {
                if (fromUser) crop.setZoomFraction(progress / (float) bar.getMax());
            }
            @Override public void onStartTrackingTouch(SeekBar bar) {}
            @Override public void onStopTrackingTouch(SeekBar bar) {}
        });

        LinearLayout controls = new LinearLayout(this);
        controls.setGravity(Gravity.CENTER_VERTICAL);
        TextView smaller = new TextView(this), larger = new TextView(this);
        smaller.setText("缩小");
        larger.setText("放大");
        controls.addView(smaller);
        controls.addView(zoom, new LinearLayout.LayoutParams(0, dp(42), 1));
        controls.addView(larger);
        content.addView(controls, new LinearLayout.LayoutParams(-1, -2));
        TextView hint = new TextView(this);
        hint.setText("拖动调整位置，双指或滑块缩放");
        hint.setGravity(Gravity.CENTER);
        content.addView(hint, new LinearLayout.LayoutParams(-1, -2));

        AlertDialog dialog = dialogBuilder().setTitle("调整头像").setView(content)
                .setNegativeButton("取消", null)
                .setPositiveButton("确定", (d, which) -> {
                    Bitmap cropped = crop.exportCropped(320);
                    avatarExecutor.execute(() -> uploadChatAvatar(role, cropped));
                }).create();
        avatarCropDialog = dialog;
        dialog.setOnDismissListener(d -> {
            if (avatarCropDialog == dialog) avatarCropDialog = null;
            source.recycle();
        });
        dialog.show();
    }

    private void uploadChatAvatar(String role, Bitmap cropped) {
        try (ByteArrayOutputStream out = new ByteArrayOutputStream()) {
            if (!cropped.compress(Bitmap.CompressFormat.PNG, 100, out)) throw new IOException("图片编码失败");
            peer.uploadAvatar(role, out.toByteArray());
            String version = peer.avatarVersion(role);
            if (!version.isEmpty()) {
                try { peer.fetchAvatar(role, version); }
                catch (Exception ignored) { /* The status-driven download will retry. */ }
            }
            runOnUiThread(this::refreshChatAvatarViews);
        } catch (Exception e) {
            showAvatarError(e);
        } finally {
            cropped.recycle();
        }
    }

    private void showAvatarError(Exception error) {
        runOnUiThread(() -> {
            if (!closed) Toast.makeText(this, "无法更换头像 · " + error.getMessage(), Toast.LENGTH_SHORT).show();
        });
    }

    private static int avatarSample(int width, int height, int maxSize) {
        int size = Math.max(width, height), sample = 1;
        while ((size + (long) sample - 1) / sample > maxSize) sample *= 2;
        return sample;
    }

    private byte[] momentPayload(android.net.Uri uri) throws IOException {
        final int limit = 8 * 1024 * 1024;
        BitmapFactory.Options bounds = new BitmapFactory.Options();
        bounds.inJustDecodeBounds = true;
        try (InputStream in = getContentResolver().openInputStream(uri)) {
            if (in == null) throw new IOException("无法读取照片");
            BitmapFactory.decodeStream(in, null, bounds);
        }
        String mime = bounds.outMimeType;
        if ("image/jpeg".equals(mime) || "image/png".equals(mime) ||
                "image/webp".equals(mime) || "image/gif".equals(mime)) {
            try {
                InputStream in = getContentResolver().openInputStream(uri);
                if (in == null) throw new IOException("无法读取照片");
                return Peer.read(in, limit);
            } catch (Peer.SizeLimitException large) {
                // Re-open from the URI and downsample during decode.
            }
        }
        Bitmap photo = decodePhoto(uri, 2560);
        try {
            if (photo.hasAlpha()) {
                Bitmap flat = Bitmap.createBitmap(photo.getWidth(), photo.getHeight(), Bitmap.Config.ARGB_8888);
                android.graphics.Canvas canvas = new android.graphics.Canvas(flat);
                canvas.drawColor(android.graphics.Color.WHITE);
                canvas.drawBitmap(photo, 0, 0, null);
                photo.recycle();
                photo = flat;
            }
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            for (int quality : new int[]{90, 78, 65}) {
                out.reset();
                if (photo.compress(Bitmap.CompressFormat.JPEG, quality, out) && out.size() <= limit)
                    return out.toByteArray();
            }
            throw new IOException("照片压缩后仍超过 8 MiB，请裁剪后重试");
        } finally {
            photo.recycle();
        }
    }

    private Bitmap decodeAvatar(android.net.Uri uri) throws IOException {
        return decodePhoto(uri, 1600);
    }

    private Bitmap decodePhoto(android.net.Uri uri, int maxEdge) throws IOException {
        Bitmap source;
        Matrix orientation = new Matrix();
        if (Build.VERSION.SDK_INT >= 28) {
            source = android.graphics.ImageDecoder.decodeBitmap(android.graphics.ImageDecoder.createSource(getContentResolver(), uri),
                    (decoder, info, file) -> {
                        decoder.setAllocator(android.graphics.ImageDecoder.ALLOCATOR_SOFTWARE);
                        decoder.setTargetSampleSize(avatarSample(info.getSize().getWidth(), info.getSize().getHeight(), maxEdge));
                    });
        } else {
            BitmapFactory.Options options = new BitmapFactory.Options();
            options.inJustDecodeBounds = true;
            try (InputStream in = getContentResolver().openInputStream(uri)) {
                BitmapFactory.decodeStream(in, null, options);
            }
            options.inSampleSize = avatarSample(options.outWidth, options.outHeight, maxEdge);
            options.inJustDecodeBounds = false;
            try (InputStream in = getContentResolver().openInputStream(uri)) {
                source = BitmapFactory.decodeStream(in, null, options);
            }
            if (source == null) throw new IOException("图片解码失败");
            try (InputStream in = getContentResolver().openInputStream(uri)) {
                if (in != null) {
                    android.media.ExifInterface exif = new android.media.ExifInterface(in);
                    switch (exif.getAttributeInt(android.media.ExifInterface.TAG_ORIENTATION, 1)) {
                        case 2: orientation.setScale(-1, 1); break;
                        case 3: orientation.setRotate(180); break;
                        case 4: orientation.setScale(1, -1); break;
                        case 5: orientation.setRotate(90); orientation.postScale(-1, 1); break;
                        case 6: orientation.setRotate(90); break;
                        case 7: orientation.setRotate(-90); orientation.postScale(-1, 1); break;
                        case 8: orientation.setRotate(-90); break;
                    }
                }
            } catch (IOException ignored) { /* Some image formats carry no EXIF data. */ }
        }
        if (orientation.isIdentity()) return source;
        Bitmap rotated = Bitmap.createBitmap(source, 0, 0, source.getWidth(), source.getHeight(), orientation, true);
        if (rotated != source) source.recycle();
        return rotated;
    }

    private final class AvatarCropView extends View {
        private static final int NO_POINTER = -1;
        private final Bitmap bitmap;
        private final Paint imagePaint = new Paint(Paint.FILTER_BITMAP_FLAG);
        private final Paint maskPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Paint ringPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Path mask = new Path();
        private final RectF imageBounds = new RectF();
        private final ScaleGestureDetector pinch;
        private float radius, minScale, scale, dx, dy, lastX, lastY;
        private int dragPointer = NO_POINTER;

        AvatarCropView(Bitmap bitmap, SeekBar zoom) {
            super(CompanionActivity.this);
            this.bitmap = bitmap;
            setContentDescription("圆形头像预览");
            setBackgroundColor(cTrack());
            maskPaint.setColor(0x99000000);
            ringPaint.setColor(Color.WHITE);
            ringPaint.setStyle(Paint.Style.STROKE);
            ringPaint.setStrokeWidth(dp(2));
            pinch = new ScaleGestureDetector(getContext(), new ScaleGestureDetector.SimpleOnScaleGestureListener() {
                @Override public boolean onScale(ScaleGestureDetector detector) {
                    zoomTo(scale * detector.getScaleFactor(), detector.getFocusX() - getWidth() / 2f,
                            detector.getFocusY() - getHeight() / 2f);
                    zoom.setProgress(Math.round((scale / minScale - 1f) * zoom.getMax() / 3f));
                    return true;
                }
            });
            pinch.setQuickScaleEnabled(false);
        }

        @Override protected void onMeasure(int widthSpec, int heightSpec) {
            int limit = Math.min(dp(300), Math.max(dp(120), getResources().getDisplayMetrics().heightPixels - dp(220)));
            int side = Math.min(resolveSize(limit, widthSpec), resolveSize(limit, heightSpec));
            setMeasuredDimension(side, side);
        }

        @Override protected void onSizeChanged(int width, int height, int oldWidth, int oldHeight) {
            radius = Math.min(width, height) * 0.44f;
            float nextMinScale = 2f * radius / Math.min(bitmap.getWidth(), bitmap.getHeight());
            if (minScale > 0f) {
                float ratio = nextMinScale / minScale;
                scale *= ratio;
                dx *= ratio;
                dy *= ratio;
            } else {
                scale = nextMinScale;
            }
            minScale = nextMinScale;
            clampPan();
            mask.rewind();
            mask.setFillType(Path.FillType.EVEN_ODD);
            mask.addRect(0, 0, width, height, Path.Direction.CW);
            mask.addCircle(width / 2f, height / 2f, radius, Path.Direction.CW);
        }

        private void drawImage(Canvas canvas) {
            float x = getWidth() / 2f + dx, y = getHeight() / 2f + dy;
            float halfWidth = bitmap.getWidth() * scale / 2f, halfHeight = bitmap.getHeight() * scale / 2f;
            imageBounds.set(x - halfWidth, y - halfHeight, x + halfWidth, y + halfHeight);
            canvas.drawBitmap(bitmap, null, imageBounds, imagePaint);
        }

        @Override protected void onDraw(Canvas canvas) {
            if (bitmap.isRecycled()) return;
            drawImage(canvas);
            canvas.drawPath(mask, maskPaint);
            canvas.drawCircle(getWidth() / 2f, getHeight() / 2f, radius, ringPaint);
        }

        private void clampPan() {
            float maxX = Math.max(0f, bitmap.getWidth() * scale / 2f - radius);
            float maxY = Math.max(0f, bitmap.getHeight() * scale / 2f - radius);
            dx = Math.max(-maxX, Math.min(maxX, dx));
            dy = Math.max(-maxY, Math.min(maxY, dy));
        }

        private void zoomTo(float requested, float focusX, float focusY) {
            if (minScale <= 0f) return;
            float next = Math.max(minScale, Math.min(minScale * 4f, requested));
            dx = focusX + (dx - focusX) * next / scale;
            dy = focusY + (dy - focusY) * next / scale;
            scale = next;
            clampPan();
            invalidate();
        }

        void setZoomFraction(float t) {
            zoomTo(minScale * (1f + 3f * t), 0f, 0f);
        }

        private void startDrag(MotionEvent event, int index) {
            dragPointer = event.getPointerId(index);
            lastX = event.getX(index);
            lastY = event.getY(index);
        }

        @Override public boolean onTouchEvent(MotionEvent event) {
            pinch.onTouchEvent(event);
            switch (event.getActionMasked()) {
                case MotionEvent.ACTION_DOWN:
                    getParent().requestDisallowInterceptTouchEvent(true);
                    startDrag(event, 0);
                    break;
                case MotionEvent.ACTION_POINTER_UP:
                    if (event.getPointerCount() == 2) startDrag(event, 1 - event.getActionIndex());
                    break;
                case MotionEvent.ACTION_MOVE:
                    int index = event.findPointerIndex(dragPointer);
                    if (event.getPointerCount() == 1 && !pinch.isInProgress() && index >= 0) {
                        float x = event.getX(index), y = event.getY(index);
                        dx += x - lastX;
                        dy += y - lastY;
                        lastX = x;
                        lastY = y;
                        clampPan();
                        invalidate();
                    }
                    break;
                case MotionEvent.ACTION_UP:
                case MotionEvent.ACTION_CANCEL:
                    dragPointer = NO_POINTER;
                    getParent().requestDisallowInterceptTouchEvent(false);
                    break;
            }
            return true;
        }

        Bitmap exportCropped(int outSize) {
            Bitmap result = Bitmap.createBitmap(outSize, outSize, Bitmap.Config.ARGB_8888);
            Canvas canvas = new Canvas(result);
            float factor = outSize / (2f * radius);
            canvas.scale(factor, factor);
            canvas.translate(radius - getWidth() / 2f, radius - getHeight() / 2f);
            drawImage(canvas);
            return result;
        }
    }

    void render() {
        if (closed) return;
        updateSceneTabs();
        refreshChatAvatarViews();
        if (momentsVisible) {
            if (foregroundVisible) refreshMoments(false);
            return;
        }
        java.util.ArrayList<String> ids = new java.util.ArrayList<>();
        java.util.ArrayList<JSONObject> items = new java.util.ArrayList<>();
        java.util.ArrayList<String> states = new java.util.ArrayList<>();
        String q = searchQuery;
        StringBuilder sig = new StringBuilder(scene).append('|').append(q).append('|');
        String sql = q.isEmpty()
                ? "SELECT id,body,state FROM (SELECT rowid AS n,id,body,state FROM journal ORDER BY rowid DESC LIMIT 350) ORDER BY n"
                : "SELECT id,body,state FROM journal ORDER BY rowid";
        try (Cursor c = peer.db.rawQuery(sql, null)) {
            while (c.moveToNext()) {
                String id = c.getString(0), raw = c.getString(1), st = c.getString(2);
                JSONObject b = new JSONObject(raw);
                String eventScene = recordedScene(b);
                latestScene = eventScene;
                if (!"all".equals(scene) && !scene.equals(eventScene)) continue;
                ids.add(id);
                items.add(b);
                states.add(st);
                sig.append(id).append(':').append(raw.hashCode()).append(':').append(st).append(';');
            }
        } catch (Exception e) { notice("记录暂时无法打开"); return; }

        updateDestination();
        renderAvatar();
        for (int i=items.size()-1;i>=0;i--) {
            if (!items.get(i).optBoolean("quiet_action") && !"scene_result".equals(items.get(i).optString("source")) && "assistant".equals(items.get(i).optString("role"))) { dayClock.received(ids.get(i)); break; }
        }
        // Trigger Live2D reaction when a new assistant message arrives in 主世界
        if ("together".equals(sendScene())) {
            for (int i = items.size() - 1; i >= 0; i--) {
                JSONObject item = items.get(i);
                if (!"scene_result".equals(item.optString("source")) && "assistant".equals(item.optString("role")) && "together".equals(recordedScene(item))) {
                    String aid = ids.get(i);
                    if (!aid.equals(lastReactedEventId)) {
                        boolean shouldReact = !lastReactedEventId.isEmpty();
                        lastReactedEventId = aid;
                        if (shouldReact && (!item.optBoolean("quiet_action") ||
                                Math.abs(System.currentTimeMillis()/1000 - item.optLong("at")) < 120))
                            dispatchReplyReaction(item);
                    }
                    break;
                }
            }
        }

        String key = sig.toString();
        if (key.equals(lastRenderKey)) {
            refreshFeedback();
            return;
        }
        lastRenderKey = key;

        boolean wasNearBottom = stickyBottom;
        chatList.removeAllViews();
        inlinePictures.clear();
        chatAvatars.clear();
        messageRows.clear();
        feedbackButtons.clear();
        picturesNeedRefresh = true;
        searchMatchViews.clear();
        highlightedCard = null;
        if (items.isEmpty()) {
            TextView empty = new TextView(this);
            empty.setText("安静的温室里还没有消息，想到什么就可以跟睦说。");
            empty.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
            empty.setTextColor(cMuted());
            empty.setGravity(Gravity.CENTER);
            empty.setBackground(roundedBg(cSoft(), cStroke(), 1, 14));
            empty.setPadding(dp(20), dp(18), dp(20), dp(18));
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, -2);
            lp.setMargins(dp(12), dp(28), dp(12), dp(12));
            chatList.addView(empty, lp);
            updateSearchCounter();
            if (wasNearBottom) scrollToBottom(true);
            return;
        }
        int maxWidth = Math.max(dp(90), Math.min(dp(560), getResources().getDisplayMetrics().widthPixels - dp(97)));
        String prevDay = "", prevScene = "";
        String qLower = q.toLowerCase(Locale.ROOT);
        for (int i = 0; i < items.size(); i++) {
            JSONObject item = items.get(i);
            long at = item.optLong("at", 0);
            String dk = formatDayKey(at);
            if (!dk.isEmpty() && !dk.equals(prevDay)) {
                chatList.addView(makeDateDivider(formatDayDivider(at)));
                prevDay = dk;
                prevScene = "";
            }
            String recorded = recordedScene(item);
            if ("all".equals(scene) && !recorded.equals(prevScene)) {
                String label = "together".equals(recorded) ? "面对面 · 主世界"
                        : prevScene.isEmpty() ? "线上联系" : "转为线上联系";
                String time = at > 0 ? lifeFormat("HH:mm").format(new Date(at * 1000L)) + " · " : "";
                chatList.addView(sceneDivider(time + label));
                prevScene = recorded;
            }
            View bubble = makeBubble(ids.get(i), item, states.get(i), maxWidth);
            messageRows.put(ids.get(i), bubble);
            chatList.addView(bubble);
            if (!qLower.isEmpty() && item.optString("text", "").toLowerCase(Locale.ROOT).contains(qLower)) {
                searchMatchViews.add(bubble);
            }
        }
        refreshFeedback();
        if (!qLower.isEmpty() && !searchMatchViews.isEmpty()) {
            if (searchIndex < 0) {
                searchIndex = searchMatchViews.size() - 1;
                scrollToSearchMatch();
            } else {
                searchIndex = Math.min(searchIndex, searchMatchViews.size() - 1);
            }
        } else if (wasNearBottom) {
            scrollToBottom(true);
        }
        updateSearchCounter();
    }

    void toggleSearchBar() {
        setDrawer(false);
        boolean show = searchBar.getVisibility() != View.VISIBLE;
        searchBar.setVisibility(show ? View.VISIBLE : View.GONE);
        chatSearchButton.setSelected(show);
        chatSearchButton.setBackground(interactiveBg(show ? cTint() : cSurface(), cStroke(), 1, 19));
        if (show) {
            searchInput.requestFocus();
        } else {
            searchInput.setText("");
            searchQuery = "";
            searchIndex = -1;
            lastRenderKey = "";
            render();
        }
    }
    void updateSearchCounter() {
        if (highlightedCard != null) highlightedCard.setForeground(null);
        highlightedCard = null;
        if (searchIndex >= 0 && searchIndex < searchMatchViews.size()) {
            highlightedCard = (View) searchMatchViews.get(searchIndex).getTag();
            highlightedCard.setForeground(roundedBg(Color.TRANSPARENT, cAmber(), 2, 18));
        }
        if (searchCountView == null) return;
        if (searchQuery.isEmpty()) { searchCountView.setText(""); return; }
        int total = searchMatchViews.size();
        if (total == 0) searchCountView.setText("0");
        else searchCountView.setText((Math.max(0, searchIndex) + 1) + "/" + total);
    }
    void stepSearchMatch(int delta) {
        if (searchMatchViews.isEmpty()) return;
        int total = searchMatchViews.size();
        searchIndex = ((searchIndex < 0 ? total - 1 : searchIndex) + delta + total) % total;
        updateSearchCounter();
        scrollToSearchMatch();
    }
    void scrollToSearchMatch() {
        if (searchIndex < 0 || searchIndex >= searchMatchViews.size()) return;
        View target = searchMatchViews.get(searchIndex);
        scroll.post(() -> {
            if (!closed && !searchQuery.isEmpty() && target.getParent() == chatList) {
                scroll.smoothScrollTo(0, Math.max(0, target.getTop() - dp(16)));
            }
        });
    }

    void openReadingShelf(long focusId) {
        if (!peer.pref.contains("token")) {
            Toast.makeText(this, "请先在「连接」中扫码配对", Toast.LENGTH_SHORT).show();
            return;
        }
        AlertDialog loading = dialogBuilder()
                .setMessage("正在打开阅读记录…").setNegativeButton("取消", null).show();
        executor.execute(() -> {
            try {
                JSONObject result = focusId > 0 ? peer.fetchReadingById(focusId) : peer.fetchReadings(50);
                JSONArray items = result.getJSONArray("items");
                runOnUiThread(() -> {
                    if (closed || isFinishing() || !loading.isShowing()) return;
                    loading.dismiss();
                    if (focusId <= 0) {
                        showReadingShelf(items);
                        return;
                    }
                    JSONObject item = items.optJSONObject(0);
                    if (item != null) showReadingDetail(item);
                    else Toast.makeText(this, "这篇文章暂时找不到", Toast.LENGTH_SHORT).show();
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    if (closed || isFinishing() || !loading.isShowing()) return;
                    loading.dismiss();
                    dialogBuilder().setMessage("暂时无法读取阅读记录，请稍后再试。")
                            .setPositiveButton("关闭", null).show();
                });
            }
        });
    }

    private void showReadingShelf(JSONArray items) {
        LinearLayout content = readingColumn(16, 12);
        AlertDialog dialog = dialogBuilder().setTitle("一起阅读")
                .setView(readingScroll(content)).setNegativeButton("关闭", null).create();
        for (int i = 0; i < items.length(); i++) {
            JSONObject item = items.optJSONObject(i);
            if (item == null) continue;
            LinearLayout row = readingColumn(12, 10);
            row.setBackground(interactiveBg(cSurface(), cStroke(), 1, 12));
            addReadingText(row, readingTitle(item), 16, cInk(), true, false, 0);
            String when = formatReadingTime(item);
            if (!when.isEmpty()) addReadingText(row, when, 12, cMuted(), false, false, 3);
            String preview = item.optString("mutsumi_note", "").trim();
            if (preview.isEmpty()) preview = item.optString("query", "").trim();
            if (!preview.isEmpty()) {
                TextView snippet = addReadingText(row, preview, 13.5f, cInkSoft(), false, false, 5);
                snippet.setMaxLines(2);
                snippet.setEllipsize(TextUtils.TruncateAt.END);
            }
            row.setFocusable(true);
            row.setOnClickListener(v -> {
                dialog.dismiss();
                showReadingDetail(item);
            });
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, -2);
            if (content.getChildCount() > 0) lp.topMargin = dp(8);
            content.addView(row, lp);
        }
        if (content.getChildCount() == 0) {
            addReadingText(content, "书架上还没有阅读记录。", 14, cMuted(), false, false, 0);
        }
        dialog.show();
    }

    void showReadingDetail(JSONObject item) {
        String title = readingTitle(item);
        String when = formatReadingTime(item);
        String note = item.optString("mutsumi_note", "").trim();
        String feeling = item.optString("mutsumi_feeling", "").trim();
        String url = item.optString("url", "").trim();
        String original = item.optString("original_text", "").trim();
        android.net.Uri link = null;
        if (url.startsWith("https://") || url.startsWith("http://")) {
            android.net.Uri uri = android.net.Uri.parse(url);
            if (!TextUtils.isEmpty(uri.getHost())) link = uri;
        }
        final android.net.Uri articleLink = link;

        LinearLayout content = readingColumn(18, 16);
        addReadingText(content, title, 20, cInk(), true, false, 0);
        if (!when.isEmpty()) addReadingText(content, when, 12.5f, cMuted(), false, false, 4);

        LinearLayout notes = addReadingCard(content, "若叶睦的读书笔记", cSoft());
        addReadingText(notes, note.isEmpty() ? "旧记录暂未生成读书笔记" : note,
                14.5f, note.isEmpty() ? cMuted() : cInk(), false, !note.isEmpty(), 6);
        if (!feeling.isEmpty()) addReadingText(notes, feeling, 14, cInkSoft(), false, true, 8);

        LinearLayout address = addReadingCard(content, "原文地址", cSurface());
        TextView urlView = addReadingText(address, url.isEmpty() ? "暂无原文地址" : url,
                13.5f, articleLink == null ? cMuted() : cAccent(), false, false, 6);
        if (articleLink != null) {
            urlView.setPaintFlags(urlView.getPaintFlags() | android.graphics.Paint.UNDERLINE_TEXT_FLAG);
            urlView.setFocusable(true);
            urlView.setOnClickListener(v -> openReadingLink(articleLink));
        }

        LinearLayout source = addReadingCard(content, "原文内容", cSurface());
        addReadingText(source, original.isEmpty() ? "暂无原文内容" : original,
                14.5f, original.isEmpty() ? cMuted() : cInk(), false, !original.isEmpty(), 6);

        AlertDialog.Builder dialog = dialogBuilder().setView(readingScroll(content))
                .setNegativeButton("关闭", null)
                .setPositiveButton("聊聊这篇", (d, button) -> {
                    try {
                        if (momentsVisible) setMomentsVisible(false);
                        stageQuote(Peer.obj("kind", "reading", "id", item.optString("id", ""),
                                "author", "若叶睦 · 一起阅读", "title", clipQuote(title, 140),
                                "snippet", clipQuote(note.isEmpty() ? original : note, 240)), true);
                    } catch (JSONException ignored) {}
                });
        if (articleLink != null) dialog.setNeutralButton("打开原网页", (d, button) -> openReadingLink(articleLink));
        dialog.show();
    }

    private String readingTitle(JSONObject item) {
        String title = item.optString("title", "").trim();
        if (title.isEmpty()) title = item.optString("query", "").trim();
        return title.isEmpty() ? "无标题文章" : title;
    }

    private String formatReadingTime(JSONObject item) {
        long epoch = item.optLong("at", 0);
        if (epoch > 0) return formatDayKey(epoch) + " "
                + lifeFormat("HH:mm").format(new Date(epoch * 1000L));
        String time = item.optString("at", "").trim();
        if (time.isEmpty()) return "";
        DateTimeFormatter format = DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm", Locale.CHINA);
        try {
            return OffsetDateTime.parse(time).atZoneSameInstant(lifeZone().toZoneId()).format(format);
        } catch (DateTimeParseException ignored) {
            try { return LocalDateTime.parse(time).format(format); }
            catch (DateTimeParseException invalid) { return time; }
        }
    }

    private LinearLayout readingColumn(int horizontalDp, int verticalDp) {
        LinearLayout column = new LinearLayout(this);
        column.setOrientation(LinearLayout.VERTICAL);
        column.setPadding(dp(horizontalDp), dp(verticalDp), dp(horizontalDp), dp(verticalDp));
        return column;
    }

    private ScrollView readingScroll(LinearLayout content) {
        ScrollView paper = new ScrollView(this);
        paper.setBackgroundColor(cPaper());
        paper.addView(content, new FrameLayout.LayoutParams(-1, -2));
        return paper;
    }

    private LinearLayout addReadingCard(LinearLayout content, String heading, int fill) {
        LinearLayout card = readingColumn(12, 10);
        card.setBackground(roundedBg(fill, cStroke(), 1, 12));
        addReadingText(card, heading, 14, cAccent(), true, false, 0);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, -2);
        lp.topMargin = dp(12);
        content.addView(card, lp);
        return card;
    }

    private TextView addReadingText(LinearLayout column, String value, float size, int color,
                                    boolean bold, boolean selectable, int topDp) {
        TextView text = new TextView(this);
        text.setText(value);
        text.setTextSize(TypedValue.COMPLEX_UNIT_SP, size);
        text.setTextColor(color);
        text.setLineSpacing(dp(3), 1.0f);
        if (bold) text.setTypeface(null, Typeface.BOLD);
        if (selectable) text.setTextIsSelectable(true);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, -2);
        lp.topMargin = dp(topDp);
        column.addView(text, lp);
        return text;
    }

    private void openReadingLink(android.net.Uri link) {
        try { startActivity(new Intent(Intent.ACTION_VIEW, link).addCategory(Intent.CATEGORY_BROWSABLE)); }
        catch (android.content.ActivityNotFoundException e) {
            Toast.makeText(this, "找不到可以打开网页的应用", Toast.LENGTH_SHORT).show();
        }
    }
    void searchCloudHistory() {
        String q = searchInput.getText().toString().trim();
        if (q.isEmpty()) { notice("请输入关键词再搜索全库"); return; }
        if (!peer.pref.contains("token")) { notice("请先连接服务器"); return; }
        notice("正在搜索云端全部历史记录…");
        executor.execute(() -> {
            try {
                JSONObject res = peer.searchCloudMessages(q, 60);
                JSONArray arr = res.optJSONArray("items");
                int total = res.optInt("total", arr != null ? arr.length() : 0);
                StringBuilder out = new StringBuilder();
                if (arr != null) {
                    for (int i = 0; i < arr.length(); i++) {
                        JSONObject row = arr.getJSONObject(i);
                        String when = formatBubbleTime(row.optLong("at", 0));
                        if (when.isEmpty()) when = row.optString("iso", "").replace("T", " ");
                        String who = "user".equals(row.optString("role")) ? "你" : "睦";
                        out.append("[").append(when).append("] ").append(who).append("：\n")
                                .append(row.optString("content", "")).append("\n\n");
                    }
                }
                showText("云端搜索「" + q + "」（共 " + total + " 条）",
                        out.length() > 0 ? out.toString() : "云端历史记录里没有找到包含「" + q + "」的内容");
            } catch (Exception e) {
                notice("全库搜索失败 · " + e.getMessage());
            }
        });
    }

    void evalStage(String js, android.webkit.ValueCallback<String> cb) {
        runOnUiThread(() -> {
            if (closed || avatar == null || !stageReady) { if (cb != null) cb.onReceiveValue("null"); return; }
            avatar.evaluateJavascript(js, cb);
        });
    }
    void dispatchReplyReaction(JSONObject item) {
        if (!peer.pref.getBoolean("live2dAutoReact", true)) return;
        try {
            JSONObject pkt = new JSONObject();
            pkt.put("kind", "chat");
            JSONObject r = item.optJSONObject("reaction");
            JSONObject c = item.optJSONObject("cue");
            String emotion = r != null ? r.optString("emotion", "") : "";
            if (emotion.isEmpty() && c != null) emotion = c.optString("emotion", "");
            if (emotion.isEmpty()) emotion = "calm";
            String gesture = r != null ? r.optString("gesture", "") : "";
            String action = c != null ? c.optString("action", "") : "";
            if (action.isEmpty()) action = splitActionSpeech(item.optString("text", ""), "")[0];
            pkt.put("emotion", emotion);
            pkt.put("gesture", gesture);
            pkt.put("action", action);
            if (avatar != null && stageReady) {
                evalStage("window.applyReaction&&window.applyReaction(" + pkt.toString() + ");", null);
            } else {
                pendingReaction = pkt;
            }
        } catch (Exception ignored) {}
    }
    void syncStageMoodAndSettings() {
        boolean autoReact = peer.pref.getBoolean("live2dAutoReact", true);
        float zoom = peer.pref.getFloat("live2dZoom", 1.0f);
        evalStage("window.setAutoReact&&window.setAutoReact(" + autoReact + ");"
                + "window.setStageTransform&&window.setStageTransform({scale:" + zoom + "});", null);
        if (pendingReaction != null) {
            JSONObject pkt = pendingReaction;
            pendingReaction = null;
            evalStage("window.applyReaction&&window.applyReaction(" + pkt.toString() + ");", null);
        }
        executor.execute(() -> {
            try {
                JSONObject life = peer.json("/life", null);
                JSONObject cur = life.optJSONObject("current");
                String emo = cur != null ? cur.optString("mood_emotion", "") : "";
                if (!emo.isEmpty()) {
                    evalStage("window.setBaseMood&&window.setBaseMood(" + JSONObject.quote(emo) + ");", null);
                }
            } catch (Exception ignored) {}
        });
    }
    void refreshStageFromCloud(boolean force) {
        if (stageBusy || !peer.pref.contains("token")) return;
        stageBusy = true;
        executor.execute(() -> {
            try {
                JSONObject meta = peer.stageMeta();
                if (!meta.optBoolean("available", false)) {
                    if (force) notice("云端尚未生成主世界 Live2D 模型包");
                    return;
                }
                String remoteSha = meta.optString("sha256", "");
                String localSha = peer.pref.getString("stageSha", "");
                File direct = new File(peer.home, "stage/companion-stage.html");
                if (force || !direct.isFile() || (!remoteSha.isEmpty() && !remoteSha.equalsIgnoreCase(localSha))) {
                    if (force) notice("正在从服务器更新 Live2D 模型…");
                    peer.downloadStage(remoteSha);
                    runOnUiThread(() -> {
                        if (closed) return;
                        removeAvatar();
                        renderAvatar();
                        if (force) notice("Live2D 模型已同步到最新");
                    });
                } else if (force) {
                    notice("当前 Live2D 模型已是最新");
                }
            } catch (Exception e) {
                if (force) notice("刷新模型失败 · " + e.getMessage());
            } finally { stageBusy = false; }
        });
    }
    void openLive2dMenu() {
        boolean visible = peer.pref.getBoolean("live2dVisible", true);
        boolean autoReact = peer.pref.getBoolean("live2dAutoReact", true);
        int heightIdx = peer.pref.getInt("live2dHeightIdx", 1);
        float zoom = peer.pref.getFloat("live2dZoom", 1.0f);
        String[] hLabels = {"紧凑", "标准", "放大"};
        String[] items = new String[]{
                visible ? "主世界 Live2D 显示 · 开" : "主世界 Live2D 显示 · 关",
                autoReact ? "自动跟随对话表情与动作 · 开" : "自动跟随对话表情与动作 · 关",
                "画幅高度：" + hLabels[Math.max(0, Math.min(2, heightIdx))] + "（点击切换）",
                "模型缩放：" + String.format(Locale.ROOT, "%.2fx", zoom) + "（点击切换）",
                "切换表情（手动触发）",
                "播放动作（手动触发）",
                "重置默认姿态与表情",
                "从服务器刷新模型包",
                "去控制台切换服装与桌宠设置"
        };
        dialogBuilder().setTitle("Live2D 模型管理").setItems(items, (d, which) -> {
            if (which == 0) {
                peer.pref.edit().putBoolean("live2dVisible", !visible).apply();
                removeAvatar(); renderAvatar();
            } else if (which == 1) {
                boolean next = !autoReact;
                peer.pref.edit().putBoolean("live2dAutoReact", next).apply();
                evalStage("window.setAutoReact&&window.setAutoReact(" + next + ");", null);
                notice(next ? "已开启对话动作与表情同步" : "已暂停自动表情动作");
            } else if (which == 2) {
                int next = (heightIdx + 1) % 3;
                peer.pref.edit().putInt("live2dHeightIdx", next).apply();
                removeAvatar(); renderAvatar();
            } else if (which == 3) {
                float[] scales = {0.85f, 1.0f, 1.15f, 1.35f};
                int cur = 0;
                for (int i = 0; i < scales.length; i++) if (Math.abs(scales[i] - zoom) < 0.05f) cur = i;
                float next = scales[(cur + 1) % scales.length];
                peer.pref.edit().putFloat("live2dZoom", next).apply();
                evalStage("window.setStageTransform&&window.setStageTransform({scale:" + next + "});", null);
                notice("模型缩放已切到 " + String.format(Locale.ROOT, "%.2fx", next));
            } else if (which == 4 || which == 5) {
                if (!"together".equals(scene)) switchScene("together");
                pickStageAsset(which == 4);
            } else if (which == 6) {
                evalStage("window.resetPose&&window.resetPose();", null);
                notice("已重置姿态与表情");
            } else if (which == 7) {
                refreshStageFromCloud(true);
            } else if (which == 8) {
                openConsole("desktop");
            }
        }).show();
    }
    void pickStageAsset(boolean isExpression) {
        if (avatar == null || !stageReady) {
            notice("请先在主世界载入模型（或点击刷新模型包）");
            return;
        }
        evalStage("JSON.stringify(window.getStageCatalog?window.getStageCatalog():{})", raw -> {
            try {
                String decoded = raw != null && raw.startsWith("\"") ? new JSONTokener(raw).nextValue().toString() : raw;
                JSONObject cat = new JSONObject(decoded == null || decoded.equals("null") ? "{}" : decoded);
                JSONArray arr = cat.optJSONArray(isExpression ? "expressions" : "motions");
                if (arr == null || arr.length() == 0) { notice("当前模型没有可用列表"); return; }
                String[] names = new String[arr.length() + (isExpression ? 1 : 0)];
                int offset = 0;
                if (isExpression) { names[0] = "默认表情（重置）"; offset = 1; }
                for (int i = 0; i < arr.length(); i++) names[i + offset] = arr.getString(i);
                dialogBuilder().setTitle(isExpression ? "选择表情" : "播放动作")
                        .setItems(names, (d, idx) -> {
                            if (isExpression) {
                                String target = idx == 0 ? "" : names[idx];
                                evalStage("window.setManualExpression&&window.setManualExpression(" + JSONObject.quote(target) + ");", null);
                            } else {
                                evalStage("window.playManualMotion&&window.playManualMotion(" + JSONObject.quote(names[idx]) + ");", null);
                            }
                        }).show();
            } catch (Exception e) { notice("读取模型动作列表失败"); }
        });
    }

    void removeAvatar() {
        avatarFile = "";
        stageReady = false;
        if (avatarCard != null) { frame.removeView(avatarCard); avatarCard = null; }
        if (avatar != null) { avatar.stopLoading(); avatar.destroy(); avatar = null; }
    }

    void renderAvatar() {
        if (momentsVisible) return;
        boolean visible = peer.pref.getBoolean("live2dVisible", true);
        if (!"together".equals(sendScene()) || !visible) { if (avatar != null) removeAvatar(); return; }
        File file = peer.stageFile();
        if (!file.isFile()) {
            if (avatar != null) removeAvatar();
            refreshStageFromCloud(false);
            return;
        }
        if (file.getPath().equals(avatarFile)) {
            refreshStageFromCloud(false);
            return;
        }
        removeAvatar();
        avatarFile = file.getPath();
        stageReady = false;
        FrameLayout card = new FrameLayout(this);
        GradientDrawable backdrop = new GradientDrawable(GradientDrawable.Orientation.TOP_BOTTOM,
                new int[]{cSoft(), cTint()});
        backdrop.setStroke(dp(1), cStroke());
        backdrop.setCornerRadius(dp(18));
        card.setBackground(backdrop);
        card.setClipToOutline(true);
        card.setOutlineProvider(new ViewOutlineProvider() {
            @Override public void getOutline(View view, Outline outline) {
                outline.setRoundRect(0, 0, view.getWidth(), view.getHeight(), dp(18));
            }
        });
        android.webkit.WebView stage = new android.webkit.WebView(this);
        avatar = stage;
        avatarCard = card;
        stage.setBackgroundColor(Color.TRANSPARENT);
        stage.setContentDescription("主世界角色");
        stage.getSettings().setJavaScriptEnabled(true);
        stage.getSettings().setAllowFileAccess(false);
        stage.getSettings().setAllowContentAccess(false);
        stage.getSettings().setBlockNetworkLoads(true);
        stage.setWebViewClient(new android.webkit.WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(android.webkit.WebView w, android.webkit.WebResourceRequest r) { return true; }
            @Override public void onPageFinished(android.webkit.WebView w, String url) {
                w.postDelayed(() -> {
                    if (closed || avatar != w) return;
                    stageReady = true;
                    syncStageMoodAndSettings();
                }, 450);
            }
            @Override public android.webkit.WebResourceResponse shouldInterceptRequest(android.webkit.WebView w, android.webkit.WebResourceRequest r) {
                if (r.getUrl().toString().equals("https://scene.invalid/stage")) {
                    try { return new android.webkit.WebResourceResponse("text/html", "UTF-8", new FileInputStream(file)); }
                    catch (IOException err) { notice("模型文件需要重新同步"); }
                }
                if ("blob".equals(r.getUrl().getScheme()) || "data".equals(r.getUrl().getScheme())) return null;
                return new android.webkit.WebResourceResponse("text/plain", "UTF-8", new ByteArrayInputStream(new byte[0]));
            }
        });
        card.addView(stage, new FrameLayout.LayoutParams(-1, -1));
        int hIdx = peer.pref.getInt("live2dHeightIdx", 1);
        int screenH = getResources().getDisplayMetrics().heightPixels;
        int height = hIdx == 0 ? Math.min(dp(150), screenH / 5)
                : hIdx == 2 ? Math.min(dp(290), screenH * 2 / 5)
                : Math.min(dp(210), screenH / 4);
        LinearLayout.LayoutParams stageLp = new LinearLayout.LayoutParams(-1, height);
        stageLp.setMargins(dp(12), dp(10), dp(12), 0);
        frame.addView(card, frame.indexOfChild(scroll), stageLp);
        stage.loadUrl("https://scene.invalid/stage");
        refreshStageFromCloud(false);
    }

    private final class InlinePicture extends FrameLayout {
        final String key;
        final int maxWidth;
        final boolean square, moment;
        final ImageView image;
        final TextView placeholder;

        InlinePicture(String key, int maxWidth, boolean groupPhoto) {
            this(key, maxWidth, groupPhoto, false, false);
        }

        InlinePicture(String key, int maxWidth, boolean groupPhoto, boolean moment, boolean square) {
            super(CompanionActivity.this);
            this.key = key;
            this.maxWidth = maxWidth;
            this.square = square;
            this.moment = moment;
            setBackground(roundedBg(cSoft(), cStroke(), 1, 11));
            setForeground(interactiveBg(0, cStroke(), 1, 11));
            setClipToOutline(true);
            setLayoutParams(bubbleContentParams(8));
            applySize(pictureSizes.get(key));

            placeholder = new TextView(CompanionActivity.this);
            placeholder.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
            placeholder.setTextColor(cMuted());
            placeholder.setGravity(Gravity.CENTER);
            placeholder.setPadding(dp(4), 0, dp(4), 0);
            addView(placeholder, new FrameLayout.LayoutParams(-1, -1));
            showPlaceholder(pictureRetryTimes.get(key) != null);

            image = new ImageView(CompanionActivity.this);
            image.setAdjustViewBounds(true);
            image.setMaxWidth(maxWidth);
            image.setMaxHeight(dp(340));
            image.setScaleType(square ? ImageView.ScaleType.CENTER_CROP : ImageView.ScaleType.FIT_CENTER);
            addView(image, new FrameLayout.LayoutParams(-1, -1));
            setContentDescription(groupPhoto ? "查看合照" : "查看图片");
            setOnClickListener(v -> {
                if (image.getDrawable() != null) {
                    viewPicture(key, moment);
                } else if (pictureRetryTimes.remove(key) != null) {
                    showPlaceholder(false);
                    picturesNeedRefresh = true;
                    (moment ? momentsScroll : scroll).invalidate();
                }
            });
        }

        @Override protected void onMeasure(int widthSpec, int heightSpec) {
            if (square && MeasureSpec.getMode(widthSpec) == MeasureSpec.EXACTLY) {
                heightSpec = MeasureSpec.makeMeasureSpec(MeasureSpec.getSize(widthSpec), MeasureSpec.EXACTLY);
            }
            super.onMeasure(widthSpec, heightSpec);
        }

        void applySize(Size size) {
            if (square) return;
            int width = Math.min(maxWidth, Math.min(dp(340), (int) (getResources().getDisplayMetrics().widthPixels * .53f)));
            int height = width * 3 / 4;
            if (moment && size != null) {
                float scale = Math.min(1f, Math.min((float) maxWidth / size.getWidth(), (float) dp(340) / size.getHeight()));
                width = Math.max(1, Math.round(size.getWidth() * scale));
                height = Math.max(1, Math.round(size.getHeight() * scale));
            }
            LinearLayout.LayoutParams lp = (LinearLayout.LayoutParams) getLayoutParams();
            if (lp.width != width || lp.height != height) {
                lp.width = width;
                lp.height = height;
                setLayoutParams(lp);
            }
        }

        void showPlaceholder(boolean failed) {
            placeholder.setText(failed ? "图片未加载 · 点击重试" : "加载图片…");
            placeholder.setVisibility(View.VISIBLE);
        }

        void showBitmap(Bitmap bitmap) {
            if (image.getDrawable() != null) return;
            applySize(pictureSizes.get(key));
            placeholder.setVisibility(View.INVISIBLE);
            image.setImageBitmap(bitmap);
            image.setAlpha(0f);
            image.animate().alpha(1f).setDuration(140).start();
        }

        void releaseBitmap() {
            if (image.getDrawable() == null) return;
            image.animate().cancel();
            image.setImageDrawable(null);
            showPlaceholder(false);
        }
    }

    private void refreshInlinePictures() {
        ScrollView viewport = momentsVisible ? momentsScroll : scroll;
        ViewGroup content = (ViewGroup) viewport.getChildAt(0);
        if (closed || viewport.getHeight() == 0) return;
        Rect bounds = new Rect();
        int top = viewport.getScrollY();
        int bottom = top + viewport.getHeight();
        int overscan = dp(120);
        long now = SystemClock.uptimeMillis();
        String nextKey = null;
        boolean nextVisible = false;
        for (InlinePicture picture : momentsVisible ? momentPictures : inlinePictures) {
            picture.getDrawingRect(bounds);
            content.offsetDescendantRectToMyCoords(picture, bounds);
            if (bounds.bottom <= top - overscan || bounds.top >= bottom + overscan) {
                picture.releaseBitmap();
                continue;
            }
            if (picture.image.getDrawable() != null) continue;
            Bitmap bitmap = pictureThumbnails.get(picture.key);
            if (bitmap != null) {
                picture.showBitmap(bitmap);
                continue;
            }
            Long retryAt = pictureRetryTimes.get(picture.key);
            if (retryAt != null && retryAt > now) {
                picture.showPlaceholder(true);
                continue;
            }
            boolean visible = bounds.bottom > top && bounds.top < bottom;
            if (nextKey == null || visible && !nextVisible) {
                nextKey = picture.key;
                nextVisible = visible;
            }
        }
        if (!pictureLoading && nextKey != null) loadInlinePicture(nextKey);
    }

    private void loadInlinePicture(String key) {
        pictureLoading = true;
        pictureExecutor.execute(() -> {
            Bitmap decoded = null;
            try { decoded = decodePicture(peer.pictureForDisplay(key), 900); }
            catch (Exception ignored) { /* Keep a retry action in the bubble. */ }
            Bitmap bitmap = decoded;
            runOnUiThread(() -> {
                if (closed) return;
                pictureLoading = false;
                if (bitmap == null) {
                    pictureRetryTimes.put(key, SystemClock.uptimeMillis() + 30000);
                } else {
                    pictureRetryTimes.remove(key);
                    pictureSizes.put(key, new Size(bitmap.getWidth(), bitmap.getHeight()));
                    pictureThumbnails.put(key, bitmap);
                }
                picturesNeedRefresh = true;
                (momentsVisible ? momentsScroll : scroll).invalidate();
            });
        });
    }

    static Bitmap decodePicture(File file, int maxDimension) throws IOException {
        BitmapFactory.Options options = new BitmapFactory.Options();
        options.inJustDecodeBounds = true;
        BitmapFactory.decodeFile(file.getPath(), options);
        if (options.outWidth <= 0 || options.outHeight <= 0) throw new IOException("图片解码失败");
        int longest = Math.max(options.outWidth, options.outHeight);
        options.inJustDecodeBounds = false;
        options.inSampleSize = 1;
        while ((longest + (long) options.inSampleSize - 1) / options.inSampleSize > maxDimension) {
            options.inSampleSize *= 2;
        }
        Bitmap bitmap = BitmapFactory.decodeFile(file.getPath(), options);
        if (bitmap == null) throw new IOException("图片解码失败");
        return bitmap;
    }

    void viewPicture(String key) {
        viewPicture(key, false);
    }

    private void viewPicture(String key, boolean moment) {
        startActivity(new Intent(this, PhotoActivity.class).putExtra(PhotoActivity.VIEW_PICTURE, key)
                .putExtra("moment", moment).putExtra("paired_usb", peer.usbSession));
    }

    void stopVoice() {
        if (voicePlayer != null) {
            voicePlayer.release();
            voicePlayer = null;
        }
        if (playingVoiceButton != null) {
            playingVoiceButton.setText("▶  播放语音");
            playingVoiceButton = null;
        }
    }

    void playVoice(JSONObject body) { playVoice(body, null); }

    private void playVoice(JSONObject body, Button button) {
        executor.execute(()->{try{
            String key=body.getString("voice");
            if(!key.matches("[a-f0-9]{64}")||body.optDouble("expires")<=System.currentTimeMillis()/1000d)throw new IOException("原件已到期");
            File local=new File(snapshotFile().getParentFile(),"media/shared-originals/"+key);
            byte[] audio=local.isFile()?java.nio.file.Files.readAllBytes(local.toPath()):peer.request("/voice/"+key,null);
            if(!key.equals(Peer.hex(java.security.MessageDigest.getInstance("SHA-256").digest(audio))))throw new IOException("语音校验失败");
            runOnUiThread(()->{if(closed||!hasWindowFocus())return;stopVoice();
                playingVoiceButton = button;
                if (button != null) button.setText("■  停止播放");
                android.media.MediaPlayer player=new android.media.MediaPlayer();voicePlayer=player;
                try{
                    player.setDataSource(new android.media.MediaDataSource(){
                        public int readAt(long pos,byte[] dst,int offset,int size){if(pos<0||pos>=audio.length)return -1;int n=Math.min(size,audio.length-(int)pos);System.arraycopy(audio,(int)pos,dst,offset,n);return n;}
                        public long getSize(){return audio.length;}public void close(){}
                    });
                    player.setOnPreparedListener(p->{if(voicePlayer==p)p.start();});
                    player.setOnCompletionListener(p->{if(voicePlayer==p)stopVoice();});
                    player.setOnErrorListener((p,w,e)->{if(voicePlayer==p)stopVoice();notice("语音解码失败");return true;});
                    player.prepareAsync();
                }catch(Exception err){stopVoice();notice("语音播放失败");}
            });
        }catch(Exception e){notice("读取语音失败 · "+e.getMessage());}});
    }
    void connectService(){
        connectService(false);
    }
    void connectService(boolean opened){
        if(started&&!closed&&peer.pref.contains("token")){
            Intent link=new Intent(this,LinkSessionService.class).putExtra("paired_usb",peer.usbSession);
            if(opened)link.putExtra("open_scene",sendScene());
            startForegroundService(link);
        }
    }
    void tick(){
        if(!started||closed||!peer.pref.contains("token"))return;
        notice(LinkSessionService.state);
        runOnUiThread(this::render);
    }
    void connectMenu(){
        dialogBuilder().setTitle("连接与维护").setItems(new String[]{"扫描二维码","粘贴配对或重连链接","检查服务器更新","打开云端控制台","手机接力模型设置","立即同步",peer.usbSession?"切回无线网络":"已配对设备 · USB 调试连接","同步与存储",peer.pref.getBoolean("lockLink",true)?"锁屏保持实时连接 · 开":"锁屏保持实时连接 · 关","系统后台设置"},(d,i)->{
            if(i==0){
                if(checkSelfPermission(Manifest.permission.CAMERA)==PackageManager.PERMISSION_GRANTED)scan();
                else requestPermissions(new String[]{Manifest.permission.CAMERA},7);
            }else if(i==1){
                LinearLayout wrap=new LinearLayout(this);wrap.setOrientation(LinearLayout.VERTICAL);wrap.setPadding(dp(20),dp(12),dp(20),dp(4));
                EditText field=new EditText(this);field.setHint("粘贴 mutsumi:// 配对链接");field.setBackground(roundedBg(cPaper(),cStroke(),1,12));field.setPadding(dp(12),dp(10),dp(12),dp(10));
                wrap.addView(field,new LinearLayout.LayoutParams(-1,-2));
                dialogBuilder().setTitle("配对链接").setView(wrap).setPositiveButton("连接",(x,y)->pair(field.getText().toString())).setNegativeButton("取消",null).show();
            }else if(i==2){
                checkServerUpdate(true);
            }else if(i==3){
                openConsole("dashboard");
            }else if(i==4){
                dialogBuilder().setTitle("手机接力模型")
                    .setItems(new String[]{"对话", "记忆向量", "图片理解"}, (x, idx) -> settings(new String[]{"chat", "embedding", "vision"}[idx])).show();
            }else if(i==9){
                Intent settings=new Intent(android.provider.Settings.ACTION_APPLICATION_DETAILS_SETTINGS,android.net.Uri.fromParts("package",getPackageName(),null));
                startActivity(settings);
            }else if(i==8){
                boolean enabled=!peer.pref.getBoolean("lockLink",true);peer.pref.edit().putBoolean("lockLink",enabled).apply();
                notice(enabled?"连接电脑时保持锁屏心跳":"允许设备深睡，打开时补齐消息");
            }else if(i==7){
                long missing=peer.pref.getLong("missingBytes",-1);
                String info=missing<0?"云端模式无需全量同步":"上次核对清单时需传输 "+((missing+1048575)/1048576)+" MiB";
                showText("同步与存储",info+"\n当前可用 "+(peer.home.getUsableSpace()/1048576)+" MiB\n当前版本 build "+currentVersionCode()+"\n已确认的交接编号 "+peer.pref.getLong("epoch",0));
            }else {if(i==6)peer.usbSession=!peer.usbSession;peer.pref.edit().putBoolean("refreshOnConnect",true).commit();connectService();executor.execute(this::tick);}
        }).show();
    }
    void scan(){startActivityForResult(new Intent(this,ScanActivity.class),11);}
    File snapshotFile(){return new File(peer.home,"replica/"+peer.pref.getString("version","")+"/mutsumi.db");}
    void showText(String title, String content) {
        runOnUiThread(() -> {
            if (closed) return;
            TextView body = new TextView(this);
            body.setPadding(dp(20), dp(14), dp(20), dp(16));
            body.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
            body.setLineSpacing(0, 1.42f);
            body.setTextColor(cInk());
            body.setTextIsSelectable(true);
            body.setText(content);
            ScrollView sc = new ScrollView(this);
            sc.addView(body);
            dialogBuilder().setTitle(title).setView(sc).setPositiveButton("关闭", null).show();
        });
    }
    void schedule() {
        executor.execute(() -> {
            JSONObject view = null;
            if (peer.pref.contains("token")) {
                try {
                    view = peer.json("/life", null);
                    if (view.has("current")) peer.pref.edit().putString("lifeView", view.toString()).apply();
                } catch (Exception ignored) {}
            }
            boolean offline = view == null || !view.has("current");
            try {
                if (offline) {
                    view = new JSONObject(peer.pref.getString("lifeView", "{}"));
                    if (snapshotFile().isFile()) {
                        try (MobileMemory memory = new MobileMemory(snapshotFile().getParentFile())) {
                            JSONObject plan = memory.todayPlan();
                            view = Peer.obj("current", memory.life(), "phases", plan.optJSONArray("phases"),
                                    "day_theme", plan.optString("day_theme", ""));
                        }
                    }
                }
                JSONObject display = view;
                runOnUiThread(() -> showSchedule(display, offline));
            } catch (Exception e) {
                notice("读取日程失败 · " + e.getMessage());
            }
        });
    }

    private static String availabilityLabel(String value) {
        switch (value) {
            case "sleeping": return "熟睡";
            case "busy": return "专注中";
            case "break": return "休息";
            case "free": return "空闲";
            default: return "可用状态未知";
        }
    }

    private void scheduleLine(LinearLayout parent, String text, boolean heading) {
        TextView label = new TextView(this);
        label.setText(text);
        label.setTextSize(TypedValue.COMPLEX_UNIT_SP, heading ? 15 : 13);
        label.setTextColor(heading ? cInk() : cMuted());
        if (heading) label.setTypeface(null, android.graphics.Typeface.BOLD);
        label.setPadding(0, dp(3), 0, dp(3));
        parent.addView(label);
    }

    private void showSchedule(JSONObject view, boolean offline) {
        if (closed || !foregroundVisible) return;
        LinearLayout body = new LinearLayout(this);
        body.setOrientation(LinearLayout.VERTICAL);
        body.setPadding(dp(20), dp(12), dp(20), dp(16));

        LinearLayout shortcuts = momentRow(body, 0);
        addShortcut(shortcuts, "手机闹钟", () -> dayClock.show(true));
        if (!offline) {
            addShortcut(shortcuts, "事务与提醒", () -> openConsole("desk?tab=tasks"));
            LinearLayout more = momentRow(body, 4);
            addShortcut(more, "共同相册", () -> openConsole("desk?tab=album"));
            addShortcut(more, "兴趣与进展", () -> openConsole("life?section=interests"));
            addShortcut(more, "物品与环境", () -> openConsole("desk?tab=objects"));
            LinearLayout checks = momentRow(body, 4);
            addShortcut(checks, "认识与记忆", () -> openConsole("cognition"));
            addShortcut(checks, "相处印象", () -> openConsole("state"));
            addShortcut(checks, "对话与用量", () -> openConsole("conversation"));
            LinearLayout companion = momentRow(body, 4);
            addShortcut(companion, "一起看与玩", () -> openConsole("watch"));
            addShortcut(companion, "记忆核验", () -> openConsole("packets"));
            addShortcut(companion, "自主记录", () -> openConsole("proactive"));
            companion.setPadding(0, 0, 0, dp(12));
        } else {
            scheduleLine(body, "离线显示上次同步内容，连接后可查看云端印象、兴趣与用量。", false);
        }

        JSONObject current = view.optJSONObject("current");
        String minute = "";
        if (current != null) {
            LinearLayout nowCard = new LinearLayout(this);
            nowCard.setOrientation(LinearLayout.VERTICAL);
            nowCard.setPadding(dp(14), dp(10), dp(14), dp(10));
            nowCard.setBackground(roundedBg(cTint(), cStroke(), 1, 16));
            body.addView(nowCard);
            String presence = current.optString("presence", current.optString("scene"));
            String scope = "together".equals(presence) ? "同处" : "remote".equals(presence) ? "隔屏" : "场景待确认";
            scheduleLine(nowCard, current.optString("activity", "活动未同步"), true);
            scheduleLine(nowCard, scope + " · " + current.optString("location", "地点未知")
                    + " · " + availabilityLabel(current.optString("availability")), false);
            String binding = current.optString("co_location");
            if (!binding.isEmpty()) scheduleLine(nowCard, "同处绑定 · " + binding, false);
            JSONObject pace = current.optJSONObject("pace");
            if (pace != null) {
                String energy = pace.optString("energy");
                int elapsed = pace.optInt("elapsed", -1), left = pace.optInt("left", -1);
                if (elapsed >= 0 && left >= 0 && elapsed + left > 0) {
                    android.widget.ProgressBar bar = new android.widget.ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
                    bar.setMax(elapsed + left);
                    bar.setProgress(elapsed);
                    bar.setProgressTintList(android.content.res.ColorStateList.valueOf(cAccent()));
                    nowCard.addView(bar, new LinearLayout.LayoutParams(-1, dp(10)));
                    scheduleLine(nowCard, (energy.isEmpty() ? "" : energy + " · ") + "已过 " + elapsed
                            + " 分钟 · 还剩 " + left + " 分钟", false);
                } else if (!energy.isEmpty()) scheduleLine(nowCard, energy, false);
            }
            String asOf = current.optString("as_of");
            if (asOf.length() >= 16) {
                minute = asOf.substring(11, 16);
                scheduleLine(nowCard, (offline ? "离线日程 · " : "状态记录于 ") + asOf.substring(0, 16).replace('T', ' '), false);
            }
        }
        if (!offline) {
            LinearLayout links = momentRow(body, 8);
            addShortcut(links, "生活节奏", () -> openConsole("desk?tab=today"));
            addShortcut(links, "近况与关心", () -> openConsole("proactive"));
        }
        String dayTheme = view.optString("day_theme", "");
        if (!dayTheme.isEmpty()) {
            scheduleLine(body, "当日基调", true);
            scheduleLine(body, dayTheme, false);
        }

        JSONObject cooldowns = view.optJSONObject("cooldowns");
        if (cooldowns != null) {
            scheduleLine(body, "软冷却剩余 · 阅读 " + cooldowns.optString("reading_minutes", "—")
                    + " 分钟 · 动态 " + cooldowns.optString("moments_minutes", "—") + " 分钟", false);
        }

        java.util.ArrayList<View> past = new java.util.ArrayList<>();
        Button historyToggle = makePillButton("全天", null, 0, cSoft(), cStroke(), cInkSoft(), 40, v -> {
            boolean expand = past.get(0).getVisibility() == View.GONE;
            for (View item : past) item.setVisibility(expand ? View.VISIBLE : View.GONE);
            ((Button) v).setText(expand ? "收起已结束的时段" : "展开已结束的 " + past.size() + " 段");
        });
        historyToggle.setVisibility(View.GONE);
        body.addView(historyToggle);
        int visiblePhases = 0;
        JSONArray phases = view.optJSONArray("timeline");
        if (phases == null) phases = view.optJSONArray("phases");
        if (phases == null || phases.length() == 0) scheduleLine(body, "等待同步日程", false);
        else for (int i = 0; i < phases.length(); i++) {
            JSONObject phase = phases.optJSONObject(i);
            if (phase == null) continue;
            String start = phase.optString("start"), end = phase.optString("end");
            String stage = phase.optString("stage");
            if (stage.isEmpty() && !minute.isEmpty()) {
                stage = minute.compareTo(start) < 0 ? "future" : minute.compareTo(end) < 0 ? "current" : "frozen";
            }
            String stageLabel = "current".equals(stage) ? "进行中" : "frozen".equals(stage) ? "已结束"
                    : "future".equals(stage) ? "稍后" : "状态未知";
            LinearLayout card = new LinearLayout(this);
            card.setOrientation(LinearLayout.VERTICAL);
            card.setPadding(dp(12), dp(7), dp(12), dp(7));
            card.setBackground(roundedBg("current".equals(stage) ? cTint() : cSoft(), cStroke(), 1, 12));
            LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(-1, -2);
            params.topMargin = dp(7);
            body.addView(card, params);
            if ("frozen".equals(stage)) past.add(card);
            else visiblePhases++;
            scheduleLine(card, start + "–" + end + "  " + phase.optString("activity", phase.optString("event")), true);
            JSONObject place = phase.optJSONObject("location");
            scheduleLine(card, stageLabel + " · " + (place == null ? phase.optString("location", "地点未知") : place.optString("name"))
                    + " · " + availabilityLabel(phase.optString("availability"))
                    + (phase.optBoolean("photo_worthy") ? " · 适合留影" : ""), false);
            String detail = phase.optString("detail", phase.optString("director_detail", phase.optString("experience")));
            if (!detail.isEmpty()) scheduleLine(card, detail, false);
            String hook = phase.optString("micro_hook");
            if (!hook.isEmpty()) scheduleLine(card, "还惦记着 · " + hook, false);
        }
        if (!past.isEmpty() && visiblePhases > 0) {
            for (View item : past) item.setVisibility(View.GONE);
            historyToggle.setText("展开已结束的 " + past.size() + " 段");
            historyToggle.setVisibility(View.VISIBLE);
        }
        ScrollView scrollView = new ScrollView(this);
        scrollView.addView(body);
        dialogBuilder().setTitle(offline ? "今日生活 · 离线" : "今日生活").setView(scrollView)
                .setNeutralButton("生活控制台", (dialog, which) -> openConsole("life"))
                .setPositiveButton("关闭", null).show();
    }
    void baselineHistory(){
        if (peer.pref.getBoolean("cloudBrain", false)) { openConsole("conversation"); return; }
        executor.execute(()->{
            if(!snapshotFile().isFile()){notice("首次同步后可查看原会话记录");return;}
            StringBuilder text=new StringBuilder();
            try(SQLiteDatabase db=SQLiteDatabase.openDatabase(snapshotFile().getPath(),null,SQLiteDatabase.OPEN_READONLY);
                Cursor c=db.rawQuery("SELECT iso,role,content FROM (SELECT id,iso,role,content FROM messages WHERE role IN ('user','assistant') ORDER BY id DESC LIMIT 100) ORDER BY id",null)){
                while(c.moveToNext())text.append(c.getString(0)).append("  ").append(c.getString(1).equals("user")?"你":"睦").append("\n").append(c.getString(2)).append("\n\n");
                showText("最近同步的原会话",text.length()>0?text.toString():"这里还没有会话");
            }catch(Exception e){notice("原会话暂时无法读取");}
        });
    }
    @Override public void onRequestPermissionsResult(int code,String[] perms,int[] res){super.onRequestPermissionsResult(code,perms,res);if(code==7&&res.length>0&&res[0]==0)scan();}
    @Override public void onActivityResult(int code,int result,Intent data){
        super.onActivityResult(code,result,data);
        if(result!=RESULT_OK || data==null)return;
        if (code == PICK_MOMENT_IMAGES && momentComposer != null) {
            momentComposer.addImages(data);
            return;
        }
        if(code==PICK_STICKER && data.getData()!=null) {uploadSticker(data.getData());return;}
        if(code==11)pair(data.getStringExtra("pair"));
        if(code==12)stagePhoto(data.getStringExtra("picture"), data.getStringExtra("original"));
        if (code == 14 && data.getData() != null) {
            new MediaUpload(this, data.getData(), sendScene()).prepare();
            return;
        }
        if(code==13 && data.getData()!=null){
            android.net.Uri uri=data.getData();
            String selectedScene=sendScene();
            executor.execute(()->sendDocument(uri,selectedScene));
        }
        if ((code == PICK_USER_AVATAR || code == PICK_ASSISTANT_AVATAR) && data.getData() != null) {
            android.net.Uri uri = data.getData();
            String role = code == PICK_USER_AVATAR ? "user" : "assistant";
            avatarExecutor.execute(() -> openAvatarCrop(role, uri));
        }
    }
    void sendDocument(android.net.Uri uri,String selectedScene){
        try{
            String column=android.provider.OpenableColumns.DISPLAY_NAME;
            String name;
            try(Cursor row=getContentResolver().query(uri,new String[]{column},null,null,null)){
                if(row==null || !row.moveToFirst())throw new IOException("无法读取文件名");
                name=row.getString(0);
            }
            try(InputStream in=getContentResolver().openInputStream(uri);
                ByteArrayOutputStream out=new ByteArrayOutputStream()){
                if(in==null)throw new IOException("无法读取文档");
                byte[] buffer=new byte[32768];
                int size;
                while((size=in.read(buffer))!=-1){
                    if(out.size()+size>16*1024*1024)throw new IOException("文档超过 16 MiB");
                    out.write(buffer,0,size);
                }
                peer.json("/documents",Peer.obj("id",java.util.UUID.randomUUID().toString(),
                    "scene",selectedScene,"at",System.currentTimeMillis()/1000,"name",name,
                    "data",android.util.Base64.encodeToString(out.toByteArray(),android.util.Base64.NO_WRAP)));
                notice("电脑已接收文档");
                tick();
                runOnUiThread(() -> {
                    if ("all".equals(scene) || selectedScene.equals(scene)) scrollToBottom(true);
                });
            }
        }catch(Exception e){notice("发送文档需要连接电脑 · "+e.getMessage());}
    }
    void pair(String link){
        executor.execute(()->{try{peer.pair(link);peer.usbSession=false;runOnUiThread(()->connectService(true));notice(link.trim().startsWith("mutsumi://reconnect?")?"已核对电脑身份，正在同步":"请在电脑上点「允许」");}catch(Exception e){notice("连接失败 · "+e.getMessage());}});
    }
    void addDialogField(LinearLayout box, String labelText, EditText input) {
        TextView label = new TextView(this);
        label.setText(labelText);
        label.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12.5f);
        label.setTextColor(cMuted());
        LinearLayout.LayoutParams lbLp = new LinearLayout.LayoutParams(-1, -2);
        lbLp.setMargins(0, dp(10), 0, dp(4));
        box.addView(label, lbLp);
        input.setTextColor(cInk());
        input.setHintTextColor(cMuted());
        input.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14.5f);
        input.setPadding(dp(12), dp(10), dp(12), dp(10));
        input.setBackground(roundedBg(cPaper(), cStroke(), 1, 12));
        box.addView(input, new LinearLayout.LayoutParams(-1, -2));
    }

    void settings(String slot) {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(dp(20), dp(6), dp(20), dp(10));
        EditText api = new EditText(this), model = new EditText(this), key = new EditText(this);
        boolean chat = slot.equals("chat");
        String apiPref = chat ? "api" : slot + "-api", modelPref = chat ? "model" : slot + "-model", keyPref = chat ? "api-key" : slot + "-key";
        String synced = "";
        try { JSONObject p = MobileMemory.readJson(new File(snapshotFile().getParentFile(), "runtime.json")).optJSONObject("params"); if (p != null) synced = p.optString("llm_" + slot + "_model", ""); } catch (Exception ignored) {}
        api.setHint("https://...");
        api.setText(peer.pref.getString(apiPref, peer.pref.getString("api", "https://dashscope.aliyuncs.com/compatible-mode/v1")));
        model.setHint("留空跟随电脑模型");
        model.setText(peer.pref.getString(modelPref, synced));
        key.setHint(chat ? "手机接力 API Key" : "相同接口可沿用对话密钥");
        key.setInputType(129);
        addDialogField(box, "兼容 API 地址（HTTPS）", api);
        addDialogField(box, "模型名称", model);
        addDialogField(box, "API Key", key);
        dialogBuilder().setTitle(chat ? "应急对话" : slot.equals("vision") ? "图片理解" : "记忆向量").setView(box).setNegativeButton("取消", null).setPositiveButton("保存", (d, i) -> {
            String addr = api.getText().toString().trim();
            if (!addr.startsWith("https://")) { notice("模型接口需要 HTTPS 地址"); return; }
            try { if (key.length() > 0) peer.secret(keyPref, key.getText().toString().trim()); android.content.SharedPreferences.Editor edit = peer.pref.edit().putString(apiPref, addr); if (model.length() > 0) edit.putString(modelPref, model.getText().toString().trim()); else edit.remove(modelPref); edit.commit(); }
            catch (Exception e) { notice("设备安全存储不可用"); }
        }).show();
    }
    @Override public void onStart(){
        super.onStart();
        started = true;
        peer.pref.registerOnSharedPreferenceChangeListener(momentNoticeListener);
        connectService(true);
    }
    @Override public void onResume() {
        super.onResume();
        foregroundVisible = true;
        dayClock.show(false);
        nextFeedbackRefresh = 0;
        NotificationManager notifications = getSystemService(NotificationManager.class);
        notifications.cancel(2);
        syncMomentNotice();
        if (avatar != null) {
            avatar.onResume();
            avatar.evaluateJavascript("window.pauseActor?.(" + momentsVisible + ")", null);
        }
        render();
        scrollToBottom(false);
    }
    Button voiceInput;
    volatile boolean recordingVoice, discardVoice;
    AlertDialog voiceDialog;

    void voiceDraft() {
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, 78);
            notice("允许使用麦克风后，再点语音开始录制");
            return;
        }
        if (!voiceInput.isEnabled()) return;
        voiceInput.setEnabled(false);
        discardVoice = false;
        recordingVoice = true;
        voiceDialog = dialogBuilder().setTitle("正在录音 · 最长 60 秒")
            .setMessage("录音经配对服务转写，确认后再发送。识别方式见 Web 陪伴模式。全云转写开启时，专用 ASR 使用 Token Plan，Omni 按量计费。")
            .setPositiveButton("结束并转写", (d, i) -> recordingVoice = false)
            .setNegativeButton("取消", (d, i) -> cancelVoiceDraft())
            .setOnCancelListener(d -> cancelVoiceDraft()).show();
        new Thread(this::captureVoiceDraft, "voice-draft").start();
    }

    void cancelVoiceDraft() {
        discardVoice = true;
        recordingVoice = false;
        if (voiceDialog != null) voiceDialog.dismiss();
    }

    void captureVoiceDraft() {
        android.media.AudioRecord mic = null;
        try {
            int channel = android.media.AudioFormat.CHANNEL_IN_MONO;
            int format = android.media.AudioFormat.ENCODING_PCM_16BIT;
            int size = android.media.AudioRecord.getMinBufferSize(16000, channel, format);
            if (size <= 0) throw new java.io.IOException();
            mic = new android.media.AudioRecord(android.media.MediaRecorder.AudioSource.MIC,
                    16000, channel, format, Math.max(size, 16384));
            byte[] pcm = new byte[60 * 32000];
            int count = 0;
            try {
                if (!recordingVoice) return;
                mic.startRecording();
                while (recordingVoice && count < pcm.length) {
                    int n = mic.read(pcm, count, Math.min(3200, pcm.length - count));
                    if (n <= 0) throw new java.io.IOException();
                    count += n;
                }
            } finally {
                mic.release();
                recordingVoice = false;
            }
            if (discardVoice || closed) return;
            if (count < 3200) { notice("录音太短，请重试"); return; }
            runOnUiThread(() -> {
                if (voiceDialog != null) voiceDialog.dismiss();
                voiceInput.setText("转写中…");
            });
            if (discardVoice || closed) return;
            String raw = android.util.Base64.encodeToString(pcm, 0, count, android.util.Base64.NO_WRAP);
            byte[] payload = new JSONObject().put("pcm", raw).toString().getBytes("UTF-8");
            Peer.ConsoleResponse reply = peer.proxyConsole("POST", "/api/clients/voice-input", "application/json", payload);
            JSONObject result = new JSONObject(new String(reply.body, "UTF-8"));
            if (reply.status != 200) { notice(result.optString("detail", "转写失败，请重试")); return; }
            String text = result.getString("text");
            runOnUiThread(() -> {
                if (closed) return;
                if (draft.length() > 0) draft.append(" ");
                draft.append(text);
                notice(result.optString("source") + "已转写，请确认文字后发送");
            });
        } catch (Exception e) {
            if (!discardVoice) notice("未完成语音转写，请检查麦克风和配对连接");
        } finally {
            recordingVoice = false;
            runOnUiThread(() -> {
                if (voiceDialog != null) voiceDialog.dismiss();
                voiceDialog = null;
                if (!closed) { voiceInput.setEnabled(true); voiceInput.setText("语音"); }
            });
        }
    }

    @Override public void onPause(){
        if (recordingVoice) cancelVoiceDraft();
        foregroundVisible = false;
        if(avatar!=null){avatar.evaluateJavascript("window.pauseActor?.(true)",null);avatar.onPause();}
        super.onPause();
    }
    @Override public void onStop(){
        peer.pref.unregisterOnSharedPreferenceChangeListener(momentNoticeListener);
        stopVoice();
        started = false;
        super.onStop();
    }
    @Override protected void onSaveInstanceState(Bundle state) {
        super.onSaveInstanceState(state);
        state.putString("scene", scene);
        state.putBoolean("momentsVisible", momentsVisible);
        state.putString("draft", draft.getText().toString());
        state.putString("picture", stagedPicture);
        state.putString("original", stagedOriginal);
        if (activeQuote != null) state.putString("quote", activeQuote.toString());
    }
    @Override public void onDestroy() {
        closed = true;
        if (avatarCropDialog != null) avatarCropDialog.dismiss();
        scroll.removeCallbacks(bottomScroll);
        removeAvatar();
        pictureExecutor.shutdownNow();
        avatarExecutor.shutdownNow();
        momentsExecutor.shutdownNow();
        publishingQueue.shutdownNow();
        feedbackExecutor.shutdownNow();
        executor.shutdownNow();
        super.onDestroy();
    }
}
