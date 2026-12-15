"""Scan the Git index. Never print the matching contents or credential filenames."""

import re
import subprocess
import sys
from pathlib import Path

FORBIDDEN = re.compile(
    r"(^|/)(\.env|\.venv|client_secret|credentials|token|secrets/)|"
    r"\.(jsonl?|key|pem|p12|log|csv|tsv|db|mov|mp4|m4v|mkv|webm|jpg|jpeg|png)$",
    re.I,
)
SENSITIVE = re.compile(
    rb"GOCSPX-[a-zA-Z0-9_-]{12,}|ya29\.[a-zA-Z0-9_-]{12,}|1//[a-zA-Z0-9_-]{20,}|"
    rb"AIza[0-9A-Za-z_-]{35}|[0-9]{6,}-[\w-]+\.apps\.googleusercontent\.com|"
    rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|"
    rb"(?:gh[pousr]_|github_pat_)[a-zA-Z0-9_]{20,}|/Users/[\w.-]+/"
)


def main():
    root = Path(__file__).resolve().parents[1]
    names = subprocess.check_output(["git", "ls-files", "-z"], cwd=root).split(b"\0")
    count = 0
    for name in filter(None, names):
        path = name.decode()
        if FORBIDDEN.search(path):
            sys.exit("A tracked path may contain local credentials or media. Review git status.")
        contents = subprocess.check_output(["git", "show", ":" + path], cwd=root)
        if b"\x00" in contents or SENSITIVE.search(contents):
            sys.exit("Binary or sensitive data in Git index. Inspect staged changes locally.")
        count += 1
    print(f"Git index checked ({count} files).")


if __name__ == "__main__":
    main()
