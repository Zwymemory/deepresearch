"""Immutable, content-addressed worker sources and contracts; never contains runtime credentials."""
import fcntl
import hashlib
import json
import re
import shutil
import tempfile
from pathlib import Path


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _hash(value):
    return hashlib.sha256(value).hexdigest()


def _sources(root):
    files = {}
    for prefix in ("workflow-service/src", "contracts"):
        base = root / prefix
        if (not base.is_dir()
                or any((root / Path(*Path(prefix).parts[:n])).is_symlink()
                       for n in range(1, len(Path(prefix).parts) + 1))):
            raise RuntimeError("执行服务源码或契约目录不可用。")
        for file in sorted(base.rglob("*")):
            if file.is_symlink():
                raise RuntimeError("执行服务版本包拒绝符号链接。")
            if not file.is_file() or "__pycache__" in file.parts or file.suffix == ".pyc":
                continue
            if file.name.startswith("."):
                raise RuntimeError("执行服务版本包拒绝隐藏配置文件。")
            content = file.read_bytes()
            if len(content) > 2 * 1024 * 1024:
                raise RuntimeError("执行服务源码文件超过版本包容量。")
            files[file.relative_to(root).as_posix()] = content
    if not files or sum(map(len, files.values())) > 32 * 1024 * 1024:
        raise RuntimeError("执行服务版本包容量不合规。")
    return files


def verify_bundle(releases, digest):
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise RuntimeError("执行服务版本标识无效。")
    folder = Path(releases) / ("worker-" + digest)
    if folder.is_symlink() or not folder.is_dir():
        raise RuntimeError("执行服务版本包不存在。")
    manifest_file = folder / "manifest.json"
    if manifest_file.is_symlink() or not manifest_file.is_file():
        raise RuntimeError("执行服务版本清单不存在。")
    try:
        manifest = json.loads(manifest_file.read_text())
    except (ValueError, OSError):
        raise RuntimeError("执行服务版本清单无法读取。") from None
    if not isinstance(manifest, dict) or _hash(_canonical(manifest)) != digest:
        raise RuntimeError("执行服务版本清单校验失败。")
    actual = {}
    for file in folder.rglob("*"):
        if file.is_symlink():
            raise RuntimeError("执行服务版本包出现符号链接。")
        if file.is_file() and file != manifest_file:
            actual[file.relative_to(folder).as_posix()] = _hash(file.read_bytes())
    if actual != manifest:
        raise RuntimeError("执行服务版本包内容已变化；未覆盖正在使用的版本。")
    return folder


def matching_worker_bundle(releases, pair_path, backend_identity):
    """A restarted worker must use the release paired with the still-running JVM."""
    try:
        pair = json.loads(Path(pair_path).read_text())
        if not isinstance(pair, dict) or pair["backend_identity"] != backend_identity:
            raise ValueError("Backend release changed")
        return verify_bundle(releases, pair["worker_sha256"])
    except (OSError, ValueError, KeyError):
        raise RuntimeError("当前后端缺少匹配的执行服务版本，请先 stop 再 start。") from None


def freeze_worker_sources(root, releases):
    root, releases = Path(root).resolve(), Path(releases)
    releases.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (releases / "worker-bundle.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        files = _sources(root)
        manifest = {path: _hash(content) for path, content in files.items()}
        digest = _hash(_canonical(manifest))
        destination = releases / ("worker-" + digest)
        if destination.exists() or destination.is_symlink():
            return verify_bundle(releases, digest), digest
        stage = Path(tempfile.mkdtemp(prefix="worker-stage-", dir=releases))
        try:
            for relative, content in files.items():
                target = stage / relative
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                target.write_bytes(content)
                target.chmod(0o400)
            (stage / "manifest.json").write_bytes(_canonical(manifest))
            (stage / "manifest.json").chmod(0o400)
            if {path: _hash(content) for path, content in _sources(root).items()} != manifest:
                raise RuntimeError("生成版本包时源码发生变化，请重试。")
            stage.rename(destination)
        except BaseException:
            if stage.exists():
                shutil.rmtree(stage)
            raise
        return verify_bundle(releases, digest), digest
