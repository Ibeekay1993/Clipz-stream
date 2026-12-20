// Clipz Multi-Platform Video Downloader (AhaTik-inspired)
const MODAL_BASE_URL = "https://ibeekay1993--clipz-stream-fastapi-app.modal.run";
const DL_HISTORY_KEY = "clipz_downloader_history_v1";

let currentInspectedMedia = null;

document.addEventListener("DOMContentLoaded", () => {
    renderDownloadHistory();
    const params = new URLSearchParams(window.location.search);
    const rawUrl = (params.get("url") || "").trim();
    const rawText = (params.get("text") || "").trim();
    const extractedFromText = (rawText.match(/https?:\/\/[^\s]+/i) || [""])[0].trim();
    const incomingUrl = rawUrl || extractedFromText;
    if (incomingUrl) {
        const input = document.getElementById("dl-url-input");
        if (input) {
            input.value = incomingUrl;
            onDlUrlChange();
            inspectVideoUrl(incomingUrl);
        }
    } else {
        autoDetectClipboardForDownloader();
    }
    window.addEventListener("focus", autoDetectClipboardForDownloader);
    document.addEventListener("visibilitychange", () => {
        if (document.visibilityState === "visible") autoDetectClipboardForDownloader();
    });
});

function autoDetectClipboardForDownloader() {
    if (!window.ClipzClipboard || typeof window.ClipzClipboard.checkClipboard !== "function") return;
    const input = document.getElementById("dl-url-input");
    if (!input) return;
    // Don't overwrite a link the user is actively viewing/typing
    if (input.value.trim() && currentInspectedMedia) return;
    window.ClipzClipboard.checkClipboard((found) => {
        if (!found || !found.url) return;
        if (input.value.trim() === found.url) return;
        input.value = found.url;
        onDlUrlChange();
        showStatus(`${found.platform} link detected from clipboard — checking formats...`, false, true);
        inspectVideoUrl(found.url);
    });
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
    if (!input || !pill || !text) return;
    const platform = detectPlatformLabel(input.value);
    if (platform) {
        text.textContent = `${platform} link detected`;
        pill.style.display = "inline-flex";
    } else {
        pill.style.display = "none";
    }
}

async function pasteFromClipboard() {
    try {
        const clipText = (await navigator.clipboard.readText() || "").trim();
        const input = document.getElementById("dl-url-input");
        if (input && clipText) {
            input.value = clipText;
            onDlUrlChange();
            input.focus();
        }
    } catch (_err) {
        showStatus("Clipboard permission was blocked. Press Ctrl+V (or long-press Paste) inside the box.", true);
    }
}

function showStatus(message, isError = false, loading = false) {
    const box = document.getElementById("dl-status-box");
    const icon = document.getElementById("dl-status-icon");
    const text = document.getElementById("dl-status-text");
    if (!box || !icon || !text) return;
    document.getElementById("dl-apk-cta")?.remove();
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
    const url = input ? input.value.trim() : "";
    if (!url) {
        showStatus("Please paste a video link first.", true);
        return;
    }
    await inspectVideoUrl(url);
}

function showYouTubeAppNotice() {
    const box = document.getElementById("dl-status-box");
    const icon = document.getElementById("dl-status-icon");
    const text = document.getElementById("dl-status-text");
    if (!box || !icon || !text) return;
    document.getElementById("dl-apk-cta")?.remove();
    box.style.display = "flex";
    box.classList.remove("error");
    icon.className = "fa-solid fa-mobile-screen-button";
    icon.style.color = "var(--accent, #6ec932)";
    text.textContent = "YouTube downloads run free inside the Clipz Android app (using your phone's connection instead of paid proxy servers). TikTok, Instagram, X, Facebook, Twitch, and Kick links work directly here on the web.";
    const cta = document.createElement("a");
    cta.id = "dl-apk-cta";
    cta.href = "/clipz-android.apk";
    cta.download = "Clipz-Android.apk";
    cta.className = "btn btn-primary";
    cta.style.cssText = "margin-top:10px;display:inline-flex;align-items:center;gap:8px;padding:10px 16px;border-radius:8px;font-weight:600;text-decoration:none;";
    cta.innerHTML = '<i class="fa-solid fa-download"></i> Download Clipz Android App (.apk)';
    box.insertAdjacentElement("afterend", cta);
}

async function inspectVideoUrl(url) {
    const btn = document.getElementById("dl-inspect-btn");
    const previewCard = document.getElementById("dl-preview-card");
    if (previewCard) previewCard.style.display = "none";
    const isYt = /(?:youtube\.com|youtu\.be)\//i.test(url);
    const hasNative = window.ClipzAppBridge && window.ClipzAppBridge.isAvailable();
    if (isYt && !hasNative) {
        showYouTubeAppNotice();
        return;
    }
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> Checking...';
    }
    showStatus("Inspecting video link & available formats...", false, true);

    try {
        if (window.ClipzAppBridge && window.ClipzAppBridge.isAvailable() && window.ClipzAppBridge.isSupportedOnDeviceUrl(url)) {
            showStatus("Inspecting video directly on your phone (zero server blocks)...", false, true);
            const data = await window.ClipzAppBridge.inspectYouTube(url);
            currentInspectedMedia = data;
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
            body: JSON.stringify({ url })
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
            const isYt = /(?:youtube\.com|youtu\.be)\//i.test(url);
            if (isYt && !window.ClipzNative) {
                throw new Error("YouTube links work free in the Clipz Android app (tap 'Get Android App' in the sidebar). On the web, TikTok, Instagram, X, Facebook, Twitch, and Kick links work directly.");
            }
            throw new Error(data.detail || "Could not fetch video details. Check that the link is public.");
        }
        currentInspectedMedia = data;
        hideStatus();
        renderInspectedPreview(data);
        saveToHistory({
            url: data.webpage_url || url,
            title: data.title || "Video",
            platform: data.platform || "Web",
            savedAt: Date.now()
        });
    } catch (err) {
        showStatus(err.message || "Unable to inspect this video link. Please try again.", true);
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = '<i class="fa-solid fa-magnifying-glass"></i> Fetch Video';
        }
    }
}

function renderInspectedPreview(media) {
    const card = document.getElementById("dl-preview-card");
    const thumb = document.getElementById("dl-thumb");
    const dur = document.getElementById("dl-duration");
    const platformBadge = document.getElementById("dl-platform-badge");
    const noWmBadge = document.getElementById("dl-nowatermark-badge");
    const titleEl = document.getElementById("dl-video-title");
    const authorEl = document.getElementById("dl-video-author");
    const grid = document.getElementById("dl-options-grid");

    if (thumb) {
        if (media.thumbnail) {
            thumb.src = media.thumbnail;
            thumb.style.display = "block";
        } else {
            thumb.removeAttribute("src");
            thumb.style.display = "none";
        }
    }
    if (dur) {
        dur.textContent = media.duration ? formatDuration(media.duration) : "Video";
    }
    if (platformBadge) {
        platformBadge.innerHTML = `<i class="fa-solid fa-video"></i> ${escapeHtml(media.platform || "Web")}`;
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
        card.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
}

async function downloadMediaOption(qualityId, btnEl) {
    if (!currentInspectedMedia) return;
    const origHtml = btnEl ? btnEl.innerHTML : "";
    if (btnEl) {
        btnEl.disabled = true;
        btnEl.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> Preparing...';
    }
    showStatus("Preparing your download on the server...", false, true);

    try {
        const targetUrl = currentInspectedMedia.url || currentInspectedMedia.webpage_url;
        if (window.ClipzAppBridge && window.ClipzAppBridge.isAvailable() && window.ClipzAppBridge.isSupportedOnDeviceUrl(targetUrl)) {
            showStatus("Downloading video directly on your phone...", false, true);
            const res = await window.ClipzAppBridge.downloadYouTube(targetUrl, qualityId, (_pct, msg) => {
                if (msg) showStatus(msg, false, true);
            });
            showStatus(`Saved to phone: ${res.saved_to || res.filename}`, false, false);
            return;
        }
        const res = await fetch(`${MODAL_BASE_URL}/api/downloader/fetch`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                url: currentInspectedMedia.url || currentInspectedMedia.webpage_url,
                quality: qualityId
            })
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
            throw new Error(data.detail || "Download failed. Try another quality or link.");
        }
        const dlUrl = data.download_url;
        if (!dlUrl) throw new Error("Server did not return a download link.");

        triggerBrowserDownload(dlUrl, data.filename || "clipz_video.mp4");
        showStatus(`Download started: ${data.filename} (${formatBytes(data.size_bytes)})`, false, false);
    } catch (err) {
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

function renderDownloadHistory() {
    const section = document.getElementById("dl-history-section");
    const list = document.getElementById("dl-history-list");
    if (!section || !list) return;
    const items = loadHistory();
    if (!items.length) {
        section.style.display = "none";
        return;
    }
    section.style.display = "block";
    list.innerHTML = "";
    items.forEach((item) => {
        const row = document.createElement("div");
        row.className = "dl-history-item";
        row.innerHTML = `
            <div class="dl-history-meta">
                <div class="dl-history-title">${escapeHtml(item.title)}</div>
                <div class="dl-history-sub">${escapeHtml(item.platform)} • ${escapeHtml(item.url)}</div>
            </div>
            <div style="display: flex; gap: 6px; flex-shrink: 0;">
                <button type="button" class="dl-paste-btn" data-action="load">Load</button>
                <a class="dl-paste-btn" href="/studio.html?url=${encodeURIComponent(item.url)}" style="text-decoration: none;">Clip</a>
            </div>
        `;
        row.querySelector('[data-action="load"]').addEventListener("click", () => {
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
