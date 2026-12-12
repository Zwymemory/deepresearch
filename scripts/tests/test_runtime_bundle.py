"""Real file hashes/snapshots and tampering boundaries; no services or model calls."""
import sys
import json
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from runtime_bundle import freeze_worker_sources, verify_bundle, matching_worker_bundle  # noqa: E402


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "source"
    for name, text in [("workflow-service/src/main.py", "OLD = 1\n"),
                       ("contracts/schema.json", '{"version": 1}')]:
        file = root / name
        file.parent.mkdir(parents=True)
        file.write_text(text)
    return root, tmp_path / "releases"


def test_contract_only_change_creates_a_new_release_without_overwriting_running_sources(source):
    root, releases = source
    old, first = freeze_worker_sources(root, releases)
    assert freeze_worker_sources(root, releases) == (old, first)
    (root / "contracts/schema.json").write_text('{"version": 2}')
    new, second = freeze_worker_sources(root, releases)
    assert first != second
    assert (old / "contracts/schema.json").read_text() == '{"version": 1}'
    assert (new / "contracts/schema.json").read_text() == '{"version": 2}'
    assert verify_bundle(releases, first) == old
    assert not list(releases.glob("worker-stage-*"))


def test_tampering_or_injected_unmanifested_bytecode_is_rejected_instead_of_repaired(source):
    root, releases = source
    folder, digest = freeze_worker_sources(root, releases)
    extra = folder / "workflow-service/src/__pycache__/main.cpython-312.pyc"
    extra.parent.mkdir()
    extra.write_bytes(b"unexpected bytecode")
    with pytest.raises(RuntimeError, match="内容已变化"):
        freeze_worker_sources(root, releases)
    extra.unlink()
    target = folder / "workflow-service/src/main.py"
    target.chmod(0o600)
    target.write_text("CHANGED = 2\n")
    with pytest.raises(RuntimeError, match="内容已变化"):
        verify_bundle(releases, digest)
    assert target.read_text() == "CHANGED = 2\n"


def test_symlinks_and_hidden_configuration_are_not_copied(source):
    root, releases = source
    secret = root / "workflow-service/src/.env"
    secret.write_text("PRIVATE")
    with pytest.raises(RuntimeError, match="隐藏配置"):
        freeze_worker_sources(root, releases)
    secret.unlink()
    (root / "contracts/link.json").symlink_to(root / "contracts/schema.json")
    with pytest.raises(RuntimeError, match="符号链接"):
        freeze_worker_sources(root, releases)
    assert not list(releases.glob("worker-stage-*"))


def test_partial_worker_restart_uses_paired_old_contract_and_rejects_another_backend(source):
    root, releases = source
    old, digest = freeze_worker_sources(root, releases)
    pair = releases / "pair.json"
    pair.write_text(json.dumps({"backend_identity": "owned-java-release-A", "worker_sha256": digest}))
    (root / "contracts/schema.json").write_text('{"version": 2}')
    new, _ = freeze_worker_sources(root, releases)
    assert new != old
    assert matching_worker_bundle(releases, pair, "owned-java-release-A") == old
    with pytest.raises(RuntimeError, match="缺少匹配"):
        matching_worker_bundle(releases, pair, "another-java-release")
    pair.unlink()
    with pytest.raises(RuntimeError, match="缺少匹配"):
        matching_worker_bundle(releases, pair, "owned-java-release-A")


def test_concurrent_source_change_discards_only_its_stage_and_allows_clean_retry(source, monkeypatch):
    import runtime_bundle

    root, releases = source
    original = runtime_bundle._sources
    calls = 0

    def changing(directory):
        nonlocal calls
        result = original(directory)
        calls += 1
        if calls == 1:
            (root / "contracts/schema.json").write_text('{"version": 2}')
        return result

    monkeypatch.setattr(runtime_bundle, "_sources", changing)
    with pytest.raises(RuntimeError, match="源码发生变化"):
        freeze_worker_sources(root, releases)
    assert not list(releases.glob("worker-stage-*"))
    assert not list(releases.glob("worker-" + "[0-9a-f]" * 64))
    monkeypatch.setattr(runtime_bundle, "_sources", original)
    folder, digest = freeze_worker_sources(root, releases)
    assert verify_bundle(releases, digest) == folder
    assert (folder / "contracts/schema.json").read_text() == '{"version": 2}'
