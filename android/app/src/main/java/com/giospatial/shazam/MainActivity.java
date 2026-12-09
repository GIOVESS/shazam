package com.giospatial.shazam;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Bitmap;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.Uri;
import android.os.Bundle;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.CookieManager;
import android.webkit.PermissionRequest;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;

import java.util.ArrayList;
import java.util.List;

/** Thin shell around the hosted Streamlit app: full screen WebView, microphone access, offline screen. */
public class MainActivity extends Activity {
    private static final int REQ_MIC = 7;
    private static final int MIDNIGHT = 0xFF020D12;
    private static final int AMBER = 0xFFF5B942;

    private WebView web;
    private FrameLayout root;
    private LinearLayout offline;
    private ProgressBar loading;
    private PermissionRequest pendingWebPermission;
    private boolean failed;
    private String host;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        host = Uri.parse(BuildConfig.APP_URL).getHost();

        root = new FrameLayout(this);
        root.setBackgroundColor(MIDNIGHT);
        web = new WebView(this);
        web.setBackgroundColor(MIDNIGHT);
        root.addView(web, new FrameLayout.LayoutParams(-1, -1));

        loading = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        loading.setMax(100);
        loading.getProgressDrawable().setColorFilter(AMBER, android.graphics.PorterDuff.Mode.SRC_IN);
        FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(-1, 8);
        root.addView(loading, lp);

        buildOfflineView();
        setContentView(root);
        configureWebView();

        if (state != null) web.restoreState(state); else load();
    }

    private boolean hasMic() { return checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED; }

    private void load() {
        failed = false;
        offline.setVisibility(View.GONE);
        if (!online()) { showOffline(); return; }
        web.loadUrl(BuildConfig.APP_URL + (BuildConfig.APP_URL.contains("?") ? "&" : "?") + "embed=true");
    }

    private boolean online() {
        ConnectivityManager cm = (ConnectivityManager) getSystemService(CONNECTIVITY_SERVICE);
        Network n = cm == null ? null : cm.getActiveNetwork();
        NetworkCapabilities c = n == null ? null : cm.getNetworkCapabilities(n);
        return c != null && c.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET);
    }

    private void buildOfflineView() {
        offline = new LinearLayout(this);
        offline.setOrientation(LinearLayout.VERTICAL);
        offline.setGravity(android.view.Gravity.CENTER);
        offline.setBackgroundColor(MIDNIGHT);
        offline.setPadding(64, 64, 64, 64);
        TextView t = new TextView(this);
        t.setText("No connection");
        t.setTextColor(0xFFEAF6F7);
        t.setTextSize(24);
        t.setGravity(android.view.Gravity.CENTER);
        TextView s = new TextView(this);
        s.setText("Listen needs the internet to identify songs. Check your connection and try again.");
        s.setTextColor(0xFF8FB0B6);
        s.setTextSize(15);
        s.setGravity(android.view.Gravity.CENTER);
        s.setPadding(0, 16, 0, 40);
        Button b = new Button(this);
        b.setText("Try again");
        b.setAllCaps(false);
        b.setTextColor(0xFF1B1200);
        b.getBackground().setColorFilter(AMBER, android.graphics.PorterDuff.Mode.SRC_IN);
        b.setOnClickListener(v -> load());
        offline.addView(t, new LinearLayout.LayoutParams(-2, -2));
        offline.addView(s, new LinearLayout.LayoutParams(-2, -2));
        offline.addView(b, new LinearLayout.LayoutParams(-2, -2));
        offline.setVisibility(View.GONE);
        root.addView(offline, new FrameLayout.LayoutParams(-1, -1));
    }

    private void showOffline() { offline.setVisibility(View.VISIBLE); loading.setVisibility(View.GONE); }

    @SuppressLint("SetJavaScriptEnabled")
    private void configureWebView() {
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);           // localStorage keeps the Library device id
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        CookieManager.getInstance().setAcceptCookie(true);
        CookieManager.getInstance().setAcceptThirdPartyCookies(web, true);

        web.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                Uri u = r.getUrl();
                String h = u.getHost();
                boolean own = h != null && (h.equals(host) || h.endsWith(".streamlit.io") || h.endsWith(".streamlit.app"));
                if (own && "https".equals(u.getScheme())) return false;
                try { startActivity(new Intent(Intent.ACTION_VIEW, u)); } catch (Exception ignored) {}
                return true;   // Spotify links and other outside pages open in the browser or their app
            }
            @Override public void onPageStarted(WebView v, String url, Bitmap f) { loading.setVisibility(View.VISIBLE); }
            @Override public void onPageFinished(WebView v, String url) { loading.setVisibility(View.GONE); if (!failed) offline.setVisibility(View.GONE); }
            @Override public void onReceivedError(WebView v, WebResourceRequest r, WebResourceError e) {
                if (r.isForMainFrame()) { failed = true; showOffline(); }
            }
        });

        web.setWebChromeClient(new WebChromeClient() {
            @Override public void onProgressChanged(WebView v, int p) { loading.setProgress(p); }

            @Override public void onPermissionRequest(PermissionRequest req) {
                runOnUiThread(() -> {
                    String h = req.getOrigin() == null ? null : req.getOrigin().getHost();
                    boolean own = h != null && (h.equals(host) || h.endsWith(".streamlit.app") || h.endsWith(".streamlit.io"));
                    boolean wantsMic = false;
                    for (String r : req.getResources()) if (PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(r)) wantsMic = true;
                    if (!own || !wantsMic) { req.deny(); return; }
                    if (hasMic()) { req.grant(new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE}); return; }
                    pendingWebPermission = req;
                    requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, REQ_MIC);
                });
            }
        });
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] perms, int[] results) {
        super.onRequestPermissionsResult(code, perms, results);
        if (code != REQ_MIC || pendingWebPermission == null) return;
        if (results.length > 0 && results[0] == PackageManager.PERMISSION_GRANTED)
            pendingWebPermission.grant(new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE});
        else
            pendingWebPermission.deny();
        pendingWebPermission = null;
    }

    @Override protected void onSaveInstanceState(Bundle out) { super.onSaveInstanceState(out); web.saveState(out); }
    @Override protected void onResume() { super.onResume(); web.onResume(); }
    @Override protected void onPause() { web.onPause(); super.onPause(); }
    @Override public void onBackPressed() { if (web.canGoBack()) web.goBack(); else super.onBackPressed(); }
    @Override protected void onDestroy() { ((ViewGroup) web.getParent()).removeView(web); web.destroy(); super.onDestroy(); }
}
