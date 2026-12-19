// Clipz Clipboard Auto-Detector
// Silently detects copied video links (TikTok, YouTube, Instagram, X, Facebook, Twitch, Kick, Pinterest, Vimeo)
// on page load and whenever returning to the app/tab. Zero nagging alerts if permission is blocked.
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

    async function readClipboardRaw() {
        try {
            if (window.ClipzNative && typeof window.ClipzNative.getClipboardText === "function") {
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

    async function checkClipboard(onDetected, { ignoreLast = false } = {}) {
        const text = await readClipboardRaw();
        const found = detectVideoUrl(text);
        if (!found) return null;
        try {
            if (sessionStorage.getItem(DISMISS_KEY) === found.url) return null;
            if (!ignoreLast && sessionStorage.getItem(LAST_KEY) === found.url) return null;
            sessionStorage.setItem(LAST_KEY, found.url);
        } catch {}
        if (typeof onDetected === "function") onDetected(found);
        return found;
    }

    function dismissUrl(url) {
        try {
            sessionStorage.setItem(DISMISS_KEY, url);
        } catch {}
    }

    function attachHomeClipboardBanner() {
        const slot = document.getElementById("home-clipboard-slot");
        if (!slot) return;

        const render = (found) => {
            if (!found) return;
            const shortUrl = found.url.length > 52 ? found.url.slice(0, 49) + "..." : found.url;
            const enc = encodeURIComponent(found.url);
            slot.innerHTML = `
                <div class="clip-banner" role="status">
                    <div class="clip-banner-info">
                        <span class="clip-banner-dot" aria-hidden="true"></span>
                        <span class="clip-banner-text">
                            <strong>${found.platform} link detected</strong>
                            <span class="clip-banner-url">${shortUrl.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]))}</span>
                        </span>
                    </div>
                    <div class="clip-banner-actions">
                        <a class="clip-banner-btn primary" href="/downloader.html?url=${enc}">Download</a>
                        <a class="clip-banner-btn" href="/studio.html?url=${enc}">Clip in Studio</a>
                        <button type="button" class="clip-banner-close" aria-label="Dismiss">&times;</button>
                    </div>
                </div>
            `;
            slot.hidden = false;
            slot.querySelector(".clip-banner-close")?.addEventListener("click", () => {
                dismissUrl(found.url);
                slot.hidden = true;
                slot.innerHTML = "";
            });
        };

        const run = () => checkClipboard(render, { ignoreLast: true });
        run();
        window.addEventListener("focus", run);
        document.addEventListener("visibilitychange", () => {
            if (document.visibilityState === "visible") run();
        });
    }

    window.ClipzClipboard = {
        detectVideoUrl,
        checkClipboard,
        dismissUrl,
        attachHomeClipboardBanner,
    };

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", attachHomeClipboardBanner);
    } else {
        attachHomeClipboardBanner();
    }
})();
