package com.deepresearch.workflow;

import com.deepresearch.agent.CitationDetail;
import com.deepresearch.evidence.EvidenceJson;
import com.deepresearch.evidence.publicview.EvidenceViewDtos;
import com.deepresearch.evidence.publicview.EvidenceViewService;
import com.deepresearch.mcp.McpKnowledgeTools;
import com.deepresearch.security.AuthPrincipal;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.jdbc.core.JdbcTemplate;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.OffsetDateTime;
import java.util.*;
import static com.deepresearch.evidence.EvidenceJson.*;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class BudgetResearchDraftServiceTest {
    final JdbcTemplate db=mock(JdbcTemplate.class);
    final WorkflowRepository repo=mock(WorkflowRepository.class);
    @SuppressWarnings("unchecked") final ObjectProvider<EvidenceViewService> views=mock(ObjectProvider.class);
    final ObjectMapper json=new ObjectMapper();
    final BudgetResearchDraftService service=new BudgetResearchDraftService(db,repo,json,views);
    final AuthPrincipal principal=new AuthPrincipal("tenant","owner",List.of("USER"));
    static WorkflowRepository.RunRow run(String state,String endpoint) {
        return run(state,endpoint,"wf-draft","tenant:owner");
    }
    static WorkflowRepository.RunRow run(String state,String endpoint,String runId,String storageOwner) {
        var now=OffsetDateTime.now();
        return new WorkflowRepository.RunRow(runId,"sess-draft",storageOwner,"How does recovery work?","{}",endpoint,
                "idempotency","hash",runId,state,state,now,false,List.of("web_search"),"grant",null,null,null,
                "{\"answer\":\"\",\"citations\":[],\"citationContract\":\"NONE\"}","{}","BUDGET_EXCEEDED","budget",null,null,1,now,now);
    }
    Map<String,Object> original() {
        var source=object("kind","web","source_id","https://example.org/page","title","Recovery document",
                "locator",object("uri","https://example.org/page"),"observed_at","2026-10-07T00:00:00Z");
        var snapshot=object("kind","document_chunk","text","Original recovery evidence.","sha256",sha("Original recovery evidence."));
        var record=object("run_id","wf-draft","tenant_id","tenant","owner_id","owner","project_id","project",
                "record_type","Evidence","source",source,"snapshot",snapshot);
        String hash=sha(canonical(record));
        return new HashMap<>(Map.of("payload",canonical(record),"payload_sha256",hash,"record_json",canonical(record),
                "metadata",canonical(object("snapshot_sha256",snapshot.get("sha256"),"source_metadata_sha256",sha(canonical(source)),"evidence_sha256",hash)),
                "project_id","project"));
    }
    Map<String,Object> projectOriginal(String id,JsonNode receipt,boolean verified) {
        var source=object("kind","controlled_test","source_id","verification-source-"+id,"title","Project observation",
                "locator",object("kind","test_result","artifact_id",receipt.path("artifact_id")),"observed_at","2026-10-23T00:00:00Z");
        String text=canonical(receipt);
        var snapshot=object("kind","test_observation","text",text,"sha256",sha(text));
        var record=object("run_id","wf-draft","tenant_id","tenant","owner_id","owner","project_id","project",
                "record_type","Evidence","evidence_id","evidence-"+id,"receipt_id","read-"+id,"source",source,"snapshot",snapshot);
        String hash=sha(canonical(record));
        return new HashMap<>(Map.of("payload",canonical(record),"payload_sha256",hash,"record_json",canonical(record),
                "metadata",canonical(object("snapshot_sha256",snapshot.get("sha256"),"source_metadata_sha256",sha(canonical(source)),
                        "evidence_sha256",hash,"verified_observation",verified)),"project_id","project","workspace_id","owned"));
    }
    com.fasterxml.jackson.databind.node.ObjectNode projectReceipt(String operation) {
        return object("schema_version","verification-receipt/1","profile","project-workspace/1",
                "artifact_id","verify-12345678-1234-1234-1234-123456789abc","workspace","owned",
                "workspace_revision",sha("revision"),"operation",operation,"state","OBSERVED","test_executed",false,
                "path","src/Recovery.java","start",36,"end",42,"total_lines",42,"complete_file",false,
                "next_start",null,"file_sha256",sha("file"),"content","public void recover() {\n    restore();\n}\n",
                "privateEnvelope","INTERNAL_ENVELOPE_MUST_NOT_RENDER");
    }
    void nativeRows(List<Map<String,Object>> rows) {
        when(db.queryForList(contains("agent_evidence_record"),anyString(),anyString(),anyString(),anyString())).thenReturn(rows);
    }
    WorkflowRepository.ToolReceiptRow search(String id,String text) throws Exception {
        var r=new McpKnowledgeTools.McpToolResponse(true,"OK","web_search",
                List.of(new McpKnowledgeTools.Evidence(id,"web_search","Search title",id,text,sha(text))),
                List.of(CitationDetail.web(id,"Search title",id,text)));
        return new WorkflowRepository.ToolReceiptRow("call","task","web_search","fingerprint",json.writeValueAsString(r));
    }
    @Test void onlyBudgetStopsAndSameStorageOwnerCanReadDrafts() {
        assertThat(service.build(run("SUCCEEDED","/api/research/agents"),principal)).isNull();
        assertThat(service.build(run("BUDGET_EXCEEDED","/api/research/agents"),new AuthPrincipal("other","owner",List.of("USER")))).isNull();
        verifyNoInteractions(db,repo,views);
    }
    @Test void originalTextWinsOverSearchSnippetAndNoSourceBecomesAFinalClaim() throws Exception {
        when(db.queryForList(contains("agent_evidence_record"),anyString(),anyString(),anyString(),anyString())).thenReturn(List.of(original()));
        when(repo.completedSourceReceipts("wf-draft","tenant:owner")).thenReturn(List.of(search("https://example.org/page","Search summary.")));
        var draft=service.build(run("BUDGET_EXCEEDED","/api/research/agents"),principal);
        assertThat(draft.path("sources")).hasSize(1);
        assertThat(draft.path("sources").get(0).path("kind").asText()).isEqualTo("WEB_ORIGINAL");
        assertThat(draft.path("sources").get(0).path("excerpt").asText()).isEqualTo("Original recovery evidence.");
        assertThat(draft.path("sources").get(0).path("verificationStatus").asText()).isEqualTo("NOT_CLAIM_CHECKED");
        assertThat(draft.path("checkedClaims")).isEmpty();
        assertThat(draft.path("additionalModelCalls").asInt()).isZero();
        assertThat(draft.has("report_status")).isFalse(); assertThat(draft.has("citations")).isFalse();
        assertThat(draft.path("markdown").asText()).contains("阶段性资料草稿","尚未核查","仍需完成");
    }
    @Test void changedOriginalHashesAndWrongScopeCannotUpgradeSearchMetadata() throws Exception {
        for(String key:List.of("payload_sha256","record_json","project_id","metadata")) {
            var invalid=original(); invalid.put(key,key.equals("metadata")||key.equals("record_json")?"{}":"wrong");
            when(db.queryForList(contains("agent_evidence_record"),anyString(),anyString(),anyString(),anyString())).thenReturn(List.of(invalid));
            when(repo.completedSourceReceipts("wf-draft","tenant:owner")).thenReturn(List.of(search("https://example.org/page","Only the search snapshot.")));
            var draft=service.build(run("BUDGET_EXCEEDED","/api/research/agents"),principal);
            assertThat(draft.path("sources")).hasSize(1);
            assertThat(draft.path("sources").get(0).path("kind").asText()).isEqualTo("WEB_SEARCH_SNAPSHOT");
        }
    }
    @Test void projectOriginalsAndCompletedTestReceiptsRecoverMaterialWithoutUpgradingEvidence() {
        var read=projectReceipt("read");
        var test=projectReceipt("poll_test"); test.put("state","COMPLETED"); test.put("test_executed",true);
        test.put("tests",13); test.put("failures",0); test.put("errors",0); test.put("skipped",0);
        test.put("passed",true); test.put("exit_code",0); test.put("tested_revision",sha("tested revision"));
        test.put("test_profile","recovery"); test.put("test_selector","RecoveryTest"); test.put("log_sha256",sha("log"));
        test.put("log_excerpt","INTERNAL_LOG_MUST_NOT_RENDER");
        var first=projectOriginal("read",read,true); var second=projectOriginal("test",test,true);
        var before=new HashMap<>(first);
        nativeRows(List.of(first,second));
        var draft=service.build(run("BUDGET_EXCEEDED","/api/research/agents"),principal);
        assertThat(draft.path("sources")).hasSize(2);
        var code=draft.path("sources").get(0); var result=draft.path("sources").get(1);
        assertThat(code.path("kind").asText()).isEqualTo("PROJECT_ORIGINAL");
        assertThat(code.path("excerpt").asText()).isEqualTo(read.path("content").asText().strip());
        assertThat(code.path("originalReference").path("path").asText()).isEqualTo("src/Recovery.java");
        assertThat(code.path("originalReference").path("startLine").asInt()).isEqualTo(36);
        assertThat(code.path("originalReference").path("endLine").asInt()).isEqualTo(42);
        assertThat(code.path("originalReference").path("fileSha256").asText()).isEqualTo(sha("file"));
        assertThat(code.path("originalReference").path("evidenceId").asText()).isEqualTo("evidence-read");
        assertThat(code.path("originalReference").path("readReceiptId").asText()).isEqualTo("read-read");
        assertThat(code.path("originalReference").path("snapshotSha256").asText()).isEqualTo(sha(canonical(read)));
        assertThat(result.path("kind").asText()).isEqualTo("PROJECT_TEST_RECEIPT");
        assertThat(result.path("excerpt").asText()).contains("记录测试数：13","passed：true","exit_code：0");
        assertThat(result.path("originalReference").path("testedRevision").asText()).isEqualTo(sha("tested revision"));
        for(var item:draft.path("sources")) assertThat(item.path("verificationStatus").asText()).isEqualTo("NOT_CLAIM_CHECKED");
        assertThat(draft.path("checkedClaims")).isEmpty();
        assertThat(draft.path("additionalModelCalls").asInt()).isZero();
        assertThat(draft.path("markdown").asText()).contains("项目原文，未完成核验","测试回执，未完成核验","原始快照 SHA-256","不证明当前代码");
        assertThat(draft.toString()).doesNotContain("INTERNAL_ENVELOPE_MUST_NOT_RENDER","INTERNAL_LOG_MUST_NOT_RENDER","schema_version");
        assertThat(first).isEqualTo(before);
    }
    JsonNode jsonNode(String text) {
        try { return json.readTree(text); } catch(Exception invalid) { throw new AssertionError(invalid); }
    }
    @Test void navigationReceiptsWrongWorkspaceAndUnverifiedOrTamperedProjectRecordsStayUnavailable() {
        var invalid=new ArrayList<Map<String,Object>>();
        for (String operation:List.of("open","search","start_test","patch","history"))
            invalid.add(projectOriginal(operation,projectReceipt(operation),true));
        invalid.add(projectOriginal("unverified",projectReceipt("read"),false));
        var wrongWorkspace=projectReceipt("read"); wrongWorkspace.put("workspace","foreign");
        invalid.add(projectOriginal("foreign",wrongWorkspace,true));
        var wrongProfile=projectReceipt("read"); wrongProfile.put("profile","web-self-declared/1");
        invalid.add(projectOriginal("profile",wrongProfile,true));
        var wrongArtifact=projectOriginal("artifact",projectReceipt("read"),true);
        var changed=jsonNode(wrongArtifact.get("payload").toString()).deepCopy();
        ((com.fasterxml.jackson.databind.node.ObjectNode)changed.path("source").path("locator")).put("artifact_id","verify-aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa");
        String changedHash=sha(canonical(changed)); var changedMetadata=jsonNode(wrongArtifact.get("metadata").toString());
        ((com.fasterxml.jackson.databind.node.ObjectNode)changedMetadata).put("source_metadata_sha256",sha(canonical(changed.path("source"))));
        ((com.fasterxml.jackson.databind.node.ObjectNode)changedMetadata).put("evidence_sha256",changedHash);
        wrongArtifact.put("payload",canonical(changed)); wrongArtifact.put("record_json",canonical(changed));
        wrongArtifact.put("payload_sha256",changedHash); wrongArtifact.put("metadata",canonical(changedMetadata)); invalid.add(wrongArtifact);
        var tampered=projectOriginal("tampered",projectReceipt("read"),true); tampered.put("payload_sha256","changed"); invalid.add(tampered);
        var notExecuted=projectReceipt("poll_test"); notExecuted.put("state","COMPLETED"); notExecuted.put("passed",true);
        invalid.add(projectOriginal("not-executed",notExecuted,true));
        nativeRows(invalid);
        var draft=service.build(run("BUDGET_EXCEEDED","/api/research/agents"),principal);
        assertThat(draft.path("sources")).isEmpty(); assertThat(draft.path("checkedClaims")).isEmpty();
        assertThat(draft.path("markdown").asText()).contains("暂无可恢复的来源资料");
    }
    @Test void projectEvidenceFromAnotherTenantOwnerProjectRunOrRecordTypeIsNeverRecovered() {
        for (String field:List.of("tenant_id","owner_id","project_id","run_id","record_type")) {
            var row=projectOriginal("scope-"+field,projectReceipt("read"),true);
            var record=(com.fasterxml.jackson.databind.node.ObjectNode)jsonNode(row.get("payload").toString());
            record.put(field,"record_type".equals(field)?"NavigationSnapshot":"another-scope");
            // Recompute integrity fields so rejection proves authorization/type, not an incidental bad hash.
            String hash=sha(canonical(record)); var metadata=(com.fasterxml.jackson.databind.node.ObjectNode)jsonNode(row.get("metadata").toString());
            metadata.put("evidence_sha256",hash);
            row.put("payload",canonical(record)); row.put("record_json",canonical(record));
            row.put("payload_sha256",hash); row.put("metadata",canonical(metadata));
            nativeRows(List.of(row));
            assertThat(service.build(run("BUDGET_EXCEEDED","/api/research/agents"),principal).path("sources")).as(field).isEmpty();
        }
        for (String field:List.of("payload_sha256","record_json","metadata")) {
            var row=projectOriginal("malformed-"+field,projectReceipt("read"),true);
            row.put(field,"payload_sha256".equals(field)?"bad-hash":"{malformed");
            nativeRows(List.of(row));
            assertThat(service.build(run("BUDGET_EXCEEDED","/api/research/agents"),principal).path("sources")).as(field).isEmpty();
        }
    }
    @Test void failedTestReceiptsRetainTheirRecordedFailureAndNeverBecomeClaims() {
        var receipt=projectReceipt("poll_test"); receipt.put("state","COMPLETED"); receipt.put("test_executed",true);
        receipt.put("tests",4); receipt.put("failures",1); receipt.put("errors",0); receipt.put("skipped",1);
        receipt.put("passed",false); receipt.put("exit_code",1); receipt.put("tested_revision",sha("old revision"));
        receipt.put("applies_to_current_workspace",false); receipt.putArray("failed_tests").add("RecoveryTest.failed");
        nativeRows(List.of(projectOriginal("failed",receipt,true)));
        var draft=service.build(run("BUDGET_EXCEEDED","/api/research/agents"),principal);
        assertThat(draft.path("sources")).hasSize(1);
        assertThat(draft.path("sources").get(0).path("excerpt").asText()).contains("passed：false","failures：1","exit_code：1","RecoveryTest.failed");
        assertThat(draft.path("checkedClaims")).isEmpty();
        assertThat(draft.path("markdown").asText()).doesNotContain("测试通过").contains("不证明当前代码");
    }
    @Test void projectDraftCapacityAndCredentialRedactionKeepExistingLimits() {
        var rows=new ArrayList<Map<String,Object>>();
        for(int n=0;n<30;n++) {
            var receipt=projectReceipt("read"); receipt.put("content","api_key=secret-project-value\n"+"代码🧪".repeat(2000));
            rows.add(projectOriginal("read-"+n,receipt,true));
        }
        nativeRows(rows);
        var draft=service.build(run("BUDGET_EXCEEDED","/api/research/agents"),principal);
        assertThat(draft.path("sources").size()).isPositive().isLessThanOrEqualTo(20);
        assertThat(draft.path("limits").path("omittedSources").asInt()).isEqualTo(30-draft.path("sources").size());
        assertThat(draft.toString().getBytes(StandardCharsets.UTF_8).length).isLessThanOrEqualTo(BudgetResearchDraftService.MAX_BYTES);
        assertThat(draft.toString()).doesNotContain("secret-project-value","INTERNAL_ENVELOPE_MUST_NOT_RENDER");
        for(var item:draft.path("sources")) {
            String excerpt=item.path("excerpt").asText();
            assertThat(excerpt.codePointCount(0,excerpt.length())).isLessThanOrEqualTo(1800);
            assertThat(item.path("excerptTruncated").asBoolean()).isTrue();
        }
    }
    @Test void actualFailedRunPrivateFixtureRecoversAllNineAuthorizedOriginals() throws Exception {
        String replay=System.getenv("BUDGET_PROJECT_DRAFT_REPLAY_FILE");
        org.junit.jupiter.api.Assumptions.assumeTrue(replay!=null && !replay.isBlank(),"Optional private QA replay fixture");
        var fixture=json.readTree(Files.readString(Path.of(replay))); var rows=new ArrayList<Map<String,Object>>();
        for(var row:fixture.path("rows")) {
            Map<String,Object> values=new HashMap<>(); row.fields().forEachRemaining(e->values.put(e.getKey(),e.getValue().asText())); rows.add(values);
        }
        nativeRows(rows);
        var actualPrincipal=new AuthPrincipal(fixture.path("tenantId").asText(),fixture.path("ownerId").asText(),List.of("USER"));
        // The fixture's storage owner is preserved; no live API, DB writes or provider calls occur.
        assertThat(fixture.path("storageUserId").asText()).isEqualTo(actualPrincipal.storageUserId());
        var owned=run("BUDGET_EXCEEDED","/api/research/agents",fixture.path("runId").asText(),fixture.path("storageUserId").asText());
        var draft=service.build(owned,actualPrincipal);
        assertThat(draft.path("sources")).hasSize(9);
        var kinds=new HashMap<String,Integer>(); var evidenceIds=new HashSet<String>();
        for(var item:draft.path("sources")) {
            kinds.merge(item.path("kind").asText(),1,Integer::sum);
            evidenceIds.add(item.path("originalReference").path("evidenceId").asText());
            assertThat(item.path("verificationStatus").asText()).isEqualTo("NOT_CLAIM_CHECKED");
            assertThat(item.path("originalReference").path("snapshotSha256").asText()).matches("[0-9a-f]{64}");
            String excerpt=item.path("excerpt").asText(); assertThat(excerpt.codePointCount(0,excerpt.length())).isLessThanOrEqualTo(1800);
        }
        assertThat(kinds).containsExactlyInAnyOrderEntriesOf(Map.of("PROJECT_ORIGINAL",8,"PROJECT_TEST_RECEIPT",1));
        assertThat(evidenceIds).hasSize(9); assertThat(draft.path("checkedClaims")).isEmpty();
        assertThat(draft.path("additionalModelCalls").asInt()).isZero();
        assertThat(draft.toString().getBytes(StandardCharsets.UTF_8).length).isLessThanOrEqualTo(BudgetResearchDraftService.MAX_BYTES);
        assertThat(draft.path("markdown").asText()).doesNotContain("暂无可恢复的来源资料");
    }
    @Test void documentCapacityUnicodeCredentialsAndMarkupStayBounded() throws Exception {
        var rows=new ArrayList<WorkflowRepository.ToolReceiptRow>();
        for(int n=0;n<30;n++) rows.add(search("https://example.org/"+n,"<script>evil()</script> [来源9] api_key=secret-value "+"汉🧪".repeat(2000)));
        when(repo.completedSourceReceipts("wf-draft","tenant:owner")).thenReturn(rows);
        var draft=service.build(run("BUDGET_EXCEEDED","/api/research/workflows"),principal);
        assertThat(draft.toString().getBytes(StandardCharsets.UTF_8).length).isLessThanOrEqualTo(BudgetResearchDraftService.MAX_BYTES);
        assertThat(draft.path("sources").size()).isLessThanOrEqualTo(20);
        assertThat(draft.path("limits").path("omittedSources").asInt()).isEqualTo(30-draft.path("sources").size());
        assertThat(draft.toString()).doesNotContain("secret-value");
        assertThat(draft.path("markdown").asText()).doesNotContain("<script>","[来源9]").contains("&lt;script&gt;");
        for(var s:draft.path("sources")) {
            String excerpt=s.path("excerpt").asText();
            assertThat(excerpt.codePointCount(0,excerpt.length())).isLessThanOrEqualTo(1800);
            assertThat(s.path("excerptTruncated").asBoolean()).isTrue();
        }
    }
    @Test void noCollectedMaterialProducesAnHonestEmptyDraftWithoutCallingProviders() {
        var draft=service.build(run("BUDGET_EXCEEDED","/api/research/workflows"),principal);
        assertThat(draft.path("sources")).isEmpty(); assertThat(draft.path("checkedClaims")).isEmpty();
        assertThat(draft.path("markdown").asText()).contains("暂无可恢复的来源资料","未再次调用模型");
        verifyNoInteractions(db,views);
    }
    @Test void onlyExistingPublicCheckedClaimsRetainTheirDecisionAndUnknownScope() {
        var viewService=mock(EvidenceViewService.class); when(views.getIfAvailable()).thenReturn(viewService);
        var unknown=new EvidenceViewDtos.Tagged("unknown",null);
        var applicability=new EvidenceViewDtos.Applicability(unknown,unknown,List.of("Only v1; api_key=scope-secret"));
        var identity=new EvidenceViewDtos.Identity("Claim","claim",1,"hash","now");
        var claim=new EvidenceViewDtos.Claim(identity,"Recorded disputed statement","factual",applicability,
                "contested","check",true,"RECORDED_ONLY",List.of(),null);
        var view=new EvidenceViewDtos.View("v","wf-draft","BUDGET_EXCEEDED","AVAILABLE","RECORDED_ONLY",null,List.of(),
                List.of(),List.of(claim),List.of(),List.of(),List.of(),List.of());
        when(viewService.read("wf-draft",principal)).thenReturn(view);
        var draft=service.build(run("BUDGET_EXCEEDED","/api/research/agents"),principal);
        assertThat(draft.path("checkedClaims").get(0).path("decisionStatus").asText()).isEqualTo("contested");
        assertThat(draft.path("checkedClaims").get(0).path("applicability").path("version").path("status").asText()).isEqualTo("unknown");
        assertThat(draft.toString()).doesNotContain("scope-secret");
        assertThat(draft.path("markdown").asText()).contains("尚未最终发布","Only v1");
    }
}
