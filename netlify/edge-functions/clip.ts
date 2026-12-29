import type { Context } from "https://edge.netlify.com";

const MODAL_BASE = "https://ibeekay1993--clipz-stream-fastapi-app.modal.run";
const R2_DEFAULT_BASE = "https://pub-36d42cb5d4964f29ad7e5a6a291e41d0.r2.dev";
const SUPABASE_HOST = "tmfpcjbskawwqjsxeoqs.supabase.co";
const DEFAULT_OG_IMAGE = "https://studio.claimspilot.online/og-preview.jpg";

function escHtml(val: string): string {
    return val
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
}

function resolveTrustedVideoUrl(urlParams: URLSearchParams): string | null {
    const f = (urlParams.get("f") || "").trim().replace(/^\/+/, "");
    const m = (urlParams.get("m") || "").trim().replace(/^\/+/, "");
    let raw = (urlParams.get("v") || "").trim();

    if (!raw && f && !f.includes("..") && f.toLowerCase().endsWith(".mp4")) {
        raw = `${R2_DEFAULT_BASE}/${f}`;
    } else if (!raw && m && !m.includes("..") && !m.includes("/") && m.toLowerCase().endsWith(".mp4")) {
        raw = `${MODAL_BASE}/clips/${m}`;
    } else if (raw.startsWith("/clips/")) {
        raw = `${MODAL_BASE}${raw}`;
    }
    if (!raw) return null;

    let parsed: URL;
    try {
        parsed = new URL(raw);
    } catch {
        return null;
    }
    if (parsed.protocol !== "https:") return null;

    const host = parsed.hostname.toLowerCase().replace(/\.$/, "");
    const path = parsed.pathname || "";
    if (!path || path.includes("..") || !path.toLowerCase().endsWith(".mp4")) {
        return null;
    }

    const modalHost = new URL(MODAL_BASE).hostname.toLowerCase();
    const isModalClip = host === modalHost && path.startsWith("/clips/");
    const isR2Clip = host.endsWith(".r2.dev");
    const isSupabaseClip = host === SUPABASE_HOST && path.includes("/storage/v1/object/");
    if (!isModalClip && !isR2Clip && !isSupabaseClip) {
        return null;
    }
    return `${parsed.origin}${path}`;
}

async function resolvePoster(videoUrl: string): Promise<{ url: string; width: number; height: number }> {
    const posterCandidate = videoUrl.replace(/\.mp4$/i, ".jpg");
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 750);
    try {
        const res = await fetch(posterCandidate, {
            method: "HEAD",
            redirect: "manual",
            signal: controller.signal,
        });
        if (res.status === 200) {
            return { url: posterCandidate, width: 540, height: 960 };
        }
    } catch {
        // Fast fallback on timeout/network hiccup so WhatsApp/X crawlers never wait >1s
    } finally {
        clearTimeout(timer);
    }
    return { url: DEFAULT_OG_IMAGE, width: 1200, height: 630 };
}

export default async function handler(req: Request, _context: Context): Promise<Response> {
    const reqUrl = new URL(req.url);
    const videoUrl = resolveTrustedVideoUrl(reqUrl.searchParams);
    if (!videoUrl) {
        return new Response("Invalid or missing clip URL.", {
            status: 400,
            headers: { "content-type": "text/plain; charset=utf-8" },
        });
    }

    const rawTitle = (reqUrl.searchParams.get("t") || "").replace(/\s+/g, " ").trim().slice(0, 96);
    const cleanTitle = rawTitle || "Clipz Vertical Clip";
    const poster = await resolvePoster(videoUrl);

    const canonicalUrl = `${reqUrl.origin}/clip${reqUrl.search}`;
    const downloadHref = `${MODAL_BASE}/api/download?url=${encodeURIComponent(videoUrl)}&name=${encodeURIComponent(cleanTitle)}`;
    const desc = "Watch and download this captioned vertical clip created in Clipz Studio.";

    const htmlBody = `<!doctype html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
    <title>${escHtml(cleanTitle)} — Clipz</title>
    <meta name="description" content="${escHtml(desc)}">
    <link rel="canonical" href="${escHtml(canonicalUrl)}">
    <link rel="icon" type="image/png" href="https://studio.claimspilot.online/clipz-logo.png">
    <meta property="og:site_name" content="Clipz">
    <meta property="og:type" content="website">
    <meta property="og:url" content="${escHtml(canonicalUrl)}">
    <meta property="og:title" content="${escHtml(cleanTitle)}">
    <meta property="og:description" content="${escHtml(desc)}">
    <meta property="og:image" content="${escHtml(poster.url)}">
    <meta property="og:image:secure_url" content="${escHtml(poster.url)}">
    <meta property="og:image:type" content="image/jpeg">
    <meta property="og:image:width" content="${poster.width}">
    <meta property="og:image:height" content="${poster.height}">
    <meta property="og:video" content="${escHtml(videoUrl)}">
    <meta property="og:video:secure_url" content="${escHtml(videoUrl)}">
    <meta property="og:video:type" content="video/mp4">
    <meta property="og:video:width" content="1080">
    <meta property="og:video:height" content="1920">
    <meta name="twitter:card" content="summary_large_image">
    <meta name="twitter:url" content="${escHtml(canonicalUrl)}">
    <meta name="twitter:title" content="${escHtml(cleanTitle)}">
    <meta name="twitter:description" content="${escHtml(desc)}">
    <meta name="twitter:image" content="${escHtml(poster.url)}">
    <style>
        * { box-sizing: border-box; margin: 0; padding: 0; }
        body {
            min-height: 100vh;
            background: #0f1318;
            color: #eef2f6;
            font: 400 15px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
            display: flex;
            flex-direction: column;
            align-items: center;
            justify-content: center;
            padding: 24px 16px;
        }
        .wrap {
            width: min(420px, 100%);
            background: #171c23;
            border: 1px solid rgba(236, 241, 248, 0.12);
            border-radius: 16px;
            overflow: hidden;
            box-shadow: 0 24px 60px rgba(0, 0, 0, 0.45);
        }
        video {
            width: 100%;
            max-height: 70vh;
            display: block;
            background: #0b0e12;
        }
        .meta { padding: 16px; display: grid; gap: 12px; }
        .title { font-size: 16px; font-weight: 600; color: #eef2f6; line-height: 1.35; }
        .actions { display: flex; gap: 8px; flex-wrap: wrap; }
        .btn {
            flex: 1;
            min-width: 130px;
            height: 40px;
            padding: 0 14px;
            border-radius: 9px;
            display: inline-flex;
            align-items: center;
            justify-content: center;
            text-decoration: none;
            font-size: 13.5px;
            font-weight: 600;
        }
        .btn-primary { background: #3fa668; color: #07140c; }
        .btn-secondary { background: #202630; color: #eef2f6; border: 1px solid rgba(236,241,248,0.14); }
    </style>
</head>
<body>
    <main class="wrap">
        <video src="${escHtml(videoUrl)}" poster="${escHtml(poster.url)}" controls playsinline preload="metadata"></video>
        <div class="meta">
            <h1 class="title">${escHtml(cleanTitle)}</h1>
            <div class="actions">
                <a class="btn btn-primary" href="${escHtml(downloadHref)}">Download MP4</a>
                <a class="btn btn-secondary" href="https://studio.claimspilot.online/studio.html">Open Clipz Studio</a>
            </div>
        </div>
    </main>
</body>
</html>`;

    return new Response(htmlBody, {
        status: 200,
        headers: {
            "content-type": "text/html; charset=utf-8",
            "cache-control": "public, max-age=300",
        },
    });
}
