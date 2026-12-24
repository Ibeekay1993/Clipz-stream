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
    let scheduledPosts = [];
    const params = new URLSearchParams(location.search);
    const rawViewParam = (params.get("view") || "").toLowerCase();
    // Map legacy workspace views cleanly across Saved Links, Drafts & AI Writer, or Scheduled Posts
    let activeTab = ["drafts", "planner"].includes(rawViewParam)
        ? "drafts"
        : (rawViewParam === "scheduled" ? "scheduled" : "links");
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

    function syncTabUi() {
        document.querySelectorAll("[data-ws-tab]").forEach((btn) => {
            btn.classList.toggle("active", btn.dataset.wsTab === activeTab);
        });
        if (window.ClipzShell) {
            const label = activeTab === "drafts" ? "Drafts & AI Writer" : (activeTab === "scheduled" ? "Scheduled Posts" : "Saved & Drafts");
            window.ClipzShell.setActiveNav("ws-saved", label);
        }
    }

    async function refresh() {
        const data = readLocalItems();
        captures = data.filter((x) => x.kind === "capture");
        drafts = data.filter((x) => x.kind === "draft");
        if (!guestMode && window.ClipzPublish && typeof window.ClipzPublish.getScheduledPosts === "function") {
            try {
                const res = await window.ClipzPublish.getScheduledPosts();
                scheduledPosts = Array.isArray(res.scheduled) ? res.scheduled : [];
            } catch {
                scheduledPosts = [];
            }
        } else {
            scheduledPosts = [];
        }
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
                        <button type="button" class="secondary compact-btn" data-draft-from="${esc(x.id)}">
                            <i class="fa-solid fa-wand-magic-sparkles"></i> Write caption
                        </button>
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

    function render() {
        syncTabUi();

        if (activeTab === "links") {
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
                <form id="capture-form" class="panel form-grid">
                    <div class="wide">
                        <h2>Save a video link</h2>
                        <p class="muted-copy">Bookmark a video to download, clip, or write captions for later.</p>
                    </div>
                    <label class="wide">
                        Video URL
                        <input name="source_url" type="url" placeholder="https://www.tiktok.com/... or https://x.com/..." required>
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
                        Notes
                        <textarea name="body" placeholder="Key quote, timestamps, or hook idea..."></textarea>
                    </label>
                    <div class="wide actions" style="margin-top:4px;">
                        <button type="submit" class="primary"><i class="fa-solid fa-bookmark"></i> Save Link</button>
                    </div>
                </form>

                <div class="section-head">
                    <h2>Saved Links (${filtered.length})</h2>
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
                    ${filtered.map(itemCard).join("") || '<div class="empty">No saved links yet. Paste a video link above to save it.</div>'}
                </div>
            `;
        } else if (activeTab === "scheduled") {
            viewEl.innerHTML = `
                <div class="panel">
                    <h2>Scheduled Social Queue (${scheduledPosts.length})</h2>
                    <p class="muted-copy">${guestMode ? "Sign in at the top-right to queue rendered clips for scheduled X, TikTok, or YouTube Shorts publishing." : "Scheduled clips auto-publish automatically at your selected time once your social OAuth keys or relay are connected."}</p>
                </div>
                <div class="list">
                    ${scheduledPosts.map((sp) => `
                        <article class="item">
                            <div class="item-top">
                                <div style="display:flex;gap:6px;flex-wrap:wrap;">
                                    <span class="tag">${esc((sp.platform || "").toUpperCase())}</span>
                                    <span class="tag ${sp.status === "published" ? "ready" : ""}">${esc(sp.status || "scheduled")}</span>
                                    <span class="tag"><i class="fa-regular fa-clock"></i> ${esc(new Date(sp.scheduled_for).toLocaleString())}</span>
                                </div>
                            </div>
                            <h3>${esc(sp.title || "Scheduled Clip")}</h3>
                            ${sp.caption ? `<p class="muted-copy">${esc(sp.caption)}</p>` : ""}
                            ${sp.error_message ? `<p class="muted-copy" style="color:#ff8b8f;">${esc(sp.error_message)}</p>` : ""}
                            <div class="actions">
                                ${sp.external_post_url ? `<a class="primary compact-btn" href="${esc(sp.external_post_url)}" target="_blank" rel="noopener noreferrer">View post</a>` : ""}
                                ${sp.status === "scheduled" ? `<button type="button" class="secondary compact-btn" data-cancel-sched="${esc(sp.id)}">Cancel schedule</button>` : ""}
                            </div>
                        </article>
                    `).join("") || '<div class="empty">No scheduled posts yet. Use Export MP4 -> Schedule for later on any finished clip.</div>'}
                </div>
            `;
        } else {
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
                    <h2>AI Caption &amp; Post Writer</h2>
                    <p class="muted-copy">${guestMode ? "Sign in at the top-right to generate with AI, or write & save your draft manually below." : "Turn notes or transcripts into platform-ready posts and captions."}</p>
                    <form id="ai-form" class="form-grid">
                        <label>
                            Format
                            <select name="task">
                                <option value="caption">Video caption</option>
                                <option value="post">Standalone post</option>
                                <option value="thread">X thread</option>
                                <option value="reply">Reply</option>
                                <option value="summary">Summary</option>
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
                            <input name="tone" value="natural and punchy">
                        </label>
                        <label class="wide">
                            What is the video about?
                            <textarea name="source_text" required maxlength="12000" placeholder="Paste transcript, spoken lines, or key points..."></textarea>
                        </label>
                        <div class="wide actions" style="margin-top:4px;">
                            <button type="submit" class="primary" id="ai-generate"><i class="fa-solid fa-wand-magic-sparkles"></i> Generate Caption</button>
                            <span id="ai-status" class="muted-copy" role="status"></span>
                        </div>
                    </form>
                </div>

                <div class="panel">
                    <h2>${editingDraftId ? "Edit Draft" : "Save Draft"}</h2>
                    <form id="draft-form" class="form-grid">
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
                        <label>
                            Status
                            <select name="status">
                                <option value="draft">Draft</option>
                                <option value="ready">Ready to publish</option>
                            </select>
                        </label>
                        <label class="wide">
                            Title
                            <input name="title" placeholder="Working title">
                        </label>
                        <label class="wide">
                            <span style="display:flex;justify-content:space-between;align-items:center;">
                                <span>Copy</span>
                                <span id="draft-char-counter" class="small" style="font-family:'Geist Mono',monospace;font-variant-numeric:tabular-nums;">0 / 2200</span>
                            </span>
                            <textarea name="body" required placeholder="Write or paste your post / caption..."></textarea>
                        </label>
                        <label class="wide">
                            Reminder date (optional)
                            <input type="datetime-local" name="scheduled_for">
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
                        <option value="All" ${draftStatusFilter === "All" ? "selected" : ""}>All</option>
                        <option value="draft" ${draftStatusFilter === "draft" ? "selected" : ""}>Draft</option>
                        <option value="ready" ${draftStatusFilter === "ready" ? "selected" : ""}>Ready</option>
                        <option value="published" ${draftStatusFilter === "published" ? "selected" : ""}>Published</option>
                    </select>
                </div>
                <div class="list">
                    ${filteredDrafts.map(itemCard).join("") || '<div class="empty">No drafts saved yet. Write or generate one above.</div>'}
                </div>
            `;
        }

        bindViewActions();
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
                        instructions: "",
                    }),
                });
                const data = await response.json().catch(() => ({}));
                if (!response.ok) throw new Error(data.detail || "Generation failed.");
                const draftForm = document.getElementById("draft-form");
                draftForm.elements.body.value = data.text;
                draftForm.elements.platform.value = fd.get("platform");
                draftForm.elements.title.value = `${fd.get("task")} — ${new Date().toLocaleDateString()}`;
                status.textContent = "Draft ready below — review and save.";
                draftForm.scrollIntoView({ behavior: "smooth", block: "center" });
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
                toast("Link saved.");
            } catch (err) {
                toast(err.message || "Could not save this link.");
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
                draft_type: f.get("platform") || "Post",
                platform: f.get("platform"),
                title: f.get("title") || "Untitled draft",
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
                        toast("Copied.");
                    } catch {
                        toast("Clipboard access was blocked.");
                    }
                }
            })
        );

        viewEl.querySelectorAll("[data-draft-from]").forEach((b) =>
            b.addEventListener("click", () => {
                const x = captures.find((v) => v.id === b.dataset.draftFrom);
                if (!x) return;
                activeTab = "drafts";
                render();
                const aiForm = document.getElementById("ai-form");
                const draftForm = document.getElementById("draft-form");
                const sourceText = [x.title, x.body, x.source_url].filter(Boolean).join("\n\n");
                if (aiForm) aiForm.elements.source_text.value = sourceText;
                if (draftForm) {
                    draftForm.elements.title.value = x.title || "Video post";
                    draftForm.elements.body.value = x.body || x.source_url || "";
                }
                toast("Loaded into AI Writer.");
            })
        );

        viewEl.querySelectorAll("[data-publish]").forEach((b) =>
            b.addEventListener("click", async () => {
                if (!confirm("Mark this draft as published?")) return;
                await updateItem(b.dataset.publish, { status: "published", published_at: new Date().toISOString() });
                toast("Marked published.");
            })
        );

        viewEl.querySelectorAll("[data-delete]").forEach((b) =>
            b.addEventListener("click", async () => {
                if (!confirm("Delete this item?")) return;
                await deleteItem(b.dataset.delete);
                toast("Deleted.");
            })
        );

        viewEl.querySelectorAll("[data-cancel-sched]").forEach((b) =>
            b.addEventListener("click", async () => {
                if (!window.ClipzPublish) return;
                try {
                    await window.ClipzPublish.cancelScheduledPost(b.dataset.cancelSched);
                    toast("Scheduled post cancelled.");
                    await refresh();
                } catch (err) {
                    toast(err.message || "Could not cancel.");
                }
            })
        );

        viewEl.querySelectorAll("[data-edit]").forEach((b) =>
            b.addEventListener("click", () => {
                const x = drafts.find((v) => v.id === b.dataset.edit);
                if (!x) return;
                activeTab = "drafts";
                render();
                const form = document.getElementById("draft-form");
                editingDraftId = x.id;
                form.elements.title.value = x.title || "";
                form.elements.body.value = x.body || "";
                form.elements.platform.value = x.platform || "General";
                form.elements.status.value = x.status || "draft";
                if (x.scheduled_for) {
                    form.elements.scheduled_for.value = new Date(x.scheduled_for).toISOString().slice(0, 16);
                }
                form.scrollIntoView({ behavior: "smooth", block: "center" });
                toast("Editing draft.");
            })
        );
    }

    document.getElementById("ws-tabs")?.addEventListener("click", (e) => {
        const btn = e.target.closest("[data-ws-tab]");
        if (!btn) return;
        const next = btn.dataset.wsTab;
        if (next === "links" || next === "drafts" || next === "scheduled") {
            activeTab = next;
            const url = new URL(location.href);
            url.searchParams.set("view", next === "drafts" ? "drafts" : (next === "scheduled" ? "scheduled" : "inbox"));
            history.replaceState({}, "", url.pathname + url.search);
            render();
        }
    });

    function syncFromClipzAuth(nextSession) {
        session = nextSession && nextSession.access_token ? nextSession : null;
        guestMode = !session;
        refresh();
    }

    window.addEventListener("clipz:workspace-view", () => {
        render();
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

    const sharedText = params.get("captureText") || params.get("text") || "";
    const sharedTitle = params.get("captureTitle") || params.get("title") || "";
    const sharedUrl =
        params.get("captureUrl") ||
        params.get("url") ||
        sharedText.split(" ").find((x) => x.startsWith("http://") || x.startsWith("https://")) ||
        "";

    if (sharedText || sharedTitle || sharedUrl) {
        setTimeout(() => {
            render();
            if (activeTab === "drafts") {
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
            history.replaceState({}, "", location.pathname + (activeTab === "drafts" ? "?view=drafts" : ""));
        }, 250);
    }
})();
