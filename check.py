"""Use the MCP transport exactly as Codex does. Live checks never invoke writes."""

import argparse
import asyncio
import json
import os
import sys
import tomllib
from datetime import date, timedelta
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from install import registration

ROOT = Path(__file__).resolve().parent


async def run(live, configured, search):
    cmd = [sys.executable, str(ROOT / "server.py")]
    if configured:
        base = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
        config = tomllib.loads((base / "config.toml").read_text())
        entry = config["mcp_servers"]["youtube"]
        if entry not in (registration(False), registration(True)):
            raise RuntimeError("The configured server differs from this checkout.")
        cmd = [entry["command"], *entry["args"]]
    proxy = {k: os.environ[k] for k in registration(False)["env_vars"] if k in os.environ}
    params = StdioServerParameters(command=cmd[0], args=cmd[1:], cwd="/", env=proxy)
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        init = await session.initialize()
        tools = (await session.list_tools()).tools
        readers = {t.name for t in tools if t.annotations and t.annotations.readOnlyHint}
        print(init.serverInfo.name, init.protocolVersion, len(tools), "tools", sorted(readers), flush=True)
        if not live:
            return

        async def call(name, **args):
            assert name in readers
            result = await session.call_tool(name, arguments=args)
            if result.isError:
                print(name, "ERROR", result.content[0].text[:300], flush=True)
                failed.append(name)
                return {}
            data = result.structuredContent or json.loads(result.content[0].text)
            print(name, "OK", len(data.get("items", data.get("rows", [data]))), flush=True)
            return data

        failed = []
        channel = await call("get_channel")
        if channel:
            print("Connected channel", channel["snippet"].get("customUrl", "(no handle)"), flush=True)
        end = date.today() - timedelta(days=4)
        videos = await call("list_videos", limit=10)
        await call("publication_plan", limit=5)
        if videos.get("items"):
            ids = [item["contentDetails"]["videoId"] for item in videos["items"]]
            metadata = await call("get_videos", video_ids=ids)
            if metadata.get("items"):
                items = metadata["items"]
                video = next((v for v in items if v["status"]["privacyStatus"] == "public"), items[0])
                draft = next((v for v in items if v["status"]["privacyStatus"] == "private"), None)
                if draft:
                    future = str(date.today() + timedelta(days=14)) + "T18:00:00+03:00"
                    schedule = await call(
                        "preview_video_edit", video_id=draft["id"], changes={"publishAt": future}
                    )
                    assert schedule.get("applied") is False
                    assert set(schedule["changes"]) <= {"publishAt"}
                result = await call(
                    "preview_video_edit",
                    video_id=video["id"],
                    changes={"title": "Local preview (no write)"},
                )
                assert result.get("applied") is False
                assert set(result["changes"]) <= {"title"}
                report = await call(
                    "video_insights",
                    video_id=video["id"],
                    start_date=str(end - timedelta(days=27)),
                    end_date=str(end),
                )
                for key in ["format", "traffic", "retention"]:
                    if "unavailable" in report.get(key, {}):
                        print(key, report[key]["unavailable"])
                        failed.append(key)
                await call("compare_periods", video_id=video["id"], end_date=str(end))
                target = next(
                    (
                        v
                        for v in items
                        if v["id"] != video["id"] and v["status"]["privacyStatus"] in ("public", "unlisted")
                    ),
                    None,
                )
                if target or (len(items) > 1 and video["status"]["privacyStatus"] == "public"):
                    destination = target or video
                    source = next(v for v in items if v["id"] != destination["id"])
                    await call(
                        "prepare_related_video", short_id=source["id"], target_video_id=destination["id"]
                    )
            if videos.get("nextPageToken"):
                await call(
                    "list_videos",
                    playlist_id=videos["playlistId"],
                    limit=1,
                    page_token=videos["nextPageToken"],
                )
        await call("list_playlists", limit=2)
        await call("list_comments", limit=1)
        await call("analytics", start_date=str(end - timedelta(days=6)), end_date=str(end), dimension="day")
        await call("compare_periods", end_date=str(end))
        if search:
            await call("search", query="YouTube Creators", kind="channel", limit=1)
        if failed:
            raise RuntimeError(f"Failed: {failed}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="call read-only YouTube tools")
    parser.add_argument(
        "--configured", action="store_true", help="use the command from ~/.codex/config.toml"
    )
    parser.add_argument(
        "--search", action="store_true", help="include one search.list request in the live test"
    )
    args = parser.parse_args()
    asyncio.run(run(args.live, args.configured, args.search))
