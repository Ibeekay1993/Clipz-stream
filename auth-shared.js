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
            .cua-eyebrow{font-size:12px;font-weight:500;color:#5ec285;margin:0 0 8px}
            .cua-card h2{margin:0 0 8px;font-size:20px;font-weight:500;letter-spacing:-.01em}
            .cua-sub{margin:0 0 20px;font-size:13px;color:#9fb0c3;line-height:1.5}
            .cua-tabs{display:grid;grid-template-columns:1fr 1fr;gap:4px;padding:4px;border-radius:10px;background:#10141a;border:1px solid rgba(235,242,250,.08);margin-bottom:16px}
            .cua-tab{height:34px;border:0;border-radius:7px;background:transparent;color:#9fb0c3;font:inherit;font-size:13px;font-weight:500;cursor:pointer;transition:background-color 140ms ease,color 140ms ease}
            .cua-tab.active{background:#1e2631;color:#f0f4f8}
            .cua-field{display:grid;gap:6px;margin-bottom:12px;font-size:13px;color:#9fb0c3;font-weight:400}
            .cua-pw-wrap{position:relative;display:flex;align-items:center}
            .cua-field input{width:100%;height:40px;padding:0 12px;border-radius:8px;border:1px solid rgba(235,242,250,.12);background:#10141a;color:#f0f4f8;font:inherit;outline:none}
            .cua-pw-wrap input{padding-right:54px}
            .cua-pw-toggle{position:absolute;right:8px;height:28px;padding:0 8px;border:0;border-radius:6px;background:transparent;color:#76889c;font:inherit;font-size:12px;cursor:pointer}
            .cua-pw-toggle:hover{color:#f0f4f8;background:#1e2631}
            .cua-hint{margin:-6px 0 12px;font-size:11.5px;color:#76889c}
            .cua-field input:focus{border-color:#5ec285}
            .cua-btn{width:100%;height:40px;padding:0 16px;border-radius:8px;border:0;font:inherit;font-weight:600;font-size:14px;cursor:pointer;display:inline-flex;align-items:center;justify-content:center;gap:8px;transition:background-color 150ms cubic-bezier(.22,1,.36,1),border-color 150ms cubic-bezier(.22,1,.36,1)}
            .cua-btn-primary{background:#3fa668;color:#07140c}
            .cua-btn-primary:hover{background:#5ec285}
            .cua-btn-google{margin-top:8px;background:#1e2631;color:#f0f4f8;border:1px solid rgba(235,242,250,.1)}
            .cua-btn-google:hover{border-color:rgba(235,242,250,.18);background:#253040}
            .cua-msg{margin:0 0 12px;padding:0;font-size:12.5px;line-height:1.45;min-height:0;color:#9fb0c3;display:none}
            .cua-msg.show{display:block}
            .cua-msg.err{padding:9px 12px;border-radius:8px;background:rgba(229,72,77,.12);border:1px solid rgba(229,72,77,.35);color:#ff9ba0}
            .cua-msg.ok{padding:9px 12px;border-radius:8px;background:rgba(63,166,104,.12);border:1px solid rgba(94,194,133,.32);color:#5ec285}
            .cua-btn:disabled{opacity:.65;cursor:wait}
            .cua-guest-note{margin-top:16px;padding-top:12px;border-top:1px solid rgba(235,242,250,.08);text-align:center;font-size:12px;color:#76889c}
            .cua-guest-note button{background:none;border:0;color:#5ec285;font-weight:500;cursor:pointer;font:inherit;text-decoration:underline;text-underline-offset:3px}
            .cua-nav-auth{display:inline-flex;align-items:center;gap:8px}
            .cua-nav-pill{font-size:12px;font-weight:400;font-family:"Geist Mono",ui-monospace,monospace;color:#76889c;max-width:180px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
            .cua-nav-btn{height:32px;padding:0 12px;border-radius:8px;border:1px solid rgba(240,244,248,.14);background:#1f242b;color:#f2f4f7;font:inherit;font-size:13px;font-weight:500;cursor:pointer;white-space:nowrap;transition:background-color 150ms cubic-bezier(.22,1,.36,1),border-color 150ms cubic-bezier(.22,1,.36,1)}
            .cua-nav-btn:hover{background:#2a313a;border-color:rgba(240,244,248,.24)}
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
                <p class="cua-sub">One account unlocks higher daily quotas, saved Workspace drafts, and direct social publishing.</p>
                <div class="cua-tabs" role="tablist">
                    <button type="button" class="cua-tab active" id="cua-tab-signin" role="tab" aria-selected="true">Sign in</button>
                    <button type="button" class="cua-tab" id="cua-tab-signup" role="tab" aria-selected="false">Create account</button>
                </div>
                <form id="cua-form" novalidate>
                    <label class="cua-field">Email<input type="email" id="cua-email" autocomplete="email" placeholder="you@example.com" required></label>
                    <label class="cua-field">Password
                        <span class="cua-pw-wrap">
                            <input type="password" id="cua-password" autocomplete="current-password" placeholder="At least 8 characters" minlength="8" maxlength="128" required>
                            <button type="button" class="cua-pw-toggle" id="cua-pw-toggle">Show</button>
                        </span>
                    </label>
                    <p class="cua-hint" id="cua-pw-hint" style="display:none;">Use 8+ characters with at least one letter and one number.</p>
                    <label class="cua-field" id="cua-confirm-wrap" style="display:none;">Confirm password
                        <input type="password" id="cua-password-confirm" autocomplete="new-password" placeholder="Re-enter your password" minlength="8" maxlength="128">
                    </label>
                    <p class="cua-msg" id="cua-msg" role="status" aria-live="polite"></p>
                    <button type="submit" class="cua-btn cua-btn-primary" id="cua-submit">Sign in</button>
                </form>
                <button type="button" class="cua-btn cua-btn-google" id="cua-google">Continue with Google</button>
                <div class="cua-guest-note">
                    <button type="button" id="cua-guest-close">Continue as guest (no account needed)</button>
                </div>
            </div>
        `;
        document.body.appendChild(modal);

        const setMsg = (text, kind = "") => {
            const msg = document.getElementById("cua-msg");
            if (!msg) return;
            msg.textContent = text || "";
            msg.className = text ? `cua-msg show ${kind}`.trim() : "cua-msg";
        };

        const updateModeUi = (signupFlag) => {
            isSignUpMode = Boolean(signupFlag);
            document.getElementById("cua-title").textContent = isSignUpMode ? "Create your Clipz account" : "Sign in to Clipz";
            document.getElementById("cua-submit").textContent = isSignUpMode ? "Create account" : "Sign in";
            document.getElementById("cua-password").autocomplete = isSignUpMode ? "new-password" : "current-password";
            document.getElementById("cua-pw-hint").style.display = isSignUpMode ? "block" : "none";
            document.getElementById("cua-confirm-wrap").style.display = isSignUpMode ? "grid" : "none";
            document.getElementById("cua-password-confirm").required = isSignUpMode;
            document.getElementById("cua-tab-signin").classList.toggle("active", !isSignUpMode);
            document.getElementById("cua-tab-signup").classList.toggle("active", isSignUpMode);
            document.getElementById("cua-tab-signin").setAttribute("aria-selected", String(!isSignUpMode));
            document.getElementById("cua-tab-signup").setAttribute("aria-selected", String(isSignUpMode));
            setMsg("");
        };
        modal._setMode = updateModeUi;

        ["cua-email", "cua-password", "cua-password-confirm"].forEach((id) => {
            document.getElementById(id)?.addEventListener("input", () => setMsg(""));
        });

        document.getElementById("cua-tab-signin").addEventListener("click", () => updateModeUi(false));
        document.getElementById("cua-tab-signup").addEventListener("click", () => updateModeUi(true));

        document.getElementById("cua-pw-toggle").addEventListener("click", () => {
            const pw = document.getElementById("cua-password");
            const cfw = document.getElementById("cua-password-confirm");
            const btn = document.getElementById("cua-pw-toggle");
            const show = pw.type === "password";
            pw.type = show ? "text" : "password";
            if (cfw) cfw.type = show ? "text" : "password";
            btn.textContent = show ? "Hide" : "Show";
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
            const confirmPassword = document.getElementById("cua-password-confirm").value;
            const btn = document.getElementById("cua-submit");
            const defaultLabel = isSignUpMode ? "Create account" : "Sign in";

            if (!email || !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) {
                setMsg("Please enter a valid email address.", "err");
                return;
            }
            if (!password || password.length < 8) {
                setMsg("Password must be at least 8 characters.", "err");
                return;
            }

            if (isSignUpMode) {
                if (!/[A-Za-z]/.test(password) || !/\d/.test(password)) {
                    setMsg("Password must include at least one letter and one number.", "err");
                    return;
                }
                if (password !== confirmPassword) {
                    setMsg("Passwords do not match.", "err");
                    return;
                }
            }

            setMsg(isSignUpMode ? "Creating your account..." : "Signing you in...");
            btn.disabled = true;
            btn.textContent = isSignUpMode ? "Creating account..." : "Signing in...";
            let succeeded = false;
            const controller = new AbortController();
            const timer = setTimeout(() => controller.abort(), 25000);
            try {
                const endpoint = isSignUpMode ? "/api/auth/signup" : "/api/auth/login";
                const res = await fetch(`${MODAL_BASE_URL}${endpoint}`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ email, password }),
                    signal: controller.signal,
                });
                const data = await res.json().catch(() => ({}));
                if (!res.ok) throw new Error(data.detail || data.message || "Authentication failed.");
                if (data.access_token) {
                    succeeded = true;
                    setSession(data);
                    btn.textContent = isSignUpMode ? "Account created!" : "Signed in!";
                    setMsg(isSignUpMode ? "Account created! You're now signed in." : "Signed in across all Clipz tools.", "ok");
                    setTimeout(() => {
                        btn.disabled = false;
                        btn.textContent = defaultLabel;
                        closeModal();
                    }, 700);
                } else {
                    succeeded = true;
                    btn.textContent = "Account created";
                    setMsg(data.message || "Account created. Switch to Sign in to continue.", "ok");
                    setTimeout(() => { btn.disabled = false; btn.textContent = defaultLabel; }, 1200);
                }
            } catch (err) {
                const msgText = err && err.name === "AbortError"
                    ? "Request timed out. Check your connection and try again."
                    : (err.message || "Could not authenticate. Please try again.");
                setMsg(msgText, "err");
            } finally {
                clearTimeout(timer);
                if (!succeeded) {
                    btn.disabled = false;
                    btn.textContent = defaultLabel;
                }
            }
        });
    }

    function openModal(mode) {
        ensureModal();
        const modal = document.getElementById("clipz-unified-auth-modal");
        if (modal && typeof modal._setMode === "function") {
            modal._setMode(mode === "signup");
        }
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
        openAuthModal: openModal,
        closeModal,
        onChange,
    };

    window.addEventListener("storage", (e) => {
        if (e.key === SESSION_KEY) notify();
    });

    async function verifyStoredSession() {
        const s = getSession();
        if (!s?.access_token) return;
        try {
            const res = await fetch(`${MODAL_BASE_URL}/api/auth/session`, {
                headers: { Authorization: `Bearer ${s.access_token}` },
            });
            if (res.status === 401) {
                if (s.refresh_token) {
                    const refRes = await fetch(`${MODAL_BASE_URL}/api/auth/refresh`, {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({ refresh_token: s.refresh_token }),
                    });
                    const refData = await refRes.json().catch(() => ({}));
                    if (refRes.ok && refData.access_token) {
                        setSession(refData);
                        return;
                    }
                    if (refRes.status === 401 || refRes.status === 400) {
                        setSession(null);
                    }
                } else {
                    setSession(null);
                }
            }
        } catch {}
    }

    document.addEventListener("DOMContentLoaded", async () => {
        ensureModal();
        await captureOAuthRedirect();
        notify();
        verifyStoredSession();
    });
})();
