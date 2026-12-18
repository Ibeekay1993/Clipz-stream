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
            #clipz-unified-auth-modal{position:fixed;inset:0;z-index:9999;background:rgba(15,15,16,.76);backdrop-filter:blur(8px);display:none;align-items:center;justify-content:center;padding:24px;font-family:"Geist",-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
            #clipz-unified-auth-modal.open{display:flex}
            .cua-card{width:min(400px,100%);background:#19191b;border:1px solid rgba(237,237,237,.12);border-radius:16px;padding:24px;color:#ededed;position:relative}
            .cua-close{position:absolute;top:16px;right:16px;background:transparent;border:1px solid rgba(237,237,237,.08);color:#85858b;width:32px;height:32px;border-radius:8px;cursor:pointer;font-size:16px;display:grid;place-items:center}
            .cua-close:hover{color:#ededed;background:#232325}
            .cua-eyebrow{font-size:12px;font-weight:400;color:#85858b;margin:0 0 8px}
            .cua-card h2{margin:0 0 8px;font-size:20px;font-weight:500;letter-spacing:-.01em}
            .cua-sub{margin:0 0 20px;font-size:13px;color:#a1a1a6;line-height:1.5}
            .cua-field{display:grid;gap:6px;margin-bottom:12px;font-size:13px;color:#a1a1a6;font-weight:400}
            .cua-field input{width:100%;height:40px;padding:0 12px;border-radius:8px;border:1px solid rgba(237,237,237,.1);background:#141415;color:#ededed;font:inherit;outline:none}
            .cua-field input:focus{border-color:#34b87a}
            .cua-btn{width:100%;height:40px;padding:0 16px;border-radius:8px;border:0;font:inherit;font-weight:500;font-size:14px;cursor:pointer;display:inline-flex;align-items:center;justify-content:center;gap:8px;transition:background-color 150ms cubic-bezier(.22,1,.36,1),border-color 150ms cubic-bezier(.22,1,.36,1)}
            .cua-btn-primary{background:#ededed;color:#141415}
            .cua-btn-primary:hover{background:#ffffff}
            .cua-btn-google{margin-top:8px;background:#232325;color:#ededed;border:1px solid rgba(237,237,237,.08)}
            .cua-btn-google:hover{border-color:rgba(237,237,237,.16);background:#2a2a2d}
            .cua-msg{margin:12px 0 0;font-size:12px;min-height:16px;color:#a1a1a6}
            .cua-msg.err{color:#e5484d}
            .cua-guest-note{margin-top:16px;padding-top:12px;border-top:1px solid rgba(237,237,237,.08);text-align:center;font-size:12px;color:#85858b}
            .cua-guest-note button{background:none;border:0;color:#ededed;font-weight:500;cursor:pointer;font:inherit;text-decoration:underline;text-underline-offset:3px}
            .cua-nav-auth{display:inline-flex;align-items:center;gap:8px}
            .cua-nav-pill{font-size:12px;font-weight:400;font-family:"Geist Mono",ui-monospace,monospace;color:#85858b;max-width:180px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
            .cua-nav-btn{height:32px;padding:0 12px;border-radius:8px;border:1px solid rgba(237,237,237,.1);background:#232325;color:#ededed;font:inherit;font-size:13px;font-weight:500;cursor:pointer;white-space:nowrap;transition:background-color 150ms cubic-bezier(.22,1,.36,1),border-color 150ms cubic-bezier(.22,1,.36,1)}
            .cua-nav-btn:hover{border-color:rgba(237,237,237,.18);background:#2c2c2f}
            .cua-nav-btn.out{background:transparent;border-color:transparent;color:#a1a1a6}
            .cua-nav-btn.out:hover{color:#ededed;background:#232325}
        `;
        document.head.appendChild(style);

        const modal = document.createElement("div");
        modal.id = "clipz-unified-auth-modal";
        modal.innerHTML = `
            <div class="cua-card" role="dialog" aria-modal="true" aria-labelledby="cua-title">
                <button type="button" class="cua-close" id="cua-close-btn" aria-label="Close">&times;</button>
                <p class="cua-eyebrow">Clipz account</p>
                <h2 id="cua-title">Sign in or create an account</h2>
                <p class="cua-sub">One account works across Clipz Studio, Video Downloader, and Workspace. Or keep using Clipz as a guest.</p>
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
