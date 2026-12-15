"""Build partial YouTube edits while preserving other writable fields in each part."""

from datetime import UTC, datetime, timedelta
from typing import Annotated
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from api import Problem
from shared import Visibility

MOSCOW = ZoneInfo("Europe/Moscow")
PACIFIC = ZoneInfo("America/Los_Angeles")
Title = Annotated[str, Field(min_length=1, max_length=100, pattern=r"^[^<>]+$")]
Description = Annotated[str, Field(max_length=5000, pattern=r"^[^<>]*$")]
Tags = Annotated[list[Annotated[str, Field(min_length=1, max_length=500)]], Field(max_length=250)]
Category = Annotated[str, Field(pattern=r"^[0-9]{1,6}$")]
Language = Annotated[str, Field(pattern=r"^[a-zA-Z]{2,3}(-[a-zA-Z0-9]{1,8})*$")]

SNIPPET = ("title", "description", "tags", "categoryId", "defaultLanguage", "defaultAudioLanguage")
STATUS = (
    "privacyStatus",
    "license",
    "embeddable",
    "publicStatsViewable",
    "selfDeclaredMadeForKids",
    "containsSyntheticMedia",
    "publishAt",
)


def studio(video_id):
    return f"https://studio.youtube.com/video/{video_id}/edit"


def schedule(value: str):
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        raise Problem(
            "Use an ISO date and time with a UTC offset, e.g. 2030-07-12T19:00:00+03:00."
        ) from None
    if when.tzinfo is None:
        raise Problem("Specify the time zone, e.g. +03:00 for Moscow.")
    utc = when.astimezone(UTC).replace(microsecond=0)
    if utc <= datetime.now(UTC) + timedelta(seconds=30):
        raise Problem("Choose a time over 30 seconds ahead. A past publishAt can publish immediately.")
    return utc.isoformat().replace("+00:00", "Z")


def moscow(value):
    return datetime.fromisoformat(value).astimezone(MOSCOW).isoformat()


class Metadata(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Title | None = None
    description: Description | None = None
    tags: Tags | None = None
    categoryId: Category | None = None
    defaultLanguage: Language | None = None
    defaultAudioLanguage: Language | None = None

    @field_validator("title")
    @classmethod
    def title_not_blank(cls, value):
        if value is not None and not value.strip():
            raise ValueError("Empty title.")
        return value

    @field_validator("description")
    @classmethod
    def description_bytes(cls, value):
        if value and len(value.encode()) > 5000:
            raise ValueError("Description exceeds 5000 UTF-8 bytes.")
        return value

    @field_validator("tags")
    @classmethod
    def tags_length(cls, value):
        if value and (
            any(not tag.strip() for tag in value)
            or len(",".join(value)) + 2 * sum(" " in tag for tag in value) > 500
        ):
            raise ValueError(
                "Use nonempty tags within the 500-character limit including commas and quotes."
            )
        return value


class Upload(Metadata):
    title: Title
    categoryId: Category = "22"
    privacyStatus: Visibility = "private"
    publishAt: str | None = None
    selfDeclaredMadeForKids: StrictBool | None = None
    containsSyntheticMedia: StrictBool | None = None


class Changes(Metadata):
    privacyStatus: Visibility | None = None
    publishAt: str | None = None
    cancelSchedule: StrictBool = False
    selfDeclaredMadeForKids: StrictBool | None = None
    containsSyntheticMedia: StrictBool | None = None
    embeddable: StrictBool | None = None


def pick(source, keys):
    return {key: source[key] for key in keys if key in source}


def video_body(changes, current=None):
    """Only send parts that change. Never echo read-only properties or touch localizations."""
    specified = changes.model_dump(exclude_none=True)
    cancel = specified.pop("cancelSchedule", False)
    snippet = pick(specified, SNIPPET)
    status = pick(specified, STATUS)
    old = current or {}
    previous_status = old.get("status", {})
    if not (snippet or status or cancel):
        raise Problem("Specify at least one edit.")
    body = pick(old, ["id"])
    if snippet:
        body["snippet"] = {**pick(old.get("snippet", {}), SNIPPET), **snippet}
        if not {"title", "categoryId"}.issubset(body["snippet"]):
            raise Problem("YouTube did not return a title or category. Refusing an incomplete update.")
    if status or cancel:
        merged = {**pick(previous_status, STATUS), **status}
        if current and not {"privacyStatus", "embeddable", "publicStatsViewable", "license"}.issubset(
            merged
        ):
            raise Problem("YouTube omitted settings required to edit status without resetting defaults.")
        if cancel:
            if (
                not previous_status.get("publishAt")
                or "publishAt" in status
                or merged["privacyStatus"] != "private"
            ):
                raise Problem("Cancel only an existing schedule and keep the video private.")
            merged.pop("publishAt")
        if "publishAt" in merged:
            if (
                merged["privacyStatus"] != "private"
                or previous_status.get("privacyStatus", "private") != "private"
            ):
                raise Problem(
                    "Scheduling requires a private, never-published video. Cancel a schedule before publishing now."
                )
            merged["publishAt"] = schedule(merged["publishAt"])
        body["status"] = merged
    return body


def preview(action, **info):
    return {"applied": False, "preview": action, **info}


async def update(api, video_id, changes, expected_etag, confirm):
    current = await api.one("videos", id=video_id, part="snippet,status")
    if expected_etag and expected_etag != current["etag"]:
        raise Problem("Video changed since preview. Read the new version before editing.")
    body = video_body(changes, current)
    parts = [part for part in body if part != "id"]
    diff = {}
    for part in parts:
        for key in SNIPPET if part == "snippet" else STATUS:
            before, after = current[part].get(key), body[part].get(key)
            if before != after:
                diff[key] = {"from": before, "to": after}
    info = {"videoId": video_id, "changes": diff, "studioUrl": studio(video_id)}
    if "publishAt" in diff and diff["publishAt"]["to"]:
        info["publishAtMoscow"] = moscow(diff["publishAt"]["to"])
    if not diff or not confirm:
        return preview("edit_video" if diff else "unchanged", etag=current["etag"], **info)
    response = await api.data("videos", method="PUT", part=",".join(parts), body=body, etag=current["etag"])
    # Confirm the server actually kept the requested state, including a cleared schedule.
    for key, change in diff.items():
        actual = response.get("snippet" if key in SNIPPET else "status", {}).get(key)
        expected = change["to"]
        if key == "publishAt" and actual and expected:
            if datetime.fromisoformat(actual) == datetime.fromisoformat(expected):
                continue
        if actual != expected and not (key == "tags" and not actual and not expected):
            raise Problem(f"YouTube returned a different {key}. Inspect the saved video before retrying.")
    return {
        "applied": True,
        **info,
        "result": response,
        "analyticsChangeDate": datetime.now(PACIFIC).date().isoformat(),
    }
