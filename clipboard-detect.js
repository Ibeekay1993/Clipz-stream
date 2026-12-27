// Clipz Global Clipboard Auto-Detector
// Silently detects copied video links (TikTok, YouTube, Instagram, X, Facebook, Twitch, Kick, Pinterest, Vimeo)
// across every Clipz page (Home, Studio, Downloader, Workspace, Guide) without interrupting active jobs.
(() => {
    const LAST_KEY = "clipz_last_clipboard_url_v1";
    const DISMISS_KEY = "clipz_dismissed_clipboard_url_v1";
    const URL_RE = /https?:\/\/[^\s<>"'()]+/i;

    const PLATFORMS = [
        { match: "tiktok.com", label: "TikTok" },
        { match: "youtube.com", label: "YouTube" },
        { match: "youtu.be", label: "YouTube" },
        { match: "instagram.com", label: "Instagram" },
        { match: "facebook.com", label: "Facebook" },
        { match: "fb.watch", label: "Facebook" },
        { match: "twitter.com", label: "X" },
        { match: "x.com", label: "X" },
        { match: "twitch.tv", label: "Twitch" },
        { match: "kick.com", label: "Kick" },
        { match: "pinterest.com", label: "Pinterest" },
        { match: "pin.it", label: "Pinterest" },
        { match: "vimeo.com", label: "Vimeo" },
    ];

    let listenersBound = false;
    let retryTimers = [];
    let lastPointerCheckMs = 0;

    function normalizeComparableUrl(rawUrl) {
        if (!rawUrl || typeof rawUrl !== "string") return "";
        const m = rawUrl.trim().match(URL_RE);
        if (!m) return "";
        const candidate = m[0].replace(/[.,;:!?)\]]+$/, "");
        try {
            return new URL(candidate).toString();
        } catch {
            return candidate;
        }
    }

    function detectVideoUrl(rawText) {
        if (!rawText || typeof rawText !== "string") return null;
        const m = rawText.match(URL_RE);
        if (!m) return null;
        const candidate = m[0].replace(/[.,;:!?)\]]+$/, "");
        try {
            const parsed = new URL(candidate);
            if (parsed.protocol !== "https:" && parsed.protocol !== "http:") return null;
            const host = parsed.hostname.toLowerCase().replace(/^www\./, "");
            const plat = PLATFORMS.find((p) => host === p.match || host.endsWith("." + p.match));
            if (!plat) return null;
            return { url: parsed.toString(), platform: plat.label, host };
        } catch {
            return null;
        }
    }

    function hasNativeClipboard() {
        try {
            return Boolean(window.ClipzNative && typeof window.ClipzNative.getClipboardText === "function");
        } catch {
            return false;
        }
    }

    async function readClipboardRaw() {
        try {
            if (hasNativeClipboard()) {
                const nativeText = window.ClipzNative.getClipboardText();
                if (nativeText) return String(nativeText);
            }
        } catch {}
        try {
            if (navigator.clipboard && typeof navigator.clipboard.readText === "function") {
                return (await navigator.clipboard.readText()) || "";
            }
        } catch {}
        return "";
    }

    function getDismissedUrl() {
        try {
            return sessionStorage.getItem(DISMISS_KEY) || "";
        } catch {
            return "";
        }
    }

    function dismissUrl(url) {
        try {
            sessionStorage.setItem(DISMISS_KEY, url || "");
        } catch {}
    }

    function getActivePageUrl() {
        try {
            if (typeof window.__clipzGetActivePageUrl === "function") {
                const custom = normalizeComparableUrl(window.__clipzGetActivePageUrl());
                if (custom) return custom;
            }
        } catch {}
        const candidates = [
            document.getElementById("dl-url-input")?.value,
            document.getElementById("yt-url-input")?.value,
            window.__clipzStudioActiveUrl,
            document.getElementById("hero-quick-url")?.value,
        ];
        for (const raw of candidates) {
            const norm = normalizeComparableUrl(raw);
            if (norm) return norm;
        }
        return "";
    }

    async function peekClipboard({ respectDismissed = true } = {}) {
        const text = await readClipboardRaw();
        const found = detectVideoUrl(text);
        if (!found) return null;
        const dismissed = getDismissedUrl();
        if (respectDismissed && dismissed === found.url) return null;
        // Once the user copies a different supported video link, allow the earlier dismissed one again later
        if (dismissed && dismissed !== found.url) {
            try { sessionStorage.removeItem(DISMISS_KEY); } catch {}
        }
        return found;
    }

    async function checkClipboard(onDetected, { ignoreLast = false } = {}) {
        const found = await peekClipboard({ respectDismissed: true });
        if (!found) return null;
        try {
            if (!ignoreLast && sessionStorage.getItem(LAST_KEY) === found.url) return null;
            sessionStorage.setItem(LAST_KEY, found.url);
        } catch {}
        if (typeof onDetected === "function") onDetected(found);
        return found;
    }

    function getBannerSlot() {
        return (
            document.getElementById("clipz-global-clipboard-slot") ||
            document.getElementById("home-clipboard-slot")
        );
    }

    function hideBanner(slot) {
        const target = slot || getBannerSlot();
        if (!target) return;
        target.hidden = true;
        target.dataset.renderedUrl = "";
        target.innerHTML = "";
    }

    function renderBanner(found) {
        const slot = getBannerSlot();
        if (!slot) return;

        const activeUrl = getActivePageUrl();
        if (!found || (activeUrl && found.url === activeUrl)) {
            hideBanner(slot);
            return;
        }

        if (!slot.hidden && slot.dataset.renderedUrl === found.url) {
            return;
        }

        const shortUrl = found.url.length > 52 ? found.url.slice(0, 49) + "..." : found.url;
        const esc = (s) =>
            String(s || "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
        const enc = encodeURIComponent(found.url);

        slot.dataset.renderedUrl = found.url;
        slot.innerHTML = `
            <div class="clip-banner" role="status" aria-live="polite">
                <div class="clip-banner-info">
                    <span class="clip-banner-dot" aria-hidden="true"></span>
                    <span class="clip-banner-text">
                        <strong>New ${esc(found.platform)} link detected</strong>
                        <span class="clip-banner-url">${esc(shortUrl)}</span>
                    </span>
                </div>
                <div class="clip-banner-actions">
                    <a class="clip-banner-btn primary" data-clip-action="download" href="/downloader.html?url=${enc}">Download now</a>
                    <a class="clip-banner-btn" data-clip-action="clip" href="/studio.html?url=${enc}">Clip now</a>
                    <button type="button" class="clip-banner-close" aria-label="Dismiss">&times;</button>
                </div>
            </div>
        `;
        slot.hidden = false;

        slot.querySelector('[data-clip-action="download"]')?.addEventListener("click", (e) => {
            if (typeof window.ClipzDownloaderLoadUrl === "function") {
                e.preventDefault();
                hideBanner(slot);
                window.ClipzDownloaderLoadUrl(found.url);
            }
        });

        slot.querySelector(".clip-banner-close")?.addEventListener("click", () => {
            dismissUrl(found.url);
            hideBanner(slot);
        });
    }

    async function refreshBanner() {
        const found = await peekClipboard({ respectDismissed: true });
        renderBanner(found);
        return found;
    }

    function scheduleChecks() {
        retryTimers.forEach((id) => clearTimeout(id));
        retryTimers = [];
        refreshBanner();
        // Android 10+ window focus / clipboard grant often lands slightly after WebView resume
        [180, 600, 1300].forEach((ms) => {
            retryTimers.push(setTimeout(() => {
                if (document.visibilityState !== "hidden") {
                    refreshBanner();
                }
            }, ms));
        });
    }

    function attachGlobalClipboardBanner() {
        if (!getBannerSlot()) return;
        scheduleChecks();

        if (listenersBound) return;
        listenersBound = true;

        window.addEventListener("focus", scheduleChecks);
        window.addEventListener("pageshow", scheduleChecks);
        window.addEventListener("clipz:app-focus", scheduleChecks);
        document.addEventListener("visibilitychange", () => {
            if (document.visibilityState === "visible") scheduleChecks();
        });

        document.addEventListener(
            "pointerdown",
            () => {
                const now = Date.now();
                if (now - lastPointerCheckMs < 1200) return;
                lastPointerCheckMs = now;
                if (hasNativeClipboard()) {
                    refreshBanner();
                    return;
                }
                if (navigator.permissions && typeof navigator.permissions.query === "function") {
                    navigator.permissions
                        .query({ name: "clipboard-read" })
                        .then((status) => {
                            if (status && status.state === "granted") refreshBanner();
                        })
                        .catch(() => {});
                }
            },
            { passive: true }
        );

        // Inside Clipz Android APK, getClipboardText() has zero prompt cost; poll gently while visible
        if (hasNativeClipboard()) {
            setInterval(() => {
                if (document.visibilityState === "visible") {
                    refreshBanner();
                }
            }, 1500);
        }
    }

    window.ClipzClipboard = {
        detectVideoUrl,
        peekClipboard,
        checkClipboard,
        dismissUrl,
        refreshBanner,
        hideBanner,
        attachGlobalClipboardBanner,
        attachHomeClipboardBanner: attachGlobalClipboardBanner,
    };

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", attachGlobalClipboardBanner);
    } else {
        attachGlobalClipboardBanner();
    }
})();
