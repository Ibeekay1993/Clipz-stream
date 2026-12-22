// Clipz Unified App Shell — Renders one consistent sidebar + topbar on every page
(() => {
    let appVersionCheckToken = 0;

    const ICONS = {
        overview: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/></svg>',
        studio: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><line x1="20" y1="4" x2="8.12" y2="15.88"/><line x1="14.47" y1="14.48" x2="20" y2="20"/><line x1="8.12" y1="8.12" x2="12" y2="12"/></svg>',
        downloader: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>',
        inbox: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="22 12 16 12 14 15 10 15 8 12 2 12"/><path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/></svg>',
        drafts: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20h9"/><path d="M16.5 3.5a2.121 2.121 0 1 1 3 3L7 19l-4 1 1-4 12.5-12.5z"/></svg>',
        planner: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="18" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg>',
        media: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="4" width="20" height="16" rx="2"/><path d="M10 4v16"/></svg>',
        connections: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>',
        guide: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>',
        android: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><rect x="5" y="2" width="14" height="20" rx="2"/><line x1="12" y1="18" x2="12.01" y2="18"/></svg>',
        menu: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round"><line x1="3" y1="6" x2="21" y2="6"/><line x1="3" y1="12" x2="21" y2="12"/><line x1="3" y1="18" x2="21" y2="18"/></svg>',
        close: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>',
    };

    const CREATE_NAV = [
        { id: "home", label: "Home", href: "/", icon: ICONS.overview },
        { id: "studio", label: "Clip a video", href: "/studio.html", icon: ICONS.studio },
        { id: "downloader", label: "Download video", href: "/downloader.html", icon: ICONS.downloader },
    ];

    const WORKSPACE_NAV = [
        { id: "ws-overview", view: "overview", label: "Workspace home", href: "/workspace/?view=overview", icon: ICONS.overview },
        { id: "ws-inbox", view: "inbox", label: "Content inbox", href: "/workspace/?view=inbox", icon: ICONS.inbox },
        { id: "ws-drafts", view: "drafts", label: "Draft studio", href: "/workspace/?view=drafts", icon: ICONS.drafts },
        { id: "ws-planner", view: "planner", label: "Publishing planner", href: "/workspace/?view=planner", icon: ICONS.planner },
        { id: "ws-media", view: "media", label: "Media studio", href: "/workspace/?view=media", icon: ICONS.media },
        { id: "ws-connections", view: "connections", label: "Connections", href: "/workspace/?view=connections", icon: ICONS.connections },
    ];

    const HELP_NAV = [
        { id: "guide", label: "How to use", href: "/guide.html", icon: ICONS.guide },
    ];

    function setActiveNav(activeKey, pageTitle) {
        document.querySelectorAll(".clipz-nav-item").forEach((el) => {
            el.classList.toggle("active", el.dataset.navId === activeKey);
        });
        const crumb = document.getElementById("clipz-topbar-current");
        if (crumb && pageTitle) crumb.textContent = pageTitle;
    }

    function updateFooterStatus(session) {
        const el = document.getElementById("clipz-sidebar-status");
        if (!el) return;
        el.textContent = session?.email ? session.email : "Guest · 24h local";
    }

    function mountShell() {
        const root = document.getElementById("clipz-page-root");
        if (!root) return;

        const activePage = document.body.dataset.clipzPage || "home";
        const pageTitle = document.body.dataset.clipzTitle || "Home";
        const isWorkspace = activePage.startsWith("ws-");

        document.body.classList.add("clipz-shell-body");

        let nativeVerTag = "";
        try {
            if (window.ClipzNative && typeof window.ClipzNative.getVersion === "function") {
                const v = String(window.ClipzNative.getVersion() || "").trim();
                if (v) nativeVerTag = `<span class="clipz-sidebar-ver">v${v.replace(/[&<>"']/g, "")}</span>`;
            }
        } catch {}

        const sidebar = document.createElement("aside");
        sidebar.className = "clipz-sidebar";
        sidebar.setAttribute("aria-label", "Clipz navigation");
        sidebar.innerHTML = `
            <div class="clipz-sidebar-header">
                <a class="clipz-sidebar-brand" href="/" aria-label="Clipz home">
                    <img src="/clipz-logo.png" alt="Clipz logo" width="28" height="28">
                    <span>Clipz</span>
                </a>
                <button type="button" class="clipz-drawer-close" id="clipz-drawer-close" aria-label="Close menu">
                    ${ICONS.close}
                </button>
            </div>

            <p class="clipz-nav-group-label">Create</p>
            <nav class="clipz-nav-list">
                ${CREATE_NAV.map(
                    (item) => `
                        <a class="clipz-nav-item ${activePage === item.id ? "active" : ""}" data-nav-id="${item.id}" href="${item.href}">
                            ${item.icon}
                            <span>${item.label}</span>
                        </a>
                    `
                ).join("")}
            </nav>

            <p class="clipz-nav-group-label">Workspace</p>
            <nav class="clipz-nav-list">
                ${WORKSPACE_NAV.map((item) =>
                    isWorkspace
                        ? `<button type="button" class="clipz-nav-item ${activePage === item.id ? "active" : ""}" data-nav-id="${item.id}" data-ws-view="${item.view}">
                               ${item.icon}
                               <span>${item.label}</span>
                           </button>`
                        : `<a class="clipz-nav-item ${activePage === item.id ? "active" : ""}" data-nav-id="${item.id}" href="${item.href}">
                               ${item.icon}
                               <span>${item.label}</span>
                           </a>`
                ).join("")}
            </nav>

            <p class="clipz-nav-group-label">Guide</p>
            <nav class="clipz-nav-list">
                ${HELP_NAV.map(
                    (item) => `
                        <a class="clipz-nav-item ${activePage === item.id ? "active" : ""}" data-nav-id="${item.id}" href="${item.href}">
                            ${item.icon}
                            <span>${item.label}</span>
                        </a>
                    `
                ).join("")}
            </nav>

            <div class="clipz-sidebar-footer">
                ${window.ClipzNative ? "" : `<a class="clipz-nav-item clipz-apk-link" href="/clipz-android.apk" download="Clipz-Android.apk">${ICONS.android}<span>Get Android App</span></a>`}
                <div class="clipz-sidebar-meta">
                    <span class="clipz-sidebar-status" id="clipz-sidebar-status">Guest · 24h local</span>
                    ${nativeVerTag}
                </div>
            </div>
        `;

        const backdrop = document.createElement("div");
        backdrop.className = "clipz-mobile-backdrop";
        backdrop.addEventListener("click", () => document.body.classList.remove("clipz-drawer-open"));

        const mainCol = document.createElement("div");
        mainCol.className = "clipz-main-column";

        const topbar = document.createElement("header");
        topbar.className = "clipz-topbar";
        topbar.innerHTML = `
            <div class="clipz-topbar-left">
                <button type="button" class="clipz-menu-toggle" id="clipz-menu-toggle" aria-label="Open menu">
                    ${ICONS.menu}
                </button>
                <div class="clipz-breadcrumb">
                    <a class="clipz-topbar-brand" href="/">
                        <img src="/clipz-logo.png" alt="" width="20" height="20">
                        <span>Clipz</span>
                    </a>
                    <span class="clipz-breadcrumb-sep">/</span>
                    <span class="clipz-breadcrumb-current" id="clipz-topbar-current">${pageTitle}</span>
                </div>
            </div>
            <div data-clipz-auth-slot></div>
        `;

        const content = document.createElement("div");
        content.className = "clipz-content";
        content.appendChild(root);

        mainCol.appendChild(topbar);
        mainCol.appendChild(content);

        document.body.prepend(backdrop);
        document.body.prepend(sidebar);
        document.body.appendChild(mainCol);

        document.getElementById("clipz-menu-toggle")?.addEventListener("click", () => {
            document.body.classList.toggle("clipz-drawer-open");
        });
        document.getElementById("clipz-drawer-close")?.addEventListener("click", () => {
            document.body.classList.remove("clipz-drawer-open");
        });
        document.addEventListener("keydown", (e) => {
            if (e.key === "Escape" && document.body.classList.contains("clipz-drawer-open")) {
                document.body.classList.remove("clipz-drawer-open");
            }
        });

        sidebar.addEventListener("click", (e) => {
            const btn = e.target.closest("[data-ws-view]");
            if (btn) {
                const view = btn.dataset.wsView;
                window.dispatchEvent(new CustomEvent("clipz:workspace-view", { detail: { view } }));
                document.body.classList.remove("clipz-drawer-open");
            } else if (e.target.closest("a.clipz-nav-item")) {
                document.body.classList.remove("clipz-drawer-open");
            }
        });

        if (window.ClipzAuth) {
            window.ClipzAuth.onChange(updateFooterStatus);
            updateFooterStatus(window.ClipzAuth.getSession());
        }

        // Show exact Android app version + guaranteed in-app update banner for any older APK (including v1.1–v1.4)
        checkNativeAppVersion(mainCol);
    }

    function getDismissedUpdateVersion() {
        try {
            return Number(sessionStorage.getItem("clipz_dismissed_update_v") || 0);
        } catch {
            return 0;
        }
    }

    function setDismissedUpdateVersion(ver) {
        try {
            sessionStorage.setItem("clipz_dismissed_update_v", String(ver || 0));
        } catch {}
    }

    let lastUpdatePctSeen = 0;

    window.__clipzUpdateProgress = (percent, label) => {
        const fill = document.getElementById("clipz-update-progress-fill");
        const wrap = document.getElementById("clipz-update-progress-wrap");
        const text = document.getElementById("clipz-update-progress-label");
        const btn = document.getElementById("clipz-update-popup-btn");
        const bannerCopy = document.querySelector(".clipz-update-banner .clipz-update-copy span");
        if (typeof percent === "number" && percent > lastUpdatePctSeen) {
            lastUpdatePctSeen = percent;
        }
        if (wrap) wrap.classList.add("show");
        if (fill && typeof percent === "number") {
            fill.style.width = `${Math.max(2, Math.min(100, percent))}%`;
        }
        if (text && label) text.textContent = label;
        if (bannerCopy && label) bannerCopy.textContent = label;
        if (btn && percent >= 100) {
            btn.disabled = false;
            btn.textContent = "Install now";
        }
    };

    function checkNativeAppVersion(mainCol) {
        const checkToken = ++appVersionCheckToken;
        mainCol.querySelectorAll(".clipz-update-banner").forEach((banner) => banner.remove());
        if (!window.ClipzNative) return;
        let localCode = 0;
        let localName = "1.1";
        try {
            if (typeof window.ClipzNative.getVersionCode === "function") {
                localCode = Number(window.ClipzNative.getVersionCode()) || 0;
            }
            if (typeof window.ClipzNative.getVersion === "function") {
                const raw = String(window.ClipzNative.getVersion() || "").trim();
                if (raw) localName = raw.replace(/-native$/i, "");
            }
        } catch {}

        // Immediate CSS safety shim if running an older APK without physical statusBarSpacer (< v1.5 / code 6)
        if (localCode < 6) {
            document.body.classList.add("clipz-old-apk");
        } else {
            document.body.classList.remove("clipz-old-apk");
        }

        const statusEl = document.getElementById("clipz-sidebar-status");
        if (statusEl) {
            statusEl.title = `Clipz Android v${localName}`;
        }

        fetch(`/app-version.json?t=${Date.now()}`, { cache: "no-store" })
            .then((r) => (r.ok ? r.json() : null))
            .then((meta) => {
                if (checkToken !== appVersionCheckToken) return;
                if (!meta || !meta.versionCode) return;
                const remoteCode = Number(meta.versionCode);
                if (remoteCode <= localCode) {
                    document.getElementById("clipz-update-overlay")?.remove();
                    return;
                }

                const updateUrl = new URL(meta.apkUrl || "/clipz-android.apk", window.location.href);
                updateUrl.searchParams.set("t", String(Date.now()));
                const hasBgStaging = typeof window.ClipzNative?.getUpdateStateJson === "function";
                let updateState = { status: "idle", versionCode: 0, progress: 0 };
                try {
                    if (hasBgStaging) {
                        updateState = JSON.parse(window.ClipzNative.getUpdateStateJson() || "{}") || updateState;
                    }
                } catch {}
                const isBgDownloading = updateState.status === "downloading";
                const isReadyOnPhone = updateState.status === "ready";
                if (hasBgStaging && isBgDownloading) {
                    document.getElementById("clipz-update-overlay")?.remove();
                }
                const startUpdate = (btnEl, noteEl, wrapEl, fillEl) => {
                    const native = window.ClipzNative;
                    if (!native || typeof native.downloadAndInstallUpdate !== "function") {
                        window.location.assign(updateUrl.toString());
                        return;
                    }
                    let started = false;
                    try {
                        started = native.downloadAndInstallUpdate(updateUrl.toString());
                    } catch (error) {
                        console.error("Could not start the Android update:", error);
                    }
                    if (started) {
                        if (btnEl) {
                            btnEl.disabled = true;
                            btnEl.textContent = isReadyOnPhone ? "Opening installer..." : "Updating...";
                            if (isReadyOnPhone) {
                                setTimeout(() => {
                                    btnEl.disabled = false;
                                    btnEl.textContent = "Install now";
                                }, 1800);
                            }
                        }
                        if (!isReadyOnPhone) {
                            if (wrapEl) wrapEl.classList.add("show");
                            if (fillEl) fillEl.style.width = `${Math.max(10, Number(updateState.progress || 10))}%`;
                            if (noteEl) {
                                noteEl.textContent = "Downloading in the background. Android will open the installer when ready.";
                            }
                            const baselinePct = Math.max(lastUpdatePctSeen, Number(updateState.progress || 0));
                            setTimeout(() => {
                                if (lastUpdatePctSeen <= baselinePct && lastUpdatePctSeen < 100) {
                                    if (btnEl) {
                                        btnEl.disabled = false;
                                        btnEl.textContent = "Retry update";
                                    }
                                    if (noteEl) {
                                        noteEl.textContent = "Background download is taking too long — tap 'Save APK directly' below instead.";
                                    }
                                    const directLink = document.getElementById("clipz-update-direct-link");
                                    if (directLink) directLink.classList.add("highlight");
                                }
                            }, 10_000);
                        }
                    }
                };

                // Compact top banner (always unobtrusive while background download runs)
                const banner = document.createElement("div");
                banner.className = "clipz-update-banner";
                banner.setAttribute("role", "alert");
                const bannerTitle = isReadyOnPhone
                    ? `Clipz v${meta.versionName} ready on phone`
                    : `Clipz v${meta.versionName} available`;
                const bannerSub = isReadyOnPhone
                    ? "Downloaded in the background — tap Install now (2 seconds)."
                    : isBgDownloading
                        ? `Downloading silently in background (${Number(updateState.progress || 5)}%)...`
                        : `You're on v${localName}. Tap to download and install the update.`;
                const bannerCta = isReadyOnPhone
                    ? "Install now"
                    : isBgDownloading
                        ? "View progress"
                        : "Update now";
                banner.innerHTML = `
                    <div class="clipz-update-copy">
                        <strong>${bannerTitle}</strong>
                        <span>${bannerSub}</span>
                    </div>
                    <button class="clipz-update-btn" type="button">${bannerCta}</button>
                `;
                mainCol.insertBefore(banner, mainCol.children[1] || null);
                const bannerBtn = banner.querySelector(".clipz-update-btn");
                bannerBtn.addEventListener("click", () => {
                    startUpdate(
                        bannerBtn,
                        banner.querySelector(".clipz-update-copy span"),
                        document.getElementById("clipz-update-progress-wrap"),
                        document.getElementById("clipz-update-progress-fill"),
                    );
                });

                // On v1.11+ (hasBgStaging), wait until background download completes ("ready") or errors before popping up
                // so cold-launch timing never flashes an early "Update now" popup. Remember "Later" in sessionStorage.
                const canPopupForEngine = hasBgStaging ? (isReadyOnPhone || updateState.status === "error") : true;
                const shouldPopupNow = canPopupForEngine && getDismissedUpdateVersion() !== remoteCode && !document.getElementById("clipz-update-overlay");
                if (shouldPopupNow) {
                    const escUpdate = (s) => String(s || "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
                    const highlights = Array.isArray(meta.highlights) && meta.highlights.length ? meta.highlights : null;
                    const bodyHtml = highlights
                        ? `<p>${isReadyOnPhone ? "Downloaded automatically and ready to install" : `Upgrading from v${escUpdate(localName)}`}</p>
                           <ul class="clipz-update-list">${highlights.map((h) => `<li>${escUpdate(h)}</li>`).join("")}</ul>`
                        : `<p id="clipz-update-dialog-notes">You're currently on v${escUpdate(localName)}. ${escUpdate(meta.notes || "Update now for the latest improvements.")}</p>`;
                    const overlay = document.createElement("div");
                    overlay.id = "clipz-update-overlay";
                    overlay.className = "clipz-update-overlay";
                    overlay.innerHTML = `
                        <div class="clipz-update-dialog" role="alertdialog" aria-modal="true" aria-labelledby="clipz-update-dialog-title">
                            <p class="clipz-update-dialog-eyebrow">What's new in v${escUpdate(meta.versionName)}</p>
                            <h3 id="clipz-update-dialog-title">${isReadyOnPhone ? `Clipz v${escUpdate(meta.versionName)} downloaded` : `Clipz v${escUpdate(meta.versionName)} is ready`}</h3>
                            ${bodyHtml}
                            <div class="clipz-update-progress-wrap" id="clipz-update-progress-wrap">
                                <div class="clipz-update-progress-track">
                                    <div class="clipz-update-progress-fill" id="clipz-update-progress-fill"></div>
                                </div>
                                <div class="clipz-update-progress-label" id="clipz-update-progress-label">Preparing background download...</div>
                            </div>
                            <div class="clipz-update-dialog-actions">
                                <button type="button" class="clipz-update-btn-secondary" id="clipz-update-later-btn">Later</button>
                                <button type="button" class="clipz-update-btn" id="clipz-update-popup-btn">${isReadyOnPhone ? "Install now" : "Update now"}</button>
                            </div>
                            <a class="clipz-update-direct-link" id="clipz-update-direct-link" href="/clipz-android.apk" download="Clipz-Android.apk">Save APK directly (${escUpdate(meta.versionName)})</a>
                        </div>
                    `;
                    document.body.appendChild(overlay);
                    document.getElementById("clipz-update-later-btn")?.addEventListener("click", () => {
                        setDismissedUpdateVersion(remoteCode);
                        overlay.remove();
                    });
                    const popupBtn = document.getElementById("clipz-update-popup-btn");
                    popupBtn?.addEventListener("click", () => {
                        startUpdate(
                            popupBtn,
                            document.getElementById("clipz-update-progress-label"),
                            document.getElementById("clipz-update-progress-wrap"),
                            document.getElementById("clipz-update-progress-fill"),
                        );
                    });
                }
            })
            .catch(() => {});
    }

    function refreshNativeAppVersion() {
        const mainCol = document.querySelector(".clipz-main-column");
        if (mainCol) checkNativeAppVersion(mainCol);
    }

    window.ClipzShell = {
        setActiveNav,
        refreshAppVersion: refreshNativeAppVersion,
    };

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", mountShell);
    } else {
        mountShell();
    }

    if ("serviceWorker" in navigator) {
        window.addEventListener("load", () => {
            navigator.serviceWorker.register("/sw.js").catch(() => {});
        });
    }
})();
