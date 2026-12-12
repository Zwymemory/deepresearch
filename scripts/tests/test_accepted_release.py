"""Actual artifact hashes and real launcher orchestration; external processes are substituted."""
import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from accepted_release import accepted_release, record_accepted  # noqa: E402
from runtime_bundle import freeze_worker_sources  # noqa: E402
import local_services as svc  # noqa: E402


@pytest.fixture
def release(tmp_path):
    root = tmp_path / "project"
    for name, text in [("workflow-service/src/app.py", "VERSION=1"), ("contracts/schema.json", '{"v":1}')]:
        f = root / name; f.parent.mkdir(parents=True, exist_ok=True); f.write_text(text)
    state = root / "target/local-services"
    bundle, digest = freeze_worker_sources(root, state / "releases")
    jar_sha = hashlib.sha256(b"accepted-java").hexdigest()
    jar = state / "releases" / (jar_sha + ".jar"); jar.write_bytes(b"accepted-java")
    record_accepted(state, jar_sha, digest, "wf-accepted")
    (root / "workflow-service/src/app.py").write_text("VERSION=2 # not yet accepted")
    (root / "contracts/schema.json").write_text('{"v":2}')
    (root / "target/deepresearch-0.0.1-SNAPSHOT.jar").write_bytes(b"unaccepted-java")
    return root, state, jar, bundle, digest


def test_default_accepted_pair_ignores_later_java_python_and_contract_worktree_changes(release):
    root, state, jar, bundle, digest = release
    value = accepted_release(state)
    assert value["jar"] == jar and value["worker"] == bundle and value["worker_sha256"] == digest
    assert (bundle / "contracts/schema.json").read_text() == '{"v":1}'
    assert (root / "contracts/schema.json").read_text() == '{"v":2}'
    assert (root / "target/deepresearch-0.0.1-SNAPSHOT.jar").read_bytes() == b"unaccepted-java"


@pytest.mark.parametrize("damage", ["jar", "worker", "unknown_schema", "bad_hash", "symlink", "missing_jar"])
def test_corrupt_accepted_pair_is_rejected_without_building_a_substitute(release, damage):
    _, state, jar, bundle, _ = release
    manifest = state / "accepted-release.json"
    if damage == "jar": jar.write_bytes(b"tampered")
    elif damage == "worker":
        f = bundle / "workflow-service/src/app.py"; f.chmod(0o600); f.write_text("tampered")
    elif damage == "missing_jar": jar.unlink()
    elif damage == "symlink":
        saved = state / "elsewhere.json"; manifest.rename(saved); manifest.symlink_to(saved)
    else:
        value = json.loads(manifest.read_text())
        value["schema_version" if damage == "unknown_schema" else "backend_jar_sha256"] = "invalid"
        manifest.write_text(json.dumps(value))
    with pytest.raises(RuntimeError, match="未回退到未验收源码"):
        accepted_release(state)


def test_failed_approval_never_replaces_the_last_good_pointer(release):
    _, state, _, _, digest = release
    before = (state / "accepted-release.json").read_bytes()
    with pytest.raises(RuntimeError): record_accepted(state, "0" * 64, digest, "wf-not-accepted")
    assert (state / "accepted-release.json").read_bytes() == before
    assert not list(state.glob("accepted-release-*.json"))


@pytest.mark.parametrize("build_current", [False, True])
def test_real_start_uses_approved_pair_unless_explicitly_building_current(release, monkeypatch, build_current):
    root, state, jar, bundle, _ = release
    frontend = root / "frontend"; (frontend / "node_modules/vite").mkdir(parents=True)
    (frontend / "package.json").write_text('{}')
    python = root / "workflow-service/.venv/bin/python"
    python.parent.mkdir(parents=True); python.write_text("not executed by this test")
    cfg = {key: "test-private-setting" for key in ["DEEPSEEK_API_KEY", "RAGFLOW_API_KEY", "RAGFLOW_DATASET_IDS",
        "POSTGRES_PASSWORD", "WORKFLOW_DB_PASSWORD", "DEEPRESEARCH_JWT_SECRET",
        "DEEPRESEARCH_INTERNAL_JWT_SECRET", "DEEPRESEARCH_MCP_JWT_SECRET"]}
    cfg["FRONTEND_DIR"] = str(frontend)
    (state / "config.json").write_text(json.dumps(cfg))
    monkeypatch.setattr(svc, "ROOT", root); monkeypatch.setattr(svc, "STATE", state)
    processes, launched, builds = {}, {}, []
    monkeypatch.setattr(svc, "owned", lambda name: processes.get(name))
    monkeypatch.setattr(svc, "dataset", lambda *_: None)
    monkeypatch.setattr(svc, "verify_knowledge", lambda *_: None)
    monkeypatch.setattr(svc, "database_owned", lambda: True)
    monkeypatch.setattr(svc, "free", lambda *_: None)
    monkeypatch.setattr(svc, "ready", lambda *_: True)
    monkeypatch.setattr(svc.shutil, "which", lambda name, **_: "/tools/" + name)
    def run(args, **_):
        if args[0] == "mvn": builds.append(True)
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(svc.subprocess, "run", run)
    def command(args, **_):
        return "/java" if args[0] == "/usr/libexec/java_home" else "available"
    monkeypatch.setattr(svc, "command", command)
    def launch(name, args, env, *_):
        launched[name] = {"args": args, "pythonpath": env.get("PYTHONPATH")}
        processes[name] = {"pid": len(processes) + 1, "identity": "owned-" + name}
    monkeypatch.setattr(svc, "launch", launch)
    before = (state / "accepted-release.json").read_bytes()
    svc.start(build_current=build_current)
    assert bool(builds) is build_current
    if not build_current:
        assert launched["backend"]["args"][-1] == str(jar)
        assert launched["worker"]["pythonpath"] == str(bundle / "workflow-service/src")
    else:
        assert launched["backend"]["args"][-1] != str(jar)
        assert launched["worker"]["pythonpath"] != str(bundle / "workflow-service/src")
    assert (state / "accepted-release.json").read_bytes() == before
    pair = json.loads((state / "release-pair.json").read_text())
    assert pair["backend_identity"] == "owned-backend"


def test_explicit_dev_build_refuses_to_replace_running_owned_services(monkeypatch):
    monkeypatch.setattr(svc, "owned", lambda _: {"identity": "active"})
    with pytest.raises(RuntimeError, match="构建当前源码前请先 stop"):
        svc.start(build_current=True)
