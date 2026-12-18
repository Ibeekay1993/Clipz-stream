import unittest
from fastapi import HTTPException

from backend.main import (
    Chunk,
    detect_media_platform,
    extract_youtube_id,
    fill_requested_chunks,
    is_youtube_url,
    normalize_youtube_url,
    semantic_chunks,
    validate_public_media_url,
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


if __name__ == "__main__":
    unittest.main()
