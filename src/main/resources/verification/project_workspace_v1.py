"""Trusted host controller. Model-authored code runs only in an unnetworked Docker container.

stdin supplies server configuration and an authenticated MCP delegation, never a shell command.
All receipts are immutable observations; an inspection is explicitly not a test execution.
"""
import contextlib
import datetime as dt
import difflib
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath

PROFILE = "project-workspace/1"
MAX_RECEIPT = 5500
MAX_LOG = 65536


class Denied(ValueError):
    pass


def strict_json(value):
    def pairs(items):
        out = {}
        for key, item in items:
            if key in out:
                raise Denied("PROJECT_DUPLICATE_FIELD")
            out[key] = item
        return out
    return json.loads(value, object_pairs_hook=pairs)


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(value if isinstance(value, bytes) else value.encode()).hexdigest()


def utc():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def require(condition, code):
    if not condition:
        raise Denied(code)


def save(path, value):
    temporary = path.with_name(path.name + ".new-" + uuid.uuid4().hex)
    temporary.write_text(canonical(value), encoding="utf-8")
    temporary.replace(path)


def relative(value):
    require(isinstance(value, str) and 0 < len(value) <= 240 and "\\" not in value
            and "\x00" not in value and not value.startswith("/"), "PROJECT_PATH_DENIED")
    path = PurePosixPath(value)
    require(all(p not in {"..", "."} and not p.startswith(".") for p in path.parts)
            and str(path) == value, "PROJECT_PATH_DENIED")
    return value


def replacement(before, after):
    """An exact small replacement derived from an observed verified diff, never generated code."""
    start = 0
    while start < min(len(before), len(after)) and before[start] == after[start]:
        start += 1
    old_end, new_end = len(before), len(after)
    while old_end > start and new_end > start and before[old_end - 1] == after[new_end - 1]:
        old_end -= 1
        new_end -= 1
    for context in range(0, 81, 8):
        left, right = max(0, start - context), min(len(before), old_end + context)
        old = before[left:right]
        new = after[left:new_end + right - old_end]
        if old and new and old != new and before.count(old) == 1 and max(len(old), len(new)) <= 350:
            return {'before': old, 'after': new}
    return None


class Controller:
    def __init__(self, config, principal):
        self.config, self.principal = config, principal
        self.root = Path(config["artifacts"]).resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.receipts = self.root / "receipts"
        self.receipts.mkdir(exist_ok=True, mode=0o700)
        self.docker = config.get("docker", "/usr/local/bin/docker")

    def docker_call(self, arguments, timeout=15):
        # No shell, no inherited API keys, no Docker socket mounted in the container.
        env = {"PATH": "/usr/local/bin:/usr/bin:/bin:/opt/homebrew/bin",
               "HOME": self.config.get("docker_home", str(Path.home())),
               "LANG": "en_US.UTF-8"}
        if self.config.get("docker_host"):
            env["DOCKER_HOST"] = self.config["docker_host"]
        return subprocess.run([self.docker, *arguments], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=env, timeout=timeout, check=False)

    def binding(self, workspace):
        require(isinstance(workspace, str) and re.fullmatch(r"[a-z0-9-]{1,64}", workspace),
                "PROJECT_WORKSPACE_DENIED")
        found = [b for b in self.config["workspaces"] if b["id"] == workspace
                 and b["tenant_id"] == self.principal["tenant_id"]
                 and b["owner_id"] == self.principal["owner_id"]]
        require(len(found) == 1, "PROJECT_WORKSPACE_DENIED")
        registered = dict(found[0])
        require('default_task_mode' not in registered or registered['default_task_mode'] == 'inspect',
                'PROJECT_CONFIGURATION_INVALID')
        registered["root"] = str(Path(registered["root"]).resolve(strict=True))
        fingerprint = digest(canonical({"workspace": registered, "image": self.config["image"]}))
        frozen = self.principal.get("registration_sha256")
        require(frozen is None or fingerprint == frozen, "PROJECT_REGISTRATION_CHANGED")
        return found[0]

    @contextlib.contextmanager
    def locked(self, workspace, create=True):
        binding = self.binding(workspace)
        key = digest(canonical([self.principal["tenant_id"], self.principal["owner_id"],
                                self.principal["run_id"], workspace]))
        directory = self.root / "runs" / key
        if create:
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        require(directory.is_dir(), "PROJECT_OPEN_FIRST")
        with (directory / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield binding, directory

    def snapshot(self, binding, directory):
        require(not (directory / "state.json").exists(), "PROJECT_SNAPSHOT_ALREADY_EXISTS")
        require(not any((directory / name).exists() or (directory / name).is_symlink()
                        for name in ['workspace', 'base']), 'PROJECT_SNAPSHOT_INCOMPLETE')
        staging = directory / ('snapshot-stage-' + uuid.uuid4().hex)
        staging.mkdir(mode=0o700)
        moved = []
        try:
            state = self.materialize_snapshot(binding, staging)
            for name in ['workspace', 'base']:
                (staging / name).rename(directory / name)
                moved.append(directory / name)
            # Commit the state only after both complete source copies exist.
            (staging / 'state.json').rename(directory / 'state.json')
            return state
        except BaseException:
            # Remove only directories moved by this call, never source/user files.
            if not (directory / 'state.json').exists():
                for path in moved:
                    shutil.rmtree(path)
            raise
        finally:
            shutil.rmtree(staging)

    def materialize_snapshot(self, binding, directory):
        require(not (directory / "state.json").exists(), "PROJECT_SNAPSHOT_ALREADY_EXISTS")
        original = Path(binding["root"]).resolve(strict=True)
        workspace, base = directory / "workspace", directory / "base"
        workspace.mkdir(mode=0o700)
        (workspace / "target").mkdir()  # Mountpoint exists before a read-only parent bind.
        base.mkdir(mode=0o700)
        manifest, total = {}, 0
        # Only actual build sources and the POM. Never copy Git state, env files,
        # private config, target, credentials, model weights or sibling projects.
        files = [original / "pom.xml", *sorted((original / "src").rglob("*"))]
        for source in files:
            require(not source.is_symlink(), "PROJECT_SOURCE_SYMLINK_DENIED")
            if source.is_dir():
                continue
            path = source.relative_to(original).as_posix()
            require(source.resolve().is_relative_to(original), "PROJECT_PATH_DENIED")
            if path != "pom.xml":
                require(path.startswith(("src/main/", "src/test/")), "PROJECT_SOURCE_DENIED")
                if source.suffix not in {".java", ".py", ".xml", ".sql", ".yml", ".json", ".txt", ".html"}:
                    continue
                require(not any(x in path.lower() for x in ["application-local", "credential", ".env"]),
                        "PROJECT_SECRET_PATH_DENIED")
            content = source.read_bytes()
            require(len(content) <= 1048576, "PROJECT_FILE_TOO_LARGE")
            total += len(content)
            require(len(manifest) < 1000 and total <= 16777216, "PROJECT_SNAPSHOT_TOO_LARGE")
            manifest[path] = digest(content)
            for root in [workspace, base]:
                dest = root / path
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(content)
        # Detect concurrent edits while materializing the snapshot.
        require(all(digest((original / path).read_bytes()) == sha for path, sha in manifest.items()),
                "PROJECT_SOURCE_CHANGED_DURING_SNAPSHOT")
        state = {"workspace": binding["id"], "base_snapshot_sha256": digest(canonical(manifest)),
                 "manifest": manifest, "created_at": utc(), "patches": [], "jobs": []}
        save(directory / "state.json", state)
        return state

    def state(self, directory):
        require((directory / "state.json").is_file(), "PROJECT_OPEN_FIRST")
        return strict_json((directory / "state.json").read_text())

    def review(self, workspace):
        """Read-only owner view. Never starts/polls a job or creates evidence receipts."""
        with self.locked(workspace, create=False) as (binding, directory):
            state = self.state(directory)
            revision, manifest = self.revision(directory, state)
            protected = {p: sha for p, sha in manifest.items()
                         if p.startswith("src/test/") or p == "pom.xml"}
            contract = digest(canonical(protected))
            protected_unchanged = all(manifest[p] == sha for p, sha in state['manifest'].items()
                                      if p not in binding['editable_paths'])
            jobs = [self.job(directory, identity) for identity in state['jobs']]
            baseline = [j for j in jobs if j['state'] == 'COMPLETED'
                        and j['revision'] == state['base_snapshot_sha256']
                        and (j.get('result', {}).get('failures', 0)
                             + j.get('result', {}).get('errors', 0)) > 0
                        and j.get('result', {}).get('exit_code', 1) != 0]
            passed = [j for j in jobs if j['state'] == 'COMPLETED' and j['revision'] == revision
                      and j.get('result', {}).get('passed') is True
                      and j.get('result', {}).get('test_contract_sha256') == contract]
            matching = [j for j in passed if any(
                b['profile'] == j['profile'] and b['selector'] == j['selector']
                and b['expected_tests'] == j['expected_tests'] and b['image'] == j['image']
                and b.get('result', {}).get('test_contract_sha256') == contract for b in baseline)]
            active = any(j['state'] in {'CREATED', 'RUNNING', 'UNKNOWN'} for j in jobs)
            ready = bool(matching) and protected_unchanged and not active
            remaining, diffs = 7500, []
            for path in dict.fromkeys(p['path'] for p in state['patches']):
                old = (directory / 'base' / path).read_bytes().decode('utf-8')
                new = (directory / 'workspace' / path).read_bytes().decode('utf-8')
                diff = ''.join(difflib.unified_diff(old.splitlines(True), new.splitlines(True),
                                                   fromfile='before/' + path, tofile='after/' + path))
                shown = diff[:remaining]
                remaining -= len(shown)
                diffs.append({'path': path, 'file_sha256': manifest[path],
                              'diff': shown, 'truncated': len(shown) < len(diff)})
            return {'schema_version': 'project-workspace-review/1', 'workspace': workspace,
                    'base_snapshot_sha256': state['base_snapshot_sha256'],
                    'workspace_revision': revision, 'deployed': False,
                    'patch_count': len(state['patches']), 'changes': diffs,
                    'protected_files_unchanged': protected_unchanged,
                    'current_patch_verified': ready, 'active_jobs': active,
                    'tests': [{k: j.get(k) for k in ['id', 'profile', 'state', 'revision']}
                              | {'result': {k: j.get('result', {}).get(k) for k in [
                                  'tests', 'failures', 'errors', 'skipped', 'exit_code', 'passed',
                                  'test_contract_sha256']},
                                 'applies_to_current_workspace': j['revision'] == revision}
                              for j in jobs]}

    def revision(self, directory, state):
        manifest = {}
        for path in state["manifest"]:
            file = directory / "workspace" / path
            require(file.is_file() and not file.is_symlink(), "PROJECT_SNAPSHOT_TAMPERED")
            manifest[path] = digest(file.read_bytes())
        return digest(canonical(manifest)), manifest

    def receipt(self, directory, state, operation, data, files=None, parents=None):
        revision, _ = self.revision(directory, state)
        identity = "verify-" + str(uuid.uuid4())
        value = {"schema_version": "verification-receipt/1", "artifact_id": identity,
                 "profile": PROFILE, "operation": operation, "workspace": state["workspace"],
                 "base_snapshot_sha256": state["base_snapshot_sha256"],
                 "workspace_revision": revision, "completed_at": utc(),
                 "scope": "actual registered project snapshot; isolated changes only; not deployed production",
                 **data}
        if operation == 'poll_test':
            while len(canonical(value)) > MAX_RECEIPT and value.get('log_excerpt'):
                value['log_excerpt'] = value['log_excerpt'][len(value['log_excerpt']) // 2 + 1:]
                value['diagnostics_truncated'] = True
        if operation == 'patch':
            # A patch is already applied: metadata previews must never turn a
            # successful mutation into a receipt-capacity failure. Exact hashes
            # and the complete read-only diff remain available for review.
            while len(canonical(value)) > MAX_RECEIPT and value.get('observed_reads'):
                value['observed_reads'].pop(0)
                value['observed_reads_truncated'] = True
            while len(canonical(value)) > MAX_RECEIPT and value.get('diff'):
                value['diff'] = value['diff'][:len(value['diff']) // 2]
                value['truncated'] = True
        text = canonical(value)
        require(len(text) <= MAX_RECEIPT, "PROJECT_RESULT_TOO_LARGE_REDUCE_RANGE")
        artifact = self.receipts / identity
        artifact.mkdir(mode=0o700)
        hashes = {}
        for name, source in (files or {}).items():
            require(re.fullmatch(r"[a-zA-Z0-9_.-]{1,100}", name), "PROJECT_ARTIFACT_INVALID")
            shutil.copyfile(source, artifact / name)
            hashes[name] = digest((artifact / name).read_bytes())
        (artifact / "receipt.json").write_text(text, encoding="utf-8")
        save(artifact / "integrity.json", {"receipt_sha256": digest(text), "files": hashes,
                                           "parent_receipts": parents or [],
                                           "owner": self.principal, "workspace": state["workspace"]})
        return {"id": identity, "text": text,
                "title": "真实项目测试回执" if operation == "poll_test" else "真实项目工程操作回执（非测试结论）"}

    def read_receipt(self, identity, depth=0):
        require(depth <= 2, 'PROJECT_ARTIFACT_PARENT_INVALID')
        require(re.fullmatch(r"verify-[0-9a-f-]{36}", identity) is not None,
                "PROJECT_ARTIFACT_INVALID")
        directory = self.receipts / identity
        text = (directory / "receipt.json").read_text(encoding="utf-8")
        integrity = strict_json((directory / "integrity.json").read_text())
        if self.principal:
            require(all(self.principal.get(key) == integrity['owner'].get(key)
                        for key in ['tenant_id', 'owner_id', 'run_id']),
                    'PROJECT_ARTIFACT_OWNER_MISMATCH')
            frozen = self.principal.get('registration_sha256')
            require(frozen is None or frozen == integrity['owner'].get('registration_sha256'),
                    'PROJECT_ARTIFACT_OWNER_MISMATCH')
        self.principal = integrity["owner"]
        self.binding(integrity["workspace"])  # Revoked workspace access invalidates later reads.
        require(digest(text) == integrity["receipt_sha256"], "PROJECT_ARTIFACT_CHANGED")
        require(all(digest((directory / path).read_bytes()) == sha
                    for path, sha in integrity["files"].items()), "PROJECT_ARTIFACT_CHANGED")
        parents = integrity.get('parent_receipts', [])
        require(isinstance(parents, list) and len(parents) <= 2, 'PROJECT_ARTIFACT_PARENT_INVALID')
        for parent in parents:
            reader = Controller(self.config, {})
            original = strict_json(reader.read_receipt(parent, depth + 1))
            require(original.get('profile') == PROFILE and original.get('operation') == 'poll_test'
                    and original.get('state') == 'COMPLETED' and original.get('passed') is True
                    and original.get('workspace') == integrity['workspace']
                    and all(reader.principal.get(k) == self.principal.get(k)
                            for k in ['tenant_id', 'owner_id']), 'PROJECT_ARTIFACT_PARENT_INVALID')
        return text

    def history(self, binding, current, manifest):
        prior = self.principal.get('prior_passes')
        require(isinstance(prior, list) and len(prior) <= 24, 'PROJECT_HISTORY_DISABLED')
        items, parents, seen = [], [], set()
        for candidate in prior:
            try:
                run = candidate['run_id']
                require(isinstance(run, str) and re.fullmatch(r'wf-[0-9a-f-]{36}', run)
                        and run != self.principal['run_id'], 'PROJECT_HISTORY_SOURCE_INVALID')
                reader = Controller(self.config, {})
                proof = strict_json(reader.read_receipt(candidate['artifact_id']))
                require(all(reader.principal.get(k) == self.principal.get(k)
                            for k in ['tenant_id', 'owner_id']) and reader.principal['run_id'] == run
                        and proof.get('workspace') == binding['id']
                        and proof.get('profile') == PROFILE and proof.get('operation') == 'poll_test'
                        and proof.get('passed') is True and proof.get('state') == 'COMPLETED',
                        'PROJECT_HISTORY_SOURCE_INVALID')
                source = Controller(self.config, {**self.principal, 'run_id': run})
                view = source.review(binding['id'])
                if not view['current_patch_verified'] or proof.get('tested_revision') != view['workspace_revision']:
                    continue
                with source.locked(binding['id'], create=False) as (_, directory):
                    state = source.state(directory)
                    revision, source_manifest = source.revision(directory, state)
                    require(revision == view['workspace_revision'], 'PROJECT_HISTORY_SOURCE_CHANGED')
                    for change in view['changes']:
                        path = change['path']
                        if path not in binding['editable_paths'] or path not in manifest:
                            continue
                        before = (directory / 'base' / path).read_bytes().decode('utf-8')
                        after = (directory / 'workspace' / path).read_bytes().decode('utf-8')
                        before_hash, after_hash = digest(before), digest(after)
                        require(before_hash == state['manifest'][path]
                                and after_hash == source_manifest[path], 'PROJECT_HISTORY_SOURCE_CHANGED')
                        if manifest[path] not in {before_hash, after_hash}:
                            continue
                        key = (path, before_hash, after_hash, proof['test_contract_sha256'])
                        if key in seen:
                            continue
                        proposal = replacement(before, after) if manifest[path] == before_hash else None
                        if proposal:
                            proposal.update(operation='patch', path=path, expected_sha256=manifest[path])
                        item = {'source_run_id': run, 'source_test_receipt_id': candidate['artifact_id'],
                                'path': path, 'base_file_sha256': before_hash,
                                'verified_file_sha256': after_hash, 'current_file_sha256': manifest[path],
                                'same_file_preimage': manifest[path] == before_hash,
                                'current_matches_verified_postimage': manifest[path] == after_hash,
                                'requires_current_test': True, 'historical_only': True,
                                'copy_proposal': proposal, 'diff_excerpt': change['diff'][:800],
                                'diff_truncated': change['truncated'] or len(change['diff']) > 800,
                                'historical_test': {k: proof.get(k) for k in [
                                    'tests', 'failures', 'errors', 'exit_code', 'test_profile',
                                    'tested_revision', 'test_contract_sha256', 'test_image_sha256']}}
                        if len(canonical([*items, item])) > 4300:
                            continue
                        items.append(item)
                        parents.append(candidate['artifact_id'])
                        seen.add(key)
                        if len(items) == 2:
                            return items, parents
            except (Denied, OSError, ValueError, KeyError, TypeError):
                continue  # Unavailable, changed or foreign history never becomes a reusable fact.
        return items, parents

    def execute(self, spec):
        require(isinstance(spec, dict) and spec.get("profile") == PROFILE, "PROJECT_SPEC_INVALID")
        op = spec.get("operation")
        schemas = {"open": set(), "list": {"prefix", "offset"}, "read": {"path", "start", "end"},
                   "search": {"query", "prefix", "offset"}, "patch": {"path", "before", "after", "expected_sha256"},
                   "diff": {"path"}, "start_test": {"test_profile"},
                   "read_log": {"job_id", "start", "end"},
                   "poll_test": {"job_id"}, "cancel_test": {"job_id"}, "status": set(),
                   "history": set()}
        require(op in schemas and not set(spec) - ({"profile", "operation", "workspace"} | schemas[op]),
                "PROJECT_SPEC_INVALID")
        with self.locked(spec.get("workspace")) as (binding, directory):
            state = self.snapshot(binding, directory) if op == "open" and not (directory / "state.json").exists() else self.state(directory)
            revision, manifest = self.revision(directory, state)
            data, artifacts, parents = {"state": "OBSERVED", "test_executed": False}, {}, []
            if op in {"open", "status"}:
                data.update(file_count=len(manifest), editable_paths=binding["editable_paths"],
                            test_profiles=[{"id": p["id"], "selector": p["selector"], "expected_tests": p["expected_tests"]}
                                           for p in binding["test_profiles"]], jobs=state["jobs"][-4:])
            elif op == 'history':
                items, parents = self.history(binding, state, manifest)
                data.update(items=items, historical_only=True, requires_current_test=True,
                            bounded=True, selection_limit=2)
                key = digest(canonical({'revision': revision, 'items': items}))
                cached = state.get('history_receipts', {}).get(key)
                if cached:
                    return {'id': cached, 'text': self.read_receipt(cached),
                            'title': '真实项目工程操作回执（非测试结论）'}
            elif op == "list":
                prefix = spec.get("prefix", "src/")
                require(isinstance(prefix, str) and ".." not in prefix and not prefix.startswith("/"), "PROJECT_PATH_DENIED")
                offset = spec.get("offset", 0)
                require(type(offset) is int and 0 <= offset <= 1000, "PROJECT_RANGE_INVALID")
                matches = sorted(p for p in manifest if p.startswith(prefix))
                data.update(paths=matches[offset:offset + 15], next_offset=offset + 15 if offset + 15 < len(matches) else None)
            elif op in {"read", "diff"}:
                path = relative(spec.get("path"))
                require(path in manifest, "PROJECT_FILE_NOT_IN_SNAPSHOT")
                current = (directory / "workspace" / path).read_bytes().decode("utf-8")
                data.update(path=path, file_sha256=manifest[path])
                if op == "read":
                    lines = current.splitlines()
                    start, end = spec.get("start", 1), spec.get("end", 20)
                    require(type(start) is int and type(end) is int and 1 <= start <= end
                            and end <= 100000 and start <= len(lines), "PROJECT_RANGE_INVALID")
                    shown, length, last = [], 0, start - 1
                    for i in range(start - 1, min(end, start + 59, len(lines))):
                        line = f"{i + 1}: {lines[i]}"
                        if length + len(line) + 1 > 3000:
                            break
                        shown.append(line)
                        length += len(line) + 1
                        last = i + 1
                    require(shown, "PROJECT_SINGLE_LINE_TOO_LARGE_USE_SEARCH")
                    data.update(start=start, end=last, requested_end=end, total_lines=len(lines),
                                next_start=last + 1 if last < len(lines) else None,
                                complete_file=start == 1 and last == len(lines), content="\n".join(shown))
                    # A new UUID must not make an identical code read look like progress.
                    # Reuse the exact immutable original for already observed ranges of
                    # this complete workspace revision. Changed code always gets a new one.
                    for prior in state.get('read_receipts', []):
                        if (prior['revision'] == revision and prior['path'] == path
                                and prior['start'] <= start and prior['end'] >= last):
                            text = self.read_receipt(prior['artifact_id'])
                            return {'id': prior['artifact_id'], 'text': text,
                                    'title': '真实项目工程操作回执（非测试结论）'}
                else:
                    original = (directory / "base" / path).read_bytes().decode("utf-8")
                    diff = "".join(difflib.unified_diff(original.splitlines(True), current.splitlines(True),
                                                     fromfile="before/" + path, tofile="after/" + path))
                    data.update(diff=diff[:3500], truncated=len(diff) > 3500)
            elif op == 'read_log':
                job = self.job(directory, spec.get('job_id'))
                require(job['id'] in state['jobs'], 'PROJECT_JOB_DENIED')
                require(job['state'] in {'COMPLETED', 'ERROR', 'TIMED_OUT', 'CANCELLED'},
                        'PROJECT_TEST_POLL_FIRST')
                path = directory / 'jobs' / job['id'] / 'process.log'
                require(path.is_file() and not path.is_symlink(), 'PROJECT_LOG_UNAVAILABLE')
                content = path.read_bytes()
                require(digest(content) == job.get('result', {}).get('log_sha256'),
                        'PROJECT_LOG_CHANGED')
                lines = content.decode(errors='replace').splitlines()
                start, end = spec.get('start', 1), spec.get('end', 60)
                require(type(start) is int and type(end) is int and 1 <= start <= end
                        and end <= 100000 and start <= len(lines), 'PROJECT_RANGE_INVALID')
                shown, length, last = [], 0, start - 1
                for i in range(start - 1, min(end, start + 59, len(lines))):
                    line = f'{i + 1}: {lines[i]}'
                    if length + len(line) + 1 > 3000:
                        break
                    shown.append(line)
                    length += len(line) + 1
                    last = i + 1
                require(shown, 'PROJECT_SINGLE_LINE_TOO_LARGE_USE_TEST_DETAILS')
                data.update(job_id=job['id'], tested_revision=job['revision'],
                            log_sha256=job['result']['log_sha256'], start=start, end=last,
                            total_lines=len(lines), next_start=last + 1 if last < len(lines) else None,
                            content='\n'.join(shown))
            elif op == "search":
                query, prefix = spec.get("query"), spec.get("prefix", "src/")
                require(isinstance(query, str) and 1 <= len(query) <= 80, "PROJECT_QUERY_INVALID")
                require(isinstance(prefix, str) and ".." not in prefix and not prefix.startswith("/"), "PROJECT_PATH_DENIED")
                paging = self.principal.get('search_paging_policy') == 'project-search-paging/1'
                offset = spec.get('offset', 0)
                require(type(offset) is int and 0 <= offset <= 1000
                        and (paging or 'offset' not in spec), 'PROJECT_RANGE_INVALID')
                search_key = digest(canonical([revision, query, prefix, offset]))
                cached = state.get('search_receipts', {}).get(search_key)
                if cached:
                    return {'id': cached, 'text': self.read_receipt(cached),
                            'title': '真实项目工程操作回执（非测试结论）'}
                matches = []
                paths = (sorted(manifest, key=lambda p: (p not in binding['editable_paths'], p))
                         if paging else sorted(manifest))
                for path in paths:
                    if path.startswith(prefix):
                        for i, line in enumerate((directory / "workspace" / path).read_bytes().decode("utf-8").splitlines(), 1):
                            if query in line:
                                matches.append({"path": path, "line": i, "text": line[:160], "file_sha256": manifest[path]})
                                if len(matches) >= offset + 9:
                                    break
                    if len(matches) >= offset + 9:
                        break
                data.update(matches=matches[offset:offset + 8],
                            results_may_be_truncated=len(matches) > offset + 8,
                            query=query, prefix=prefix)
                if paging:
                    data.update(offset=offset, next_offset=offset + 8
                                if len(matches) > offset + 8 else None,
                                ordering='editable_paths_first_then_path_and_line')
            elif op == "patch":
                require((self.principal.get('permission_mode') or binding.get('default_task_mode'))
                        != 'inspect', 'PROJECT_READ_ONLY')
                path = relative(spec.get("path"))
                require(path in binding["editable_paths"] and path in manifest, "PROJECT_PATCH_PATH_DENIED")
                require(spec.get("expected_sha256") == manifest[path], "PROJECT_PATCH_STALE")
                require(state.get("baseline_failed") is True, "PROJECT_BASELINE_FAILURE_REQUIRED")
                require(not any(self.job(directory, j)["state"] == "RUNNING" for j in state["jobs"]), "PROJECT_TEST_RUNNING")
                before, after = spec.get("before"), spec.get("after")
                require(isinstance(before, str) and before and isinstance(after, str)
                        and len(before) <= 2000 and len(after) <= 2000 and before != after, "PROJECT_PATCH_INVALID")
                file = directory / "workspace" / path
                text = file.read_bytes().decode("utf-8")
                require(text.count(before) == 1, "PROJECT_PATCH_MATCH_NOT_UNIQUE")
                changed = text.replace(before, after, 1)
                require(len(changed.encode()) <= 1048576 and len(state["patches"]) < 24, "PROJECT_PATCH_LIMIT")
                observed_reads = []
                for prior in state.get('read_receipts', [])[-8:]:
                    actual = json.loads(self.read_receipt(prior['artifact_id']))
                    observed_reads.append({key: actual[key] for key in [
                        'path', 'start', 'end', 'file_sha256', 'workspace_revision', 'artifact_id']})
                file.write_bytes(changed.encode("utf-8"))
                patch = {"path": path, "before_sha256": manifest[path], "after_sha256": digest(changed)}
                state["patches"].append(patch)
                base = (directory / 'base' / path).read_bytes().decode('utf-8')
                diff = "".join(difflib.unified_diff(base.splitlines(True), changed.splitlines(True),
                                                  fromfile="before/" + path, tofile="after/" + path))
                data.update(state="PATCH_APPLIED_TO_ISOLATED_COPY", patch=patch, deployed=False,
                            diff=diff[:3000], truncated=len(diff) > 3000,
                            observed_reads=observed_reads,
                            observed_reads_truncated=len(state.get('read_receipts', [])) > 8,
                            observed_reads_authority='Previously returned exact code ranges; '
                                'not a test result or proof of understanding.',
                            diff_scope='base_to_current', base_file_sha256=state['manifest'][path])
            elif op == "start_test":
                profiles = [p for p in binding["test_profiles"] if p["id"] == spec.get("test_profile")]
                require(len(profiles) == 1, "PROJECT_TEST_PROFILE_DENIED")
                profile = profiles[0]
                old = [self.job(directory, j) for j in state["jobs"]]
                require(not any(j["state"] == "RUNNING" for j in old), "PROJECT_TEST_RUNNING")
                known = [j for j in old if j["revision"] == revision and j["profile"] == profile["id"]]
                if known:
                    data.update(state="REUSED_JOB", job_id=known[-1]["id"], test_executed=False)
                else:
                    require(len(old) < 6, "PROJECT_TEST_LIMIT")
                    job = self.start_job(binding, directory, state, profile, revision)
                    data.update(state="RUNNING", job_id=job["id"], test_executed=True)
            elif op in {"poll_test", "cancel_test"}:
                job = self.job(directory, spec.get("job_id"))
                require(job["id"] in state["jobs"], "PROJECT_JOB_DENIED")
                if op == "cancel_test" and job["state"] == "RUNNING":
                    self.docker_call(["stop", "--time", "2", job["container_id"]])
                    job["cancelled"] = True
                job, artifacts = self.poll_job(directory, job, wait=op == "poll_test")
                if (job["state"] == "COMPLETED"
                        and job["result"].get("failures", 0) + job["result"].get("errors", 0) > 0
                        and job['result'].get('exit_code') != 0
                        and job["revision"] == state["base_snapshot_sha256"]):
                    state["baseline_failed"] = True
                data.update(job.get("result", {}), state=job["state"], job_id=job["id"],
                            tested_revision=job["revision"], test_executed=True,
                            applies_to_current_workspace=job["revision"] == revision)
            save(directory / "state.json", state)
            result = self.receipt(directory, state, op, data, artifacts, parents=parents)
            if op == 'read':
                state['read_receipts'] = [*state.get('read_receipts', []), {
                    'revision': revision, 'path': data['path'], 'start': data['start'],
                    'end': data['end'], 'artifact_id': result['id'],
                }][-128:]
                save(directory / 'state.json', state)
            if op == 'history':
                cache = state.setdefault('history_receipts', {})
                cache[key] = result['id']
                state['history_receipts'] = dict(list(cache.items())[-4:])
                save(directory / 'state.json', state)
            if op == 'search':
                cache = state.setdefault('search_receipts', {})
                cache[search_key] = result['id']
                state['search_receipts'] = dict(list(cache.items())[-32:])
                save(directory / 'state.json', state)
            return result

    def job(self, directory, identity):
        require(isinstance(identity, str) and re.fullmatch(r"job-[0-9a-f]{32}", identity), "PROJECT_JOB_DENIED")
        path = directory / "jobs" / identity / "job.json"
        require(path.is_file(), "PROJECT_JOB_DENIED")
        return strict_json(path.read_text())

    def start_job(self, binding, directory, state, profile, revision):
        _, current = self.revision(directory, state)
        require(all(current[p] == sha for p, sha in state["manifest"].items()
                    if p not in binding["editable_paths"]), "PROJECT_PROTECTED_FILE_CHANGED")
        image = self.config["image"]
        require(re.fullmatch(r"sha256:[0-9a-f]{64}", image), "PROJECT_IMAGE_MUST_BE_PINNED")
        repository = Path(self.config["maven_repository"]).resolve(strict=True)
        require(repository.is_dir(), "PROJECT_DEPENDENCIES_UNAVAILABLE")
        identity = "job-" + uuid.uuid4().hex
        folder = directory / "jobs" / identity
        output = folder / "output"
        output.mkdir(parents=True, mode=0o700)
        (output / "tmp").mkdir()
        settings = folder / "settings.xml"
        settings.write_text('<settings xmlns="http://maven.apache.org/SETTINGS/1.2.0"/>')
        protected = {p: sha for p, sha in state["manifest"].items() if p.startswith("src/test/") or p == "pom.xml"}
        command = ["create", "--name", "dr-project-" + identity, "--network", "none",
                   "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--read-only",
                   "--pids-limit", "256", "--memory", "2g", "--cpus", "2",
                   "--user", f"{os.getuid()}:{os.getgid()}", "--log-opt", "max-size=1m",
                   "--label", "deepresearch.project-job=" + identity,
                   "--tmpfs", "/tmp:rw,nosuid,nodev,size=256m",
                   "--mount", f"type=bind,src={directory / 'workspace'},dst=/workspace,readonly",
                   "--mount", f"type=bind,src={output},dst=/workspace/target",
                   "--mount", f"type=bind,src={repository},dst=/m2,readonly",
                   "--mount", f"type=bind,src={settings},dst=/settings.xml,readonly",
                   "--env", "HOME=/tmp", "--env", "MAVEN_CONFIG=/tmp/.m2",
                   "--env", "MAVEN_OPTS=-Djansi.tmpdir=/workspace/target/tmp -Djansi.graceful=true",
                   "--workdir", "/workspace", "--entrypoint", "/usr/bin/timeout", image,
                   "--signal=TERM", "--kill-after=5s", "180s", "/usr/share/maven/bin/mvn",
                   "-o", "-B", "-ntp", "-s", "/settings.xml", "-Dmaven.repo.local=/m2",
                   "-Duser.home=/tmp", "-Daether.syncContext.named.factory=noop",
                   "-Dtest=" + profile["selector"], "-DfailIfNoTests=true", "test"]
        result = self.docker_call(command)
        require(result.returncode == 0, "PROJECT_CONTAINER_CREATE_FAILED")
        container = result.stdout.decode().strip()
        require(re.fullmatch(r"[0-9a-f]{64}", container), "PROJECT_CONTAINER_ID_INVALID")
        job = {"id": identity, "container_id": container, "state": "CREATED", "profile": profile["id"],
               "selector": profile["selector"], "expected_tests": profile["expected_tests"],
               "revision": revision, "test_contract_sha256": digest(canonical(protected)),
               "protected_files_unchanged": True,
               "image": image, "created_at": utc(), "started_epoch": time.time()}
        save(folder / "job.json", job)  # Persist the identity before any execution.
        state["jobs"].append(identity)
        save(directory / "state.json", state)
        started = self.docker_call(["start", container])
        if started.returncode != 0:
            job["state"] = "UNKNOWN"
            save(folder / "job.json", job)
            raise Denied("PROJECT_CONTAINER_START_UNKNOWN")
        job["state"] = "RUNNING"
        save(folder / "job.json", job)
        return job

    def poll_job(self, directory, job, wait=True):
        folder = directory / "jobs" / job["id"]
        for attempt in range(11 if wait else 1):
            inspected = self.docker_call(["inspect", job["container_id"]])
            require(inspected.returncode == 0, "PROJECT_CONTAINER_RESULT_UNKNOWN")
            found = strict_json(inspected.stdout.decode())[0]
            require(found["Id"] == job["container_id"]
                    and found["Config"]["Labels"].get("deepresearch.project-job") == job["id"]
                    and found["Image"] == job["image"], "PROJECT_CONTAINER_IDENTITY_CHANGED")
            require(found["HostConfig"]["NetworkMode"] == "none"
                    and found["HostConfig"]["ReadonlyRootfs"] is True, "PROJECT_CONTAINER_POLICY_CHANGED")
            if not found["State"]["Running"]:
                break
            if attempt < 10 and wait:
                time.sleep(1)
        if found["State"]["Running"]:
            return job, {}
        log = self.docker_call(["logs", "--tail", "1000", job["container_id"]])
        raw = log.stdout + log.stderr
        (folder / "process.log").write_bytes(raw[-MAX_LOG:])
        xmls = sorted((folder / "output" / "surefire-reports").glob("TEST-*.xml"))
        reports = []
        totals = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
        failed, details, suites_seen = [], [], set()
        selectors = job['selector'].split(',')
        require(1 <= len(selectors) <= 4 and len(set(selectors)) == len(selectors)
                and all(re.fullmatch(r'(?:[A-Za-z_$][A-Za-z0-9_$]*\.)*[A-Za-z_$][A-Za-z0-9_$]*', s)
                        for s in selectors), 'PROJECT_TEST_SELECTOR_INVALID')
        for path in xmls:
            output = folder / 'output'
            require(path.resolve().is_relative_to(output.resolve())
                    and not any(p.is_symlink() for p in [path, *path.parents]
                                if p == output or output in p.parents)
                    and path.stat().st_size < 1048576, "PROJECT_TEST_REPORT_INVALID")
            # Standard library parser; reject DTD/entity declarations explicitly.
            content = path.read_bytes()
            require(b"<!DOCTYPE" not in content and b"<!ENTITY" not in content, "PROJECT_TEST_REPORT_INVALID")
            suite = ET.fromstring(content)
            matches = [s for s in selectors if (suite.get('name') == s if '.' in s
                                                else suite.get('name', '').split('.')[-1] == s)]
            require(suite.tag == 'testsuite' and len(matches) == 1
                    and matches[0] not in suites_seen, 'PROJECT_TEST_REPORT_INVALID')
            suites_seen.add(matches[0])
            cases = suite.findall('testcase')
            actual = {'tests': len(cases),
                      'failures': sum(c.find('failure') is not None for c in cases),
                      'errors': sum(c.find('error') is not None for c in cases),
                      'skipped': sum(c.find('skipped') is not None for c in cases)}
            for key in totals:
                value = int(suite.get(key, "0"))
                require(0 <= value <= job["expected_tests"] and value == actual[key],
                        "PROJECT_TEST_REPORT_INVALID")
                totals[key] += value
            for case in suite.findall("testcase"):
                if case.find("failure") is not None or case.find("error") is not None:
                    failed.append(case.get("name", "unknown")[:160])
                    problem = case.find('failure')
                    if problem is None:
                        problem = case.find('error')
                    causes = [line.strip() for line in (problem.text or '').splitlines()
                              if line.strip().startswith('Caused by:')]
                    if len(details) < 2:
                        details.append({'test': case.get('name', 'unknown')[:100],
                                        'message': problem.get('message', '')[:160],
                                        'root_cause': causes[-1][:300] if causes else '',
                                        'type': problem.get('type', '')[:100]})
            reports.append(path)
        exit_code = found["State"]["ExitCode"]
        require(totals["failures"] + totals["errors"] + totals["skipped"] <= totals["tests"], "PROJECT_TEST_REPORT_INVALID")
        completed = (bool(reports) and suites_seen == set(selectors)
                     and totals["tests"] == job["expected_tests"] and totals["skipped"] == 0)
        job["state"] = "CANCELLED" if job.get("cancelled") else "TIMED_OUT" if exit_code == 124 else "COMPLETED" if completed else "ERROR"
        job["result"] = {**totals, "exit_code": exit_code,
                         "test_profile": job["profile"], "test_selector": job["selector"],
                         "test_image_sha256": job["image"],
                         "passed": completed and exit_code == 0 and totals["failures"] == totals["errors"] == 0,
                         "test_contract_sha256": job["test_contract_sha256"], "failed_tests": failed[:12],
                         "failure_details": details,
                         "protected_files_unchanged": job.get('protected_files_unchanged', False),
                         "log_sha256": digest((folder / "process.log").read_bytes()),
                         "log_excerpt": raw.decode(errors="replace")[-1500:]}
        save(folder / "job.json", job)
        artifacts = {"process.log": folder / "process.log"}
        artifacts.update({f"report-{i}.xml": path for i, path in enumerate(reports)})
        return job, artifacts


def main():
    value = strict_json(sys.stdin.read(262145))
    controller = Controller(value["config"], value.get("principal", {}))
    if value.get("read_id"):
        result = {"text": controller.read_receipt(value["read_id"])}
        result['owner_scope'] = {k: controller.principal.get(k) for k in [
            'tenant_id', 'owner_id', 'run_id', 'registration_sha256']}
    elif value.get('review_workspace'):
        result = controller.review(value['review_workspace'])
    else:
        result = controller.execute(strict_json(value["request"]))
    print(canonical(result))


if __name__ == "__main__":
    try:
        main()
    except Denied as error:
        print(canonical({"errorCode": str(error)}))
        sys.exit(2)
    except Exception:
        # Never expose server paths, configuration, credentials or raw daemon errors.
        print(canonical({"errorCode": "PROJECT_OPERATION_FAILED"}))
        sys.exit(3)
