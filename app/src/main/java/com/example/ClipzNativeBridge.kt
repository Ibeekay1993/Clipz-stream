package com.example

import android.content.ClipData
import android.content.ClipboardManager
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.net.wifi.WifiManager
import android.os.Build
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.provider.MediaStore
import android.util.Log
import android.webkit.JavascriptInterface
import android.webkit.WebView
import android.widget.Toast
import androidx.core.content.FileProvider
import com.yausername.ffmpeg.FFmpeg
import com.yausername.youtubedl_android.YoutubeDL
import com.yausername.youtubedl_android.YoutubeDLRequest
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.asRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.net.URLEncoder
import java.security.MessageDigest
import java.util.Locale
import java.util.UUID
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

class ClipzNativeBridge(
    private val context: Context,
    private val webView: WebView,
    private val onAppUpdateRequested: (String) -> Boolean,
    private val onClipDownloadRequested: (String, String) -> Boolean,
    private val onGetUpdateState: () -> String = { "{\"status\":\"idle\"}" },
) {
    private val mainHandler = Handler(Looper.getMainLooper())
    private val inspectExecutor = Executors.newFixedThreadPool(2)
    private val mediaJobExecutor = Executors.newFixedThreadPool(2)
    private val remoteMonitorExecutor = Executors.newSingleThreadExecutor()
    private val updateExecutor = Executors.newSingleThreadExecutor()
    private val activeFgJobs = AtomicInteger(0)
    @Volatile private var activeMonitorJobId: String? = null
    @Volatile private var activeMonitorGen = 0
    private val httpClient = OkHttpClient.Builder()
        .connectTimeout(30, TimeUnit.SECONDS)
        .writeTimeout(300, TimeUnit.SECONDS)
        .readTimeout(240, TimeUnit.SECONDS)
        .retryOnConnectionFailure(true)
        .build()

    @Volatile
    private var ytdlReady = false

    @Volatile
    private var initError: String? = null

    private val updateLatch = CountDownLatch(1)

    @Volatile
    private var updateStatus = "pending"

    init {
        inspectExecutor.execute {
            try {
                YoutubeDL.getInstance().init(context.applicationContext)
                FFmpeg.getInstance().init(context.applicationContext)
                ytdlReady = true
                Log.i(TAG, "youtubedl-android + FFmpeg initialized on device")
                // Defer yt-dlp self-update check so app launch & initial downloads start at 0ms delay.
                updateExecutor.execute {
                    try {
                        Thread.sleep(15_000L)
                        maybeUpdateYtdlp()
                    } catch (_: InterruptedException) {
                        updateLatch.countDown()
                    }
                }
            } catch (e: Exception) {
                initError = e.message ?: "Failed to initialize on-device extractor"
                updateLatch.countDown()
                Log.e(TAG, "youtubedl-android init failed", e)
            }
        }
    }

    @JavascriptInterface
    fun getVersion(): String = BuildConfig.VERSION_NAME

    @JavascriptInterface
    fun getVersionCode(): Int = BuildConfig.VERSION_CODE

    @JavascriptInterface
    fun downloadAndInstallUpdate(apkUrl: String): Boolean = onAppUpdateRequested(apkUrl)

    @JavascriptInterface
    fun getUpdateStateJson(): String = onGetUpdateState()

    @JavascriptInterface
    fun downloadClipFile(downloadUrl: String, filename: String): Boolean =
        onClipDownloadRequested(downloadUrl, filename)

    @JavascriptInterface
    fun getClipboardText(): String {
        return try {
            val cm = context.getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager
            val clip = cm?.primaryClip
            if (clip != null && clip.itemCount > 0) {
                clip.getItemAt(0).coerceToText(context)?.toString().orEmpty()
            } else {
                ""
            }
        } catch (_: Exception) {
            ""
        }
    }

    @JavascriptInterface
    fun monitorRemoteJob(jobId: String, authToken: String, jobTitle: String) {
        val cleanId = jobId.trim()
        if (cleanId.isBlank()) return
        if (activeMonitorJobId == cleanId) return
        val myGen = ++activeMonitorGen
        activeMonitorJobId = cleanId
        val fgTitle = jobTitle.ifBlank { "Clipz AI Studio" }
        remoteMonitorExecutor.execute {
            val pollClient = httpClient.newBuilder()
                .connectTimeout(15, TimeUnit.SECONDS)
                .readTimeout(20, TimeUnit.SECONDS)
                .build()
            try {
                withWakeLock("RemoteJobMonitor", fgTitle) {
                    val maxProg = AtomicInteger(10)
                    val deadline = System.currentTimeMillis() + 20 * 60 * 1000L
                    while (activeMonitorGen == myGen && System.currentTimeMillis() < deadline) {
                        val reqBuilder = Request.Builder().url("$MODAL_BASE_URL/api/jobs/status/$cleanId")
                        if (authToken.isNotBlank()) {
                            reqBuilder.addHeader("Authorization", "Bearer $authToken")
                        }
                        var status = "processing"
                        var pct = maxProg.get()
                        var step = "Processing in background..."
                        try {
                            pollClient.newCall(reqBuilder.build()).execute().use { resp ->
                                if (resp.isSuccessful) {
                                    val j = JSONObject(resp.body?.string().orEmpty())
                                    status = j.optString("status", "processing")
                                    pct = j.optInt("progress", pct)
                                    step = j.optString("current_step", step)
                                    if (status == "processing") {
                                        val safePct = maxProg.updateAndGet { p -> maxOf(p, pct.coerceIn(5, 99)) }
                                        ClipzJobService.startOrUpdate(
                                            context.applicationContext,
                                            fgTitle,
                                            "${safePct}% — $step",
                                            safePct,
                                        )
                                    }
                                }
                            }
                        } catch (_: Exception) {}

                        if (status == "completed") {
                            ClipzJobService.showCompletedNotification(
                                context.applicationContext,
                                "Clips ready!",
                                "Tap to view and download your vertical clips.",
                            )
                            break
                        }
                        if (status == "failed") {
                            ClipzJobService.showCompletedNotification(
                                context.applicationContext,
                                "Clipz job paused",
                                "Open Clipz to review or retry.",
                            )
                            break
                        }
                        try {
                            Thread.sleep(2500L)
                        } catch (_: InterruptedException) {
                            break
                        }
                    }
                }
            } finally {
                if (activeMonitorGen == myGen) {
                    activeMonitorJobId = null
                }
            }
        }
    }

    @JavascriptInterface
    fun stopRemoteJobMonitor() {
        activeMonitorGen++
        activeMonitorJobId = null
    }

    @JavascriptInterface
    fun isReady(): Boolean = ytdlReady

    private fun detectPlatform(url: String): String {
        val u = url.lowercase(Locale.US)
        return when {
            u.contains("youtube.com") || u.contains("youtu.be") -> "YouTube"
            u.contains("tiktok.com") -> "TikTok"
            u.contains("instagram.com") -> "Instagram"
            u.contains("kick.com") -> "Kick"
            u.contains("twitch.tv") -> "Twitch"
            u.contains("x.com") || u.contains("twitter.com") -> "X (Twitter)"
            u.contains("facebook.com") || u.contains("fb.watch") -> "Facebook"
            else -> "Video"
        }
    }

    private fun isYouTube(url: String): Boolean = detectPlatform(url) == "YouTube"

    private fun applyCommonOptions(
        req: YoutubeDLRequest,
        url: String,
        useFallbackJsClient: Boolean = false,
        includeRemoteEjs: Boolean = true,
    ) {
        req.addOption("--no-playlist")
        req.addOption("--no-warnings")
        req.addOption("--no-update")
        req.addOption("--no-part")
        // Force IPv4 so Android mobile/dual-stack networks never stall 20-60s waiting on IPv6 blackholes.
        req.addOption("--force-ipv4")
        req.addOption("--concurrent-fragments", "6")
        req.addOption("--socket-timeout", "12")
        req.addOption("--fragment-retries", "2")
        req.addOption("--retries", "2")

        val ytdlpCacheDir = File(context.cacheDir, "ytdlp_cache")
        if (!ytdlpCacheDir.exists()) {
            ytdlpCacheDir.mkdirs()
        }
        req.addOption("--cache-dir", ytdlpCacheDir.absolutePath)

        if (isYouTube(url)) {
            if (!useFallbackJsClient) {
                // Fast pass: native Android VR / Android / iOS clients resolve streams in ~1-2s without GitHub EJS fetch or QuickJS player decryption.
                req.addOption("--extractor-args", "youtube:player_client=android_vr,android,ios")
            } else {
                // Fallback pass: full web/mweb JS solver only if native clients failed.
                if (includeRemoteEjs) {
                    req.addOption("--remote-components", "ejs:github")
                }
                req.addOption("--extractor-args", "youtube:player_client=mweb,web,tv_simply,android_vr,ios")
            }
        }
    }

    private fun isTransientNetworkError(e: Throwable?): Boolean {
        val text = listOfNotNull(e?.message, e?.cause?.message, e?.javaClass?.simpleName).joinToString(" ").lowercase(Locale.US)
        return text.contains("eai_nodata") ||
            text.contains("android_getaddrinfo") ||
            text.contains("unable to resolve host") ||
            text.contains("timed out") ||
            text.contains("connection reset") ||
            text.contains("broken pipe")
    }

    private fun <T> runWithYouTubeFallback(url: String, block: (useFallbackJsClient: Boolean) -> T): T {
        return try {
            block(false)
        } catch (first: Exception) {
            if (isTransientNetworkError(first)) {
                Log.w(TAG, "Transient network/DNS failure, retrying once: ${cleanYtdlpError(first)}")
                try { Thread.sleep(1500) } catch (_: InterruptedException) {}
                return block(false)
            }
            if (!isYouTube(url)) throw first
            Log.w(TAG, "Fast YouTube client failed (${cleanYtdlpError(first)}); retrying JS fallback client", first)
            emitProgress(9, "Switching to fallback YouTube resolver...")
            awaitFreshExtractor(url)
            block(true)
        }
    }

    private fun buildQualityOptionsArray(): JSONArray {
        return JSONArray().apply {
            put(JSONObject().apply {
                put("id", "best_mp4")
                put("label", "Full HD MP4 (1080p)")
                put("sublabel", "On-device H.264 + AAC · No server proxy")
                put("ext", "mp4")
            })
            put(JSONObject().apply {
                put("id", "720p_mp4")
                put("label", "HD MP4 (720p)")
                put("sublabel", "Fast mobile download · Universal MP4")
                put("ext", "mp4")
            })
            put(JSONObject().apply {
                put("id", "480p_mp4")
                put("label", "Data Saver MP4 (480p)")
                put("sublabel", "Smaller file size")
                put("ext", "mp4")
            })
            put(JSONObject().apply {
                put("id", "audio_mp3")
                put("label", "Audio Only (MP3)")
                put("sublabel", "High quality audio extract")
                put("ext", "mp3")
            })
        }
    }

    /** Fast YouTube metadata lookup via YouTube oEmbed (~300ms instead of 60-120s Python dump-json). */
    private fun fetchYouTubeOEmbedFast(url: String): JSONObject? {
        return try {
            val encoded = URLEncoder.encode(url, "UTF-8")
            val fastClient = httpClient.newBuilder()
                .connectTimeout(4, TimeUnit.SECONDS)
                .readTimeout(5, TimeUnit.SECONDS)
                .build()
            val req = Request.Builder()
                .url("https://www.youtube.com/oembed?url=$encoded&format=json")
                .header("User-Agent", "Mozilla/5.0")
                .build()
            fastClient.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) return null
                val raw = resp.body?.string().orEmpty()
                if (raw.isBlank()) return null
                JSONObject(raw)
            }
        } catch (_: Exception) {
            null
        }
    }

    @JavascriptInterface
    fun inspectYouTube(callbackId: String, url: String) {
        inspectExecutor.execute {
            try {
                val platformName = detectPlatform(url)
                if (isYouTube(url)) {
                    val oembed = fetchYouTubeOEmbedFast(url)
                    if (oembed != null && oembed.optString("title").isNotBlank()) {
                        val payload = JSONObject().apply {
                            put("ok", true)
                            put("native", true)
                            put("url", url)
                            put("platform", "$platformName (On-Device)")
                            put("title", oembed.optString("title", "YouTube Video"))
                            put("uploader", oembed.optString("author_name", ""))
                            put("duration", 0)
                            put("thumbnail", oembed.optString("thumbnail_url", ""))
                            put("options", buildQualityOptionsArray())
                        }
                        resolveJs(callbackId, payload)
                        return@execute
                    }
                }

                ensureReady()
                val info = runWithYouTubeFallback(url) { useAltClient ->
                    val req = YoutubeDLRequest(url)
                    applyCommonOptions(req, url, useAltClient, includeRemoteEjs = false)
                    req.addOption("--skip-download")
                    YoutubeDL.getInstance().getInfo(req)
                }

                val payload = JSONObject().apply {
                    put("ok", true)
                    put("native", true)
                    put("url", url)
                    put("platform", "$platformName (On-Device)")
                    put("title", info.title ?: "$platformName Video")
                    put("uploader", info.uploader ?: "")
                    put("duration", info.duration)
                    put("thumbnail", info.thumbnail ?: "")
                    put("options", buildQualityOptionsArray())
                }
                resolveJs(callbackId, payload)
            } catch (e: Exception) {
                Log.e(TAG, "inspectYouTube failed (update=$updateStatus)", e)
                rejectJs(callbackId, cleanYtdlpError(e))
            }
        }
    }

    private fun isStreamHost(url: String): Boolean {
        val u = url.lowercase(Locale.US)
        return u.contains("twitch.tv") || u.contains("kick.com")
    }

    private fun withWakeLock(tagSuffix: String, jobTitle: String = "Clipz Video Engine", block: () -> Unit) {
        val appCtx = context.applicationContext
        val pm = appCtx.getSystemService(Context.POWER_SERVICE) as? PowerManager
        val wakeLock = try {
            pm?.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "Clipz:$tagSuffix")?.apply {
                setReferenceCounted(false)
                acquire(25 * 60 * 1000L)
            }
        } catch (_: Exception) {
            null
        }
        val wm = appCtx.getSystemService(Context.WIFI_SERVICE) as? WifiManager
        val wifiLock = try {
            @Suppress("DEPRECATION")
            val mode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) WifiManager.WIFI_MODE_FULL_LOW_LATENCY else WifiManager.WIFI_MODE_FULL_HIGH_PERF
            wm?.createWifiLock(mode, "Clipz:$tagSuffix")?.apply {
                setReferenceCounted(false)
                acquire()
            }
        } catch (_: Exception) {
            null
        }
        val jobIndex = activeFgJobs.incrementAndGet()
        if (jobIndex == 1) {
            ClipzJobService.startOrUpdate(appCtx, jobTitle, "Working in background (safe to lock screen)...", 5)
        }
        try {
            block()
        } finally {
            if (activeFgJobs.decrementAndGet() <= 0) {
                ClipzJobService.stop(appCtx)
            }
            try {
                if (wifiLock?.isHeld == true) wifiLock.release()
            } catch (_: Exception) {}
            try {
                if (wakeLock?.isHeld == true) wakeLock.release()
            } catch (_: Exception) {}
        }
    }

    private fun emitMonotonicProgress(maxTracker: AtomicInteger, percent: Int, message: String, fgTitle: String? = null) {
        val clamped = percent.coerceIn(0, 100)
        val monotonic = maxTracker.updateAndGet { prev -> if (clamped > prev) clamped else prev }
        if (fgTitle != null) {
            ClipzJobService.startOrUpdate(context.applicationContext, fgTitle, message, monotonic)
        }
        emitProgress(monotonic, message)
    }

    @JavascriptInterface
    fun downloadYouTube(callbackId: String, url: String, quality: String) {
        downloadMediaWithOptions(callbackId, url, quality, 120)
    }

    @JavascriptInterface
    fun downloadMediaWithOptions(callbackId: String, url: String, quality: String, liveDurationSec: Int) {
        mediaJobExecutor.execute {
            val workDir = File(context.cacheDir, "clipz_dl_${UUID.randomUUID().toString().take(8)}")
            workDir.mkdirs()
            val maxProgress = AtomicInteger(0)
            val fgTitle = "Clipz Downloader"
            val boundedLive = liveDurationSec.coerceIn(20, 600)
            try {
                withWakeLock("DownloadJob", fgTitle) {
                    ensureReady()
                    emitMonotonicProgress(maxProgress, 8, "Resolving video stream on your phone...", fgTitle)
                    val isAudio = quality == "audio_mp3"
                    val outTemplate = File(workDir, "%(title).60s.%(ext)s").absolutePath

                    var isLiveStream = false
                    if (isStreamHost(url)) {
                        try {
                            val probeReq = YoutubeDLRequest(url)
                            applyCommonOptions(probeReq, url, false, includeRemoteEjs = false)
                            probeReq.addOption("--skip-download")
                            val info = YoutubeDL.getInstance().getInfo(probeReq)
                            if (info.duration <= 0) {
                                isLiveStream = true
                            }
                        } catch (_: Exception) {}
                    }

                    runWithYouTubeFallback(url) { useAltClient ->
                        workDir.listFiles()?.forEach { it.deleteRecursively() }
                        val req = YoutubeDLRequest(url)
                        applyCommonOptions(req, url, useAltClient)
                        req.addOption("-o", outTemplate)

                        if (isLiveStream) {
                            emitMonotonicProgress(maxProgress, 12, "Capturing ${boundedLive}s live stream window...", fgTitle)
                            req.addOption("--downloader", "ffmpeg")
                            req.addOption("--downloader-args", "ffmpeg_i:-rw_timeout 15000000 -t $boundedLive")
                        }

                        if (isAudio) {
                            req.addOption("-f", "bestaudio/best")
                            req.addOption("-x")
                            req.addOption("--audio-format", "mp3")
                            req.addOption("--audio-quality", "192K")
                        } else {
                            // True 1080p sharp priority (pre-muxed 1080p MP4 first when available, then 1080p DASH, before 720p fallbacks).
                            val fmt = when (quality) {
                                "480p_mp4" -> "best[height<=480][ext=mp4]/bestvideo[height<=480][vcodec^=avc1]+bestaudio[acodec^=mp4a]/best[height<=480]/best"
                                "720p_mp4" -> "best[height<=720][ext=mp4]/bestvideo[height<=720][vcodec^=avc1]+bestaudio[acodec^=mp4a]/best[height<=720]/best"
                                else -> "best[height=1080][ext=mp4]/bestvideo[height=1080][vcodec^=avc1]+bestaudio[acodec^=mp4a]/bestvideo[height=1080]+bestaudio/best[height<=1080][height>=720][ext=mp4]/bestvideo[height<=1080][height>=720][vcodec^=avc1]+bestaudio[acodec^=mp4a]/bestvideo[height<=1080][height>=720]+bestaudio/best[height<=1080]/best"
                            }
                            req.addOption("-f", fmt)
                            if (isYouTube(url)) {
                                req.addOption("--merge-output-format", "mp4")
                            }
                        }

                        var streamPhase = 0
                        var lastRawPct = -1f
                        YoutubeDL.getInstance().execute(req) { progress, _, _ ->
                            if (progress >= 0f) {
                                if (lastRawPct > 85f && progress < 15f) {
                                    streamPhase = 1
                                }
                                lastRawPct = progress
                                val mapped = if (streamPhase == 0) {
                                    10 + (progress * 0.72f).toInt()
                                } else {
                                    82 + (progress * 0.10f).toInt()
                                }
                                emitMonotonicProgress(maxProgress, mapped, "Downloading on phone (${mapped.coerceIn(10, 92)}%)...", fgTitle)
                            }
                        }
                    }

                    val produced = workDir.listFiles()?.firstOrNull { it.isFile && it.length() > 5_000 }
                        ?: throw IllegalStateException("Download completed without producing a media file.")

                    emitMonotonicProgress(maxProgress, 95, "Saving to Downloads/Clipz...", fgTitle)
                    val ext = produced.extension.lowercase(Locale.US)
                    val mime = when {
                        isAudio || ext == "mp3" -> "audio/mpeg"
                        ext == "mkv" -> "video/x-matroska"
                        ext == "webm" -> "video/webm"
                        else -> "video/mp4"
                    }
                    val (savedName, savedUriStr) = saveToDownloads(produced, mime)
                    emitMonotonicProgress(maxProgress, 100, "Saved to Downloads/Clipz/$savedName", fgTitle)

                    resolveJs(callbackId, JSONObject().apply {
                        put("ok", true)
                        put("filename", savedName)
                        put("saved_to", "Downloads/Clipz/$savedName")
                        put("local_uri", savedUriStr ?: "")
                    })
                }
            } catch (e: Exception) {
                Log.e(TAG, "downloadMedia failed (update=$updateStatus)", e)
                rejectJs(callbackId, cleanYtdlpError(e))
            } finally {
                workDir.deleteRecursively()
            }
        }
    }

    private fun tryFastYouTubeAudioThenSections(
        url: String,
        workDir: File,
        numClips: Int,
        clipDuration: String,
        captionStyle: String,
        aspectRatio: String,
        trackingMode: String,
        burnCaptions: Boolean,
        authToken: String,
        maxProgress: AtomicInteger,
        trimMode: String = "natural",
        subtitleLanguage: String = "auto",
        brandLogoId: String = "",
        brandAccent: String = "",
        motionEffect: String = "kinetics",
        brollMode: String = "off",
        brollTopic: String = "",
        brollId: String = "",
    ): JSONObject? {
        return try {
            // Phase 1: Compact audio-only fetch (~5-18 MB even for a 45-min video!)
            emitMonotonicProgress(maxProgress, 5, "Fetching compact audio track for fast AI analysis...")
            val audioStem = File(workDir, "audio_only.%(ext)s").absolutePath
            runWithYouTubeFallback(url) { useAltClient ->
                workDir.listFiles()?.filter { it.name.startsWith("audio_only") }?.forEach { it.delete() }
                val audioReq = YoutubeDLRequest(url)
                applyCommonOptions(audioReq, url, useAltClient)
                audioReq.addOption("-f", "bestaudio[abr<=64][ext=m4a]/bestaudio[abr<=96][ext=m4a]/bestaudio[ext=m4a]/bestaudio/worst")
                audioReq.addOption("-o", audioStem)
                YoutubeDL.getInstance().execute(audioReq) { progress, _, _ ->
                    if (progress >= 0f) {
                        val pct = 6 + (progress * 0.16f).toInt()
                        emitMonotonicProgress(maxProgress, pct, "Fetching audio track (${progress.toInt()}%)...")
                    }
                }
            }

            val audioFile = workDir.listFiles()
                ?.firstOrNull { it.isFile && it.name.startsWith("audio_only") && it.length() > 8_000 }
                ?: return null

            // Phase 2: Analyze compact audio on Modal (Groq Whisper + LLM picks exact N clip windows!)
            val audioMb = String.format(Locale.US, "%.1f", audioFile.length() / (1024f * 1024f))
            emitMonotonicProgress(maxProgress, 24, "Transcribing audio & finding viral moments ($audioMb MB)...")
            val analyzeBody = MultipartBody.Builder()
                .setType(MultipartBody.FORM)
                .addFormDataPart("file", audioFile.name, audioFile.asRequestBody("audio/mp4".toMediaType()))
                .addFormDataPart("num_clips", numClips.coerceIn(1, 20).toString())
                .addFormDataPart("clip_duration", clipDuration.ifBlank { "auto" })
                .build()
            val analyzeReqBuilder = Request.Builder()
                .url("$MODAL_BASE_URL/api/jobs/analyze-audio")
                .post(analyzeBody)
            if (authToken.isNotBlank()) {
                analyzeReqBuilder.addHeader("Authorization", "Bearer $authToken")
            }

            val analyzedClips: JSONArray = httpClient.newCall(analyzeReqBuilder.build()).execute().use { resp ->
                val raw = resp.body?.string().orEmpty()
                if (!resp.isSuccessful) {
                    Log.w(TAG, "analyze-audio returned ${resp.code}: ${raw.take(180)}")
                    return null
                }
                val j = JSONObject(raw)
                j.optJSONArray("clips") ?: return null
            }
            audioFile.delete()
            if (analyzedClips.length() == 0) return null

            // Phase 3: Download selected clip windows in parallel (3 workers + true 1080p DASH sharpness)
            val totalClips = analyzedClips.length()
            emitMonotonicProgress(maxProgress, 44, "Selected $totalClips clips! Fetching 1080p scenes...", "Clipz AI Studio")
            val downloadedFiles = arrayOfNulls<File>(totalClips)
            val offsetsArray = DoubleArray(totalClips)
            val completedCount = AtomicInteger(0)
            val secPool = Executors.newFixedThreadPool(minOf(3, totalClips).coerceAtLeast(1))
            try {
                val secFutures = (0 until totalClips).map { i ->
                    val clipObj = analyzedClips.getJSONObject(i)
                    val cStart = clipObj.optDouble("startSec", 0.0)
                    val cEnd = clipObj.optDouble("endSec", cStart + 30.0)
                    val padStart = maxOf(0.0, cStart - 1.5)
                    val padEnd = maxOf(padStart + 4.0, cEnd + 1.5)
                    offsetsArray[i] = maxOf(0.0, cStart - padStart)
                    secPool.submit<File?> {
                        val secFile = File(workDir, "section_$i.mp4")
                        val rangeArg = String.format(Locale.US, "*%.2f-%.2f", padStart, padEnd)
                        runWithYouTubeFallback(url) { useAltClient ->
                            if (secFile.exists()) secFile.delete()
                            val secReq = YoutubeDLRequest(url)
                            applyCommonOptions(secReq, url, useAltClient)
                            secReq.addOption(
                                "-f",
                                "best[height=1080][ext=mp4]/bestvideo[height=1080][vcodec^=avc1]+bestaudio[acodec^=mp4a]/bestvideo[height=1080]+bestaudio/best[height<=1080][height>=720][ext=mp4]/bestvideo[height<=1080][height>=720][vcodec^=avc1]+bestaudio[acodec^=mp4a]/bestvideo[height<=1080][height>=720]+bestaudio/best[height<=1080]/best",
                            )
                            secReq.addOption("--download-sections", rangeArg)
                            secReq.addOption("--merge-output-format", "mp4")
                            secReq.addOption("-o", secFile.absolutePath)
                            YoutubeDL.getInstance().execute(secReq, null)
                        }
                        val produced = if (secFile.exists() && secFile.length() > 20_000) {
                            secFile
                        } else {
                            workDir.listFiles()?.firstOrNull { it.isFile && it.name.startsWith("section_$i") && it.length() > 20_000 }
                        }
                        if (produced != null) {
                            val doneN = completedCount.incrementAndGet()
                            val stepPct = 44 + ((doneN * 26) / totalClips)
                            emitMonotonicProgress(maxProgress, stepPct, "Fetched clip $doneN of $totalClips on phone...", "Clipz AI Studio")
                        }
                        produced
                    }
                }
                secFutures.forEachIndexed { idx, fut ->
                    try {
                        downloadedFiles[idx] = fut.get()
                    } catch (secErr: Exception) {
                        Log.w(TAG, "Section $idx download failed: ${secErr.message}")
                    }
                }
            } finally {
                secPool.shutdownNow()
            }

            // Keep any succeeded sections instead of discarding progress when one section hits an edge issue
            val validIndices = (0 until totalClips).filter { downloadedFiles[it] != null }
            if (validIndices.isEmpty()) return null
            val sectionFiles = validIndices.map { downloadedFiles[it]!! }
            val filteredClips = JSONArray()
            val offsetsArr = JSONArray()
            validIndices.forEach { idx ->
                filteredClips.put(analyzedClips.getJSONObject(idx))
                offsetsArr.put(offsetsArray[idx])
            }

            // Phase 4: Upload ONLY those tiny clip cuts to /api/jobs/render-sections (~8-20 MB instead of 288 MB!)
            val totalSecMb = String.format(Locale.US, "%.1f", sectionFiles.sumOf { it.length() } / (1024f * 1024f))
            emitMonotonicProgress(maxProgress, 72, "Sending $totalSecMb MB of selected clips to AI Studio...", "Clipz AI Studio")

            val multiBuilder = MultipartBody.Builder().setType(MultipartBody.FORM)
            sectionFiles.forEachIndexed { idx, f ->
                multiBuilder.addFormDataPart("files", "section_$idx.${f.extension.ifBlank { "mp4" }}", f.asRequestBody("video/mp4".toMediaType()))
            }
            multiBuilder
                .addFormDataPart("clips_json", filteredClips.toString())
                .addFormDataPart("offsets_json", offsetsArr.toString())
                .addFormDataPart("caption_style", captionStyle.ifBlank { "neon" })
                .addFormDataPart("aspect_ratio", aspectRatio.ifBlank { "9:16" })
                .addFormDataPart("tracking_mode", trackingMode.ifBlank { "smart" })
                .addFormDataPart("burn_captions", burnCaptions.toString())
                .addFormDataPart("trim_mode", trimMode.ifBlank { "natural" })
                .addFormDataPart("subtitle_language", subtitleLanguage.ifBlank { "auto" })
                .addFormDataPart("brand_logo_id", brandLogoId)
                .addFormDataPart("brand_accent", brandAccent)
                .addFormDataPart("motion_effect", motionEffect.ifBlank { "kinetics" })
                .addFormDataPart("broll_mode", brollMode.ifBlank { "off" })
                .addFormDataPart("broll_topic", brollTopic)
                .addFormDataPart("broll_id", brollId)

            val renderReqBuilder = Request.Builder()
                .url("$MODAL_BASE_URL/api/jobs/render-sections")
                .post(multiBuilder.build())
            if (authToken.isNotBlank()) {
                renderReqBuilder.addHeader("Authorization", "Bearer $authToken")
            }

            httpClient.newCall(renderReqBuilder.build()).execute().use { resp ->
                val raw = resp.body?.string().orEmpty()
                if (!resp.isSuccessful) {
                    Log.w(TAG, "render-sections failed (${resp.code}): ${raw.take(180)}")
                    return null
                }
                val json = JSONObject(raw)
                json.put("ok", true)
                json.put("fast_sections", true)
                emitMonotonicProgress(maxProgress, 76, "Rendering captioned vertical clips...")
                json
            }
        } catch (e: Exception) {
            Log.w(TAG, "Audio-first section pipeline fell back to full upload: ${e.message}")
            null
        }
    }

    @JavascriptInterface
    fun clipYouTubeOnDevice(
        callbackId: String,
        url: String,
        numClips: Int,
        clipDuration: String,
        captionStyle: String,
        aspectRatio: String,
        trackingMode: String,
        burnCaptions: Boolean,
        authToken: String,
    ) {
        clipMediaWithOptions(
            callbackId,
            url,
            numClips,
            clipDuration,
            captionStyle,
            aspectRatio,
            trackingMode,
            burnCaptions,
            authToken,
            120,
            -1.0,
            -1.0,
        )
    }

    @JavascriptInterface
    fun clipMediaWithExtraJson(callbackId: String, optionsJson: String) {
        val opts = try {
            JSONObject(optionsJson)
        } catch (_: Exception) {
            JSONObject()
        }
        clipMediaCore(
            callbackId = callbackId,
            url = opts.optString("url", ""),
            numClips = opts.optInt("numClips", 3),
            clipDuration = opts.optString("clipDuration", "auto"),
            captionStyle = opts.optString("captionStyle", "neon"),
            aspectRatio = opts.optString("aspectRatio", "9:16"),
            trackingMode = opts.optString("trackingMode", "smart"),
            burnCaptions = opts.optBoolean("burnCaptions", true),
            authToken = opts.optString("authToken", ""),
            liveDurationSec = opts.optInt("liveDurationSec", 120),
            startSec = if (opts.isNull("startSec")) -1.0 else opts.optDouble("startSec", -1.0),
            endSec = if (opts.isNull("endSec")) -1.0 else opts.optDouble("endSec", -1.0),
            trimMode = opts.optString("trimMode", "natural"),
            subtitleLanguage = opts.optString("subtitleLanguage", "auto"),
            brandLogoId = opts.optString("brandLogoId", ""),
            brandAccent = opts.optString("brandAccent", ""),
            motionEffect = opts.optString("motionEffect", "kinetics"),
            brollMode = opts.optString("brollMode", "off"),
            brollTopic = opts.optString("brollTopic", ""),
            brollId = opts.optString("brollId", ""),
        )
    }

    @JavascriptInterface
    fun clipMediaWithOptions(
        callbackId: String,
        url: String,
        numClips: Int,
        clipDuration: String,
        captionStyle: String,
        aspectRatio: String,
        trackingMode: String,
        burnCaptions: Boolean,
        authToken: String,
        liveDurationSec: Int,
        startSec: Double,
        endSec: Double,
    ) {
        clipMediaCore(
            callbackId, url, numClips, clipDuration, captionStyle,
            aspectRatio, trackingMode, burnCaptions, authToken,
            liveDurationSec, startSec, endSec,
        )
    }

    private fun clipMediaCore(
        callbackId: String,
        url: String,
        numClips: Int,
        clipDuration: String,
        captionStyle: String,
        aspectRatio: String,
        trackingMode: String,
        burnCaptions: Boolean,
        authToken: String,
        liveDurationSec: Int,
        startSec: Double,
        endSec: Double,
        trimMode: String = "natural",
        subtitleLanguage: String = "auto",
        brandLogoId: String = "",
        brandAccent: String = "",
        motionEffect: String = "kinetics",
        brollMode: String = "off",
        brollTopic: String = "",
        brollId: String = "",
    ) {
        mediaJobExecutor.execute {
            val workDir = File(context.cacheDir, "clipz_studio_${UUID.randomUUID().toString().take(8)}")
            workDir.mkdirs()
            val maxProgress = AtomicInteger(0)
            val fgTitle = "Clipz AI Studio"
            val boundedLive = liveDurationSec.coerceIn(20, 600)
            try {
                withWakeLock("ClipJob", fgTitle) {
                    ensureReady()

                    var isLiveStream = false
                    var mediaDurationSec = 0
                    if (isStreamHost(url)) {
                        try {
                            val probeReq = YoutubeDLRequest(url)
                            applyCommonOptions(probeReq, url, false, includeRemoteEjs = false)
                            probeReq.addOption("--skip-download")
                            val info = YoutubeDL.getInstance().getInfo(probeReq)
                            mediaDurationSec = info.duration
                            if (mediaDurationSec <= 0) {
                                isLiveStream = true
                            }
                        } catch (_: Exception) {}
                    }

                    // Audio-first section pipeline works for YouTube AND ended Twitch/Kick VODs > 120s (when not clipping a bounded live broadcast)
                    val eligibleAudioFirst = !isLiveStream && startSec < 0 && (isYouTube(url) || (isStreamHost(url) && mediaDurationSec > 120))
                    if (eligibleAudioFirst) {
                        val fastResult = tryFastYouTubeAudioThenSections(
                            url, workDir, numClips, clipDuration, captionStyle,
                            aspectRatio, trackingMode, burnCaptions, authToken, maxProgress,
                            trimMode, subtitleLanguage, brandLogoId, brandAccent,
                            motionEffect, brollMode, brollTopic, brollId,
                        )
                        if (fastResult != null) {
                            resolveJs(callbackId, fastResult)
                            return@withWakeLock
                        }
                        workDir.listFiles()?.forEach { it.deleteRecursively() }
                    }

                    emitMonotonicProgress(maxProgress, 6, if (isLiveStream) "Capturing ${boundedLive}s live stream on phone..." else "Importing 1080p stream on your phone...", fgTitle)
                    val outFile = File(workDir, "video_source.%(ext)s")
                    runWithYouTubeFallback(url) { useAltClient ->
                        workDir.listFiles()?.forEach { it.deleteRecursively() }
                        val req = YoutubeDLRequest(url)
                        applyCommonOptions(req, url, useAltClient)
                        req.addOption(
                            "-f",
                            "best[height=1080][ext=mp4]/bestvideo[height=1080][vcodec^=avc1]+bestaudio[acodec^=mp4a]/bestvideo[height=1080]+bestaudio/best[height<=1080][height>=720][ext=mp4]/bestvideo[height<=1080][height>=720][vcodec^=avc1]+bestaudio[acodec^=mp4a]/bestvideo[height<=1080][height>=720]+bestaudio/best[height<=1080]/best",
                        )
                        if (isLiveStream) {
                            req.addOption("--downloader", "ffmpeg")
                            req.addOption("--downloader-args", "ffmpeg_i:-rw_timeout 15000000 -t $boundedLive")
                        } else if (startSec >= 0 && endSec > startSec + 2.0) {
                            req.addOption("--download-sections", String.format(Locale.US, "*%.2f-%.2f", startSec, endSec))
                        }
                        if (isYouTube(url)) {
                            req.addOption("--merge-output-format", "mp4")
                        }
                        req.addOption("-o", outFile.absolutePath)

                        var streamPhase = 0
                        var lastRawPct = -1f
                        YoutubeDL.getInstance().execute(req) { progress, _, _ ->
                            if (progress >= 0f) {
                                if (lastRawPct > 85f && progress < 15f) {
                                    streamPhase = 1
                                }
                                lastRawPct = progress
                                val pct = if (streamPhase == 0) {
                                    6 + (progress * 0.22f).toInt()
                                } else {
                                    28 + (progress * 0.06f).toInt()
                                }
                                emitMonotonicProgress(maxProgress, pct, "Downloading video on phone (${progress.toInt()}%)...", fgTitle)
                            }
                        }
                    }

                    val mediaFile = workDir.listFiles()?.firstOrNull { it.isFile && it.length() > 20_000 }
                        ?: throw IllegalStateException("Could not download video source on device.")

                    val mb = String.format(Locale.US, "%.1f", mediaFile.length() / (1024f * 1024f))
                    emitMonotonicProgress(maxProgress, 36, "Uploading to Clipz AI studio ($mb MB)...", fgTitle)

                    val ext = mediaFile.extension.lowercase(Locale.US).ifBlank { "mp4" }
                    val uploadName = "source.$ext"
                    val multipart = MultipartBody.Builder()
                        .setType(MultipartBody.FORM)
                        .addFormDataPart("file", uploadName, mediaFile.asRequestBody("video/$ext".toMediaType()))
                        .addFormDataPart("num_clips", numClips.coerceIn(1, 20).toString())
                        .addFormDataPart("clip_duration", clipDuration.ifBlank { "auto" })
                        .addFormDataPart("caption_style", captionStyle.ifBlank { "neon" })
                        .addFormDataPart("aspect_ratio", aspectRatio.ifBlank { "9:16" })
                        .addFormDataPart("tracking_mode", trackingMode.ifBlank { "smart" })
                        .addFormDataPart("burn_captions", burnCaptions.toString())
                        .addFormDataPart("trim_mode", trimMode.ifBlank { "natural" })
                        .addFormDataPart("subtitle_language", subtitleLanguage.ifBlank { "auto" })
                        .addFormDataPart("brand_logo_id", brandLogoId)
                        .addFormDataPart("brand_accent", brandAccent)
                        .addFormDataPart("motion_effect", motionEffect.ifBlank { "kinetics" })
                        .addFormDataPart("broll_mode", brollMode.ifBlank { "off" })
                        .addFormDataPart("broll_topic", brollTopic)
                        .addFormDataPart("broll_id", brollId)
                        .build()

                    val reqBuilder = Request.Builder()
                        .url("$MODAL_BASE_URL/api/upload")
                        .post(multipart)
                    if (authToken.isNotBlank()) {
                        reqBuilder.addHeader("Authorization", "Bearer $authToken")
                    }

                    httpClient.newCall(reqBuilder.build()).execute().use { resp ->
                        val bodyStr = resp.body?.string().orEmpty()
                        if (!resp.isSuccessful) {
                            throw IllegalStateException("Upload to Clipz server failed (${resp.code}): ${bodyStr.take(180)}")
                        }
                        val json = JSONObject(bodyStr)
                        json.put("ok", true)
                        resolveJs(callbackId, json)
                    }
                }
            } catch (e: Exception) {
                Log.e(TAG, "clipYouTubeOnDevice failed (update=$updateStatus)", e)
                rejectJs(callbackId, cleanYtdlpError(e))
            } finally {
                workDir.deleteRecursively()
            }
        }
    }

    @JavascriptInterface
    fun downloadRemoteMedia(callbackId: String, fileUrl: String, filename: String) {
        val parsed = try {
            Uri.parse(fileUrl.trim())
        } catch (_: Exception) {
            rejectJs(callbackId, "Invalid download link.")
            return
        }
        val host = parsed.host?.lowercase(Locale.US).orEmpty()
        val allowedHost = host == "ibeekay1993--clipz-stream-fastapi-app.modal.run" ||
            host.endsWith(".r2.dev") ||
            host.endsWith(".supabase.co")
        if (
            parsed.scheme != "https" ||
            !allowedHost ||
            (parsed.port != -1 && parsed.port != 443) ||
            parsed.userInfo != null
        ) {
            rejectJs(callbackId, "Unsupported download host.")
            return
        }

        mediaJobExecutor.execute {
            val workDir = File(context.cacheDir, "clipz_remote_${UUID.randomUUID().toString().take(8)}")
            workDir.mkdirs()
            val maxProgress = AtomicInteger(0)
            val fgTitle = "Clipz Downloader"
            try {
                withWakeLock("RemoteDownloadJob", fgTitle) {
                    emitMonotonicProgress(maxProgress, 12, "Connecting to Clipz media server...", fgTitle)

                    val rawClean = filename
                        .substringAfterLast('/')
                        .replace(Regex("[^a-zA-Z0-9._-]"), "_")
                        .ifBlank { "clipz_video.mp4" }
                    val req = Request.Builder().url(fileUrl.trim()).build()
                    val stageFile = File(workDir, rawClean)

                    httpClient.newCall(req).execute().use { resp ->
                        if (!resp.isSuccessful) {
                            throw IllegalStateException("Download failed (${resp.code}). Please try again.")
                        }
                        val body = resp.body ?: throw IllegalStateException("Server returned an empty file.")
                        val totalBytes = body.contentLength()
                        var downloaded = 0L
                        var lastEmitMs = 0L
                        var lastPct = 12
                        val buf = ByteArray(64 * 1024)

                        body.byteStream().use { input ->
                            FileOutputStream(stageFile).use { output ->
                                while (true) {
                                    val n = input.read(buf)
                                    if (n == -1) break
                                    output.write(buf, 0, n)
                                    downloaded += n
                                    val nowMs = System.currentTimeMillis()
                                    val pct = if (totalBytes > 0L) {
                                        (12 + ((downloaded.toDouble() / totalBytes.toDouble()) * 80.0).toInt()).coerceIn(12, 92)
                                    } else {
                                        (12 + ((downloaded / (256 * 1024L)).toInt() * 3)).coerceIn(12, 90)
                                    }
                                    if (pct > lastPct || nowMs - lastEmitMs >= 250L) {
                                        lastPct = maxOf(lastPct, pct)
                                        lastEmitMs = nowMs
                                        val dlMb = String.format(Locale.US, "%.1f", downloaded / (1024f * 1024f))
                                        val msg = if (totalBytes > 0L) {
                                            val totalMb = String.format(Locale.US, "%.1f", totalBytes / (1024f * 1024f))
                                            "Downloading (${lastPct}% — $dlMb / $totalMb MB)..."
                                        } else {
                                            "Downloading ($dlMb MB)..."
                                        }
                                        emitMonotonicProgress(maxProgress, lastPct, msg, fgTitle)
                                    }
                                }
                            }
                        }
                    }

                    if (!stageFile.exists() || stageFile.length() < 1024L) {
                        throw IllegalStateException("Downloaded file was empty or incomplete.")
                    }

                    emitMonotonicProgress(maxProgress, 95, "Saving to Downloads/Clipz...", fgTitle)
                    val ext = stageFile.extension.lowercase(Locale.US)
                    val mime = when {
                        ext == "mp3" -> "audio/mpeg"
                        ext == "mkv" -> "video/x-matroska"
                        ext == "webm" -> "video/webm"
                        else -> "video/mp4"
                    }
                    val (savedName, savedUriStr) = saveToDownloads(stageFile, mime)
                    emitMonotonicProgress(maxProgress, 100, "Saved to Downloads/Clipz/$savedName", fgTitle)

                    resolveJs(callbackId, JSONObject().apply {
                        put("ok", true)
                        put("filename", savedName)
                        put("saved_to", "Downloads/Clipz/$savedName")
                        put("local_uri", savedUriStr ?: "")
                    })
                }
            } catch (e: Exception) {
                Log.e(TAG, "downloadRemoteMedia failed", e)
                rejectJs(callbackId, cleanYtdlpError(e))
            } finally {
                workDir.deleteRecursively()
            }
        }
    }

    /** Download (with local cache) and launch Android native FileProvider Share sheet so actual MP4 opens in TikTok, X, Shorts, WhatsApp, etc. */
    @JavascriptInterface
    fun shareVideoFile(callbackId: String, videoUrl: String, title: String, caption: String, targetApp: String) {
        inspectExecutor.execute {
            var tmpFile: File? = null
            try {
                if (videoUrl.isBlank()) throw IllegalArgumentException("Missing clip URL.")
                val shareDir = prepareShareDir()

                val urlHash = sha256Short(videoUrl)
                val safeName = title.replace(Regex("[^a-zA-Z0-9_-]+"), "_").trim('_').take(40).ifBlank { "clipz_video" }
                val ext = if (title.endsWith(".mp3", ignoreCase = true) || videoUrl.contains(".mp3", ignoreCase = true)) "mp3" else "mp4"
                val mime = if (ext == "mp3") "audio/mpeg" else "video/mp4"
                val cachedFile = File(shareDir, "${safeName}_$urlHash.$ext")

                if (!cachedFile.exists() || cachedFile.length() < 5_000) {
                    emitProgress(15, "Preparing ${ext.uppercase(Locale.US)} file for sharing...")
                    val stageFile = File(shareDir, "tmp_${urlHash}_${UUID.randomUUID().toString().take(6)}.$ext")
                    tmpFile = stageFile
                    val dlReq = Request.Builder().url(videoUrl).build()
                    httpClient.newCall(dlReq).execute().use { resp ->
                        if (!resp.isSuccessful) throw IllegalStateException("Could not fetch video (${resp.code}).")
                        val body = resp.body ?: throw IllegalStateException("Empty video response.")
                        val totalBytes = body.contentLength()
                        var downloaded = 0L
                        var lastPct = 15
                        var lastEmitMs = 0L
                        body.byteStream().use { input ->
                            FileOutputStream(stageFile).use { output ->
                                val buf = ByteArray(64 * 1024)
                                var read: Int
                                while (input.read(buf).also { read = it } != -1) {
                                    output.write(buf, 0, read)
                                    downloaded += read
                                    val nowMs = System.currentTimeMillis()
                                    val pct = if (totalBytes > 0L) {
                                        (15 + ((downloaded.toDouble() / totalBytes.toDouble()) * 80.0).toInt()).coerceIn(15, 95)
                                    } else {
                                        (15 + ((downloaded / (256 * 1024L)).toInt() * 3)).coerceIn(15, 92)
                                    }
                                    if (pct > lastPct || nowMs - lastEmitMs >= 200L) {
                                        lastPct = maxOf(lastPct, pct)
                                        lastEmitMs = nowMs
                                        emitProgress(lastPct, "Preparing ${ext.uppercase(Locale.US)} ($lastPct%)...")
                                    }
                                }
                            }
                        }
                    }
                    if (cachedFile.exists()) cachedFile.delete()
                    stageFile.renameTo(cachedFile)
                } else {
                    emitProgress(95, "Opening app with cached ${ext.uppercase(Locale.US)}...")
                }

                emitProgress(100, "Opening share menu...")
                val shareUri = FileProvider.getUriForFile(context, "${BuildConfig.APPLICATION_ID}.fileprovider", cachedFile)
                launchAndroidShareIntent(shareUri, mime, title, caption, targetApp)
                resolveJs(callbackId, JSONObject().apply { put("ok", true) })
            } catch (e: Exception) {
                Log.e(TAG, "shareVideoFile failed", e)
                rejectJs(callbackId, cleanYtdlpError(e))
            } finally {
                try {
                    if (tmpFile?.exists() == true) tmpFile?.delete()
                } catch (_: Exception) {}
            }
        }
    }

    /** Share a video just saved into MediaStore Downloads/Clipz cleanly via native Android share sheet. */
    @JavascriptInterface
    fun shareLocalUri(callbackId: String, uriStr: String, title: String, targetApp: String) {
        shareLocalUriWithCaption(callbackId, uriStr, title, "", targetApp)
    }

    @JavascriptInterface
    fun shareLocalUriWithCaption(callbackId: String, uriStr: String, title: String, caption: String, targetApp: String) {
        inspectExecutor.execute {
            try {
                if (uriStr.isBlank()) throw IllegalArgumentException("No saved file path available.")
                val isMp3 = title.endsWith(".mp3", ignoreCase = true)
                val ext = if (isMp3) "mp3" else "mp4"
                val mime = if (isMp3) "audio/mpeg" else "video/mp4"
                val shareUri = resolveShareableFileProviderUri(uriStr, title, ext)
                launchAndroidShareIntent(shareUri, mime, title, caption.ifBlank { title }, targetApp)
                resolveJs(callbackId, JSONObject().apply { put("ok", true) })
            } catch (e: Exception) {
                Log.e(TAG, "shareLocalUriWithCaption failed", e)
                rejectJs(callbackId, cleanYtdlpError(e))
            }
        }
    }

    private fun prepareShareDir(): File {
        val shareDir = File(context.cacheDir, "shared_clips").apply { mkdirs() }
        val cutoff = System.currentTimeMillis() - 2 * 3600 * 1000L
        shareDir.listFiles()?.filter { it.lastModified() < cutoff }?.forEach { it.delete() }
        return shareDir
    }

    /** Convert MediaStore Downloads URIs into FileProvider URIs so TikTok, X, and YouTube always receive read permission cleanly. */
    private fun resolveShareableFileProviderUri(uriStr: String, title: String, ext: String): Uri {
        val fpAuthority = "${BuildConfig.APPLICATION_ID}.fileprovider"
        if (!uriStr.startsWith("content://")) {
            val f = File(uriStr)
            if (!f.exists()) throw IllegalStateException("Saved file could not be found.")
            return FileProvider.getUriForFile(context, fpAuthority, f)
        }
        val parsed = Uri.parse(uriStr)
        if (parsed.authority == fpAuthority) return parsed

        val shareDir = prepareShareDir()
        val key = sha256Short(uriStr)
        val safeTitle = title.replace(Regex("[^a-zA-Z0-9_-]+"), "_").trim('_').take(36).ifBlank { "clipz_video" }
        val cachedFile = File(shareDir, "local_${safeTitle}_$key.$ext")
        if (!cachedFile.exists() || cachedFile.length() < 1024L) {
            val tmpFile = File(shareDir, "tmp_local_${key}_${UUID.randomUUID().toString().take(6)}.$ext")
            try {
                context.contentResolver.openInputStream(parsed)?.use { input ->
                    FileOutputStream(tmpFile).use { output -> input.copyTo(output) }
                } ?: throw IllegalStateException("Could not open saved file for sharing.")
                if (cachedFile.exists()) cachedFile.delete()
                tmpFile.renameTo(cachedFile)
            } finally {
                if (tmpFile.exists()) tmpFile.delete()
            }
        }
        return FileProvider.getUriForFile(context, fpAuthority, cachedFile)
    }

    private fun launchAndroidShareIntent(uri: Uri, mimeType: String, title: String, caption: String, targetApp: String) {
        val shareText = caption.ifBlank { title }
        mainHandler.post {
            try {
                if (shareText.isNotBlank()) {
                    val cm = context.getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager
                    cm?.setPrimaryClip(ClipData.newPlainText("Clipz caption", shareText))
                }

                val sendIntent = Intent(Intent.ACTION_SEND).apply {
                    type = mimeType
                    clipData = ClipData.newRawUri("Clipz media", uri)
                    putExtra(Intent.EXTRA_STREAM, uri)
                    if (shareText.isNotBlank()) {
                        putExtra(Intent.EXTRA_TEXT, shareText)
                        putExtra(Intent.EXTRA_SUBJECT, title)
                    }
                    addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                }

                val normalizedTarget = targetApp.trim().lowercase(Locale.US)
                val targetPackages = when (normalizedTarget) {
                    "tiktok" -> listOf("com.zhiliaoapp.musically", "com.ss.android.ugc.trill", "com.ss.android.ugc.aweme", "com.zhiliaoapp.musically.go")
                    "x", "twitter" -> listOf("com.twitter.android")
                    "youtube", "shorts" -> listOf("com.google.android.youtube")
                    "instagram" -> listOf("com.instagram.android")
                    "whatsapp" -> listOf("com.whatsapp")
                    else -> emptyList()
                }
                val pm = context.packageManager
                val matchedPkg = targetPackages.firstOrNull { pkg ->
                    val probe = Intent(sendIntent).setPackage(pkg)
                    probe.resolveActivity(pm) != null
                }

                var openedDirect = false
                if (matchedPkg != null) {
                    try {
                        context.grantUriPermission(matchedPkg, uri, Intent.FLAG_GRANT_READ_URI_PERMISSION)
                    } catch (_: Exception) {}
                    try {
                        if (shareText.isNotBlank()) {
                            Toast.makeText(context, "Opening app — caption copied to clipboard!", Toast.LENGTH_SHORT).show()
                        }
                        val directIntent = Intent(sendIntent).apply {
                            setPackage(matchedPkg)
                            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_GRANT_READ_URI_PERMISSION)
                        }
                        context.startActivity(directIntent)
                        openedDirect = true
                    } catch (directErr: Exception) {
                        Log.w(TAG, "Direct launch failed for $matchedPkg; opening system chooser", directErr)
                    }
                }

                if (!openedDirect) {
                    if (normalizedTarget.isNotBlank()) {
                        val label = when (normalizedTarget) {
                            "tiktok" -> "TikTok"
                            "x", "twitter" -> "X"
                            "youtube", "shorts" -> "YouTube"
                            else -> targetApp
                        }
                        Toast.makeText(context, "$label app not detected — choose an app to share", Toast.LENGTH_SHORT).show()
                    } else if (shareText.isNotBlank()) {
                        Toast.makeText(context, "Caption copied — pick an app to post!", Toast.LENGTH_SHORT).show()
                    }
                    val chooser = Intent.createChooser(sendIntent, "Share via").apply {
                        addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_GRANT_READ_URI_PERMISSION)
                    }
                    context.startActivity(chooser)
                }
            } catch (e: Exception) {
                Log.e(TAG, "launchAndroidShareIntent failed", e)
                Toast.makeText(context, "Could not open phone share menu.", Toast.LENGTH_LONG).show()
            }
        }
    }

    private fun maybeUpdateYtdlp() {
        val app = context.applicationContext
        val prefs = app.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val lastCheckMs = prefs.getLong(KEY_LAST_YTDLP_CHECK, 0L)
        val now = System.currentTimeMillis()
        if (now - lastCheckMs < 12 * 3600 * 1000L) {
            updateStatus = "cached"
            updateLatch.countDown()
            return
        }
        // Never overwrite yt-dlp binaries while user-triggered downloads or clip jobs are running.
        if (activeFgJobs.get() > 0) {
            updateStatus = "deferred_busy"
            updateLatch.countDown()
            return
        }
        try {
            for (channel in listOf(YoutubeDL.UpdateChannel.NIGHTLY, YoutubeDL.UpdateChannel.STABLE)) {
                try {
                    val status = YoutubeDL.getInstance().updateYoutubeDL(app, channel)
                    updateStatus = "$channel:$status"
                    prefs.edit().putLong(KEY_LAST_YTDLP_CHECK, System.currentTimeMillis()).apply()
                    Log.i(TAG, "yt-dlp update via $channel -> $status, version ${YoutubeDL.getInstance().version(app)}")
                    break
                } catch (e: Exception) {
                    updateStatus = "failed:${e.message ?: e.javaClass.simpleName}"
                    Log.w(TAG, "yt-dlp update via $channel failed", e)
                }
            }
        } finally {
            updateLatch.countDown()
        }
    }

    /** Only wait briefly for background extractor update during fallback retries. */
    private fun awaitFreshExtractor(url: String) {
        if (isYouTube(url)) {
            updateLatch.await(3, TimeUnit.SECONDS)
        }
    }

    /** yt-dlp prints warnings and the real failure together; never return blank so the UI always sees the real cause. */
    private fun cleanYtdlpError(error: Throwable?): String {
        val rawParts = listOfNotNull(error?.message, error?.cause?.message)
        val lines = rawParts
            .flatMap { it.lines() }
            .map { it.trim() }
            .filter { it.isNotBlank() }

        val errorLine = lines
            .filter { it.startsWith("ERROR:") }
            .map { it.removePrefix("ERROR:").trim() }
            .lastOrNull { it.isNotBlank() }

        val otherLine = lines
            .lastOrNull { !it.startsWith("WARNING:") && !it.equals("ERROR:", ignoreCase = true) }

        val line = (errorLine ?: otherLine)?.takeIf { it.isNotBlank() }
            ?: when (error) {
                is java.net.SocketTimeoutException -> "Connection timed out while loading the video. Check your internet and retry."
                is java.net.UnknownHostException -> "Could not reach the network. Check your internet connection and retry."
                is javax.net.ssl.SSLException -> "Secure connection failed. Check your network/date and retry."
                else -> "On-device extraction failed (${error?.javaClass?.simpleName ?: "unknown"}). Try again or upload the file."
            }

        return when {
            line.contains("android_getaddrinfo", true) || line.contains("EAI_NODATA", true) || line.contains("Unable to resolve host", true) ->
                "Network DNS error (screen lock or Wi-Fi switch). Keep your connection steady and tap Retry."
            line.contains("not currently live", true) || line.contains("is offline", true) ->
                "This channel is offline right now. Paste a live stream while broadcasting or a saved VOD replay link."
            line.contains("comfortable for some audiences", true) || line.contains("Log in for access", true) ->
                "This TikTok post is age/audience-restricted and requires login — only public unrestricted posts can be fetched."
            line.contains("Postprocessing: Conversion failed", true) ->
                "Could not convert this stream format on the phone. Try another link or upload the video file directly."
            line.contains("Sign in to confirm", true) || line.contains("not a bot", true) ->
                "YouTube asked for verification on this video. Try again later or upload the file."
            line.contains("JavaScript runtime", true) || line.contains("challenge", true) || line.contains("n challenge", true) ->
                "YouTube JS challenge failed. Check your internet so Clipz can refresh yt-dlp, then retry."
            line.contains("Requested format is not available", true) ->
                "No compatible video format was found for this link. Try another quality or upload the file."
            line.contains("Private video", true) || line.contains("login", true) ->
                "This video is private or needs login."
            line.contains("No space left", true) ->
                "Your phone is low on storage space. Free some space and try again."
            line.contains("HTTP Error 403", true) || line.contains("Forbidden", true) ->
                "YouTube temporarily rejected this stream (403). Retry in a moment or upload the file."
            line.contains("HTTP Error 429", true) || line.contains("Too Many Requests", true) ->
                "Too many requests to YouTube right now. Wait a minute and retry."
            else -> line.take(180)
        }
    }

    private fun ensureReady() {
        var waited = 0
        while (!ytdlReady && initError == null && waited < 15_000) {
            Thread.sleep(200)
            waited += 200
        }
        if (!ytdlReady) {
            throw IllegalStateException(initError ?: "On-device video engine is still starting. Try again in a moment.")
        }
    }

    private fun saveToDownloads(source: File, mimeType: String): Pair<String, String?> {
        val cleanName = source.name.replace(Regex("[^a-zA-Z0-9._-]"), "_")
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            val values = ContentValues().apply {
                put(MediaStore.Downloads.DISPLAY_NAME, cleanName)
                put(MediaStore.Downloads.MIME_TYPE, mimeType)
                put(MediaStore.Downloads.RELATIVE_PATH, "${Environment.DIRECTORY_DOWNLOADS}/Clipz")
                put(MediaStore.Downloads.IS_PENDING, 1)
            }
            val resolver = context.contentResolver
            val uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
                ?: throw IllegalStateException("Could not create file in Downloads.")
            try {
                resolver.openOutputStream(uri)?.use { out ->
                    FileInputStream(source).use { inp -> inp.copyTo(out) }
                } ?: throw IllegalStateException("Could not open Downloads output stream.")
                values.clear()
                values.put(MediaStore.Downloads.IS_PENDING, 0)
                resolver.update(uri, values, null, null)
                return Pair(cleanName, uri.toString())
            } catch (writeErr: Exception) {
                try {
                    resolver.delete(uri, null, null)
                } catch (_: Exception) {}
                throw writeErr
            }
        } else {
            @Suppress("DEPRECATION")
            val dir = File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), "Clipz")
            dir.mkdirs()
            val dest = File(dir, cleanName)
            source.copyTo(dest, overwrite = true)
            return Pair(cleanName, dest.absolutePath)
        }
    }

    private fun sha256Short(text: String): String {
        val bytes = MessageDigest.getInstance("SHA-256").digest(text.toByteArray())
        return bytes.take(6).joinToString("") { "%02x".format(it) }
    }

    private fun emitProgress(percent: Int, message: String) {
        val safeMsg = JSONObject.quote(message)
        mainHandler.post {
            webView.evaluateJavascript(
                "window.__clipzNativeProgress && window.__clipzNativeProgress($percent, $safeMsg);",
                null,
            )
        }
    }

    private fun resolveJs(callbackId: String, payload: JSONObject) {
        val safeId = JSONObject.quote(callbackId)
        val safeJson = JSONObject.quote(payload.toString())
        mainHandler.post {
            webView.evaluateJavascript(
                "window.__clipzNativeResolve && window.__clipzNativeResolve($safeId, $safeJson);",
                null,
            )
        }
    }

    private fun rejectJs(callbackId: String, error: String) {
        val safeId = JSONObject.quote(callbackId)
        val safeErr = JSONObject.quote(error)
        mainHandler.post {
            webView.evaluateJavascript(
                "window.__clipzNativeReject && window.__clipzNativeReject($safeId, $safeErr);",
                null,
            )
        }
    }

    companion object {
        private const val TAG = "ClipzNativeBridge"
        private const val MODAL_BASE_URL = "https://ibeekay1993--clipz-stream-fastapi-app.modal.run"
        private const val PREFS_NAME = "clipz_ytdl_prefs"
        private const val KEY_LAST_YTDLP_CHECK = "last_ytdlp_check_ms"
    }
}
