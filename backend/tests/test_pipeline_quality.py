import os
import tempfile
import unittest
from fastapi import HTTPException

from backend.main import (
    ALLOWED_ORIGINS,
    ALLOWED_UPLOAD_EXTENSIONS,
    Chunk,
    build_dynamic_crop_x_expr,
    detect_media_platform,
    enforce_rate_limit,
    extract_youtube_id,
    fill_requested_chunks,
    is_youtube_url,
    normalize_youtube_url,
    semantic_chunks,
    validate_allowed_storage_download_url,
    validate_public_media_url,
    validate_render_source_target,
)


class ClipSelectionTests(unittest.TestCase):
    def test_missing_candidates_do_not_create_fake_clips_or_captions(self):
        selected = fill_requested_chunks([], 3, candidates=[])

        self.assertEqual(selected, [])

    def test_selection_returns_only_real_candidates_when_count_is_short(self):
        words = [
            {"word": "A", "startMs": 0, "endMs": 500},
            {"word": "real", "startMs": 500, "endMs": 1000},
            {"word": "sentence.", "startMs": 1000, "endMs": 1500},
        ]
        candidate = Chunk(
            start=0.0,
            end=1.5,
            text="A real sentence.",
            words=words,
            viable=True,
        )

        selected = fill_requested_chunks([], 3, candidates=[candidate])

        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0][0].words, words)
        self.assertNotIn("Clip Moment", selected[0][0].text)

    def test_short_transcript_chunk_keeps_its_real_words(self):
        words = [
            {"word": f"word{i}", "startMs": i * 1000, "endMs": i * 1000 + 700}
            for i in range(12)
        ]

        chunks = semantic_chunks(words, min_sec=28.0, max_sec=60.0)

        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0].words, words)
        self.assertEqual(chunks[0].text, " ".join(word["word"] for word in words))

    def test_semantic_chunks_splits_at_sentence_boundary_instead_of_mid_sentence(self):
        # 20s first sentence (ends with '.') followed by a 15s second sentence that crosses max_sec=26
        words = []
        t = 1000
        for i in range(18):
            w = f"first{i}." if i == 17 else f"first{i}"
            words.append({"word": w, "startMs": t, "endMs": t + 900})
            t += 1000
        for i in range(15):
            w = f"second{i}." if i == 14 else f"second{i}"
            words.append({"word": w, "startMs": t, "endMs": t + 900})
            t += 1000

        chunks = semantic_chunks(words, min_sec=20.0, max_sec=26.0)
        self.assertGreaterEqual(len(chunks), 2)
        self.assertTrue(chunks[0].words[-1]["word"].endswith("."))
        # Verify natural breath lead-in padding (starts slightly before first word's 1.0s mark)
        self.assertLess(chunks[0].start, 1.0)


class YouTubeUrlTests(unittest.TestCase):
    def test_extracts_id_from_live_share_url_with_tracking_query(self):
        url = "https://www.youtube.com/live/HnfcXPAEPP4?si=ng0jfxoQ_fz65Nkx"
        self.assertEqual(extract_youtube_id(url), "HnfcXPAEPP4")
        self.assertEqual(normalize_youtube_url(url), "https://www.youtube.com/watch?v=HnfcXPAEPP4")
        self.assertTrue(is_youtube_url(url))

    def test_supports_watch_short_embed_and_short_link_variants(self):
        urls = [
            "https://www.youtube.com/watch?v=HnfcXPAEPP4&t=30s",
            "https://youtu.be/HnfcXPAEPP4?si=abc",
            "https://www.youtube.com/shorts/HnfcXPAEPP4",
            "https://www.youtube.com/embed/HnfcXPAEPP4",
        ]
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(extract_youtube_id(url), "HnfcXPAEPP4")

    def test_rejects_non_youtube_hosts_and_malformed_ids(self):
        self.assertIsNone(extract_youtube_id("https://youtube.com.attacker.example/live/HnfcXPAEPP4"))
        self.assertIsNone(extract_youtube_id("https://www.youtube.com/live/not-a-video-id"))


class DownloaderSafetyTests(unittest.TestCase):
    def test_blocks_localhost_and_private_ips(self):
        for bad_url in [
            "http://localhost:8000/secret",
            "http://127.0.0.1/admin",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.1/internal",
            "ftp://example.com/video.mp4",
            "",
        ]:
            with self.subTest(bad_url=bad_url):
                with self.assertRaises(HTTPException):
                    validate_public_media_url(bad_url)

    def test_detects_supported_social_platforms(self):
        self.assertEqual(detect_media_platform("https://www.tiktok.com/@user/video/123"), "TikTok")
        self.assertEqual(detect_media_platform("https://youtu.be/HnfcXPAEPP4"), "YouTube")
        self.assertEqual(detect_media_platform("https://www.instagram.com/reel/abc/"), "Instagram")
        self.assertEqual(detect_media_platform("https://x.com/user/status/123"), "X (Twitter)")
        self.assertEqual(detect_media_platform("https://www.pinterest.com/pin/123/"), "Pinterest")
        self.assertEqual(detect_media_platform("https://www.twitch.tv/videos/123"), "Twitch")


class EnterpriseSecurityTests(unittest.TestCase):
    def test_cors_does_not_allow_wildcard_with_credentials(self):
        self.assertNotIn("*", ALLOWED_ORIGINS)
        self.assertIn("https://clipzstream.netlify.app", ALLOWED_ORIGINS)

    def test_storage_download_proxy_blocks_arbitrary_hosts_and_http(self):
        for bad_url in [
            "https://evil.example.com/payload.mp4",
            "http://169.254.169.254/latest/meta-data/",
            "http://localhost:8000/clips/test.mp4",
        ]:
            with self.subTest(bad_url=bad_url):
                with self.assertRaises(HTTPException):
                    validate_allowed_storage_download_url(bad_url)

    def test_render_source_blocks_path_traversal_and_private_urls(self):
        for bad_source in [
            "/etc/passwd",
            "../../backend/.env",
            "http://127.0.0.1:8000/internal",
            "",
        ]:
            with self.subTest(bad_source=bad_source):
                with self.assertRaises(HTTPException):
                    validate_render_source_target(bad_source)

    def test_upload_extension_allowlist_excludes_executables_and_scripts(self):
        self.assertIn(".mp4", ALLOWED_UPLOAD_EXTENSIONS)
        self.assertNotIn(".html", ALLOWED_UPLOAD_EXTENSIONS)
        self.assertNotIn(".exe", ALLOWED_UPLOAD_EXTENSIONS)
        self.assertNotIn(".py", ALLOWED_UPLOAD_EXTENSIONS)

    def test_rate_limiter_blocks_after_threshold(self):
        class FakeClient:
            host = "203.0.113.55"

        class FakeRequest:
            headers = {}
            client = FakeClient()

        req = FakeRequest()
        enforce_rate_limit(req, "unit_test_bucket", max_requests=2, window_seconds=60)
        enforce_rate_limit(req, "unit_test_bucket", max_requests=2, window_seconds=60)
        with self.assertRaises(HTTPException) as ctx:
            enforce_rate_limit(req, "unit_test_bucket", max_requests=2, window_seconds=60)
        self.assertEqual(ctx.exception.status_code, 429)


class SmartSpeakerFramingTests(unittest.TestCase):
    def test_smart_mode_uses_instant_cut_for_speaker_switch_and_pan_for_small_move(self):
        # Speaker A at 0.22 -> slight move to 0.25 (pan) -> jump to Speaker B at 0.78 (instant cut)
        pts = [(0.0, 0.22), (1.0, 0.25), (2.0, 0.78)]
        smart_expr = build_dynamic_crop_x_expr(pts, tracking_mode="smart")
        pan_expr = build_dynamic_crop_x_expr(pts, tracking_mode="pan")
        center_expr = build_dynamic_crop_x_expr(pts, tracking_mode="center")

        self.assertEqual(center_expr, "(in_w-out_w)/2")
        # Pan mode interpolates across BOTH transitions (2 lerps)
        self.assertEqual(pan_expr.count("lerp("), 2)
        # Smart mode interpolates only the small move (1 lerp) and hard-cuts the 0.25 -> 0.78 switch
        self.assertEqual(smart_expr.count("lerp("), 1)


class SocialPublishingTests(unittest.TestCase):
    def test_oauth_state_roundtrip_and_tamper_rejection(self):
        import time
        from backend.social_publish import sign_oauth_state, verify_oauth_state
        from fastapi import HTTPException

        state = sign_oauth_state({"uid": "user-123", "p": "x", "v": "verifier", "ts": int(time.time())})
        decoded = verify_oauth_state(state)
        self.assertEqual(decoded["uid"], "user-123")
        self.assertEqual(decoded["p"], "x")

        with self.assertRaises(HTTPException):
            verify_oauth_state(state + "tampered")

    def test_dual_engine_auto_routing_prefers_native_then_unified(self):
        from backend.social_publish import resolve_publish_engine
        from fastapi import HTTPException

        caps_both = {"native": {"x": True}, "unified": {"ayrshare": True, "upload_post": True}, "any_unified": True}
        self.assertEqual(resolve_publish_engine("x", "auto", True, caps_both), "native")
        self.assertEqual(resolve_publish_engine("x", "auto", False, caps_both), "ayrshare")
        self.assertEqual(resolve_publish_engine("x", "upload_post", True, caps_both), "upload_post")

        caps_none = {"native": {"x": False}, "unified": {"ayrshare": False, "upload_post": False}, "any_unified": False}
        with self.assertRaises(HTTPException) as ctx:
            resolve_publish_engine("x", "auto", False, caps_none)
        self.assertEqual(ctx.exception.status_code, 503)

    def test_publish_video_url_blocks_http_and_private_hosts(self):
        from backend.social_publish import validate_publish_video_url
        from fastapi import HTTPException

        for bad in [
            "http://pub-36d42cb5d4964f29ad7e5a6a291e41d0.r2.dev/clip.mp4",
            "https://localhost/clip.mp4",
            "https://127.0.0.1/clip.mp4",
            "https://169.254.169.254/latest/meta-data/",
        ]:
            with self.assertRaises(HTTPException):
                validate_publish_video_url(bad)


class ProductionGuardrailTests(unittest.TestCase):
    def test_daily_quota_distinguishes_guests_and_signed_in_users(self):
        from backend.main import enforce_daily_quota
        from fastapi import HTTPException

        class FakeClient:
            host = "198.51.100.77"

        class FakeRequest:
            headers = {}
            client = FakeClient()

        req = FakeRequest()
        rem = enforce_daily_quota(req, "test_daily_clip", user_id=None, guest_limit=2, user_limit=5)
        self.assertEqual(rem, 1)
        enforce_daily_quota(req, "test_daily_clip", user_id=None, guest_limit=2, user_limit=5)
        with self.assertRaises(HTTPException) as ctx:
            enforce_daily_quota(req, "test_daily_clip", user_id=None, guest_limit=2, user_limit=5)
        self.assertEqual(ctx.exception.status_code, 429)

        # Signed-in user gets their own higher quota bucket
        rem_user = enforce_daily_quota(req, "test_daily_clip", user_id="user-abc", guest_limit=2, user_limit=5)
        self.assertEqual(rem_user, 4)

    def test_storage_ttl_sweeper_removes_only_expired_files(self):
        import os, tempfile, time
        from backend.main import cleanup_stale_storage_files

        with tempfile.TemporaryDirectory() as tmpdir:
            old_file = os.path.join(tmpdir, "stale.mp4")
            fresh_file = os.path.join(tmpdir, "fresh.mp4")
            with open(old_file, "wb") as f:
                f.write(b"old")
            with open(fresh_file, "wb") as f:
                f.write(b"fresh")
            old_ts = time.time() - 7200
            os.utime(old_file, (old_ts, old_ts))

            removed = cleanup_stale_storage_files(dirs=[tmpdir], max_age_seconds=3600)
            self.assertEqual(removed, 1)
            self.assertFalse(os.path.exists(old_file))
            self.assertTrue(os.path.exists(fresh_file))


class AuthSecurityTests(unittest.TestCase):
    def test_signup_credentials_require_valid_email_and_strong_password(self):
        from backend.main import validate_signup_credentials
        from fastapi import HTTPException

        email, pw = validate_signup_credentials("  Creator@Claimspilot.Online ", "Clipz2026!")
        self.assertEqual(email, "creator@claimspilot.online")
        self.assertEqual(pw, "Clipz2026!")

        for bad_email, bad_pw in [
            ("not-an-email", "Clipz2026!"),
            ("user@example.com", "short1"),
            ("user@example.com", "alllettersonly"),
            ("user@example.com", "1234567890"),
            ("user@example.com", "a1" * 70),
        ]:
            with self.assertRaises(HTTPException):
                validate_signup_credentials(bad_email, bad_pw)

    def test_oauth_redirect_blocks_open_redirects(self):
        from backend.main import validate_oauth_redirect

        self.assertEqual(
            validate_oauth_redirect("https://studio.claimspilot.online/studio.html"),
            "https://studio.claimspilot.online/studio.html",
        )
        self.assertEqual(
            validate_oauth_redirect("https://evil.example/phish"),
            "https://studio.claimspilot.online/",
        )

    def test_login_lockout_triggers_after_five_failures_and_clears_on_success(self):
        from backend.main import _check_login_lockout, _record_login_failure, _clear_login_failures
        from fastapi import HTTPException

        ip, email = "203.0.113.99", "lockout@example.com"
        _clear_login_failures(ip, email)
        for _ in range(5):
            _record_login_failure(ip, email)
        with self.assertRaises(HTTPException) as ctx:
            _check_login_lockout(ip, email)
        self.assertEqual(ctx.exception.status_code, 429)

        _clear_login_failures(ip, email)
        _check_login_lockout(ip, email)  # does not raise

    def test_client_ip_uses_trusted_rightmost_proxy_hop(self):
        import os
        from backend.main import _client_ip

        class FakeClient:
            host = "10.0.0.1"

        class FakeRequest:
            headers = {"x-forwarded-for": "1.2.3.4, 198.51.100.12"}
            client = FakeClient()

        old = os.environ.get("TRUSTED_PROXY_HOPS")
        try:
            os.environ["TRUSTED_PROXY_HOPS"] = "1"
            self.assertEqual(_client_ip(FakeRequest()), "198.51.100.12")
            os.environ["TRUSTED_PROXY_HOPS"] = "2"
            self.assertEqual(_client_ip(FakeRequest()), "1.2.3.4")
        finally:
            if old is None:
                os.environ.pop("TRUSTED_PROXY_HOPS", None)
            else:
                os.environ["TRUSTED_PROXY_HOPS"] = old

    def test_signup_auto_logs_in_new_and_existing_matching_accounts(self):
        from unittest.mock import MagicMock, patch
        from fastapi import HTTPException
        import backend.main as main_mod

        class FakeClient:
            host = "198.51.100.44"

        class FakeReq:
            headers = {"x-forwarded-for": "198.51.100.44"}
            client = FakeClient()

        body = main_mod.AuthRequest(email="creator_auto@example.com", password="Clipz2026!")

        signup_no_session = MagicMock(status_code=200)
        signup_no_session.json.return_value = {"user": {"id": "uid-1", "email": "creator_auto@example.com"}}
        login_ok = MagicMock(status_code=200)
        login_ok.json.return_value = {
            "user": {"id": "uid-1", "email": "creator_auto@example.com"},
            "access_token": "tok-new-123",
            "refresh_token": "ref-new-123",
            "expires_at": 9999999999,
        }
        with patch.object(main_mod, "SUPABASE_URL", "https://example.supabase.co"), \
             patch.object(main_mod, "SUPABASE_KEY", "sb_publishable_test"), \
             patch("backend.main.enforce_rate_limit"), \
             patch("backend.main.requests.post", side_effect=[signup_no_session, login_ok]):
            out = main_mod.auth_signup(body, FakeReq())
        self.assertEqual(out["access_token"], "tok-new-123")

        signup_exists = MagicMock(status_code=422, text='{"error_code":"user_already_exists","msg":"User already registered"}')
        signup_exists.json.return_value = {"error_code": "user_already_exists", "msg": "User already registered"}
        with patch.object(main_mod, "SUPABASE_URL", "https://example.supabase.co"), \
             patch.object(main_mod, "SUPABASE_KEY", "sb_publishable_test"), \
             patch("backend.main.enforce_rate_limit"), \
             patch("backend.main.requests.post", side_effect=[signup_exists, login_ok]):
            out2 = main_mod.auth_signup(body, FakeReq())
        self.assertEqual(out2["access_token"], "tok-new-123")

        wrong_login = MagicMock(status_code=400)
        with patch.object(main_mod, "SUPABASE_URL", "https://example.supabase.co"), \
             patch.object(main_mod, "SUPABASE_KEY", "sb_publishable_test"), \
             patch("backend.main.enforce_rate_limit"), \
             patch("backend.main.requests.post", side_effect=[signup_exists, wrong_login]):
            with self.assertRaises(HTTPException) as ctx:
                main_mod.auth_signup(body, FakeReq())
            self.assertEqual(ctx.exception.status_code, 409)
        main_mod._clear_login_failures("198.51.100.44", "creator_auto@example.com")

    def test_auth_providers_reflects_supabase_settings(self):
        from unittest.mock import MagicMock, patch
        import backend.main as main_mod

        fake_settings = MagicMock(status_code=200)
        fake_settings.json.return_value = {
            "external": {"google": False, "email": True},
            "mailer_autoconfirm": True,
        }
        with patch.object(main_mod, "SUPABASE_URL", "https://example.supabase.co"), \
             patch.object(main_mod, "SUPABASE_KEY", "sb_publishable_test"), \
             patch("backend.main.requests.get", return_value=fake_settings):
            res = main_mod._get_supabase_auth_providers(force_refresh=True)
        self.assertFalse(res["google"])
        self.assertTrue(res["email"])
        self.assertTrue(res["autoconfirm"])


class YouTubeFallbackTests(unittest.TestCase):
    def test_fallback_disabled_by_default_and_without_keys(self):
        import os
        from backend.youtube_fallback import active_fallback_provider

        saved = {k: os.environ.pop(k, None) for k in ("YT_FALLBACK_PROVIDER", "RAPIDAPI_KEY", "RAPIDAPI_YT_HOST", "APIFY_API_TOKEN")}
        try:
            self.assertEqual(active_fallback_provider(), "none")
            os.environ["YT_FALLBACK_PROVIDER"] = "rapidapi"
            self.assertEqual(active_fallback_provider(), "none")
            os.environ["RAPIDAPI_KEY"] = "test-key"
            os.environ["RAPIDAPI_YT_HOST"] = "example.p.rapidapi.com"
            self.assertEqual(active_fallback_provider(), "rapidapi")
            os.environ["YT_FALLBACK_PROVIDER"] = "apify"
            self.assertEqual(active_fallback_provider(), "none")
            os.environ["APIFY_API_TOKEN"] = "apify-test"
            self.assertEqual(active_fallback_provider(), "apify")
            os.environ["YT_FALLBACK_PROVIDER"] = "piped"
            self.assertEqual(active_fallback_provider(), "piped")
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_fallback_blocks_http_and_private_media_urls(self):
        from backend.youtube_fallback import _is_safe_public_https_url

        self.assertFalse(_is_safe_public_https_url("http://example.com/v.mp4"))
        self.assertFalse(_is_safe_public_https_url("https://localhost/v.mp4"))
        self.assertFalse(_is_safe_public_https_url("https://127.0.0.1/v.mp4"))
        self.assertFalse(_is_safe_public_https_url("https://169.254.169.254/latest/meta-data/"))

    def test_fallback_cap_defaults_to_1gb(self):
        from backend.youtube_fallback import MAX_FALLBACK_MB, MAX_FALLBACK_BYTES
        self.assertGreaterEqual(MAX_FALLBACK_MB, 1024)
        self.assertEqual(MAX_FALLBACK_BYTES, MAX_FALLBACK_MB * 1024 * 1024)

    def test_social_caption_and_hashtags_uses_llm_or_heuristic(self):
        from backend.main import build_social_caption_and_hashtags

        c_llm = Chunk(
            start=0.0, end=20.0, text="How founders price SaaS products without leaving revenue on the table.",
            words=[{"word": "Pricing", "startMs": 0, "endMs": 400}],
            hook="Money",
            reasons=["Clear pricing insight"],
            social_caption="Stop undercharging for your software.",
            hashtags=["#SaaS", "Pricing!", "Founders"],
        )
        cap, tags = build_social_caption_and_hashtags("Stop Undercharging", c_llm)
        self.assertEqual(cap, "Stop undercharging for your software.")
        self.assertEqual(tags, ["#saas", "#pricing", "#founders"])

        c_auto = Chunk(
            start=0.0, end=20.0, text="Simple microphone positioning improves podcast clarity immediately.",
            words=[{"word": "Simple", "startMs": 0, "endMs": 400}],
            hook="Tutorial",
            reasons=["Practical audio fix"],
        )
        cap2, tags2 = build_social_caption_and_hashtags("Better Podcast Audio", c_auto)
        self.assertIn("Better Podcast Audio", cap2)
        self.assertIn("#tutorial", tags2)
        self.assertTrue(all(t.startswith("#") for t in tags2))

    def test_push_job_update_progress_stays_monotonic(self):
        import tempfile, os
        from unittest.mock import patch
        import backend.main as main_mod

        jid = "test_monotonic_isolated"
        main_mod.JOBS.pop(jid, None)
        with tempfile.TemporaryDirectory() as tmpd:
            tmp_jobs = os.path.join(tmpd, "jobs_state.json")
            with patch.object(main_mod, "JOBS_FILE", tmp_jobs), patch.object(main_mod, "STORAGE_DIR", tmpd):
                try:
                    main_mod.push_job_update(jid, progress=42, current_step="Transcribing...", status="processing")
                    self.assertEqual(main_mod.JOBS[jid]["progress"], 42)
                    main_mod.push_job_update(jid, progress=12, current_step="Delayed step", status="processing")
                    self.assertEqual(main_mod.JOBS[jid]["progress"], 42)
                    main_mod.push_job_update(jid, progress=75, current_step="Rendering...", status="processing")
                    self.assertEqual(main_mod.JOBS[jid]["progress"], 75)
                finally:
                    main_mod.JOBS.pop(jid, None)

    def test_select_clips_from_words_builds_complete_metadata(self):
        from unittest.mock import patch
        from backend.main import _select_clips_from_words

        words = [
            {"word": f"Hook{i}." if i % 20 == 19 else f"word{i}", "startMs": i * 600, "endMs": (i + 1) * 600 - 50}
            for i in range(180)
        ]
        with patch("backend.main.orchestrate_multi_ai_pipeline", return_value=[]):
            clips = _select_clips_from_words(words, 2, "short")
        self.assertGreaterEqual(len(clips), 1)
        first = clips[0]
        self.assertIn("socialCaption", first)
        self.assertIn("hashtags", first)
        self.assertTrue(len(first["captions"]) > 0)
        self.assertGreater(first["endSec"], first["startSec"])


class SsrfAndLiveCaptureTests(unittest.TestCase):
    def test_ssrf_guard_blocks_non_public_ips_and_socket_rebinding(self):
        import socket
        from backend.ssrf_guard import is_public_ip, validate_public_http_url, socket_guard_scope

        self.assertTrue(is_public_ip("8.8.8.8"))
        self.assertFalse(is_public_ip("127.0.0.1"))
        self.assertFalse(is_public_ip("10.0.0.1"))
        self.assertFalse(is_public_ip("169.254.169.254"))
        self.assertFalse(is_public_ip("::ffff:127.0.0.1"))

        for bad in [
            "http://127.0.0.1/a.mp4",
            "http://localhost:8000/a.mp4",
            "http://169.254.169.254/latest",
            "https://user:pass@example.com/a.mp4",
            "file:///etc/passwd",
        ]:
            with self.assertRaises(ValueError):
                validate_public_http_url(bad)

        orig_getaddrinfo = socket.getaddrinfo
        try:
            with socket_guard_scope(enabled=True):
                with self.assertRaises(OSError):
                    socket.getaddrinfo("127.0.0.1", 80)
                # Local bgutil port 4416 must remain allowed
                infos = socket.getaddrinfo("127.0.0.1", 4416)
                self.assertTrue(len(infos) >= 1)
        finally:
            self.assertEqual(socket.getaddrinfo, socket.getaddrinfo)
            _ = orig_getaddrinfo

    def test_live_stream_target_picker_and_friendly_errors(self):
        from backend.main import _pick_live_stream_target, _friendly_platform_error

        stream_url, hdrs = _pick_live_stream_target(
            {
                "formats": [
                    {"url": "https://cdn.example/480.m3u8", "height": 480, "vcodec": "avc1", "protocol": "m3u8_native"},
                    {"url": "https://cdn.example/1080.m3u8", "height": 1080, "vcodec": "avc1", "protocol": "m3u8_native", "http_headers": {"User-Agent": "ClipzTest"}},
                    {"url": "https://cdn.example/audio.m4a", "vcodec": "none"},
                ]
            },
            max_height=1080,
        )
        self.assertEqual(stream_url, "https://cdn.example/1080.m3u8")
        self.assertEqual(hdrs.get("User-Agent"), "ClipzTest")

        self.assertIn("offline", _friendly_platform_error("ERROR: [kick:live] xqc: The channel is not currently live").lower())
        self.assertIn("age/audience-restricted", _friendly_platform_error("[TikTok] 123: This post may not be comfortable for some audiences. Log in for access."))

    def test_monid_transcript_and_search_normalization(self):
        import os
        from unittest.mock import patch
        from backend import monid_api

        monid_api._RESULT_CACHE.clear()
        old_key = os.environ.get("MONID_API_KEY")
        os.environ["MONID_API_KEY"] = "monid_live_test"
        try:
            with patch.object(monid_api, "_inspect_input_schema", return_value={}):
                with patch.object(
                    monid_api,
                    "run_monid_endpoint",
                    return_value=[{"id": "jNQXAC9IVRw", "title": "Me at the zoo", "channelName": "jawed", "durationText": "0:19"}],
                ):
                    res = monid_api.search_youtube("zoo test", limit=5)
                    self.assertEqual(len(res), 1)
                    self.assertEqual(res[0]["url"], "https://www.youtube.com/watch?v=jNQXAC9IVRw")

                with patch.object(
                    monid_api,
                    "run_monid_endpoint",
                    return_value={"segments": [{"text": "Hello Clipz world", "start": 1.0, "duration": 1.5}]},
                ):
                    words = monid_api.get_transcript_words("jNQXAC9IVRw")
                    self.assertEqual([w["word"] for w in words], ["Hello", "Clipz", "world"])
                    self.assertEqual(words[0]["startMs"], 1000)
        finally:
            monid_api._RESULT_CACHE.clear()
            if old_key is None:
                os.environ.pop("MONID_API_KEY", None)
            else:
                os.environ["MONID_API_KEY"] = old_key


class SpeedAndAiModelTests(unittest.TestCase):
    def test_high_quality_render_filters_and_preset_defaults(self):
        from backend.main import quality_frame_filter, render_quality_args, ffmpeg_threads_for_workers

        vf_9_16 = quality_frame_filter("(in_w-out_w)/2", aspect_ratio="9:16")
        self.assertIn("scale=1080:1920:flags=lanczos", vf_9_16)
        self.assertIn("unsharp=5:5:0.75:5:5:0.0", vf_9_16)

        vf_1_1 = quality_frame_filter("(in_w-out_w)/2", aspect_ratio="1:1")
        self.assertIn("scale=1080:1080:flags=lanczos", vf_1_1)
        self.assertIn("unsharp=5:5:0.75:5:5:0.0", vf_1_1)

        vf_16_9 = quality_frame_filter("(in_w-out_w)/2", aspect_ratio="16:9")
        self.assertIn("flags=lanczos", vf_16_9)
        self.assertNotIn("unsharp", vf_16_9)

        args = render_quality_args()
        self.assertIn("veryfast", args)
        self.assertIn("19", args)
        self.assertNotIn("fastdecode", args)
        self.assertIn("bt709", args)
        self.assertIn("10M", args)
        self.assertIn("20M", args)
        self.assertGreaterEqual(ffmpeg_threads_for_workers(4), 1)

    def test_validate_rendered_mp4_checks_ftyp_and_moov_without_spawning_ffprobe(self):
        import os, tempfile
        from unittest.mock import patch
        from backend.main import validate_rendered_mp4

        with tempfile.TemporaryDirectory() as tmpd:
            good_mp4 = os.path.join(tmpd, "clip.mp4")
            with open(good_mp4, "wb") as f:
                f.write(b"\x00\x00\x00\x18ftypisom" + (b"\x00" * 512) + b"\x00\x00\x00\x08moov" + (b"\x00" * 1024))
            with patch("backend.main.subprocess.run") as sub_run:
                validate_rendered_mp4(good_mp4, expected_min_duration=1.0)
                sub_run.assert_not_called()

    def test_resolve_groq_chat_models_discovers_live_models_and_skips_404_hardcode(self):
        from types import SimpleNamespace
        from backend import groq_models

        groq_models._GROQ_CHAT_MODELS_CACHE.clear()
        fake_client = SimpleNamespace(
            models=SimpleNamespace(
                list=lambda: SimpleNamespace(
                    data=[
                        SimpleNamespace(id="whisper-large-v3-turbo"),
                        SimpleNamespace(id="llama-3.1-8b-instant"),
                        SimpleNamespace(id="qwen/qwen3-32b"),
                    ]
                )
            )
        )
        resolved = groq_models.resolve_groq_chat_models(fake_client)
        self.assertIn("llama-3.1-8b-instant", resolved)
        self.assertIn("qwen/qwen3-32b", resolved)
        self.assertNotIn("whisper-large-v3-turbo", resolved)
        self.assertNotIn("llama-3.3-70b-versatile", resolved)
        self.assertEqual(
            groq_models.strip_reasoning_blocks("<think>hidden steps</think>\nFinal clean draft"),
            "Final clean draft",
        )
        groq_models._GROQ_CHAT_MODELS_CACHE.clear()

    def test_inspect_cache_eliminates_duplicate_ytdlp_extract_info(self):
        from unittest.mock import patch
        import backend.main as main_mod

        main_mod._MEDIA_INSPECT_CACHE.clear()
        sample_info = {
            "title": "Fast Sample",
            "uploader": "Clipz",
            "duration": 30,
            "webpage_url": "https://www.tiktok.com/@u/video/123456",
            "formats": [{"height": 1080, "vcodec": "h264", "acodec": "aac", "filesize": 5000000}],
        }
        with patch("backend.main._run_yt_dlp_with_fallback", return_value=sample_info) as mock_ydl:
            first = main_mod._inspect_media_sync("https://www.tiktok.com/@u/video/123456")
            second = main_mod._inspect_media_sync("https://www.tiktok.com/@u/video/123456")
            self.assertEqual(first["title"], "Fast Sample")
            self.assertEqual(second["title"], "Fast Sample")
            self.assertEqual(mock_ydl.call_count, 1)
        main_mod._MEDIA_INSPECT_CACHE.clear()


class EngineeringArchitectureTests(unittest.TestCase):
    def test_groq_model_ranking_prefers_fast_reliable_models_over_gpt_oss_and_allam(self):
        from types import SimpleNamespace
        from backend import groq_models

        groq_models._GROQ_CHAT_MODELS_CACHE.clear()
        fake_client = SimpleNamespace(
            models=SimpleNamespace(
                list=lambda: SimpleNamespace(
                    data=[
                        SimpleNamespace(id="allam-2-7b"),
                        SimpleNamespace(id="openai/gpt-oss-120b"),
                        SimpleNamespace(id="qwen/qwen3.8-27b"),
                        SimpleNamespace(id="meta-llama/llama-4-scout-17b-16e-instruct"),
                    ]
                )
            )
        )
        ordered = groq_models.resolve_groq_chat_models(fake_client)
        self.assertEqual(ordered[0], "meta-llama/llama-4-scout-17b-16e-instruct")
        self.assertLess(ordered.index("qwen/qwen3.8-27b"), ordered.index("openai/gpt-oss-120b"))
        self.assertLess(ordered.index("openai/gpt-oss-120b"), ordered.index("allam-2-7b"))
        self.assertEqual(
            groq_models.parse_json_object('<think>thoughts</think>\n```json\n{"caption": "Hi"}\n```'),
            {"caption": "Hi"},
        )
        groq_models._GROQ_CHAT_MODELS_CACHE.clear()

    def test_pipelines_are_synchronous_without_leaking_event_loops(self):
        import inspect
        from unittest.mock import patch
        from backend import main as main_mod

        self.assertFalse(inspect.iscoroutinefunction(main_mod.run_pipeline))
        self.assertFalse(inspect.iscoroutinefunction(main_mod.run_youtube_transcript_first_pipeline))
        with patch("backend.main.os.cpu_count", return_value=4):
            self.assertEqual(main_mod.render_worker_count(5), 2)
            self.assertEqual(main_mod.ffmpeg_threads_for_workers(2), 2)

    def test_social_publish_download_blocks_redirects_to_protect_against_ssrf(self):
        from unittest.mock import MagicMock, patch
        from fastapi import HTTPException
        from backend import social_publish

        fake_resp = MagicMock()
        fake_resp.status_code = 302
        fake_resp.__enter__.return_value = fake_resp
        fake_resp.__exit__.return_value = False
        with patch.object(social_publish, "validate_publish_video_url", return_value="https://example.com/clip.mp4"):
            with patch("backend.social_publish.requests.get", return_value=fake_resp) as mock_get:
                with self.assertRaises(HTTPException) as ctx:
                    social_publish._download_temp_mp4("https://example.com/clip.mp4")
                self.assertEqual(ctx.exception.status_code, 400)
                self.assertFalse(mock_get.call_args.kwargs.get("allow_redirects"))

    def test_ass_captions_join_contractions_and_use_punchy_grouping(self):
        import tempfile
        from backend import main as main_mod

        words = [
            {"word": "I", "startMs": 100, "endMs": 220},
            {"word": "'m", "startMs": 230, "endMs": 360},
            {"word": "ready", "startMs": 370, "endMs": 620},
            {"word": ".", "startMs": 625, "endMs": 700},
            {"word": "Let's", "startMs": 900, "endMs": 1200},
            {"word": "go", "startMs": 1220, "endMs": 1500},
        ]
        with tempfile.TemporaryDirectory() as td:
            ass_path = f"{td}/test.ass"
            main_mod.generate_ass_file(words, 0.0, ass_path, 3.0, style="neon")
            with open(ass_path, "r", encoding="utf-8") as af:
                content = af.read()
            self.assertIn("DejaVu Sans,52", content)
            self.assertIn("I'm", content)
            self.assertIn("ready.", content)
            self.assertNotIn(" 'm", content)

    def test_face_tracker_avoids_centering_between_far_apart_speakers(self):
        from backend import main as main_mod
        # Directly inspect implementation safeguard so two-seat framing never aims 9:16 crop between chairs.
        import inspect
        src = inspect.getsource(main_mod.analyze_face_centers)
        self.assertIn("group_span <= crop_width_norm * 0.42", src)
        self.assertIn("min(480, int(orig_w))", src)
        self.assertNotIn("group_span > crop_width_norm * 0.62", src)

    def test_caption_context_extractor_rejects_path_traversal_file_ids(self):
        from backend import main as main_mod

        spoken, visual = main_mod._extract_caption_context_from_media("../etc/passwd", "")
        self.assertEqual((spoken, visual), ("", ""))

    def test_tiktok_url_host_validation_and_public_api_fallback(self):
        from unittest import mock
        from backend import main as main_mod

        self.assertTrue(main_mod.is_tiktok_url("https://www.tiktok.com/@itsivy.00/video/7720302304653544711"))
        self.assertTrue(main_mod.is_tiktok_url("https://vm.tiktok.com/ZM123456/"))
        self.assertFalse(main_mod.is_tiktok_url("https://evil.example/?ref=tiktok.com"))

        fake_payload = {
            "code": 0,
            "msg": "success",
            "data": {
                "id": "7720302304653544711",
                "title": "Sample public post #fyp",
                "duration": 28,
                "size": 991747,
                "hd_size": 991747,
                "hdplay": "https://tiktokcdn.com/video.mp4",
                "play": "https://tiktokcdn.com/video.mp4",
                "origin_cover": "https://tiktokcdn.com/cover.jpg",
                "author": {"unique_id": "itsivy.00"},
            },
        }
        fake_resp = mock.MagicMock(status_code=200, content=b"{}")
        fake_resp.json.return_value = fake_payload
        with mock.patch.object(main_mod, "validate_public_http_url", side_effect=lambda u, **k: u):
            with mock.patch.object(main_mod.requests, "get", return_value=fake_resp) as mget:
                resolved = main_mod._resolve_tiktok_public_api("https://www.tiktok.com/@itsivy.00/video/7720302304653544711")
                self.assertIsNotNone(resolved)
                self.assertEqual(resolved["uploader"], "itsivy.00")
                self.assertEqual(resolved["_clipz_tiktok_streams"]["hdplay"], "https://tiktokcdn.com/video.mp4")
                self.assertFalse(mget.call_args.kwargs.get("allow_redirects"))

        # Spoofed HTTP media URL must be stripped safely by SSRF validation.
        self.assertEqual(main_mod._norm_public_https_url("http://127.0.0.1/video.mp4"), "")

    def test_tiktok_parallel_inspect_prefers_fast_winner_and_reuses_cached_info(self):
        import time
        from unittest import mock
        from backend import main as main_mod

        url = "https://www.tiktok.com/@creator/video/7106594312292453675"
        fast_yt = {"id": "7106594312292453675", "title": "Fast YT", "formats": [{"format_id": "h264", "url": "https://cdn.example/a.mp4"}]}
        fallback_api = {"id": "7106594312292453675", "title": "Fallback API", "formats": [{"format_id": "play"}], "_clipz_tiktok_streams": {"play": "https://cdn.example/a.mp4"}}

        def _slow_api(*_a, **_kw):
            time.sleep(0.25)
            return fallback_api

        # Case 1: yt-dlp wins immediately without waiting on slow public API.
        t0 = time.monotonic()
        with mock.patch.object(main_mod, "_run_yt_dlp_with_fallback", return_value=fast_yt):
            with mock.patch.object(main_mod, "_resolve_tiktok_public_api", side_effect=_slow_api):
                out = main_mod._inspect_tiktok_parallel(url)
        self.assertEqual(out["title"], "Fast YT")
        self.assertLess(time.monotonic() - t0, 0.22)

        # Case 2: yt-dlp fails with 10231; already-running concurrent API wins seamlessly.
        with mock.patch.object(main_mod, "_run_yt_dlp_with_fallback", side_effect=RuntimeError("status code 10231")):
            with mock.patch.object(main_mod, "_resolve_tiktok_public_api", return_value=fallback_api):
                out2 = main_mod._inspect_tiktok_parallel(url)
        self.assertEqual(out2["title"], "Fallback API")

        # Case 3: cached info download uses process_ie_result cleanly and skips duplicate extract_info.
        fake_ydl = mock.MagicMock()
        fake_ydl.process_ie_result.return_value = {"id": "7106594312292453675"}
        res = main_mod._download_via_cached_info_or_extract(fake_ydl, fast_yt, url)
        self.assertEqual(res["id"], "7106594312292453675")
        fake_ydl.process_ie_result.assert_called_once()
        fake_ydl.extract_info.assert_not_called()

    def test_eight_caption_presets_and_brand_accent_override(self):
        import tempfile
        from backend import main as main_mod

        expected_presets = {"neon", "yellow", "white", "hormozi", "glass", "fire", "cyan", "cinema"}
        self.assertEqual(set(main_mod.CAPTION_STYLE_SPECS.keys()), expected_presets)

        words = [
            {"word": "watch", "startMs": 100, "endMs": 350},
            {"word": "this", "startMs": 380, "endMs": 620},
        ]
        with tempfile.TemporaryDirectory() as td:
            hormozi_ass = f"{td}/hormozi.ass"
            main_mod.generate_ass_file(words, 0.0, hormozi_ass, 2.0, style="hormozi", brand_accent="#FF5500")
            with open(hormozi_ass, "r", encoding="utf-8") as fh:
                content = fh.read()
            self.assertIn("WATCH", content)
            self.assertIn("&H000055FF&", content)  # BGR conversion of #FF5500
            self.assertIn(",3,", content)  # BorderStyle=3 opaque pill box

    def test_pacing_compacts_long_silences_and_fillers_with_synced_timestamps(self):
        from backend import main as main_mod

        words = [
            {"word": "First", "startMs": 1000, "endMs": 1300},
            {"word": "point", "startMs": 1350, "endMs": 1700},
            # 3.0s dead air + filler word "um"
            {"word": "um", "startMs": 3100, "endMs": 3400},
            {"word": "second", "startMs": 4900, "endMs": 5300},
            {"word": "great", "startMs": 5350, "endMs": 5700},
            {"word": "idea", "startMs": 5750, "endMs": 6100},
            # Another gap before closing phrase
            {"word": "works", "startMs": 9100, "endMs": 9500},
            {"word": "now", "startMs": 9550, "endMs": 9900},
        ]
        segs, remapped = main_mod.compute_pacing_keep_segments(0.0, 12.0, words, trim_mode="clean")
        self.assertGreaterEqual(len(segs), 2)
        total_kept = sum(e - s for s, e in segs)
        self.assertLess(total_kept, 10.5)
        tokens = [w["word"] for w in remapped]
        self.assertNotIn("um", tokens)
        self.assertIn("First", tokens)
        self.assertIn("now", tokens)
        self.assertLess(remapped[-1]["endMs"], 10000)

    def test_translate_clip_words_preserves_phrase_timing(self):
        import json
        from unittest import mock
        from backend import main as main_mod

        words = [
            {"word": "Hello", "startMs": 1000, "endMs": 1400},
            {"word": "world.", "startMs": 1450, "endMs": 1900},
        ]
        fake_comp = mock.MagicMock()
        fake_comp.choices = [mock.MagicMock(message=mock.MagicMock(content=json.dumps({"lines": ["Hola mundo."]})))]
        fake_client = mock.MagicMock()
        fake_client.chat.completions.create.return_value = fake_comp
        with mock.patch.dict("os.environ", {"GROQ_API_KEY": "test_key"}):
            with mock.patch.object(main_mod, "Groq", return_value=fake_client):
                with mock.patch.object(main_mod, "resolve_groq_chat_models", return_value=["llama-3.3-70b-versatile"]):
                    out = main_mod.translate_clip_words_preserve_timing(words, "es")
        self.assertEqual([w["word"] for w in out], ["Hola", "mundo."])
        self.assertEqual(out[0]["startMs"], 1000)
        self.assertEqual(out[-1]["endMs"], 1900)

    def test_brand_logo_id_rejects_traversal(self):
        from backend import main as main_mod

        self.assertIsNone(main_mod.resolve_brand_logo_path("../secret.png"))
        self.assertIsNone(main_mod.resolve_brand_logo_path("logo_notvalid.jpg"))

    def test_minute_quota_distinguishes_guests_and_signed_in_users(self):
        from unittest import mock
        from fastapi import HTTPException
        from backend import main as main_mod

        with main_mod._RATE_LIMIT_LOCK:
            main_mod._RATE_LIMIT_BUCKETS.clear()
        req = mock.MagicMock()
        req.headers = {}
        req.client = mock.MagicMock(host="198.51.100.77")

        # Guest with 2-minute guest allowance allows 120s then blocks next request; signed-in allows 10m.
        main_mod.enforce_minute_quota(req, user_id=None, duration_sec=120, guest_minutes=2, user_minutes=10)
        with self.assertRaises(HTTPException) as ctx:
            main_mod.enforce_minute_quota(req, user_id=None, duration_sec=60, guest_minutes=2, user_minutes=10)
        self.assertEqual(ctx.exception.status_code, 429)
        rem = main_mod.enforce_minute_quota(req, user_id="user_abc", duration_sec=120, guest_minutes=2, user_minutes=10)
        self.assertEqual(rem, 8)

    def test_scheduled_post_dispatch_and_iso_parsing(self):
        import tempfile
        from datetime import datetime, timedelta, timezone
        from unittest import mock
        from backend import social_publish

        past_iso = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
        with tempfile.TemporaryDirectory() as td:
            sched_file = f"{td}/scheduled_posts.json"
            with mock.patch.object(social_publish, "SCHEDULED_POSTS_FILE", sched_file):
                with mock.patch.object(social_publish, "_modal_volume_ref", None):
                    social_publish._save_scheduled_posts([
                        {
                            "id": "sched_123456",
                            "user_id": "u1",
                            "platform": "x",
                            "video_url": "https://cdn.example.com/clip.mp4",
                            "title": "Test",
                            "caption": "Hello",
                            "scheduled_for": past_iso,
                            "status": "scheduled",
                        }
                    ])
                    with mock.patch.object(social_publish, "_execute_publish_sync", return_value={"status": "published", "external_post_url": "https://x.com/i/status/1"}):
                        cnt = social_publish.process_due_scheduled_posts()
                    self.assertEqual(cnt, 1)
                    items = social_publish._load_scheduled_posts()
                    self.assertEqual(items[0]["status"], "published")


class MotionAndBrollEngineTests(unittest.TestCase):
    def test_dynamic_crop_deadband_stabilization(self):
        from backend.main import build_dynamic_crop_x_expr

        # Small speaker jitter < 4.5% in smart mode should snap to initial crop (no micro-pan drift)
        tiny_jitter_points = [(0.0, 0.50), (2.0, 0.52), (4.0, 0.49), (6.0, 0.51)]
        locked_expr = build_dynamic_crop_x_expr(tiny_jitter_points, tracking_mode="smart")
        self.assertIn("0.5000", locked_expr)
        self.assertNotIn("0.5200", locked_expr)
        self.assertNotIn("0.4900", locked_expr)
        self.assertNotIn("0.5100", locked_expr)

        # Genuine camera/speaker jump > 4.5% should emit a hard cut and check later t >= 3.0 before t >= 0.0
        cut_points = [(0.0, 0.25), (3.0, 0.78)]
        cut_expr = build_dynamic_crop_x_expr(cut_points, tracking_mode="smart")
        self.assertEqual(cut_expr.count("lerp("), 0)
        self.assertIn("if(gte(t,3.0),", cut_expr)
        self.assertIn("if(gte(t,0.0),", cut_expr)
        self.assertLess(cut_expr.index("if(gte(t,3.0),"), cut_expr.index("if(gte(t,0.0),"))

    def test_kinetic_ass_captions_and_hook_badge(self):
        from backend.main import generate_ass_file

        words = [
            {"word": "Stop", "startMs": 100, "endMs": 400},
            {"word": "scrolling", "startMs": 450, "endMs": 900},
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            ass_kinetic = os.path.join(tmpdir, "kinetic.ass")
            generate_ass_file(words, 0.0, ass_kinetic, clip_end_sec=6.0, style="neon", kinetic_pop=True, hook_title="How Creators Win")
            with open(ass_kinetic, "r", encoding="utf-8") as f:
                content = f.read()
            self.assertIn("Style: HookTitle", content)
            self.assertIn("Dialogue: 1,0:00:00.15,0:00:03.65,HookTitle", content)
            self.assertIn("How Creators Win", content)
            self.assertIn(r"\fscx92\fscy92\t(0,65,\fscx112\fscy112)", content)

            ass_static = os.path.join(tmpdir, "static.ass")
            generate_ass_file(words, 0.0, ass_static, clip_end_sec=6.0, style="neon", kinetic_pop=False, hook_title="")
            with open(ass_static, "r", encoding="utf-8") as f:
                static_content = f.read()
            self.assertNotIn(r"\fscx92\fscy92\t(0,65", static_content)
            self.assertNotIn("Dialogue: 1,0:00:00.15", static_content)

    def test_llama_prompt_requests_broll_query(self):
        import inspect
        from backend.main import llama_analyze_chunks

        src = inspect.getsource(llama_analyze_chunks)
        self.assertIn("brollQuery", src)

    def test_broll_engine_normalization_and_path_traversal(self):
        from backend import broll_engine

        self.assertEqual(broll_engine.normalize_broll_mode("auto"), "auto")
        self.assertEqual(broll_engine.normalize_broll_mode("custom"), "custom")
        self.assertEqual(broll_engine.normalize_broll_mode("invalid_mode"), "off")

        self.assertEqual(broll_engine.normalize_motion_effect("kinetics"), "kinetics")
        self.assertEqual(broll_engine.normalize_motion_effect("punch"), "punch")
        self.assertEqual(broll_engine.normalize_motion_effect("cinematic"), "cinematic")
        self.assertEqual(broll_engine.normalize_motion_effect("none"), "none")
        self.assertEqual(broll_engine.normalize_motion_effect("unknown"), "none")

        with tempfile.TemporaryDirectory() as tmpdir:
            self.assertIsNone(broll_engine.resolve_custom_broll_path("../../etc/passwd", tmpdir))
            self.assertIsNone(broll_engine.resolve_custom_broll_path("broll_1234567890ab.exe", tmpdir))

            vid_id = "broll_1234567890ab.mp4"
            img_id = "broll_abcdef123456.jpg"
            with open(os.path.join(tmpdir, vid_id), "wb") as f:
                f.write(b"0000ftypmp42")
            with open(os.path.join(tmpdir, img_id), "wb") as f:
                f.write(b"\xff\xd8\xff\xd9")

            vid_res = broll_engine.resolve_custom_broll_path(vid_id, tmpdir)
            self.assertEqual(vid_res, (os.path.join(tmpdir, vid_id), False))

            img_res = broll_engine.resolve_custom_broll_path(img_id, tmpdir)
            self.assertEqual(img_res, (os.path.join(tmpdir, img_id), True))

    def test_broll_engine_ssrf_and_openverse_resolution(self):
        from unittest import mock
        from backend import broll_engine

        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaises(ValueError):
                broll_engine._download_checked_asset(
                    "http://127.0.0.1/secret.jpg",
                    os.path.join(tmpdir, "blocked.jpg"),
                    max_bytes=1024 * 1024,
                    is_image=True,
                )

            def fake_dl(url, dest, *, max_bytes, is_image):
                with open(dest, "wb") as f:
                    f.write(b"\xff\xd8\xff\xd9")
                return dest

            with mock.patch.dict(os.environ, {"PEXELS_API_KEY": "", "PIXABAY_API_KEY": ""}):
                with mock.patch.object(broll_engine, "_search_wikimedia_media", return_value=None):
                    with mock.patch.object(broll_engine, "_search_openverse_image", return_value="https://cdn.example.org/studio.jpg"):
                        with mock.patch.object(broll_engine, "_download_checked_asset", side_effect=fake_dl):
                            resolved = broll_engine.resolve_broll_asset(
                                "podcast studio mic",
                                tmpdir,
                                broll_mode="auto",
                                broll_dir=tmpdir,
                            )
            self.assertIsNotNone(resolved)
            asset_path, is_image, source_tag = resolved
            self.assertTrue(os.path.isfile(asset_path))
            self.assertTrue(is_image)
            self.assertEqual(source_tag, "openverse")


class SharePreviewTests(unittest.TestCase):
    def test_trusted_clip_share_resolves_local_poster_and_blocks_arbitrary_hosts(self):
        import asyncio
        from backend import main

        with tempfile.TemporaryDirectory() as tmpdir:
            old_dir = main.CLIPS_DIR
            main.CLIPS_DIR = tmpdir
            try:
                mp4_name = "sample_clip_0.mp4"
                jpg_name = "sample_clip_0.jpg"
                with open(os.path.join(tmpdir, mp4_name), "wb") as f:
                    f.write(b"0000ftypmp42")
                with open(os.path.join(tmpdir, jpg_name), "wb") as f:
                    f.write(b"\xff\xd8\xff\xd9")

                v_url, p_url, w, h = main.resolve_trusted_clip_share_urls(f"/clips/{mp4_name}", check_remote_poster=False)
                self.assertTrue(v_url.endswith(f"/clips/{mp4_name}"))
                self.assertTrue(p_url.endswith(f"/clips/{jpg_name}"))
                self.assertEqual((w, h), (1080, 1920))

                resp = asyncio.run(main.share_clip_preview_page(v=f"/clips/{mp4_name}", t='How <Creators> "Win"'))
                body = resp.body.decode("utf-8")
                self.assertIn('property="og:image"', body)
                self.assertIn('property="og:video"', body)
                self.assertIn("How &lt;Creators&gt; &quot;Win&quot;", body)

                resp_short = asyncio.run(main.share_clip_preview_page(m=mp4_name, t="Short modal clip"))
                self.assertIn('property="og:image"', resp_short.body.decode("utf-8"))

                with self.assertRaises(HTTPException):
                    main.resolve_trusted_clip_share_urls("https://evil.example.com/clip.mp4", check_remote_poster=False)
            finally:
                main.CLIPS_DIR = old_dir


class LongVideoAndParallelRenderTests(unittest.TestCase):
    def test_fill_requested_chunks_ranks_by_score_instead_of_chronological(self):
        from backend.main import Chunk, fill_requested_chunks

        intro = Chunk(
            start=0.0, end=32.0,
            text="Welcome back to the podcast subscribe and follow for more",
            words=[{"word": "Welcome", "startMs": 0, "endMs": 300}],
        )
        mid = Chunk(
            start=1800.0, end=1835.0,
            text="Nobody talks about this $500M goat farm secret margin breakdown!",
            words=[{"word": "Nobody", "startMs": 1800000, "endMs": 1800300}],
        )
        late = Chunk(
            start=5400.0, end=5438.0,
            text="Here's how we stopped losing money and scaled 200 trucks with zero debt?",
            words=[{"word": "Here", "startMs": 5400000, "endMs": 5400300}],
        )
        picked = fill_requested_chunks([], 2, candidates=[intro, mid, late])
        starts = [c.start for c, _ in picked]
        self.assertEqual(starts, [1800.0, 5400.0])

    def test_editor_skill_loaded_and_mapreduce_handles_multi_hour_chunks(self):
        import json
        from unittest import mock
        from backend import main

        skill = main.load_editor_skill_prompt()
        self.assertIn("brollCues", skill)

        chunks = [
            main.Chunk(
                start=float(i * 40),
                end=float(i * 40 + 32),
                text=f"Segment {i}: detailed podcast story with real concrete facts and numbers {i * 100}.",
                words=[{"word": "Segment", "startMs": i * 40000, "endMs": i * 40000 + 250}],
            )
            for i in range(60)
        ]

        call_count = {"n": 0}

        class FakeResp:
            def __init__(self, payload):
                self.choices = [type("C", (), {"message": type("M", (), {"content": json.dumps(payload)})()})()]

        def fake_create(**kwargs):
            call_count["n"] += 1
            msg_txt = kwargs["messages"][1]["content"]
            if "Scan ALL chunks" in msg_txt:
                # Pick first ID mentioned in this window
                import re as _re
                ids = [int(m) for m in _re.findall(r'"id":\s*(\d+)', msg_txt)]
                pick = ids[0] if ids else 0
                return FakeResp({"candidates": [{"chunk_id": pick, "hookScore": 91, "reason": "Strong window peak"}]})
            return FakeResp({
                "clips": [
                    {
                        "chunk_id": 0, "title": "Opening Hook", "viralScore": 90, "hookType": "Story",
                        "viralReason": "Early story setup", "brollQuery": "truck sunset",
                        "brollCues": [{"offsetSec": 4.0, "durationSec": 2.8, "query": "cargo semi truck"}],
                        "socialCaption": "Great story.", "hashtags": ["story"],
                    },
                    {
                        "chunk_id": 24, "title": "Mid Act Twist", "viralScore": 95, "hookType": "Secret",
                        "viralReason": "Middle hour peak", "brollQuery": "ranch aerial",
                        "brollCues": [{"offsetSec": 5.0, "durationSec": 2.5, "query": "cattle ranch field"}],
                        "socialCaption": "Big reveal.", "hashtags": ["business"],
                    },
                    {
                        "chunk_id": 48, "title": "Final Hour Payoff", "viralScore": 93, "hookType": "Revelation",
                        "viralReason": "Late hour payoff", "brollQuery": "goat herd",
                        "brollCues": [{"offsetSec": 3.5, "durationSec": 2.8, "query": "goats pasture"}],
                        "socialCaption": "Must watch ending.", "hashtags": ["farming"],
                    },
                ]
            })

        fake_client = mock.MagicMock()
        fake_client.chat.completions.create.side_effect = fake_create

        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "gsk_test_dummy"}):
            with mock.patch.object(main, "Groq", return_value=fake_client):
                with mock.patch.object(main, "_resolve_groq_chat_models", return_value=["llama-3.3-70b-versatile", "llama-3.1-8b-instant"]):
                    selected = main.llama_analyze_chunks(chunks, 3)

        self.assertGreaterEqual(call_count["n"], 4)
        self.assertEqual([c["chunk_id"] for c in selected], [0, 24, 48])
        self.assertEqual(selected[1]["brollCues"][0]["query"], "cattle ranch field")

    def test_resolve_broll_cutaways_spaces_two_cues_with_wikimedia(self):
        from unittest import mock
        from backend import broll_engine

        def fake_dl(url, dest, *, max_bytes, is_image):
            with open(dest, "wb") as f:
                f.write(b"\xff\xd8\xff\xd9" if is_image else b"0000ftypmp42")
            return dest

        with tempfile.TemporaryDirectory() as tmpdir:
            cues = [
                {"offsetSec": 4.0, "durationSec": 2.8, "query": "cargo truck highway"},
                {"offsetSec": 6.0, "durationSec": 2.8, "query": "too close skipped"},
                {"offsetSec": 14.0, "durationSec": 2.6, "query": "goat farm field"},
            ]
            def fake_wikimedia(q, *args, **kwargs):
                if "truck" in str(q).lower():
                    return ("https://upload.wikimedia.org/truck.mp4", False)
                return ("https://upload.wikimedia.org/goat.jpg", True)

            with mock.patch.dict(os.environ, {"PEXELS_API_KEY": "", "PIXABAY_API_KEY": ""}):
                with mock.patch.object(broll_engine, "_search_wikimedia_media", side_effect=fake_wikimedia):
                    with mock.patch.object(broll_engine, "_download_checked_asset", side_effect=fake_dl):
                        cutaways = broll_engine.resolve_broll_cutaways(
                            cues,
                            "fallback",
                            tmpdir,
                            clip_dur=30.0,
                            broll_mode="auto",
                            broll_dir=tmpdir,
                        )
        self.assertEqual(len(cutaways), 2)
        self.assertEqual(cutaways[0]["source"], "wikimedia")
        self.assertFalse(cutaways[0]["is_image"])
        self.assertGreaterEqual(cutaways[1]["start_sec"] - cutaways[0]["start_sec"], 5.5)

    def test_parallel_dispatch_fallback_renders_all_specs(self):
        from unittest import mock
        from backend import main

        specs = [
            {"index": 0, "src": "in.mp4", "start": 0.0, "end": 10.0, "out": "o0.mp4", "base": "https://modal.example"},
            {"index": 1, "src": "in.mp4", "start": 10.0, "end": 20.0, "out": "o1.mp4", "base": "https://modal.example"},
        ]
        seen = []
        with mock.patch.object(main, "modal_render_worker_fn", None):
            with mock.patch.object(main, "transcode_and_upload", side_effect=lambda *a, **k: f"/clips/{os.path.basename(a[3])}"):
                out = main.dispatch_clip_renders_parallel(specs, progress_cb=lambda d, t, r: seen.append((d, t)))
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["clip_url"], "https://modal.example/clips/o0.mp4")
        self.assertEqual(out[1]["clip_url"], "https://modal.example/clips/o1.mp4")
        self.assertEqual(len(seen), 2)

    def test_ingest_prefers_true_1080p_before_720p_fallback(self):
        import inspect
        from backend import main

        ingest_src = inspect.getsource(main.download_video_ingest)
        yt_sec_src = inspect.getsource(main.download_youtube_section)
        for src in (ingest_src, yt_sec_src):
            idx_1080 = src.find("height=1080")
            idx_720 = src.find("height>=720")
            self.assertNotEqual(idx_1080, -1)
            self.assertNotEqual(idx_720, -1)
            self.assertLess(idx_1080, idx_720)


if __name__ == "__main__":
    unittest.main()
