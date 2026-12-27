package com.dowflow.android;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.provider.Settings;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.webkit.JavascriptInterface;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;

import com.chaquo.python.Python;

import org.json.JSONObject;

import java.io.File;
import java.io.IOException;
import java.net.HttpURLConnection;
import java.net.URL;

/**
 * DowFlow on Android: a WebView over the DowFlow server embedded in the app.
 *
 * Python (Flask + yt-dlp), FFmpeg and QuickJS are packed inside the APK.
 * Opening the app starts the server on 127.0.0.1:8765 and shows its pages:
 * there is nothing else to install.
 */
public class MainActivity extends Activity {
    private static final String SERVER_URL = "http://127.0.0.1:8765/";
    private static final int SERVER_PORT = 8765;
    private static final String OFFLINE_PAGE = "file:///android_asset/offline.html";
    private static final int STORAGE_REQUEST = 1;

    private FrameLayout root;
    private WebView webView;
    private View customView;
    private WebChromeClient.CustomViewCallback customViewCallback;
    private volatile boolean serverStarted = false;
    private volatile String lastError = null;
    private volatile boolean publicDownload = false;
    private boolean showingOffline = true;
    private String offlineTitle = "Starting DowFlow…";
    private String offlineMessage = "The local server is starting. This takes a few seconds.";

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        Window window = getWindow();
        window.setStatusBarColor(Color.parseColor("#090b0f"));
        window.setNavigationBarColor(Color.parseColor("#090b0f"));

        root = new FrameLayout(this);
        root.setBackgroundColor(Color.parseColor("#090b0f"));
        webView = new WebView(this);
        root.addView(webView, new FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        setContentView(root);

        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setDatabaseEnabled(true);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setLoadWithOverviewMode(true);
        settings.setUseWideViewPort(true);
        settings.setUserAgentString(settings.getUserAgentString() + " DowFlowAndroid/17");

        webView.addJavascriptInterface(new Bridge(), "DowFlowAndroid");
        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onShowCustomView(View view, CustomViewCallback callback) {
                if (customView != null) {
                    callback.onCustomViewHidden();
                    return;
                }
                customView = view;
                customViewCallback = callback;
                root.addView(view, new FrameLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
                webView.setVisibility(View.GONE);
                getWindow().getDecorView().setSystemUiVisibility(
                    View.SYSTEM_UI_FLAG_FULLSCREEN
                        | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                        | View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY);
            }

            @Override
            public void onHideCustomView() {
                exitFullscreen();
            }
        });
        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                String host = uri.getHost();
                if (host == null || host.equals("127.0.0.1") || host.equals("localhost")) {
                    return false;
                }
                openExternalUri(uri);
                return true;
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                if (url != null && url.startsWith(OFFLINE_PAGE)) {
                    pushOfflineMessage();
                }
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame() && !request.getUrl().toString().startsWith("file:///android_asset/")) {
                    showOffline("DowFlow could not start", "The local server did not answer. Tap Retry.");
                    waitForServer();
                }
            }
        });
        webView.setDownloadListener((url, userAgent, contentDisposition, mimetype, contentLength) ->
            openExternalUri(Uri.parse(url)));

        askStorageAccessOnce();
        loadHome();
    }

    /** Ask once for the shared Download folder; the app works without it. */
    private void askStorageAccessOnce() {
        if (hasStorageAccess()) {
            return;
        }
        SharedPreferences prefs = getSharedPreferences("dowflow", MODE_PRIVATE);
        if (prefs.getBoolean("storage_asked", false)) {
            return;
        }
        if (Build.VERSION.SDK_INT == Build.VERSION_CODES.Q) {
            // Android 10 has no "All files access" screen: use the app folder.
            return;
        }
        prefs.edit().putBoolean("storage_asked", true).apply();
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                Intent intent = new Intent(
                    Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION,
                    Uri.parse("package:" + getPackageName()));
                startActivity(intent);
            } else {
                requestPermissions(
                    new String[] {Manifest.permission.WRITE_EXTERNAL_STORAGE}, STORAGE_REQUEST);
            }
        } catch (Exception ignored) {
            // The app falls back to its own Download folder.
        }
    }

    private boolean hasStorageAccess() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            return Environment.isExternalStorageManager();
        }
        if (Build.VERSION.SDK_INT == Build.VERSION_CODES.Q) {
            // Scoped storage on Android 10: keep downloads in the app folder.
            return false;
        }
        return checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE)
            == PackageManager.PERMISSION_GRANTED;
    }

    private File downloadRoot() {
        if (hasStorageAccess()) {
            File publicDownload =
                Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS);
            if (publicDownload != null
                && (publicDownload.isDirectory() || publicDownload.mkdirs())
                && publicDownload.canWrite()) {
                return publicDownload.getAbsoluteFile();
            }
        }
        File fallback = getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS);
        if (fallback == null) {
            fallback = new File(getFilesDir(), "Download");
        }
        fallback.mkdirs();
        return fallback;
    }

    private void loadHome() {
        showingOffline = true;
        offlineTitle = "Starting DowFlow…";
        offlineMessage = "The local server is starting. This takes a few seconds.";
        webView.loadUrl(OFFLINE_PAGE);
        startServer();
        waitForServer();
    }

    /** Start the embedded Python server once per app process. */
    private synchronized void startServer() {
        if (serverStarted) {
            return;
        }
        serverStarted = true;
        lastError = null;
        File dataDir = new File(getFilesDir(), "dowflow");
        dataDir.mkdirs();
        File downloadRoot = downloadRoot();
        publicDownload = hasStorageAccess();
        final String nativeDir = getApplicationInfo().nativeLibraryDir;
        final String dataPath = dataDir.getAbsolutePath();
        final String downloadPath = downloadRoot.getAbsolutePath();
        new Thread(() -> {
            String result;
            try {
                Python python = Python.getInstance();
                result = python.getModule("android_entry").callAttr(
                    "start",
                    SERVER_PORT,
                    dataPath,
                    downloadPath,
                    nativeDir + "/libffmpeg.so",
                    nativeDir + "/libffprobe.so",
                    nativeDir + "/libquickjs.so"
                ).toString();
            } catch (Throwable error) {
                result = String.valueOf(error);
            }
            if (!"ok".equals(result) && !"running".equals(result)) {
                lastError = result;
                serverStarted = false;
            }
        }, "dowflow-python-start").start();
    }

    private void waitForServer() {
        new Thread(() -> {
            final long deadline = System.currentTimeMillis() + 90000L;
            while (System.currentTimeMillis() < deadline) {
                if (isReachable(SERVER_URL)) {
                    runOnUiThread(() -> {
                        showingOffline = false;
                        webView.setVisibility(View.VISIBLE);
                        webView.loadUrl(SERVER_URL);
                    });
                    return;
                }
                if (lastError != null && !serverStarted) {
                    final String message = lastError;
                    runOnUiThread(() -> showOffline("DowFlow could not start", message));
                    return;
                }
                try {
                    Thread.sleep(300L);
                } catch (InterruptedException ignored) {
                    return;
                }
            }
            runOnUiThread(() ->
                showOffline("DowFlow could not start", "The server did not start in time. Tap Retry."));
        }, "dowflow-server-probe").start();
    }

    private boolean isReachable(String candidate) {
        HttpURLConnection connection = null;
        try {
            URL url = new URL(candidate + "api/status");
            connection = (HttpURLConnection) url.openConnection();
            connection.setConnectTimeout(900);
            connection.setReadTimeout(900);
            int code = connection.getResponseCode();
            return code >= 200 && code < 500;
        } catch (IOException error) {
            return false;
        } finally {
            if (connection != null) {
                connection.disconnect();
            }
        }
    }

    private void showOffline(String title, String message) {
        offlineTitle = title;
        offlineMessage = message;
        if (showingOffline) {
            pushOfflineMessage();
        } else {
            showingOffline = true;
            webView.loadUrl(OFFLINE_PAGE);
        }
    }

    private void pushOfflineMessage() {
        try {
            String js = "window.setOfflineMessage && setOfflineMessage("
                + JSONObject.quote(offlineTitle) + "," + JSONObject.quote(offlineMessage) + ")";
            webView.evaluateJavascript(js, null);
        } catch (Exception ignored) {
            // The page shows its default text.
        }
    }

    private void openExternalUri(Uri uri) {
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, uri));
        } catch (Exception ignored) {
            // No browser or no app for this link: stay on the DowFlow page.
        }
    }

    private void exitFullscreen() {
        if (customView == null) {
            return;
        }
        root.removeView(customView);
        customView = null;
        webView.setVisibility(View.VISIBLE);
        getWindow().getDecorView().setSystemUiVisibility(View.SYSTEM_UI_FLAG_VISIBLE);
        if (customViewCallback != null) {
            customViewCallback.onCustomViewHidden();
            customViewCallback = null;
        }
    }

    private class Bridge {
        @JavascriptInterface
        public void retry() {
            runOnUiThread(MainActivity.this::loadHome);
        }

        @JavascriptInterface
        public void openExternal(String url) {
            runOnUiThread(() -> openExternalUri(Uri.parse(url)));
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        // The user may have granted storage access in the system screen.
        if (serverStarted && !publicDownload && hasStorageAccess()) {
            publicDownload = true;
            final String root = downloadRoot().getAbsolutePath();
            new Thread(() -> {
                try {
                    Python.getInstance()
                        .getModule("android_entry")
                        .callAttr("set_download_root", root);
                } catch (Throwable ignored) {
                    // Keep the app folder as download root.
                }
            }, "dowflow-storage-root").start();
        }
    }

    @Override
    public void onBackPressed() {
        if (customView != null) {
            exitFullscreen();
            return;
        }
        if (!showingOffline && webView.canGoBack()) {
            webView.goBack();
            return;
        }
        super.onBackPressed();
    }

    @Override
    protected void onDestroy() {
        if (webView != null) {
            webView.destroy();
        }
        super.onDestroy();
    }
}
