"""Unit tests for tool/update_releases.py without live network calls."""
import email.message
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import urllib.error


ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("update_releases", ROOT / "tool/update_releases.py")
update_releases = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(update_releases)


class _FakeResponse:
    def __init__(self, payload, status=200):
        self.status = status
        self._body = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _make_release(tag, published_at, repo, *, draft=False, body="notes", author=True):
    return {
        "tag_name": tag,
        "name": tag,
        "draft": draft,
        "published_at": published_at,
        "html_url": f"https://github.com/{repo}/releases/tag/{tag}",
        "author": (
            {
                "login": "bot",
                "avatar_url": "https://avatars.githubusercontent.com/u/1",
                "html_url": "https://github.com/bot",
            }
            if author
            else None
        ),
        "body": body,
        "assets": [
            {
                "name": f"app-{tag}-release.apk",
                "size": 10 * 1024 * 1024,
                "download_count": 7,
                "browser_download_url": f"https://github.com/{repo}/releases/download/{tag}/app.apk",
            }
        ],
    }


def _http_error(url, code, reason="Forbidden", headers=None):
    msg = email.message.Message()
    for key, value in (headers or {}).items():
        msg[key] = value
    return urllib.error.HTTPError(url, code, reason, msg, io.BytesIO(b"{}"))


class UpdateReleasesTest(unittest.TestCase):
    def test_fork_without_releases_falls_back_to_upstream(self):
        upstream_release = _make_release("v3.1.19", "2026-10-12T00:00:00Z", "liuchuancong/pure_live")
        seen_urls = []

        def fake_urlopen(req, timeout=30):
            seen_urls.append(req.full_url)
            if "/repos/xieemengxin/pure_live_danmu/releases" in req.full_url:
                return _FakeResponse([])
            if "/repos/liuchuancong/pure_live/releases" in req.full_url:
                return _FakeResponse([upstream_release])
            raise AssertionError(f"Unexpected URL: {req.full_url}")

        with tempfile.TemporaryDirectory() as tmpdir:
            output_path = os.path.join(tmpdir, "assets", "releases.json")
            with (
                mock.patch.object(update_releases, "REPOSITORY", "xieemengxin/pure_live_danmu"),
                mock.patch.object(update_releases, "UPSTREAM_REPOSITORY", "liuchuancong/pure_live"),
                mock.patch.object(update_releases, "OUTPUT_FILE", output_path),
                mock.patch.object(update_releases.urllib.request, "urlopen", side_effect=fake_urlopen),
            ):
                update_releases.main()

            written = json.loads(Path(output_path).read_text(encoding="utf-8"))
            self.assertEqual(len(written), 1)
            self.assertEqual(written[0]["version"], "3.1.19")
            self.assertEqual(written[0]["files"][0]["name"], "v3.1.19")
            self.assertEqual(len(seen_urls), 2)

    def test_fork_merges_upstream_skips_drafts_and_handles_null_fields(self):
        fork_releases = [
            _make_release("v3.2.0", "2026-12-01T00:00:00Z", "xieemengxin/pure_live_danmu", body=None, author=False),
            _make_release("v3.1.19", "2026-10-12T00:00:00Z", "xieemengxin/pure_live_danmu", draft=True),
        ]
        upstream_releases = [
            _make_release("v3.1.19", "2026-10-12T00:00:00Z", "liuchuancong/pure_live"),
            _make_release("v3.2.0", "2026-11-30T00:00:00Z", "liuchuancong/pure_live"),
        ]

        def fake_urlopen(req, timeout=30):
            if "/repos/xieemengxin/pure_live_danmu/releases" in req.full_url:
                return _FakeResponse(fork_releases)
            return _FakeResponse(upstream_releases)

        with tempfile.TemporaryDirectory() as tmpdir:
            output_path = os.path.join(tmpdir, "releases.json")
            with (
                mock.patch.object(update_releases, "REPOSITORY", "xieemengxin/pure_live_danmu"),
                mock.patch.object(update_releases, "UPSTREAM_REPOSITORY", "liuchuancong/pure_live"),
                mock.patch.object(update_releases, "OUTPUT_FILE", output_path),
                mock.patch.object(update_releases.urllib.request, "urlopen", side_effect=fake_urlopen),
            ):
                update_releases.main()

            written = json.loads(Path(output_path).read_text(encoding="utf-8"))
            self.assertEqual([item["version"] for item in written], ["3.2.0", "3.1.19"])
            self.assertIn("xieemengxin/pure_live_danmu", written[0]["github"])
            self.assertEqual(written[0]["changelog"], "")
            self.assertIsNone(written[0]["author"]["name"])
            self.assertIn("liuchuancong/pure_live", written[1]["github"])

    def test_upstream_retries_anonymously_when_scoped_token_gets_403(self):
        upstream_release = _make_release("v3.1.19", "2026-10-12T00:00:00Z", "liuchuancong/pure_live")
        auth_headers = []

        def fake_urlopen(req, timeout=30):
            auth = req.get_header("Authorization")
            auth_headers.append((req.full_url, auth))
            if "/repos/xieemengxin/pure_live_danmu/releases" in req.full_url:
                return _FakeResponse([])
            if auth is not None:
                raise _http_error(req.full_url, 403, headers={"X-RateLimit-Remaining": "999"})
            return _FakeResponse([upstream_release])

        with tempfile.TemporaryDirectory() as tmpdir:
            output_path = os.path.join(tmpdir, "releases.json")
            with (
                mock.patch.dict(os.environ, {"GITHUB_TOKEN": "dummy-actions-token"}, clear=False),
                mock.patch.object(update_releases, "REPOSITORY", "xieemengxin/pure_live_danmu"),
                mock.patch.object(update_releases, "UPSTREAM_REPOSITORY", "liuchuancong/pure_live"),
                mock.patch.object(update_releases, "OUTPUT_FILE", output_path),
                mock.patch.object(update_releases.urllib.request, "urlopen", side_effect=fake_urlopen),
            ):
                update_releases.main()

            written = json.loads(Path(output_path).read_text(encoding="utf-8"))
            self.assertEqual(len(written), 1)
            upstream_calls = [auth for url, auth in auth_headers if "liuchuancong/pure_live" in url]
            self.assertEqual(upstream_calls, ["Bearer dummy-actions-token", None])

    def test_rate_limited_403_does_not_fallback_and_exits(self):
        calls = 0

        def fake_urlopen(req, timeout=30):
            nonlocal calls
            calls += 1
            raise _http_error(req.full_url, 403, headers={"X-RateLimit-Remaining": "0"})

        with (
            mock.patch.dict(os.environ, {"GITHUB_TOKEN": "dummy-actions-token"}, clear=False),
            mock.patch.object(update_releases.urllib.request, "urlopen", side_effect=fake_urlopen),
        ):
            with self.assertRaises(SystemExit) as ctx:
                update_releases.fetch_data(
                    "https://api.github.com/repos/liuchuancong/pure_live/releases",
                    allow_anonymous_fallback=True,
                )
            self.assertEqual(ctx.exception.code, 1)
            self.assertEqual(calls, 1)

    def test_empty_merged_releases_still_exits_without_writing_empty_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            output_path = os.path.join(tmpdir, "releases.json")
            with (
                mock.patch.object(update_releases, "REPOSITORY", "xieemengxin/pure_live_danmu"),
                mock.patch.object(update_releases, "UPSTREAM_REPOSITORY", "liuchuancong/pure_live"),
                mock.patch.object(update_releases, "OUTPUT_FILE", output_path),
                mock.patch.object(
                    update_releases.urllib.request,
                    "urlopen",
                    return_value=_FakeResponse([]),
                ),
            ):
                with self.assertRaises(SystemExit) as ctx:
                    update_releases.main()
                self.assertEqual(ctx.exception.code, 1)
                self.assertFalse(Path(output_path).exists())


if __name__ == "__main__":
    unittest.main()
