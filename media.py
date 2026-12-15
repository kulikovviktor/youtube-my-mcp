"""Validated local media. Never accept remote URLs or upload session URLs from the MCP client."""

import os
import re
import stat
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from api import UPLOAD, Problem, decode, failure
from video import PACIFIC, moscow, preview, studio, video_body

CHUNK = 8 * 1024 * 1024
MIMES = {
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}


def matches(header, mime):
    if mime == "image/png":
        return header.startswith(b"\x89PNG\r\n\x1a\n")
    if mime == "image/jpeg":
        return header.startswith(b"\xff\xd8\xff")
    if mime in ("video/webm", "video/x-matroska"):
        return header.startswith(b"\x1a\x45\xdf\xa3")
    return header[4:8] in (b"ftyp", b"moov", b"mdat", b"wide")


@contextmanager
def local_file(file_path, kind):
    path = Path(file_path).expanduser()
    mime = MIMES.get(path.suffix.lower(), "")
    if not path.is_absolute() or not mime.startswith(kind + "/"):
        raise Problem(f"Specify an absolute path to a supported local {kind} file.")
    try:
        # Validate and upload using the same file descriptor. Don't follow symlinks or wait on FIFOs.
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or not matches(stream.read(16), mime):
                raise Problem("Expected a regular media file with matching extension and signature.")
            if kind == "image" and info.st_size > 50 * 1024 * 1024:
                raise Problem("Thumbnail exceeds 50 MiB.")
            stream.seek(0)
            yield stream, info.st_size, mime
    except OSError:
        raise Problem("Could not read the selected local media file.") from None


async def thumbnail(api, video_id, file_path, confirm):
    with local_file(file_path, "image") as (stream, size, mime):
        video = await api.one(
            "videos",
            id=video_id,
            part="processingDetails,snippet,status",
            fields="items(id,snippet(title),processingDetails(processingStatus),status(uploadStatus))",
        )
        state = video.get("processingDetails", {}).get("processingStatus")
        if state != "succeeded" and (
            state is not None or video.get("status", {}).get("uploadStatus") != "processed"
        ):
            raise Problem(
                "Wait until YouTube has finished processing the video before setting its thumbnail."
            )
        if not confirm:
            return preview(
                "set_thumbnail",
                videoId=video_id,
                title=video["snippet"]["title"],
                file=Path(file_path).name,
                size=size,
                mime=mime,
            )
        response = await api.request(
            "POST",
            UPLOAD + "thumbnails/set",
            params={"videoId": video_id, "uploadType": "media"},
            headers={"Content-Type": mime},
            content=stream.read(size),
            timeout=120,
        )
        return {
            "applied": True,
            "videoId": video_id,
            "result": decode(response, True),
            "analyticsChangeDate": datetime.now(PACIFIC).date().isoformat(),
        }


def session_url(response):
    if not response.is_success:
        raise failure(response, True)
    location = response.headers.get("location", "")
    url = urlsplit(location)
    if (
        url.scheme != "https"
        or url.netloc
        not in {"www.googleapis.com", "youtube.googleapis.com", "upload.youtube.googleapis.com"}
        or url.path != "/upload/youtube/v3/videos"
        or not url.query
        or url.fragment
    ):
        raise Problem("Google returned an unexpected upload session. No file was sent.")
    return location


async def transfer(api, location, stream, size, mime):
    start = 0
    while start < size:
        chunk = stream.read(min(size - start, CHUNK))
        if not chunk:
            raise Problem("File was truncated during upload. Check YouTube before retrying.")
        end = start + len(chunk)
        response = await api.request(
            "PUT",
            location,
            content=chunk,
            timeout=180,
            headers={"Content-Type": mime, "Content-Range": f"bytes {start}-{end - 1}/{size}"},
        )
        if response.status_code != 308:
            result = decode(response, True)
            if end != size or not result.get("id"):
                raise Problem("Unexpected upload result. Check YouTube before retrying.")
            return result
        match = re.fullmatch(r"bytes=0-(\d+)", response.headers.get("range", ""))
        if not match or int(match[1]) != end - 1:
            raise Problem("Google did not confirm the whole chunk. Check YouTube before retrying.")
        start = end
    raise Problem("Missing final upload confirmation. Check YouTube before retrying.")


async def upload(api, file_path, settings, notify_subscribers, confirm):
    body = video_body(settings)
    with local_file(file_path, "video") as (stream, size, mime):
        if not confirm:
            result = preview(
                "upload_video",
                file=Path(file_path).name,
                size=size,
                mime=mime,
                settings=body,
                notifySubscribers=notify_subscribers,
            )
            if settings.publishAt:
                result["publishAtMoscow"] = moscow(settings.publishAt)
            return result
        response = await api.request(
            "POST",
            UPLOAD + "videos",
            json=body,
            params={
                "part": "snippet,status",
                "uploadType": "resumable",
                "notifySubscribers": notify_subscribers,
            },
            headers={"X-Upload-Content-Type": mime, "X-Upload-Content-Length": str(size)},
        )
        result = await transfer(api, session_url(response), stream, size, mime)
        return {"applied": True, "studioUrl": studio(result["id"]), "result": result}
