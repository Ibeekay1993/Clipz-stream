// Clipz Direct Social Publishing Client & Modal (Native OAuth Free + Unified Relay APIs)
(() => {
    const DEFAULT_BACKEND_URL = "https://ibeekay1993--clipz-stream-fastapi-app.modal.run";
    const PLATFORMS = [
        { id: "x", label: "X (Twitter)", limit: 280, native: true, note: "Direct MP4 upload + tweet" },
        { id: "tiktok", label: "TikTok", limit: 2200, native: true, note: "R2 PULL_FROM_URL video post" },
        { id: "youtube", label: "YouTube Shorts", limit: 100, native: true, note: "Resumable vertical #Shorts upload" },
        { id: "instagram", label: "Instagram Reels", limit: 2200, native: false, note: "Via Unified Relay API" },
        { id: "linkedin", label: "LinkedIn", limit: 3000, native: false, note: "Via Unified Relay API" },
    ];

    function backendBase() {
        return String((window.CLIPZ_CONFIG && window.CLIPZ_CONFIG.backendUrl) || DEFAULT_BACKEND_URL).replace(/\/$/, "");
    }

    function authHeaders() {
        const base = { "Content-Type": "application/json" };
        if (window.ClipzAuth && typeof window.ClipzAuth.getAuthHeaders === "function") {
            return { ...base, ...window.ClipzAuth.getAuthHeaders() };
        }
        try {
            const s = JSON.parse(localStorage.getItem("clipz_session") || "null");
            if (s && s.access_token) base.Authorization = "Bearer " + s.access_token;
        } catch {}
        return base;
    }

    function isSignedIn() {
        const h = authHeaders();
        return Boolean(h.Authorization);
    }

    function esc(v) {
        return String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
    }

    async function getStatus() {
        const r = await fetch(`${backendBase()}/api/publish/status`, { headers: authHeaders() });
        if (!r.ok) throw new Error("Could not load publishing status.");
        return r.json();
    }

    async function getHistory() {
        if (!isSignedIn()) return { history: [] };
        const r = await fetch(`${backendBase()}/api/publish/history`, { headers: authHeaders() });
        if (!r.ok) return { history: [] };
        return r.json();
    }

    async function connect(platform, returnTo = "/workspace/?view=connections") {
        if (!isSignedIn()) {
            if (window.ClipzAuth && typeof window.ClipzAuth.openAuthModal === "function") {
                window.ClipzAuth.openAuthModal("signin");
            }
            throw new Error("Sign in to Clipz first to connect your social accounts.");
        }
        const r = await fetch(`${backendBase()}/api/publish/oauth/start`, {
            method: "POST",
            headers: authHeaders(),
            body: JSON.stringify({ platform, return_to: returnTo }),
        });
        const data = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(data.detail || `Could not start ${platform} OAuth.`);
        window.location.href = data.auth_url;
    }

    async function disconnect(platform) {
        const r = await fetch(`${backendBase()}/api/publish/connections/${encodeURIComponent(platform)}`, {
            method: "DELETE",
            headers: authHeaders(),
        });
        const data = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(data.detail || "Could not disconnect account.");
        return data;
    }

    async function publishVideo({ platform, videoUrl, title, caption, provider = "auto", privacy = "public" }) {
        if (!isSignedIn()) {
            if (window.ClipzAuth && typeof window.ClipzAuth.openAuthModal === "function") {
                window.ClipzAuth.openAuthModal("signin");
            }
            throw new Error("Sign in to Clipz first to publish videos directly.");
        }
        const r = await fetch(`${backendBase()}/api/publish/video`, {
            method: "POST",
            headers: authHeaders(),
            body: JSON.stringify({
                platform,
                video_url: videoUrl,
                title: title || "",
                caption: caption || "",
                provider,
                privacy,
            }),
        });
        const data = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(data.detail || "Direct video publish failed.");
        return data;
    }

    async function schedulePost({ platform, videoUrl, scheduledFor, title, caption, provider = "auto", privacy = "public" }) {
        if (!isSignedIn()) {
            if (window.ClipzAuth && typeof window.ClipzAuth.openAuthModal === "function") {
                window.ClipzAuth.openAuthModal("signin");
            }
            throw new Error("Sign in to Clipz first to schedule posts.");
        }
        const r = await fetch(`${backendBase()}/api/publish/schedule`, {
            method: "POST",
            headers: authHeaders(),
            body: JSON.stringify({
                platform,
                video_url: videoUrl,
                scheduled_for: scheduledFor,
                title: title || "",
                caption: caption || "",
                provider,
                privacy,
            }),
        });
        const data = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(data.detail || "Could not schedule post.");
        return data;
    }

    async function getScheduledPosts() {
        if (!isSignedIn()) return { scheduled: [] };
        const r = await fetch(`${backendBase()}/api/publish/scheduled`, { headers: authHeaders() });
        if (!r.ok) return { scheduled: [] };
        return r.json();
    }

    async function cancelScheduledPost(scheduleId) {
        const r = await fetch(`${backendBase()}/api/publish/scheduled/${encodeURIComponent(scheduleId)}`, {
            method: "DELETE",
            headers: authHeaders(),
        });
        if (!r.ok) throw new Error("Could not cancel scheduled post.");
        return r.json();
    }

    function ensureModalStyles() {
        if (document.getElementById("clipz-publish-modal-css")) return;
        const style = document.createElement("style");
        style.id = "clipz-publish-modal-css";
        style.textContent = `
            .cp-backdrop { position: fixed; inset: 0; z-index: 3000; background: rgba(6, 7, 9, 0.82); backdrop-filter: blur(8px); display: grid; place-items: center; padding: 16px; }
            .cp-modal { width: 100%; max-width: 520px; background: #171a1f; border: 1px solid rgba(240, 244, 248, 0.14); border-radius: 14px; padding: 18px; color: #f2f4f7; font-family: "Geist", system-ui, sans-serif; display: grid; gap: 12px; max-height: 90vh; overflow-y: auto; }
            .cp-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
            .cp-head h3 { margin: 0; font-size: 16px; font-weight: 600; }
            .cp-close { width: 32px; height: 32px; border-radius: 8px; border: 1px solid rgba(240, 244, 248, 0.12); background: #1f242b; color: #f2f4f7; cursor: pointer; font-size: 16px; }
            .cp-platforms { display: grid; grid-template-columns: repeat(auto-fit, minmax(92px, 1fr)); gap: 6px; }
            .cp-plat-btn { border: 1px solid rgba(240, 244, 248, 0.12); background: #111316; color: #9aa4b2; border-radius: 10px; padding: 9px 8px; text-align: left; cursor: pointer; display: grid; gap: 3px; transition: border-color 140ms ease, background-color 140ms ease; }
            .cp-plat-btn.active { border-color: rgba(94, 194, 133, 0.55); background: #1f242b; color: #eef2f6; }
            .cp-plat-name { font-size: 12.5px; font-weight: 600; }
            .cp-plat-badge { font-size: 10.5px; font-family: "Geist Mono", monospace; color: #8490a0; }
            .cp-plat-badge.ok { color: #5ec285; }
            .cp-row { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
            .cp-field { display: grid; gap: 5px; }
            .cp-field label { font-size: 12px; color: #9aa4b2; display: flex; justify-content: space-between; }
            .cp-input, .cp-textarea, .cp-select { width: 100%; background: #111316; border: 1px solid rgba(240, 244, 248, 0.12); border-radius: 8px; padding: 8px 10px; color: #f2f4f7; font: inherit; font-size: 13px; }
            .cp-textarea { min-height: 76px; resize: vertical; }
            .cp-status { font-size: 12.5px; padding: 9px 11px; border-radius: 8px; background: #111316; border: 1px solid rgba(240, 244, 248, 0.1); color: #9aa4b2; }
            .cp-status.ok { border-color: rgba(94, 194, 133, 0.45); color: #5ec285; }
            .cp-status.err { border-color: rgba(229, 72, 77, 0.45); color: #ff8b8f; }
            .cp-actions { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
            .cp-btn-primary { height: 38px; padding: 0 16px; border-radius: 8px; border: 0; background: #f2f4f7; color: #0b0c0e; font: inherit; font-size: 13.5px; font-weight: 600; cursor: pointer; }
            .cp-btn-primary:disabled { opacity: 0.55; cursor: not-allowed; }
            .cp-btn-secondary { height: 38px; padding: 0 12px; border-radius: 8px; border: 1px solid rgba(240, 244, 248, 0.14); background: #1f242b; color: #f2f4f7; font: inherit; font-size: 13px; cursor: pointer; text-decoration: none; display: inline-flex; align-items: center; }
        `;
        document.head.appendChild(style);
    }

    async function openExportModal({ videoUrl, title = "", caption = "", platform = "x" }) {
        ensureModalStyles();
        const existing = document.getElementById("clipz-publish-backdrop");
        if (existing) existing.remove();

        let statusData = { authenticated: false, capabilities: { native: {}, unified: {}, any_unified: false }, connections: [] };
        try {
            statusData = await getStatus();
        } catch {}

        const connMap = {};
        (statusData.connections || []).forEach((c) => {
            connMap[c.platform] = c;
        });

        let selectedPlatform = PLATFORMS.some((p) => p.id === platform) ? platform : "x";
        const backdrop = document.createElement("div");
        backdrop.id = "clipz-publish-backdrop";
        backdrop.className = "cp-backdrop";

        const hasNativeShareBridge = Boolean(
            window.ClipzAppBridge &&
            typeof window.ClipzAppBridge.shareVideoFile === "function" &&
            window.ClipzAppBridge.isAvailable()
        );

        const badgeFor = (p) => {
            if (connMap[p.id]) return { text: connMap[p.id].account_handle || "Connected", ok: true };
            if (statusData.capabilities?.any_unified) return { text: "Unified API", ok: true };
            if (statusData.capabilities?.native?.[p.id]) return { text: "Connect free", ok: false };
            if (hasNativeShareBridge && (p.id === "x" || p.id === "tiktok" || p.id === "youtube")) {
                return { text: "Phone app", ok: true };
            }
            return { text: "Setup optional", ok: false };
        };

        backdrop.innerHTML = `
            <div class="cp-modal" role="dialog" aria-modal="true" aria-label="Export video directly to social media">
                <div class="cp-head">
                    <h3>Export video directly</h3>
                    <button type="button" class="cp-close" id="cp-close" aria-label="Close">&times;</button>
                </div>

                <div class="cp-platforms" id="cp-platforms">
                    ${PLATFORMS.map((p) => {
                        const b = badgeFor(p);
                        return `
                            <button type="button" class="cp-plat-btn ${p.id === selectedPlatform ? "active" : ""}" data-platform="${p.id}">
                                <span class="cp-plat-name">${esc(p.label)}</span>
                                <span class="cp-plat-badge ${b.ok ? "ok" : ""}">${esc(b.text)}</span>
                            </button>
                        `;
                    }).join("")}
                </div>

                <div class="cp-row">
                    <div class="cp-field">
                        <label for="cp-provider">Publishing engine</label>
                        <select id="cp-provider" class="cp-select">
                            <option value="auto">Auto (Native Free -> Unified)</option>
                            <option value="native">Native OAuth (Free)</option>
                            <option value="ayrshare">Unified · Ayrshare API</option>
                            <option value="upload_post">Unified · Upload-Post API</option>
                        </select>
                    </div>
                    <div class="cp-field">
                        <label for="cp-privacy">Visibility</label>
                        <select id="cp-privacy" class="cp-select">
                            <option value="public">Public</option>
                            <option value="unlisted">Unlisted / Friends</option>
                            <option value="private">Private / Draft</option>
                        </select>
                    </div>
                </div>

                <div class="cp-field">
                    <label for="cp-title">Video title</label>
                    <input id="cp-title" class="cp-input" value="${esc(title)}" placeholder="Short hook title">
                </div>

                <div class="cp-field">
                    <label for="cp-caption"><span>Caption / Post text</span><span id="cp-char-count">0 / 280</span></label>
                    <textarea id="cp-caption" class="cp-textarea" placeholder="Write the post text that accompanies your MP4 video...">${esc(caption || title)}</textarea>
                </div>

                <div class="cp-field">
                    <label for="cp-schedule-at"><span>Schedule for later (optional)</span><span style="font-size:11px;color:#8490a0;">Auto-posted when connected</span></label>
                    <input id="cp-schedule-at" type="datetime-local" class="cp-input">
                </div>

                <div class="cp-status" id="cp-status">
                    Uploads the actual MP4 video file directly (not a link). Manage connected accounts anytime in Workspace -> Connections.
                </div>

                <div class="cp-actions">
                    <a class="cp-btn-secondary" href="/workspace/?view=connections">Manage connections</a>
                    <div style="display:flex; gap:8px;">
                        <button type="button" class="cp-btn-secondary" id="cp-connect-btn" style="display:none;">Connect account</button>
                        <button type="button" class="cp-btn-primary" id="cp-submit-btn">Export MP4 Now</button>
                    </div>
                </div>
            </div>
        `;

        document.body.appendChild(backdrop);

        const close = () => backdrop.remove();
        backdrop.querySelector("#cp-close").addEventListener("click", close);
        backdrop.addEventListener("click", (e) => {
            if (e.target === backdrop) close();
        });

        const captionEl = backdrop.querySelector("#cp-caption");
        const countEl = backdrop.querySelector("#cp-char-count");
        const connectBtn = backdrop.querySelector("#cp-connect-btn");
        const submitBtn = backdrop.querySelector("#cp-submit-btn");
        const statusEl = backdrop.querySelector("#cp-status");
        const schedEl = backdrop.querySelector("#cp-schedule-at");

        const refreshUi = () => {
            const meta = PLATFORMS.find((p) => p.id === selectedPlatform) || PLATFORMS[0];
            const len = captionEl.value.length;
            countEl.textContent = `${len} / ${meta.limit}`;
            countEl.style.color = len > meta.limit ? "#ff8b8f" : "#9fb0c3";

            const isConn = Boolean(connMap[selectedPlatform]);
            const hasCloudKey = Boolean(statusData.capabilities?.native?.[selectedPlatform] || statusData.capabilities?.any_unified);
            const canNativeConnect = meta.native && !isConn && Boolean(statusData.capabilities?.native?.[selectedPlatform]);
            connectBtn.style.display = canNativeConnect ? "inline-flex" : "none";
            connectBtn.textContent = `Connect ${meta.label}`;
            const hasScheduleTime = Boolean(schedEl && schedEl.value);
            if (hasScheduleTime) {
                submitBtn.textContent = `Schedule ${meta.label} post`;
                statusEl.className = "cp-status";
                statusEl.textContent = "Queues this MP4 in Scheduled Posts and publishes automatically at your chosen time.";
            } else if (!hasCloudKey && hasNativeShareBridge) {
                submitBtn.textContent = `Share MP4 to ${meta.label} app`;
                statusEl.className = "cp-status";
                statusEl.textContent = `Opens ${meta.label} on your phone with the actual MP4 video ready and your caption copied to clipboard.`;
            } else if (!hasCloudKey) {
                submitBtn.textContent = `Save MP4 & copy caption`;
                statusEl.className = "cp-status";
                statusEl.textContent = `Use the Share button to post straight through ${meta.label}, or click below to copy your caption and save the MP4.`;
            } else {
                submitBtn.textContent = `Export MP4 to ${meta.label}`;
            }
        };

        backdrop.querySelectorAll(".cp-plat-btn").forEach((btn) => {
            btn.addEventListener("click", () => {
                selectedPlatform = btn.dataset.platform;
                backdrop.querySelectorAll(".cp-plat-btn").forEach((b) => b.classList.toggle("active", b === btn));
                refreshUi();
            });
        });

        captionEl.addEventListener("input", refreshUi);
        if (schedEl) schedEl.addEventListener("change", refreshUi);
        refreshUi();

        connectBtn.addEventListener("click", async () => {
            try {
                connectBtn.disabled = true;
                await connect(selectedPlatform, location.pathname + location.search);
            } catch (err) {
                statusEl.className = "cp-status err";
                statusEl.textContent = err.message;
                connectBtn.disabled = false;
            }
        });

        submitBtn.addEventListener("click", async () => {
            const schedLocal = schedEl ? schedEl.value : "";
            if (schedLocal) {
                submitBtn.disabled = true;
                submitBtn.textContent = "Scheduling...";
                statusEl.className = "cp-status";
                try {
                    const isoUtc = new Date(schedLocal).toISOString();
                    const res = await schedulePost({
                        platform: selectedPlatform,
                        videoUrl,
                        scheduledFor: isoUtc,
                        title: backdrop.querySelector("#cp-title").value.trim(),
                        caption: captionEl.value.trim(),
                        provider: backdrop.querySelector("#cp-provider").value,
                        privacy: backdrop.querySelector("#cp-privacy").value,
                    });
                    statusEl.className = "cp-status ok";
                    statusEl.innerHTML = `Scheduled for ${esc(new Date(res.job.scheduled_for).toLocaleString())}. View anytime in <a href="/workspace/?view=scheduled" style="color:#5ec285;text-decoration:underline;">Workspace -> Scheduled</a>.`;
                    submitBtn.textContent = "Scheduled";
                } catch (err) {
                    statusEl.className = "cp-status err";
                    statusEl.textContent = err.message || "Could not schedule post.";
                    submitBtn.disabled = false;
                    refreshUi();
                }
                return;
            }
            const hasCloudKey = Boolean(
                connMap[selectedPlatform] ||
                statusData.capabilities?.native?.[selectedPlatform] ||
                statusData.capabilities?.any_unified
            );
            if (!hasCloudKey && hasNativeShareBridge) {
                submitBtn.disabled = true;
                submitBtn.textContent = "Opening app share...";
                statusEl.className = "cp-status";
                statusEl.textContent = "Preparing MP4 & copying caption...";
                try {
                    await window.ClipzAppBridge.shareVideoFile(
                        {
                            videoUrl,
                            title: backdrop.querySelector("#cp-title").value.trim(),
                            caption: captionEl.value.trim(),
                            targetApp: selectedPlatform,
                        },
                        (_pct, msg) => { if (msg) statusEl.textContent = msg; }
                    );
                    close();
                } catch (err) {
                    statusEl.className = "cp-status err";
                    statusEl.textContent = err.message || "Could not share MP4 file.";
                    submitBtn.disabled = false;
                    refreshUi();
                }
                return;
            }
            if (!hasCloudKey && !hasNativeShareBridge) {
                submitBtn.disabled = true;
                const capText = captionEl.value.trim();
                try {
                    if (capText && navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
                        await navigator.clipboard.writeText(capText).catch(() => {});
                    }
                } catch {}
                const safeName = (backdrop.querySelector("#cp-title").value.trim() || "clipz_video").replace(/[^a-zA-Z0-9_-]/g, "_");
                const dlUrl = `${backendBase()}/api/download?url=${encodeURIComponent(videoUrl)}&name=${encodeURIComponent(safeName)}`;
                const a = document.createElement("a");
                a.href = dlUrl;
                a.setAttribute("download", `${safeName}.mp4`);
                a.style.display = "none";
                document.body.appendChild(a);
                a.click();
                setTimeout(() => { try { a.remove(); } catch {} }, 800);
                statusEl.className = "cp-status ok";
                statusEl.textContent = "MP4 downloading & caption copied — ready to upload!";
                submitBtn.textContent = "Downloaded & copied";
                setTimeout(() => { submitBtn.disabled = false; refreshUi(); }, 1800);
                return;
            }
            submitBtn.disabled = true;
            submitBtn.textContent = "Uploading MP4...";
            statusEl.className = "cp-status";
            statusEl.textContent = `Uploading MP4 video directly to ${selectedPlatform.toUpperCase()}...`;
            try {
                const res = await publishVideo({
                    platform: selectedPlatform,
                    videoUrl,
                    title: backdrop.querySelector("#cp-title").value.trim(),
                    caption: captionEl.value.trim(),
                    provider: backdrop.querySelector("#cp-provider").value,
                    privacy: backdrop.querySelector("#cp-privacy").value,
                });
                statusEl.className = "cp-status ok";
                statusEl.innerHTML = `${esc(res.message || "Video exported!")} ${
                    res.external_post_url
                        ? `<a href="${esc(res.external_post_url)}" target="_blank" rel="noopener noreferrer" style="color:#5ec285; text-decoration:underline; margin-left:6px;">View post -></a>`
                        : ""
                }`;
                submitBtn.textContent = "Exported";
            } catch (err) {
                statusEl.className = "cp-status err";
                statusEl.textContent = err.message;
                submitBtn.disabled = false;
                refreshUi();
            }
        });
    }

    window.ClipzPublish = {
        PLATFORMS,
        getStatus,
        getHistory,
        schedulePost,
        getScheduledPosts,
        cancelScheduledPost,
        connect,
        disconnect,
        publishVideo,
        openExportModal,
    };
})();
