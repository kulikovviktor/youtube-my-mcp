"""Idempotently register this checkout. Only replace our unmodified Codex section."""

import argparse
import json
import os
import sys
import tempfile
import tomllib
from pathlib import Path

import auth
from auth import ROOT, Problem

BEGIN = "# >>> youtube-my-mcp (managed by ./setup)"
END = "# <<< youtube-my-mcp"


def registration(manage):
    args = [str(ROOT / "server.py")]
    if manage:
        args.append("--manage")
    return {
        "command": str(ROOT / ".venv/bin/python"),
        "args": args,
        "env_vars": ["HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy"],
        "default_tools_approval_mode": "writes",
        "tool_timeout_sec": 3600,
    }


def block(manage):
    lines = [BEGIN, "[mcp_servers.youtube]"]
    lines.extend(f"{k} = {json.dumps(v, ensure_ascii=False)}" for k, v in registration(manage).items())
    return "\n".join([*lines, END])


def render(original, manage, *, remove=False):
    config = tomllib.loads(original)
    new = block(manage)
    previous = config.get("mcp_servers", {}).get("youtube")
    if previous is None:
        if remove:
            return original
        if BEGIN in original or END in original:
            raise Problem("Unexpected managed section. Inspect config.toml before running setup.")
        result = original + ("\n\n" if original else "") + new + "\n"
    else:
        matches = [block(mode) for mode in (False, True) if original.count(block(mode)) == 1]
        if len(matches) != 1 or previous not in (registration(False), registration(True)):
            raise Problem(
                "An unrelated or customized youtube server already exists. No configuration changed."
            )
        result = original.replace(matches[0], "" if remove else new)
    if remove:
        del config["mcp_servers"]["youtube"]
        if not config["mcp_servers"] and "mcp_servers" not in tomllib.loads(result):
            del config["mcp_servers"]
    else:
        config.setdefault("mcp_servers", {})["youtube"] = registration(manage)
    if tomllib.loads(result) != config:
        raise Problem("Cannot isolate [mcp_servers.youtube] in config.toml. No configuration changed.")
    return result


def read_config(path):
    return path.read_bytes().decode() if path.exists() else ""


def save(path, original, result):
    if result == original:
        return
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, mode="w", encoding="utf-8", delete_on_close=False
    ) as fp:
        fp.write(result)
        fp.close()
        if path.is_symlink() or read_config(path) != original:
            raise Problem("Config is a symlink or has changed. Check config.toml and try again.")
        os.replace(fp.name, path)


def main():
    parser = argparse.ArgumentParser(
        description="Connect the local YouTube MCP to Codex for this macOS user."
    )
    parser.add_argument(
        "--manage", action="store_true", help="enable management tools and request write scope"
    )
    parser.add_argument("--login", action="store_true", help="force a new browser login for this mode")
    parser.add_argument("--remove", action="store_true", help="unregister this server, keep credentials")
    args = parser.parse_args()
    if args.remove and (args.manage or args.login):
        parser.error("--remove cannot be combined with --manage or --login")
    path = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "config.toml"
    original = read_config(path)
    result = render(original, args.manage, remove=args.remove)
    if args.remove:
        save(path, original, result)
        print("YouTube server unregistered. Revoke OAuth access in Google Account if no longer needed.")
        return
    client = auth.desktop_client(secure_file=True)
    if args.login or not auth.refresh_token(client, args.manage):
        auth.login(args.manage)
    response = auth.get_token(client, args.manage)
    granted = response.get("scope", "").split()
    if granted and any(auth.SCOPE_PREFIX + s not in granted for s in auth.scopes(args.manage)):
        raise Problem("Insufficient scopes. Rerun setup in the same mode with --login.")
    save(path, original, result)
    mode = "management with write approvals" if args.manage else "read-only"
    print(f"Configured youtube ({mode}) in {path}. Restart the MCP server in Codex.")


if __name__ == "__main__":
    try:
        main()
    except Problem as error:
        sys.exit(str(error))
    except (OSError, ValueError, KeyboardInterrupt) as error:
        sys.exit(f"Setup stopped ({type(error).__name__}). Check permissions and config.toml.")
