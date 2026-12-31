// Clipz Multi-Platform Video Downloader (AhaTik-inspired)
const MODAL_BASE_URL = "https://ibeekay1993--clipz-stream-fastapi-app.modal.run";
const DL_HISTORY_KEY = "clipz_downloader_history_v1";
const DL_AUTOFILL_LAST_KEY = "clipz_dl_autofill_url_v1";

let currentInspectedMedia = null;
let currentInspectedSourceUrl = "";
let downloaderYtServerEnabled = false;
let downloaderAutoInspectTimer = null;
let dlInspectInFlight = false;
let activeInspectSeq = 0;
let activeInspectController = null;
let activeInspectUrl = "";
let lastAutoInputInspectUrl = "";

function extractCleanMediaUrl(rawText) {
    if (!rawText || typeof rawText !== "string") return "";
    const match = rawText.trim().match(/https?:\/\/[^\s<>"'()]+/i);
    if (!match) return "";
    const candidate = match[0].replace(/[.,;:!?)\]]+$/, "");
    try {
        const parsed = new URL(candidate);
        if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return "";
        return parsed.toString();
    } catch (_err) {
        return "";
    }
}

function normalizeUrlForCompare(rawUrl) {
    const clean = extractCleanMediaUrl(rawUrl);
    if (clean) return clean.replace(/\/+$/, "");
    return String(rawUrl || "").trim().replace(/\/+$/, "");
}

function clearLoadedMediaUi({ clearStatus = false } = {}) {
    currentInspectedMedia = null;
    currentInspectedSourceUrl = "";
    currentDownloadedLocalUri = "";
    currentDownloadedFilename = "";
    currentDownloadedRemoteUrl = "";
    currentDownloadedFileId = "";
    prefetchedCaptionText = "";
    const previewCard = document.getElementById("dl-preview-card");
    const thumb = document.getElementById("dl-thumb");
    const titleEl = document.getElementById("dl-video-title");
    const authorEl = document.getElementById("dl-video-author");
    const grid = document.getElementById("dl-options-grid");
    if (previewCard) previewCard.style.display = "none";
    if (thumb) {
        thumb.removeAttribute("src");
        thumb.style.display = "none";
    }
    if (titleEl) titleEl.textContent = "Video title";
    if (authorEl) authorEl.textContent = "";
    if (grid) grid.innerHTML = "";
    if (clearStatus) {
        hideStatus();
        hideYouTubeAppNotice();
    }
}

function cancelPendingInspect() {
    activeInspectSeq += 1;
    if (activeInspectController) {
        try { activeInspectController.abort(); } catch (_e) {}
        activeInspectController = null;
    }
    activeInspectUrl = "";
    dlInspectInFlight = false;
    const btn = document.getElementById("dl-inspect-btn");
    if (btn) {
        btn.disabled = false;
        btn.innerHTML = '<i class="fa-solid fa-magnifying-glass"></i> Fetch video';
    }
}

function resetDownloaderButtonDefault() {
    const btn = document.getElementById("dl-inspect-btn");
    if (btn) {
        btn.disabled = false;
        btn.innerHTML = '<i class="fa-solid fa-magnifying-glass"></i> Fetch video';
    }
}

async function loadDownloaderCapabilities() {
    try {
        const resp = await fetch(`${MODAL_BASE_URL}/api/capabilities`, { cache: "no-store" });
        if (!resp.ok) return;
        const caps = await resp.json();
        downloaderYtServerEnabled = Boolean(caps.youtube_server_enabled || caps.pot_provider_enabled);
        onDlUrlChange();
    } catch (_e) {}
}

document.addEventListener("DOMContentLoaded", () => {
    renderDownloadHistory();
    loadDownloaderCapabilities();
    const inputEl = document.getElementById("dl-url-input");
    if (inputEl) {
        inputEl.addEventListener("paste", (e) => {
            clearTimeout(downloaderAutoInspectTimer);
            const pastedRaw = (e.clipboardData && typeof e.clipboardData.getData === "function")
                ? e.clipboardData.getData("text/plain") || e.clipboardData.getData("text") || ""
                : "";
            const pastedUrl = extractCleanMediaUrl(pastedRaw);
            if (pastedUrl) {
                e.preventDefault();
                inputEl.value = pastedUrl;
                lastAutoInputInspectUrl = pastedUrl;
                onDlUrlChange();
                inspectVideoUrl(pastedUrl);
                return;
            }
            downloaderAutoInspectTimer = setTimeout(() => {
                const rawVal = inputEl.value.trim();
                const cleanUrl = extractCleanMediaUrl(rawVal);
                if (cleanUrl && cleanUrl !== rawVal) {
                    inputEl.value = cleanUrl;
                }
                onDlUrlChange();
                if (cleanUrl) {
                    lastAutoInputInspectUrl = cleanUrl;
                    inspectVideoUrl(cleanUrl);
                }
            }, 50);
        });
        inputEl.addEventListener("input", (e) => {
            if (e && (e.inputType === "insertFromPaste" || e.inputType === "insertReplacementText")) {
                const cleanUrl = extractCleanMediaUrl(inputEl.value);
                if (cleanUrl && normalizeUrlForCompare(cleanUrl) !== normalizeUrlForCompare(lastAutoInputInspectUrl)) {
                    if (cleanUrl !== inputEl.value.trim()) inputEl.value = cleanUrl;
                    lastAutoInputInspectUrl = cleanUrl;
                    onDlUrlChange();
                    inspectVideoUrl(cleanUrl);
                }
            }
        });
    }
    const params = new URLSearchParams(window.location.search);
    const rawUrl = (params.get("url") || "").trim();
    const rawText = (params.get("text") || "").trim();
    const incomingUrl = extractCleanMediaUrl(rawUrl) || extractCleanMediaUrl(rawText);
    if (incomingUrl) {
        // Strip transient ?url= query so later OS tab/WebView reloads never re-fetch an old video.
        try {
            window.history.replaceState(null, "", window.location.pathname || "/downloader.html");
        } catch (_e) {}
        const input = document.getElementById("dl-url-input");
        if (input) {
            input.value = incomingUrl;
            lastAutoInputInspectUrl = incomingUrl;
            onDlUrlChange();
            inspectVideoUrl(incomingUrl);
        }
    } else {
        autoDetectClipboardForDownloader();
    }
    window.addEventListener("focus", autoDetectClipboardForDownloader);
    window.addEventListener("clipz:app-focus", autoDetectClipboardForDownloader);
    window.addEventListener("pageshow", (event) => {
        if (event && event.persisted && !activeInspectController) {
            dlInspectInFlight = false;
            resetDownloaderButtonDefault();
        }
        autoDetectClipboardForDownloader();
    });
    document.addEventListener("visibilitychange", () => {
        if (document.visibilityState === "visible") autoDetectClipboardForDownloader();
    });
});

function autoDetectClipboardForDownloader() {
    const hasModalOpen = Boolean(document.getElementById("dl-progress-modal")?.classList.contains("open"));
    if (window.ClipzClipboard && typeof window.ClipzClipboard.refreshBanner === "function") {
        window.ClipzClipboard.refreshBanner();
    }
    if (!window.ClipzClipboard || typeof window.ClipzClipboard.peekClipboard !== "function") return;
    const input = document.getElementById("dl-url-input");
    if (!input) return;
    // Never overwrite an active/loaded/downloaded video or interrupt a live download modal
    if (input.value.trim() || currentInspectedMedia || hasModalOpen || dlInspectInFlight) return;
    const seqAtStart = activeInspectSeq;
    window.ClipzClipboard.peekClipboard({ respectDismissed: true }).then((found) => {
        if (!found || !found.url) return;
        if (seqAtStart !== activeInspectSeq || input.value.trim() || currentInspectedMedia || dlInspectInFlight) return;
        try {
            if (sessionStorage.getItem(DL_AUTOFILL_LAST_KEY) === found.url) return;
            sessionStorage.setItem(DL_AUTOFILL_LAST_KEY, found.url);
        } catch (_e) {}
        input.value = found.url;
        lastAutoInputInspectUrl = found.url;
        onDlUrlChange();
        if (typeof window.ClipzClipboard.refreshBanner === "function") {
            window.ClipzClipboard.refreshBanner();
        }
        showStatus(`${found.platform} link detected from clipboard — checking formats...`, false, true);
        inspectVideoUrl(found.url);
    });
}

window.ClipzDownloaderLoadUrl = function loadUrlFromBanner(rawUrl) {
    const cleanUrl = extractCleanMediaUrl(rawUrl) || String(rawUrl || "").trim();
    if (!cleanUrl) return;
    closeDownloadModal();
    try { sessionStorage.setItem(DL_AUTOFILL_LAST_KEY, cleanUrl); } catch (_e) {}
    const input = document.getElementById("dl-url-input");
    if (input) {
        input.value = cleanUrl;
        lastAutoInputInspectUrl = cleanUrl;
        onDlUrlChange();
    }
    try {
        window.history.replaceState(null, "", "/downloader.html");
    } catch (_e) {}
    if (window.ClipzClipboard && typeof window.ClipzClipboard.refreshBanner === "function") {
        window.ClipzClipboard.refreshBanner();
    }
    window.scrollTo({ top: 0, behavior: "smooth" });
    inspectVideoUrl(cleanUrl);
};

function clearDlInput() {
    const input = document.getElementById("dl-url-input");
    if (input) {
        input.value = "";
        input.focus();
    }
    lastAutoInputInspectUrl = "";
    cancelPendingInspect();
    clearLoadedMediaUi({ clearStatus: true });
    onDlUrlChange();
    try {
        if (window.location.search) {
            window.history.replaceState(null, "", window.location.pathname || "/downloader.html");
        }
    } catch (_e) {}
    if (window.ClipzClipboard && typeof window.ClipzClipboard.refreshBanner === "function") {
        window.ClipzClipboard.refreshBanner();
    }
}

function detectPlatformLabel(rawUrl) {
    try {
        const parsed = new URL(rawUrl.trim());
        if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return null;
        const h = parsed.hostname.toLowerCase();
        if (h.includes("tiktok.com")) return "TikTok (No Watermark)";
        if (h.includes("youtube.com") || h.includes("youtu.be")) return "YouTube";
        if (h.includes("instagram.com")) return "Instagram";
        if (h.includes("facebook.com") || h.includes("fb.watch")) return "Facebook";
        if (h.includes("twitter.com") || h.includes("x.com")) return "X (Twitter)";
        if (h.includes("pinterest.com") || h.includes("pin.it")) return "Pinterest";
        if (h.includes("twitch.tv")) return "Twitch";
        if (h.includes("kick.com")) return "Kick";
        if (h.includes("vimeo.com")) return "Vimeo";
        return parsed.hostname;
    } catch (_err) {
        return null;
    }
}

function onDlUrlChange() {
    const input = document.getElementById("dl-url-input");
    const pill = document.getElementById("dl-detected-pill");
    const text = document.getElementById("dl-detected-text");
    const clearBtn = document.getElementById("dl-clear-btn");
    if (!input || !pill || !text) return;
    const rawVal = input.value.trim();
    if (clearBtn) {
        clearBtn.classList.toggle("visible", rawVal.length > 0);
    }
    const normalizedInput = normalizeUrlForCompare(rawVal);
    if (activeInspectUrl && normalizedInput !== normalizeUrlForCompare(activeInspectUrl)) {
        cancelPendingInspect();
        hideStatus();
    }
    if (currentInspectedMedia) {
        const normSource = normalizeUrlForCompare(currentInspectedSourceUrl);
        const normMedia = normalizeUrlForCompare(currentInspectedMedia.url);
        const normPage = normalizeUrlForCompare(currentInspectedMedia.webpage_url);
        const stillMatches = Boolean(normalizedInput) && (
            normalizedInput === normSource ||
            normalizedInput === normMedia ||
            normalizedInput === normPage
        );
        if (!stillMatches) {
            clearLoadedMediaUi({ clearStatus: !dlInspectInFlight });
        }
    }
    const platform = detectPlatformLabel(rawVal);
    if (platform) {
        text.textContent = `${platform} link detected`;
        pill.style.display = "inline-flex";
    } else {
        pill.style.display = "none";
    }
    const isYt = /(?:youtube\.com|youtu\.be)\//i.test(rawVal);
    const hasNative = Boolean(window.ClipzAppBridge && window.ClipzAppBridge.isAvailable());
    if (isYt && !hasNative && !downloaderYtServerEnabled) {
        showYouTubeAppNotice();
    } else {
        hideYouTubeAppNotice();
    }
}

async function pasteFromClipboard() {
    try {
        const clipText = (await navigator.clipboard.readText() || "").trim();
        const input = document.getElementById("dl-url-input");
        if (input && clipText) {
            const cleanUrl = extractCleanMediaUrl(clipText) || clipText;
            input.value = cleanUrl;
            lastAutoInputInspectUrl = cleanUrl;
            onDlUrlChange();
            input.focus();
            if (extractCleanMediaUrl(cleanUrl)) {
                inspectVideoUrl(cleanUrl);
            }
        }
    } catch (_err) {
        showStatus("Clipboard permission was blocked. Press Ctrl+V (or long-press Paste) inside the box.", true);
    }
}

function showStatus(message, isError = false, loading = false) {
    hideYouTubeAppNotice();
    const box = document.getElementById("dl-status-box");
    const icon = document.getElementById("dl-status-icon");
    const text = document.getElementById("dl-status-text");
    if (!box || !icon || !text) return;
    box.style.display = "flex";
    box.classList.toggle("error", isError);
    if (loading) {
        icon.className = "fa-solid fa-spinner fa-spin";
        icon.style.color = "var(--accent, #10b981)";
    } else if (isError) {
        icon.className = "fa-solid fa-circle-exclamation";
        icon.style.color = "#f87171";
    } else {
        icon.className = "fa-solid fa-circle-check";
        icon.style.color = "var(--accent, #10b981)";
    }
    text.textContent = message;
}

function hideStatus() {
    const box = document.getElementById("dl-status-box");
    if (box) box.style.display = "none";
}

function formatDuration(sec) {
    const s = Math.max(0, Math.round(Number(sec) || 0));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const rem = s % 60;
    if (h > 0) return `${h}:${m < 10 ? "0" + m : m}:${rem < 10 ? "0" + rem : rem}`;
    return `${m}:${rem < 10 ? "0" + rem : rem}`;
}

function formatBytes(bytes) {
    if (!bytes || bytes <= 0) return "";
    const mb = bytes / (1024 * 1024);
    if (mb >= 1) return `~${mb.toFixed(1)} MB`;
    return `~${Math.max(1, Math.round(bytes / 1024))} KB`;
}

function escapeHtml(value) {
    return String(value ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#039;");
}

async function handleInspectSubmit(event) {
    if (event && event.preventDefault) event.preventDefault();
    const input = document.getElementById("dl-url-input");
    const rawVal = input ? input.value.trim() : "";
    const cleanUrl = extractCleanMediaUrl(rawVal) || rawVal;
    if (!cleanUrl) {
        showStatus("Please paste a video link first.", true);
        return;
    }
    if (input && cleanUrl !== rawVal) {
        input.value = cleanUrl;
        onDlUrlChange();
    }
    await inspectVideoUrl(cleanUrl);
}

function hideYouTubeAppNotice() {
    const notice = document.getElementById("dl-app-notice");
    if (notice) notice.style.display = "none";
}

function showYouTubeAppNotice() {
    hideStatus();
    const notice = document.getElementById("dl-app-notice");
    if (notice) {
        notice.style.display = "flex";
        return;
    }
    const box = document.getElementById("dl-status-box");
    const icon = document.getElementById("dl-status-icon");
    const text = document.getElementById("dl-status-text");
    if (!box || !icon || !text) return;
    box.style.display = "flex";
    box.classList.remove("error");
    icon.className = "fa-solid fa-download";
    icon.style.color = "var(--accent, #5ec285)";
    text.textContent = "Kindly download the app — YouTube links run free in the Clipz Android app.";
}

async function inspectVideoUrl(rawUrl) {
    const url = extractCleanMediaUrl(rawUrl) || String(rawUrl || "").trim();
    if (!url) return;

    const reqSeq = ++activeInspectSeq;
    if (activeInspectController) {
        try { activeInspectController.abort(); } catch (_e) {}
    }
    const controller = new AbortController();
    activeInspectController = controller;
    activeInspectUrl = url;
    dlInspectInFlight = true;

    clearLoadedMediaUi({ clearStatus: false });

    const btn = document.getElementById("dl-inspect-btn");
    const input = document.getElementById("dl-url-input");
    if (input && input.value.trim() !== url) {
        input.value = url;
    }

    const isYt = /(?:youtube\.com|youtu\.be)\//i.test(url);
    const hasNative = window.ClipzAppBridge && window.ClipzAppBridge.isAvailable();
    if (isYt && !hasNative && !downloaderYtServerEnabled) {
        if (reqSeq === activeInspectSeq) {
            activeInspectController = null;
            activeInspectUrl = "";
            dlInspectInFlight = false;
            resetDownloaderButtonDefault();
            showYouTubeAppNotice();
        }
        return;
    }
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> Checking...';
    }
    showStatus("Inspecting video link & available formats...", false, true);

    const isStillCurrent = () => {
        if (reqSeq !== activeInspectSeq) return false;
        const currentRaw = document.getElementById("dl-url-input")?.value?.trim() || "";
        if (!currentRaw) return false;
        return normalizeUrlForCompare(currentRaw) === normalizeUrlForCompare(url);
    };

    try {
        const canNative = Boolean(window.ClipzAppBridge && window.ClipzAppBridge.isAvailable());
        const preferPhone = canNative && (
            typeof window.ClipzAppBridge.shouldPreferOnDevice === "function"
                ? window.ClipzAppBridge.shouldPreferOnDevice(url)
                : window.ClipzAppBridge.isYouTubeUrl(url)
        );
        if (preferPhone) {
            showStatus("Inspecting YouTube video directly on your phone...", false, true);
            const data = await window.ClipzAppBridge.inspectYouTube(url);
            if (!isStillCurrent()) return;
            currentInspectedMedia = data;
            currentInspectedSourceUrl = url;
            hideStatus();
            renderInspectedPreview(data);
            saveToHistory({
                url: data.webpage_url || data.url || url,
                title: data.title || "Video",
                platform: data.platform || "On-Device",
                savedAt: Date.now()
            });
            return;
        }
        const res = await fetch(`${MODAL_BASE_URL}/api/downloader/inspect`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ url }),
            signal: controller.signal
        });
        const data = await res.json().catch(() => ({}));
        if (!isStillCurrent()) return;
        if (!res.ok) {
            if (canNative && window.ClipzAppBridge.isSupportedOnDeviceUrl(url)) {
                showStatus("Trying direct phone inspection...", false, true);
                const nativeData = await window.ClipzAppBridge.inspectYouTube(url);
                if (!isStillCurrent()) return;
                currentInspectedMedia = nativeData;
                currentInspectedSourceUrl = url;
                hideStatus();
                renderInspectedPreview(nativeData);
                saveToHistory({
                    url: nativeData.webpage_url || nativeData.url || url,
                    title: nativeData.title || "Video",
                    platform: nativeData.platform || "On-Device",
                    savedAt: Date.now()
                });
                return;
            }
            const isYtErr = /(?:youtube\.com|youtu\.be)\//i.test(url);
            if (isYtErr && !window.ClipzNative) {
                throw new Error("YouTube links work free in the Clipz Android app (tap 'Get Android App' in the sidebar). On the web, TikTok, Instagram, X, Facebook, Twitch, and Kick links work directly.");
            }
            throw new Error(data.detail || "Could not fetch video details. Check that the link is public.");
        }
        currentInspectedMedia = data;
        currentInspectedSourceUrl = url;
        hideStatus();
        renderInspectedPreview(data);
        saveToHistory({
            url: data.webpage_url || url,
            title: data.title || "Video",
            platform: data.platform || "Web",
            savedAt: Date.now()
        });
    } catch (err) {
        if (err && err.name === "AbortError") return;
        if (!isStillCurrent()) return;
        if (isYt && !window.ClipzNative) {
            showYouTubeAppNotice();
        } else {
            showStatus(err.message || "Unable to inspect this video link. Please try again.", true);
        }
    } finally {
        if (reqSeq === activeInspectSeq) {
            activeInspectController = null;
            activeInspectUrl = "";
            dlInspectInFlight = false;
            resetDownloaderButtonDefault();
            if (window.ClipzClipboard && typeof window.ClipzClipboard.refreshBanner === "function") {
                window.ClipzClipboard.refreshBanner();
            }
        }
    }
}

function renderInspectedPreview(media) {
    const card = document.getElementById("dl-preview-card");
    const thumb = document.getElementById("dl-thumb");
    const dur = document.getElementById("dl-duration");
    const platformBadge = document.getElementById("dl-platform-badge");
    const liveBadge = document.getElementById("dl-live-badge");
    const liveBar = document.getElementById("dl-live-bar");
    const noWmBadge = document.getElementById("dl-nowatermark-badge");
    const titleEl = document.getElementById("dl-video-title");
    const authorEl = document.getElementById("dl-video-author");
    const grid = document.getElementById("dl-options-grid");

    if (thumb) {
        thumb.removeAttribute("src");
        if (media.thumbnail) {
            thumb.src = media.thumbnail;
            thumb.style.display = "block";
        } else {
            thumb.style.display = "none";
        }
    }
    if (dur) {
        dur.textContent = media.is_live ? "LIVE" : (media.duration ? formatDuration(media.duration) : "Video");
    }
    if (platformBadge) {
        platformBadge.innerHTML = `<i class="fa-solid fa-video"></i> ${escapeHtml(media.platform || "Web")}`;
    }
    if (liveBadge) {
        liveBadge.style.display = media.is_live ? "inline-flex" : "none";
    }
    if (liveBar) {
        liveBar.style.display = media.is_live ? "flex" : "none";
    }
    if (noWmBadge) {
        noWmBadge.style.display = media.no_watermark ? "inline-flex" : "none";
    }
    if (titleEl) titleEl.textContent = media.title || "Untitled Video";
    if (authorEl) authorEl.textContent = media.uploader ? `By ${media.uploader}` : media.platform || "";

    if (grid) {
        grid.innerHTML = "";
        (media.options || []).forEach((opt) => {
            const sizeLabel = formatBytes(opt.filesize_bytes);
            const subParts = [opt.badge, sizeLabel].filter(Boolean).join(" • ");
            const iconClass = opt.type === "audio" ? "fa-music" : "fa-download";
            const row = document.createElement("div");
            row.className = "dl-option-row";
            row.innerHTML = `
                <div class="dl-option-info">
                    <div class="dl-option-label">${escapeHtml(opt.label)}</div>
                    <div class="dl-option-sub">${escapeHtml(subParts || opt.ext.toUpperCase())}</div>
                </div>
                <button type="button" class="btn ${opt.id === "best_mp4" ? "btn-primary" : "btn-secondary"}" style="padding: 8px 14px; font-size: 0.82rem; white-space: nowrap;">
                    <i class="fa-solid ${iconClass}"></i> Save
                </button>
            `;
            const saveBtn = row.querySelector("button");
            saveBtn.addEventListener("click", () => downloadMediaOption(opt.id, saveBtn));
            grid.appendChild(row);
        });
    }

    if (card) {
        card.style.display = "block";
    }
}

let currentDownloadedLocalUri = "";
let currentDownloadedFilename = "";
let currentDownloadedRemoteUrl = "";
let currentDownloadedFileId = "";
let prefetchedCaptionText = "";
let currentDownloaderCaptionTone = "punchy";

function setDownloaderCaptionTone(tone, btnEl) {
    currentDownloaderCaptionTone = tone || "punchy";
    document.querySelectorAll("#dl-caption-tones button").forEach((b) => {
        b.style.borderColor = "";
        b.style.color = "";
    });
    if (btnEl) {
        btnEl.style.borderColor = "var(--accent)";
        btnEl.style.color = "var(--accent-bright)";
    }
    generateDownloadedAiCaption(true);
}

async function prefetchDownloadedAiCaption(media, fileId = "") {
    prefetchedCaptionText = "";
    if (!media) return "";
    try {
        const resp = await fetch(`${MODAL_BASE_URL}/api/downloader/caption`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                title: media.title || "Video",
                uploader: media.uploader || "",
                platform: media.platform || "",
                url: media.webpage_url || media.url || "",
                description: media.description || "",
                file_id: fileId || currentDownloadedFileId || "",
                tone: currentDownloaderCaptionTone || "punchy",
            }),
        });
        const data = await resp.json().catch(() => ({}));
        if (resp.ok && data.text) {
            prefetchedCaptionText = data.text;
            const textarea = document.getElementById("dl-ai-caption-text");
            if (textarea && (!textarea.value.trim() || textarea.value === "Writing AI caption..." || textarea.value === "Analyzing video for caption...")) {
                textarea.value = data.text;
            }
            return data.text;
        }
    } catch (_err) {}
    return "";
}

async function generateDownloadedAiCaption(force = false) {
    const box = document.getElementById("dl-ai-caption-box");
    const textarea = document.getElementById("dl-ai-caption-text");
    if (!box || !textarea || !currentInspectedMedia) return;
    box.style.display = "grid";
    if (!force && prefetchedCaptionText) {
        textarea.value = prefetchedCaptionText;
        return;
    }
    if (!force && textarea.value.trim() && textarea.value !== "Writing AI caption..." && textarea.value !== "Analyzing video for caption...") return;
    textarea.value = "Analyzing video for caption...";
    try {
        const resp = await fetch(`${MODAL_BASE_URL}/api/downloader/caption`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                title: currentInspectedMedia.title || "Video",
                uploader: currentInspectedMedia.uploader || "",
                platform: currentInspectedMedia.platform || "",
                url: currentInspectedMedia.webpage_url || currentInspectedMedia.url || "",
                description: currentInspectedMedia.description || "",
                file_id: currentDownloadedFileId || "",
                tone: currentDownloaderCaptionTone || "punchy",
            }),
        });
        const data = await resp.json().catch(() => ({}));
        if (resp.ok && data.text) {
            prefetchedCaptionText = data.text;
            textarea.value = data.text;
        } else {
            textarea.value = currentInspectedMedia.title || "";
        }
    } catch (_err) {
        textarea.value = currentInspectedMedia.title || "";
    }
}

function copyDownloadedAiCaption() {
    const textarea = document.getElementById("dl-ai-caption-text");
    const btn = document.getElementById("dl-copy-caption-btn");
    const text = textarea ? textarea.value.trim() : "";
    if (!text) return;
    navigator.clipboard.writeText(text).then(() => {
        if (btn) {
            const orig = btn.textContent;
            btn.textContent = "Copied";
            setTimeout(() => { btn.textContent = orig; }, 1400);
        }
    }).catch(() => {});
}

function openDownloadModal({ title, stage, pct = 5, done = false, error = false, localUri = "", filename = "", remoteUrl = "" }) {
    const modal = document.getElementById("dl-progress-modal");
    if (!modal) return;
    const badge = document.getElementById("dl-modal-badge");
    const titleEl = document.getElementById("dl-modal-title");
    const subEl = document.getElementById("dl-modal-sub");
    const stageEl = document.getElementById("dl-modal-stage");
    const pctEl = document.getElementById("dl-modal-pct");
    const fillEl = document.getElementById("dl-modal-fill");
    const actionsEl = document.getElementById("dl-modal-actions");
    const shareBtn = document.getElementById("dl-modal-share-btn");
    const ttBtn = document.getElementById("dl-modal-tiktok-btn");
    const xBtn = document.getElementById("dl-modal-x-btn");
    const aiBox = document.getElementById("dl-ai-caption-box");

    currentDownloadedLocalUri = localUri || currentDownloadedLocalUri;
    currentDownloadedFilename = filename || currentDownloadedFilename;
    currentDownloadedRemoteUrl = remoteUrl || currentDownloadedRemoteUrl;

    const cleanPct = Math.max(0, Math.min(100, Math.round(Number(pct) || 0)));
    if (fillEl) fillEl.style.width = `${cleanPct}%`;
    if (pctEl) pctEl.textContent = `${cleanPct}%`;
    if (stageEl) {
        stageEl.textContent = stage || "Working...";
        stageEl.style.color = error ? "#f87171" : "";
    }

    if (error) {
        if (badge) {
            badge.style.color = "#e5484d";
            badge.innerHTML = '<i class="fa-solid fa-circle-exclamation"></i> Download failed';
        }
        if (titleEl) titleEl.textContent = "Could not save video";
        if (subEl) subEl.textContent = title || "Please check your connection and try again.";
        if (actionsEl) actionsEl.style.display = "flex";
        if (shareBtn) shareBtn.style.display = "none";
        if (ttBtn) ttBtn.style.display = "none";
        if (xBtn) xBtn.style.display = "none";
        if (aiBox) aiBox.style.display = "none";
    } else if (done) {
        if (badge) {
            badge.style.color = "var(--accent-bright)";
            badge.innerHTML = '<i class="fa-solid fa-circle-check"></i> Download complete';
        }
        if (titleEl) titleEl.textContent = "Saved to Downloads";
        if (subEl) subEl.textContent = title || "Your file is ready.";
        if (actionsEl) actionsEl.style.display = "flex";
        const bridgeReady = Boolean(window.ClipzAppBridge && window.ClipzAppBridge.isAvailable());
        const canNativeLocal = Boolean(currentDownloadedLocalUri && bridgeReady && typeof window.ClipzAppBridge.shareLocalUri === "function");
        const canNativeRemote = Boolean(currentDownloadedRemoteUrl && bridgeReady && typeof window.ClipzAppBridge.shareVideoFile === "function");
        const canNativeShare = canNativeLocal || canNativeRemote;
        const canWebShare = typeof navigator.share === "function" && Boolean(currentDownloadedRemoteUrl);
        if (shareBtn) shareBtn.style.display = (canNativeShare || canWebShare) ? "inline-flex" : "none";
        if (ttBtn) ttBtn.style.display = canNativeShare ? "inline-flex" : "none";
        if (xBtn) xBtn.style.display = canNativeShare ? "inline-flex" : "none";
        generateDownloadedAiCaption(false);
    } else {
        if (badge) {
            badge.style.color = "var(--accent-bright)";
            badge.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> Saving video';
        }
        if (titleEl) titleEl.textContent = title || "Preparing download...";
        if (subEl) subEl.textContent = stage || "Resolving media stream...";
        if (actionsEl) actionsEl.style.display = "none";
        if (aiBox) aiBox.style.display = "none";
    }
    modal.classList.add("open");
}

function closeDownloadModal() {
    document.getElementById("dl-progress-modal")?.classList.remove("open");
    if (window.ClipzClipboard && typeof window.ClipzClipboard.refreshBanner === "function") {
        window.ClipzClipboard.refreshBanner();
    }
}

async function shareDownloadedMedia(targetApp = "") {
    const caption = (document.getElementById("dl-ai-caption-text")?.value || "").trim();
    const stageEl = document.getElementById("dl-modal-stage");
    const targetBtnId = targetApp === "tiktok"
        ? "dl-modal-tiktok-btn"
        : targetApp === "x"
            ? "dl-modal-x-btn"
            : "dl-modal-share-btn";
    const btnEl = document.getElementById(targetBtnId);
    const origHtml = btnEl ? btnEl.innerHTML : "";
    const targetLabel = targetApp === "tiktok" ? "TikTok" : targetApp === "x" ? "X" : "Share";

    if (btnEl) {
        btnEl.disabled = true;
        btnEl.innerHTML = `<i class="fa-solid fa-spinner fa-spin"></i> ${targetLabel}`;
    }
    if (stageEl) {
        stageEl.style.color = "";
        stageEl.textContent = currentDownloadedLocalUri
            ? `Opening ${targetLabel} with caption...`
            : `Preparing file for ${targetLabel}...`;
    }

    try {
        if (currentDownloadedLocalUri && window.ClipzAppBridge && typeof window.ClipzAppBridge.shareLocalUri === "function") {
            try {
                await window.ClipzAppBridge.shareLocalUri(
                    currentDownloadedLocalUri,
                    currentDownloadedFilename || "clipz_video.mp4",
                    targetApp || "",
                    caption,
                );
                if (stageEl) stageEl.textContent = "Ready — caption copied to clipboard";
                return;
            } catch (localErr) {
                if (!currentDownloadedRemoteUrl) throw localErr;
            }
        }
        if (currentDownloadedRemoteUrl && window.ClipzAppBridge && window.ClipzAppBridge.isAvailable() && typeof window.ClipzAppBridge.shareVideoFile === "function") {
            await window.ClipzAppBridge.shareVideoFile(
                {
                    videoUrl: currentDownloadedRemoteUrl,
                    title: currentDownloadedFilename || currentInspectedMedia?.title || "Clipz Video",
                    caption: caption || currentInspectedMedia?.title || "",
                    targetApp: targetApp || "",
                },
                (_pct, msg) => {
                    if (stageEl && msg) stageEl.textContent = msg;
                },
            );
            if (stageEl) stageEl.textContent = "Ready — caption copied to clipboard";
            return;
        }
        if (navigator.share && currentDownloadedRemoteUrl) {
            await navigator.share({
                title: currentInspectedMedia?.title || "Clipz Video",
                text: caption || currentInspectedMedia?.title || "",
                url: currentDownloadedRemoteUrl,
            });
            return;
        }
        throw new Error("Download the video first, then open it from your Downloads/Clipz folder.");
    } catch (err) {
        if (err && err.name === "AbortError") return;
        const msg = err?.message || "Could not open share menu.";
        if (stageEl) {
            stageEl.style.color = "#f87171";
            stageEl.textContent = msg;
        }
        showStatus(msg, true);
    } finally {
        if (btnEl) {
            btnEl.disabled = false;
            btnEl.innerHTML = origHtml;
        }
    }
}

async function downloadMediaOption(qualityId, btnEl) {
    if (!currentInspectedMedia) return;
    const origHtml = btnEl ? btnEl.innerHTML : "";
    if (btnEl) {
        btnEl.disabled = true;
        btnEl.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> Saving...';
    }
    currentDownloadedLocalUri = "";
    currentDownloadedFilename = "";
    currentDownloadedRemoteUrl = "";
    currentDownloadedFileId = "";
    prefetchedCaptionText = "";
    const liveDurEl = document.getElementById("dl-live-duration");
    const liveSec = Number(liveDurEl?.value || 120);
    const captionTa = document.getElementById("dl-ai-caption-text");
    if (captionTa) captionTa.value = "";
    const mediaTitle = currentInspectedMedia.title || "Video";
    openDownloadModal({
        title: mediaTitle,
        stage: currentInspectedMedia.is_live ? `Capturing ${liveSec}s live stream...` : "Resolving video stream...",
        pct: 6,
    });

    try {
        const targetUrl = currentInspectedMedia.url || currentInspectedMedia.webpage_url;
        const canNative = Boolean(window.ClipzAppBridge && window.ClipzAppBridge.isAvailable());
        const preferPhone = canNative && (
            typeof window.ClipzAppBridge.shouldPreferOnDevice === "function"
                ? window.ClipzAppBridge.shouldPreferOnDevice(targetUrl)
                : window.ClipzAppBridge.isYouTubeUrl(targetUrl)
        );
        const runNativeDownload = async () => {
            prefetchDownloadedAiCaption(currentInspectedMedia);
            let highestPct = 6;
            const res = await window.ClipzAppBridge.downloadYouTube(
                targetUrl,
                qualityId,
                (pct, msg) => {
                    if (typeof pct === "number" && pct > highestPct) highestPct = pct;
                    openDownloadModal({
                        title: mediaTitle,
                        stage: msg || `Downloading (${highestPct}%)...`,
                        pct: highestPct,
                    });
                },
                liveSec,
            );
            const savedLoc = res.saved_to || res.filename || "Downloads/Clipz";
            openDownloadModal({
                title: `Saved to ${savedLoc}`,
                stage: "Complete",
                pct: 100,
                done: true,
                localUri: res.local_uri || "",
                filename: res.filename || "clipz_video.mp4",
            });
            showStatus(`Saved to phone: ${savedLoc}`, false, false);
        };

        if (preferPhone) {
            await runNativeDownload();
            return;
        }
        openDownloadModal({
            title: mediaTitle,
            stage: currentInspectedMedia.is_live ? `Recording ${liveSec}s live window on server...` : "Preparing fast server download...",
            pct: 35,
        });
        const res = await fetch(`${MODAL_BASE_URL}/api/downloader/fetch`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                url: targetUrl,
                quality: qualityId,
                live_duration_sec: liveSec,
            })
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
            if (canNative && window.ClipzAppBridge.isSupportedOnDeviceUrl(targetUrl)) {
                await runNativeDownload();
                return;
            }
            throw new Error(data.detail || "Download failed. Try another quality or link.");
        }
        const dlUrl = data.download_url;
        if (!dlUrl) throw new Error("Server did not return a download link.");
        currentDownloadedFileId = data.file_id || "";
        if (data.description) {
            currentInspectedMedia.description = data.description;
        }
        // Now that the server holds the real video file, run Whisper/vision caption analysis in parallel with saving to phone!
        prefetchDownloadedAiCaption(currentInspectedMedia, currentDownloadedFileId);
        const outFilename = data.filename || "clipz_video.mp4";
        const sizeLabel = data.size_bytes ? ` (${formatBytes(data.size_bytes)})` : "";

        if (canNative && typeof window.ClipzAppBridge.hasRemoteDownloader === "function" && window.ClipzAppBridge.hasRemoteDownloader()) {
            let highestPct = 40;
            openDownloadModal({
                title: mediaTitle,
                stage: sizeLabel ? `Saving${sizeLabel} to Downloads/Clipz...` : "Saving to Downloads/Clipz...",
                pct: highestPct,
                remoteUrl: dlUrl,
                filename: outFilename,
            });
            const dlRes = await window.ClipzAppBridge.downloadRemoteMedia(
                dlUrl,
                outFilename,
                (pct, msg) => {
                    const mappedPct = typeof pct === "number" ? Math.round(35 + (Math.max(0, Math.min(100, pct)) * 0.65)) : highestPct;
                    if (mappedPct > highestPct) highestPct = mappedPct;
                    openDownloadModal({
                        title: mediaTitle,
                        stage: msg || `Saving (${highestPct}%)...`,
                        pct: highestPct,
                    });
                },
            );
            const savedLoc = dlRes.saved_to || `Downloads/Clipz/${outFilename}`;
            openDownloadModal({
                title: `Saved to ${savedLoc}`,
                stage: "Complete — ready to share",
                pct: 100,
                done: true,
                localUri: dlRes.local_uri || "",
                filename: dlRes.filename || outFilename,
                remoteUrl: dlUrl,
            });
            showStatus(`Saved to phone: ${savedLoc}`, false, false);
            return;
        }

        if (canNative && window.ClipzNative && typeof window.ClipzNative.downloadClipFile === "function") {
            const enqueued = window.ClipzNative.downloadClipFile(dlUrl, outFilename);
            if (!enqueued) throw new Error("Could not start in-app download.");
            openDownloadModal({
                title: `${outFilename}${sizeLabel}`,
                stage: "Saving into Downloads/Clipz — share buttons ready",
                pct: 100,
                done: true,
                remoteUrl: dlUrl,
                filename: outFilename,
            });
            showStatus(`Downloading in app: ${outFilename}${sizeLabel}`, false, false);
            return;
        }

        triggerBrowserDownload(dlUrl, outFilename);
        openDownloadModal({
            title: "Saved to Downloads",
            stage: `${outFilename}${sizeLabel}`,
            pct: 100,
            done: true,
            remoteUrl: dlUrl,
            filename: outFilename,
        });
        showStatus(`Download started: ${data.filename}${sizeLabel}`, false, false);
    } catch (err) {
        openDownloadModal({ title: err.message || "Could not save download.", stage: "Error", pct: 0, error: true });
        showStatus(err.message || "Could not prepare download.", true);
    } finally {
        if (btnEl) {
            btnEl.disabled = false;
            btnEl.innerHTML = origHtml;
        }
    }
}

function triggerBrowserDownload(url, filename) {
    const a = document.createElement("a");
    a.style.display = "none";
    a.href = url;
    a.setAttribute("download", filename);
    document.body.appendChild(a);
    a.click();
    setTimeout(() => {
        try { document.body.removeChild(a); } catch (_e) {}
    }, 1000);
}

function sendCurrentToStudio() {
    if (!currentInspectedMedia) return;
    const targetUrl = currentInspectedMedia.webpage_url || currentInspectedMedia.url;
    if (!targetUrl) return;
    window.location.href = `/studio.html?url=${encodeURIComponent(targetUrl)}`;
}

function saveCurrentToInbox() {
    if (!currentInspectedMedia) return;
    const targetUrl = currentInspectedMedia.webpage_url || currentInspectedMedia.url;
    if (!targetUrl) return;
    const params = new URLSearchParams({
        view: "inbox",
        captureUrl: targetUrl,
        captureTitle: currentInspectedMedia.title || "Saved video",
        captureText: currentInspectedMedia.uploader ? `By ${currentInspectedMedia.uploader}` : ""
    });
    window.location.href = `/workspace/?${params.toString()}`;
}

function loadHistory() {
    try {
        const parsed = JSON.parse(localStorage.getItem(DL_HISTORY_KEY) || "[]");
        return Array.isArray(parsed) ? parsed : [];
    } catch (_e) {
        return [];
    }
}

function saveToHistory(entry) {
    const items = loadHistory().filter((item) => item.url !== entry.url);
    items.unshift(entry);
    localStorage.setItem(DL_HISTORY_KEY, JSON.stringify(items.slice(0, 8)));
    renderDownloadHistory();
}

function clearDownloadHistory() {
    localStorage.removeItem(DL_HISTORY_KEY);
    renderDownloadHistory();
}

function toggleDownloadHistory() {
    const section = document.getElementById("dl-history-section");
    const toggle = document.getElementById("dl-history-toggle");
    if (!section) return;
    const nowCollapsed = section.classList.toggle("collapsed");
    if (toggle) toggle.setAttribute("aria-expanded", String(!nowCollapsed));
}

function renderDownloadHistory() {
    const section = document.getElementById("dl-history-section");
    const list = document.getElementById("dl-history-list");
    const countEl = document.getElementById("dl-history-count");
    if (!section || !list) return;
    const items = loadHistory();
    if (!items.length) {
        section.style.display = "none";
        return;
    }
    section.style.display = "block";
    if (countEl) countEl.textContent = String(items.length);
    list.innerHTML = "";
    items.forEach((item) => {
        const row = document.createElement("div");
        row.className = "dl-history-item";
        row.innerHTML = `
            <div class="dl-history-meta">
                <div class="dl-history-title">${escapeHtml(item.title)}</div>
                <div class="dl-history-sub">${escapeHtml(item.platform)} • ${escapeHtml(item.url)}</div>
            </div>
            <div class="dl-history-actions">
                <button type="button" class="dl-paste-btn" data-action="load">Load</button>
                <a class="dl-paste-btn" href="/studio.html?url=${encodeURIComponent(item.url)}" style="text-decoration: none;">Clip</a>
            </div>
        `;
        row.querySelector('[data-action="load"]').addEventListener("click", () => {
            if (typeof window.ClipzDownloaderLoadUrl === "function") {
                window.ClipzDownloaderLoadUrl(item.url);
                return;
            }
            const input = document.getElementById("dl-url-input");
            if (input) {
                input.value = item.url;
                onDlUrlChange();
            }
            inspectVideoUrl(item.url);
        });
        list.appendChild(row);
    });
}
