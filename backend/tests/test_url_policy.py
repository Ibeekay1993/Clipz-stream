import socket
import unittest

from backend.url_policy import UnsafeDownloadURL, validate_storage_download_url


SUPABASE = "https://project-ref.supabase.co"


def public_dns(host, port, type):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", port))]


def private_dns(host, port, type):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]


class StorageDownloadURLTests(unittest.TestCase):
    def test_accepts_configured_supabase_storage_url(self):
        url = "https://project-ref.supabase.co/storage/v1/object/sign/clips/a.mp4?token=abc"
        result = validate_storage_download_url(url, SUPABASE, public_dns)
        self.assertEqual(result, url)

    def test_rejects_unrelated_host(self):
        with self.assertRaises(UnsafeDownloadURL):
            validate_storage_download_url("https://example.com/video.mp4", SUPABASE, public_dns)

    def test_rejects_plain_http(self):
        with self.assertRaises(UnsafeDownloadURL):
            validate_storage_download_url("http://project-ref.supabase.co/video.mp4", SUPABASE, public_dns)

    def test_rejects_private_dns_resolution(self):
        with self.assertRaises(UnsafeDownloadURL):
            validate_storage_download_url("https://project-ref.supabase.co/video.mp4", SUPABASE, private_dns)

    def test_rejects_userinfo_and_nonstandard_ports(self):
        with self.assertRaises(UnsafeDownloadURL):
            validate_storage_download_url("https://user:pass@project-ref.supabase.co/video.mp4", SUPABASE, public_dns)
        with self.assertRaises(UnsafeDownloadURL):
            validate_storage_download_url("https://project-ref.supabase.co:8443/video.mp4", SUPABASE, public_dns)

    def test_fails_closed_when_supabase_is_not_configured(self):
        with self.assertRaises(UnsafeDownloadURL):
            validate_storage_download_url("https://project-ref.supabase.co/video.mp4", None, public_dns)


if __name__ == "__main__":
    unittest.main()
