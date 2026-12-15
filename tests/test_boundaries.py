import asyncio
import io
import json
import tempfile
import tomllib
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

import httpx

import auth
import install
import media
import server
from api import DATA, Problem, YouTube
from video import Upload


class Setup(unittest.TestCase):
    def test_roundtrip_without_altering_other_configuration(self):
        original = '# preserve this\n[mcp_servers.another]\ncommand = "one"\n'
        first = install.render(original, False)
        management = install.render(first, True)
        self.assertTrue(management.startswith(original))
        self.assertEqual(install.render(management, True), management)
        self.assertEqual(install.render(management, False), first)
        self.assertEqual(
            tomllib.loads(install.render(management, False, remove=True)), tomllib.loads(original)
        )
        self.assertEqual(tomllib.loads(install.render(install.render("", True), False, remove=True)), {})
        entry = tomllib.loads(management)["mcp_servers"]["youtube"]
        self.assertEqual(entry["default_tools_approval_mode"], "writes")
        self.assertNotIn("env", entry)
        self.assertNotIn("client_secret", management)

    def test_conflict_and_concurrent_update(self):
        with self.assertRaises(Problem):
            install.render('[mcp_servers.youtube]\ncommand = "other"\n', True)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            install.save(path, "", install.render("", False))
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            path.write_text("# changed")
            with self.assertRaises(Problem):
                install.save(path, "", install.render("", True))
            self.assertEqual(path.read_text(), "# changed")

    def test_file_permissions_ambiguity_and_location(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)):
            directory = Path(tmp) / "youtube"
            directory.mkdir()
            client = directory / "client_secret.json"
            client.write_text(
                json.dumps(
                    {
                        "installed": {
                            "client_id": "test.apps.googleusercontent.com",
                            "client_secret": "example",
                        }
                    }
                )
            )
            client.chmod(0o644)
            with self.assertRaises(Problem):
                auth.desktop_client()
            auth.desktop_client(secure_file=True)
            self.assertEqual(client.stat().st_mode & 0o777, 0o600)
            self.assertTrue(auth.desktop_client())
            with patch.object(auth, "ROOT", directory.resolve()), self.assertRaises(Problem):
                auth.desktop_client()
            (directory / "client_secret2.json").symlink_to(client)
            with self.assertRaises(Problem):
                auth.desktop_client()

    def test_oauth_partial_grant_is_not_saved(self):
        with (
            patch.object(auth, "desktop_client", return_value={}),
            patch.object(auth, "receive_code", return_value=("code", "redirect")),
            patch.object(
                auth,
                "token_request",
                return_value={"refresh_token": "dummy", "scope": auth.SCOPE_PREFIX + "youtube.readonly"},
            ),
            patch.object(auth, "Keyring") as keychain,
            self.assertRaises(Problem),
        ):
            auth.login(True)
        keychain.assert_not_called()
        self.assertNotEqual(auth.service(True), auth.service(False))
        self.assertNotIn("youtube.force-ssl", auth.scopes(False))

    def test_pkce_state_and_loopback_without_network(self):
        captured = {}

        def fake_open(cmd, **kwargs):
            captured.update(parse_qs(urlsplit(cmd[1]).query))
            return type("Process", (), {"returncode": 0})()

        class TestHTTP:
            server_port = 32123

            def __init__(inner, address, handler):
                self.assertEqual(address, ("127.0.0.1", 0))
                inner.handler = handler
                inner.count = 0

            def __enter__(inner):
                return inner

            def __exit__(inner, *args):
                pass

            def handle_request(inner):
                inner.count += 1
                request = object.__new__(inner.handler)
                request.headers = {"Host": "127.0.0.1:32123"}
                state = "ignored" if inner.count == 1 else captured["state"][0]
                request.path = f"/?state={state}&code=number{inner.count}"
                request.respond = lambda status, message: self.assertEqual(
                    status, 400 if inner.count == 1 else 200
                )
                request.do_GET()
                if inner.count > 2:
                    self.fail("callback not accepted")

        with (
            patch.object(auth, "HTTPServer", TestHTTP),
            patch.object(auth.subprocess, "run", fake_open),
            redirect_stdout(io.StringIO()),
        ):
            code, uri = auth.receive_code({"client_id": "test"}, "v" * 64, auth.scopes(False))
        self.assertEqual(code, "number2")
        self.assertEqual(uri, "http://127.0.0.1:32123/")
        self.assertEqual(captured["code_challenge_method"], ["S256"])
        self.assertNotIn("code_verifier", captured)
        self.assertNotIn("client_secret", captured)


class Requests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.api = YouTube()
        self.addAsyncCleanup(self.api.http.aclose)

    async def test_no_mutations_in_default_catalog_or_transport(self):
        self.assertTrue(all(tool.annotations.readOnlyHint for tool in await server.mcp.list_tools()))
        with self.assertRaisesRegex(Problem, "Read-only"):
            await self.api.request("POST", DATA + "videos")

    async def test_concurrent_refresh_is_shared(self):
        with (
            patch.object(auth, "desktop_client", return_value={}),
            patch.object(auth, "get_token", return_value={"access_token": "fake"}) as refresh,
        ):
            values = await asyncio.gather(*(self.api.access() for _ in range(12)))
        refresh.assert_called_once()
        self.assertEqual(values, ["fake"] * 12)

    async def test_401_refreshes_get_once_but_does_not_repeat_writes(self):
        self.api.manage = True
        self.api.access = AsyncMock(return_value="fake")
        self.api.http.request = AsyncMock(
            side_effect=[httpx.Response(401), httpx.Response(200, json={"items": []}), httpx.Response(401)]
        )
        await self.api.data("videos")
        with self.assertRaisesRegex(Problem, "401"):
            await self.api.data("videos", method="PUT", body={})
        self.assertEqual(self.api.http.request.await_count, 3)

    async def test_network_and_service_errors_are_sanitized(self):
        self.api.manage = True
        self.api.access = AsyncMock(return_value="fake")
        self.api.http.request = AsyncMock(
            side_effect=[
                httpx.ReadTimeout("secret-value"),
                httpx.Response(503, json={"error": {"message": "secret-value"}}),
            ]
        )
        for _ in range(2):
            with self.assertRaises(Problem) as failure:
                await self.api.data("comments", method="POST")
            self.assertNotIn("secret-value", str(failure.exception))
            self.assertIn("before retrying", str(failure.exception))
        self.assertEqual(self.api.http.request.await_count, 2)


class Media(unittest.IsolatedAsyncioTestCase):
    def test_reject_arbitrary_and_linked_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "not-video.mp4"
            bad.write_bytes(b'{"sample":"text"}')
            link = Path(tmp) / "link.mp4"
            link.symlink_to(bad)
            for path in (bad, link, "https://example.com/v.mp4", "/tmp/demo.json"):
                with self.subTest(path=path), self.assertRaises(Problem), media.local_file(path, "video"):
                    self.fail("accepted invalid upload")

    def test_reject_untrusted_upload_location(self):
        for location in (
            "http://www.googleapis.com/upload/youtube/v3/videos?id=1",
            "https://www.googleapis.com.example.org/upload/youtube/v3/videos?id=1",
            "https://www.googleapis.com@invalid.example/upload/youtube/v3/videos?id=1",
            "https://www.googleapis.com/other?id=1",
        ):
            with self.assertRaises(Problem):
                media.session_url(httpx.Response(200, headers={"Location": location}))

    async def test_video_chunk_boundaries_and_upload_preview(self):
        api = AsyncMock()
        content = b"\x00\x00\x00\x10ftypabcdefghXYZ"
        api.request.side_effect = [
            httpx.Response(
                200, headers={"Location": "https://www.googleapis.com/upload/youtube/v3/videos?id=1"}
            ),
            httpx.Response(308, headers={"Range": "bytes=0-15"}),
            httpx.Response(201, json={"id": "abc"}),
        ]
        with tempfile.TemporaryDirectory() as tmp, patch.object(media, "CHUNK", 16):
            path = Path(tmp) / "upload.mp4"
            path.write_bytes(content)
            settings = Upload(title="New")
            self.assertFalse((await media.upload(api, path, settings, False, False))["applied"])
            api.request.assert_not_awaited()
            result = await media.upload(api, path, settings, False, True)
        self.assertTrue(result["applied"])
        init, first, last = api.request.await_args_list
        self.assertFalse(init.kwargs["params"]["notifySubscribers"])
        self.assertEqual(first.kwargs["headers"]["Content-Range"], "bytes 0-15/19")
        self.assertEqual(last.kwargs["headers"]["Content-Range"], "bytes 16-18/19")
        self.assertEqual(first.kwargs["content"] + last.kwargs["content"], content)

    async def test_unconfirmed_chunk_stops_upload(self):
        api = AsyncMock()
        api.request.return_value = httpx.Response(308, headers={"Range": "bytes=0-2"})
        with self.assertRaises(Problem):
            await media.transfer(api, "url", io.BytesIO(b"abcdefgh"), 8, "video/mp4")
        api.request.assert_awaited_once()

    async def test_thumbnail_only_after_processing(self):
        api = AsyncMock()
        api.one.return_value = {
            "processingDetails": {"processingStatus": "processing"},
            "snippet": {"title": "Title"},
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.png"
            picture = b"\x89PNG\r\n\x1a\nexample"
            path.write_bytes(picture)
            with self.assertRaises(Problem):
                await media.thumbnail(api, "vid", path, True)
            api.one.return_value["processingDetails"]["processingStatus"] = "succeeded"
            await media.thumbnail(api, "vid", path, False)
            api.request.assert_not_awaited()
            api.request.return_value = httpx.Response(200, json={"items": [{}]})
            await media.thumbnail(api, "vid", path, True)
            self.assertEqual(api.request.await_args.kwargs["content"], picture)
