package app.mutsumi.community;

import android.Manifest;
import android.app.Activity;
import android.content.*;
import android.content.pm.PackageManager;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.provider.MediaStore;
import android.util.Base64;
import android.view.GestureDetector;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.ScaleGestureDetector;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.view.WindowInsets;
import android.view.WindowManager;
import android.webkit.*;
import android.widget.Button;
import android.widget.ImageView;
import android.widget.FrameLayout;
import android.widget.Toast;
import java.io.*;
import java.nio.file.Files;
import org.json.*;

public final class PhotoActivity extends Activity {
    static final String VIEW_PICTURE = "view_picture";
    private WebView page;
    private Peer peer;
    private Uri capture;
    private ValueCallback<Uri[]> chosen;
    private File save;
    @Override public void onCreate(Bundle state){
        super.onCreate(state);
        int bg=Color.rgb(250,249,243);
        Window w=getWindow();
        w.addFlags(WindowManager.LayoutParams.FLAG_DRAWS_SYSTEM_BAR_BACKGROUNDS);
        w.setStatusBarColor(bg);
        w.setNavigationBarColor(bg);
        w.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE);
        View decor=w.getDecorView();
        decor.setBackgroundColor(bg);
        int flags=decor.getSystemUiVisibility()|View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR;
        if(Build.VERSION.SDK_INT>=27)flags|=View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR;
        decor.setSystemUiVisibility(flags);
        peer=new Peer(this);
        String key = getIntent().getStringExtra(VIEW_PICTURE);
        if (key != null) {
            peer.usbSession = getIntent().getBooleanExtra("paired_usb", false);
            showPicture(key);
            return;
        }
        capture=Uri.parse("content://"+getPackageName()+".camera/capture.jpg");
        page=new WebView(this);
        page.setBackgroundColor(bg);
        page.getSettings().setJavaScriptEnabled(true);
        page.getSettings().setAllowFileAccess(false);
        page.getSettings().setAllowContentAccess(true);
        page.getSettings().setBlockNetworkLoads(true);
        page.setWebViewClient(new WebViewClient(){
            @Override public boolean shouldOverrideUrlLoading(WebView view,WebResourceRequest req){return true;}
        });
        page.setWebChromeClient(new WebChromeClient(){
            @Override public boolean onShowFileChooser(WebView view,ValueCallback<Uri[]> callback,FileChooserParams params){
                if(chosen!=null)chosen.onReceiveValue(null);
                chosen=callback;
                if(params.isCaptureEnabled()){
                    if(checkSelfPermission(Manifest.permission.CAMERA)!=PackageManager.PERMISSION_GRANTED)requestPermissions(new String[]{Manifest.permission.CAMERA},42);
                    else camera();
                }else{
                    Intent i=new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE).setType("image/*");
                    startActivityForResult(i,40);
                }
                return true;
            }
        });
        page.addJavascriptInterface(new Bridge(),"PhotoBridge");
        setContentView(page,new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT,ViewGroup.LayoutParams.MATCH_PARENT));
        View content=findViewById(android.R.id.content);
        if(content!=null)content.setBackgroundColor(bg);
        page.setOnApplyWindowInsetsListener((v,insets)->{
            int left,top,right,bottom;
            if(Build.VERSION.SDK_INT>=30){
                android.graphics.Insets bars=insets.getInsets(WindowInsets.Type.systemBars()|WindowInsets.Type.displayCutout()|WindowInsets.Type.ime());
                left=bars.left;top=bars.top;right=bars.right;bottom=bars.bottom;
            }else{
                left=insets.getSystemWindowInsetLeft();
                top=insets.getSystemWindowInsetTop();
                right=insets.getSystemWindowInsetRight();
                bottom=insets.getSystemWindowInsetBottom();
            }
            ViewGroup.MarginLayoutParams lp=(ViewGroup.MarginLayoutParams)v.getLayoutParams();
            if(lp.leftMargin!=left||lp.topMargin!=top||lp.rightMargin!=right||lp.bottomMargin!=bottom){
                lp.setMargins(left,top,right,bottom);
                v.setLayoutParams(lp);
            }
            return insets;
        });
        page.requestApplyInsets();
        page.loadUrl("file:///android_asset/picture-editor.html");
    }
    private void showPicture(String key) {
        FrameLayout content = new FrameLayout(this);
        content.setBackgroundColor(Color.rgb(23, 33, 27));
        ImageView image = new ImageView(this);
        image.setScaleType(ImageView.ScaleType.FIT_CENTER);
        image.setContentDescription(getIntent().getBooleanExtra("moment", false) ? "动态原图" : "聊天图片");
        content.addView(image, new FrameLayout.LayoutParams(-1, -1));
        Button close = new Button(this);
        close.setText("关闭");
        close.setTextColor(Color.rgb(33, 52, 43));
        close.setBackgroundTintList(android.content.res.ColorStateList.valueOf(Color.rgb(255, 254, 250)));
        close.setOnClickListener(v -> finish());
        int margin = Math.round(12 * getResources().getDisplayMetrics().density);
        FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(-2, -2, Gravity.TOP | Gravity.END);
        lp.setMargins(0, margin, margin, 0);
        content.addView(close, lp);
        content.setOnApplyWindowInsetsListener((view, bars) -> {
            view.setPadding(bars.getSystemWindowInsetLeft(), bars.getSystemWindowInsetTop(),
                    bars.getSystemWindowInsetRight(), bars.getSystemWindowInsetBottom());
            return bars;
        });
        ScaleGestureDetector pinch = new ScaleGestureDetector(this, new ScaleGestureDetector.SimpleOnScaleGestureListener() {
            @Override public boolean onScale(ScaleGestureDetector gesture) {
                scalePhoto(image, image.getScaleX() * gesture.getScaleFactor());
                return true;
            }
        });
        GestureDetector drag = new GestureDetector(this, new GestureDetector.SimpleOnGestureListener() {
            @Override public boolean onDown(MotionEvent event) { return true; }
            @Override public boolean onDoubleTap(MotionEvent event) {
                scalePhoto(image, image.getScaleX() > 1f ? 1f : 2.5f);
                return true;
            }
            @Override public boolean onScroll(MotionEvent first, MotionEvent last, float dx, float dy) {
                if (!pinch.isInProgress() && last.getPointerCount() == 1) {
                    movePhoto(image, image.getTranslationX() - dx, image.getTranslationY() - dy);
                }
                return true;
            }
        });
        content.setOnTouchListener((view, event) -> {
            pinch.onTouchEvent(event);
            drag.onTouchEvent(event);
            return true;
        });
        setContentView(content);
        new Thread(() -> {
            try {
                Bitmap bitmap = CompanionActivity.decodePicture(peer.pictureForDisplay(key), 2400);
                runOnUiThread(() -> {
                    if (!isFinishing() && !isDestroyed()) image.setImageBitmap(bitmap);
                });
            } catch (Exception e) {
                runOnUiThread(() -> {
                    if (isFinishing() || isDestroyed()) return;
                    Toast.makeText(this, "读取照片失败，请稍后重试", Toast.LENGTH_SHORT).show();
                    finish();
                });
            }
        }, "photo-viewer").start();
    }

    private void scalePhoto(ImageView image, float factor) {
        float scale = Math.max(1f, Math.min(4f, factor));
        image.setScaleX(scale);
        image.setScaleY(scale);
        movePhoto(image, image.getTranslationX(), image.getTranslationY());
    }

    private void movePhoto(ImageView image, float x, float y) {
        float excess = (image.getScaleX() - 1f) / 2f;
        float horizontal = image.getWidth() * excess, vertical = image.getHeight() * excess;
        image.setTranslationX(Math.max(-horizontal, Math.min(horizontal, x)));
        image.setTranslationY(Math.max(-vertical, Math.min(vertical, y)));
    }

    void camera(){
        try{
            try(FileOutputStream fresh=new FileOutputStream(new File(getCacheDir(),"capture.jpg"))){}
            Intent i=new Intent(MediaStore.ACTION_IMAGE_CAPTURE).putExtra(MediaStore.EXTRA_OUTPUT,capture);
            i.setClipData(ClipData.newRawUri("photo",capture));
            i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION|Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
            startActivityForResult(i,41);
        }catch(Exception e){finishChoice(null);fail("未能打开相机");}
    }
    @Override public void onRequestPermissionsResult(int code,String[] perms,int[] res){
        super.onRequestPermissionsResult(code,perms,res);
        if(code==42){if(res.length>0&&res[0]==0)camera();else finishChoice(null);}
    }
    void finishChoice(Uri uri){if(chosen!=null){chosen.onReceiveValue(uri!=null?new Uri[]{uri}:null);chosen=null;}}
    @Override protected void onActivityResult(int code,int result,Intent i){
        super.onActivityResult(code,result,i);
        if(code==40)finishChoice(result==RESULT_OK&&i!=null?i.getData():null);
        if(code==41){revokeUriPermission(capture,Intent.FLAG_GRANT_READ_URI_PERMISSION|Intent.FLAG_GRANT_WRITE_URI_PERMISSION);finishChoice(result==RESULT_OK?capture:null);}
        if(code==43&&result==RESULT_OK&&i!=null&&i.getData()!=null&&save!=null){
            try(OutputStream out=getContentResolver().openOutputStream(i.getData())){Files.copy(save.toPath(),out);Toast.makeText(this,"成片已保存",Toast.LENGTH_SHORT).show();}
            catch(Exception e){fail("保存成片失败");}
        }
    }
    private void fail(String message){runOnUiThread(()->page.evaluateJavascript("window.photoFailure("+JSONObject.quote(message)+")",null));}
    private final class Bridge {
        @JavascriptInterface public String presets(){
            try(InputStream stream=getAssets().open("masks.json")){
                return new String(Peer.read(stream,16384),java.nio.charset.StandardCharsets.UTF_8);
            }catch(IOException e){return "[]";}
        }
        @JavascriptInterface public String presetImage(String number){
            if(number==null||!number.matches("[0-9]{2}"))return "";
            try(InputStream stream=getAssets().open("masks/"+number+".png")){
                return "data:image/png;base64,"+Base64.encodeToString(Peer.read(stream,8*1024*1024),Base64.NO_WRAP);
            }catch(IOException e){return "";}
        }
        @JavascriptInterface public void cancel(){runOnUiThread(()->finish());}
        @JavascriptInterface public void send(String payload){
            try{
                JSONObject value=new JSONObject(payload);
                String photo=peer.keepPicture(value.getString("photo"));
                Intent attachment = new Intent().putExtra("picture", photo);
                if (!value.optString("original").isEmpty()) {
                    attachment.putExtra("original", peer.keepPicture(value.getString("original")));
                }
                runOnUiThread(()->{setResult(RESULT_OK, attachment);finish();});
            }catch(Exception e){fail("照片暂时无法保存 · "+e.getMessage());}
        }
        @JavascriptInterface public void save(String data){
            try{
                save=new File(getCacheDir(),"composite.jpg");Files.write(save.toPath(),Base64.decode(data,Base64.DEFAULT));
                runOnUiThread(()->startActivityForResult(new Intent(Intent.ACTION_CREATE_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE).setType("image/jpeg").putExtra(Intent.EXTRA_TITLE,"合照.jpg"),43));
            }catch(Exception e){fail("生成成片失败");}
        }
    }
    @Override protected void onDestroy() {
        if (page != null) {
            finishChoice(null);
            page.removeJavascriptInterface("PhotoBridge");
            page.destroy();
        }
        peer.cancelRequests();
        peer.db.close();
        super.onDestroy();
    }
}
