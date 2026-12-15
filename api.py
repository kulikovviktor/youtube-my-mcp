"""Fixed Google endpoints, refresh on demand, sanitized errors and no blind write retries."""

import asyncio
import logging
import re
import time

import httpx

import auth
from auth import Problem

DATA = "https://youtube.googleapis.com/youtube/v3/"
ANALYTICS = "https://youtubeanalytics.googleapis.com/v2/reports"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3/"

# Neither upload session URLs nor requests with user data belong in the logs.
for name in ("httpx", "httpcore"):
    logging.getLogger(name).setLevel(logging.WARNING)


def failure(response, writing=False):
    reasons = []
    try:
        error = response.json()["error"]
        for key in ("errors", "details"):
            for entry in error.get(key, []):
                reason = entry.get("reason", "")
                if isinstance(reason, str) and re.fullmatch(r"[a-zA-Z0-9_]{1,70}", reason):
                    reasons.append(reason)
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    code = response.status_code
    message = f"YouTube HTTP {code}"
    if reasons:
        message += " (" + ", ".join(sorted(set(reasons))) + ")"
    if code == 401 or {"insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}.intersection(reasons):
        message += f". Check OAuth permissions. To reconnect, run {auth.LOGIN}"
    elif "SERVICE_DISABLED" in reasons or "accessNotConfigured" in reasons:
        service = (
            "youtubeanalytics"
            if response.request.url.host == "youtubeanalytics.googleapis.com"
            else "youtube"
        )
        message += f". Enable https://console.cloud.google.com/apis/library/{service}.googleapis.com in the OAuth project."
    elif code == 412:
        message += ". The resource changed. Read the latest version before editing."
    elif writing and (code >= 500 or code == 408):
        message += ". Outcome uncertain. Check YouTube before retrying."
    return Problem(message)


def decode(response, writing=False):
    if not response.is_success:
        raise failure(response, writing)
    if response.status_code == 204:
        return {}
    try:
        data = response.json()
        if isinstance(data, dict):
            return data
    except ValueError:
        pass
    raise Problem(
        "Unexpected response from YouTube." + (" Verify the result before retrying." if writing else "")
    )


class YouTube:
    def __init__(self, manage=False):
        self.manage = manage
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(35, connect=12), follow_redirects=False)
        self.token = None
        self.expires = 0
        self.lock = asyncio.Lock()

    async def access(self):
        async with self.lock:
            if time.monotonic() >= self.expires:
                result = await asyncio.to_thread(auth.get_token, auth.desktop_client(), self.manage)
                self.token = result["access_token"]
                self.expires = time.monotonic() + int(result.get("expires_in", 3600)) - 90
            return self.token

    async def request(self, method, url, *, headers=None, **options):
        if method != "GET" and not self.manage:
            raise Problem("Read-only mode. Run ./setup --manage to enable writes.")
        for attempt in range(2):
            token = await self.access()
            try:
                response = await self.http.request(
                    method,
                    url,
                    headers={**(headers or {}), "Authorization": "Bearer " + token},
                    **options,
                )
            except httpx.HTTPError:
                extra = "" if method == "GET" else " Check the result in YouTube before retrying."
                raise Problem("Network error contacting YouTube." + extra) from None
            if response.status_code != 401:
                break
            if self.token == token:
                self.expires = 0
            if method != "GET" or attempt:
                break
        return response

    async def data(self, resource, *, method="GET", body=None, etag=None, **params):
        headers = {"If-Match": etag if etag.startswith('"') else f'"{etag}"'} if etag else {}
        response = await self.request(
            method,
            DATA + resource,
            headers=headers,
            params={k: v for k, v in params.items() if v is not None},
            json=body,
        )
        return decode(response, method != "GET")

    async def one(self, resource, **params):
        result = await self.data(resource, **params)
        if not result.get("items"):
            raise Problem(f"No matching {resource} accessible to this account.")
        return result["items"][0]

    async def report(self, **params):
        response = await self.request("GET", ANALYTICS, params={k: v for k, v in params.items() if v})
        data = decode(response)
        return {"columns": [c["name"] for c in data.get("columnHeaders", [])], "rows": data.get("rows", [])}
