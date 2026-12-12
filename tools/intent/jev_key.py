"""Prompt privately and replace the per-user file only after TypeSafe validates a key."""

import getpass
import http.client
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def prompt():
    if sys.platform != "darwin":
        if not sys.stdin.isatty():
            raise SystemExit("Use a private interactive terminal")
        return getpass.getpass("TypeSafe API key (validated with api.typesafe.ai): ").encode()
    dialog = """
    try
        tell current application
            activate
            set r to display dialog "验证 TypeSafe 官方密钥。仅请求模型列表，成功后覆盖 ~/.config/deepresearch/jev.key。" default answer "" with hidden answer buttons {"取消", "验证并保存"} default button "验证并保存" cancel button "取消" with title "DeepResearch · Jev" giving up after 300
            if gave up of r then return ""
            return text returned of r
        end tell
    on error
        return ""
    end try
    """
    return subprocess.run(["/usr/bin/osascript", "-e", dialog], capture_output=True, check=True).stdout


def validate(key):
    connection = http.client.HTTPSConnection("api.typesafe.ai", timeout=15)
    try:
        connection.request("GET", "/v1/models", headers={"Authorization": b"Bearer " + key})
        return connection.getresponse().status
    except (OSError, http.client.HTTPException):
        raise SystemExit("TypeSafe unavailable. Previous file unchanged.") from None
    finally:
        connection.close()


def save(folder, raw):
    key = raw.strip()
    if key.lower().startswith(b"bearer "):
        key = key[7:].strip()
    if not 8 <= len(key) <= 1024 or not all(33 <= c <= 126 for c in key):
        raise SystemExit("Cancelled or invalid key format. Previous file unchanged.")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = folder / "jev.key"
    if folder.is_symlink() or folder.stat().st_uid != os.getuid() or folder.stat().st_mode & 0o022 or target.is_symlink():
        raise SystemExit("Expected a private configuration directory")
    status = validate(key)
    if status != 200:
        raise SystemExit(f"TypeSafe HTTP {status}. Previous file unchanged.")
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as output:
        try:
            os.fchmod(output.fileno(), 0o600)
            output.write(key + b"\n")
            output.flush()
            os.replace(output.name, target)
        finally:
            Path(output.name).unlink(missing_ok=True)


if __name__ == "__main__":
    save(Path.home() / ".config/deepresearch", prompt())
    print("Saved ~/.config/deepresearch/jev.key with mode 0600.")
