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
            .cua-card{width:min(400px,100%);background:#161c24;border:1px solid rgba(235,242,250,.12);border-radius:16px;padding:24px;color:#f0f4f8;position:relative}
            .cua-close{position:absolute;top:16px;right:16px;background:transparent;border:1px solid rgba(235,242,250,.08);color:#76889c;width:32px;height:32px;border-radius:8px;cursor:pointer;font-size:16px;display:grid;place-items:center}
            .cua-close:hover{color:#f0f4f8;background:#1e2631}
            .cua-eyebrow{font-size:12px;font-weight:500;color:#82e619;margin:0 0 8px}
            .cua-card h2{margin:0 0 8px;font-size:20px;font-weight:500;letter-spacing:-.01em}
            .cua-sub{margin:0 0 20px;font-size:13px;color:#9fb0c3;line-height:1.5}
            .cua-field{display:grid;gap:6px;margin-bottom:12px;font-size:13px;color:#9fb0c3;font-weight:400}
            .cua-field input{width:100%;height:40px;padding:0 12px;border-radius:8px;border:1px solid rgba(235,242,250,.12);background:#10141a;color:#f0f4f8;font:inherit;outline:none}
            .cua-field input:focus{border-color:#82e619}
            .cua-btn{width:100%;height:40px;padding:0 16px;border-radius:8px;border:0;font:inherit;font-weight:600;font-size:14px;cursor:pointer;display:inline-flex;align-items:center;justify-content:center;gap:8px;transition:background-color 150ms cubic-bezier(.22,1,.36,1),border-color 150ms cubic-bezier(.22,1,.36,1)}
            .cua-btn-primary{background:#82e619;color:#091403}
            .cua-btn-primary:hover{background:#9bf23b}
            .cua-btn-google{margin-top:8px;background:#1e2631;color:#f0f4f8;border:1px solid rgba(235,242,250,.1)}
            .cua-btn-google:hover{border-color:rgba(235,242,250,.18);background:#253040}
            .cua-msg{margin:12px 0 0;font-size:12px;min-height:16px;color:#9fb0c3}
            .cua-msg.err{color:#e5484d}
            .cua-guest-note{margin-top:16px;padding-top:12px;border-top:1px solid rgba(235,242,250,.08);text-align:center;font-size:12px;color:#76889c}
            .cua-guest-note button{background:none;border:0;color:#9bf23b;font-weight:500;cursor:pointer;font:inherit;text-decoration:underline;text-underline-offset:3px}
            .cua-nav-auth{display:inline-flex;align-items:center;gap:8px}
            .cua-nav-pill{font-size:12px;font-weight:400;font-family:"Geist Mono",ui-monospace,monospace;color:#76889c;max-width:180px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
            .cua-nav-btn{height:32px;padding:0 12px;border-radius:8px;border:1px solid rgba(130,230,25,.42);background:rgba(130,230,25,.14);color:#9bf23b;font:inherit;font-size:13px;font-weight:500;cursor:pointer;white-space:nowrap;transition:background-color 150ms cubic-bezier(.22,1,.36,1),color 150ms cubic-bezier(.22,1,.36,1)}
            .cua-nav-btn:hover{background:#82e619;color:#091403}
            .cua-nav-btn.out{background:transparent;border-color:transparent;color:#9fb0c3}
            .cua-nav-btn.out:hover{color:#f0f4f8;background:#1e2631}
        `;
        document.head.appendChild(style);

        let isSignUpMode = false;
        const modal = document.createElement("div");
        modal.id = "clipz-unified-auth-modal";
        modal.innerHTML = `
            <div class="cua-card" role="dialog" aria-modal="true" aria-labelledby="cua-title">
                <button type="button" class="cua-close" id="cua-close-btn" aria-label="Close">&times;</button>
                <p class="cua-eyebrow">Clipz account</p>
                <h2 id="cua-title">Sign in to Clipz</h2>
                <p class="cua-sub">One account works across Clipz Studio, Video Downloader, and Workspace. Or keep using Clipz as a guest.</p>
                <form id="cua-form">
                    <label class="cua-field">Email<input type="email" id="cua-email" autocomplete="email" placeholder="you@example.com" required></label>
                    <label class="cua-field">Password<input type="password" id="cua-password" autocomplete="current-password" placeholder="At least 8 characters" minlength="8" required></label>
                    <button type="submit" class="cua-btn cua-btn-primary" id="cua-submit">Sign in</button>
                </form>
                <button type="button" class="cua-btn cua-btn-google" id="cua-google">Continue with Google</button>
                <p class="cua-msg" id="cua-msg" role="status"></p>
                <div class="cua-guest-note">
                    <button type="button" id="cua-toggle-mode">Create a new account</button>
                    &nbsp;·&nbsp;
                    <button type="button" id="cua-guest-close">Continue as guest</button>
                </div>
            </div>
        `;
        document.body.appendChild(modal);

        const updateModeUi = () => {
            document.getElementById("cua-title").textContent = isSignUpMode ? "Create your Clipz account" : "Sign in to Clipz";
            document.getElementById("cua-submit").textContent = isSignUpMode ? "Create account" : "Sign in";
            document.getElementById("cua-toggle-mode").textContent = isSignUpMode ? "Already have an account? Sign in" : "Create a new account";
            document.getElementById("cua-password").autocomplete = isSignUpMode ? "new-password" : "current-password";
        };
        document.getElementById("cua-toggle-mode").addEventListener("click", () => {
            isSignUpMode = !isSignUpMode;
            updateModeUi();
        });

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
            msg.textContent = isSignUpMode ? "Creating account..." : "Signing in...";
            btn.disabled = true;
            try {
                const endpoint = isSignUpMode ? "/api/auth/signup" : "/api/auth/login";
                const res = await fetch(`${MODAL_BASE_URL}${endpoint}`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ email, password }),
                });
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
                msg.textContent = err.message || "Could not authenticate.";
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
