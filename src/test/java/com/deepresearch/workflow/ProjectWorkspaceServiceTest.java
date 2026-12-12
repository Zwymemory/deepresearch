package com.deepresearch.workflow;

import com.deepresearch.evidence.EvidenceJson;
import com.deepresearch.security.AuthPrincipal;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.jdbc.core.JdbcTemplate;
import java.nio.file.*;
import java.util.*;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.Mockito.*;
import static org.mockito.ArgumentMatchers.*;

class ProjectWorkspaceServiceTest {
    @TempDir Path directory;
    final AuthPrincipal owner=new AuthPrincipal("tenant","owner",List.of("USER"));
    Path config() throws Exception {
        Path root=directory.resolve("source");Files.createDirectories(root);
        Path file=directory.resolve("registry.json");
        Files.writeString(file,EvidenceJson.canonical(EvidenceJson.object("image","sha256:"+"a".repeat(64),
                "workspaces",List.of(EvidenceJson.object("id","project","name","真实项目","root",root.toString(),
                        "tenant_id","tenant","owner_id","owner","editable_paths",List.of("src/main/Logic.java"),
                        "test_profiles",List.of(EvidenceJson.object("id","logic","selector","LogicTest","expected_tests",1)))))));
        return file;
    }
    @Test void bindingsAreOwnedAndDoNotExposeRootPaths() throws Exception {
        var service=new ProjectWorkspaceService(config().toString(),"python3",directory.resolve("artifacts").toString(),mock(JdbcTemplate.class));
        var available=service.available(owner);
        assertThat(available).hasSize(1);
        assertThat(available.get(0).toString()).doesNotContain(directory.toString(),"root");
        assertThat(service.binding(owner,"project").path("registration_sha256").asText()).hasSize(64);
        assertThat(service.binding(owner,"project").path("operation_contract").asText()).isEqualTo("project-operation/1");
        assertThat(service.binding(owner,"project").path("operation_schema_policy").asText()).isEqualTo("project-operation-inputs/2");
        assertThat(service.binding(owner,"project").path("check_payload_capacity_policy").asText()).isEqualTo("project-check-payload-capacity/1");
        assertThat(service.binding(owner,"project").path("check_repair_policy").asText()).isEqualTo("project-check-repair-payload/1");
        assertThat(service.binding(owner,"project").path("decision_repair_policy").asText()).isEqualTo("project-decision-repair-no-thinking/1");
        assertThat(service.binding(owner,"project").path("reasoning_policy").asText()).isEqualTo("project-reasoning-adaptive/1");
        assertThat(service.binding(owner,"project").path("draft_curation_policy").asText()).isEqualTo("project-draft-preserve/1");
        assertThat(service.binding(owner,"project").path("context_reference_policy").asText()).isEqualTo("project-context-references/1");
        assertThat(service.binding(owner,"project").path("source_focus_policy").asText()).isEqualTo("project-requested-range-focus/1");
        assertThat(service.binding(owner,"project").path("evidence_supplement_policy").asText()).isEqualTo("project-check-material-supplement/1");
        assertThat(service.binding(owner,"project").path("check_working_set_policy").asText()).isEqualTo("project-check-working-set/1");
        assertThat(service.binding(owner,"project").path("context_capacity_policy").asText()).isEqualTo("project-context-capacity/1");
        assertThat(service.binding(owner,"project").path("auto_evidence_policy").asText()).isEqualTo("project-read-evidence/1");
        assertThat(service.binding(owner,"project").path("completion_budget_policy").asText()).isEqualTo("project-completion-budget/2");
        assertThat(service.binding(owner,"project").path("navigation_policy").asText()).isEqualTo("project-workspace-navigation/1");
        assertThat(service.binding(owner,"project").path("research_frontier_policy").asText()).isEqualTo("project-research-frontier/1");
        assertThat(service.binding(owner,"project").path("wire_policy").asText()).isEqualTo("project-wire-budget/4");
        assertThat(service.binding(owner,"project").path("working_set_policy").asText()).isEqualTo("project-bounded-working-set/1");
        assertThat(service.binding(owner,"project").path("evidence_capacity_policy").asText()).isEqualTo("project-evidence-capacity/1");
        assertThat(service.binding(owner,"project").path("evidence_selection_policy").asText()).isEqualTo("project-check-sources/2");
        assertThat(service.binding(owner,"project").path("report_projection").asText()).isEqualTo("project-report-projection/2");
        assertThat(service.available(new AuthPrincipal("tenant","other",List.of("USER")))).isEmpty();
        assertThatThrownBy(()->service.binding(owner,"foreign")).hasMessageContaining("PROJECT_WORKSPACE_DENIED");
    }
    @Test void largerContextRequiresTheExactServerPolicyAndCompatibleFrozenBindings() throws Exception {
        var service=new ProjectWorkspaceService(config().toString(),"python3",directory.toString(),mock(JdbcTemplate.class));
        var binding=(com.fasterxml.jackson.databind.node.ObjectNode)service.binding(owner,"project");
        assertThat(ProjectWorkspaceService.sharedContextBudget(binding)).isEqualTo(131072);
        for(String field:List.of("operation_contract","memory_projection","wire_policy","context_reference_policy")) {
            var invalid=binding.deepCopy();invalid.put(field,"foreign");
            assertThatThrownBy(()->ProjectWorkspaceService.sharedContextBudget(invalid))
                    .hasMessageContaining("CONTEXT_CAPACITY_POLICY_INVALID");
        }
        var legacy=binding.deepCopy();legacy.remove("context_capacity_policy");
        assertThat(ProjectWorkspaceService.sharedContextBudget(legacy)).isEqualTo(81920);
        legacy.put("context_capacity_policy","project-context-capacity/future");
        assertThat(ProjectWorkspaceService.sharedContextBudget(legacy)).isEqualTo(81920);
        assertThat(ProjectWorkspaceService.sharedContextBudget(null)).isEqualTo(81920);
        assertThat(binding.path("context_capacity_policy").asText()).isEqualTo("project-context-capacity/1");
    }
    @Test void registeredDefaultCanOnlyBeReadOnlyAndDoesNotChangeLegacyWorkspaceBindings() throws Exception {
        Path cfg=config();
        var service=new ProjectWorkspaceService(cfg.toString(),"python3",directory.toString(),mock(JdbcTemplate.class));
        assertThat(service.binding(owner,"project").has("default_task_mode")).isFalse();
        var content=EvidenceJson.JSON.readTree(Files.readString(cfg));
        ((com.fasterxml.jackson.databind.node.ObjectNode)content.path("workspaces").get(0)).put("default_task_mode","inspect");
        Files.writeString(cfg,EvidenceJson.canonical(content));
        var binding=service.binding(owner,"project");
        assertThat(binding.path("default_task_mode").asText()).isEqualTo("inspect");
        assertThat(binding.toString()).doesNotContain(directory.toString());
        ((com.fasterxml.jackson.databind.node.ObjectNode)content.path("workspaces").get(0)).put("default_task_mode","repair");
        Files.writeString(cfg,EvidenceJson.canonical(content));
        assertThatThrownBy(()->service.binding(owner,"project")).hasMessageContaining("PROJECT_CONFIGURATION_INVALID");
        assertThat(service.available(new AuthPrincipal("tenant","other",List.of("USER")))).isEmpty();
    }
    @Test void unboundRunAndChangedRegistrationCannotStartHostController() throws Exception {
        var jdbc=mock(JdbcTemplate.class);Path cfg=config(),artifacts=directory.resolve("artifacts");
        var service=new ProjectWorkspaceService(cfg.toString(),"python3",artifacts.toString(),jdbc);
        var grant=new WorkflowDelegationContext(owner,"run","grant","task",UUID.randomUUID().toString(),Set.of("run_verification"));
        String request="{\"profile\":\"project-workspace/1\",\"workspace\":\"project\",\"operation\":\"open\"}";
        when(jdbc.queryForObject(anyString(),eq(String.class),any(),any())).thenReturn(null);
        assertThatThrownBy(()->service.execute(grant,request)).hasMessageContaining("PROJECT_RUN_WORKSPACE_NOT_BOUND");
        var frozen=service.binding(owner,"project");
        when(jdbc.queryForObject(anyString(),eq(String.class),any(),any())).thenReturn(EvidenceJson.canonical(frozen));
        Files.writeString(cfg,Files.readString(cfg).replace("sha256:"+"a".repeat(64),"sha256:"+"b".repeat(64)));
        assertThatThrownBy(()->service.execute(grant,request)).hasMessageContaining("PROJECT_REGISTRATION_CHANGED");
        assertThat(artifacts).doesNotExist();
    }
    @Test void disabledWorkspaceListAndMissingDelegationDoNotExecuteAnything() {
        var service=new ProjectWorkspaceService("","python3",directory.toString(),mock(JdbcTemplate.class));
        assertThat(service.available(owner)).isEmpty();
        assertThatThrownBy(()->service.execute(null,"{}")).hasMessageContaining("PROJECT_SCOPE_DENIED");
    }
    @Test void runReviewMustBeOwnedAndOrdinaryRunsDoNotStartAController() {
        var jdbc=mock(JdbcTemplate.class);
        var service=new ProjectWorkspaceService("","python3",directory.resolve("artifacts").toString(),jdbc);
        when(jdbc.queryForList(anyString(),eq("run"),eq(owner.storageUserId())))
                .thenReturn(List.of());
        assertThatThrownBy(()->service.review(owner,"run")).hasMessageContaining("PROJECT_RUN_NOT_FOUND");
        var row=new HashMap<String,Object>();row.put("binding",null);
        when(jdbc.queryForList(anyString(),eq("run"),eq(owner.storageUserId())))
                .thenReturn(List.of(row));
        assertThat(service.publicationReview(owner,"run").isEmpty()).isTrue();
        assertThat(directory.resolve("artifacts")).doesNotExist();
    }
    @Test void reportProofProjectionUsesOnlyOwnedFrozenPolicyAndPreservesLegacyVersions() {
        var jdbc=mock(JdbcTemplate.class);
        var service=new ProjectWorkspaceService("","python3",directory.toString(),jdbc);
        for(String version:List.of("project-report-projection/1","project-report-projection/2","foreign")) {
            when(jdbc.queryForList(anyString(),eq("run"),eq(owner.storageUserId())))
                .thenReturn(List.of(Map.of("binding",EvidenceJson.canonical(EvidenceJson.object("report_projection",version)))));
            assertThat(service.compactReport(owner,"run")).isEqualTo(!version.equals("foreign"));
            assertThat(service.separateReportProof(owner,"run")).isEqualTo(version.endsWith("/2"));
        }
        when(jdbc.queryForList(anyString(),eq("run"),eq(owner.storageUserId()))).thenReturn(List.of());
        assertThatThrownBy(()->service.separateReportProof(owner,"run")).hasMessageContaining("PROJECT_RUN_NOT_FOUND");
    }
    @Test void successfulPublicationRejectsUnverifiedPatchesAndCarriesExactReview() {
        var jdbc=mock(JdbcTemplate.class);
        var service=spy(new ProjectWorkspaceService("","python3",directory.toString(),jdbc));
        when(jdbc.queryForList(anyString(),eq("run"),eq(owner.storageUserId())))
                .thenReturn(List.of(Map.of("binding","{\"workspace_id\":\"project\"}")));
        var changed=EvidenceJson.object("patch_count",1,"current_patch_verified",false);
        doReturn(changed).when(service).review(owner,"run");
        assertThat(service.observedReview(owner,"run")).isEqualTo(changed);
        assertThatThrownBy(()->service.publicationReview(owner,"run"))
                .hasMessageContaining("PROJECT_CURRENT_PATCH_NOT_VERIFIED");
        var passed=EvidenceJson.object("patch_count",1,"current_patch_verified",true,"workspace_revision","tested-sha");
        doReturn(passed).when(service).review(owner,"run");
        assertThat(service.publicationReview(owner,"run")).isEqualTo(passed);
    }
    @Test void disabledMemoryCannotStartHistoricalRecallOrAHostController() throws Exception {
        var jdbc=mock(JdbcTemplate.class);Path artifacts=directory.resolve("artifacts");
        var service=new ProjectWorkspaceService(config().toString(),"python3",artifacts.toString(),jdbc);
        var frozen=service.binding(owner,"project");
        when(jdbc.queryForObject(anyString(),eq(String.class),any(),any())).thenReturn(EvidenceJson.canonical(frozen));
        when(jdbc.queryForObject(anyString(),eq(Boolean.class),any(),any())).thenReturn(false);
        var grant=new WorkflowDelegationContext(owner,"run","grant","task",UUID.randomUUID().toString(),Set.of("run_verification"));
        assertThatThrownBy(()->service.execute(grant,"{\"profile\":\"project-workspace/1\",\"workspace\":\"project\",\"operation\":\"history\"}"))
                .hasMessageContaining("PROJECT_HISTORY_DISABLED");
        assertThat(artifacts).doesNotExist();
    }
    @Test void inspectionPermissionSurvivesJavaToHostDelegationAndRejectsRawPatch() throws Exception {
        var jdbc=mock(JdbcTemplate.class);Path cfg=config();
        Path source=directory.resolve("source");Files.createDirectories(source.resolve("src/main"));
        Files.writeString(source.resolve("pom.xml"),"<project/>");
        Files.writeString(source.resolve("src/main/Logic.java"),"class Logic { int value = 1; }");
        var service=new ProjectWorkspaceService(cfg.toString(),"python3",directory.resolve("artifacts").toString(),jdbc);
        var frozen=(com.fasterxml.jackson.databind.node.ObjectNode)service.binding(owner,"project");
        frozen.put("permission_mode","inspect");
        when(jdbc.queryForObject(anyString(),eq(String.class),any(),any())).thenReturn(EvidenceJson.canonical(frozen));
        var grant=new WorkflowDelegationContext(owner,"owned-run","grant","task",UUID.randomUUID().toString(),Set.of("run_verification"));
        var open=EvidenceJson.object("profile","project-workspace/1","workspace","project","operation","open");
        assertThat(service.execute(grant,EvidenceJson.canonical(open)).text()).contains("OBSERVED");
        var patch=EvidenceJson.object("profile","project-workspace/1","workspace","project","operation","patch",
            "path","src/main/Logic.java","expected_sha256","a".repeat(64),"before","1","after","2");
        assertThatThrownBy(()->service.execute(grant,EvidenceJson.canonical(patch)))
            .hasMessageContaining("PROJECT_READ_ONLY");
        assertThat(Files.readString(source.resolve("src/main/Logic.java"))).contains("value = 1");
        when(jdbc.queryForList(anyString(),eq("owned-run"),eq(owner.storageUserId())))
            .thenReturn(List.of(Map.of("binding",EvidenceJson.canonical(frozen))));
        var review=service.review(owner,"owned-run");
        assertThat(review.path("task_mode").asText()).isEqualTo("inspect");
        assertThat(review.path("scope").asText()).isEqualTo("isolated_copy");
        frozen.put("planning_policy","project-execution-planning/2");
        when(jdbc.queryForList(anyString(),eq("owned-run"),eq(owner.storageUserId())))
            .thenReturn(List.of(Map.of("binding",EvidenceJson.canonical(frozen))));
        assertThat(service.review(owner,"owned-run").has("task_mode")).isFalse();
    }
}
