// Clipz Android Native Bridge (connects web UI to on-device youtubedl-android inside the Clipz APK)
(() => {
    const pending = new Map();
    let progressHandler = null;
    let seq = 0;

    window.__clipzNativeResolve = (id, jsonStr) => {
        const entry = pending.get(id);
        if (!entry) return;
        pending.delete(id);
        if (entry.onProgress && progressHandler === entry.onProgress) {
            progressHandler = null;
        }
        try {
            entry.resolve(JSON.parse(jsonStr));
        } catch {
            entry.resolve({ ok: true, raw: jsonStr });
        }
    };

    window.__clipzNativeReject = (id, errMsg) => {
        const entry = pending.get(id);
        if (!entry) return;
        pending.delete(id);
        if (entry.onProgress && progressHandler === entry.onProgress) {
            progressHandler = null;
        }
        entry.reject(new Error(errMsg || "On-device YouTube operation failed."));
    };

    window.__clipzNativeProgress = (percent, message) => {
        if (typeof progressHandler === "function") {
            try { progressHandler(percent, message); } catch {}
        }
    };

    function isAvailable() {
        return typeof window.ClipzNative === "object" && window.ClipzNative !== null;
    }

    function isYouTubeUrl(url) {
        try {
            const h = new URL(String(url || "").trim()).hostname.toLowerCase();
            return h.includes("youtube.com") || h.includes("youtu.be") || h.includes("youtube-nocookie.com");
        } catch {
            return false;
        }
    }

    function isSupportedOnDeviceUrl(url) {
        try {
            const parsed = new URL(String(url || "").trim());
            return parsed.protocol === "https:" || parsed.protocol === "http:";
        } catch {
            return false;
        }
    }

    function shouldPreferOnDevice(url) {
        // Run YouTube on the phone's IP (free & avoids datacenter blocks);
        // route TikTok/IG/X/Twitch/Kick to fast Modal servers first with on-device fallback.
        return isYouTubeUrl(url);
    }

    function callNative(fnName, args, onProgress) {
        if (!isAvailable() || typeof window.ClipzNative[fnName] !== "function") {
            return Promise.reject(new Error("Clipz Android native engine is not available."));
        }
        const handler = typeof onProgress === "function" ? onProgress : null;
        progressHandler = handler;
        const id = `cb_${++seq}_${Date.now()}`;
        return new Promise((resolve, reject) => {
            pending.set(id, { resolve, reject, onProgress: handler });
            try {
                window.ClipzNative[fnName](id, ...args);
            } catch (e) {
                pending.delete(id);
                if (handler && progressHandler === handler) progressHandler = null;
                reject(e);
            }
        });
    }

    window.ClipzAppBridge = {
        isAvailable,
        isYouTubeUrl,
        isSupportedOnDeviceUrl,
        shouldPreferOnDevice,
        hasRemoteDownloader: () => typeof window.ClipzNative?.downloadRemoteMedia === "function",
        downloadRemoteMedia: (fileUrl, filename, onProgress) => callNative(
            "downloadRemoteMedia",
            [String(fileUrl || ""), String(filename || "clipz_video.mp4")],
            onProgress,
        ),
        inspectYouTube: (url) => callNative("inspectYouTube", [url]),
        downloadYouTube: (url, quality, onProgress, liveDurationSec = 120) => (
            typeof window.ClipzNative?.downloadMediaWithOptions === "function"
                ? callNative("downloadMediaWithOptions", [url, quality, Number(liveDurationSec || 120)], onProgress)
                : callNative("downloadYouTube", [url, quality], onProgress)
        ),
        clipYouTubeOnDevice: (opts, onProgress) => (
            typeof window.ClipzNative?.clipMediaWithOptions === "function"
                ? callNative(
                    "clipMediaWithOptions",
                    [
                        opts.url,
                        Number(opts.numClips || 3),
                        String(opts.clipDuration || "auto"),
                        String(opts.captionStyle || "neon"),
                        String(opts.aspectRatio || "9:16"),
                        String(opts.trackingMode || "smart"),
                        Boolean(opts.burnCaptions !== false),
                        String(opts.authToken || ""),
                        Number(opts.liveDurationSec || 120),
                        opts.startSec != null ? Number(opts.startSec) : -1,
                        opts.endSec != null ? Number(opts.endSec) : -1,
                    ],
                    onProgress,
                )
                : callNative(
                    "clipYouTubeOnDevice",
                    [
                        opts.url,
                        Number(opts.numClips || 3),
                        String(opts.clipDuration || "auto"),
                        String(opts.captionStyle || "neon"),
                        String(opts.aspectRatio || "9:16"),
                        String(opts.trackingMode || "smart"),
                        Boolean(opts.burnCaptions !== false),
                        String(opts.authToken || ""),
                    ],
                    onProgress,
                )
        ),
        shareVideoFile: (opts, onProgress) => callNative(
            "shareVideoFile",
            [
                String(opts.videoUrl || ""),
                String(opts.title || "Clipz Video"),
                String(opts.caption || ""),
                String(opts.targetApp || ""),
            ],
            onProgress,
        ),
        shareLocalUri: (uriStr, title, targetApp, caption = "") => (
            caption && typeof window.ClipzNative?.shareLocalUriWithCaption === "function"
                ? callNative(
                    "shareLocalUriWithCaption",
                    [String(uriStr || ""), String(title || "Clipz Video"), String(caption || ""), String(targetApp || "")],
                )
                : callNative(
                    "shareLocalUri",
                    [String(uriStr || ""), String(title || "Clipz Video"), String(targetApp || "")],
                )
        ),
    };
})();
