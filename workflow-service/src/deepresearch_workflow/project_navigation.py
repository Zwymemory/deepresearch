"""Navigation for actual project observations; never a factual or completion verdict."""
import hashlib
import json
import re


def repeated_code_original(state):
    """Recover one already authorized immutable code original, never choose a code fix."""
    binding = state.get('context_snapshot', {}).get('code_workspace_binding')
    if binding and binding.get('auto_evidence_policy') == 'project-read-evidence/1':
        # New runs checkpoint the original on its first returned file read.
        # Never backfill an old candidate or replace a failed child's identity.
        return None
    observations = state.get('observations', [])
    if not binding or not observations or state.get('no_progress', 0) < 1:
        return None
    last = observations[-1]
    value = last.get('verification', {})
    if (last.get('action') != 'search' or last.get('tool') != 'run_verification'
            or not isinstance(value, dict) or value.get('profile') != 'project-workspace/1'
            or value.get('workspace') != binding.get('workspace_id')
            or value.get('operation') != 'read'):
        return None
    artifact = value.get('artifact_id', '')
    if not isinstance(artifact, str) or not re.fullmatch(r'verify-[0-9a-f-]{36}', artifact):
        return None
    source = 'verification:' + artifact
    authorized = False
    for candidate in state.get('candidates', []):
        if candidate.get('source_id') == source:
            try:
                authorized = json.loads(candidate.get('content', '')) == value
            except (ValueError, TypeError):
                pass
    if not authorized or any(
        e.get('source', {}).get('source_id') == source
        and e.get('availability') == 'available' and e.get('freshness') == 'fresh'
        and e.get('validity') == 'unassessed' for e in state.get('evidence', [])
    ):
        return None
    return source


def navigation(state, binding):
    workspace = binding["workspace_id"]
    pages, job, files, tests, changes, historical = {}, None, {}, {}, [], []
    base_revision = current_revision = history = None
    searches, report_reads = [], []
    report_policy = binding.get('report_originals') == 'project-report-originals/1'
    # Recent observations intentionally keep only eight entries. Reconstruct project
    # working memory from the durable receipts instead of forgetting earlier pages.
    observations, seen = [], set()
    for candidate in state.get('candidates', []):
        if candidate.get('origin', {}).get('tool') != 'run_verification':
            continue
        try:
            value = json.loads(candidate.get('content', ''))
            if isinstance(value, dict) and value.get('artifact_id'):
                observations.append({'verification': value})
                seen.add(value['artifact_id'])
        except (ValueError, TypeError):
            pass
    for observation in state.get('observations', []):
        if observation.get('tool') != 'run_verification':
            continue
        value = observation.get('verification')
        if not isinstance(value, dict) or value.get('artifact_id') not in seen:
            observations.append(observation)
    for observation in observations:
        value = observation.get("verification")
        if (not isinstance(value, dict) or value.get("profile") != "project-workspace/1"
                or value.get("workspace") != workspace):
            continue
        base_revision = value.get('base_snapshot_sha256', base_revision)
        current_revision = value.get('workspace_revision', current_revision)
        if value.get('operation') == 'search':
            paging = binding.get('search_paging_policy') == 'project-search-paging/1'
            matches = value.get('matches', [])
            relevant = [row for row in matches if row.get('path') in binding.get(
                'editable_paths', []) or row.get('path', '').startswith('src/test/')]
            entry = {'source_id': 'verification:' + value['artifact_id'],
                     'query': value.get('query'), 'prefix': value.get('prefix'),
                     'matches': (relevant or matches)[:8 if paging else 4],
                     'results_may_be_truncated': value.get('results_may_be_truncated')}
            if paging and type(value.get('next_offset')) is int:
                entry['next_search_operation'] = {
                    'operation': 'search', 'query': value.get('query'),
                    'prefix': value.get('prefix'), 'offset': value['next_offset']}
            if not searches or entry['matches'] != searches[-1]['matches']:
                searches.append(entry)
        if value.get('operation') == 'history':
            history = {'source_id': 'verification:' + value['artifact_id'],
                       'items': value.get('items', []), 'historical_only': True,
                       'requires_current_test': True}
        if value.get("operation") == "read" and value.get("path"):
            row = {k: value.get(k) for k in ["path", "start", "end", "total_lines",
                                            "next_start", "file_sha256"]}
            if type(row["next_start"]) is int:
                row["next_page_query"] = json.dumps({
                    "profile": "project-workspace/1", "workspace": workspace,
                    "operation": "read", "path": row["path"], "start": row["next_start"],
                    "end": min(row["next_start"] + 59, row["total_lines"]),
                }, ensure_ascii=False, separators=(",", ":"))
            pages[value["path"]] = row
            file = files.setdefault(value['path'], {
                "file_sha256": value['file_sha256'], "ranges": [],
                "total_lines": value['total_lines'],
            })
            if file['file_sha256'] != value['file_sha256']:
                file.update(file_sha256=value['file_sha256'], ranges=[],
                            total_lines=value['total_lines'])
            entry = {k: value.get(k) for k in ["start", "end", "content"]}
            entry['source_id'] = 'verification:' + value.get('artifact_id', '')
            if report_policy:
                report_reads.append({**{k: value.get(k) for k in [
                    'path', 'start', 'end', 'file_sha256']}, 'source_id': entry['source_id']})
            if entry not in file['ranges']:
                file['ranges'].append(entry)
        if value.get('operation') in {'patch', 'diff'}:
            changes.append({k: value.get(k) for k in [
                'operation', 'path', 'patch', 'diff', 'truncated', 'workspace_revision',
            ]} | {'source_id': 'verification:' + value.get('artifact_id', '')})
            if value['operation'] == 'patch':
                patch = value.get('patch', {})
                path = patch.get('path')
                if path in files and files[path]['file_sha256'] != patch.get('after_sha256'):
                    historical.append({'path': path, **files.pop(path),
                                       'current_revision': False})
                    pages.pop(path, None)
        if value.get("operation") in {"start_test", "poll_test"} and value.get("job_id"):
            job = {k: value.get(k) for k in ["job_id", "state", "tests", "failures", "errors"]}
            tests[value['job_id']] = {
                k: value.get(k) for k in ["job_id", "state", "tests", "failures", "errors",
                    "exit_code", "passed", "tested_revision", "test_contract_sha256",
                    "applies_to_current_workspace", "failed_tests"]
            } | {"source_id": "verification:" + value['artifact_id']}
            if report_policy:
                tests[value['job_id']]['test_profile'] = value.get('test_profile')
            if job["state"] == "RUNNING":
                job["poll_query"] = json.dumps({
                    "profile": "project-workspace/1", "workspace": workspace,
                    "operation": "poll_test", "job_id": job["job_id"],
                }, separators=(",", ":"))
    anchors = constructor_excerpts(files) if binding.get(
        'code_navigation_policy') == 'project-code-index/1' else []
    remaining, omitted = 18000, 0
    for path, file in [*files.items(), *((v['path'], v) for v in historical)]:
        covered = 0
        for row in sorted(file['ranges'], key=lambda r: r['start']):
            if row['start'] > covered + 1:
                break
            covered = max(covered, row['end'])
        file['complete_file_read'] = covered >= file['total_lines']
        page = pages.get(path, {}) if file.get('current_revision') is not False else {}
        page['complete_file_read'] = file['complete_file_read']
        if file['complete_file_read']:
            page.pop('next_page_query', None)
        else:
            page['next_page_query'] = json.dumps({
                'profile': 'project-workspace/1', 'workspace': workspace, 'operation': 'read',
                'path': path, 'start': covered + 1, 'end': min(covered + 60, file['total_lines']),
            }, separators=(',', ':'))
        visible = []
        for row in file['ranges']:
            size = len(row.get('content') or '')
            if size <= remaining:
                visible.append(row)
                remaining -= size
            else:
                omitted += 1
        file['omitted_read_ranges'] = len(file['ranges']) - len(visible)
        file['ranges'] = visible
    baselines = [t for t in tests.values() if t.get('state') == 'COMPLETED'
                 and t.get('tested_revision') == base_revision]
    revised = [t for t in tests.values() if t.get('state') == 'COMPLETED'
               and t.get('tested_revision') == current_revision
               and current_revision != base_revision]
    patched = any(c['operation'] == 'patch' for c in changes)
    if (binding.get('planning_policy') in {
            'project-execution-planning/3', 'project-execution-planning/4'}
            and binding.get('permission_mode') == 'inspect' and baselines and not patched):
        phase, next_step = 'inspection_evidence_pending', (
            'The registered baseline has finished. Read actual code/test originals and '
            'report its real result. Inspection needs no patch; a failed baseline is a '
            'valid finding, never permission to repair or a claim that tests passed.')
    elif not baselines:
        phase, next_step = 'baseline_pending', (
            'Read necessary code/tests and run the registered baseline.')
    elif any((t.get('failures') or 0) + (t.get('errors') or 0) > 0
             for t in baselines) and not patched:
        phase, next_step = 'repair_pending', (
            'If the user requested a repair: the baseline reproduced the failure. Diagnose the '
            'observed implementation and apply your own isolated patch now; the requested repair '
            'is not finished. Do not replace implementation with a report of the failure.')
    elif patched and not revised:
        phase, next_step = 'retest_pending', (
            'Inspect the actual diff and test the current revision with the SAME profile.')
    elif patched and any(t.get('passed') is True for t in revised):
        phase, next_step = 'report_evidence_pending', (
            'Read_source originals for the cause code, actual patch/diff, baseline and revised '
            'test results before checking claims. Open/list receipts cannot prove those facts.')
    else:
        phase, next_step = 'diagnosis_pending', (
            'Use the actual results to diagnose; do not claim an untested repair.')
    originals = {}
    for record in state.get('evidence', []):
        artifact = record.get('source', {}).get('locator', {}).get('artifact_id')
        if artifact:
            originals['verification:' + artifact] = record.get('evidence_id')
    needed = []
    if patched:
        latest_changes = {}
        for item in changes:
            path = item.get('path') or (item.get('patch') or {}).get('path')
            latest_changes[path] = item
        for item in [*latest_changes.values(), *baselines, *revised]:
            source = item['source_id']
            if source not in originals and source not in {r['source_id'] for r in needed}:
                needed.append({'action': 'read_source', 'source_id': source,
                               'purpose': 'Actual change' if item in changes else 'Completed test'})
    report_roles = None
    if report_policy and phase in {'report_evidence_pending', 'inspection_evidence_pending'}:
        completed = [*baselines, *revised]
        profiles = {t.get('test_profile') for t in completed}
        selectors = [s for profile in binding.get('test_profiles', [])
                     if profile['id'] in profiles for s in profile['selector'].split(',')]
        sources = [*needed]
        for row in completed:
            sources.append({'action': 'read_source', 'source_id': row['source_id'],
                            'purpose': 'Completed project test', 'role': 'test_result'})
        for row in report_reads:
            path = row['path']
            current_file = files.get(path, {})
            if current_file.get('file_sha256') != row['file_sha256']:
                continue
            selected_test = path.startswith('src/test/') and any(
                (path == 'src/test/java/' + name.replace('.', '/') + '.java'
                 if '.' in name else path.endswith('/' + name + '.java'))
                for name in selectors)
            if path not in binding.get('editable_paths', []) and not selected_test:
                continue
            sources.append({'action': 'read_source', **row,
                            'role': 'test_source' if selected_test else 'implementation_source',
                            'purpose': 'Exact protected test assertions' if selected_test
                            else 'Exact current implementation'})
        unique = {r['source_id']: r for r in sources}
        needed = [r for source, r in unique.items() if source not in originals][:16]
        report_roles = {
            'version': 'project-report-originals/1', 'trusted_as_evidence': False,
            'total_originals': len(unique),
            'pending_count': sum(source not in originals for source in unique),
            'sources': [{**row, 'evidence_id': originals.get(source)}
                        for source, row in list(unique.items())[-16:]],
            'instruction': 'Passing test counts do not describe their assertions. For claims '
            'about behavior or absent model calls, read the exact protected test-source '
            'originals as well as current implementation and completed test results. '
            'These references are navigation only; the evidence checker still decides '
            'whether each Claim answers its own original requirement.'}
    result = {
        "schema_version": "project-operation-navigation/1", "trusted_as_evidence": False,
        "read_source_boundary": "read_source only freezes an ALREADY RETURNED receipt. It "
            "cannot read a file or its next lines. To obtain more code, choose action=search, "
            "tool=run_verification and the next_page_query JSON string. Project observations "
            "are not web-search snippets; another project operation may follow without first "
            "reading its receipt. Read completed test originals before final checking.",
        "progress_boundary": "complete_file_read=true means ALL file lines were already "
            "observed across pages of this exact file hash, even if recent observations moved "
            "on. Do not reread that file to remember it; its exact ranges remain below. Once "
            "the necessary code and tests are read, run the baseline test rather than loop "
            "over those same files. No test_runs means no actual test has run yet.",
        "read_pages": list(pages.values())[-4:], "latest_test": job,
        "observed_files": files, "test_runs": list(tests.values())[-6:],
        "changes": changes[-12:],
        "historical_files": historical[-4:],
        "execution_progress": {'phase': phase, 'next_step': next_step,
                               'authority': 'Observed operations; no semantic completion verdict.'},
        "missing_report_originals": needed,
        "verified_project_history": history,
        "omitted_code_ranges": omitted,
    }
    if binding.get('code_navigation_policy') == 'project-code-index/1':
        result.update(constructor_read_excerpts=anchors, recent_code_searches=searches[-2:])
    if report_roles is not None:
        result['report_originals'] = report_roles
    return (bounded_navigation(result) if binding.get('wire_policy') == 'project-wire-budget/1'
            else result)


def constructor_excerpts(files):
    """Lexical pointers to observed Java constructor ranges, never inferred code facts."""
    result, remaining = [], 4000
    for path, file in files.items():
        if not path.endswith('.java'):
            continue
        name = path.rsplit('/', 1)[-1][:-5]
        pattern = re.compile(r'\b' + re.escape(name) + r'\s*\(')
        for row in file['ranges']:
            lines = row.get('content', '').splitlines()
            for index, line in enumerate(lines):
                # A constructor declaration, not a `new Class(...)` usage.
                if not pattern.search(line) or not re.search(r'\b(public|protected|private)\s+'
                        + re.escape(name) + r'\s*\(', line):
                    continue
                text = '\n'.join(lines[index:index + 4])
                if len(text.encode()) > remaining:
                    continue
                result.append({'path': path, 'file_sha256': file['file_sha256'],
                               'source_id': row['source_id'], 'excerpt': text,
                               'read_range_start': row['start'], 'read_range_end': row['end'],
                               'authority': 'Exact observed code only; not a test result.'})
                remaining -= len(text.encode())
                break
    return result[:8]


def bounded_navigation(value):
    """Bound only duplicate helper previews; original evidence and goals are untouched."""
    import copy
    result = copy.deepcopy(value)
    encoded = lambda v: json.dumps(v, ensure_ascii=False, separators=(',', ':')).encode()  # noqa: E731
    original = encoded(result)
    previews = []

    def walk(row):
        if isinstance(row, dict):
            for key, child in row.items():
                if key in {'content', 'diff'} and isinstance(child, str):
                    previews.append((len(child.encode()), row, key))
                else:
                    walk(child)
        elif isinstance(row, list):
            for child in row:
                walk(child)

    walk(result)
    omitted = 0
    for _, parent, key in sorted(previews, key=lambda entry: -entry[0]):
        if len(encoded(result)) <= 16384:
            break
        parent[key] = '[Duplicate preview archived; use its actual source_id for original text.]'
        omitted += 1
    if omitted:
        result['preview_projection'] = {
            'method': 'project-navigation-preview/1', 'full_view_sha256': hashlib.sha256(
                original).hexdigest(), 'omitted_text_previews': omitted,
            'authority': 'Navigation only; full code, diffs and all goals remain in originals.'}
    if len(encoded(result)) > 16384:
        # Extensive paging can make metadata alone exceed the helper envelope.
        # Keep actionable IDs/counts, explicitly omit the rest of this helper.
        keep = ['schema_version', 'trusted_as_evidence', 'execution_progress', 'latest_test',
                'missing_report_originals', 'test_runs', 'read_source_boundary',
                'constructor_read_excerpts', 'recent_code_searches']
        result = {key: result[key] for key in keep if key in result}
        result['preview_projection'] = {
            'method': 'project-navigation-preview/1', 'full_view_sha256': hashlib.sha256(
                original).hexdigest(), 'helper_metadata_omitted': True,
            'authority': 'Duplicate helper metadata omitted; checkpoint and originals retained.'}
        for key in ['recent_code_searches', 'constructor_read_excerpts']:
            while len(encoded(result)) > 16384 and result.get(key):
                result[key].pop(0)
    return result


def project_projection(payload, state):
    """Remove duplicate project receipt previews only; originals and all goals remain intact."""
    def body(text):
        try:
            value = json.loads(text)
            return value if value.get('profile') == 'project-workspace/1' else None
        except (ValueError, TypeError, AttributeError):
            return None

    for candidate in payload.get('candidates', []):
        text = candidate.get('content', '')
        value = body(text)
        if value and candidate.get('origin', {}).get('tool') == 'run_verification':
            candidate['content'] = json.dumps({
                'profile': value['profile'], 'operation': value['operation'],
                'state': value.get('state'), 'test_executed': value.get('test_executed'),
                'note': 'Receipt archived. Actual read code and test navigation follow separately.',
            }, separators=(',', ':'))
            candidate['content_projection'] = {
                'method': 'project-receipt-navigation/1', 'trusted_as_evidence': False,
                'full_text_sha256': hashlib.sha256(text.encode()).hexdigest(),
                'original_codepoints': len(text), 'receipt_not_shown': True,
            }
    originals = {e['evidence_id']: e for e in state.get('evidence', [])}
    for evidence in payload.get('evidence', []):
        original = originals.get(evidence.get('evidence_id'), {})
        value = body(original.get('snapshot', {}).get('text'))
        if (value and original.get('source', {}).get('kind') == 'controlled_test'
                and value.get('operation') not in {'poll_test'}):
            snapshot = evidence['snapshot']
            snapshot['text'] = '[Archived project receipt: this placeholder is not source text.]'
            snapshot['context_preview_only'] = True
            snapshot['projection'] = {
                'method': 'project-receipt-reference/1',
                'full_text_sha256': original['snapshot']['sha256'],
                'authority': 'Full original remains in checkpoint and evidence service.',
            }
