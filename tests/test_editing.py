import json
import unittest
from datetime import date
from unittest.mock import AsyncMock, patch

import httpx
from mcp.server.fastmcp import FastMCP
from pydantic import ValidationError

import changes
import server
from api import Problem, YouTube
from video import Changes, Upload, moscow, schedule, update, video_body

VIDEO = "abcdef12345"
FUTURE = "2099-06-05T19:00:00+03:00"


def current():
    return {
        "id": VIDEO,
        "etag": "revision",
        "snippet": {
            "title": "Original",
            "description": "Notes",
            "categoryId": "19",
            "tags": ["trip"],
            "channelId": "owner",
            "defaultLanguage": "ru",
            "defaultAudioLanguage": "ru",
        },
        "status": {
            "privacyStatus": "private",
            "embeddable": True,
            "publicStatsViewable": True,
            "license": "creativeCommon",
            "madeForKids": False,
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": True,
        },
    }


class Settings(unittest.TestCase):
    def test_title_only_preserves_other_writable_fields(self):
        old = current()
        old["status"]["publishAt"] = FUTURE
        updated = video_body(Changes(title="Поездка"), old)
        expected = old["snippet"].copy()
        expected.pop("channelId")
        expected["title"] = "Поездка"
        self.assertEqual(updated, {"id": VIDEO, "snippet": expected})

    def test_schedule_converts_offset_and_preserves_flags(self):
        body = video_body(Changes(publishAt=FUTURE), current())
        self.assertNotIn("snippet", body)
        status = current()["status"]
        status.pop("madeForKids")
        self.assertEqual(body["status"], {**status, "publishAt": "2099-06-05T16:00:00Z"})
        self.assertEqual(moscow(body["status"]["publishAt"]), FUTURE)

    def test_explicit_cancellation(self):
        old = current()
        old["status"]["publishAt"] = FUTURE
        changed = video_body(Changes(embeddable=False), old)
        self.assertIn("publishAt", changed["status"])
        cancelled = video_body(Changes(cancelSchedule=True), old)
        self.assertNotIn("publishAt", cancelled["status"])
        self.assertEqual(cancelled["status"]["privacyStatus"], "private")
        with self.assertRaises(Problem):
            video_body(Changes(privacyStatus="public"), old)

    def test_prevent_accidental_publication(self):
        for value in ["2001-01-01T10:00:00Z", "2099-06-05T19:00:00", "tomorrow"]:
            with self.subTest(value=value), self.assertRaises(Problem):
                schedule(value)
        old = current()
        old["status"]["privacyStatus"] = "public"
        with self.assertRaises(Problem):
            video_body(Changes(publishAt=FUTURE), old)
        with self.assertRaises(Problem):
            video_body(Upload(title="New", privacyStatus="public", publishAt=FUTURE))
        self.assertEqual(video_body(Upload(title="New"))["status"], {"privacyStatus": "private"})

    def test_validation(self):
        for args in [
            {"title": " "},
            {"description": "я" * 2501},
            {"tags": ["many words"] * 50},
            {"title": "<video>"},
            {"unknown": True},
            {"cancelSchedule": "true"},
        ]:
            with self.subTest(keys=args.keys()), self.assertRaises(ValidationError):
                Changes(**args)
        with self.assertRaises(Problem):
            video_body(Changes(), current())
        self.assertEqual(video_body(Changes(tags=[]), current())["snippet"]["tags"], [])


class EditAPI(unittest.IsolatedAsyncioTestCase):
    async def test_preview_stale_etag_and_no_op_never_write(self):
        api = AsyncMock()
        api.one.return_value = current()
        proposal = await update(api, VIDEO, Changes(title="New"), None, False)
        self.assertEqual(proposal["changes"], {"title": {"from": "Original", "to": "New"}})
        self.assertFalse(proposal["applied"])
        with self.assertRaises(Problem):
            await update(api, VIDEO, Changes(title="New"), "stale", True)
        await update(api, VIDEO, Changes(title="Original"), None, True)
        api.data.assert_not_called()

    async def test_wire_payload_and_etag(self):
        seen = []

        def handler(request):
            seen.append(request.method)
            if request.method == "GET":
                return httpx.Response(200, json={"items": [current()]})
            self.assertEqual(request.headers["If-Match"], '"revision"')
            self.assertEqual(request.url.params["part"], "snippet")
            body = json.loads(request.content)
            self.assertEqual(body["snippet"]["description"], "New")
            self.assertNotIn("status", body)
            return httpx.Response(200, json=body)

        api = YouTube(manage=True)
        await api.http.aclose()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as api.http:
            api.access = AsyncMock(return_value="fake")
            result = await update(api, VIDEO, Changes(description="New"), "revision", True)
        self.assertTrue(result["applied"])
        self.assertEqual(seen, ["GET", "PUT"])

    async def test_server_ignores_schedule_change(self):
        api = AsyncMock()
        api.one.return_value = current()
        api.data.return_value = current()
        with self.assertRaisesRegex(Problem, "publishAt"):
            await update(api, VIDEO, Changes(publishAt=FUTURE), None, True)
        api.data.assert_awaited_once()

    async def test_approval_and_private_defaults(self):
        api = AsyncMock()
        host = FastMCP("test")
        changes.register(host, api)
        tools = await host.list_tools()
        self.assertEqual(len(tools), 8)
        for tool in tools:
            self.assertFalse(tool.annotations.readOnlyHint)
            self.assertIs(tool.inputSchema["properties"]["confirm"]["default"], False)
        await host.call_tool("create_playlist", {"title": "Trips"})
        await host.call_tool("post_comment", {"parent_id": "parent", "text": "hello"})
        api.data.assert_not_awaited()
        api.data.return_value = {"id": "posted"}
        await host.call_tool("post_comment", {"parent_id": "parent", "text": "hello", "confirm": True})
        api.data.assert_awaited_once_with(
            "comments",
            method="POST",
            part="snippet",
            body={"snippet": {"parentId": "parent", "textOriginal": "hello"}},
        )

    async def test_playlist_existing_item_skips_and_translations_survive(self):
        api = AsyncMock()
        host = FastMCP("test")
        changes.register(host, api)
        api.data.return_value = {"items": [{"id": "exists"}]}
        await host.call_tool("add_to_playlist", {"playlist_id": "PL1", "video_id": VIDEO, "confirm": True})
        self.assertEqual(api.data.await_count, 1)
        self.assertNotIn("method", api.data.await_args.kwargs)
        old = current()
        old["localizations"] = {"en": {"title": "English", "description": "Details"}}
        api.one.return_value = old
        await host.call_tool("edit_playlist", {"playlist_id": "PL1", "title": "Trips", "confirm": True})
        args = api.data.await_args.kwargs
        self.assertEqual(args["body"]["localizations"], old["localizations"])
        self.assertEqual(args["body"]["snippet"]["description"], "Notes")


class Insights(unittest.IsolatedAsyncioTestCase):
    async def test_exclude_edit_day_and_zero_denominator(self):
        async def report(start, end, **kwargs):
            return {"columns": ["views", "likes"], "rows": [[100, 0] if end.day == 9 else [125, 1]]}

        with patch.object(server, "analytics", report):
            result = await server.compare_periods(days=7, change_date=date(2020, 5, 10))
        self.assertEqual(result["before"]["startDate"], "2020-05-03")
        self.assertEqual(result["after"]["startDate"], "2020-05-11")
        self.assertEqual(result["after"]["endDate"], "2020-05-17")
        self.assertEqual(result["delta"]["views"]["relativePercent"], 25)
        self.assertIsNone(result["delta"]["likes"]["relativePercent"])

    async def test_partial_reports_and_missing_data(self):
        async def report(**params):
            if params.get("dimension") == "elapsedVideoTimeRatio":
                raise Problem("No retention")
            return {"columns": ["views"], "rows": []}

        with patch.object(server, "analytics", report):
            data = await server.video_insights(VIDEO, date(2020, 1, 1), date(2020, 2, 1))
        self.assertEqual(data["retention"], {"unavailable": "No retention"})
        self.assertEqual(data["traffic"]["rows"], [])

    async def test_related_video_must_be_visible_and_owned(self):
        source, target = current(), current()
        target["id"] = "zyxwv987654"
        with (
            patch.object(server, "get_channel", AsyncMock(return_value={"id": "owner"})),
            patch.object(
                server, "get_videos", AsyncMock(return_value={"items": [source, target], "unavailable": []})
            ),
        ):
            with self.assertRaises(Problem):
                await server.prepare_related_video(VIDEO, target["id"])
            target["status"]["privacyStatus"] = "unlisted"
            result = await server.prepare_related_video(VIDEO, target["id"])
            self.assertFalse(result["applied"])
            self.assertIn(VIDEO, result["studioUrl"])
            target["snippet"]["channelId"] = "other"
            with self.assertRaises(Problem):
                await server.prepare_related_video(VIDEO, target["id"])
