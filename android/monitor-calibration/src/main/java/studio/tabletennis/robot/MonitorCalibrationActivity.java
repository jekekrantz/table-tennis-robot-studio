package studio.tabletennis.robot;

import android.app.Activity;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.os.Build;
import android.os.Bundle;
import android.text.SpannableString;
import android.text.Spanned;
import android.text.style.ForegroundColorSpan;
import android.text.style.StyleSpan;
import android.graphics.Typeface;
import android.util.Base64;
import android.view.Gravity;
import android.view.PixelCopy;
import android.view.WindowInsets;
import android.view.WindowManager;
import android.webkit.JavascriptInterface;
import android.webkit.WebView;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import java.io.ByteArrayOutputStream;
import org.json.JSONObject;

/** Camera-only companion for the local desktop calibration guide. */
public final class MonitorCalibrationActivity extends Activity {
    private WebView web;
    private NativeCameraManager camera;
    private NativeCameraPreview preview;
    private NativeCaptureMetadataManager metadata;
    private TextView heading;
    private TextView instructions;
    private FrameLayout appLayout;
    private ScrollView guide;
    private LinearLayout guidePanel;

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        appLayout = new FrameLayout(this);
        appLayout.setBackgroundColor(Color.rgb(15, 24, 35));
        web = new WebView(this);
        web.getSettings().setJavaScriptEnabled(true);
        web.getSettings().setAllowFileAccess(false);
        web.getSettings().setAllowContentAccess(false);
        WebView.setWebContentsDebuggingEnabled(true);
        appLayout.addView(web, new FrameLayout.LayoutParams(-1, -1));
        preview = new NativeCameraPreview(this, true);
        appLayout.addView(preview, new FrameLayout.LayoutParams(1, 1));
        guidePanel = new LinearLayout(this);
        guidePanel.setOrientation(LinearLayout.VERTICAL);
        guidePanel.setBackgroundColor(Color.rgb(22, 36, 51));
        guide = new ScrollView(this);
        guide.setFillViewport(true);
        LinearLayout copy = new LinearLayout(this);
        copy.setOrientation(LinearLayout.VERTICAL);
        int margin = Math.round(16 * getResources().getDisplayMetrics().density);
        copy.setPadding(margin, margin, margin, margin);
        copy.setGravity(Gravity.CENTER_VERTICAL);
        heading = text(21, Color.WHITE);
        instructions = text(15, Color.rgb(206, 224, 241));
        instructions.setPadding(0, margin / 2, 0, 0);
        copy.addView(heading);
        copy.addView(instructions);
        guide.addView(copy);
        guidePanel.addView(guide, new LinearLayout.LayoutParams(-1, 0, 1));
        TextView keys = text(14, Color.WHITE);
        keys.setBackgroundColor(Color.rgb(35, 55, 75));
        keys.setPadding(margin, margin / 2, margin, margin / 2);
        keys.setText("Computer keyboard\nEnter  Use this view\n→  Skip this view\nSpace  Pause / resume\nEsc  Finish and save");
        guidePanel.addView(keys, new LinearLayout.LayoutParams(-1, -2));
        appLayout.addView(guidePanel, new FrameLayout.LayoutParams(1, -1, Gravity.END));
        heading.setText("Monitor Camera Calibration");
        instructions.setText("Start the calibration guide on your computer.");
        appLayout.setOnApplyWindowInsetsListener((view, insets) -> {
            if (Build.VERSION.SDK_INT >= 30) {
                android.graphics.Insets safe = insets.getInsets(
                        WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
                view.setPadding(safe.left, safe.top, safe.right, safe.bottom);
            } else {
                view.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                        insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
            }
            appLayout.post(this::layoutGuide);
            return insets;
        });
        appLayout.addOnLayoutChangeListener((view, left, top, right, bottom, oldLeft, oldTop, oldRight, oldBottom) ->
                layoutGuide());
        setContentView(appLayout);
        appLayout.requestApplyInsets();
        camera = new NativeCameraManager(this, preview, web);
        metadata = new NativeCaptureMetadataManager(this);
        web.addJavascriptInterface(new Bridge(), "MonitorCamera");
        web.loadDataWithBaseURL(null, """
                <body style="background:#0f1823"><script>
                window.cameraPending = {};
                window.__nativeCameraEvent = raw => {
                    const event = JSON.parse(raw);
                    const done = cameraPending[event.requestId];
                    if (done) done(event);
                };
                window.cameraCommand = (id, method, ...args) => new Promise((resolve,reject) => {
                    const timer = setTimeout(() => {
                        delete cameraPending[id];
                        reject(new Error(method + " timed out"));
                    }, 18000);
                    cameraPending[id] = event => {
                        clearTimeout(timer);
                        delete cameraPending[id];
                        if (event.type === "error") reject(new Error(event.message || event.error));
                        else resolve(event);
                    };
                    MonitorCamera[method](id,...args);
                });
                </script>
                """, "text/html", "UTF-8", null);
    }

    private void layoutGuide() {
        int contentWidth = appLayout.getWidth() - appLayout.getPaddingLeft() - appLayout.getPaddingRight();
        int width = Math.max(1, Math.round(contentWidth * .38f));
        if (guidePanel.getLayoutParams().width != width) {
            guidePanel.setLayoutParams(new FrameLayout.LayoutParams(width, -1, Gravity.END));
        }
    }

    private TextView text(int size, int color) {
        TextView view = new TextView(this);
        view.setTextSize(size);
        view.setTextColor(color);
        return view;
    }

    private static CharSequence formatInstructions(String body) {
        SpannableString styled = new SpannableString(body);
        int start = 0;
        for (String line : body.split("\n", -1)) {
            int end = start + line.length();
            int color = 0;
            if (line.startsWith("Move tripod:")) {
                color = Color.rgb(255, 210, 84);
            } else if (line.startsWith("Turn ") || line.startsWith("Tilt ") || line.startsWith("Roll ")) {
                color = Color.rgb(115, 219, 255);
            }
            if (color != 0) {
                styled.setSpan(new ForegroundColorSpan(color), start, end, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
                styled.setSpan(new StyleSpan(Typeface.BOLD), start, end, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);
            }
            start = end + 1;
        }
        return styled;
    }

    private final class Bridge {
        @JavascriptInterface public String metadata() { return metadata.cameraMetadataJson(); }
        @JavascriptInterface public String state() { return camera.stateJson(); }
        @JavascriptInterface public String frames() { return camera.drainFrameMetadata(); }
        @JavascriptInterface public String configure(String config) { return camera.configureSweep(config); }
        @JavascriptInterface public boolean delete(String name) { return camera.deleteStoredMedia(name); }
        @JavascriptInterface public void status(String title, String body) {
            runOnUiThread(() -> {
                if (!title.contentEquals(heading.getText())) heading.setText(title);
                if (!body.contentEquals(instructions.getText())) {
                    instructions.setText(formatInstructions(body));
                    guide.scrollTo(0, 0);
                }
            });
        }

        @JavascriptInterface public void overlay(String image) { camera.setOverlay(image); }

        @JavascriptInterface public void open(String id, String cameraId) {
            camera.setViewport(0, 0, .62, 1);
            camera.start(id, cameraId, false);
        }
        @JavascriptInterface public void close(String id) { camera.stop(id); }
        @JavascriptInterface public void lock(String id, boolean enabled) { camera.setCalibrationProfile(id, enabled); }
        @JavascriptInterface public void photo(String id, String name, String options) {
            camera.captureCalibrationStill(id, name, options);
        }
        @JavascriptInterface public void record(String id, String name) { camera.startRecording(id, name); }
        @JavascriptInterface public void stop(String id) { camera.stopRecording(id); }

        @JavascriptInterface public void frame(String id) {
            runOnUiThread(() -> {
                android.graphics.Rect source = preview.surfaceView().getHolder().getSurfaceFrame();
                int height = source.width() > 0 ? Math.max(1, Math.round(640f * source.height() / source.width())) : 360;
                Bitmap bitmap = Bitmap.createBitmap(640, height, Bitmap.Config.ARGB_8888);
                try {
                    PixelCopy.request(preview.surfaceView(), bitmap, status -> {
                        try {
                            if (status != PixelCopy.SUCCESS) {
                                emitFrame(id, null);
                                return;
                            }
                            ByteArrayOutputStream bytes = new ByteArrayOutputStream();
                            bitmap.compress(Bitmap.CompressFormat.JPEG, 82, bytes);
                            emitFrame(id, Base64.encodeToString(bytes.toByteArray(), Base64.NO_WRAP));
                        } finally { bitmap.recycle(); }
                    }, web.getHandler());
                } catch (IllegalArgumentException error) {
                    bitmap.recycle();
                    emitFrame(id, null);
                }
            });
        }
    }

    private void emitFrame(String id, String data) {
        web.evaluateJavascript("cameraPending[" + JSONObject.quote(id) + "]?.({image:"
                + (data == null ? "null" : JSONObject.quote(data)) + "})", null);
    }

    @Override public void onRequestPermissionsResult(int code, String[] permissions, int[] results) {
        super.onRequestPermissionsResult(code, permissions, results);
        if (code == NativeCameraManager.PERMISSION_REQUEST) camera.onPermissionResult(results);
    }

    @Override protected void onPause() {
        if (camera != null) camera.onHostPause();
        super.onPause();
    }

    @Override protected void onDestroy() {
        camera.destroy();
        metadata.destroy();
        web.removeJavascriptInterface("MonitorCamera");
        web.destroy();
        super.onDestroy();
    }
}
