// Clipz Studio Frontend Logic
const MODAL_BASE_URL = "https://ibeekay1993--clipz-stream-fastapi-app.modal.run";

let selectedFile = null;
let selectedFilePreviewUrl = null;
let currentWizardStep = 1;
let currentSession = null;
let burnCaptionsEnabled = true;
let selectedCaptionStyle = 'neon';
let selectedBrandLogoId = '';
let selectedBrandAccent = '';
let selectedBrollId = '';
let isProcessingJob = false;
let retryLastAction = null;
let highestJobProgress = 0;

const LAST_RESULTS_KEY = "clipz_last_results_v1";
const ACTIVE_JOB_KEY = "clipz_active_job_v1";
const DOWNLOADED_CLIPS_KEY = "clipz_downloaded_clips_v1";
const BRAND_KIT_KEY = "clipz_brand_kit_v1";
const LAST_RESULTS_TTL_MS = 24 * 60 * 60 * 1000;
const DOWNLOADED_CLIPS_TTL_MS = 48 * 60 * 60 * 1000;

function readStudioOptions() {
    const trimMode = document.getElementById('trim-mode')?.value || 'natural';
    const subtitleLanguage = document.getElementById('subtitle-lang')?.value || 'auto';
    const accentOn = Boolean(document.getElementById('brand-accent-enabled')?.checked);
    const accentHex = document.getElementById('brand-accent-input')?.value || '#5EC285';
    const brandAccent = accentOn ? accentHex : '';
    const motionEffect = document.getElementById('motion-effect')?.value || 'kinetics';
    const brollMode = document.getElementById('broll-mode')?.value || 'off';
    const brollTopic = (document.getElementById('broll-topic-input')?.value || '').trim();
    selectedBrandAccent = brandAccent;
    return {
        trimMode,
        subtitleLanguage,
        brandLogoId: selectedBrandLogoId || '',
        brandAccent,
        motionEffect,
        brollMode,
        brollTopic,
        brollId: selectedBrollId || '',
    };
}

function initStudioMotionAndBroll() {
    const modeSel = document.getElementById('broll-mode');
    const customRow = document.getElementById('broll-custom-row');
    const uploadBtn = document.getElementById('broll-upload-btn');
    const clearBtn = document.getElementById('broll-clear-btn');
    const fileInput = document.getElementById('broll-file-input');
    const statusEl = document.getElementById('broll-upload-status');
    const topicInput = document.getElementById('broll-topic-input');

    const syncRowVisibility = () => {
        if (!modeSel || !customRow) return;
        const mode = modeSel.value || 'off';
        customRow.style.display = mode === 'off' ? 'none' : 'block';
        if (statusEl && !selectedBrollId) {
            statusEl.style.color = 'var(--text-muted, #9aa4b2)';
            statusEl.textContent = mode === 'custom'
                ? 'Type a topic or upload your own clip/photo'
                : 'Auto-matches each clip topic (optional upload)';
        }
    };

    if (modeSel) {
        modeSel.addEventListener('change', syncRowVisibility);
        syncRowVisibility();
    }

    if (clearBtn) {
        clearBtn.addEventListener('click', () => {
            selectedBrollId = '';
            if (fileInput) fileInput.value = '';
            clearBtn.style.display = 'none';
            if (uploadBtn) uploadBtn.textContent = 'Upload MP4/JPG';
            syncRowVisibility();
        });
    }

    if (uploadBtn && fileInput) {
        uploadBtn.addEventListener('click', () => fileInput.click());
        fileInput.addEventListener('change', async () => {
            const file = fileInput.files && fileInput.files[0];
            if (!file) return;
            const isVideo = /\.(mp4|mov|webm|m4v)$/i.test(file.name) || (file.type || '').startsWith('video/');
            const maxBytes = isVideo ? 40 * 1024 * 1024 : 8 * 1024 * 1024;
            if (file.size > maxBytes) {
                if (statusEl) {
                    statusEl.style.color = '#f87171';
                    statusEl.textContent = isVideo ? 'Video B-Roll must be under 40 MB' : 'Image B-Roll must be under 8 MB';
                }
                fileInput.value = '';
                return;
            }
            const prevBtnText = uploadBtn.textContent;
            uploadBtn.disabled = true;
            uploadBtn.textContent = 'Uploading...';
            if (statusEl) {
                statusEl.style.color = 'var(--text-muted, #9aa4b2)';
                statusEl.textContent = 'Uploading cutaway media...';
            }
            try {
                const fd = new FormData();
                fd.append('file', file);
                const resp = await fetch(`${MODAL_BASE_URL}/api/broll/upload`, {
                    method: 'POST',
                    headers: getAuthHeaders(),
                    body: fd,
                });
                const rawText = await resp.text();
                let data = {};
                try { data = JSON.parse(rawText); } catch (_e) {}
                if (!resp.ok || !data.broll_id) {
                    throw new Error(data.detail || rawText || 'Upload failed');
                }
                selectedBrollId = data.broll_id;
                uploadBtn.textContent = 'Replace media';
                if (clearBtn) clearBtn.style.display = 'inline-flex';
                if (modeSel && modeSel.value === 'off') {
                    modeSel.value = 'custom';
                    syncRowVisibility();
                }
                if (statusEl) {
                    statusEl.style.color = '#5EC285';
                    const shortName = file.name.length > 26 ? `${file.name.slice(0, 23)}...` : file.name;
                    statusEl.textContent = `Attached: ${shortName} (${data.kind || 'media'})`;
                }
            } catch (err) {
                uploadBtn.textContent = prevBtnText;
                if (statusEl) {
                    statusEl.style.color = '#f87171';
                    statusEl.textContent = err?.message || 'Could not upload B-Roll media';
                }
            } finally {
                uploadBtn.disabled = false;
                fileInput.value = '';
            }
        });
    }

    if (topicInput && modeSel) {
        topicInput.addEventListener('input', () => {
            if (topicInput.value.trim() && modeSel.value === 'off') {
                modeSel.value = 'custom';
                syncRowVisibility();
            }
        });
    }
}

function saveBrandKitState(logoId, previewUrl, accentEnabled, accentHex) {
    try {
        localStorage.setItem(BRAND_KIT_KEY, JSON.stringify({ logoId, previewUrl, accentEnabled, accentHex }));
    } catch (_e) {}
}

function applyBrandKitUi() {
    try {
        const saved = JSON.parse(localStorage.getItem(BRAND_KIT_KEY) || "null");
        if (!saved) return;
        selectedBrandLogoId = saved.logoId || '';
        const prev = document.getElementById('brand-logo-preview');
        const clr = document.getElementById('brand-logo-clear');
        const btnTxt = document.getElementById('brand-logo-btn-text');
        if (selectedBrandLogoId && saved.previewUrl && prev) {
            prev.src = saved.previewUrl;
            prev.style.display = 'inline-block';
            if (clr) clr.style.display = 'inline-flex';
            if (btnTxt) btnTxt.textContent = 'Change Logo';
        }
        const chk = document.getElementById('brand-accent-enabled');
        const col = document.getElementById('brand-accent-input');
        if (col && saved.accentHex) col.value = saved.accentHex;
        if (chk) chk.checked = Boolean(saved.accentEnabled);
        selectedBrandAccent = saved.accentEnabled ? (saved.accentHex || '') : '';
    } catch (_e) {}
}

function clearBrandLogo() {
    selectedBrandLogoId = '';
    const prev = document.getElementById('brand-logo-preview');
    const clr = document.getElementById('brand-logo-clear');
    const btnTxt = document.getElementById('brand-logo-btn-text');
    const inp = document.getElementById('brand-logo-input');
    if (prev) { prev.src = ''; prev.style.display = 'none'; }
    if (clr) clr.style.display = 'none';
    if (btnTxt) btnTxt.textContent = 'Upload Logo PNG';
    if (inp) inp.value = '';
    saveBrandKitState('', '', Boolean(document.getElementById('brand-accent-enabled')?.checked), document.getElementById('brand-accent-input')?.value || '#5EC285');
}

function initBrandKitListeners() {
    applyBrandKitUi();
    const logoInp = document.getElementById('brand-logo-input');
    const chk = document.getElementById('brand-accent-enabled');
    const col = document.getElementById('brand-accent-input');
    if (logoInp) {
        logoInp.addEventListener('change', async (e) => {
            const f = e.target.files?.[0];
            if (!f) return;
            const btnTxt = document.getElementById('brand-logo-btn-text');
            if (btnTxt) btnTxt.textContent = 'Uploading...';
            try {
                const fd = new FormData();
                fd.append('file', f);
                const resp = await fetch(`${MODAL_BASE_URL}/api/brand-kit/logo`, { method: 'POST', body: fd });
                const data = await resp.json().catch(() => ({}));
                if (!resp.ok || !data.logo_id) throw new Error(data.detail || 'Logo upload failed');
                selectedBrandLogoId = data.logo_id;
                const prev = document.getElementById('brand-logo-preview');
                const clr = document.getElementById('brand-logo-clear');
                if (prev) { prev.src = data.preview_url; prev.style.display = 'inline-block'; }
                if (clr) clr.style.display = 'inline-flex';
                if (btnTxt) btnTxt.textContent = 'Change Logo';
                saveBrandKitState(selectedBrandLogoId, data.preview_url, Boolean(chk?.checked), col?.value || '#5EC285');
            } catch (err) {
                if (btnTxt) btnTxt.textContent = 'Upload Logo PNG';
                showError(err.message || 'Could not upload brand logo.');
            }
        });
    }
    const syncColor = () => {
        saveBrandKitState(selectedBrandLogoId, document.getElementById('brand-logo-preview')?.src || '', Boolean(chk?.checked), col?.value || '#5EC285');
    };
    if (chk) chk.addEventListener('change', syncColor);
    if (col) col.addEventListener('input', () => { if (chk) chk.checked = true; syncColor(); });
}

function canonicalClipKey(clipUrl) {
    if (!clipUrl) return '';
    try {
        const u = new URL(clipUrl, window.location.origin);
        u.hash = '';
        return u.toString();
    } catch (_e) {
        return String(clipUrl).split('#')[0];
    }
}

function loadDownloadedClipsMap() {
    try {
        const raw = JSON.parse(localStorage.getItem(DOWNLOADED_CLIPS_KEY) || "{}");
        if (!raw || typeof raw !== 'object') return {};
        const now = Date.now();
        const cleaned = {};
        let changed = false;
        Object.entries(raw).forEach(([k, v]) => {
            if (v && (now - (v.downloadedAt || 0)) <= DOWNLOADED_CLIPS_TTL_MS) {
                cleaned[k] = v;
            } else {
                changed = true;
            }
        });
        if (changed) localStorage.setItem(DOWNLOADED_CLIPS_KEY, JSON.stringify(cleaned));
        return cleaned;
    } catch (_e) {
        return {};
    }
}

function getDownloadedClipEntry(clipUrl) {
    const key = canonicalClipKey(clipUrl);
    if (!key) return null;
    const map = loadDownloadedClipsMap();
    return map[key] || null;
}

function isClipDownloaded(clipUrl) {
    return Boolean(getDownloadedClipEntry(clipUrl));
}

function markClipDownloaded(clipUrl, filename, localUri = '') {
    const key = canonicalClipKey(clipUrl);
    if (!key) return;
    try {
        const map = loadDownloadedClipsMap();
        const prev = map[key] || {};
        map[key] = {
            downloadedAt: Date.now(),
            filename: filename || prev.filename || 'clip.mp4',
            localUri: localUri || prev.localUri || '',
        };
        localStorage.setItem(DOWNLOADED_CLIPS_KEY, JSON.stringify(map));
    } catch (_e) {}
}

function saveActiveJob(jobId) {
    try {
        if (!jobId) return;
        localStorage.setItem(ACTIVE_JOB_KEY, JSON.stringify({ jobId, savedAt: Date.now() }));
    } catch (_e) {}
}

function loadActiveJob() {
    try {
        const raw = JSON.parse(localStorage.getItem(ACTIVE_JOB_KEY) || "null");
        if (!raw || !raw.jobId) return null;
        if (Date.now() - (raw.savedAt || 0) > 2 * 60 * 60 * 1000) {
            localStorage.removeItem(ACTIVE_JOB_KEY);
            return null;
        }
        return raw.jobId;
    } catch (_e) {
        return null;
    }
}

function clearActiveJob() {
    try { localStorage.removeItem(ACTIVE_JOB_KEY); } catch (_e) {}
}

function saveLastResults(resultData) {
    try {
        if (!resultData || !Array.isArray(resultData.clips) || resultData.clips.length === 0) return;
        localStorage.setItem(LAST_RESULTS_KEY, JSON.stringify({
            savedAt: Date.now(),
            burnCaptionsEnabled,
            selectedCaptionStyle,
            data: resultData
        }));
    } catch (_e) {}
}

function loadLastResults() {
    try {
        const raw = JSON.parse(localStorage.getItem(LAST_RESULTS_KEY) || "null");
        if (!raw || !raw.data || !Array.isArray(raw.data.clips) || raw.data.clips.length === 0) return null;
        if (Date.now() - (raw.savedAt || 0) > LAST_RESULTS_TTL_MS) {
            localStorage.removeItem(LAST_RESULTS_KEY);
            return null;
        }
        return raw;
    } catch (_e) {
        return null;
    }
}

function clearLastResults() {
    try { localStorage.removeItem(LAST_RESULTS_KEY); } catch (_e) {}
}

document.addEventListener('DOMContentLoaded', () => {
    initializeAuth();
    loadBackendCapabilities();
    initBrandKitListeners();
    initStudioMotionAndBroll();
    const params = new URLSearchParams(window.location.search);
    const incomingUrl = (params.get('url') || '').trim();
    if (incomingUrl) {
        window.__clipzStudioActiveUrl = incomingUrl;
        switchTab('youtube');
        const ytInput = document.getElementById('yt-url-input');
        if (ytInput) {
            ytInput.value = incomingUrl;
            try { onUrlInputChange(incomingUrl); } catch (_e) {}
        }
    } else {
        switchTab('file');
        const activeJobId = loadActiveJob();
        if (activeJobId) {
            goToWizardStep(3);
            showProgress("Resuming active job...", Math.max(10, highestJobProgress));
            pollJobStatus(activeJobId);
        } else {
            const saved = loadLastResults();
            if (saved && saved.data) {
                if (typeof saved.burnCaptionsEnabled === 'boolean') burnCaptionsEnabled = saved.burnCaptionsEnabled;
                if (saved.selectedCaptionStyle) selectedCaptionStyle = saved.selectedCaptionStyle;
                goToWizardStep(3);
                renderResults(saved.data);
            } else {
                autoDetectClipboardForStudio();
            }
        }
    }
    window.addEventListener('focus', autoDetectClipboardForStudio);
    window.addEventListener('clipz:app-focus', () => {
        autoDetectClipboardForStudio();
        const pendingId = loadActiveJob();
        if (pendingId) {
            goToWizardStep(3);
            pollJobStatus(pendingId);
        }
    });
    document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'visible') {
            autoDetectClipboardForStudio();
            const pendingId = loadActiveJob();
            if (pendingId) {
                goToWizardStep(3);
                pollJobStatus(pendingId);
            }
        }
    });
    startCountdown();

    const btnNext = document.getElementById('btn-goto-step2');
    if (btnNext) {
        btnNext.addEventListener('click', (e) => {
            e.preventDefault();
            e.stopPropagation();
            goToWizardStep(2);
        });
    }
});

function autoDetectClipboardForStudio() {
    if (window.ClipzClipboard && typeof window.ClipzClipboard.refreshBanner === 'function') {
        window.ClipzClipboard.refreshBanner();
    }
    if (!window.ClipzClipboard || typeof window.ClipzClipboard.peekClipboard !== 'function') return;
    if (selectedFile) return;
    const step1 = document.getElementById('wizard-step-1');
    if (step1 && !step1.classList.contains('active')) return;
    const ytInput = document.getElementById('yt-url-input');
    if (!ytInput || ytInput.value.trim()) return;
    window.ClipzClipboard.peekClipboard({ respectDismissed: true }).then((found) => {
        if (!found || !found.url) return;
        if (ytInput.value.trim() || (step1 && !step1.classList.contains('active')) || selectedFile) return;
        try {
            if (sessionStorage.getItem('clipz_studio_autofill_url_v1') === found.url) return;
            sessionStorage.setItem('clipz_studio_autofill_url_v1', found.url);
        } catch (_e) {}
        window.__clipzStudioActiveUrl = found.url;
        switchTab('youtube');
        ytInput.value = found.url;
        try { onUrlInputChange(found.url); } catch (_e) {}
        if (typeof window.ClipzClipboard.refreshBanner === 'function') {
            window.ClipzClipboard.refreshBanner();
        }
    });
}

// Countdown
function startCountdown() {
    let timeLeft = 23 * 3600 + 57 * 60;
    const hEl = document.getElementById('cd-h');
    const mEl = document.getElementById('cd-m');
    const sEl = document.getElementById('cd-s');
    if (!hEl || !mEl || !sEl) return;

    setInterval(() => {
        if (timeLeft <= 0) return;
        timeLeft--;
        const h = Math.floor(timeLeft / 3600);
        const m = Math.floor((timeLeft % 3600) / 60);
        const s = timeLeft % 60;
        hEl.innerText = h < 10 ? '0' + h : h;
        mEl.innerText = m < 10 ? '0' + m : m;
        sEl.innerText = s < 10 ? '0' + s : s;
    }, 1000);
}

// Auth (delegated to unified ClipzAuth manager so login state stays synced everywhere)
async function initializeAuth() {
    await captureOAuthRedirectSession();
    try {
        currentSession = window.ClipzAuth
            ? window.ClipzAuth.getSession()
            : JSON.parse(localStorage.getItem('clipz_session') || 'null');
    } catch (_err) {
        currentSession = null;
    }
    updateAuthUi(currentSession);
    if (window.ClipzAuth && typeof window.ClipzAuth.onChange === 'function') {
        window.ClipzAuth.onChange((nextSession) => {
            currentSession = nextSession || null;
            updateAuthUi(currentSession);
        });
    }
}

async function captureOAuthRedirectSession() {
    const hash = new URLSearchParams(window.location.hash.replace(/^#/, ''));
    const accessToken = hash.get('access_token');
    if (!accessToken) return;
    try {
        const response = await fetch(`${MODAL_BASE_URL}/api/auth/session`, {
            headers: { Authorization: `Bearer ${accessToken}` }
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.detail || 'Could not finish sign in.');
        if (window.ClipzAuth && typeof window.ClipzAuth.setSession === 'function') {
            window.ClipzAuth.setSession(data);
        } else {
            localStorage.setItem('clipz_session', JSON.stringify(data));
        }
        history.replaceState(null, '', window.location.pathname + window.location.search);
    } catch (err) {
        console.warn('OAuth session capture failed:', err);
    }
}

function updateAuthUi(session) {
    const banner = document.getElementById('top-countdown-banner');
    const bannerText = document.querySelector('.countdown-text');
    const bannerButton = banner ? banner.querySelector('button') : null;
    if (session) {
        if (banner) {
            banner.style.background = 'rgba(16, 185, 129, 0.08)';
            banner.style.borderBottom = '1px solid rgba(16, 185, 129, 0.2)';
        }
        if (bannerText) bannerText.innerText = `Signed in as ${session.email}. Clips saved to your account.`;
        if (bannerButton) {
            bannerButton.innerText = 'Sign out';
            bannerButton.onclick = signOut;
            bannerButton.style.background = 'var(--bg-elevated)';
            bannerButton.style.color = 'var(--text-primary)';
            bannerButton.style.border = '1px solid var(--border-default)';
        }
    } else {
        if (banner) {
            banner.style.background = 'var(--bg-surface)';
            banner.style.borderBottom = '1px solid var(--border-subtle)';
        }
        if (bannerText) bannerText.innerText = 'Guest projects expire after 24 hours. Sign up to save clips to your account.';
        if (bannerButton) {
            bannerButton.innerText = 'Sign up';
            bannerButton.onclick = () => openAuthModal('signup');
            bannerButton.style.background = 'var(--accent)';
            bannerButton.style.color = 'var(--bg-base)';
            bannerButton.style.border = 'none';
        }
    }
}

function openAuthModal(mode = 'signin') {
    if (window.ClipzAuth && typeof window.ClipzAuth.openModal === 'function') {
        window.ClipzAuth.openModal(mode === 'signup' ? 'signup' : 'signin');
    }
}

function closeAuthModal(_e) {
    closeAuthModalForce();
}

function closeAuthModalForce() {
    if (window.ClipzAuth && typeof window.ClipzAuth.closeModal === 'function') {
        window.ClipzAuth.closeModal();
    }
}

async function signOut() {
    currentSession = null;
    if (window.ClipzAuth && typeof window.ClipzAuth.signOut === 'function') {
        window.ClipzAuth.signOut();
    } else {
        localStorage.removeItem('clipz_session');
    }
    updateAuthUi(null);
}

function getAuthHeaders() {
    if (window.ClipzAuth && typeof window.ClipzAuth.getAuthHeaders === 'function') {
        return window.ClipzAuth.getAuthHeaders();
    }
    return currentSession?.access_token ? { Authorization: `Bearer ${currentSession.access_token}` } : {};
}

function getCurrentUserId() {
    const s = (window.ClipzAuth && typeof window.ClipzAuth.getSession === 'function')
        ? window.ClipzAuth.getSession()
        : currentSession;
    return s?.user_id || null;
}

// Backend capabilities
let clipzYoutubeServerEnabled = false;

async function loadBackendCapabilities() {
    try {
        const response = await fetch(`${MODAL_BASE_URL}/api/capabilities`, { cache: "no-store" });
        if (!response.ok) return;
        const capabilities = await response.json();
        clipzYoutubeServerEnabled = Boolean(capabilities.youtube_server_enabled);
        const ytButton = document.getElementById('tab-youtube-btn');
        if (capabilities.youtube_link_import_enabled === false) {
            if (ytButton) ytButton.classList.add('limited');
            switchTab('file');
        } else {
            if (ytButton) ytButton.classList.remove('limited');
        }
        const currentYtInput = document.getElementById('yt-url-input')?.value?.trim() || '';
        updateStudioYouTubeNotice(currentYtInput);
    } catch (err) {
        console.warn('Capability check failed:', err);
    }
}

function updateStudioYouTubeNotice(rawUrl) {
    const note = document.getElementById('youtube-capability-note');
    if (!note) return;
    const hasNative = Boolean(window.ClipzAppBridge && window.ClipzAppBridge.isAvailable());
    const ytId = extractYoutubeId(rawUrl);
    if (!hasNative && Boolean(ytId) && !clipzYoutubeServerEnabled) {
        note.style.display = 'flex';
    } else {
        note.style.display = 'none';
    }
}

function getActiveImportTab() {
    const activeTab = document.querySelector('.tab-btn.active');
    return activeTab ? activeTab.id : 'tab-file-btn';
}

// Wizard navigation
function goToWizardStep(stepNum) {
    if (stepNum === 2) {
        const activeTab = getActiveImportTab();
        const card = document.getElementById('video-ingest-card');
        if (activeTab === 'tab-file-btn') {
            if (!selectedFile) {
                showError("Please upload a video file first.");
                return;
            }
            document.getElementById('video-preview-title').innerText = selectedFile.name;
            document.getElementById('video-preview-author').innerText = `File Upload • ${(selectedFile.size / (1024 * 1024)).toFixed(1)}MB`;
            const previewVideo = document.getElementById('video-preview-file');
            const previewImage = document.getElementById('video-preview-thumb');
            if (previewImage) previewImage.style.display = 'none';
            if (previewVideo && selectedFilePreviewUrl) {
                previewVideo.src = selectedFilePreviewUrl;
                previewVideo.style.display = 'block';
                previewVideo.load();
            }
            if (card) card.style.display = 'flex';
        } else {
            const urlInput = document.getElementById('yt-url-input');
            const url = urlInput ? urlInput.value.trim() : '';
            if (!url) {
                showError("Please paste a video link first, or switch to Upload Video File.");
                return;
            }
            const parsedUrl = parseSupportedVideoUrl(url);
            if (!parsedUrl) {
                showError("Please enter a valid http:// or https:// video link, or upload the video file directly.");
                return;
            }
            const ytId = extractYoutubeId(url);
            const previewVideo = document.getElementById('video-preview-file');
            const previewImage = document.getElementById('video-preview-thumb');
            if (previewVideo) { previewVideo.pause(); previewVideo.removeAttribute('src'); previewVideo.style.display = 'none'; }
            if (ytId) {
                if (previewImage) { previewImage.src = 'https://img.youtube.com/vi/' + ytId + '/hqdefault.jpg'; previewImage.style.display = 'block'; }
                document.getElementById('video-preview-title').innerText = "YouTube Video Stream";
                document.getElementById('video-preview-author').innerText = "Waiting for import";
                if (card) card.style.display = 'flex';
                try { onUrlInputChange(url); } catch (e) {}
            } else {
                const platform = detectPlatformName(parsedUrl.hostname);
                if (previewImage) { previewImage.removeAttribute('src'); previewImage.style.display = 'none'; }
                document.getElementById('video-preview-title').innerText = `${platform} Video`;
                document.getElementById('video-preview-author').innerText = parsedUrl.hostname;
                if (card) card.style.display = 'flex';
            }
            const liveGroup = document.getElementById('live-window-group');
            if (liveGroup) {
                const isStreamHost = /(?:twitch\.tv|kick\.com)/i.test(parsedUrl.hostname);
                liveGroup.style.display = isStreamHost ? 'flex' : 'none';
            }
        }
    }

    currentWizardStep = stepNum;

    document.querySelectorAll('.wizard-step').forEach((el, idx) => {
        el.classList.remove('active', 'completed');
        if (idx + 1 < stepNum) el.classList.add('completed');
        else if (idx + 1 === stepNum) el.classList.add('active');
    });

    document.querySelectorAll('.wizard-panel').forEach((panel, idx) => {
        if (idx + 1 === stepNum) {
            panel.classList.add('active');
            panel.style.display = 'block';
        } else {
            panel.classList.remove('active');
            panel.style.display = 'none';
        }
    });

    const header = document.querySelector('.hero-header');
    if (header && stepNum > 1) {
        header.style.display = 'none';
    } else if (header) {
        header.style.display = 'block';
    }

    if (stepNum === 3) {
        window.scrollTo({ top: 0, behavior: 'smooth' });
    } else {
        const clipper = document.getElementById('clipper');
        if (clipper) {
            const rect = clipper.getBoundingClientRect();
            if (rect.top < 0 || rect.top > 180) {
                window.scrollTo({ top: 0, behavior: 'smooth' });
            }
        }
    }
}

function submitWizardJob() {
    if (submitWizardJob._inFlight || isProcessingJob) return;
    const activeTab = getActiveImportTab();

    if (activeTab === 'tab-file-btn') {
        if (!selectedFile) {
            showError("Please upload a video file first.");
            goToWizardStep(1);
            return;
        }
        submitWizardJob._inFlight = true;
        goToWizardStep(3);
        handleFileUploadSubmit().finally(() => { submitWizardJob._inFlight = false; });
        return;
    }

    const urlInput = document.getElementById('yt-url-input');
    const url = urlInput ? urlInput.value.trim() : '';
    if (!url) {
        showError("Please paste a YouTube URL first, or use Upload Video File.");
        goToWizardStep(1);
        return;
    }
    submitWizardJob._inFlight = true;
    goToWizardStep(3);
    handleYoutubeSubmit({ preventDefault: () => {} }).finally(() => { submitWizardJob._inFlight = false; });
}

// Tab switching
function switchTab(tabName) {
    document.querySelectorAll('.tab-btn').forEach(btn => btn.classList.remove('active'));
    document.querySelectorAll('.tab-panel').forEach(panel => panel.classList.remove('active'));
    if (tabName === 'youtube') {
        document.getElementById('tab-youtube-btn').classList.add('active');
        document.getElementById('panel-youtube').classList.add('active');
    } else {
        document.getElementById('tab-file-btn').classList.add('active');
        document.getElementById('panel-file').classList.add('active');
    }
}

function switchMobileTab(tabName) {
    document.querySelectorAll('.mobile-nav-item').forEach(btn => btn.classList.remove('active'));
    if (tabName === 'import') {
        const item = document.getElementById('mobile-nav-import');
        if (item) item.classList.add('active');
        document.getElementById('clipper').scrollIntoView({ behavior: 'smooth' });
    } else if (tabName === 'clips') {
        const item = document.getElementById('mobile-nav-clips');
        if (item) item.classList.add('active');
        const res = document.getElementById('results-section');
        if (res) res.scrollIntoView({ behavior: 'smooth' });
    }
}

function parseSupportedVideoUrl(rawUrl) {
    if (!rawUrl) return null;
    try {
        const parsed = new URL(rawUrl.trim());
        if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return null;
        if (!parsed.hostname || !parsed.hostname.includes('.')) return null;
        return parsed;
    } catch (_err) {
        return null;
    }
}

function detectPlatformName(hostname) {
    const h = String(hostname || '').toLowerCase();
    if (h.includes('youtube.com') || h.includes('youtu.be')) return 'YouTube';
    if (h.includes('tiktok.com')) return 'TikTok';
    if (h.includes('instagram.com')) return 'Instagram';
    if (h.includes('facebook.com') || h.includes('fb.watch')) return 'Facebook';
    if (h.includes('twitter.com') || h.includes('x.com')) return 'X (Twitter)';
    if (h.includes('twitch.tv')) return 'Twitch';
    if (h.includes('kick.com')) return 'Kick';
    if (h.includes('pinterest.com') || h.includes('pin.it')) return 'Pinterest';
    if (h.includes('vimeo.com')) return 'Vimeo';
    return 'Web';
}

function extractYoutubeId(url) {
    if (!url) return null;
    try {
        const parsed = new URL(url.trim());
        const host = parsed.hostname.toLowerCase().replace(/\.$/, '');
        const allowed = ['youtube.com', 'www.youtube.com', 'm.youtube.com', 'music.youtube.com', 'youtu.be', 'www.youtu.be', 'youtube-nocookie.com', 'www.youtube-nocookie.com'];
        if (!allowed.includes(host)) return null;
        const queryId = parsed.searchParams.get('v');
        if (queryId && /^[A-Za-z0-9_-]{11}$/.test(queryId)) return queryId;
        const parts = parsed.pathname.split('/').filter(Boolean);
        const id = (host === 'youtu.be' || host === 'www.youtu.be') ? parts[0] : (['live', 'shorts', 'embed', 'v'].includes((parts[0] || '').toLowerCase()) ? parts[1] : null);
        return id && /^[A-Za-z0-9_-]{11}$/.test(id) ? id : null;
    } catch (_error) {
        return null;
    }
}

async function onUrlInputChange(event) {
    const url = typeof event === 'string' ? event : (event && event.target ? event.target.value.trim() : '');
    updateStudioYouTubeNotice(url);
    if (!url) {
        const card = document.getElementById('video-ingest-card');
        if (card) card.style.display = 'none';
        return;
    }
    const ytId = extractYoutubeId(url);
    const card = document.getElementById('video-ingest-card');
    if (!ytId) {
        if (card) card.style.display = 'none';
        return;
    }
    try {
        const thumbUrl = `https://img.youtube.com/vi/${ytId}/hqdefault.jpg`;
        document.getElementById('video-preview-thumb').src = thumbUrl;
        const oembedUrl = `https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v=${ytId}&format=json`;
        const resp = await fetch(oembedUrl);
        if (resp.ok) {
            const data = await resp.json();
            document.getElementById('video-preview-title').innerText = data.title || "YouTube Video";
            document.getElementById('video-preview-author').innerText = `Channel • ${data.author_name || "Verified"}`;
        } else {
            document.getElementById('video-preview-title').innerText = "YouTube Video Ready";
            document.getElementById('video-preview-author').innerText = "Verified Media Stream";
        }
        if (card) card.style.display = 'flex';
    } catch (err) {
        if (card) card.style.display = 'flex';
    }
}

// File handling
function triggerFileInput() {
    document.getElementById('file-input').click();
}

function handleFileSelect(event) {
    const files = event.target.files;
    if (files && files.length > 0) setFile(files[0]);
}

function handleDragOver(event) {
    event.preventDefault();
    document.getElementById('dropzone').classList.add('dragover');
}

function handleDragLeave(event) {
    event.preventDefault();
    document.getElementById('dropzone').classList.remove('dragover');
}

function handleFileDrop(event) {
    event.preventDefault();
    document.getElementById('dropzone').classList.remove('dragover');
    const files = event.dataTransfer.files;
    if (files && files.length > 0) setFile(files[0]);
}

function setFile(file) {
    if (selectedFilePreviewUrl) URL.revokeObjectURL(selectedFilePreviewUrl);
    selectedFile = file;
    selectedFilePreviewUrl = URL.createObjectURL(file);
    document.getElementById('dropzone-title').innerText = file.name;
    document.getElementById('dropzone-subtitle').innerText = `Size: ${(file.size / (1024 * 1024)).toFixed(1)} MB — ${file.type || 'video'}`;
    document.getElementById('file-action-container').style.display = 'block';
}

function toggleCaptions(enabled) {
    burnCaptionsEnabled = enabled;
    const stylePicker = document.getElementById('caption-style-picker');
    if (stylePicker) {
        stylePicker.style.display = enabled ? 'flex' : 'none';
    }
}

function setCaptionStyle(style) {
    selectedCaptionStyle = style;
    document.querySelectorAll('.caption-style-btn').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.style === style);
    });
}

// Progress & Error
function showProgress(stepMsg, pct) {
    const rawPct = Math.max(0, Math.min(100, Number(pct) || 0));
    const clampedPct = Math.max(highestJobProgress, rawPct);
    highestJobProgress = clampedPct;
    setProcessingState(true);
    document.getElementById('progress-card').style.display = 'block';
    document.getElementById('error-card').style.display = 'none';
    document.getElementById('results-section').style.display = 'none';
    document.getElementById('progress-step').innerText = progressHeadlineFor(stepMsg, clampedPct);
    const sub = document.getElementById('progress-sub');
    if (sub) sub.innerText = progressSubtitleFor(stepMsg, clampedPct);
    document.getElementById('progress-pct').innerText = `${clampedPct}%`;
    document.getElementById('progress-bar-fill').style.width = `${clampedPct}%`;

    const steps = document.querySelectorAll('#progress-steps .progress-step-item');
    const thresholds = [5, 25, 45, 70, 92];
    steps.forEach((item, idx) => {
        const threshold = thresholds[idx];
        item.classList.remove('completed', 'active');
        if (clampedPct >= threshold) {
            item.classList.add('completed');
            const icon = item.querySelector('.progress-step-icon i');
            if (icon) {
                icon.className = 'fa-solid fa-circle-check';
            }
        } else if (clampedPct >= Math.max(0, threshold - 15)) {
            item.classList.add('active');
            const icon = item.querySelector('.progress-step-icon i');
            if (icon) {
                icon.className = 'fa-solid fa-circle-notch fa-spin';
            }
        } else {
            const icon = item.querySelector('.progress-step-icon i');
            if (icon) {
                icon.className = 'fa-regular fa-circle';
            }
        }
    });
}

function hideProgress() {
    document.getElementById('progress-card').style.display = 'none';
    setProcessingState(false);
}

function showError(msg, opts) {
    clearActiveJob();
    hideProgress();
    setProcessingState(false);
    const raw = String(msg || '').trim();
    const lowerRaw = raw.toLowerCase();
    const isYtWebBlock = !window.ClipzNative && (
        Boolean(opts && opts.showApk) ||
        lowerRaw.includes('youtube blocked') ||
        lowerRaw.includes('sign in to confirm') ||
        lowerRaw.includes('bot check') ||
        lowerRaw.includes('ytdlp_cookies') ||
        lowerRaw.includes('youtube links run free inside the clipz android app')
    );
    const friendly = normalizeErrorMessage(raw);
    const errorCard = document.getElementById('error-card');
    if (errorCard) {
        errorCard.classList.toggle('error-card-app', isYtWebBlock);
        errorCard.style.display = 'flex';
    }
    const titleEl = document.querySelector('#error-card .error-title');
    if (titleEl) {
        titleEl.textContent = (opts && opts.title)
            ? opts.title
            : (isYtWebBlock ? 'Kindly download the app' : 'Something went wrong');
    }
    const iconEl = document.querySelector('#error-card .error-icon i');
    if (iconEl) {
        iconEl.className = isYtWebBlock
            ? 'fa-solid fa-download'
            : 'fa-solid fa-triangle-exclamation';
    }
    document.getElementById('error-message').innerText = friendly;

    // Keep the real technical reason one tap away so catch-all errors are never a dead end
    const details = document.getElementById('error-details');
    const detailsText = document.getElementById('error-details-text');
    if (details && detailsText) {
        const showDetails = Boolean(!isYtWebBlock && raw && raw !== friendly);
        details.style.display = showDetails ? 'block' : 'none';
        details.open = false;
        detailsText.textContent = showDetails ? raw.replace(/\s+/g, ' ').slice(0, 800) : '';
    }
    if (raw) console.warn('[Clipz] error:', raw);

    const retryBtn = document.getElementById('error-retry-btn');
    if (retryBtn) retryBtn.style.display = ((opts && opts.hideRetry) || isYtWebBlock) ? 'none' : '';
    const apkBtn = document.getElementById('error-apk-btn');
    if (apkBtn) apkBtn.style.display = isYtWebBlock ? 'inline-flex' : 'none';
    window.scrollTo({ top: 0, behavior: 'smooth' });
}

function setProcessingState(active) {
    isProcessingJob = Boolean(active);
    document.querySelectorAll('[data-processing-lock="true"]').forEach((btn) => {
        btn.disabled = isProcessingJob;
    });
}

function progressHeadlineFor(stepMsg, pct) {
    const text = String(stepMsg || '').toLowerCase();
    if (text.includes('complete') || pct >= 96) return 'Your clips are ready';
    if (text.includes('render') || text.includes('transcod') || pct >= 72) return 'Rendering vertical clips...';
    if (text.includes('fetch') && text.includes('clip')) return 'Fetching selected scenes...';
    if (text.includes('upload') || text.includes('sending')) return 'Sending video to Studio...';
    if (text.includes('moment') || text.includes('viral') || text.includes('analyz')) return 'Finding best moments...';
    if (text.includes('transcrib') || text.includes('speech')) return 'Transcribing audio...';
    if (text.includes('downloading') || text.includes('audio track')) return 'Importing video on phone...';
    if (pct >= 50) return 'Creating your vertical clips...';
    if (pct >= 35) return 'Finding the best moments...';
    if (pct >= 20) return 'Transcribing your video...';
    return 'Importing your video...';
}

function progressSubtitleFor(stepMsg, pct) {
    const clean = String(stepMsg || '').trim();
    if (clean && clean.length > 6 && !/^processing\b/i.test(clean)) return clean;
    if (pct >= 72) return 'Rendering and preparing your clips for download.';
    if (pct >= 50) return 'Turning the selected moments into vertical clips.';
    if (pct >= 30) return 'Identifying the strongest moments in your video.';
    if (pct >= 18) return 'Transcribing spoken words with AI.';
    return 'Checking your video and preparing it for processing.';
}

function dismissError() {
    const card = document.getElementById('error-card');
    if (card) card.style.display = 'none';
}

async function retryFailedAction() {
    if (isProcessingJob || typeof retryLastAction !== 'function') return;
    dismissError();
    try {
        await retryLastAction();
    } catch (error) {
        showError(error && error.message ? error.message : 'We could not retry this action. Please try again.');
    }
}

function backToUpload() {
    window.__clipzStudioActiveUrl = '';
    if (window.ClipzAppBridge && typeof window.ClipzAppBridge.stopRemoteJobMonitor === 'function') {
        window.ClipzAppBridge.stopRemoteJobMonitor();
    }
    pollingToken += 1;
    highestJobProgress = 0;
    clearActiveJob();
    if (pollingTimer) {
        clearTimeout(pollingTimer);
        pollingTimer = null;
    }
    setProcessingState(false);
    const progress = document.getElementById('progress-card');
    const workspace = document.getElementById('interactive-workspace');
    const results = document.getElementById('results-section');
    if (progress) progress.style.display = 'none';
    if (workspace) workspace.style.display = 'none';
    if (results) results.style.display = 'none';
    dismissError();
    goToWizardStep(1);
}

function normalizeErrorMessage(msg) {
    const text = String(msg || "");
    const lower = text.toLowerCase();
    if (text.includes("Sign in to confirm") || lower.includes("bot check") || lower.includes("ytdlp_cookies") || lower.includes("youtube blocked this server")) {
        return "Kindly download the Clipz Android app to process YouTube links free on your phone. On the web, upload the video file directly or use TikTok, Instagram, X, Facebook, Twitch, or Kick.";
    }
    if (
        lower.includes("no clips could be rendered") ||
        lower.includes("all clips failed") ||
        lower.includes("ffmpeg") ||
        lower.includes("ffprobe") ||
        lower.includes("rapidapi") ||
        lower.includes("httpsconnectionpool") ||
        lower.includes("before transcoding") ||
        lower.includes("read timed out")
    ) {
        return "We couldn't generate clips from this video source. Please retry or choose another video. Your original video has not been changed.";
    }
    return text;
}

// YouTube Discovery Search (Monid Layer 1 + metadata)
function toggleYoutubeSearchDrawer() {
    const drawer = document.getElementById('yt-search-drawer');
    if (!drawer) return;
    const opening = drawer.style.display === 'none' || !drawer.style.display;
    drawer.style.display = opening ? 'block' : 'none';
    if (opening) {
        document.getElementById('yt-search-query')?.focus();
    }
}

async function searchYouTubeMonid() {
    const qInput = document.getElementById('yt-search-query');
    const btn = document.getElementById('yt-search-submit-btn');
    const status = document.getElementById('yt-search-status');
    const list = document.getElementById('yt-search-results');
    const q = (qInput?.value || '').trim();
    if (q.length < 2) {
        if (status) { status.style.display = 'block'; status.textContent = 'Enter at least 2 characters to search YouTube.'; }
        return;
    }
    if (btn) { btn.disabled = true; btn.textContent = 'Searching...'; }
    if (status) { status.style.display = 'block'; status.textContent = 'Searching YouTube videos...'; }
    if (list) list.innerHTML = '';
    try {
        const resp = await fetch(`${MODAL_BASE_URL}/api/youtube/search?q=${encodeURIComponent(q)}&limit=8`);
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) throw new Error(data.detail || 'Search unavailable.');
        const items = data.results || [];
        if (!items.length) {
            if (status) status.textContent = data.message || 'No matching YouTube videos found.';
            return;
        }
        if (status) status.style.display = 'none';
        items.forEach((item) => {
            const row = document.createElement('button');
            row.type = 'button';
            row.className = 'yt-search-item';
            const metaLine = [item.channel, item.duration].filter(Boolean).join(' • ');
            row.innerHTML = `
                ${item.thumbnail ? `<img class="yt-search-thumb" src="${escapeHtml(item.thumbnail)}" alt="">` : ''}
                <div class="yt-search-meta">
                    <div class="yt-search-title">${escapeHtml(item.title || 'YouTube Video')}</div>
                    <div class="yt-search-sub">${escapeHtml(metaLine || item.url)}</div>
                </div>
            `;
            row.addEventListener('click', () => {
                const urlInput = document.getElementById('yt-url-input');
                if (urlInput) {
                    urlInput.value = item.url;
                    try { onUrlInputChange(item.url); } catch (_e) {}
                }
                const drawer = document.getElementById('yt-search-drawer');
                if (drawer) drawer.style.display = 'none';
                goToWizardStep(2);
            });
            list.appendChild(row);
        });
    } catch (err) {
        if (status) { status.style.display = 'block'; status.textContent = err.message || 'YouTube search failed.'; }
    } finally {
        if (btn) { btn.disabled = false; btn.textContent = 'Search'; }
    }
}

// true = let browser attempt cloud YouTube import when a proxy/fallback is enabled on Modal.
const WEB_YOUTUBE_CLOUD_IMPORT = true;

// YouTube submit
async function handleYoutubeSubmit(event) {
    if (event && event.preventDefault) event.preventDefault();
    retryLastAction = () => handleYoutubeSubmit();
    dismissError();
    const url = document.getElementById('yt-url-input').value.trim();
    const numClips = parseInt(document.getElementById('clips-count').value) || 3;
    if (!url) return;
    window.__clipzStudioActiveUrl = url;

    const clipDuration = document.getElementById('clip-duration') ? document.getElementById('clip-duration').value : 'auto';
    const aspectRatio = document.getElementById('aspect-ratio') ? document.getElementById('aspect-ratio').value : '9:16';
    const trackingMode = document.getElementById('tracking-mode') ? document.getElementById('tracking-mode').value : 'smart';
    const liveDurationSec = parseInt(document.getElementById('live-duration-sec')?.value || '120', 10) || 120;
    const canNative = Boolean(window.ClipzAppBridge && window.ClipzAppBridge.isAvailable());
    const onDevicePreferred = canNative && (
        typeof window.ClipzAppBridge.shouldPreferOnDevice === 'function'
            ? window.ClipzAppBridge.shouldPreferOnDevice(url)
            : window.ClipzAppBridge.isYouTubeUrl(url)
    );
    const isYt = /(?:youtube\.com|youtu\.be)\//i.test(url);
    if (!onDevicePreferred && isYt && (!WEB_YOUTUBE_CLOUD_IMPORT || !clipzYoutubeServerEnabled)) {
        showError(
            "YouTube links run free inside the Clipz Android app on your phone. On the web, upload your video file or paste a TikTok, Instagram, X, Facebook, Twitch, or Kick link.",
            { title: "Kindly download the app", hideRetry: true, showApk: true }
        );
        return;
    }
    highestJobProgress = 0;
    clearActiveJob();
    showProgress("Preparing your video...", 5);
    if (window.ClipzAuth && typeof window.ClipzAuth.ensureFreshToken === 'function') {
        await window.ClipzAuth.ensureFreshToken().catch(() => null);
    }
    const runNativeClip = async () => {
        const opts = readStudioOptions();
        const authHeader = (getAuthHeaders().Authorization || '').replace(/^Bearer\s+/i, '');
        const nativeData = await window.ClipzAppBridge.clipYouTubeOnDevice(
            {
                url,
                numClips,
                clipDuration,
                captionStyle: selectedCaptionStyle,
                aspectRatio,
                trackingMode,
                burnCaptions: burnCaptionsEnabled,
                authToken: authHeader,
                liveDurationSec,
                trimMode: opts.trimMode,
                subtitleLanguage: opts.subtitleLanguage,
                brandLogoId: opts.brandLogoId,
                brandAccent: opts.brandAccent,
                motionEffect: opts.motionEffect,
                brollMode: opts.brollMode,
                brollTopic: opts.brollTopic,
                brollId: opts.brollId,
            },
            (pct, msg) => showProgress(msg || "Fetching video on phone...", pct || 15),
        );
        const nativeJobId = nativeData.job_id;
        if (!nativeJobId) throw new Error("Invalid response from processing engine.");
        pollJobStatus(nativeJobId);
    };
    try {
        if (onDevicePreferred) {
            await runNativeClip();
            return;
        }
        const opts = readStudioOptions();
        const response = await fetch(`${MODAL_BASE_URL}/api/jobs/create`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', ...getAuthHeaders() },
            body: JSON.stringify({
                url: url,
                num_clips: numClips,
                clip_duration: clipDuration,
                aspect_ratio: aspectRatio,
                tracking_mode: trackingMode,
                burn_captions: burnCaptionsEnabled,
                caption_style: selectedCaptionStyle,
                trim_mode: opts.trimMode,
                subtitle_language: opts.subtitleLanguage,
                brand_logo_id: opts.brandLogoId,
                brand_accent: opts.brandAccent,
                motion_effect: opts.motionEffect,
                broll_mode: opts.brollMode,
                broll_topic: opts.brollTopic,
                broll_id: opts.brollId,
                live_duration_sec: liveDurationSec,
                user_id: getCurrentUserId()
            })
        });
        if (!response.ok) {
            if (canNative && window.ClipzAppBridge.isSupportedOnDeviceUrl(url)) {
                await runNativeClip();
                return;
            }
            const errText = await response.text();
            throw new Error(errText || "Server processing error.");
        }
        const data = await response.json();
        const jobId = data.job_id;
        if (!jobId) throw new Error("Invalid response from processing engine.");
        pollJobStatus(jobId);
    } catch (err) {
        showError(err.message || "Unable to connect. Please try again.");
    }
}

// File upload submit
async function handleFileUploadSubmit() {
    if (!selectedFile) return;
    retryLastAction = () => handleFileUploadSubmit();
    dismissError();

    const numClips = parseInt(document.getElementById('clips-count').value) || 3;
    const clipDuration = document.getElementById('clip-duration') ? document.getElementById('clip-duration').value : 'auto';
    const aspectRatio = document.getElementById('aspect-ratio') ? document.getElementById('aspect-ratio').value : '9:16';
    const trackingMode = document.getElementById('tracking-mode') ? document.getElementById('tracking-mode').value : 'smart';
    highestJobProgress = 0;
    clearActiveJob();
    showProgress("Uploading video...", 10);

    try {
        if (window.ClipzAuth && typeof window.ClipzAuth.ensureFreshToken === 'function') {
            await window.ClipzAuth.ensureFreshToken().catch(() => null);
        }
        const opts = readStudioOptions();
        const formData = new FormData();
        formData.append("file", selectedFile);
        formData.append("num_clips", numClips);
        formData.append("clip_duration", clipDuration);
        formData.append("aspect_ratio", aspectRatio);
        formData.append("tracking_mode", trackingMode);
        formData.append("burn_captions", burnCaptionsEnabled ? "true" : "false");
        formData.append("caption_style", selectedCaptionStyle);
        formData.append("trim_mode", opts.trimMode);
        formData.append("subtitle_language", opts.subtitleLanguage);
        formData.append("brand_logo_id", opts.brandLogoId);
        formData.append("brand_accent", opts.brandAccent);
        formData.append("motion_effect", opts.motionEffect);
        formData.append("broll_mode", opts.brollMode);
        formData.append("broll_topic", opts.brollTopic);
        formData.append("broll_id", opts.brollId);
        if (getCurrentUserId()) formData.append("user_id", getCurrentUserId());

        const response = await fetch(`${MODAL_BASE_URL}/api/upload`, {
            method: 'POST',
            headers: getAuthHeaders(),
            body: formData
        });

        if (!response.ok) {
            const errText = await response.text();
            throw new Error(errText || "Upload failed.");
        }

        const resultData = await response.json();
        if (resultData.job_id) {
            pollJobStatus(resultData.job_id);
        } else {
            hideProgress();
            renderResults(resultData);
        }
    } catch (err) {
        if (err.message.includes("Failed to fetch")) {
            showError("Network error: connection dropped. Try a smaller file and run again.");
        } else {
            showError(err.message || "Video upload failed.");
        }
    }
}

// Reset
function resetApp() {
    pollingToken += 1;
    highestJobProgress = 0;
    clearActiveJob();
    if (pollingTimer) {
        clearTimeout(pollingTimer);
        pollingTimer = null;
    }
    clearLastResults();
    const resultsSection = document.getElementById('results-section');
    resultsSection.style.opacity = '0';
    resultsSection.style.transition = 'opacity 0.3s ease';
    setTimeout(() => {
        const ytInput = document.getElementById('yt-url-input');
        if (ytInput) ytInput.value = '';
        selectedFile = null;
        if (selectedFilePreviewUrl) { URL.revokeObjectURL(selectedFilePreviewUrl); selectedFilePreviewUrl = null; }
        const previewVideo = document.getElementById('video-preview-file');
        if (previewVideo) { previewVideo.pause(); previewVideo.removeAttribute('src'); previewVideo.load(); previewVideo.style.display = 'none'; }
        const previewImage = document.getElementById('video-preview-thumb');
        if (previewImage) previewImage.style.display = 'block';
        document.getElementById('dropzone-title').innerText = "Drag & drop video here";
        document.getElementById('dropzone-subtitle').innerText = "MP4, MKV, or WEBM — select your video (server capacity applies)";
        document.getElementById('file-action-container').style.display = 'none';
        document.getElementById('progress-card').style.display = 'none';
        resultsSection.style.display = 'none';
        resultsSection.style.opacity = '1';
        document.getElementById('clips-grid').innerHTML = '';
        goToWizardStep(1);
        dismissError();
    }, 300);
}

// Polling
let pollingTimer = null;
let pollingToken = 0;

function pollJobStatus(jobId) {
    if (pollingTimer) clearTimeout(pollingTimer);
    saveActiveJob(jobId);
    if (window.ClipzAppBridge && typeof window.ClipzAppBridge.monitorRemoteJob === 'function') {
        const authToken = (getAuthHeaders().Authorization || '').replace(/^Bearer\s+/i, '');
        window.ClipzAppBridge.monitorRemoteJob(jobId, authToken, 'Clipz AI Studio');
    }
    const myToken = ++pollingToken;
    let consecutive404 = 0;
    let consecutiveErrors = 0;

    const tick = async () => {
        if (myToken !== pollingToken) return;
        try {
            const response = await fetch(`${MODAL_BASE_URL}/api/jobs/status/${jobId}`, {
                headers: getAuthHeaders()
            });
            if (myToken !== pollingToken) return;

            if (response.status === 404) {
                consecutive404 += 1;
                if (consecutive404 >= 5) {
                    clearActiveJob();
                    if (window.ClipzAppBridge?.stopRemoteJobMonitor) window.ClipzAppBridge.stopRemoteJobMonitor();
                    pollingTimer = null;
                    setProcessingState(false);
                    showError("Processing interrupted: job not found on server. Please retry.");
                    return;
                }
                pollingTimer = setTimeout(tick, 1400);
                return;
            }
            if (!response.ok) {
                consecutiveErrors += 1;
                if (consecutiveErrors >= 28) {
                    clearActiveJob();
                    if (window.ClipzAppBridge?.stopRemoteJobMonitor) window.ClipzAppBridge.stopRemoteJobMonitor();
                    pollingTimer = null;
                    setProcessingState(false);
                    showError("Lost connection to the video server. Please retry.");
                    return;
                }
                pollingTimer = setTimeout(tick, 1800);
                return;
            }

            consecutive404 = 0;
            consecutiveErrors = 0;
            const job = await response.json();
            if (myToken !== pollingToken) return;

            if (job.status === 'completed') {
                pollingTimer = null;
                clearActiveJob();
                if (window.ClipzAppBridge?.stopRemoteJobMonitor) window.ClipzAppBridge.stopRemoteJobMonitor();
                hideProgress();
                if (job.result && job.result.status === 'needs_review') {
                    showProgress("Finalising clips...", Math.max(85, highestJobProgress));
                    autoSubmitRenderJob(job.result);
                } else {
                    renderResults(job.result);
                }
                return;
            }
            if (job.status === 'failed') {
                pollingTimer = null;
                clearActiveJob();
                if (window.ClipzAppBridge?.stopRemoteJobMonitor) window.ClipzAppBridge.stopRemoteJobMonitor();
                setProcessingState(false);
                showError(job.error || "Job processing failed.");
                return;
            }
            showProgress(job.current_step || "Processing...", job.progress || 10);
            pollingTimer = setTimeout(tick, 1200);
        } catch (e) {
            console.warn("Polling error:", e);
            consecutiveErrors += 1;
            if (consecutiveErrors >= 28) {
                clearActiveJob();
                if (window.ClipzAppBridge?.stopRemoteJobMonitor) window.ClipzAppBridge.stopRemoteJobMonitor();
                pollingTimer = null;
                setProcessingState(false);
                showError("Network interrupted while waiting for clips. Check your connection and retry.");
                return;
            }
            pollingTimer = setTimeout(tick, 3000);
        }
    };

    pollingTimer = setTimeout(tick, 400);
}

// Interactive Workspace
let currentWorkspaceJob = null;

function renderInteractiveWorkspace(resultData) {
    currentWorkspaceJob = resultData;
    document.getElementById('interactive-workspace').style.display = 'block';
    const list = document.getElementById('editor-clips-list');
    list.innerHTML = '';

    if (!resultData || !resultData.clips || resultData.clips.length === 0) {
        showError("No valid clips were generated for this video.");
        return;
    }

    resultData.clips.forEach((clip, index) => {
        const fullTranscript = (clip.captions || []).map(c => c.word).join(" ");
        const card = document.createElement('div');
        card.className = 'card';
        card.style.padding = 'var(--space-5)';
        card.innerHTML = `
            <div class="card-header" style="display: flex; justify-content: space-between; align-items: center; padding-bottom: var(--space-3); margin-bottom: var(--space-3); border-bottom: 1px solid var(--border-subtle);">
                <div>
                    <div class="card-title">Clip ${index + 1}</div>
                    <div class="text-caption" style="margin-top: 2px;">${escapeHtml(clip.title || 'Untitled')}</div>
                </div>
                <span title="Heuristic hook score, not a prediction of reach" style="display: inline-flex; align-items: center; gap: 4px; font-size: 0.75rem; font-weight: 700; color: var(--accent); background: var(--accent-muted); padding: 4px 10px; border-radius: 999px;">
                    <i class="fa-solid fa-bolt" style="font-size: 0.65rem;"></i> Hook ${(Number(clip.viralScore || 0) / 10).toFixed(1)}
                </span>
            </div>
            <div style="display: flex; gap: var(--space-4); margin-bottom: var(--space-4);">
                <div style="flex: 1;">
                    <label class="control-label" style="margin-bottom: var(--space-1); display: block;">Start (seconds)</label>
                    <input type="number" step="0.1" value="${clip.startSec}" id="start-time-${index}" class="form-input">
                </div>
                <div style="flex: 1;">
                    <label class="control-label" style="margin-bottom: var(--space-1); display: block;">End (seconds)</label>
                    <input type="number" step="0.1" value="${clip.endSec}" id="end-time-${index}" class="form-input">
                </div>
            </div>
            <div>
                <label class="control-label" style="margin-bottom: var(--space-1); display: block;">Transcript</label>
                <textarea id="transcript-${index}" class="form-input" style="height: 80px; resize: vertical;">${escapeHtml(fullTranscript)}</textarea>
            </div>
        `;
        list.appendChild(card);
    });
}

// Silent auto-render — fires immediately after needs_review, no user input required
async function autoSubmitRenderJob(resultData) {
    if (!resultData || !resultData.clips || resultData.clips.length === 0) {
        showError("No clips found to render.");
        return;
    }
    retryLastAction = () => autoSubmitRenderJob(resultData);
    try {
        if (window.ClipzAuth && typeof window.ClipzAuth.ensureFreshToken === 'function') {
            await window.ClipzAuth.ensureFreshToken().catch(() => null);
        }
        const opts = readStudioOptions();
        const aspectRatio = resultData.aspect_ratio || (document.getElementById('aspect-ratio') ? document.getElementById('aspect-ratio').value : '9:16');
        const trackingMode = resultData.tracking_mode || (document.getElementById('tracking-mode') ? document.getElementById('tracking-mode').value : 'smart');
        const response = await fetch(`${MODAL_BASE_URL}/api/jobs/render`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', ...getAuthHeaders() },
            body: JSON.stringify({
                url: resultData.url,
                clips: resultData.clips,
                aspect_ratio: aspectRatio,
                tracking_mode: trackingMode,
                burn_captions: burnCaptionsEnabled,
                caption_style: selectedCaptionStyle,
                trim_mode: resultData.trim_mode || opts.trimMode,
                subtitle_language: resultData.subtitle_language || opts.subtitleLanguage,
                brand_logo_id: resultData.brand_logo_id || opts.brandLogoId,
                brand_accent: resultData.brand_accent || opts.brandAccent,
                motion_effect: resultData.motion_effect || opts.motionEffect,
                broll_mode: resultData.broll_mode || opts.brollMode,
                broll_topic: resultData.broll_topic || opts.brollTopic,
                broll_id: resultData.broll_id || opts.brollId,
                user_id: getCurrentUserId(),
            })
        });
        if (!response.ok) {
            const errText = await response.text();
            throw new Error(errText || "Render start failed.");
        }
        const data = await response.json();
        if (data.job_id) {
            pollJobStatus(data.job_id);
        } else {
            throw new Error("Invalid response from render engine.");
        }
    } catch (err) {
        showError(err.message || "Failed to start rendering. Please try again.");
    }
}

async function submitRenderJob() {
    if (!currentWorkspaceJob) return;
    retryLastAction = () => submitRenderJob();
    if (submitRenderJob._inFlight) return;
    submitRenderJob._inFlight = true;

    currentWorkspaceJob.clips.forEach((clip, index) => {
        const start = parseFloat(document.getElementById(`start-time-${index}`).value);
        const end = parseFloat(document.getElementById(`end-time-${index}`).value);
        const transcriptText = document.getElementById(`transcript-${index}`).value;
        clip.startSec = start;
        clip.endSec = end;
        const newWords = transcriptText.trim().split(/\s+/).filter(Boolean);
        const durationMs = Math.max(1, (end - start) * 1000);
        const timePerWord = durationMs / Math.max(1, newWords.length);
        const newCaptions = newWords.map((w, i) => ({
            word: w,
            startMs: Math.round(i * timePerWord),
            endMs: Math.round((i + 1) * timePerWord)
        }));
        clip.captions = newCaptions;
    });

    document.getElementById('interactive-workspace').style.display = 'none';
    showProgress("Rendering clips...", 0);

    try {
        if (window.ClipzAuth && typeof window.ClipzAuth.ensureFreshToken === 'function') {
            await window.ClipzAuth.ensureFreshToken().catch(() => null);
        }
        const opts = readStudioOptions();
        const aspectRatio = document.getElementById('aspect-ratio') ? document.getElementById('aspect-ratio').value : '9:16';
        const trackingMode = document.getElementById('tracking-mode') ? document.getElementById('tracking-mode').value : 'smart';
        const response = await fetch(`${MODAL_BASE_URL}/api/jobs/render`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', ...getAuthHeaders() },
            body: JSON.stringify({
                url: currentWorkspaceJob.url,
                clips: currentWorkspaceJob.clips,
                aspect_ratio: aspectRatio,
                tracking_mode: trackingMode,
                burn_captions: burnCaptionsEnabled,
                caption_style: selectedCaptionStyle,
                trim_mode: opts.trimMode,
                subtitle_language: opts.subtitleLanguage,
                brand_logo_id: opts.brandLogoId,
                brand_accent: opts.brandAccent,
                motion_effect: opts.motionEffect,
                broll_mode: opts.brollMode,
                broll_topic: opts.brollTopic,
                broll_id: opts.brollId,
                user_id: getCurrentUserId(),
            })
        });
        if (!response.ok) {
            const errText = await response.text();
            throw new Error(errText || "Render start failed.");
        }
        const data = await response.json();
        if (data.job_id) {
            pollJobStatus(data.job_id);
        } else {
            throw new Error("Invalid response from render engine.");
        }
    } catch (err) {
        showError(err.message || "Failed to start rendering job.");
    } finally {
        submitRenderJob._inFlight = false;
    }
}

// Results
function renderResults(resultData) {
    const resultsSection = document.getElementById('results-section');
    const clipsGrid = document.getElementById('clips-grid');
    clipsGrid.innerHTML = '';

    if (!resultData || !resultData.clips || resultData.clips.length === 0) {
        showError("No valid clips were generated for this video.");
        return;
    }

    const playableClips = resultData.clips.filter((clip) => Boolean(clip.clipUrl || clip.clip_url));
    const pendingClips = resultData.clips.length - playableClips.length;

    if (playableClips.length === 0 && resultData.status === 'needs_review') {
        renderInteractiveWorkspace(resultData);
        return;
    }

    if (playableClips.length === 0) {
        showError("Clips were generated but no downloadable file is ready yet.");
        return;
    }

    document.getElementById('clips-total-badge').innerText = pendingClips > 0
        ? `${playableClips.length} Ready / ${pendingClips} Processing`
        : `${playableClips.length} Clips`;
    window.currentClips = playableClips;
    if (resultData.url) window.__clipzStudioActiveUrl = resultData.url;
    saveLastResults({ ...resultData, clips: playableClips });
    if (window.ClipzClipboard && typeof window.ClipzClipboard.refreshBanner === 'function') {
        window.ClipzClipboard.refreshBanner();
    }

    playableClips.forEach((clip, index) => {
        const rawClipUrl = clip.clipUrl || clip.clip_url || '';
        const clipUrl = rawClipUrl ? (rawClipUrl.startsWith('/') ? `${MODAL_BASE_URL}${rawClipUrl}` : rawClipUrl) : '';
        const duration = Math.round((clip.endSec - clip.startSec) || 30);
        const clipTitle = clip.title || `Clip ${index + 1}`;
        const durationLabel = formatClipDuration(duration);
        const safeClipUrl = escapeHtml(clipUrl);
        const autoCaption = `${escapeHtml(clip.title || '')} ${escapeHtml(clip.viralReason || '')}`.trim();

        const card = document.createElement('div');
        card.className = 'clip-card';
        card.dataset.clipIndex = String(index);
        card.dataset.clipUrl = clipUrl;
        const hookScoreVal = (Number(clip.viralScore || 0) / 10).toFixed(1);
        const clipTranscriptText = (clip.captions || []).map(c => c.word).join(' ').trim();
        const displayTitle = tidyClipTitle(clipTitle, index);
        const posterUrl = clipPosterUrl(clipUrl);
        const reasonText = clip.viralReason || clip.hookType || 'High-engagement segment';
        const captionLabel = burnCaptionsEnabled ? `Captions: ${selectedCaptionStyle || 'neon'}` : 'No captions';
        const alreadyDownloaded = isClipDownloaded(clipUrl);
        const dlControlHtml = alreadyDownloaded
            ? `<span class="clip-downloaded-badge"><i class="fa-solid fa-circle-check"></i> Downloaded</span>
               <button type="button" class="btn btn-secondary clip-redownload-btn" onclick="directDownloadClip('${safeClipUrl}', '${escapeHtml(clipTitle)}', this, ${index})">
                   <i class="fa-solid fa-rotate-right"></i> Re-download
               </button>`
            : `<button type="button" class="btn btn-primary" onclick="directDownloadClip('${safeClipUrl}', '${escapeHtml(clipTitle)}', this, ${index})">
                   <i class="fa-solid fa-download"></i> Download
               </button>`;
        card.innerHTML = `
            <div class="clip-thumb" onclick="openVideoModal(${index})" role="button" tabindex="0" aria-label="Play clip ${index + 1}">
                <video src="${safeClipUrl}#t=0.5" poster="${TRANSPARENT_POSTER}" playsinline preload="metadata" muted loop></video>
                ${posterUrl ? `<img class="clip-poster" src="${escapeHtml(posterUrl)}" alt="" loading="lazy" onerror="this.remove()">` : ''}
                <span class="clip-play" aria-hidden="true"><i class="fa-solid fa-play"></i></span>
                <div class="clip-duration">${durationLabel}</div>
                <div class="clip-score-badge" title="Heuristic hook score, not a prediction of reach"><i class="fa-solid fa-bolt"></i> Hook ${hookScoreVal}</div>
            </div>
            <div class="clip-body">
                <div class="clip-title" title="${escapeHtml(clipTitle)}">${escapeHtml(displayTitle)}</div>
                <div class="clip-meta">
                    <span class="clip-chip clip-chip-reason"><i class="fa-solid fa-circle-info"></i> ${escapeHtml(reasonText)}</span>
                    <span class="clip-chip ${burnCaptionsEnabled ? 'is-on' : ''}"><i class="fa-solid fa-closed-captioning"></i> ${escapeHtml(captionLabel)}</span>
                </div>
                <div class="clip-actions">
                    <div class="clip-btn-main" id="clip-dl-slot-${index}">
                        ${dlControlHtml}
                    </div>
                    <button type="button" class="btn btn-secondary" onclick="shareClip('${escapeHtml(clipTitle)}', '${safeClipUrl}', ${index})">
                        <i class="fa-solid fa-share-nodes"></i> Share
                    </button>
                    <button type="button" class="btn btn-secondary" title="Copy share link" onclick="copyClipUrl('${safeClipUrl}', this, ${index})">
                        <i class="fa-solid fa-link"></i> Copy link
                    </button>
                </div>
                <div class="clip-tools">
                    ${clipTranscriptText ? `<button type="button" class="clip-tool" onclick="copyClipTranscript(${index}, this)">Copy text</button>` : ''}
                    <button type="button" class="clip-tool" onclick="copyClipSocialCaption(${index}, this)">Copy post</button>
                    ${clipTranscriptText ? `<button type="button" class="clip-tool" onclick="downloadClipSrt(${index})">SRT</button>` : ''}
                    <button type="button" class="clip-tool" onclick="sendClipToWorkspace(${index})">Draft</button>
                    <button type="button" class="clip-tool clip-tool-accent" onclick="openClipSocialExport(${index})" title="Schedule or auto-post if connected">Schedule</button>
                </div>
            </div>
        `;

        const vidEl = card.querySelector('video');
        if (vidEl) {
            if (window.matchMedia && window.matchMedia('(hover: hover)').matches) {
                card.addEventListener('mouseenter', () => { card.classList.add('is-previewing'); vidEl.play().catch(() => {}); });
                card.addEventListener('mouseleave', () => { card.classList.remove('is-previewing'); vidEl.pause(); vidEl.currentTime = 0; });
            }
        }

        clipsGrid.appendChild(card);
    });

    syncDownloadAllButton();
    resultsSection.style.display = 'block';
    resultsSection.scrollIntoView({ behavior: 'smooth' });
}

function updateClipDownloadedUi(clipUrl, clipTitle) {
    const canon = canonicalClipKey(clipUrl);
    if (!canon) return;
    document.querySelectorAll('.clip-card').forEach((card) => {
        if (canonicalClipKey(card.dataset.clipUrl) !== canon) return;
        const idx = card.dataset.clipIndex;
        const slot = card.querySelector(`#clip-dl-slot-${idx}`) || card.querySelector('.clip-btn-main');
        if (!slot) return;
        const safeClipUrl = escapeHtml(clipUrl);
        const safeTitle = escapeHtml(clipTitle || `Clip ${Number(idx) + 1}`);
        slot.innerHTML = `
            <span class="clip-downloaded-badge"><i class="fa-solid fa-circle-check"></i> Downloaded</span>
            <button type="button" class="btn btn-secondary clip-redownload-btn" onclick="directDownloadClip('${safeClipUrl}', '${safeTitle}', this, ${idx})">
                <i class="fa-solid fa-rotate-right"></i> Re-download
            </button>
        `;
    });
    const modalBtn = document.getElementById('modal-download-btn');
    if (modalBtn && canonicalClipKey(window.currentClipUrl) === canon) {
        modalBtn.className = 'btn btn-secondary';
        modalBtn.innerHTML = '<i class="fa-solid fa-rotate-right"></i> Re-download';
        modalBtn.disabled = false;
    }
    syncDownloadAllButton();
}

function syncDownloadAllButton() {
    const clips = window.currentClips || [];
    const btn = document.getElementById('btn-download-all');
    const redownloadBtn = document.getElementById('btn-redownload-all');
    if (!btn) return;
    const total = clips.length;
    const downloadedCount = clips.filter((clip) => {
        const rawUrl = clip.clipUrl || clip.clip_url || '';
        const fullUrl = rawUrl ? (rawUrl.startsWith('/') ? `${MODAL_BASE_URL}${rawUrl}` : rawUrl) : '';
        return isClipDownloaded(fullUrl);
    }).length;

    btn.disabled = false;
    if (total > 0 && downloadedCount === total) {
        btn.className = 'btn btn-downloaded-all';
        btn.innerHTML = `<i class="fa-solid fa-circle-check"></i> Downloaded All (${total}/${total})`;
        if (redownloadBtn) {
            redownloadBtn.style.display = 'inline-flex';
            redownloadBtn.disabled = false;
        }
    } else if (downloadedCount > 0) {
        btn.className = 'btn btn-primary';
        btn.innerHTML = `<i class="fa-solid fa-download"></i> Download remaining (${total - downloadedCount})`;
        if (redownloadBtn) {
            redownloadBtn.style.display = 'inline-flex';
            redownloadBtn.disabled = false;
        }
    } else {
        btn.className = 'btn btn-primary';
        btn.innerHTML = '<i class="fa-solid fa-download"></i> Download All';
        if (redownloadBtn) redownloadBtn.style.display = 'none';
    }
}

function buildClipShareUrl(clipUrl, clipTitle) {
    if (!clipUrl) return 'https://studio.claimspilot.online/studio.html';
    const origin = (window.location && window.location.origin && /^https:\/\/(studio\.claimspilot\.online|clipzstream\.netlify\.app)$/i.test(window.location.origin))
        ? window.location.origin
        : 'https://studio.claimspilot.online';
    const cleanTitle = String(clipTitle || '').replace(/\s+/g, ' ').trim().slice(0, 80);
    const params = new URLSearchParams();
    try {
        const parsed = new URL(clipUrl, origin);
        const host = parsed.hostname.toLowerCase();
        const p = parsed.pathname || '';
        if (host === 'pub-36d42cb5d4964f29ad7e5a6a291e41d0.r2.dev' && p.toLowerCase().endsWith('.mp4')) {
            params.set('f', p.replace(/^\/+/, ''));
        } else if (host === 'ibeekay1993--clipz-stream-fastapi-app.modal.run' && p.startsWith('/clips/') && p.toLowerCase().endsWith('.mp4')) {
            params.set('m', p.slice('/clips/'.length));
        } else {
            params.set('v', clipUrl);
        }
    } catch {
        params.set('v', clipUrl);
    }
    if (cleanTitle) params.set('t', cleanTitle);
    return `${origin}/clip?${params.toString()}`;
}

function copyClipUrl(url, btnEl, clipIndex = null) {
    if (!url) return;
    const clip = typeof clipIndex === 'number' ? (window.currentClips || [])[clipIndex] : null;
    const shareUrl = buildClipShareUrl(url, clip?.title || '');
    navigator.clipboard.writeText(shareUrl).then(() => {
        if (btnEl) {
            const orig = btnEl.innerHTML;
            btnEl.innerHTML = '<i class="fa-solid fa-check" style="color: var(--accent);"></i>';
            setTimeout(() => { btnEl.innerHTML = orig; }, 1500);
        }
    }).catch(() => {});
}

function copyClipTranscript(clipIndex, btnEl) {
    const clip = (window.currentClips || [])[clipIndex];
    if (!clip || !clip.captions) return;
    const text = clip.captions.map(c => c.word).join(' ').trim();
    if (!text) return;
    navigator.clipboard.writeText(text).then(() => {
        if (btnEl) {
            const orig = btnEl.textContent;
            btnEl.textContent = 'Copied';
            setTimeout(() => { btnEl.textContent = orig; }, 1500);
        }
    }).catch(() => {});
}

function formatSrtTimestamp(ms) {
    const total = Math.max(0, Math.round(Number(ms) || 0));
    const hrs = Math.floor(total / 3600000);
    const mins = Math.floor((total % 3600000) / 60000);
    const secs = Math.floor((total % 60000) / 1000);
    const remMs = total % 1000;
    const pad = (n, len = 2) => String(n).padStart(len, '0');
    return `${pad(hrs)}:${pad(mins)}:${pad(secs)},${pad(remMs, 3)}`;
}

function downloadClipSrt(clipIndex) {
    const clip = (window.currentClips || [])[clipIndex];
    if (!clip || !Array.isArray(clip.captions) || !clip.captions.length) return;
    const groups = [];
    let current = [];
    for (const w of clip.captions) {
        current.push(w);
        if (current.length >= 5 || /[.!?]$/.test(String(w.word || ''))) {
            groups.push(current);
            current = [];
        }
    }
    if (current.length) groups.push(current);
    const srt = groups.map((g, idx) => {
        const startMs = g[0].startMs != null ? g[0].startMs : Math.round((g[0].start || 0) * 1000);
        const endMs = g[g.length - 1].endMs != null ? g[g.length - 1].endMs : Math.round((g[g.length - 1].end || 0) * 1000);
        const line = g.map(item => item.word).join(' ');
        return `${idx + 1}\n${formatSrtTimestamp(startMs)} --> ${formatSrtTimestamp(Math.max(startMs + 200, endMs))}\n${line}\n`;
    }).join('\n');
    const blob = new Blob([srt], { type: 'text/plain;charset=utf-8' });
    const blobUrl = URL.createObjectURL(blob);
    const safeTitle = (clip.title || `clip_${clipIndex + 1}`).replace(/[^a-zA-Z0-9_\-]/gi, '_').toLowerCase();
    const a = document.createElement('a');
    a.href = blobUrl;
    a.download = `${safeTitle}.srt`;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => { document.body.removeChild(a); URL.revokeObjectURL(blobUrl); }, 1000);
}

function formatClipSocialPost(clip, index) {
    if (!clip) return '';
    const hashtags = Array.isArray(clip.hashtags) && clip.hashtags.length ? clip.hashtags.join(' ') : '';
    const social = String(clip.socialCaption || '').trim();
    if (social) return hashtags ? `${social}\n\n${hashtags}` : social;
    const transcript = (clip.captions || []).map(c => c.word).join(' ').trim();
    const base = transcript ? `${clip.title || ''}\n\n${transcript}`.trim() : (clip.title || clip.viralReason || `Clip ${index + 1}`);
    return hashtags ? `${base}\n\n${hashtags}` : base;
}

function copyClipSocialCaption(clipIndex, btnEl) {
    const clip = (window.currentClips || [])[clipIndex];
    const postText = formatClipSocialPost(clip, clipIndex);
    if (!postText) return;
    navigator.clipboard.writeText(postText).then(() => {
        if (btnEl) {
            const orig = btnEl.textContent;
            btnEl.textContent = 'Copied';
            setTimeout(() => { btnEl.textContent = orig; }, 1500);
        }
    }).catch(() => {});
}

function sendClipToWorkspace(clipIndex) {
    const clip = (window.currentClips || [])[clipIndex];
    if (!clip) return;
    const rawUrl = clip.clipUrl || clip.clip_url || '';
    const fullUrl = rawUrl.startsWith('/') ? `${MODAL_BASE_URL}${rawUrl}` : rawUrl;
    const params = new URLSearchParams({
        view: 'drafts',
        captureTitle: clip.title || `Clip ${clipIndex + 1}`,
        captureText: formatClipSocialPost(clip, clipIndex),
        captureUrl: fullUrl
    });
    window.location.href = `/workspace/?${params.toString()}`;
}

function openClipSocialExport(clipIndex) {
    const clip = (window.currentClips || [])[clipIndex];
    if (!clip) return;
    const rawUrl = clip.clipUrl || clip.clip_url || '';
    const fullUrl = rawUrl.startsWith('/') ? `${MODAL_BASE_URL}${rawUrl}` : rawUrl;
    if (!fullUrl) return;
    const caption = formatClipSocialPost(clip, clipIndex);
    if (window.ClipzPublish && typeof window.ClipzPublish.openExportModal === 'function') {
        window.ClipzPublish.openExportModal({
            videoUrl: fullUrl,
            title: clip.title || `Clip ${clipIndex + 1}`,
            caption,
            platform: 'x',
        });
    } else {
        window.location.href = '/workspace/?view=connections';
    }
}

async function downloadAllClips(forceAll = false) {
    if (!window.currentClips || window.currentClips.length === 0) return;
    const btn = document.getElementById('btn-download-all');
    const redownloadBtn = document.getElementById('btn-redownload-all');
    const targets = [];
    for (let i = 0; i < window.currentClips.length; i++) {
        const clip = window.currentClips[i];
        const rawUrl = clip.clipUrl || clip.clip_url || '';
        const url = rawUrl.startsWith('/') ? `${MODAL_BASE_URL}${rawUrl}` : rawUrl;
        if (!url) continue;
        if (!forceAll && isClipDownloaded(url)) continue;
        targets.push({ index: i, url, title: clip.title || `Clip_${i + 1}` });
    }
    if (targets.length === 0) {
        syncDownloadAllButton();
        return;
    }
    const activeBtn = forceAll && redownloadBtn ? redownloadBtn : btn;
    if (btn) btn.disabled = true;
    if (redownloadBtn) redownloadBtn.disabled = true;

    for (let k = 0; k < targets.length; k++) {
        const item = targets[k];
        if (activeBtn) {
            activeBtn.innerHTML = `<i class="fa-solid fa-spinner fa-spin"></i> Downloading ${k + 1}/${targets.length}...`;
        }
        const cardSlotBtn = document.querySelector(`#clip-dl-slot-${item.index} button`);
        const downloaded = await directDownloadClip(item.url, item.title, cardSlotBtn || null, item.index);
        if (!downloaded) {
            if (activeBtn) {
                activeBtn.innerHTML = '<i class="fa-solid fa-triangle-exclamation"></i> Download failed';
                setTimeout(() => syncDownloadAllButton(), 2500);
            }
            return;
        }
        await new Promise(r => setTimeout(r, 450));
    }
    syncDownloadAllButton();
}

function escapeHtml(text) {
    if (text === null || text === undefined) return '';
    return String(text).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#039;');
}


// 1x1 transparent GIF: stops Android WebView from drawing its huge grey default video poster.
const TRANSPARENT_POSTER = 'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7';

// Server writes <clip>.jpg next to <clip>.mp4; derive its URL (the <img> hides itself if it 404s).
function clipPosterUrl(clipUrl) {
    if (!clipUrl || !/\.mp4(\?|$)/i.test(clipUrl)) return '';
    return clipUrl.replace(/\.mp4(\?.*)?$/i, '.jpg');
}

// Transcript-derived titles often end mid-sentence ("Im happy that you guys are"). Clean them up for display.
function tidyClipTitle(raw, index) {
    let t = String(raw || '').replace(/\s+/g, ' ').trim();
    if (!t) return `Clip ${index + 1}`;
    t = t.replace(/\bIm\b/g, "I'm").replace(/\bIve\b/g, "I've").replace(/\bDont\b/g, "Don't").replace(/\bCant\b/g, "Can't");
    const trailing = /\s+(a|an|the|and|or|but|so|to|of|in|on|at|for|with|that|this|are|is|was|were|be|been|i|you|we|they|my|your|our|if|as|by|from|than|then)$/i;
    let guard = 0;
    while (trailing.test(t) && t.split(' ').length > 3 && guard++ < 4) t = t.replace(trailing, '');
    t = t.replace(/[,;:\-–—]+$/, '').trim();
    if (t.length > 64) t = t.slice(0, 61).replace(/\s+\S*$/, '') + '…';
    return t.charAt(0).toUpperCase() + t.slice(1);
}

function formatClipDuration(totalSec) {
    const sec = Math.max(0, Math.round(Number(totalSec) || 0));
    const m = Math.floor(sec / 60);
    const s = sec % 60;
    return `${m}:${s < 10 ? '0' + s : s}`;
}

// Video Modal
function openVideoModal(clipIndex) {
    const clip = window.currentClips[clipIndex];
    if (!clip) return;
    window.currentClipIndex = clipIndex;
    const rawClipUrl = clip.clipUrl || clip.clip_url || '';
    const url = rawClipUrl ? (rawClipUrl.startsWith('/') ? `${MODAL_BASE_URL}${rawClipUrl}` : rawClipUrl) : '';
    const title = clip.hookType ? `${clip.hookType} Hook` : `Clip ${clipIndex + 1}`;
    const duration = clip.durationSec ? Math.round(clip.durationSec) : 30;
    const desc = `${formatClipDuration(duration)} • 9:16`;

    const modal = document.getElementById('video-modal');
    const player = document.getElementById('modal-video-player');
    if (!modal || !player) return;
    player.src = url;
    player.muted = false;
    player.volume = 1;
    const modalTitleEl = document.getElementById('modal-clip-title');
    if (modalTitleEl) modalTitleEl.innerText = title;
    const modalDescEl = document.getElementById('modal-clip-desc');
    if (modalDescEl) modalDescEl.innerText = desc;
    window.currentClipUrl = url;
    window.currentClipTitle = title;

    const durationEl = document.getElementById('timeline-duration');
    if (durationEl) durationEl.innerText = formatClipDuration(duration);

    const modalDlBtn = document.getElementById('modal-download-btn');
    if (modalDlBtn) {
        if (isClipDownloaded(url)) {
            modalDlBtn.className = 'btn btn-secondary';
            modalDlBtn.innerHTML = '<i class="fa-solid fa-rotate-right"></i> Re-download';
        } else {
            modalDlBtn.className = 'btn btn-primary';
            modalDlBtn.innerHTML = '<i class="fa-solid fa-download"></i> Download';
        }
        modalDlBtn.disabled = false;
    }

    const transcriptContainer = document.getElementById('transcript-container');
    if (clip.captions && clip.captions.length > 0) {
        transcriptContainer.innerHTML = '';
        clip.captions.forEach((caption, idx) => {
            const span = document.createElement('span');
            span.innerText = caption.word + ' ';
            span.className = 'transcript-word';
            const rawStart = (caption.startMs != null) ? caption.startMs / 1000 : Number(caption.start || 0);
            const rawEnd = (caption.endMs != null) ? caption.endMs / 1000 : Number(caption.end || 0);
            span.dataset.start = rawStart;
            span.dataset.end = rawEnd;
            span.onclick = () => {
                player.currentTime = rawStart;
                player.play();
            };
            transcriptContainer.appendChild(span);
        });
    } else {
        transcriptContainer.innerHTML = '<p style="text-align: center; color: var(--text-muted);">No transcript available.</p>';
    }

    player.ontimeupdate = () => {
        const currentTime = player.currentTime;
        const words = transcriptContainer.querySelectorAll('.transcript-word');
        words.forEach(word => {
            const start = parseFloat(word.dataset.start);
            const end = parseFloat(word.dataset.end);
            if (currentTime >= start && currentTime <= end) {
                word.style.color = 'var(--text-primary)';
                word.style.background = 'var(--accent-muted)';
                word.style.borderRadius = '4px';
            } else {
                word.style.color = 'var(--text-secondary)';
                word.style.background = 'transparent';
            }
        });
    };

    modal.classList.add('active');
    player.play().catch(() => {});
}

function closeVideoModal(event) {
    if (event.target.id === 'video-modal') closeVideoModalForce();
}

function closeVideoModalForce() {
    const modal = document.getElementById('video-modal');
    const player = document.getElementById('modal-video-player');
    player.pause();
    player.removeAttribute('src');
    player.load();
    player.ontimeupdate = null;
    modal.classList.remove('active');
    window.currentClipUrl = '';
    window.currentClipTitle = '';
    window.currentClipIndex = null;
}

// Download helper: constructs backend attachment URL that forces direct device download
function getDirectDownloadUrl(clipUrl, clipTitle) {
    const safeTitle = (clipTitle || "clipz-video").replace(/[^a-zA-Z0-9_\-]/gi, '_');
    if (!clipUrl) return '';
    // Always use the attachment endpoint so local and cloud-stored clips download as files.
    return `${MODAL_BASE_URL}/api/download?url=${encodeURIComponent(clipUrl)}&name=${encodeURIComponent(safeTitle)}`;
}

function triggerAttachmentDownload(url, filename) {
    const a = document.createElement('a');
    a.style.display = 'none';
    a.href = url;
    a.setAttribute('download', filename || 'clip.mp4');
    document.body.appendChild(a);
    a.click();
    setTimeout(() => {
        try { document.body.removeChild(a); } catch (_) {}
    }, 1000);
}

// Download clips without navigating away from the results page, and persist Downloaded state per clip.
async function directDownloadClip(clipUrl, clipTitle, btnEl, clipIndex = null) {
    if (!clipUrl) return false;
    const originalHtml = btnEl ? btnEl.innerHTML : '';
    if (btnEl) {
        btnEl.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> Saving...';
        btnEl.disabled = true;
    }

    const safeTitle = (clipTitle || "clipz-video").replace(/[^a-zA-Z0-9_\-]/gi, '_').toLowerCase();
    const downloadUrl = getDirectDownloadUrl(clipUrl, safeTitle);

    const finishSuccess = (localUri = '') => {
        markClipDownloaded(clipUrl, `${safeTitle}.mp4`, localUri);
        updateClipDownloadedUi(clipUrl, clipTitle);
    };

    if (window.ClipzAppBridge && typeof window.ClipzAppBridge.hasRemoteDownloader === "function" && window.ClipzAppBridge.hasRemoteDownloader()) {
        try {
            const dlRes = await window.ClipzAppBridge.downloadRemoteMedia(downloadUrl, `${safeTitle}.mp4`, (pct) => {
                if (btnEl && typeof pct === 'number') {
                    btnEl.innerHTML = `<i class="fa-solid fa-spinner fa-spin"></i> ${pct}%`;
                }
            });
            finishSuccess((dlRes && dlRes.local_uri) || '');
            return true;
        } catch (e) {
            console.error("In-app clip download failed:", e);
            if (btnEl) {
                btnEl.innerHTML = '<i class="fa-solid fa-triangle-exclamation"></i> Retry';
                btnEl.disabled = false;
                setTimeout(() => { btnEl.innerHTML = originalHtml; }, 2500);
            }
            return false;
        }
    }

    if (window.ClipzNative && typeof window.ClipzNative.downloadClipFile === 'function') {
        try {
            if (!window.ClipzNative.downloadClipFile(downloadUrl, `${safeTitle}.mp4`)) {
                throw new Error("The Android download could not be started.");
            }
            finishSuccess();
            return true;
        } catch (e) {
            console.error("Native clip download failed:", e);
            if (btnEl) {
                btnEl.innerHTML = '<i class="fa-solid fa-triangle-exclamation"></i> Download failed';
                btnEl.disabled = false;
                setTimeout(() => { btnEl.innerHTML = originalHtml; }, 2500);
            }
            return false;
        }
    }

    const userAgent = navigator.userAgent || '';
    const isMobile = /iPhone|iPad|iPod|Android/i.test(userAgent);
    const isNativeWebView = Boolean(window.ClipzNative) || /wv\)|ClipzAndroidApp/i.test(userAgent);

    if (isMobile && (isNativeWebView || /iPhone|iPad|iPod/i.test(userAgent))) {
        triggerAttachmentDownload(downloadUrl, `${safeTitle}.mp4`);
        finishSuccess();
        return true;
    }

    try {
        const response = await fetch(downloadUrl);
        if (!response.ok) throw new Error("HTTP error " + response.status);
        const blob = await response.blob();
        const blobUrl = window.URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.style.display = 'none';
        a.href = blobUrl;
        a.download = `${safeTitle}.mp4`;
        document.body.appendChild(a);
        a.click();
        setTimeout(() => {
            document.body.removeChild(a);
            window.URL.revokeObjectURL(blobUrl);
        }, 1000);
        finishSuccess();
        return true;
    } catch (e) {
        console.error("Clip download failed; keeping the results page open:", e);
        if (btnEl) {
            btnEl.innerHTML = '<i class="fa-solid fa-triangle-exclamation"></i> Download failed';
            btnEl.disabled = false;
            setTimeout(() => { btnEl.innerHTML = originalHtml; }, 2500);
        }
        return false;
    }
}

async function downloadClip() {
    if (!window.currentClipUrl) return;
    const btn = document.getElementById('modal-download-btn');
    const safeTitle = (window.currentClipTitle || "clipz-video").replace(/[^a-zA-Z0-9_\-]/gi, '_').toLowerCase();
    await directDownloadClip(window.currentClipUrl, safeTitle, btn);
}

// Unified Single-Step Clip Sharing
let currentShareFile = null;
let currentShareTitle = '';
let currentShareUrl = '';
let currentShareCaption = '';
let currentShareClipIndex = null;
let currentShareCaptionTone = 'punchy';

function setShareProgressUi(visible, pct = 0, stage = '') {
    const wrap = document.getElementById('share-progress-wrap');
    const stageEl = document.getElementById('share-progress-stage');
    const pctEl = document.getElementById('share-progress-pct');
    const fillEl = document.getElementById('share-progress-fill');
    if (wrap) wrap.style.display = visible ? 'grid' : 'none';
    const cleanPct = Math.max(0, Math.min(100, Math.round(Number(pct) || 0)));
    if (fillEl) fillEl.style.width = `${cleanPct}%`;
    if (pctEl) pctEl.textContent = `${cleanPct}%`;
    if (stageEl && stage) stageEl.textContent = stage;
}

function setSharedCaptionTone(tone, btnEl) {
    currentShareCaptionTone = tone || 'punchy';
    document.querySelectorAll('#share-caption-tones button').forEach((b) => b.classList.remove('is-active'));
    if (btnEl) btnEl.classList.add('is-active');
    generateSharedClipCaption(true);
}

function copySharedClipCaption() {
    const ta = document.getElementById('share-ai-caption-text');
    const btn = document.getElementById('share-copy-caption-btn');
    const text = (ta?.value || currentShareCaption || '').trim();
    if (!text) return;
    navigator.clipboard.writeText(text).then(() => {
        if (btn) {
            const orig = btn.textContent;
            btn.textContent = 'Copied';
            setTimeout(() => { btn.textContent = orig; }, 1400);
        }
    }).catch(() => {});
}

async function generateSharedClipCaption(force = false) {
    const ta = document.getElementById('share-ai-caption-text');
    const refreshBtn = document.getElementById('share-refresh-caption-btn');
    const clip = typeof currentShareClipIndex === 'number' ? (window.currentClips || [])[currentShareClipIndex] : null;
    const baseCaption = clip ? formatClipSocialPost(clip, currentShareClipIndex) : (currentShareCaption || currentShareTitle || '');
    if (!ta) return;
    if (!force) {
        ta.value = baseCaption;
        return;
    }
    const transcript = clip ? (clip.captions || []).map(c => c.word).join(' ').trim() : '';
    const prevVal = ta.value;
    if (refreshBtn) refreshBtn.disabled = true;
    ta.value = 'Refreshing AI caption...';
    try {
        const resp = await fetch(`${MODAL_BASE_URL}/api/downloader/caption`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                title: currentShareTitle || (clip && clip.title) || 'Clip',
                uploader: '',
                platform: 'Clipz',
                url: '',
                description: (transcript || (clip && clip.viralReason) || baseCaption || '').slice(0, 440),
                file_id: '',
                tone: currentShareCaptionTone || 'punchy',
            }),
        });
        const data = await resp.json().catch(() => ({}));
        if (resp.ok && data.text) {
            currentShareCaption = data.text;
            ta.value = data.text;
        } else {
            ta.value = prevVal || baseCaption;
        }
    } catch (_err) {
        ta.value = prevVal || baseCaption;
    } finally {
        if (refreshBtn) refreshBtn.disabled = false;
    }
}

async function shareClip(title, url, clipIndex) {
    currentShareFile = null;
    currentShareClipIndex = typeof clipIndex === 'number' ? clipIndex : null;
    const clip = currentShareClipIndex !== null ? (window.currentClips || [])[currentShareClipIndex] : null;
    currentShareTitle = title || (clip && clip.title) || 'Clip';
    currentShareUrl = url || '';
    currentShareCaption = clip ? formatClipSocialPost(clip, currentShareClipIndex) : (currentShareTitle || 'New clip from Clipz');
    currentShareCaptionTone = 'punchy';
    document.querySelectorAll('#share-caption-tones button').forEach((b, idx) => b.classList.toggle('is-active', idx === 0));

    const modalTitleEl = document.getElementById('share-modal-title');
    if (modalTitleEl) modalTitleEl.textContent = tidyClipTitle(currentShareTitle, currentShareClipIndex || 0);
    setShareProgressUi(false, 0, '');

    const ta = document.getElementById('share-ai-caption-text');
    if (ta) ta.value = currentShareCaption;

    const status = document.getElementById('share-video-status');
    const shareButton = document.getElementById('share-video-action');
    const downloadButton = document.getElementById('download-shared-video');
    if (downloadButton) downloadButton.disabled = false;

    const hasNativeAppBridge = Boolean(window.ClipzAppBridge && typeof window.ClipzAppBridge.shareVideoFile === 'function' && window.ClipzAppBridge.isAvailable());
    const hasWebShare = typeof navigator.share === 'function';

    if (hasNativeAppBridge) {
        if (status) status.textContent = 'Caption is ready — tap TikTok, X, Shorts, or Share via apps to post straight in the app.';
        if (shareButton) {
            shareButton.hidden = false;
            shareButton.disabled = false;
        }
    } else if (hasWebShare) {
        if (status) status.textContent = 'Caption is ready — tap Share via apps or pick an option below.';
        if (shareButton) {
            shareButton.hidden = false;
            shareButton.disabled = false;
        }
    } else {
        if (status) status.textContent = 'Caption is ready — copy it or click TikTok, X, or Shorts to save your MP4.';
        if (shareButton) {
            shareButton.hidden = true;
            shareButton.disabled = true;
        }
    }

    openPublishModal();
}

async function sharePreparedVideo(targetApp = '', triggerBtn = null) {
    if (!currentShareUrl) return;
    const status = document.getElementById('share-video-status');
    const captionTa = document.getElementById('share-ai-caption-text');
    const liveCaption = (captionTa?.value || currentShareCaption || currentShareTitle || '').trim();
    const actionButtons = document.querySelectorAll('#publish-modal .share-social-btn, #share-video-action, #download-shared-video');
    actionButtons.forEach((b) => { b.disabled = true; });
    const origBtnHtml = triggerBtn ? triggerBtn.innerHTML : '';
    const appLabel = targetApp === 'tiktok' ? 'TikTok' : targetApp === 'x' ? 'X' : targetApp === 'youtube' ? 'Shorts' : 'apps';
    if (triggerBtn) {
        triggerBtn.innerHTML = `<i class="fa-solid fa-spinner fa-spin"></i> ${appLabel}`;
    }

    try {
        try {
            if (liveCaption && navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
                await navigator.clipboard.writeText(liveCaption).catch(() => {});
            }
        } catch (_) {}

        if (window.ClipzAppBridge && window.ClipzAppBridge.isAvailable()) {
            const localEntry = getDownloadedClipEntry(currentShareUrl);
            if (localEntry && localEntry.localUri && typeof window.ClipzAppBridge.shareLocalUri === 'function') {
                setShareProgressUi(true, 90, `Opening ${appLabel} with saved MP4...`);
                try {
                    await window.ClipzAppBridge.shareLocalUri(
                        localEntry.localUri,
                        currentShareTitle,
                        targetApp || '',
                        liveCaption,
                    );
                    setShareProgressUi(true, 100, `Opened ${appLabel} — caption copied!`);
                    closePublishModalForce();
                    return;
                } catch (_localErr) {
                    // Saved file may have been moved/deleted; fall back cleanly to shareVideoFile
                }
            }

            if (typeof window.ClipzAppBridge.shareVideoFile === 'function') {
                setShareProgressUi(true, 12, `Preparing MP4 for ${appLabel}...`);
                if (status) status.textContent = `Preparing MP4 & copying caption for ${appLabel}...`;
                await window.ClipzAppBridge.shareVideoFile(
                    {
                        videoUrl: currentShareUrl,
                        title: currentShareTitle,
                        caption: liveCaption,
                        targetApp: targetApp || '',
                    },
                    (pct, msg) => {
                        setShareProgressUi(true, pct || 35, msg || `Preparing MP4 for ${appLabel}...`);
                        if (status && msg) status.textContent = msg;
                    }
                );
                setShareProgressUi(true, 100, `Opened ${appLabel} — caption copied!`);
                closePublishModalForce();
                return;
            }
        }

        if (typeof navigator.share === 'function') {
            if (!currentShareFile && navigator.canShare) {
                setShareProgressUi(true, 25, 'Fetching MP4 for share menu...');
                if (status) status.textContent = 'Preparing MP4 for phone share menu...';
                const resp = await fetch(getDirectDownloadUrl(currentShareUrl, currentShareTitle));
                if (resp.ok) {
                    const blob = await resp.blob();
                    const safeTitle = currentShareTitle.replace(/[^a-zA-Z0-9_\-]/gi, '_').toLowerCase();
                    const file = new File([blob], `${safeTitle || 'clip'}.mp4`, { type: 'video/mp4' });
                    if (navigator.canShare({ files: [file] })) {
                        currentShareFile = file;
                    }
                }
                setShareProgressUi(true, 95, 'Opening share sheet...');
            }
            if (currentShareFile) {
                await navigator.share({ title: currentShareTitle, text: liveCaption, files: [currentShareFile] });
            } else {
                await navigator.share({ title: currentShareTitle, text: liveCaption || currentShareTitle, url: buildClipShareUrl(currentShareUrl, currentShareTitle) });
            }
            closePublishModalForce();
            return;
        }

        // Desktop browser fallback: stay inside the same popup, copy caption, and save MP4 directly (no extra pages)
        setShareProgressUi(true, 45, 'Copying caption & saving MP4...');
        await directDownloadClip(currentShareUrl, currentShareTitle, null, currentShareClipIndex);
        setShareProgressUi(true, 100, `MP4 saved & caption copied — ready to upload to ${appLabel}!`);
        if (status) status.textContent = `MP4 saved & caption copied! Upload the MP4 directly in ${appLabel} and paste your caption.`;
    } catch (error) {
        if (error.name !== 'AbortError') {
            console.error('Video sharing failed:', error);
            setShareProgressUi(false, 0, '');
            if (status) status.textContent = error.message || 'Save the MP4 below and share from your Gallery or Files app.';
        }
    } finally {
        actionButtons.forEach((b) => { b.disabled = false; });
        if (triggerBtn && origBtnHtml) triggerBtn.innerHTML = origBtnHtml;
    }
}

async function downloadSharedVideo() {
    if (!currentShareUrl) return;
    const btn = document.getElementById('download-shared-video');
    setShareProgressUi(true, 20, 'Saving MP4 to downloads...');
    const ok = await directDownloadClip(currentShareUrl, currentShareTitle, btn, currentShareClipIndex);
    if (ok) {
        setShareProgressUi(true, 100, 'Saved! Ready to share.');
    }
}

function directShareToPlatform(platform) {
    return sharePreparedVideo(platform || '');
}

function openPublishModal() {
    document.getElementById('publish-modal').style.display = 'flex';
}

function closePublishModal(e) {
    if (e.target.id === 'publish-modal') closePublishModalForce();
}

function closePublishModalForce() {
    document.getElementById('publish-modal').style.display = 'none';
}
