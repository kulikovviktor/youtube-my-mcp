"""Local desktop OAuth. Only the refresh token persists, in macOS Keychain."""

import base64
import hashlib
import json
import os
import secrets
import subprocess
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from keyring.backends.macOS import Keyring
from keyring.errors import KeyringError

ROOT = Path(__file__).resolve().parent
SERVICE = "local.youtube-mcp.oauth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
SCOPE_PREFIX = "https://www.googleapis.com/auth/"
SCOPES = ("youtube.readonly", "yt-analytics.readonly", "youtube.force-ssl")
LOGIN = f"{ROOT}/setup --login (add --manage for writes)"


def service(manage):
    return SERVICE if manage else SERVICE + ".readonly"


def scopes(manage):
    return SCOPES if manage else SCOPES[:2]


class Problem(Exception):
    """Only non-sensitive, user-facing messages go in this exception."""


def desktop_client(*, secure_file=False):
    files = list((Path.home() / "youtube").glob("client_secret*.json"))
    if len(files) != 1 or files[0].is_symlink() or files[0].resolve().is_relative_to(ROOT):
        raise Problem("Use one Desktop OAuth file ~/youtube/client_secret*.json outside the checkout.")
    try:
        if not files[0].is_file() or files[0].stat().st_uid != os.getuid():
            raise Problem("Expected an OAuth client JSON owned by the current user.")
        if secure_file and files[0].stat().st_mode & 0o077:
            files[0].chmod(0o600, follow_symlinks=False)
        if files[0].stat().st_mode & 0o077:
            raise Problem("Use a regular OAuth client file accessible only by its owner (chmod 600).")
        config = json.loads(files[0].read_text())["installed"]
        if not config["client_id"].endswith(".apps.googleusercontent.com") or not config["client_secret"]:
            raise ValueError
        return {key: config[key] for key in ("client_id", "client_secret")}
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        raise Problem("Cannot load Desktop OAuth client JSON.") from None


def token_request(client, **grant):
    try:
        response = httpx.post(TOKEN_URL, data={**client, **grant}, timeout=20)
        result = response.json()
    except (httpx.HTTPError, ValueError):
        raise Problem(
            "Could not reach Google OAuth or parse its response. Check network and proxy."
        ) from None
    if not isinstance(result, dict):
        raise Problem("Invalid response from Google OAuth.")
    if not response.is_success or not result.get("access_token"):
        reason = result.get("error")
        if reason == "invalid_grant":
            raise Problem(f"Google authorization expired or was revoked. Run {LOGIN}")
        if reason == "invalid_client":
            raise Problem("Google rejected the desktop OAuth client. Check its JSON file.")
        raise Problem("Google OAuth refused this request. Check the client, account and scopes.")
    return result


def refresh_token(client, manage):
    try:
        return Keyring().get_password(service(manage), client["client_id"])
    except KeyringError:
        raise Problem("Cannot read the YouTube token from macOS Keychain.") from None


def get_token(client, manage=False):
    refresh = refresh_token(client, manage)
    if not refresh:
        raise Problem(f"Google authorization needed. Run {LOGIN}")
    return token_request(client, grant_type="refresh_token", refresh_token=refresh)


def receive_code(client, verifier, scopes, timeout=600):
    state = secrets.token_urlsafe(32)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    result = {}

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # The query string contains the single-use authorization code.

        def setup(self):
            self.request.settimeout(4)
            super().setup()

        def respond(self, status, message):
            data = message.encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            url = urlsplit(self.path)
            params = parse_qs(url.query)
            if self.headers.get("Host") != host or url.path != "/" or params.get("state") != [state]:
                self.respond(400, "Недействительный запрос. Вернитесь к странице входа Google.")
                return
            if params.get("error") or len(params.get("code", [])) != 1:
                result["error"] = True
                self.respond(400, "Доступ не предоставлен. Вкладку можно закрыть.")
                return
            result["code"] = params["code"][0]
            self.respond(200, "Ответ Google получен. Вернитесь в Codex, там будет результат проверки.")

    with HTTPServer(("127.0.0.1", 0), Callback) as server:
        server.timeout = 1
        host = f"127.0.0.1:{server.server_port}"
        redirect = f"http://{host}/"
        query = urlencode(
            {
                "client_id": client["client_id"],
                "response_type": "code",
                "redirect_uri": redirect,
                "scope": " ".join(SCOPE_PREFIX + item for item in scopes),
                "access_type": "offline",
                "prompt": "consent select_account",
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        opened = subprocess.run(["/usr/bin/open", f"{AUTH_URL}?{query}"], capture_output=True)
        if opened.returncode:
            raise Problem("Could not open the system browser.")
        print("Waiting for Google consent in the browser (10 minutes).", flush=True)
        deadline = time.monotonic() + timeout
        while not result and time.monotonic() < deadline:
            server.handle_request()
    if "code" not in result:
        raise Problem("Google sign-in cancelled or timed out. No token saved.")
    return result["code"], redirect


def login(manage=False):
    client = desktop_client()
    verifier = secrets.token_urlsafe(64)
    required = scopes(manage)
    code, redirect = receive_code(client, verifier, required)
    result = token_request(
        client, grant_type="authorization_code", code=code, redirect_uri=redirect, code_verifier=verifier
    )
    if not result.get("refresh_token"):
        raise Problem("Google did not issue an offline token. No changes were made to Keychain.")
    granted = set(result.get("scope", "").split())
    missing = [item for item in required if SCOPE_PREFIX + item not in granted]
    if granted and missing:
        raise Problem("Required permissions were not granted: " + ", ".join(missing))
    try:
        Keyring().set_password(service(manage), client["client_id"], result["refresh_token"])
    except KeyringError:
        raise Problem("Could not store the refresh token in macOS Keychain.") from None
    print("Google OAuth completed. Refresh token saved in macOS Keychain.")
