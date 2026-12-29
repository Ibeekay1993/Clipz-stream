package com.example

import android.Manifest
import android.annotation.SuppressLint
import android.app.AlertDialog
import android.app.DownloadManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.provider.Settings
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
import android.widget.ProgressBar
import android.widget.TextView
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.net.URLEncoder
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

class MainActivity : ComponentActivity() {

    private lateinit var webView: WebView
    private var filePathCallback: ValueCallback<Array<Uri>>? = null
    private val updateExecutor = Executors.newSingleThreadExecutor()
    private val autoDownloadExecutor = Executors.newSingleThreadExecutor()
    private val updateHttpClient = OkHttpClient.Builder()
        .connectTimeout(30, TimeUnit.SECONDS)
        .readTimeout(120, TimeUnit.SECONDS)
        .retryOnConnectionFailure(true)
        .build()
    @Volatile private var lastUpdateCheckMs = 0L
    @Volatile private var updateDownloadId: Long? = null
    @Volatile private var stagedUpdateCode: Int = 0
    @Volatile private var stagedUpdateProgress: Int = 0
    @Volatile private var stagedUpdateStatus: String = "idle"
    @Volatile private var stagedUpdateFile: File? = null
    @Volatile private var userRequestedInstallWhenReady: Boolean = false
    private var pendingUpdateInstallUri: Uri? = null
    private var awaitingInstallPermissionSettings = false
    private var updateReceiverRegistered = false

    private val mainHandler = Handler(Looper.getMainLooper())
    private var updateProgressDialog: AlertDialog? = null
    private var updateProgressBar: ProgressBar? = null
    private var updateProgressText: TextView? = null
    private var updatePollRunnable: Runnable? = null

    private val updateDownloadReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) {
            if (intent?.action != DownloadManager.ACTION_DOWNLOAD_COMPLETE) return
            val downloadId = intent.getLongExtra(DownloadManager.EXTRA_DOWNLOAD_ID, -1L)
            if (downloadId == updateDownloadId) handleUpdateDownloadComplete(downloadId)
        }
    }

    private val notifPermLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { _ -> }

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
        registerUpdateReceiver()

        // Draw edge-to-edge explicitly with physical top/bottom spacer Views so the status bar
        // (clock, Wi-Fi, battery) and navigation bar NEVER overlap the Clipz header on any Android ROM.
        WindowCompat.setDecorFitsSystemWindows(window, false)
        val fallbackStatusPx = getSystemBarHeightPx("status_bar_height")
        val fallbackNavPx = getSystemBarHeightPx("navigation_bar_height")

        val statusBarSpacer = android.view.View(this).apply {
            setBackgroundColor(Color.parseColor("#0b0e12"))
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                fallbackStatusPx,
            )
        }

        webView = WebView(this).apply {
            setBackgroundColor(Color.parseColor("#0f1318"))
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                0,
                1f,
            )
        }

        val navBarSpacer = android.view.View(this).apply {
            setBackgroundColor(Color.parseColor("#0b0e12"))
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                fallbackNavPx,
            )
        }

        val rootContainer = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(Color.parseColor("#0b0e12"))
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
        val nativeBridge = ClipzNativeBridge(
            this,
            webView,
            ::downloadAndInstallUpdate,
            ::downloadClipFile,
            ::getUpdateStateJson,
        )
        webView.addJavascriptInterface(nativeBridge, "ClipzNative")

        webView.webViewClient = object : WebViewClient() {
            override fun onPageFinished(view: WebView?, url: String?) {
                super.onPageFinished(view, url)
                refreshWebUpdateBanner()
            }

            override fun shouldOverrideUrlLoading(view: WebView?, request: WebResourceRequest?): Boolean {
                val uri = request?.url ?: return false
                val host = (uri.host ?: "").lowercase()
                val path = uri.path.orEmpty()
                val isMediaDownloadUrl = (
                    host == CLIP_DOWNLOAD_HOST &&
                    (path == "/api/download" || path.startsWith("/api/downloader/file/"))
                ) || (
                    host.endsWith(".r2.dev") &&
                    (path.endsWith(".mp4", true) || path.endsWith(".mp3", true) || path.endsWith(".webm", true) || path.endsWith(".mkv", true))
                )
                if (isMediaDownloadUrl) {
                    val hintName = uri.getQueryParameter("name")
                        ?: path.substringAfterLast('/').ifBlank { "clipz-video.mp4" }
                    downloadClipFile(uri.toString(), hintName)
                    return true
                }
                val inApp = host == "studio.claimspilot.online" ||
                    host == "clipzstream.netlify.app" ||
                    host == CLIP_DOWNLOAD_HOST ||
                    host.endsWith(".r2.dev") ||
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
            } catch (e: Exception) {
                android.util.Log.e(TAG, "Could not start media download", e)
                showMediaDownloadToast("Could not start the download. Your clips are still on this page.")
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
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            try {
                notifPermLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
            } catch (_: Exception) {}
        }
    }

    override fun onResume() {
        super.onResume()
        if (::webView.isInitialized && !isFinishing && !isDestroyed) {
            webView.evaluateJavascript("window.dispatchEvent(new CustomEvent('clipz:app-focus'));", null)
        }
        if (pendingUpdateInstallUri != null) {
            if (awaitingInstallPermissionSettings) {
                awaitingInstallPermissionSettings = false
                if (
                    Build.VERSION.SDK_INT < Build.VERSION_CODES.O ||
                    packageManager.canRequestPackageInstalls()
                ) {
                    launchPendingUpdateInstaller()
                } else {
                    showUpdateDownloadError("Allow Clipz to install updates in Android settings, then tap Update now again.")
                }
            } else {
                launchPendingUpdateInstaller()
            }
            return
        }
        checkForAppUpdate(force = false)
        refreshWebUpdateBanner()
    }

    override fun onDestroy() {
        stopUpdateProgressPolling()
        dismissUpdateProgressDialog()
        updateExecutor.shutdownNow()
        autoDownloadExecutor.shutdownNow()
        if (updateReceiverRegistered) {
            unregisterReceiver(updateDownloadReceiver)
            updateReceiverRegistered = false
        }
        super.onDestroy()
    }

    private fun getSystemBarHeightPx(resName: String): Int {
        val id = resources.getIdentifier(resName, "dimen", "android")
        return if (id > 0) resources.getDimensionPixelSize(id) else 0
    }

    fun getUpdateStateJson(): String = JSONObject().apply {
        put("status", stagedUpdateStatus)
        put("versionCode", stagedUpdateCode)
        put("progress", stagedUpdateProgress)
    }.toString()

    private fun checkForAppUpdate(force: Boolean = false) {
        val now = System.currentTimeMillis()
        if (!force && now - lastUpdateCheckMs < 60_000L) return
        lastUpdateCheckMs = now
        updateExecutor.execute {
            try {
                val req = Request.Builder()
                    .url("$CLIPZ_WEB_URL/app-version.json?t=$now")
                    .header("Cache-Control", "no-cache")
                    .build()
                updateHttpClient.newCall(req).execute().use { resp ->
                    if (!resp.isSuccessful) return@execute
                    val json = JSONObject(resp.body?.string().orEmpty())
                    val remoteCode = json.optInt("versionCode", 0)
                    val remoteName = json.optString("versionName", "")
                    val apkUrl = json.optString("apkUrl", "$CLIPZ_WEB_URL/clipz-android.apk")
                    if (remoteCode > BuildConfig.VERSION_CODE && isValidUpdateUrl(apkUrl)) {
                        ensureBackgroundUpdateDownloaded(remoteCode, remoteName, apkUrl)
                    }
                }
            } catch (_: Exception) {
                // Silent if offline
            }
        }
    }

    private fun isValidUpdateUrl(apkUrl: String): Boolean {
        return try {
            val apkUri = Uri.parse(apkUrl)
            apkUri.scheme == "https" &&
                apkUri.host == Uri.parse(CLIPZ_WEB_URL).host &&
                (apkUri.port == -1 || apkUri.port == 443) &&
                apkUri.userInfo == null &&
                apkUri.path == "/clipz-android.apk"
        } catch (_: Exception) {
            false
        }
    }

    private fun ensureBackgroundUpdateDownloaded(remoteCode: Int, remoteName: String, apkUrl: String) {
        val updateDir = getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS) ?: cacheDir
        // Prune older staged update APKs to keep storage clean
        updateDir.listFiles()?.forEach { f ->
            if (f.name.startsWith("clipz-update-v") && !f.name.startsWith("clipz-update-v$remoteCode.")) {
                f.delete()
            }
        }
        val targetApk = File(updateDir, "clipz-update-v$remoteCode.apk")
        if (targetApk.exists() && targetApk.length() > 5_000_000L) {
            stagedUpdateCode = remoteCode
            stagedUpdateProgress = 100
            stagedUpdateStatus = "ready"
            stagedUpdateFile = targetApk
            runOnUiThread {
                emitWebUpdateProgress(100, "Clipz v$remoteName downloaded & ready to install")
                refreshWebUpdateBanner()
            }
            return
        }

        if (stagedUpdateCode == remoteCode && stagedUpdateStatus == "downloading") return
        stagedUpdateCode = remoteCode
        stagedUpdateProgress = 2
        stagedUpdateStatus = "downloading"
        runOnUiThread { refreshWebUpdateBanner() }

        autoDownloadExecutor.execute {
            val partApk = File(updateDir, "clipz-update-v$remoteCode.apk.part")
            try {
                if (partApk.exists()) partApk.delete()
                val dlReq = Request.Builder().url(apkUrl).header("Cache-Control", "no-cache").build()
                updateHttpClient.newCall(dlReq).execute().use { resp ->
                    if (!resp.isSuccessful) throw IllegalStateException("HTTP ${resp.code}")
                    val body = resp.body ?: throw IllegalStateException("Empty APK response")
                    val totalBytes = body.contentLength()
                    var downloaded = 0L
                    var lastEmitMs = 0L
                    var lastPct = 2
                    val buf = ByteArray(64 * 1024)
                    body.byteStream().use { input ->
                        FileOutputStream(partApk).use { output ->
                            while (true) {
                                val n = input.read(buf)
                                if (n == -1) break
                                output.write(buf, 0, n)
                                downloaded += n
                                val pct = if (totalBytes > 0L) {
                                    ((downloaded * 99L) / totalBytes).toInt().coerceIn(2, 99)
                                } else {
                                    (2 + (downloaded / (1024 * 1024L)).toInt() * 3).coerceIn(2, 95)
                                }
                                val nowMs = System.currentTimeMillis()
                                if (pct > lastPct || nowMs - lastEmitMs >= 500L) {
                                    lastPct = maxOf(lastPct, pct)
                                    lastEmitMs = nowMs
                                    stagedUpdateProgress = lastPct
                                    val mbDone = String.format("%.1f", downloaded / (1024f * 1024f))
                                    val label = if (totalBytes > 0L) {
                                        val mbTotal = String.format("%.1f", totalBytes / (1024f * 1024f))
                                        "Downloading update in background: $lastPct% ($mbDone / $mbTotal MB)"
                                    } else {
                                        "Downloading update in background: $mbDone MB"
                                    }
                                    runOnUiThread {
                                        updateProgressBar?.progress = lastPct
                                        updateProgressText?.text = label
                                        emitWebUpdateProgress(lastPct, label)
                                    }
                                }
                            }
                        }
                    }
                }
                if (!partApk.exists() || partApk.length() < 5_000_000L) {
                    throw IllegalStateException("Incomplete APK download")
                }
                if (targetApk.exists()) targetApk.delete()
                partApk.renameTo(targetApk)
                stagedUpdateFile = targetApk
                stagedUpdateProgress = 100
                stagedUpdateStatus = "ready"
                val readyUri = FileProvider.getUriForFile(
                    this@MainActivity,
                    "${BuildConfig.APPLICATION_ID}.fileprovider",
                    targetApk,
                )
                runOnUiThread {
                    dismissUpdateProgressDialog()
                    emitWebUpdateProgress(100, "Clipz v$remoteName is downloaded & ready to install!")
                    refreshWebUpdateBanner()
                    if (userRequestedInstallWhenReady) {
                        userRequestedInstallWhenReady = false
                        pendingUpdateInstallUri = readyUri
                        launchPendingUpdateInstaller()
                    }
                }
            } catch (e: Exception) {
                android.util.Log.w(TAG, "Background APK auto-download failed", e)
                try { if (partApk.exists()) partApk.delete() } catch (_: Exception) {}
                stagedUpdateStatus = "error"
                stagedUpdateProgress = 0
                stagedUpdateFile = null
                val wasRequested = userRequestedInstallWhenReady
                userRequestedInstallWhenReady = false
                if (wasRequested) {
                    showUpdateDownloadError("Background download failed. Tap Update now to retry.")
                } else {
                    runOnUiThread { refreshWebUpdateBanner() }
                }
            }
        }
    }

    private fun registerUpdateReceiver() {
        val filter = IntentFilter(DownloadManager.ACTION_DOWNLOAD_COMPLETE)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            registerReceiver(updateDownloadReceiver, filter, Context.RECEIVER_EXPORTED)
        } else {
            @Suppress("DEPRECATION")
            registerReceiver(updateDownloadReceiver, filter)
        }
        updateReceiverRegistered = true
    }

    fun downloadAndInstallUpdate(apkUrl: String): Boolean {
        if (!isValidUpdateUrl(apkUrl)) {
            showUpdateToast("The update link is invalid. Please try again.", Toast.LENGTH_LONG)
            return false
        }
        val readyFile = stagedUpdateFile
        if (stagedUpdateStatus == "ready" && readyFile != null && readyFile.exists()) {
            return try {
                pendingUpdateInstallUri = FileProvider.getUriForFile(
                    this,
                    "${BuildConfig.APPLICATION_ID}.fileprovider",
                    readyFile,
                )
                launchPendingUpdateInstaller()
                true
            } catch (e: Exception) {
                android.util.Log.e(TAG, "Could not launch staged update APK", e)
                false
            }
        }
        if (stagedUpdateStatus == "downloading") {
            userRequestedInstallWhenReady = true
            showUpdateProgressDialog()
            runOnUiThread {
                updateProgressBar?.progress = stagedUpdateProgress
                updateProgressText?.text = "Downloading update: $stagedUpdateProgress%..."
            }
            return true
        }
        val apkUri = Uri.parse(apkUrl)
        if (updateDownloadId != null) {
            showUpdateToast("Clipz update is already downloading.", Toast.LENGTH_SHORT)
            return true
        }

        return try {
            val request = DownloadManager.Request(apkUri).apply {
                setMimeType("application/vnd.android.package-archive")
                setTitle("Clipz Android update")
                setDescription("Downloading the latest Clipz app")
                setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                setDestinationInExternalFilesDir(
                    this@MainActivity,
                    Environment.DIRECTORY_DOWNLOADS,
                    "Clipz-Android-update.apk",
                )
            }
            val manager = getSystemService(DOWNLOAD_SERVICE) as DownloadManager
            val dlId = manager.enqueue(request)
            updateDownloadId = dlId
            showUpdateProgressDialog()
            startUpdateProgressPolling(dlId)
            true
        } catch (e: Exception) {
            android.util.Log.e(TAG, "Could not start app update download", e)
            showUpdateToast("Could not start the update download. Please try again.", Toast.LENGTH_LONG)
            false
        }
    }

    fun downloadClipFile(downloadUrl: String, filename: String): Boolean {
        val uri = Uri.parse(downloadUrl)
        val path = uri.path.orEmpty()
        val allowedModalDownload = uri.host == CLIP_DOWNLOAD_HOST &&
            (path == "/api/download" || path.startsWith("/api/downloader/file/"))
        val allowedR2Download = uri.host?.endsWith(".r2.dev") == true && path.length > 1
        if (
            uri.scheme != "https" ||
            (!allowedModalDownload && !allowedR2Download) ||
            (uri.port != -1 && uri.port != 443) ||
            uri.userInfo != null
        ) {
            showMediaDownloadToast("This clip download link is invalid. Your clips are still on this page.")
            return false
        }

        val cleaned = filename
            .substringAfterLast('/')
            .replace(Regex("[^A-Za-z0-9._-]"), "_")
        val isMp3 = cleaned.endsWith(".mp3", ignoreCase = true) || path.endsWith(".mp3", ignoreCase = true)
        val ext = if (isMp3) ".mp3" else ".mp4"
        val mime = if (isMp3) "audio/mpeg" else "video/mp4"
        val base = cleaned
            .removeSuffix(".mp4")
            .removeSuffix(".mp3")
            .take(100)
            .ifBlank { "clipz-video" }
        val safeName = "$base$ext"

        return try {
            val request = DownloadManager.Request(uri).apply {
                setMimeType(mime)
                setTitle(safeName)
                setDescription("Downloading to Downloads/Clipz")
                setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                setDestinationInExternalPublicDir(
                    Environment.DIRECTORY_DOWNLOADS,
                    "Clipz/$safeName",
                )
            }
            val manager = getSystemService(DOWNLOAD_SERVICE) as DownloadManager
            manager.enqueue(request)
            showMediaDownloadToast("Downloading $safeName to Downloads/Clipz.")
            true
        } catch (e: Exception) {
            android.util.Log.e(TAG, "Could not enqueue clip download", e)
            showMediaDownloadToast("Could not start the download. Your clips are still on this page.")
            false
        }
    }

    private fun showMediaDownloadToast(message: String) {
        runOnUiThread {
            Toast.makeText(this, message, Toast.LENGTH_LONG).show()
        }
    }

    private fun showUpdateProgressDialog() {
        runOnUiThread {
            if (isFinishing || isDestroyed) return@runOnUiThread
            dismissUpdateProgressDialog()
            val padPx = (20 * resources.displayMetrics.density).toInt()
            val container = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                setPadding(padPx, padPx / 2, padPx, padPx / 2)
            }
            val statusText = TextView(this).apply {
                text = "Starting background download..."
                setTextColor(Color.parseColor("#e6edf3"))
                textSize = 14f
                setPadding(0, 0, 0, padPx / 2)
            }
            val bar = ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal).apply {
                isIndeterminate = false
                max = 100
                progress = 4
            }
            container.addView(statusText)
            container.addView(bar)
            updateProgressBar = bar
            updateProgressText = statusText
            updateProgressDialog = AlertDialog.Builder(this, android.R.style.Theme_DeviceDefault_Dialog_Alert)
                .setTitle("Updating Clipz...")
                .setView(container)
                .setNegativeButton("Hide") { d, _ -> d.dismiss() }
                .setCancelable(true)
                .create()
                .also { it.show() }
        }
    }

    private fun dismissUpdateProgressDialog() {
        updateProgressDialog?.let {
            try { if (it.isShowing) it.dismiss() } catch (_: Exception) {}
        }
        updateProgressDialog = null
        updateProgressBar = null
        updateProgressText = null
    }

    private fun stopUpdateProgressPolling() {
        updatePollRunnable?.let { mainHandler.removeCallbacks(it) }
        updatePollRunnable = null
    }

    private fun emitWebUpdateProgress(percent: Int, label: String) {
        if (!::webView.isInitialized || isFinishing || isDestroyed) return
        val safeLabel = JSONObject.quote(label)
        webView.evaluateJavascript(
            "window.__clipzUpdateProgress && window.__clipzUpdateProgress($percent, $safeLabel);",
            null,
        )
    }

    private fun startUpdateProgressPolling(downloadId: Long) {
        stopUpdateProgressPolling()
        val manager = getSystemService(DOWNLOAD_SERVICE) as DownloadManager
        val runnable = object : Runnable {
            override fun run() {
                if (updateDownloadId != downloadId || isFinishing || isDestroyed) return
                try {
                    manager.query(DownloadManager.Query().setFilterById(downloadId)).use { c ->
                        if (c.moveToFirst()) {
                            val status = c.getInt(c.getColumnIndexOrThrow(DownloadManager.COLUMN_STATUS))
                            val bytesSoFar = c.getLong(c.getColumnIndexOrThrow(DownloadManager.COLUMN_BYTES_DOWNLOADED_SO_FAR))
                            val bytesTotal = c.getLong(c.getColumnIndexOrThrow(DownloadManager.COLUMN_TOTAL_SIZE_BYTES))
                            if (bytesTotal > 0L) {
                                val pct = ((bytesSoFar * 100L) / bytesTotal).toInt().coerceIn(0, 100)
                                val mbSoFar = String.format("%.1f", bytesSoFar / (1024f * 1024f))
                                val mbTotal = String.format("%.1f", bytesTotal / (1024f * 1024f))
                                val label = "Downloading update: $pct% ($mbSoFar / $mbTotal MB)"
                                updateProgressBar?.progress = pct
                                updateProgressText?.text = label
                                emitWebUpdateProgress(pct, label)
                            }
                            if (status == DownloadManager.STATUS_SUCCESSFUL || status == DownloadManager.STATUS_FAILED) {
                                stopUpdateProgressPolling()
                                return
                            }
                        }
                    }
                } catch (_: Exception) {}
                mainHandler.postDelayed(this, 500L)
            }
        }
        updatePollRunnable = runnable
        mainHandler.postDelayed(runnable, 350L)
    }

    private fun handleUpdateDownloadComplete(downloadId: Long) {
        stopUpdateProgressPolling()
        val manager = getSystemService(DOWNLOAD_SERVICE) as DownloadManager
        val cursor = manager.query(DownloadManager.Query().setFilterById(downloadId))
        val status = cursor.use {
            if (!it.moveToFirst()) return showUpdateDownloadError("Update download could not be found.")
            it.getInt(it.getColumnIndexOrThrow(DownloadManager.COLUMN_STATUS))
        }
        updateDownloadId = null
        if (status != DownloadManager.STATUS_SUCCESSFUL) {
            showUpdateDownloadError("Update download failed. Check your connection and try again.")
            return
        }

        pendingUpdateInstallUri = manager.getUriForDownloadedFile(downloadId)
        if (pendingUpdateInstallUri == null) {
            showUpdateDownloadError("The downloaded update could not be opened.")
            return
        }
        runOnUiThread {
            dismissUpdateProgressDialog()
            emitWebUpdateProgress(100, "Download complete! Opening installer...")
        }
        launchPendingUpdateInstaller()
    }

    private fun launchPendingUpdateInstaller() {
        val apkUri = pendingUpdateInstallUri ?: return
        if (
            Build.VERSION.SDK_INT >= Build.VERSION_CODES.O &&
            !packageManager.canRequestPackageInstalls()
        ) {
            try {
                awaitingInstallPermissionSettings = true
                startActivity(
                    Intent(
                        Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        Uri.parse("package:$packageName"),
                    )
                )
            } catch (e: Exception) {
                android.util.Log.e(TAG, "Could not open app install permission settings", e)
                showUpdateDownloadError("Allow Clipz to install updates in Android settings, then try again.")
            }
            return
        }

        try {
            val installIntent = Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(apkUri, "application/vnd.android.package-archive")
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
            }
            startActivity(installIntent)
            awaitingInstallPermissionSettings = false
            pendingUpdateInstallUri = null
        } catch (e: Exception) {
            android.util.Log.e(TAG, "Could not open Android package installer", e)
            showUpdateDownloadError("Android could not open the installer. Tap Update now to try again.")
        }
    }

    private fun showUpdateDownloadError(message: String) {
        stopUpdateProgressPolling()
        runOnUiThread { dismissUpdateProgressDialog() }
        updateDownloadId = null
        pendingUpdateInstallUri = null
        awaitingInstallPermissionSettings = false
        showUpdateToast(message, Toast.LENGTH_LONG)
        refreshWebUpdateBanner()
    }

    private fun showUpdateToast(message: String, duration: Int) {
        runOnUiThread {
            Toast.makeText(this, message, duration).show()
        }
    }

    private fun refreshWebUpdateBanner() {
        if (!::webView.isInitialized || isFinishing || isDestroyed) return
        webView.evaluateJavascript(
            "window.ClipzShell && window.ClipzShell.refreshAppVersion && window.ClipzShell.refreshAppVersion();",
            null,
        )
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
        private const val TAG = "ClipzMainActivity"
        private const val CLIPZ_WEB_URL = "https://studio.claimspilot.online"
        private const val CLIP_DOWNLOAD_HOST = "ibeekay1993--clipz-stream-fastapi-app.modal.run"
    }
}
