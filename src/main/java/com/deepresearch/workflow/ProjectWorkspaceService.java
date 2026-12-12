package com.deepresearch.workflow;

import com.deepresearch.evidence.EvidenceJson;
import com.deepresearch.security.AuthPrincipal;
import com.fasterxml.jackson.databind.JsonNode;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.http.HttpStatus;
import org.springframework.web.server.ResponseStatusException;

import java.nio.file.*;
import java.nio.charset.StandardCharsets;
import java.util.*;
import java.util.concurrent.TimeUnit;

/** Server-owned project bindings. Host controller is trusted; proposed Java runs in Docker only. */
@Service
@org.springframework.boot.autoconfigure.condition.ConditionalOnProperty(
        name={"deepresearch.workflow.enabled","deepresearch.agent.evidence.enabled"},havingValue="true")
public class ProjectWorkspaceService {
    public static final String PROFILE="project-workspace/1";
    static final String CONTEXT_CAPACITY_POLICY="project-context-capacity/1";
    static final String AUTO_EVIDENCE_POLICY="project-read-evidence/1";
    static final String COMPLETION_BUDGET_POLICY="project-completion-budget/2";
    static final String NAVIGATION_POLICY="project-workspace-navigation/1";
    static final String OPERATION_SCHEMA_POLICY="project-operation-inputs/2";
    static final String RESEARCH_FRONTIER_POLICY="project-research-frontier/1";

    static int sharedContextBudget(JsonNode binding) {
        if(binding==null || !CONTEXT_CAPACITY_POLICY.equals(binding.path("context_capacity_policy").asText()))
            return 81920;
        if(!"project-operation/1".equals(binding.path("operation_contract").asText())
                || !"project-working-memory/2".equals(binding.path("memory_projection").asText())
                || !"project-wire-budget/4".equals(binding.path("wire_policy").asText())
                || !"project-context-references/1".equals(binding.path("context_reference_policy").asText()))
            throw failure("CONTEXT_CAPACITY_POLICY_INVALID");
        return 131072;
    }
    private final String configuration;
    private final String python;
    private final Path artifacts;
    private final JdbcTemplate jdbc;
    public ProjectWorkspaceService(
            @Value("${deepresearch.agent.project.configuration:}") String configuration,
            @Value("${deepresearch.agent.verification.python:python3}") String python,
            @Value("${deepresearch.agent.verification.directory:target/agent-verifications}") String artifacts,
            JdbcTemplate jdbc) {
        this.configuration=configuration;this.python=python;
        this.artifacts=Path.of(artifacts).toAbsolutePath().normalize().resolve("project");this.jdbc=jdbc;
    }
    private JsonNode config() {
        if(configuration==null || configuration.isBlank()) throw failure("PROJECT_WORKSPACES_DISABLED");
        try {
            var file=Path.of(configuration);if(Files.size(file)>65536)throw failure("PROJECT_CONFIGURATION_INVALID");
            return EvidenceJson.JSON.readTree(Files.readString(file));
        } catch(Exception invalid) {throw failure("PROJECT_CONFIGURATION_UNAVAILABLE");}
    }
    public List<JsonNode> available(AuthPrincipal principal) {
        if(configuration==null || configuration.isBlank()) return List.of();
        List<JsonNode> result=new ArrayList<>();
        var cfg=config();
        for(var workspace:cfg.path("workspaces")) {
            if(principal.tenantId().equals(workspace.path("tenant_id").asText())
                    && principal.userId().equals(workspace.path("owner_id").asText())) {
                if(workspace.has("default_task_mode") && !workspace.path("default_task_mode").asText().equals("inspect"))
                    throw failure("PROJECT_CONFIGURATION_INVALID");
                var view=EvidenceJson.object("id",workspace.path("id").asText(),
                        "name",workspace.path("name").asText("Code project"),
                        "editable_paths",workspace.path("editable_paths"),"test_profiles",workspace.path("test_profiles"),
                        "registration_sha256",registration(cfg,workspace));
                if(workspace.has("default_task_mode"))view.set("default_task_mode",workspace.path("default_task_mode"));
                result.add(view);
            }
        }
        return List.copyOf(result);
    }
    public JsonNode binding(AuthPrincipal principal,String id) {
        var matches=available(principal).stream().filter(v->id.equals(v.path("id").asText())).toList();
        if(matches.size()!=1)throw new ResponseStatusException(HttpStatus.NOT_FOUND,"PROJECT_WORKSPACE_DENIED");
        var v=matches.get(0);
        var bound=EvidenceJson.object("schema_version","code-workspace-binding/1","workspace_id",id,
                "operation_contract","project-operation/1",
                "operation_schema_policy",OPERATION_SCHEMA_POLICY,
                "reasoning_policy","project-reasoning-adaptive/1",
                "draft_curation_policy","project-draft-preserve/1",
                "context_reference_policy","project-context-references/1",
                "source_focus_policy","project-requested-range-focus/1",
                "evidence_supplement_policy","project-check-material-supplement/1",
                "check_working_set_policy","project-check-working-set/1",
                "context_capacity_policy",CONTEXT_CAPACITY_POLICY,
                "auto_evidence_policy",AUTO_EVIDENCE_POLICY,
                "completion_budget_policy",COMPLETION_BUDGET_POLICY,
                "navigation_policy",NAVIGATION_POLICY,
                "research_frontier_policy",RESEARCH_FRONTIER_POLICY,
                "memory_projection","project-working-memory/2",
                "working_set_policy","project-bounded-working-set/1",
                "context_archive_policy","project-context-archive/1",
                "closure_summary_policy","project-summary-closure/1",
                "initial_planning_policy","project-initial-planning/1",
                "test_polling_policy","project-test-wait/1",
                "evidence_selection_policy","project-check-sources/2",
                "evidence_capacity_policy","project-evidence-capacity/1",
                "check_payload_capacity_policy","project-check-payload-capacity/1",
                "check_repair_policy","project-check-repair-payload/1",
                "decision_repair_policy","project-decision-repair-no-thinking/1",
                "source_preview_policy","project-source-preview/2",
                "history_projection","project-history-view/1",
                "progress_selection_policy",EngineeringProgressView.POLICY,
                "verifier_partition_policy","project-check-partition/1",
                "report_projection","project-report-projection/2",
                "report_references","project-report-references/1",
                "model_recovery","project-format-recovery/3",
                "planning_policy","project-execution-planning/4",
                "report_originals","project-report-originals/1",
                "instruction_projection","project-instruction-budget/1",
                "question_coverage_recovery","project-question-coverage/1",
                "wire_policy","project-wire-budget/4",
                "code_navigation_policy","project-code-index/1",
                "search_paging_policy","project-search-paging/1",
                "implementation_policy","project-experimental-code/1",
                "query_encoding","project-query-canonical/1",
                "name",v.path("name"),"editable_paths",v.path("editable_paths"),"test_profiles",v.path("test_profiles"),
                "registration_sha256",v.path("registration_sha256"));
        if(v.has("default_task_mode"))bound.set("default_task_mode",v.path("default_task_mode"));
        return bound;
    }
    public RegisteredVerificationService.Result execute(WorkflowDelegationContext grant,String request) {
        if(grant==null || !grant.scopes().contains("run_verification"))throw failure("PROJECT_SCOPE_DENIED");
        try {
            var spec=EvidenceJson.JSON.readTree(request);
            String workspace=spec.path("workspace").asText();
            String saved=jdbc.queryForObject("SELECT (context_snapshot->'code_workspace_binding')::text FROM agent_workflow_run WHERE run_id=? AND user_id=?",
                    String.class,grant.runId(),grant.principal().storageUserId());
            var bound=saved==null?EvidenceJson.object():EvidenceJson.JSON.readTree(saved);
            if(!workspace.equals(bound.path("workspace_id").asText()))throw failure("PROJECT_RUN_WORKSPACE_NOT_BOUND");
            var current=binding(grant.principal(),workspace);
            if(!current.path("registration_sha256").equals(bound.path("registration_sha256")))throw failure("PROJECT_REGISTRATION_CHANGED");
            var execution=EvidenceJson.object(
                    "tenant_id",grant.principal().tenantId(),"owner_id",grant.principal().userId(),"run_id",grant.runId(),
                    "registration_sha256",bound.path("registration_sha256").asText());
            if(bound.has("search_paging_policy"))
                execution.set("search_paging_policy",bound.path("search_paging_policy"));
            if(bound.has("permission_mode"))
                execution.set("permission_mode",bound.path("permission_mode"));
            if("history".equals(spec.path("operation").asText())) {
                Boolean enabled=jdbc.queryForObject("SELECT (context_snapshot->>'personal_memory_enabled')::boolean FROM agent_workflow_run WHERE run_id=? AND user_id=?",
                        Boolean.class,grant.runId(),grant.principal().storageUserId());
                if(!Boolean.TRUE.equals(enabled))throw failure("PROJECT_HISTORY_DISABLED");
                var prior=jdbc.queryForList("""
                    WITH prior AS (SELECT r.run_id,r.updated_at FROM agent_workflow_run r JOIN agent_research_run a USING(run_id)
                    JOIN research_project p ON p.project_id=a.project_id AND p.tenant_id=a.tenant_id AND p.owner_id=a.owner_id
                    WHERE r.user_id=? AND a.tenant_id=? AND a.owner_id=? AND r.run_id<>?
                    AND r.status IN ('SUCCEEDED','INSUFFICIENT_EVIDENCE')
                    AND r.context_snapshot->'code_workspace_binding'->>'workspace_id'=?
                    AND r.context_snapshot->'code_workspace_binding'->>'registration_sha256'=?
                    ORDER BY r.updated_at DESC LIMIT 12)
                    SELECT p.run_id,t.mcp_safe_result::text AS body FROM prior p JOIN agent_workflow_tool_receipt t USING(run_id)
                    WHERE t.tool_name='run_verification' AND t.mcp_execution_status='COMPLETED'
                    ORDER BY p.updated_at DESC,t.created_at DESC LIMIT 576
                    """,grant.principal().storageUserId(),grant.principal().tenantId(),grant.principal().userId(),
                        grant.runId(),workspace,bound.path("registration_sha256").asText());
                var passes=EvidenceJson.JSON.createArrayNode();var seen=new HashSet<String>();
                for(var row:prior) {
                    try {
                        var body=EvidenceJson.JSON.readTree((String)row.get("body"));
                        for(var item:body.path("evidence")) {
                            var proof=EvidenceJson.JSON.readTree(item.path("excerpt").asText());
                            String id=proof.path("artifact_id").asText();
                            if(PROFILE.equals(proof.path("profile").asText()) && workspace.equals(proof.path("workspace").asText())
                                    && "poll_test".equals(proof.path("operation").asText()) && "COMPLETED".equals(proof.path("state").asText())
                                    && proof.path("passed").asBoolean() && id.matches("verify-[0-9a-f-]{36}") && seen.add(id)
                                    && passes.size()<24) passes.add(EvidenceJson.object("run_id",row.get("run_id"),"artifact_id",id));
                        }
                    } catch(Exception unavailable) { /* Incomplete legacy excerpts cannot become memory. */ }
                }
                execution.set("prior_passes",passes);
            }
            JsonNode response=invoke(EvidenceJson.object("config",config(),"principal",execution,"request",request));
            return new RegisteredVerificationService.Result(response.path("id").asText(),response.path("text").asText(),response.path("title").asText());
        } catch(RuntimeException invalid) {throw invalid;}
        catch(Exception invalid) {throw failure("PROJECT_SPEC_INVALID");}
    }
    public String read(String id) {
        var response=invoke(EvidenceJson.object("config",config(),"read_id",id));
        String text=response.path("text").asText();
        try {
            var body=EvidenceJson.JSON.readTree(text);
            if("history".equals(body.path("operation").asText())) {
                var owner=response.path("owner_scope");
                for(var item:body.path("items")) {
                    Integer accessible=jdbc.queryForObject("""
                        SELECT count(*) FROM agent_workflow_run r JOIN agent_research_run a USING(run_id)
                        JOIN research_project p ON p.project_id=a.project_id AND p.tenant_id=a.tenant_id AND p.owner_id=a.owner_id
                        WHERE r.run_id=? AND a.tenant_id=? AND a.owner_id=?
                        AND r.context_snapshot->'code_workspace_binding'->>'workspace_id'=?
                        AND r.context_snapshot->'code_workspace_binding'->>'registration_sha256'=?
                        """,Integer.class,item.path("source_run_id").asText(),owner.path("tenant_id").asText(),
                            owner.path("owner_id").asText(),body.path("workspace").asText(),owner.path("registration_sha256").asText());
                    if(accessible==null || accessible!=1)throw failure("PROJECT_HISTORY_SOURCE_UNAVAILABLE");
                }
            }
        } catch(RuntimeException invalid){throw invalid;}
        catch(Exception invalid){throw failure("PROJECT_ARTIFACT_INVALID");}
        return text;
    }
    private JsonNode savedBinding(AuthPrincipal principal,String runId) {
        var rows=jdbc.queryForList("SELECT (context_snapshot->'code_workspace_binding')::text AS binding FROM agent_workflow_run WHERE run_id=? AND user_id=?",
                runId,principal.storageUserId());
        if(rows.size()!=1)throw new ResponseStatusException(HttpStatus.NOT_FOUND,"PROJECT_RUN_NOT_FOUND");
        try {var value=rows.get(0).get("binding");return value==null?EvidenceJson.object():EvidenceJson.JSON.readTree(value.toString());}
        catch(Exception invalid){throw failure("PROJECT_BINDING_INVALID");}
    }
    public JsonNode review(AuthPrincipal principal,String runId) {
        var bound=savedBinding(principal,runId);
        String workspace=bound.path("workspace_id").asText();
        if(workspace.isBlank())throw new ResponseStatusException(HttpStatus.NOT_FOUND,"PROJECT_RUN_WORKSPACE_NOT_BOUND");
        var current=binding(principal,workspace);
        if(!current.path("registration_sha256").equals(bound.path("registration_sha256")))throw failure("PROJECT_REGISTRATION_CHANGED");
        var review=invoke(EvidenceJson.object("config",config(),"principal",EvidenceJson.object(
                "tenant_id",principal.tenantId(),"owner_id",principal.userId(),"run_id",runId,
                "registration_sha256",bound.path("registration_sha256").asText()),"review_workspace",workspace));
        if(Set.of("project-execution-planning/3","project-execution-planning/4").contains(bound.path("planning_policy").asText())) {
            var view=(com.fasterxml.jackson.databind.node.ObjectNode)review;
            view.put("task_mode",bound.path("permission_mode").asText("legacy"));
            view.put("scope","isolated_copy");
        }
        return review;
    }
    public boolean compactReport(AuthPrincipal principal,String runId) {
        return java.util.Set.of("project-report-projection/1","project-report-projection/2")
                .contains(savedBinding(principal,runId).path("report_projection").asText());
    }
    public boolean separateReportProof(AuthPrincipal principal,String runId) {
        return "project-report-projection/2".equals(savedBinding(principal,runId).path("report_projection").asText());
    }
    /** A successful report must not approve an untested revision. No model verdict is replaced. */
    public JsonNode publicationReview(AuthPrincipal principal,String runId) {
        var review=observedReview(principal,runId);
        if(review.path("patch_count").asInt()>0 && !review.path("current_patch_verified").asBoolean())
            throw new com.deepresearch.evidence.EvidenceException("PROJECT_CURRENT_PATCH_NOT_VERIFIED");
        return review;
    }
    /** Frozen observations can accompany partial reports without asserting task completion. */
    public JsonNode observedReview(AuthPrincipal principal,String runId) {
        if(savedBinding(principal,runId).path("workspace_id").asText().isBlank())return EvidenceJson.object();
        JsonNode review;
        try {review=review(principal,runId);}
        catch(IllegalArgumentException absent) {
            if("PROJECT_OPEN_FIRST".equals(absent.getMessage()))return EvidenceJson.object();
            throw absent;
        }
        return review;
    }
    private JsonNode invoke(JsonNode input) {
        Process process=null;
        try {
            Files.createDirectories(artifacts);var cfg=((com.fasterxml.jackson.databind.node.ObjectNode)input.path("config"));
            cfg.put("artifacts",artifacts.toString());
            byte[] code;
            try(var in=getClass().getResourceAsStream("/verification/project_workspace_v1.py")) {
                if(in==null)throw failure("PROJECT_CONTROLLER_MISSING");code=in.readAllBytes();
            }
            Path script=artifacts.resolve("controller-"+EvidenceJson.sha(code)+".py");
            if(!Files.exists(script))Files.write(script,code,StandardOpenOption.CREATE_NEW);
            if(!Arrays.equals(Files.readAllBytes(script),code))throw failure("PROJECT_CONTROLLER_CHANGED");
            Path log=Files.createTempFile(artifacts,"controller-",".json");
            var builder=new ProcessBuilder(python,"-I",script.toString()).redirectError(ProcessBuilder.Redirect.DISCARD).redirectOutput(log.toFile());
            builder.environment().clear();builder.environment().put("PATH","/usr/local/bin:/usr/bin:/bin:/opt/homebrew/bin");
            process=builder.start();
            try(var stream=process.getOutputStream()){stream.write(EvidenceJson.canonical(input).getBytes(StandardCharsets.UTF_8));}
            if(!process.waitFor(27,TimeUnit.SECONDS)){process.destroyForcibly();throw failure("PROJECT_CONTROLLER_TIMEOUT");}
            if(Files.size(log)>(input.has("review_workspace")?65536:16384))throw failure("PROJECT_CONTROLLER_OUTPUT_TOO_LARGE");
            var response=EvidenceJson.JSON.readTree(Files.readString(log));Files.delete(log);
            if(response==null || response.has("errorCode"))throw failure(response==null?"PROJECT_CONTROLLER_FAILED":response.path("errorCode").asText());
            return response;
        } catch(InterruptedException interrupted) {
            if(process!=null)process.destroyForcibly();Thread.currentThread().interrupt();throw failure("PROJECT_CONTROLLER_INTERRUPTED");
        } catch(RuntimeException invalid) {throw invalid;}
        catch(Exception invalid) {if(process!=null && process.isAlive())process.destroyForcibly();throw failure("PROJECT_CONTROLLER_FAILED");}
    }
    private static IllegalArgumentException failure(String code) {return new IllegalArgumentException(code);}
    private static String registration(JsonNode config,JsonNode workspace) {
        var registered=((com.fasterxml.jackson.databind.node.ObjectNode)workspace).deepCopy();
        try {registered.put("root",Path.of(registered.path("root").asText()).toRealPath().toString());}
        catch(Exception missing) {throw failure("PROJECT_ROOT_UNAVAILABLE");}
        return EvidenceJson.sha(EvidenceJson.canonical(EvidenceJson.object("workspace",registered,"image",config.path("image"))));
    }
}
