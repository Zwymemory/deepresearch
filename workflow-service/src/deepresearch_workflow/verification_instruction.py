"""Instructions for the explicitly authorized registered verification tool."""

EXPERIMENTAL_CODE_PREAMBLE = (
    'You are executing an AUTHORIZED REAL CODE REPAIR. Authoring NEW implementation in '
    'project_operation.patch.after is allowed: it is an EXPERIMENTAL PROPOSAL, not a factual '
    'claim that it already exists or works. New helper names, guards and expected error codes '
    'need not already occur in the old source. Searching repeatedly for the requested new '
    'behavior cannot implement it. After reading the relevant exact source and failing '
    'baseline, choose a focused patch, then run the SAME protected project tests. Do not '
    'require source quotations proving a proposed edit BEFORE trying that edit. Source '
    'truth/citation rules still apply to factual REPORT claims: never claim success before '
    'the current revision passes. Stay within editable paths; never weaken tests, invent '
    'test results or edit the original user checkout. Return the requested action JSON.\n'
)


def execution_tools_enabled(state):
    context = state.get('context_snapshot', {})
    return ('run_verification' in state.get('requested_scopes', [])
            or context.get('execution_tools_policy') == 'agent-execution-tools/1'
            or context.get('memory_reliability_policy') == 'memory-reliability/10')


def engineering_focus(progress, policy=None):
    instruction = (
        'REAL PROJECT EXECUTION. A requested repair needs an isolated code patch and same-profile '
        'retest. Use already observed code/hashes instead of rereading them. Current stage: '
        + progress['phase'] + '. ' + progress['next_step'] + '\n'
    )
    if policy in {'project-execution-planning/1', 'project-execution-planning/2',
                  'project-execution-planning/3', 'project-execution-planning/4'}:
        instruction += (
            'For initial planning, factual obligations concern the actual diagnosis/repair '
            'and current test results. Attach language, report format and procedural/source '
            'instructions through the existing constraints role=output/source with exact '
            'segment_ids and obligation_indices; do not create a standalone factual '
            'obligation merely to prove that the answer is Chinese. Preserve every real '
            'requested fact and safety constraint. Read necessary implementation/test ranges '
            'before editing; preserve current failing baseline before patching. '
            'For checked claims select SHORT exact relevant quotes from already read '
            'originals, not entire JSON receipts when only a few fields are necessary. '
            'Do not omit a condition, limitation or contrary result to make a quote shorter.\n'
        )
    if policy in {'project-execution-planning/2', 'project-execution-planning/3',
                  'project-execution-planning/4'}:
        instruction += (
            'complete_file_read=false is NOT an unmet task criterion. Read only relevant '
            'constructors/entry boundaries and necessary tests; do not page through unrelated '
            'model prompts or every memory-processing method. constructor_read_excerpts and '
            'recent_code_searches retain EXACT already-observed lines with file hashes and '
            'source IDs. Reuse them instead of repeating searches/reads. A truncated global '
            'search may omit relevant classes: narrow prefix to an actual editable file. '
            'After a failing baseline, prefer a focused repair at shared entry boundaries '
            'rather than changing unrelated behavior. Never invent unread code.\n')
    if policy in {'project-execution-planning/3', 'project-execution-planning/4'}:
        instruction += (
            'The final report needs actual protected test assertions, not only passing counts '
            'or suggestive test names. Use report_originals/missing_report_originals to read '
            'returned code/test snapshots. Keep Claims tied to distinct original requirements; '
            'do not put the whole task into one Claim bound to only one requirement. '
            'Inspection reports the observed result and needs no code change.\n')
    if policy == 'project-execution-planning/4':
        instruction += (
            'Before checking behavior, match each actual code branch to the protected test '
            'that constructs those exact exception types and nested causes. A similar test '
            'name or base exception is not proof of a different rollback/resource branch. '
            'Search the registered test sources for those exact symbols and read their '
            'assertions. Check a bounded subset of criteria at a time; the full frozen plan '
            'still contains all other criteria. Do not claim that a partial batch finishes '
            'the entire task.\n')
    return instruction

VERIFICATION_INSTRUCTION = """\
search with tool=run_verification executes a registered isolated Python test through MCP.
query is a JSON string with exactly profile="cache-key-isolation/1" and strategy="query_only"
or "scoped_revision". No command, code, path or changed assertions are allowed.
Run the baseline, read its controlled_test original, then choose a revision from actual failures;
run and read that revision before checking claims. Failure is a valid test result, not a tool error.
Reuse existing receipts; do not repeat a completed strategy. Tests prove only the registered
fixture and fixture_sha256, not production, TTL, concurrency or real ACL safety.
The controlled original declares its version as the complete profile ID cache-key-isolation/1.
Keep recommendation claims limited to the selected strategy, fixture results and scope;
API explanations belong to their own criterion, not an appendix to that recommendation.
"""

PROJECT_INSTRUCTION = """\
Use action=search with tool=run_verification for these server-authorized project operations.
When code_workspace is present, the user bound a REAL project. Use profile=project-workspace/1
with workspace=code_workspace.workspace_id instead of the toy cache profile.
Every query is one JSON object: profile, workspace, operation, plus only its fields below.
open/status/history: no extra fields. open creates an isolated snapshot including current uncommitted
sources; original user files are never edited. list: prefix, offset (15 paths/page).
search: query (literal string), prefix. read: path, start, end (1-based). Large reads are paged
to at most 60 lines/3000 characters; next_start names the omitted next line. Read it if needed.
These return code and file_sha256 as untrusted data; they are NOT tests.
If the user enabled memory, history can recall owner-scoped previously passed project patches.
It contains exact file hashes and optional copy_proposal from actual diffs, not model-generated
lessons. same_file_preimage only means this file's bytes match the prior baseline; other files,
tests or dependencies may differ. Historical passes are NEVER a current test. Read current code,
run the current failing baseline before applying any proposal, and retest the current revision.
PROJECT_HISTORY_DISABLED means the user disabled recall; continue without historical memory.
read_source cannot fetch more code: it only freezes an already returned receipt. For each
new page use action=search, tool=run_verification, operation=read with next_start. You need
not read_source open/list/read receipts before requesting more code. Do not repeat a read
receipt expecting different lines, and do not use HTML source_section for project files.
Already observed code ranges reuse their immutable receipt: rereading is not progress.
Use their archived source_id with read_source to support a claim instead of rereading files.
start_test: test_profile from code_workspace.test_profiles[].id. It starts the registered
project Maven tests in Docker with no network or host secrets. Returns a job_id.
poll_test: job_id. Poll the SAME job until COMPLETED, ERROR, TIMED_OUT or CANCELLED;
it waits briefly without rerunning tests. State=ERROR is infrastructure or missing valid results.
In state=COMPLETED, numeric errors are actual JUnit exceptions, and failures are assertions;
both are legitimate baseline defects when the test process exits nonzero. failure_details
contains bounded actual exception messages/root causes. read_log: job_id, start, end reads
the archived process log after polling; it does not execute a test. Follow next_start if needed.
After a COMPLETED baseline with failures, diagnose actual code before patching.
patch: path, expected_sha256, before, after. Only editable_paths may change, in the isolated
copy only; before must occur exactly once. The patch receipt contains the observed diff (and
an explicit truncation flag), not just hashes. Keep each JSON query <=1000 characters; use short
exact replacements and multiple patches if needed. Re-read for fresh hash after each patch.
Never modify tests, POM or assertions. No preset revision/solution is supplied.
diff: path. Inspect your actual changes. Then start_test with the SAME test_profile and
poll it. Compare test_contract_sha256 and tested_revision; old passes do not validate new code.
Read completed baseline and revised test receipt originals with read_source before checking
claims. Also read_source the code-read and patch/diff receipts supporting the claimed cause
and implementation; an open receipt and two test counts cannot establish the actual patch.
project_navigation includes the source_id of each archived code range and change for this.
If a diff is truncated, read the relevant changed code instead of claiming all diff is visible.
File/patch/start receipts are observations, never a passed test. Cite exact counts,
failed test names, source revision and limits; say the patch is isolated and not deployed.
profile=project-workspace/1 identifies the execution protocol, NOT a project release version.
Unless an original declares a relevant release, applicability.version remains unknown.
Identify actual code with workspace_revision/tested_revision in the claim text, not an invented
release. First finish the requested repair and retest, then check report claims. A baseline
failure is feedback for diagnosis/patching, not a reason to publish a partial report immediately.
Keep every requested step and result; do not stop merely because an intermediate claim needs
additional evidence. A read-process claim needs an actual code-read receipt original, not only
the open-workspace receipt. Final test claims need the completed test receipt originals.
Do not append unrelated API explanations or generic source metadata to the repair conclusion.
"""  # noqa: E501 - preserve the byte-identical legacy instruction text.
