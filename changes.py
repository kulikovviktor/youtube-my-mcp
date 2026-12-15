"""Mutation tools are registered only in --manage mode."""

from typing import Annotated, Literal

from pydantic import Field, StrictBool

import media
from api import Problem
from shared import ADD, EDIT, CommentId, Id, VideoId, Visibility
from video import Changes, Upload, pick, preview, update

Text = Annotated[str, Field(min_length=1, max_length=10000)]
ListTitle = Annotated[str, Field(min_length=1, max_length=150)]


def register(mcp, api):
    @mcp.tool(annotations=EDIT)
    async def edit_video(
        video_id: VideoId, changes: Changes, expected_etag: str | None = None, confirm: StrictBool = False
    ) -> dict:
        """Edit video or Short metadata, visibility or schedule. Prefer preview_video_edit first and pass its
        etag as expected_etag. publishAt needs a future ISO timestamp with offset and a never-public private
        video. cancelSchedule leaves it private. Omitting confirm=true previews only."""
        return await update(api, video_id, changes, expected_etag, confirm)

    @mcp.tool(annotations=ADD)
    async def upload_video(
        file_path: str,
        settings: Upload,
        notify_subscribers: StrictBool = False,
        confirm: StrictBool = False,
    ) -> dict:
        """Upload a requested absolute local MP4, MOV, M4V, WebM or MKV path. Defaults to preview, private
        visibility, no notifications. Optional publishAt with timezone. YouTube determines the video format."""
        return await media.upload(api, file_path, settings, notify_subscribers, confirm)

    @mcp.tool(annotations=EDIT)
    async def set_thumbnail(video_id: VideoId, file_path: str, confirm: StrictBool = False) -> dict:
        """Set a processed video's or Short's custom thumbnail from a user-selected absolute JPEG or PNG path.
        Defaults to preview. The previous thumbnail will be replaced."""
        return await media.thumbnail(api, video_id, file_path, confirm)

    @mcp.tool(annotations=ADD)
    async def create_playlist(
        title: ListTitle,
        description: str = "",
        visibility: Visibility = "private",
        confirm: StrictBool = False,
    ) -> dict:
        """Create a playlist. Defaults to preview and private visibility."""
        body = {
            "snippet": {"title": title, "description": description},
            "status": {"privacyStatus": visibility},
        }
        if not confirm:
            return preview("create_playlist", playlist=body)
        result = await api.data("playlists", method="POST", part="snippet,status", body=body)
        return {"applied": True, "result": result}

    @mcp.tool(annotations=EDIT)
    async def edit_playlist(
        playlist_id: Id,
        title: ListTitle | None = None,
        description: str | None = None,
        visibility: Visibility | None = None,
        confirm: StrictBool = False,
    ) -> dict:
        """Change title, description or visibility of an existing playlist, preserving translations. Preview by default."""
        if title is None and description is None and visibility is None:
            raise Problem("Specify a change to the playlist.")
        old = await api.one("playlists", part="snippet,status,localizations", id=playlist_id)
        snippet = pick(old["snippet"], ("title", "description", "defaultLanguage"))
        if title is not None:
            snippet["title"] = title
        if description is not None:
            snippet["description"] = description
        body = {"id": playlist_id, "snippet": snippet, **pick(old, ["localizations"])}
        if visibility:
            body["status"] = {"privacyStatus": visibility}
        if not confirm:
            return preview("edit_playlist", playlist=body)
        result = await api.data(
            "playlists",
            method="PUT",
            part=",".join(k for k in body if k != "id"),
            body=body,
            etag=old["etag"],
        )
        return {"applied": True, "result": result}

    @mcp.tool(annotations=ADD)
    async def add_to_playlist(playlist_id: Id, video_id: VideoId, confirm: StrictBool = False) -> dict:
        """Append a video unless already present. Preview by default."""
        existing = await api.data(
            "playlistItems", part="id", playlistId=playlist_id, videoId=video_id, maxResults=1
        )
        if existing.get("items"):
            return {"applied": False, "alreadyPresent": True}
        if not confirm:
            return preview("add_to_playlist", playlistId=playlist_id, videoId=video_id)
        item = {"playlistId": playlist_id, "resourceId": {"kind": "youtube#video", "videoId": video_id}}
        result = await api.data("playlistItems", method="POST", part="snippet", body={"snippet": item})
        return {"applied": True, "result": result}

    @mcp.tool(annotations=ADD)
    async def post_comment(
        text: Text,
        video_id: VideoId | None = None,
        parent_id: CommentId | None = None,
        confirm: StrictBool = False,
    ) -> dict:
        """Post a public comment on video_id or reply to a top-level parent_id. Requires an explicit request
        to send the exact message. Preview by default."""
        if bool(video_id) == bool(parent_id) or not text.strip():
            raise Problem("Provide non-blank text and either video_id or parent_id.")
        if not confirm:
            return preview("post_comment", videoId=video_id, parentId=parent_id, text=text)
        if parent_id:
            resource = "comments"
            snippet = {"parentId": parent_id, "textOriginal": text}
        else:
            resource = "commentThreads"
            snippet = {"videoId": video_id, "topLevelComment": {"snippet": {"textOriginal": text}}}
        result = await api.data(resource, method="POST", part="snippet", body={"snippet": snippet})
        return {"applied": True, "result": result}

    @mcp.tool(annotations=EDIT)
    async def moderate_comment(
        comment_id: CommentId, status: Literal["published", "heldForReview"], confirm: StrictBool = False
    ) -> dict:
        """Publish a comment or hold it for review. Preview by default. No rejection, deletion or bans."""
        if not confirm:
            return preview("moderate_comment", commentId=comment_id, status=status)
        await api.data(
            "comments/setModerationStatus", method="POST", id=comment_id, moderationStatus=status
        )
        return {"applied": True, "commentId": comment_id, "requestedStatus": status}
