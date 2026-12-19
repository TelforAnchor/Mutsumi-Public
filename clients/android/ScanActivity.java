package app.mutsumi.community;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Color;
import android.graphics.drawable.GradientDrawable;
import android.hardware.Camera;
import android.os.Bundle;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.SurfaceHolder;
import android.view.SurfaceView;
import android.view.View;
import android.view.Window;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;
import com.google.zxing.BinaryBitmap;
import com.google.zxing.PlanarYUVLuminanceSource;
import com.google.zxing.common.HybridBinarizer;
import com.google.zxing.qrcode.QRCodeReader;

@SuppressWarnings("deprecation")
public final class ScanActivity extends Activity implements SurfaceHolder.Callback {
    private Camera camera;
    private int dp(int n) { return (int) (getResources().getDisplayMetrics().density * n + .5f); }
    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        Window w = getWindow();
        w.addFlags(WindowManager.LayoutParams.FLAG_DRAWS_SYSTEM_BAR_BACKGROUNDS);
        w.setStatusBarColor(Color.rgb(20, 32, 26));
        w.setNavigationBarColor(Color.rgb(20, 32, 26));

        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.rgb(18, 28, 23));

        SurfaceView preview = new SurfaceView(this);
        preview.getHolder().addCallback(this);
        root.addView(preview, new FrameLayout.LayoutParams(-1, -1));

        LinearLayout overlay = new LinearLayout(this);
        overlay.setOrientation(LinearLayout.VERTICAL);
        overlay.setGravity(Gravity.CENTER_HORIZONTAL);
        overlay.setOnApplyWindowInsetsListener((v, insets) -> {
            v.setPadding(dp(18), insets.getSystemWindowInsetTop() + dp(14), dp(18), insets.getSystemWindowInsetBottom() + dp(24));
            return insets;
        });

        LinearLayout topBar = new LinearLayout(this);
        topBar.setGravity(Gravity.CENTER_VERTICAL);
        Button back = new Button(this);
        back.setAllCaps(false);
        back.setText("返回");
        back.setTextColor(Color.WHITE);
        back.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        GradientDrawable backBg = new GradientDrawable();
        backBg.setColor(Color.argb(150, 24, 42, 33));
        backBg.setStroke(dp(1), Color.argb(120, 180, 210, 186));
        backBg.setCornerRadius(dp(18));
        back.setBackground(backBg);
        back.setStateListAnimator(null);
        back.setPadding(dp(14), dp(6), dp(14), dp(6));
        back.setOnClickListener(v -> finish());
        topBar.addView(back, new LinearLayout.LayoutParams(-2, dp(38)));

        TextView heading = new TextView(this);
        heading.setText("扫描电脑配对二维码");
        heading.setTextColor(Color.rgb(245, 247, 240));
        heading.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
        heading.setPadding(dp(12), 0, 0, 0);
        topBar.addView(heading);
        overlay.addView(topBar, new LinearLayout.LayoutParams(-1, -2));

        View topSpacer = new View(this);
        overlay.addView(topSpacer, new LinearLayout.LayoutParams(-1, 0, 1));

        View frameBox = new View(this);
        GradientDrawable boxBg = new GradientDrawable();
        boxBg.setColor(Color.TRANSPARENT);
        boxBg.setStroke(dp(3), Color.rgb(168, 209, 174));
        boxBg.setCornerRadius(dp(22));
        frameBox.setBackground(boxBg);
        int side = Math.min(dp(248), (int) (getResources().getDisplayMetrics().widthPixels * 0.68f));
        overlay.addView(frameBox, new LinearLayout.LayoutParams(side, side));

        View botSpacer = new View(this);
        overlay.addView(botSpacer, new LinearLayout.LayoutParams(-1, 0, 1));

        TextView hint = new TextView(this);
        hint.setText("将电脑伴侣窗口「连接与渠道」中的二维码对准框内");
        hint.setTextColor(Color.rgb(236, 242, 234));
        hint.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13.5f);
        hint.setGravity(Gravity.CENTER);
        GradientDrawable hintBg = new GradientDrawable();
        hintBg.setColor(Color.argb(170, 24, 42, 33));
        hintBg.setCornerRadius(dp(16));
        hint.setBackground(hintBg);
        hint.setPadding(dp(16), dp(10), dp(16), dp(10));
        overlay.addView(hint, new LinearLayout.LayoutParams(-2, -2));

        root.addView(overlay, new FrameLayout.LayoutParams(-1, -1));
        setContentView(root);
    }
    @Override public void surfaceCreated(SurfaceHolder holder) {
        try {
            camera=Camera.open();
            camera.setPreviewDisplay(holder);
            Camera.Parameters p=camera.getParameters();
            if(p.getSupportedFocusModes().contains(Camera.Parameters.FOCUS_MODE_CONTINUOUS_PICTURE)){
                p.setFocusMode(Camera.Parameters.FOCUS_MODE_CONTINUOUS_PICTURE);
                camera.setParameters(p);
            }
            camera.setDisplayOrientation(90);
            camera.setPreviewCallback((bytes,cam)->{
                Camera.Size size=cam.getParameters().getPreviewSize();
                try {
                    PlanarYUVLuminanceSource src=new PlanarYUVLuminanceSource(bytes,size.width,size.height,0,0,size.width,size.height,false);
                    String code=new QRCodeReader().decode(new BinaryBitmap(new HybridBinarizer(src))).getText();
                    if(code.startsWith("mutsumi://pair?")||code.startsWith("mutsumi://reconnect?")){
                        cam.setPreviewCallback(null);
                        setResult(RESULT_OK,new Intent().putExtra("pair",code));
                        finish();
                    }
                } catch(com.google.zxing.ReaderException ignored){ }
            });
            camera.startPreview();
        } catch(Exception e){
            Toast.makeText(this,"相机暂不可用，可以粘贴电脑配对链接",Toast.LENGTH_LONG).show();
            finish();
        }
    }
    @Override public void surfaceChanged(SurfaceHolder h,int f,int w,int z){}
    @Override public void surfaceDestroyed(SurfaceHolder h){if(camera!=null){camera.setPreviewCallback(null);camera.release();camera=null;}}
}
