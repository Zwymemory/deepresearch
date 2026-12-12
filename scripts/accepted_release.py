"""Select an accepted local pair without compiling or reading mutable application sources."""
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

from runtime_bundle import verify_bundle

VERSION = "accepted-local-release/1"


def accepted_release(state):
    state = Path(state)
    record = state / "accepted-release.json"
    if not record.exists() and not record.is_symlink():
        return None
    try:
        if record.is_symlink():
            raise ValueError("symlink")
        value = json.loads(record.read_text())
        if (value.get("schema_version") != VERSION
                or any(not isinstance(value.get(k), str) or not re.fullmatch(r"[0-9a-f]{64}", value[k])
                       for k in ("backend_jar_sha256", "worker_sha256"))):
            raise ValueError("manifest")
        releases = state / "releases"
        if releases.is_symlink():
            raise ValueError("symlink")
        jar = releases / (value["backend_jar_sha256"] + ".jar")
        if jar.is_symlink() or not jar.is_file() or hashlib.sha256(jar.read_bytes()).hexdigest() != value["backend_jar_sha256"]:
            raise ValueError("jar")
        worker = verify_bundle(releases, value["worker_sha256"])
        return {**value, "jar": jar, "worker": worker}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
        raise RuntimeError("已验收版本校验失败；未回退到未验收源码，请检查 accepted-release.json 和 releases。") from None


def record_accepted(state, jar_sha256, worker_sha256, run_id):
    """Call only after actual acceptance and successful data-preserving deployment."""
    state = Path(state)
    value = {"schema_version": VERSION, "backend_jar_sha256": jar_sha256,
             "worker_sha256": worker_sha256, "accepted_run_id": run_id}
    fd, name = tempfile.mkstemp(prefix="accepted-release-", suffix=".json", dir=state)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w") as output:
            json.dump(value, output, ensure_ascii=False, indent=2)
        # Verify the exact artifacts before replacing the last approved pointer.
        if not all(isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v) for v in [jar_sha256, worker_sha256]):
            raise RuntimeError("版本标识无效。")
        if (state / "releases").is_symlink():
            raise RuntimeError("版本目录拒绝符号链接。")
        jar = state / "releases" / (jar_sha256 + ".jar")
        if jar.is_symlink() or not jar.is_file() or hashlib.sha256(jar.read_bytes()).hexdigest() != jar_sha256:
            raise RuntimeError("后端已验收版本不存在或已变化。")
        verify_bundle(state / "releases", worker_sha256)
        temporary.replace(state / "accepted-release.json")
    finally:
        temporary.unlink(missing_ok=True)
