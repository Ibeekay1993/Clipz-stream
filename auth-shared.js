// Unified Clipz Authentication & Guest Session Manager
// Shared across Home (/), Clipz Studio (/studio.html), Downloader (/downloader.html), and Creator Workspace (/workspace/)
(() => {
    const MODAL_BASE_URL = "https://ibeekay1993--clipz-stream-fastapi-app.modal.run";
    const SESSION_KEY = "clipz_session";
    const listeners = new Set();

    function getSession() {
        try {
            const parsed = JSON.parse(localStorage.getItem(SESSION_KEY) || "null");
            return parsed && parsed.access_token ? parsed : null;
        } catch {
            return null;
        }
    }

    function setSession(session) {
        if (session && session.access_token) {
            localStorage.setItem(SESSION_KEY, JSON.stringify(session));
        } else {
            localStorage.removeItem(SESSION_KEY);
        }
        notify();
    }

    function signOut() {
        localStorage.removeItem(SESSION_KEY);
        notify();
    }

    function getAuthHeaders() {
        const s = getSession();
        return s?.access_token ? { Authorization: `Bearer ${s.access_token}` } : {};
    }

    function onChange(fn) {
        if (typeof fn === "function") listeners.add(fn);
    }

    function notify() {
        const s = getSession();
        renderHeaderControls(s);
        listeners.forEach((fn) => {
            try { fn(s); } catch (e) { console.warn("Auth listener error:", e); }
        });
    }

    async function captureOAuthRedirect() {
        const hash = new URLSearchParams(window.location.hash.replace(/^#/, ""));
        const accessToken = hash.get("access_token");
        if (!accessToken) return;
        try {
            const res = await fetch(`${MODAL_BASE_URL}/api/auth/session`, {
                headers: { Authorization: `Bearer ${accessToken}` },
            });
            const data = await res.json().catch(() => ({}));
            if (res.ok && data.access_token) {
                setSession(data);
                history.replaceState(null, "", window.location.pathname + window.location.search);
            }
        } catch (err) {
            console.warn("OAuth session capture failed:", err);
        }
    }

    function ensureModal() {
        if (document.getElementById("clipz-unified-auth-modal")) return;
        const style = document.createElement("style");
        style.textContent = `
            #clipz-unified-auth-modal{position:fixed;inset:0;z-index:9999;background:rgba(5,9,18,.78);backdrop-filter:blur(8px);display:none;align-items:center;justify-content:center;padding:20px;font-family:Inter,system-ui,sans-serif}
            #clipz-unified-auth-modal.open{display:flex}
            .cua-card{width:min(420px,100%);background:linear-gradient(160deg,#142033,#101723);border:1px solid #293649;border-radius:18px;padding:26px;color:#f4f7fb;box-shadow:0 24px 60px rgba(0,0,0,.5);position:relative}
            .cua-close{position:absolute;top:14px;right:14px;background:rgba(255,255,255,.06);border:1px solid #293649;color:#9ba9ba;width:32px;height:32px;border-radius:9px;cursor:pointer;font-size:16px}
            .cua-close:hover{color:#fff;background:rgba(255,255,255,.12)}
            .cua-eyebrow{font-size:10px;letter-spacing:.15em;font-weight:800;color:#10b981;text-transform:uppercase;margin:0 0 6px}
            .cua-card h2{margin:0 0 6px;font-size:21px;letter-spacing:-.02em}
            .cua-sub{margin:0 0 16px;font-size:13px;color:#9ba9ba;line-height:1.5}
            .cua-field{display:grid;gap:6px;margin-bottom:12px;font-size:12.5px;color:#cbd5e1;font-weight:600}
            .cua-field input{width:100%;padding:11px 12px;border-radius:10px;border:1px solid #293649;background:#090d16;color:#f4f7fb;font:inherit;outline:none}
            .cua-field input:focus{border-color:#10b981;box-shadow:0 0 0 3px rgba(16,185,129,.16)}
            .cua-btn{width:100%;padding:11px 14px;border-radius:10px;border:0;font:inherit;font-weight:700;font-size:13.5px;cursor:pointer;display:inline-flex;align-items:center;justify-content:center;gap:8px}
            .cua-btn-primary{background:#10b981;color:#052016}
            .cua-btn-primary:hover{background:#34d399}
            .cua-btn-google{margin-top:9px;background:#182336;color:#f4f7fb;border:1px solid #293649}
            .cua-btn-google:hover{background:#202f47}
            .cua-msg{margin:12px 0 0;font-size:12.5px;min-height:18px;color:#9ba9ba}
            .cua-msg.err{color:#f87171}
            .cua-guest-note{margin-top:12px;text-align:center;font-size:12px;color:#94a3b8}
            .cua-guest-note button{background:none;border:0;color:#10b981;font-weight:700;cursor:pointer;font:inherit}
            .cua-nav-auth{display:inline-flex;align-items:center;gap:8px}
            .cua-nav-pill{font-size:12px;font-weight:600;color:#cbd5e1;background:rgba(255,255,255,.05);border:1px solid #293649;padding:6px 11px;border-radius:999px;max-width:190px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
            .cua-nav-btn{padding:7px 13px;border-radius:9px;border:1px solid rgba(16,185,129,.4);background:rgba(16,185,129,.14);color:#6ee7b7;font:inherit;font-size:12.5px;font-weight:700;cursor:pointer;white-space:nowrap}
            .cua-nav-btn:hover{background:#10b981;color:#052016}
            .cua-nav-btn.out{background:rgba(255,255,255,.06);border-color:#293649;color:#cbd5e1}
            .cua-nav-btn.out:hover{background:rgba(255,255,255,.14);color:#fff}
        `;
        document.head.appendChild(style);

        const modal = document.createElement("div");
        modal.id = "clipz-unified-auth-modal";
        modal.innerHTML = `
            <div class="cua-card" role="dialog" aria-modal="true" aria-labelledby="cua-title">
                <button type="button" class="cua-close" id="cua-close-btn" aria-label="Close">&times;</button>
                <p class="cua-eyebrow">ONE CLIPZ ACCOUNT</p>
                <h2 id="cua-title">Sign in or create account</h2>
                <p class="cua-sub">One login works across Clipz Home, Clipz Studio, Video Downloader, and Creator Workspace. Or keep using Clipz as a guest.</p>
                <form id="cua-form">
                    <label class="cua-field">Email<input type="email" id="cua-email" autocomplete="email" placeholder="you@example.com" required></label>
                    <label class="cua-field">Password<input type="password" id="cua-password" autocomplete="current-password" placeholder="At least 8 characters" minlength="8" required></label>
                    <button type="submit" class="cua-btn cua-btn-primary" id="cua-submit">Continue with Email</button>
                </form>
                <button type="button" class="cua-btn cua-btn-google" id="cua-google">Continue with Google</button>
                <p class="cua-msg" id="cua-msg" role="status"></p>
                <div class="cua-guest-note">Just browsing? <button type="button" id="cua-guest-close">Continue as guest</button></div>
            </div>
        `;
        document.body.appendChild(modal);

        modal.addEventListener("click", (e) => {
            if (e.target === modal) closeModal();
        });
        document.getElementById("cua-close-btn").addEventListener("click", closeModal);
        document.getElementById("cua-guest-close").addEventListener("click", closeModal);
        document.getElementById("cua-google").addEventListener("click", () => {
            const redirectTo = encodeURIComponent(window.location.origin + window.location.pathname);
            window.location.href = `${MODAL_BASE_URL}/api/auth/google?redirect_to=${redirectTo}`;
        });
        document.getElementById("cua-form").addEventListener("submit", async (e) => {
            e.preventDefault();
            const email = document.getElementById("cua-email").value.trim();
            const password = document.getElementById("cua-password").value;
            const btn = document.getElementById("cua-submit");
            const msg = document.getElementById("cua-msg");
            msg.className = "cua-msg";
            msg.textContent = "Checking your account...";
            btn.disabled = true;
            try {
                let res = await fetch(`${MODAL_BASE_URL}/api/auth/login`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ email, password }),
                });
                if (!res.ok) {
                    res = await fetch(`${MODAL_BASE_URL}/api/auth/signup`, {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({ email, password }),
                    });
                }
                const data = await res.json().catch(() => ({}));
                if (!res.ok) throw new Error(data.detail || data.message || "Authentication failed.");
                if (data.access_token) {
                    setSession(data);
                    msg.textContent = "Signed in across all Clipz tools.";
                    setTimeout(closeModal, 500);
                } else {
                    msg.textContent = data.message || "Check your email to confirm your account.";
                }
            } catch (err) {
                msg.className = "cua-msg err";
                msg.textContent = err.message || "Could not sign in.";
            } finally {
                btn.disabled = false;
            }
        });
    }

    function openModal() {
        ensureModal();
        const modal = document.getElementById("clipz-unified-auth-modal");
        const msg = document.getElementById("cua-msg");
        if (msg) { msg.textContent = ""; msg.className = "cua-msg"; }
        if (modal) modal.classList.add("open");
    }

    function closeModal() {
        const modal = document.getElementById("clipz-unified-auth-modal");
        if (modal) modal.classList.remove("open");
    }

    function renderHeaderControls(session) {
        document.querySelectorAll("[data-clipz-auth-slot]").forEach((slot) => {
            if (session && session.email) {
                slot.innerHTML = `
                    <span class="cua-nav-auth">
                        <span class="cua-nav-pill" title="${session.email}">${session.email}</span>
                        <button type="button" class="cua-nav-btn out" data-cua-signout>Sign out</button>
                    </span>
                `;
                slot.querySelector("[data-cua-signout]")?.addEventListener("click", signOut);
            } else {
                slot.innerHTML = `
                    <span class="cua-nav-auth">
                        <span class="cua-nav-pill">Guest</span>
                        <button type="button" class="cua-nav-btn" data-cua-signin>Sign in</button>
                    </span>
                `;
                slot.querySelector("[data-cua-signin]")?.addEventListener("click", openModal);
            }
        });
    }

    window.ClipzAuth = {
        getSession,
        setSession,
        signOut,
        getAuthHeaders,
        openModal,
        closeModal,
        onChange,
    };

    window.addEventListener("storage", (e) => {
        if (e.key === SESSION_KEY) notify();
    });

    document.addEventListener("DOMContentLoaded", async () => {
        ensureModal();
        await captureOAuthRedirect();
        notify();
    });
})();
