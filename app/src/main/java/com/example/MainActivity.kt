package com.example

import android.annotation.SuppressLint
import android.app.AlertDialog
import android.app.DownloadManager
import android.content.Intent
import android.graphics.Color
import android.net.Uri
import android.os.Bundle
import android.os.Environment
import android.view.ViewGroup
import android.webkit.CookieManager
import android.webkit.URLUtil
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONObject
import java.net.URLEncoder
import java.util.concurrent.Executors

class MainActivity : ComponentActivity() {

    private lateinit var webView: WebView
    private var filePathCallback: ValueCallback<Array<Uri>>? = null
    private val updateExecutor = Executors.newSingleThreadExecutor()
    @Volatile private var lastUpdateCheckMs = 0L
    @Volatile private var updateDialogShowing = false

    private val fileChooserLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        val callback = filePathCallback ?: return@registerForActivityResult
        filePathCallback = null
        val uris = WebChromeClient.FileChooserParams.parseResult(result.resultCode, result.data)
        callback.onReceiveValue(uris)
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        // Draw edge-to-edge explicitly with physical top/bottom spacer Views so the status bar
        // (clock, Wi-Fi, battery) and navigation bar NEVER overlap the Clipz header on any Android ROM.
        WindowCompat.setDecorFitsSystemWindows(window, false)
        val fallbackStatusPx = getSystemBarHeightPx("status_bar_height")
        val fallbackNavPx = getSystemBarHeightPx("navigation_bar_height")

        val statusBarSpacer = android.view.View(this).apply {
            setBackgroundColor(Color.parseColor("#0b0c0e"))
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                fallbackStatusPx,
            )
        }

        webView = WebView(this).apply {
            setBackgroundColor(Color.parseColor("#111316"))
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                0,
                1f,
            )
        }

        val navBarSpacer = android.view.View(this).apply {
            setBackgroundColor(Color.parseColor("#0b0c0e"))
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                fallbackNavPx,
            )
        }

        val rootContainer = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(Color.parseColor("#0b0c0e"))
            layoutParams = ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT,
            )
            addView(statusBarSpacer)
            addView(webView)
            addView(navBarSpacer)
        }
        setContentView(rootContainer)

        WindowCompat.getInsetsController(window, window.decorView).apply {
            isAppearanceLightStatusBars = false
            isAppearanceLightNavigationBars = false
        }

        ViewCompat.setOnApplyWindowInsetsListener(rootContainer) { _, insets ->
            val sysBars = insets.getInsets(
                WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout()
            )
            val imeInsets = insets.getInsets(WindowInsetsCompat.Type.ime())
            val topPx = maxOf(sysBars.top, fallbackStatusPx)
            val bottomPx = maxOf(sysBars.bottom, imeInsets.bottom)
            statusBarSpacer.layoutParams = statusBarSpacer.layoutParams.apply { height = topPx }
            navBarSpacer.layoutParams = navBarSpacer.layoutParams.apply { height = bottomPx }
            rootContainer.setPadding(sysBars.left, 0, sysBars.right, 0)
            statusBarSpacer.requestLayout()
            navBarSpacer.requestLayout()
            WindowInsetsCompat.CONSUMED
        }
        ViewCompat.requestApplyInsets(rootContainer)

        val ws: WebSettings = webView.settings
        ws.javaScriptEnabled = true
        ws.domStorageEnabled = true
        ws.databaseEnabled = true
        ws.mediaPlaybackRequiresUserGesture = false
        ws.allowFileAccess = true
        ws.useWideViewPort = true
        ws.loadWithOverviewMode = true
        ws.mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
        ws.userAgentString = "${ws.userAgentString} ClipzAndroidApp/${BuildConfig.VERSION_NAME}"

        CookieManager.getInstance().setAcceptCookie(true)
        CookieManager.getInstance().setAcceptThirdPartyCookies(webView, true)

        // Attach the on-device youtubedl-android bridge (used by studio.claimspilot.online)
        val nativeBridge = ClipzNativeBridge(this, webView)
        webView.addJavascriptInterface(nativeBridge, "ClipzNative")

        webView.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView?, request: WebResourceRequest?): Boolean {
                val uri = request?.url ?: return false
                val host = (uri.host ?: "").lowercase()
                val inApp = host == "studio.claimspilot.online" ||
                    host == "clipzstream.netlify.app" ||
                    host.endsWith(".supabase.co") ||
                    host.endsWith("google.com") ||
                    host.endsWith("twitter.com") ||
                    host.endsWith("x.com") ||
                    host.endsWith("tiktok.com")
                if (inApp) return false
                try {
                    startActivity(Intent(Intent.ACTION_VIEW, uri))
                } catch (_: Exception) {}
                return true
            }
        }

        webView.webChromeClient = object : WebChromeClient() {
            override fun onShowFileChooser(
                webView: WebView?,
                filePathCallback: ValueCallback<Array<Uri>>?,
                fileChooserParams: FileChooserParams?
            ): Boolean {
                this@MainActivity.filePathCallback?.onReceiveValue(null)
                this@MainActivity.filePathCallback = filePathCallback
                return try {
                    val intent = fileChooserParams?.createIntent()
                        ?: Intent(Intent.ACTION_GET_CONTENT).apply {
                            addCategory(Intent.CATEGORY_OPENABLE)
                            type = "video/*"
                        }
                    fileChooserLauncher.launch(intent)
                    true
                } catch (_: Exception) {
                    this@MainActivity.filePathCallback = null
                    false
                }
            }
        }

        webView.setDownloadListener { url, userAgent, contentDisposition, mimetype, _ ->
            try {
                val filename = URLUtil.guessFileName(url, contentDisposition, mimetype)
                val req = DownloadManager.Request(Uri.parse(url)).apply {
                    setMimeType(mimetype)
                    addRequestHeader("User-Agent", userAgent)
                    setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                    setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, "Clipz/$filename")
                }
                val dm = getSystemService(DOWNLOAD_SERVICE) as DownloadManager
                dm.enqueue(req)
                Toast.makeText(this, "Downloading $filename...", Toast.LENGTH_SHORT).show()
            } catch (_: Exception) {
                startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
            }
        }

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (webView.canGoBack()) webView.goBack() else finish()
            }
        })

        val initialUrl = extractSharedRoute(intent) ?: CLIPZ_WEB_URL
        webView.loadUrl(initialUrl)
        checkForAppUpdate(force = true)
    }

    override fun onResume() {
        super.onResume()
        checkForAppUpdate(force = false)
    }

    private fun getSystemBarHeightPx(resName: String): Int {
        val id = resources.getIdentifier(resName, "dimen", "android")
        return if (id > 0) resources.getDimensionPixelSize(id) else 0
    }

    private fun checkForAppUpdate(force: Boolean = false) {
        val now = System.currentTimeMillis()
        if (!force && now - lastUpdateCheckMs < 60_000L) return
        if (updateDialogShowing) return
        lastUpdateCheckMs = now
        updateExecutor.execute {
            try {
                val req = Request.Builder()
                    .url("$CLIPZ_WEB_URL/app-version.json?t=$now")
                    .header("Cache-Control", "no-cache")
                    .build()
                OkHttpClient().newCall(req).execute().use { resp ->
                    if (!resp.isSuccessful) return@execute
                    val json = JSONObject(resp.body?.string().orEmpty())
                    val remoteCode = json.optInt("versionCode", 0)
                    val remoteName = json.optString("versionName", "")
                    val apkUrl = json.optString("apkUrl", "$CLIPZ_WEB_URL/clipz-android.apk")
                    val notes = json.optString("notes", "A newer version of Clipz is ready.")
                    if (remoteCode > BuildConfig.VERSION_CODE && apkUrl.startsWith("https://")) {
                        runOnUiThread {
                            if (isFinishing || isDestroyed || updateDialogShowing) return@runOnUiThread
                            updateDialogShowing = true
                            AlertDialog.Builder(this)
                                .setTitle("Clipz v$remoteName Available")
                                .setMessage("You're on v${BuildConfig.VERSION_NAME}.\n\n$notes")
                                .setPositiveButton("Update Now") { _, _ ->
                                    updateDialogShowing = false
                                    try {
                                        startActivity(Intent(Intent.ACTION_VIEW, Uri.parse("$apkUrl?t=$now")))
                                    } catch (_: Exception) {}
                                }
                                .setNegativeButton("Later") { _, _ -> updateDialogShowing = false }
                                .setOnDismissListener { updateDialogShowing = false }
                                .show()
                        }
                    }
                }
            } catch (_: Exception) {
                // Silent if offline
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        extractSharedRoute(intent)?.let { webView.loadUrl(it) }
    }

    private fun extractSharedRoute(intent: Intent?): String? {
        if (intent?.action != Intent.ACTION_SEND || intent.type != "text/plain") return null
        val sharedText = intent.getStringExtra(Intent.EXTRA_TEXT) ?: return null
        val match = Regex("https?://[^\\s]+", RegexOption.IGNORE_CASE).find(sharedText) ?: return null
        val encoded = URLEncoder.encode(match.value, "UTF-8")
        return "$CLIPZ_WEB_URL/downloader.html?url=$encoded"
    }

    companion object {
        private const val CLIPZ_WEB_URL = "https://studio.claimspilot.online"
    }
}
