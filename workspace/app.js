(() => {
    const DEFAULT_BACKEND_URL = "https://ibeekay1993--clipz-stream-fastapi-app.modal.run";
    const cfg = window.CLIPZ_CONFIG || {};
    const viewEl = document.getElementById("view");
    const toastEl = document.getElementById("toast");

    const GUEST_KEY = "clipz_guest_workspace_v1";
    const GUEST_TTL = 86400000;

    let session = null;
    let guestMode = true;
    let captures = [];
    let drafts = [];
    const VALID_VIEWS = ["overview", "inbox", "drafts", "planner", "media", "connections"];
    const initialViewParam = new URLSearchParams(location.search).get("view");
    let activeView = VALID_VIEWS.includes(initialViewParam) ? initialViewParam : "overview";
    let editingDraftId = null;
    let inboxQuery = "";
    let inboxPlatformFilter = "All";
    let draftQuery = "";
    let draftStatusFilter = "All";

    const storageKeyForUser = () => (session?.user_id ? `clipz_workspace_user_${session.user_id}` : GUEST_KEY);

    const readLocalItems = () => {
        try {
            const key = storageKeyForUser();
            const stored = JSON.parse(localStorage.getItem(key) || "null");
            if (!stored) return [];
            if (!session?.user_id && Date.now() - stored.createdAt > GUEST_TTL) {
                localStorage.removeItem(key);
                return [];
            }
            return Array.isArray(stored.items) ? stored.items : [];
        } catch {
            return [];
        }
    };

    const writeLocalItems = (items) => {
        const key = storageKeyForUser();
        localStorage.setItem(key, JSON.stringify({ createdAt: Date.now(), items }));
    };

    const backendBase = () => String(cfg.backendUrl || DEFAULT_BACKEND_URL).replace(/\/$/, "");
    const studioUrl = () => cfg.clipStudioUrl || "/studio.html";
    const downloaderUrl = () => cfg.downloaderUrl || "/downloader.html";

    const authHeaders = () => ({
        "Content-Type": "application/json",
        ...(window.ClipzAuth ? window.ClipzAuth.getAuthHeaders() : (session?.access_token ? { Authorization: "Bearer " + session.access_token } : {})),
    });

    const esc = (value) =>
        String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

    const toast = (msg) => {
        if (!toastEl) return;
        toastEl.textContent = msg;
        toastEl.classList.add("show");
        clearTimeout(toast._timer);
        toast._timer = setTimeout(() => toastEl.classList.remove("show"), 2800);
    };

    const platformFromUrl = (url) => {
        try {
            const h = new URL(url).hostname.replace(/^www\./, "").toLowerCase();
            if (h.includes("tiktok")) return "TikTok";
            if (h.includes("x.com") || h.includes("twitter")) return "X";
            if (h.includes("youtube") || h.includes("youtu.be")) return "YouTube";
            if (h.includes("instagram")) return "Instagram";
            if (h.includes("facebook") || h.includes("fb.watch")) return "Facebook";
            if (h.includes("pinterest") || h.includes("pin.it")) return "Pinterest";
            if (h.includes("twitch")) return "Twitch";
            if (h.includes("kick.com")) return "Kick";
            return "Web";
        } catch {
            return "Web";
        }
    };

    function syncSidebarCounts() {
        const inboxCount = document.getElementById("nav-count-inbox");
        const draftCount = document.getElementById("nav-count-drafts");
        if (inboxCount) inboxCount.textContent = String(captures.length);
        if (draftCount) draftCount.textContent = String(drafts.length);
    }

    function updateAccountUi() {
        const modeLabel = document.getElementById("workspace-mode-label");
        const signOutBtn = document.getElementById("sign-out");
        if (!guestMode && session?.email) {
            if (modeLabel) modeLabel.textContent = `Signed in · ${session.email}`;
            if (signOutBtn) signOutBtn.hidden = false;
        } else {
            if (modeLabel) modeLabel.textContent = "Guest mode (24h local)";
            if (signOutBtn) signOutBtn.hidden = true;
        }
    }

    async function refresh() {
        const data = readLocalItems();
        captures = data.filter((x) => x.kind === "capture");
        drafts = data.filter((x) => x.kind === "draft");
        syncSidebarCounts();
        render();
    }

    async function saveItem(item) {
        writeLocalItems([{ ...item, id: crypto.randomUUID(), created_at: new Date().toISOString() }, ...readLocalItems()]);
        await refresh();
    }

    async function updateItem(id, patch) {
        writeLocalItems(readLocalItems().map((x) => (x.id === id ? { ...x, ...patch } : x)));
        await refresh();
    }

    async function deleteItem(id) {
        writeLocalItems(readLocalItems().filter((x) => x.id !== id));
        await refresh();
    }

    function itemCard(x) {
        const statusClass = x.status === "ready" ? "ready" : x.status === "published" ? "published" : "";
        const hasUrl = Boolean(x.source_url && /^https?:\/\//i.test(x.source_url));
        const encodedUrl = hasUrl ? encodeURIComponent(x.source_url) : "";
        const scheduleBadge = x.scheduled_for
            ? `<span class="tag"><i class="fa-regular fa-clock"></i> ${esc(new Date(x.scheduled_for).toLocaleString())}</span>`
            : "";

        return `
            <article class="item">
                <div class="item-top">
                    <div style="display:flex;gap:6px;flex-wrap:wrap;">
                        <span class="tag">${esc(x.platform || x.kind)}</span>
                        <span class="tag ${statusClass}">${esc(x.status || "saved")}</span>
                        ${scheduleBadge}
                    </div>
                </div>
                <h3>${esc(x.title || "Untitled")}</h3>
                ${x.body ? `<p class="muted-copy">${esc(x.body)}</p>` : ""}
                ${hasUrl ? `<a class="item-url" href="${esc(x.source_url)}" target="_blank" rel="noopener noreferrer">${esc(x.source_url)}</a>` : ""}
                <div class="actions">
                    <button type="button" class="secondary compact-btn" data-copy="${esc(x.id)}">
                        <i class="fa-regular fa-copy"></i> Copy
                    </button>
                    ${hasUrl ? `
                        <a class="sky-btn compact-btn" href="${downloaderUrl()}?url=${encodedUrl}">
                            <i class="fa-solid fa-cloud-arrow-down"></i> Download
                        </a>
                        <a class="primary compact-btn" href="${studioUrl()}?url=${encodedUrl}">
                            <i class="fa-solid fa-scissors"></i> Clip
                        </a>
                    ` : ""}
                    ${x.kind !== "draft" ? `
                        <a class="secondary compact-btn" href="/workspace/?view=drafts&captureTitle=${encodeURIComponent(x.title || "")}&captureText=${encodeURIComponent(x.body || "")}&captureUrl=${encodedUrl}">
                            <i class="fa-solid fa-wand-magic-sparkles"></i> Draft with AI
                        </a>
                    ` : ""}
                    ${x.kind === "draft" ? `
                        <button type="button" class="secondary compact-btn" data-edit="${esc(x.id)}">
                            <i class="fa-solid fa-pen"></i> Edit
                        </button>
                    ` : ""}
                    ${x.kind === "draft" && x.status === "ready" ? `
                        <button type="button" class="primary compact-btn" data-publish="${esc(x.id)}">
                            <i class="fa-solid fa-check"></i> Mark Published
                        </button>
                    ` : ""}
                    <button type="button" class="danger compact-btn" data-delete="${esc(x.id)}">
                        <i class="fa-regular fa-trash-can"></i> Delete
                    </button>
                </div>
            </article>
        `;
    }

    function captureForm() {
        return `
            <form id="capture-form" class="panel form-grid">
                <div class="wide">
                    <h2>Quick Capture</h2>
                    <p class="muted-copy">Save a video link, post, or note to your inbox — then download, clip, or draft from it anytime.</p>
                </div>
                <label class="wide">
                    Source URL
                    <input name="source_url" type="url" placeholder="https://www.tiktok.com/... or https://youtube.com/..." required>
                </label>
                <label>
                    Platform
                    <select name="platform">
                        <option>Auto-detect</option>
                        <option>TikTok</option>
                        <option>YouTube</option>
                        <option>Instagram</option>
                        <option>X</option>
                        <option>Facebook</option>
                        <option>Pinterest</option>
                        <option>Twitch</option>
                        <option>Web</option>
                    </select>
                </label>
                <label>
                    Title
                    <input name="title" placeholder="Optional title">
                </label>
                <label class="wide">
                    Notes / Selected Text
                    <textarea name="body" placeholder="Paste key quotes, timestamps, or ideas for this link..."></textarea>
                </label>
                <div class="wide actions" style="margin-top:4px;">
                    <button type="submit" class="primary"><i class="fa-solid fa-bookmark"></i> Save to Inbox</button>
                </div>
            </form>
        `;
    }

    function render() {
        const titles = {
            overview: "Workspace home",
            inbox: "Content inbox",
            drafts: "Draft studio",
            planner: "Publishing planner",
            media: "Media studio",
            connections: "Social connections",
        };
        const titleEl = document.getElementById("page-title");
        if (titleEl) titleEl.textContent = titles[activeView] || "Workspace home";

        if (window.ClipzShell) {
            window.ClipzShell.setActiveNav("ws-" + activeView, titles[activeView] || "Workspace");
        }

        if (activeView === "overview") {
            const readyCount = drafts.filter((d) => d.status === "ready").length;
            viewEl.innerHTML = `
                <div class="grid">
                    <div class="stat">
                        <span class="muted-copy">Saved Links &amp; Sources</span>
                        <strong>${captures.length}</strong>
                    </div>
                    <div class="stat">
                        <span class="muted-copy">Drafts Created</span>
                        <strong>${drafts.length}</strong>
                    </div>
                    <div class="stat">
                        <span class="muted-copy">Ready to Publish</span>
                        <strong>${readyCount}</strong>
                    </div>
                </div>
                <div class="section-head">
                    <h2>Quick Tools</h2>
                    <span class="muted-copy">Jump straight to downloading or clipping</span>
                </div>
                <div class="two-col-grid">
                    <div class="tool-promo-card">
                        <div>
                            <p class="eyebrow">Clipper</p>
                            <h2 style="margin:4px 0 6px;">Clipz Studio</h2>
                            <p class="muted-copy">Turn long videos into captioned 9:16 vertical clips with speaker framing</p>
                        </div>
                        <div>
                            <a class="primary" href="${studioUrl()}">Open Clipz Studio &rarr;</a>
                        </div>
                    </div>
                    <div class="tool-promo-card">
                        <div>
                            <p class="eyebrow">Media saver</p>
                            <h2 style="margin:4px 0 6px;">Video Downloader</h2>
                            <p class="muted-copy">Save HD MP4 or MP3 from TikTok, YouTube, Instagram, Facebook, X, or Pinterest</p>
                        </div>
                        <div>
                            <a class="secondary" href="${downloaderUrl()}">Open Downloader &rarr;</a>
                        </div>
                    </div>
                </div>
                <div class="section-head"><h2>Capture a Link or Idea</h2></div>
                ${captureForm()}
                <div class="section-head">
                    <h2>Recent Captures</h2>
                    <span class="muted-copy">One-click Download or Clip on any saved link</span>
                </div>
                <div class="list">
                    ${captures.slice(0, 4).map(itemCard).join("") || '<div class="empty">No saved links yet. Capture a video link or note above to get started.</div>'}
                </div>
            `;
        }

        if (activeView === "inbox") {
            const filtered = captures.filter((item) => {
                const matchesPlatform = inboxPlatformFilter === "All" || (item.platform || "Web") === inboxPlatformFilter;
                const q = inboxQuery.trim().toLowerCase();
                const matchesQuery =
                    !q ||
                    (item.title || "").toLowerCase().includes(q) ||
                    (item.body || "").toLowerCase().includes(q) ||
                    (item.source_url || "").toLowerCase().includes(q);
                return matchesPlatform && matchesQuery;
            });

            viewEl.innerHTML = `
                ${captureForm()}
                <div class="section-head">
                    <h2>Saved Sources (${filtered.length})</h2>
                </div>
                <div class="filter-bar">
                    <input type="search" id="inbox-search" value="${esc(inboxQuery)}" placeholder="Search saved links or notes...">
                    <select id="inbox-platform-filter">
                        ${["All", "TikTok", "YouTube", "Instagram", "X", "Facebook", "Pinterest", "Twitch", "Web"]
                            .map((p) => `<option value="${p}" ${inboxPlatformFilter === p ? "selected" : ""}>${p === "All" ? "All Platforms" : p}</option>`)
                            .join("")}
                    </select>
                </div>
                <div class="list">
                    ${filtered.map(itemCard).join("") || '<div class="empty">No matching sources found in your inbox.</div>'}
                </div>
            `;
        }

        if (activeView === "drafts") {
            const filteredDrafts = drafts.filter((item) => {
                const matchesStatus = draftStatusFilter === "All" || (item.status || "draft") === draftStatusFilter;
                const q = draftQuery.trim().toLowerCase();
                const matchesQuery =
                    !q ||
                    (item.title || "").toLowerCase().includes(q) ||
                    (item.body || "").toLowerCase().includes(q);
                return matchesStatus && matchesQuery;
            });

            viewEl.innerHTML = `
                <div class="panel">
                    <h2>Draft assistant</h2>
                    <p class="muted-copy">Turn transcripts, notes, or ideas into platform-ready posts and captions${guestMode ? " · Sign in to generate" : ""}</p>
                    <form id="ai-form" class="form-grid">
                        <label>
                            Content Task
                            <select name="task">
                                <option value="post">Standalone post</option>
                                <option value="caption">Video caption</option>
                                <option value="reply">Reply</option>
                                <option value="quote">Quote post</option>
                                <option value="thread">X thread</option>
                                <option value="summary">Summary</option>
                                <option value="repurpose">Repurpose</option>
                            </select>
                        </label>
                        <label>
                            Platform
                            <select name="platform">
                                <option>TikTok</option>
                                <option>YouTube</option>
                                <option>Instagram</option>
                                <option>X</option>
                                <option>Facebook</option>
                                <option>LinkedIn</option>
                                <option>General</option>
                            </select>
                        </label>
                        <label class="wide">
                            Tone
                            <input name="tone" value="natural and conversational">
                        </label>
                        <label class="wide">
                            Source Material
                            <textarea name="source_text" required maxlength="12000" placeholder="Paste your video transcript, notes, or idea..."></textarea>
                        </label>
                        <label class="wide">
                            Extra Instructions (optional)
                            <textarea name="instructions" maxlength="2000" style="min-height:70px;" placeholder="Target audience, CTA, length, or points to highlight..."></textarea>
                        </label>
                        <div class="wide actions" style="margin-top:4px;">
                            <button type="submit" class="primary" id="ai-generate">Generate draft</button>
                            <span id="ai-status" class="muted-copy" role="status"></span>
                        </div>
                    </form>
                </div>

                <div class="panel">
                    <h2>Create or Edit Draft</h2>
                    <p class="muted-copy">Edit your copy freely and mark it ready when you want to schedule a reminder.</p>
                    <form id="draft-form" class="form-grid">
                        <label>
                            Draft Type
                            <select name="draft_type">
                                <option>Standalone post</option>
                                <option>Caption</option>
                                <option>Reply</option>
                                <option>Quote post</option>
                                <option>Thread</option>
                                <option>Commentary</option>
                            </select>
                        </label>
                        <label>
                            Platform
                            <select name="platform">
                                <option>TikTok</option>
                                <option>YouTube</option>
                                <option>Instagram</option>
                                <option>X</option>
                                <option>Facebook</option>
                                <option>LinkedIn</option>
                                <option>General</option>
                            </select>
                        </label>
                        <label class="wide">
                            Title
                            <input name="title" placeholder="A working title">
                        </label>
                        <label class="wide">
                            <span style="display:flex;justify-content:space-between;align-items:center;">
                                <span>Content</span>
                                <span id="draft-char-counter" class="small" style="font-family:'Geist Mono',monospace;font-variant-numeric:tabular-nums;">0 / 2200</span>
                            </span>
                            <textarea name="body" required placeholder="Write your post or caption..."></textarea>
                        </label>
                        <label>
                            Planning Reminder
                            <input type="datetime-local" name="scheduled_for">
                        </label>
                        <label>
                            Status
                            <select name="status">
                                <option value="draft">Draft</option>
                                <option value="ready">Ready to publish</option>
                            </select>
                        </label>
                        <div class="wide actions" style="margin-top:4px;">
                            <button type="submit" class="primary"><i class="fa-solid fa-floppy-disk"></i> Save Draft</button>
                        </div>
                    </form>
                </div>

                <div class="section-head">
                    <h2>Your Drafts (${filteredDrafts.length})</h2>
                </div>
                <div class="filter-bar">
                    <input type="search" id="draft-search" value="${esc(draftQuery)}" placeholder="Search drafts...">
                    <select id="draft-status-filter">
                        <option value="All" ${draftStatusFilter === "All" ? "selected" : ""}>All Statuses</option>
                        <option value="draft" ${draftStatusFilter === "draft" ? "selected" : ""}>Draft</option>
                        <option value="ready" ${draftStatusFilter === "ready" ? "selected" : ""}>Ready to publish</option>
                        <option value="published" ${draftStatusFilter === "published" ? "selected" : ""}>Published</option>
                    </select>
                </div>
                <div class="list">
                    ${filteredDrafts.map(itemCard).join("") || '<div class="empty">No drafts yet. Create one above or generate with AI.</div>'}
                </div>
            `;
        }

        if (activeView === "planner") {
            const planned = drafts
                .filter((d) => d.scheduled_for)
                .sort((a, b) => String(a.scheduled_for).localeCompare(String(b.scheduled_for)));
            viewEl.innerHTML = `
                <div class="panel">
                    <h2>Manual Publishing Planner</h2>
                    <p class="muted-copy">Track your upcoming posting dates. Copy your finished caption/post and mark it published once live.</p>
                </div>
                <div class="section-head"><h2>Scheduled Reminders (${planned.length})</h2></div>
                <div class="list">
                    ${planned.map(itemCard).join("") || '<div class="empty">No scheduled drafts yet. Add a Planning Reminder date in Draft Studio.</div>'}
                </div>
            `;
        }

        if (activeView === "media") {
            viewEl.innerHTML = `
                <div class="two-col-grid" style="margin-bottom:16px;">
                    <div class="tool-promo-card">
                        <div>
                            <p class="eyebrow">Clipper</p>
                            <h2 style="margin:4px 0 6px;">Clipz Studio</h2>
                            <p class="muted-copy">Upload MP4 files or paste links, pick caption styles, and render 1080p vertical clips</p>
                        </div>
                        <div>
                            <a class="primary" href="${studioUrl()}">Open Clipz Studio &rarr;</a>
                        </div>
                    </div>
                    <div class="tool-promo-card">
                        <div>
                            <p class="eyebrow">Media saver</p>
                            <h2 style="margin:4px 0 6px;">Video Downloader</h2>
                            <p class="muted-copy">Download HD MP4 or extract MP3 audio from TikTok, YouTube, Instagram, and more</p>
                        </div>
                        <div>
                            <a class="secondary" href="${downloaderUrl()}">Open Video Downloader &rarr;</a>
                        </div>
                    </div>
                </div>

                <div class="panel">
                    <h2>Quick Clip from Link</h2>
                    <p class="muted-copy">Submit a public video URL directly to the Clipz backend without leaving your workspace.</p>
                    <form id="media-form" class="form-grid">
                        <label class="wide">
                            Video URL
                            <input name="url" type="url" required placeholder="https://www.youtube.com/watch?v=... or TikTok/Twitch/Kick link">
                        </label>
                        <label>
                            Number of Clips
                            <input name="num_clips" type="number" min="1" max="10" value="3">
                        </label>
                        <label>
                            Clip Duration
                            <select name="clip_duration">
                                <option value="auto">Automatic (30–60s)</option>
                                <option value="15-30">Short (15–30s)</option>
                                <option value="30-60">Medium (30–60s)</option>
                                <option value="60-90">Long (60–90s)</option>
                            </select>
                        </label>
                        <div class="wide actions" style="margin-top:4px;">
                            <button type="submit" class="primary"><i class="fa-solid fa-bolt"></i> Start Clipping</button>
                            <span id="media-status" class="muted-copy" role="status"></span>
                        </div>
                    </form>
                    <div id="media-result" style="margin-top:16px;"></div>
                </div>
            `;
        }

        if (activeView === "connections") {
            viewEl.innerHTML = `
                <div class="panel" style="margin-bottom:16px;">
                    <h2>Direct Video Publishing (Dual Engine)</h2>
                    <p class="muted-copy">
                        Upload actual MP4 clips straight to X, TikTok, YouTube Shorts, Instagram Reels, or LinkedIn.
                        Clipz uses <strong>Native OAuth (Free)</strong> first whenever connected, and can automatically scale to a
                        <strong>Unified Relay API (Ayrshare / Upload-Post)</strong> if you ever outgrow native quotas.
                    </p>
                    <div id="connections-status-root" class="muted-copy" style="margin-top:12px;">Loading publishing engines...</div>
                </div>
                <div class="panel">
                    <h2>Recent Direct Video Exports</h2>
                    <div id="publish-history-root" class="list" style="margin-top:12px;">
                        <div class="empty">Loading export history...</div>
                    </div>
                </div>
            `;
            loadConnectionsView();
        }

        bindViewActions();
    }

    async function loadConnectionsView() {
        const root = document.getElementById("connections-status-root");
        const histRoot = document.getElementById("publish-history-root");
        if (!root || !window.ClipzPublish) return;
        try {
            const [statusData, histData] = await Promise.all([
                window.ClipzPublish.getStatus(),
                window.ClipzPublish.getHistory(),
            ]);
            const connMap = {};
            (statusData.connections || []).forEach((c) => { connMap[c.platform] = c; });
            const caps = statusData.capabilities || { native: {}, unified: {}, callback_urls: {} };

            const nativeCards = [
                { id: "x", name: "X (Twitter)", keys: "X_CLIENT_ID + X_CLIENT_SECRET", desc: "Chunked direct MP4 video upload + tweet." },
                { id: "tiktok", name: "TikTok", keys: "TIKTOK_CLIENT_KEY + TIKTOK_CLIENT_SECRET", desc: "Direct R2 PULL_FROM_URL video post (or Inbox draft)." },
                { id: "youtube", name: "YouTube Shorts", keys: "YOUTUBE_CLIENT_ID + YOUTUBE_CLIENT_SECRET", desc: "Resumable vertical #Shorts MP4 upload." },
            ].map((p) => {
                const conn = connMap[p.id];
                const configured = Boolean(caps.native?.[p.id]);
                const cb = caps.callback_urls?.[p.id] || "";
                return `
                    <div class="card" style="display:grid; gap:8px;">
                        <div style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
                            <strong>${esc(p.name)}</strong>
                            <span class="tag">${conn ? esc(conn.account_handle || "Connected") : (configured ? "Ready (Free)" : "Needs Modal keys")}</span>
                        </div>
                        <p class="muted-copy" style="margin:0; font-size:13px;">${esc(p.desc)}</p>
                        <div style="font-size:12px; color:#76889c; font-family:'Geist Mono',monospace; word-break:break-all;">
                            ${configured ? `Callback: ${esc(cb)}` : `Modal secrets: ${esc(p.keys)} · Callback: ${esc(cb)}`}
                        </div>
                        <div class="actions">
                            ${conn
                                ? `<button type="button" class="secondary" data-disconnect-social="${p.id}">Disconnect</button>`
                                : `<button type="button" class="primary" data-connect-social="${p.id}" ${configured ? "" : "disabled"}>Connect ${esc(p.name)}</button>`
                            }
                        </div>
                    </div>
                `;
            }).join("");

            const ayrOn = Boolean(caps.unified?.ayrshare);
            const upOn = Boolean(caps.unified?.upload_post);

            root.innerHTML = `
                <div class="section-head" style="margin-top:8px;"><h3>Engine 1 · Native OAuth (Free, $0/mo)</h3></div>
                <div class="two-col-grid" style="margin-bottom:18px;">${nativeCards}</div>
                <div class="section-head"><h3>Engine 2 · Unified Relay APIs (Optional Scale-Out)</h3></div>
                <div class="two-col-grid">
                    <div class="card" style="display:grid; gap:6px;">
                        <div style="display:flex; justify-content:space-between; align-items:center;">
                            <strong>Ayrshare API</strong>
                            <span class="tag">${ayrOn ? "Active" : "Optional"}</span>
                        </div>
                        <p class="muted-copy" style="margin:0; font-size:13px;">One key posts direct MP4 videos to X, TikTok, YouTube Shorts, Instagram Reels, and LinkedIn.</p>
                        <span style="font-size:12px; color:#76889c; font-family:'Geist Mono',monospace;">Modal secret: AYRSHARE_API_KEY</span>
                    </div>
                    <div class="card" style="display:grid; gap:6px;">
                        <div style="display:flex; justify-content:space-between; align-items:center;">
                            <strong>Upload-Post API</strong>
                            <span class="tag">${upOn ? "Active" : "Optional"}</span>
                        </div>
                        <p class="muted-copy" style="margin:0; font-size:13px;">Alternative multi-platform video relay with direct R2 URL ingestion.</p>
                        <span style="font-size:12px; color:#76889c; font-family:'Geist Mono',monospace;">Modal secret: UPLOAD_POST_API_KEY</span>
                    </div>
                </div>
            `;

            root.querySelectorAll("[data-connect-social]").forEach((btn) => {
                btn.addEventListener("click", async () => {
                    try {
                        btn.disabled = true;
                        await window.ClipzPublish.connect(btn.dataset.connectSocial, "/workspace/?view=connections");
                    } catch (err) {
                        toast(err.message);
                        btn.disabled = false;
                    }
                });
            });

            root.querySelectorAll("[data-disconnect-social]").forEach((btn) => {
                btn.addEventListener("click", async () => {
                    try {
                        await window.ClipzPublish.disconnect(btn.dataset.disconnectSocial);
                        toast("Account disconnected.");
                        loadConnectionsView();
                    } catch (err) {
                        toast(err.message);
                    }
                });
            });

            const rows = histData.history || [];
            if (histRoot) {
                histRoot.innerHTML = rows.length
                    ? rows.map((h) => `
                        <div class="card" style="display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap;">
                            <div>
                                <strong>${esc((h.platform || "").toUpperCase())}</strong>
                                <span class="tag" style="margin-left:6px;">${esc(h.provider)} · ${esc(h.status)}</span>
                                <div class="muted-copy" style="font-size:13px; margin-top:4px;">${esc(h.title || h.caption || h.clip_url)}</div>
                                ${h.error_message ? `<div style="font-size:12px; color:#ff8b8f; margin-top:2px;">${esc(h.error_message)}</div>` : ""}
                            </div>
                            ${h.external_post_url ? `<a class="secondary" href="${esc(h.external_post_url)}" target="_blank" rel="noopener noreferrer">View post &rarr;</a>` : ""}
                        </div>
                    `).join("")
                    : '<div class="empty">No direct video exports yet. Render a clip in Clipz Studio and click Export MP4.</div>';
            }
        } catch (err) {
            root.textContent = err.message || "Could not load social publishing status.";
        }
    }

    function bindViewActions() {
        document.getElementById("inbox-search")?.addEventListener("input", (e) => {
            inboxQuery = e.target.value;
            render();
            const el = document.getElementById("inbox-search");
            if (el) { el.focus(); el.setSelectionRange(el.value.length, el.value.length); }
        });
        document.getElementById("inbox-platform-filter")?.addEventListener("change", (e) => {
            inboxPlatformFilter = e.target.value;
            render();
        });
        document.getElementById("draft-search")?.addEventListener("input", (e) => {
            draftQuery = e.target.value;
            render();
            const el = document.getElementById("draft-search");
            if (el) { el.focus(); el.setSelectionRange(el.value.length, el.value.length); }
        });
        document.getElementById("draft-status-filter")?.addEventListener("change", (e) => {
            draftStatusFilter = e.target.value;
            render();
        });

        document.getElementById("ai-form")?.addEventListener("submit", async (e) => {
            e.preventDefault();
            const fd = new FormData(e.currentTarget);
            const status = document.getElementById("ai-status");
            const button = document.getElementById("ai-generate");
            button.disabled = true;
            status.textContent = "Generating draft…";
            try {
                const response = await fetch(backendBase() + "/api/creator/generate", {
                    method: "POST",
                    headers: authHeaders(),
                    body: JSON.stringify({
                        task: fd.get("task"),
                        platform: fd.get("platform"),
                        tone: fd.get("tone"),
                        source_text: fd.get("source_text"),
                        instructions: fd.get("instructions"),
                    }),
                });
                const data = await response.json().catch(() => ({}));
                if (!response.ok) throw new Error(data.detail || "Generation failed.");
                const draftForm = document.getElementById("draft-form");
                draftForm.elements.body.value = data.text;
                draftForm.elements.platform.value = fd.get("platform");
                draftForm.elements.draft_type.value =
                    ({
                        post: "Standalone post",
                        caption: "Caption",
                        reply: "Reply",
                        quote: "Quote post",
                        thread: "Thread",
                        summary: "Commentary",
                        repurpose: "Standalone post",
                    }[fd.get("task")] || "Standalone post");
                draftForm.elements.title.value = `${fd.get("task")} — ${new Date().toLocaleDateString()}`;
                status.textContent = "Draft generated. Review and save it below.";
                draftForm.scrollIntoView({ behavior: "smooth", block: "center" });
            } catch (err) {
                status.textContent = err.message;
                toast(err.message);
            } finally {
                button.disabled = false;
            }
        });

        document.getElementById("media-form")?.addEventListener("submit", async (e) => {
            e.preventDefault();
            const fd = new FormData(e.currentTarget);
            const status = document.getElementById("media-status");
            const result = document.getElementById("media-result");
            const button = e.currentTarget.querySelector("button");
            button.disabled = true;
            status.textContent = "Queueing video…";
            result.innerHTML = "";
            try {
                const response = await fetch(backendBase() + "/api/jobs/create", {
                    method: "POST",
                    headers: authHeaders(),
                    body: JSON.stringify({
                        url: fd.get("url"),
                        num_clips: Number(fd.get("num_clips")) || 3,
                        clip_duration: fd.get("clip_duration") || "auto",
                    }),
                });
                const data = await response.json().catch(() => ({}));
                if (!response.ok) throw new Error(data.detail || "Could not start processing.");
                status.textContent = "Processing job " + data.job_id;

                const poll = async (jobId) => {
                    const check = await fetch(backendBase() + "/api/jobs/status/" + encodeURIComponent(jobId), {
                        headers: authHeaders(),
                    });
                    const job = await check.json().catch(() => ({}));
                    if (!check.ok) throw new Error(job.detail || "Could not read processing status.");
                    status.textContent = `${job.progress || 0}% — ${job.current_step || job.status}`;

                    if (job.status === "completed" && job.result) {
                        if (job.result.status === "needs_review" && job.result.clips?.length) {
                            status.textContent = "Rendering selected clips…";
                            const renderResp = await fetch(backendBase() + "/api/jobs/render", {
                                method: "POST",
                                headers: authHeaders(),
                                body: JSON.stringify({ url: job.result.url, clips: job.result.clips, burn_captions: true }),
                            });
                            const renderData = await renderResp.json().catch(() => ({}));
                            if (!renderResp.ok || !renderData.job_id) throw new Error(renderData.detail || "Render start failed.");
                            window.setTimeout(() => poll(renderData.job_id).catch((err) => { status.textContent = err.message; }), 1200);
                            return;
                        }
                        result.innerHTML =
                            '<div class="list">' +
                            (job.result.clips || [])
                                .map((c) => {
                                    const raw = c.clipUrl || c.clip_url || "";
                                    const full = raw.startsWith("/") ? backendBase() + raw : raw;
                                    return `
                                        <article class="item">
                                            <h3>${esc(c.title || "Clip")}</h3>
                                            <p class="muted-copy">${esc(c.viralReason || "")}</p>
                                            ${full ? `<video controls playsinline style="width:100%;max-height:360px;border-radius:10px;margin-top:10px;background:#000;" src="${esc(full)}"></video>
                                            <div class="actions"><a class="primary compact-btn" href="${esc(full)}" target="_blank" rel="noopener"><i class="fa-solid fa-download"></i> Open / Save Clip</a></div>` : ""}
                                        </article>
                                    `;
                                })
                                .join("") +
                            "</div>";
                        return;
                    }
                    if (job.status === "failed") throw new Error(job.error || "Video processing failed.");
                    window.setTimeout(() => poll(jobId).catch((err) => { status.textContent = err.message; }), 3000);
                };
                await poll(data.job_id);
            } catch (err) {
                status.textContent = err.message;
                toast(err.message);
            } finally {
                button.disabled = false;
            }
        });

        document.getElementById("capture-form")?.addEventListener("submit", async (e) => {
            e.preventDefault();
            const f = new FormData(e.currentTarget);
            const url = String(f.get("source_url") || "").trim();
            try {
                const parsed = new URL(url);
                if (!["https:", "http:"].includes(parsed.protocol)) {
                    throw new Error("Only HTTP and HTTPS links are supported.");
                }
                const selected = f.get("platform");
                await saveItem({
                    kind: "capture",
                    source_url: url,
                    platform: selected === "Auto-detect" ? platformFromUrl(url) : selected,
                    title: f.get("title") || parsed.hostname,
                    body: f.get("body") || "",
                    status: "saved",
                });
                toast("Saved to your Content Inbox.");
            } catch (err) {
                toast(err.message || "Could not save this source.");
            }
        });

        const updateDraftCounter = () => {
            const form = document.getElementById("draft-form");
            const counter = document.getElementById("draft-char-counter");
            if (!form || !counter) return;
            const limits = { X: 280, TikTok: 2200, Instagram: 2200, LinkedIn: 3000, YouTube: 5000, Facebook: 5000, General: 5000 };
            const plat = form.elements.platform?.value || "TikTok";
            const limit = limits[plat] || 2200;
            const len = (form.elements.body?.value || "").length;
            counter.textContent = `${len} / ${limit}`;
            counter.style.color = len > limit ? "var(--danger)" : "var(--muted)";
        };
        document.getElementById("draft-form")?.elements?.body?.addEventListener("input", updateDraftCounter);
        document.getElementById("draft-form")?.elements?.platform?.addEventListener("change", updateDraftCounter);
        updateDraftCounter();

        document.getElementById("draft-form")?.addEventListener("submit", async (e) => {
            e.preventDefault();
            const f = new FormData(e.currentTarget);
            const payload = {
                draft_type: f.get("draft_type"),
                platform: f.get("platform"),
                title: f.get("title") || f.get("draft_type"),
                body: f.get("body"),
                scheduled_for: f.get("scheduled_for") || null,
                status: f.get("status"),
            };
            try {
                if (editingDraftId) {
                    await updateItem(editingDraftId, payload);
                    editingDraftId = null;
                } else {
                    await saveItem({ kind: "draft", ...payload });
                }
                toast("Draft saved.");
            } catch (err) {
                toast(err.message || "Could not save draft.");
            }
        });

        viewEl.querySelectorAll("[data-copy]").forEach((b) =>
            b.addEventListener("click", async () => {
                const x = [...captures, ...drafts].find((v) => v.id === b.dataset.copy);
                if (x) {
                    try {
                        await navigator.clipboard.writeText(x.body || x.source_url || "");
                        toast("Copied to clipboard.");
                    } catch {
                        toast("Clipboard access was blocked by the browser.");
                    }
                }
            })
        );

        viewEl.querySelectorAll("[data-publish]").forEach((b) =>
            b.addEventListener("click", async () => {
                if (!confirm("Record this draft as published manually?")) return;
                try {
                    await updateItem(b.dataset.publish, { status: "published", published_at: new Date().toISOString() });
                    toast("Marked as published.");
                } catch (err) {
                    toast(err.message);
                }
            })
        );

        viewEl.querySelectorAll("[data-delete]").forEach((b) =>
            b.addEventListener("click", async () => {
                if (!confirm("Delete this item from your workspace?")) return;
                try {
                    await deleteItem(b.dataset.delete);
                    toast("Item deleted.");
                } catch (err) {
                    toast(err.message);
                }
            })
        );

        viewEl.querySelectorAll("[data-edit]").forEach((b) =>
            b.addEventListener("click", () => {
                const x = drafts.find((v) => v.id === b.dataset.edit);
                if (!x) return;
                activeView = "drafts";
                render();
                const form = document.getElementById("draft-form");
                editingDraftId = x.id;
                form.elements.title.value = x.title || "";
                form.elements.body.value = x.body || "";
                form.elements.platform.value = x.platform || "General";
                form.elements.draft_type.value = x.draft_type || "Standalone post";
                form.elements.status.value = x.status || "draft";
                if (x.scheduled_for) {
                    form.elements.scheduled_for.value = new Date(x.scheduled_for).toISOString().slice(0, 16);
                }
                form.scrollIntoView({ behavior: "smooth", block: "center" });
                toast("Editing draft. Save when finished.");
            })
        );
    }

    function syncFromClipzAuth(nextSession) {
        session = nextSession && nextSession.access_token ? nextSession : null;
        guestMode = !session;
        updateAccountUi();
        refresh();
    }

    document.getElementById("sign-out")?.addEventListener("click", () => {
        if (window.ClipzAuth) {
            window.ClipzAuth.signOut();
        } else {
            localStorage.removeItem("clipz_session");
            syncFromClipzAuth(null);
        }
    });

    window.addEventListener("clipz:workspace-view", (e) => {
        const next = e.detail?.view;
        if (VALID_VIEWS.includes(next)) {
            activeView = next;
            const url = new URL(location.href);
            url.searchParams.set("view", next);
            history.replaceState({}, "", url.pathname + url.search);
            render();
        }
    });

    if (window.ClipzAuth) {
        window.ClipzAuth.onChange(syncFromClipzAuth);
        syncFromClipzAuth(window.ClipzAuth.getSession());
    } else {
        try {
            syncFromClipzAuth(JSON.parse(localStorage.getItem("clipz_session") || "null"));
        } catch {
            syncFromClipzAuth(null);
        }
    }

    // Handle OAuth return notifications (?connected=x or ?oauth_error=...)
    const params = new URLSearchParams(location.search);
    const connectedPlat = params.get("connected");
    const oauthErr = params.get("oauth_error");
    if (connectedPlat) {
        setTimeout(() => toast(`Connected ${connectedPlat.toUpperCase()} for direct video publishing!`), 300);
    } else if (oauthErr) {
        setTimeout(() => toast(`Social sign-in was not completed (${oauthErr}).`), 300);
    }
    const sharedText = params.get("captureText") || params.get("text") || "";
    const sharedTitle = params.get("captureTitle") || params.get("title") || "";
    const sharedUrl =
        params.get("captureUrl") ||
        params.get("url") ||
        sharedText.split(" ").find((x) => x.startsWith("http://") || x.startsWith("https://")) ||
        "";

    if (sharedText || sharedTitle || sharedUrl) {
        setTimeout(() => {
            const targetView = VALID_VIEWS.includes(initialViewParam) ? initialViewParam : "inbox";
            activeView = targetView;
            render();
            if (targetView === "drafts") {
                const aiForm = document.getElementById("ai-form");
                const draftForm = document.getElementById("draft-form");
                const draftSource = [sharedTitle, sharedText, sharedUrl].filter(Boolean).join("\n\n");
                if (aiForm && draftSource) aiForm.elements.source_text.value = draftSource;
                if (draftForm) {
                    if (sharedTitle) draftForm.elements.title.value = sharedTitle;
                    if (draftSource) draftForm.elements.body.value = sharedText || sharedUrl;
                }
            } else {
                const form = document.getElementById("capture-form");
                if (form) {
                    form.elements.source_url.value = sharedUrl;
                    form.elements.title.value = sharedTitle;
                    form.elements.body.value = sharedText;
                    form.elements.platform.value = sharedUrl ? platformFromUrl(sharedUrl) : "Web";
                }
            }
            history.replaceState({}, "", location.pathname + (targetView !== "overview" ? `?view=${targetView}` : ""));
        }, 250);
    }
})();
