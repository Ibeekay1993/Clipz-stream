package com.example

import android.content.ContentValues
import android.content.Context
import android.os.Build
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.provider.MediaStore
import android.util.Log
import android.webkit.JavascriptInterface
import android.webkit.WebView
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
import java.util.UUID
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

class ClipzNativeBridge(
    private val context: Context,
    private val webView: WebView,
    private val onAppUpdateRequested: (String) -> Boolean,
) {
    private val mainHandler = Handler(Looper.getMainLooper())
    private val executor = Executors.newCachedThreadPool()
    private val httpClient = OkHttpClient.Builder()
        .connectTimeout(30, TimeUnit.SECONDS)
        .writeTimeout(300, TimeUnit.SECONDS)
        .readTimeout(180, TimeUnit.SECONDS)
        .build()

    @Volatile
    private var ytdlReady = false

    @Volatile
    private var initError: String? = null

    // Released once the yt-dlp self-update attempt has finished (success or failure).
    private val updateLatch = CountDownLatch(1)

    @Volatile
    private var updateStatus = "pending"

    init {
        executor.execute {
            try {
                YoutubeDL.getInstance().init(context.applicationContext)
                FFmpeg.getInstance().init(context.applicationContext)
                ytdlReady = true
                Log.i(TAG, "youtubedl-android + FFmpeg initialized on device")
                updateYtdlp()
            } catch (e: Exception) {
                initError = e.message ?: "Failed to initialize on-device extractor"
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
    fun getClipboardText(): String {
        return try {
            val cm = context.getSystemService(Context.CLIPBOARD_SERVICE) as? android.content.ClipboardManager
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
    fun isReady(): Boolean = ytdlReady

    private fun detectPlatform(url: String): String {
        val u = url.lowercase()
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

    private fun applyCommonOptions(req: YoutubeDLRequest, url: String, useAltClient: Boolean = false) {
        req.addOption("--no-playlist")
        req.addOption("--no-warnings")
        req.addOption("--no-update")
        req.addOption("--socket-timeout", "25")
        req.addOption("--retries", "3")

        val ytdlpCacheDir = File(context.cacheDir, "ytdlp_cache")
        if (!ytdlpCacheDir.exists()) {
            ytdlpCacheDir.mkdirs()
        }
        req.addOption("--cache-dir", ytdlpCacheDir.absolutePath)

        // youtubedl-android 0.18.1 already injects --js-runtimes quickjs:<binDir>/libqjs.so
        // inside YoutubeDL.executeImpl(); enable remote EJS solver scripts for YouTube.
        if (isYouTube(url)) {
            req.addOption("--remote-components", "ejs:github")
            if (useAltClient) {
                req.addOption("--extractor-args", "youtube:player_client=android_vr,android,ios,mweb,web")
            }
        }
    }

    private fun <T> runWithYouTubeFallback(url: String, block: (useAltClient: Boolean) -> T): T {
        return try {
            block(false)
        } catch (first: Exception) {
            if (!isYouTube(url)) throw first
            Log.w(TAG, "Primary YouTube extraction failed (${cleanYtdlpError(first)}); retrying with alt player_client", first)
            block(true)
        }
    }

    @JavascriptInterface
    fun inspectYouTube(callbackId: String, url: String) {
        executor.execute {
            try {
                ensureReady()
                awaitFreshExtractor(url)
                val info = runWithYouTubeFallback(url) { useAltClient ->
                    val req = YoutubeDLRequest(url)
                    applyCommonOptions(req, url, useAltClient)
                    req.addOption("--skip-download")
                    YoutubeDL.getInstance().getInfo(req)
                }
                val platformName = detectPlatform(url)

                val options = JSONArray().apply {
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

                val payload = JSONObject().apply {
                    put("ok", true)
                    put("native", true)
                    put("url", url)
                    put("platform", "$platformName (On-Device)")
                    put("title", info.title ?: "$platformName Video")
                    put("uploader", info.uploader ?: "")
                    put("duration", info.duration)
                    put("thumbnail", info.thumbnail ?: "")
                    put("options", options)
                }
                resolveJs(callbackId, payload)
            } catch (e: Exception) {
                Log.e(TAG, "inspectYouTube failed (update=$updateStatus)", e)
                rejectJs(callbackId, cleanYtdlpError(e))
            }
        }
    }

    @JavascriptInterface
    fun downloadYouTube(callbackId: String, url: String, quality: String) {
        executor.execute {
            val workDir = File(context.cacheDir, "clipz_dl_${UUID.randomUUID().toString().take(8)}")
            workDir.mkdirs()
            try {
                ensureReady()
                awaitFreshExtractor(url)
                emitProgress(10, "Resolving video stream on your phone...")
                val isAudio = quality == "audio_mp3"
                val outTemplate = File(workDir, "%(title).60s.%(ext)s").absolutePath

                runWithYouTubeFallback(url) { useAltClient ->
                    workDir.listFiles()?.forEach { it.deleteRecursively() }
                    if (useAltClient) {
                        emitProgress(12, "Retrying with mobile YouTube client...")
                    }
                    val req = YoutubeDLRequest(url)
                    applyCommonOptions(req, url, useAltClient)
                    req.addOption("-o", outTemplate)

                    if (isAudio) {
                        req.addOption("-f", "bestaudio/best")
                        req.addOption("-x")
                        req.addOption("--audio-format", "mp3")
                        req.addOption("--audio-quality", "192K")
                    } else {
                        val fmt = when (quality) {
                            "480p_mp4" -> "bestvideo[height<=480][vcodec^=avc1]+bestaudio[acodec^=mp4a]/best[height<=480][ext=mp4]/best[height<=480]/best"
                            "720p_mp4" -> "bestvideo[height<=720][vcodec^=avc1]+bestaudio[acodec^=mp4a]/best[height<=720][ext=mp4]/best[height<=720]/best"
                            else -> "bestvideo[height<=1080][vcodec^=avc1]+bestaudio[acodec^=mp4a]/best[height<=1080][ext=mp4]/best[height<=1080]/best"
                        }
                        req.addOption("-f", fmt)
                        req.addOption("--merge-output-format", "mp4")
                    }

                    YoutubeDL.getInstance().execute(req) { progress, _, _ ->
                        if (progress >= 0f) {
                            emitProgress(10 + (progress * 0.8f).toInt(), "Downloading on phone (${progress.toInt()}%)...")
                        }
                    }
                }

                val produced = workDir.listFiles()?.firstOrNull { it.isFile && it.length() > 10_000 }
                    ?: throw IllegalStateException("Download completed without producing a media file.")

                emitProgress(95, "Saving to Downloads/Clipz...")
                val mime = if (isAudio) "audio/mpeg" else "video/mp4"
                val savedName = saveToDownloads(produced, mime)
                emitProgress(100, "Saved to Downloads/Clipz/$savedName")

                resolveJs(callbackId, JSONObject().apply {
                    put("ok", true)
                    put("filename", savedName)
                    put("saved_to", "Downloads/Clipz/$savedName")
                })
            } catch (e: Exception) {
                Log.e(TAG, "downloadYouTube failed (update=$updateStatus)", e)
                rejectJs(callbackId, cleanYtdlpError(e))
            } finally {
                workDir.deleteRecursively()
            }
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
        executor.execute {
            val workDir = File(context.cacheDir, "clipz_studio_${UUID.randomUUID().toString().take(8)}")
            workDir.mkdirs()
            try {
                ensureReady()
                awaitFreshExtractor(url)
                emitProgress(6, "Fetching video on your phone (zero server blocks)...")

                val outFile = File(workDir, "youtube_source.mp4")
                runWithYouTubeFallback(url) { useAltClient ->
                    workDir.listFiles()?.forEach { it.deleteRecursively() }
                    if (useAltClient) {
                        emitProgress(8, "Retrying with mobile YouTube client...")
                    }
                    val req = YoutubeDLRequest(url)
                    applyCommonOptions(req, url, useAltClient)
                    req.addOption(
                        "-f",
                        "bestvideo[height<=720][vcodec^=avc1]+bestaudio[acodec^=mp4a]/best[height<=720][ext=mp4]/best[height<=720]/best",
                    )
                    req.addOption("--merge-output-format", "mp4")
                    req.addOption("-o", outFile.absolutePath)

                    YoutubeDL.getInstance().execute(req) { progress, _, _ ->
                        if (progress >= 0f) {
                            val pct = 6 + (progress * 0.28f).toInt()
                            emitProgress(pct, "Downloading on phone (${progress.toInt()}%)...")
                        }
                    }
                }

                val mediaFile = if (outFile.exists() && outFile.length() > 20_000) {
                    outFile
                } else {
                    workDir.listFiles()?.firstOrNull { it.isFile && it.length() > 20_000 }
                        ?: throw IllegalStateException("Could not download YouTube source on device.")
                }

                emitProgress(36, "Uploading to Clipz AI studio (${mediaFile.length() / (1024 * 1024)} MB)...")

                val multipart = MultipartBody.Builder()
                    .setType(MultipartBody.FORM)
                    .addFormDataPart(
                        "file",
                        mediaFile.name,
                        mediaFile.asRequestBody("video/mp4".toMediaType()),
                    )
                    .addFormDataPart("num_clips", numClips.coerceIn(1, 20).toString())
                    .addFormDataPart("clip_duration", clipDuration.ifBlank { "auto" })
                    .addFormDataPart("caption_style", captionStyle.ifBlank { "neon" })
                    .addFormDataPart("aspect_ratio", aspectRatio.ifBlank { "9:16" })
                    .addFormDataPart("tracking_mode", trackingMode.ifBlank { "smart" })
                    .addFormDataPart("burn_captions", burnCaptions.toString())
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
            } catch (e: Exception) {
                Log.e(TAG, "clipYouTubeOnDevice failed (update=$updateStatus)", e)
                rejectJs(callbackId, cleanYtdlpError(e))
            } finally {
                workDir.deleteRecursively()
            }
        }
    }

    private fun updateYtdlp() {
        val app = context.applicationContext
        try {
            for (channel in listOf(YoutubeDL.UpdateChannel.NIGHTLY, YoutubeDL.UpdateChannel.STABLE)) {
                try {
                    val status = YoutubeDL.getInstance().updateYoutubeDL(app, channel)
                    updateStatus = "$channel:$status"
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

    /** YouTube breaks often, so wait (bounded) for the self-update before using the extractor on it. */
    private fun awaitFreshExtractor(url: String) {
        if (isYouTube(url)) {
            updateLatch.await(30, TimeUnit.SECONDS)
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
                is java.net.UnknownHostException -> "No internet connection or could not reach the video host."
                is javax.net.ssl.SSLException -> "Secure connection failed. Check your network/date and retry."
                else -> "On-device extraction failed (${error?.javaClass?.simpleName ?: "unknown"}). Try again or upload the file."
            }

        return when {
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

    private fun saveToDownloads(source: File, mimeType: String): String {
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
            resolver.openOutputStream(uri)?.use { out ->
                FileInputStream(source).use { inp -> inp.copyTo(out) }
            }
            values.clear()
            values.put(MediaStore.Downloads.IS_PENDING, 0)
            resolver.update(uri, values, null, null)
            return cleanName
        } else {
            @Suppress("DEPRECATION")
            val dir = File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), "Clipz")
            dir.mkdirs()
            val dest = File(dir, cleanName)
            source.copyTo(dest, overwrite = true)
            return cleanName
        }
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
    }
}
