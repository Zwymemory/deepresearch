package com.deepresearch.evidence.publicview;

import com.deepresearch.evidence.EvidenceAdjudicator;
import com.deepresearch.evidence.EvidenceAuthority;
import com.deepresearch.security.AuthPrincipal;
import com.deepresearch.security.JwtTokenService;
import com.deepresearch.service.RagflowClient;
import com.deepresearch.workflow.WorkflowTokenService;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import static org.mockito.Mockito.when;
import static org.mockito.Mockito.clearInvocations;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.web.server.LocalServerPort;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.ai.vectorstore.VectorStore;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.testcontainers.containers.PostgreSQLContainer;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;
import org.testcontainers.utility.DockerImageName;

import java.net.URI;
import java.net.http.*;
import java.time.Duration;
import java.util.*;
import static com.deepresearch.evidence.EvidenceJson.*;
import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.verifyNoInteractions;

/** Actual public JWT filter/controller/service/JDBC/Flyway; isolated synthetic stored receipts only. */
@SpringBootTest(webEnvironment=SpringBootTest.WebEnvironment.RANDOM_PORT, properties={
    "deepresearch.workflow.enabled=true", "deepresearch.agent.evidence.enabled=true",
    "spring.autoconfigure.exclude=org.springframework.ai.vectorstore.pgvector.autoconfigure.PgVectorStoreAutoConfiguration",
    "spring.ai.openai.api-key=isolated-http-model-key", "spring.ai.zhipuai.api-key=isolated-http-embedding-key",
    "deepresearch.elasticsearch.url=http://127.0.0.1:1", "deepresearch.rerank.enabled=false",
    "server.shutdown=immediate", "spring.lifecycle.timeout-per-shutdown-phase=1s", "spring.config.import="
})
@ActiveProfiles("integration-test")
@Testcontainers
@org.springframework.test.annotation.DirtiesContext(
    classMode=org.springframework.test.annotation.DirtiesContext.ClassMode.AFTER_CLASS)
class EvidenceViewHttpIT {
    @Container static final PostgreSQLContainer<?> PG = new PostgreSQLContainer<>(DockerImageName.parse("pgvector/pgvector:pg16"))
            .withDatabaseName("deepresearch").withUsername("deepresearch").withPassword("deepresearch")
            .withInitScript("init-workflow-role.sql");
    @DynamicPropertySource static void database(DynamicPropertyRegistry p) {
        p.add("spring.datasource.url", PG::getJdbcUrl); p.add("spring.datasource.username", PG::getUsername); p.add("spring.datasource.password", PG::getPassword);
    }
    @LocalServerPort int port;
    @Autowired JdbcTemplate db;
    @Autowired JwtTokenService tokens;
    @Autowired WorkflowTokenService services;
    @MockitoBean VectorStore vectorStore;
    @MockitoBean RagflowClient ragflow;
    final HttpClient http = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
    record Run(String id, String project, String tenant, String owner, String session) { }
    record Reply(int status, JsonNode body, String raw, String cache) { }
    record Fixture(Run run, String checkId, JsonNode request, List<JsonNode> originals, JsonNode outcome) { }
    String token(Run r) { return token(r.tenant, r.owner); }
    String token(String tenant, String owner) { return tokens.issue(tenant, owner, List.of("USER"), 60L).authorizationHeader(); }
    Reply http(String method, String path, String auth, JsonNode body) throws Exception {
        var b = HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + port + path)).timeout(Duration.ofSeconds(20));
        if (auth != null) b.header("Authorization", auth);
        if (body != null) b.header("Content-Type", "application/json");
        if (method.equals("POST")) b.header("Idempotency-Key", "evidence-view-" + UUID.randomUUID());
        b.method(method, body == null ? HttpRequest.BodyPublishers.noBody() : HttpRequest.BodyPublishers.ofString(canonical(body)));
        var r = http.send(b.build(), HttpResponse.BodyHandlers.ofString());
        return new Reply(r.statusCode(), r.body().isBlank() ? object() : JSON.readTree(r.body()), r.body(), r.headers().firstValue("Cache-Control").orElse(""));
    }
    Reply get(Run r) throws Exception { return http("GET", path(r), token(r), null); }
    String path(Run r) { return "/api/research/workflows/" + r.id + "/evidence"; }
    Run run() throws Exception { return run("tenant-view", "owner-" + UUID.randomUUID(), null, true); }
    Run run(String tenant, String owner, String session, boolean agent) throws Exception {
        var body = object("question", "Investigate the synthetic API", "requestedTools", List.of("kb_search"));
        if (session != null) body.put("sessionId", session);
        var reply = http("POST", agent ? "/api/research/agents" : "/api/research/workflows", token(tenant, owner), body);
        assertThat(reply.status).withFailMessage(reply.raw).isEqualTo(202);
        String id = reply.body.path("runId").asText();
        return new Run(id, agent ? db.queryForObject("SELECT project_id FROM agent_research_run WHERE run_id=?", String.class, id) : null,
                tenant, owner, reply.body.path("sessionId").asText());
    }
    EvidenceAuthority.Grant grant(Run r) { return new EvidenceAuthority.Grant(new AuthPrincipal(r.tenant, r.owner, List.of("USER")), r.project, r.id, "task-main", "call-synthetic", UUID.randomUUID().toString()); }
    JsonNode applicability() { return object("subject", "API limits", "version", known("2.0"), "valid_at", unknown("Unestablished"), "conditions", List.of()); }
    JsonNode evidence(Run r, int index, String url) {
        String text = "Source " + index + " states the API limit.\nUNRELATED_SNAPSHOT_SECRET";
        var source = object("source_id", "source-" + index, "kind", url == null ? "knowledge" : "web", "title", "Synthetic source " + index,
                "locator", url == null ? object("dataset_id", "PRIVATE_DATASET", "document_id", "PRIVATE_DOC", "chunk_id", "PRIVATE_CHUNK", "path", "/private/fixture") : object("uri", url),
                "version", known("2.0"), "published_at", unknown("Unestablished"), "observed_at", "2026-10-01T00:00:00Z");
        return scoped("Evidence", grant(r), "evidence_id", "evidence-" + index, "version", 1, "run_id", r.id, "receipt_id", "receipt-" + r.id + "-" + index,
                "source", source, "snapshot", object("text", text, "sha256", sha(text)), "applicability", applicability(), "availability", "available", "validity", "unassessed",
                "prompt", "PROMPT_SECRET", "raw_response", "RAW_MODEL_SECRET", "claim_token", "CLAIM_TOKEN_SECRET");
    }
    void insertEvidence(Run r, JsonNode evidence, String corruption) {
        String receipt = evidence.path("receipt_id").asText(); var source = evidence.path("source");
        var metadata = object("source_id", source.path("source_id"), "snapshot_sha256", evidence.path("snapshot").path("sha256"),
                "source_metadata_sha256", sha(canonical(source)), "evidence_sha256", sha(canonical(evidence)), "parent_receipt_id", "search-original",
                "requested_candidate", object("sourceId", source.path("source_id"), "kind", source.path("kind")), "verified_observation", false);
        if (corruption.equals("receipt")) metadata.put("evidence_sha256", sha("different"));
        if (corruption.equals("source")) metadata.put("source_id", "foreign-source");
        if (corruption.equals("candidate")) ((ObjectNode) metadata.path("requested_candidate")).put("sourceId", "foreign-source");
        db.update("""
            INSERT INTO agent_evidence_read_receipt(receipt_id,tenant_id,owner_id,project_id,run_id,task_id,call_id,claim_token,
                source_id,parent_receipt_id,request_fingerprint,status,metadata,record_json,completed_at)
            VALUES (?,?,?,?,?,'task-main',?,?::uuid,?,'search-original',?,'COMPLETED',?::jsonb,?::jsonb,now())
            """, receipt, r.tenant, r.owner, r.project, r.id, "call-" + receipt, UUID.randomUUID().toString(), source.path("source_id").asText(), sha(receipt), canonical(metadata), canonical(evidence));
        insertRecord(r, evidence, corruption.equals("hash"));
    }
    void insertRecord(Run r, JsonNode record, boolean badHash) {
        String type = record.path("record_type").asText();
        String field = Map.of("Evidence", "evidence_id", "Claim", "claim_id", "DecisionRecord", "decision_id", "Challenge", "challenge_id", "ResearchPacket", "packet_id").get(type);
        db.update("""
            INSERT INTO agent_evidence_record(tenant_id,owner_id,project_id,record_type,record_id,version,run_id,read_receipt_id,payload,payload_sha256)
            VALUES (?,?,?,?,?,?,?, ?,?::jsonb,?)
            """, r.tenant, r.owner, r.project, type, record.path(field).asText(), record.path("version").asInt(1), r.id,
                type.equals("Evidence") ? record.path("receipt_id").asText() : null, canonical(record), sha(badHash ? "incorrect" : canonical(record)));
    }
    Fixture fixture(Run r, List<String> relations, String url, String corruption, boolean pending) {
        return fixture(r, relations, url, corruption, pending, "evidence-");
    }
    Fixture fixture(Run r, List<String> relations, String url, String corruption, boolean pending, String evidencePrefix) {
        var originals = new ArrayList<JsonNode>(); var proposals = new ArrayList<JsonNode>(); var metadata = new HashMap<String, JsonNode>();
        for (int i = 0; i < relations.size(); i++) {
            var e = evidence(r, i, url);
            ((ObjectNode) e).put("evidence_id", evidencePrefix + i);
            if (corruption.equals("version")) ((ObjectNode) e.path("applicability")).set("version", known("3.0"));
            if (corruption.equals("oversized-condition")) ((ObjectNode) e.path("applicability")).set("conditions", JSON.valueToTree(List.of("😀".repeat(1001))));
            if (corruption.equals("large-quote")) {
                String text = "Q".repeat(1200) + "\nUNRELATED_SNAPSHOT_SECRET";
                ((ObjectNode) e.path("snapshot")).put("text", text).put("sha256", sha(text));
            }
            insertEvidence(r, e, corruption); originals.add(e);
            proposals.add(object("evidence_id", e.path("evidence_id"), "relation", relations.get(i), "quote", corruption.equals("large-quote") ? "Q".repeat(1200) : "Source " + i + " states the API limit.", "reason", "PRIVATE_MODEL_RATIONALE"));
            metadata.put(e.path("evidence_id").asText(), object("verified_observation", false));
        }
        String check = "check-" + r.id;
        var request = object("protocol_version", "evidence-check/2", "check_id", check, "claims", List.of(object("claim_id", "claim-" + r.id, "text", "API limit hypothesis", "kind", "factual", "applicability", applicability())),
                "evidence", originals, "investigation_id", sha(r.id), "dispute_round", 0, "parent_check_id", null, "prior_relations", List.of(), "prompt", "CHECK_PROMPT_SECRET");
        var response = object("claims", List.of(object("claim_id", "claim-" + r.id, "relations", proposals, "limitations", List.of("PRIVATE_MODEL_LIMITATION"))), "follow_up_actions", List.of());
        var outcome = JSON.valueToTree(new EvidenceAdjudicator().adjudicate(grant(r), request, response, "assessment-synthetic", metadata));
        // Simulate persisted dispositions before computing all hashes. A follow-up may retain a
        // previously checked direction without resolving whether it applies to the question.
        if (corruption.equals("retained") || corruption.equals("adopted-overlap")) {
            var decision = (ObjectNode) outcome.at("/records/1");
            decision.putArray("unresolved_evidence_ids").add(evidencePrefix + 0);
            if (corruption.equals("retained")) {
                ((ObjectNode) outcome.at("/records/0")).put("decision_status", "insufficient");
                decision.put("decision_status", "insufficient").putArray("adopted_evidence_ids");
            }
        }
        if (corruption.equals("unresolved-on-resolved")) {
            var decision = (ObjectNode) outcome.at("/records/1");
            decision.putArray("dismissed_evidence");
            decision.putArray("unresolved_evidence_ids").add(evidencePrefix + 1);
        }
        if (corruption.equals("quote")) {
            var link = (ObjectNode) outcome.path("records").get(0).path("evidence_links").get(0); ((ObjectNode) link.path("quote")).put("sha256", sha("bad-quote"));
        }
        if (corruption.equals("link")) ((ObjectNode) outcome.path("records").get(1)).set("adopted_evidence_ids", JSON.valueToTree(List.of("foreign-evidence")));
        if (!pending) for (var record : outcome.path("records")) insertRecord(r, record, false);
        JsonNode storedOutcome = outcome;
        if (corruption.equals("result")) { storedOutcome = outcome.deepCopy(); ((ObjectNode) storedOutcome.path("records").get(0)).put("text", "Different result"); }
        db.update("""
            INSERT INTO agent_evidence_check(check_id,tenant_id,owner_id,project_id,run_id,task_id,call_id,investigation,
                dispute_round,request_fingerprint,request_sha256,request,status,response_sha256,assessment_id,result,completed_at)
            VALUES (?,?,?,?,?,'task-main',?,?,0,?,?,?::jsonb,?,?,?,?::jsonb,?)
            """, check, r.tenant, r.owner, r.project, r.id, "call-" + check, sha(r.id), sha(check),
                sha(corruption.equals("request") ? "bad-request" : canonical(request)), canonical(request), pending ? "AWAITING_MODEL" : "COMPLETED",
                pending ? null : sha(canonical(response)), pending ? null : "assessment-synthetic", pending ? null : canonical(storedOutcome), pending ? null : java.time.OffsetDateTime.now());
        return new Fixture(r, check, request, originals, outcome);
    }
    Fixture fixture(Run r, List<String> relations) { return fixture(r, relations, null, "", false); }

    String writerTool(Run r, String claim, String suffix) {
        String call = "tool-" + sha(r.id + ":" + suffix).substring(0, 32);
        db.update("""
                INSERT INTO agent_research_operation(run_id,operation_key,attempt,kind,purpose,request_hash,status,input_reserved,output_reserved,claim_token)
                VALUES (?,?,1,'TOOL','TOOL',?,'RESERVED',0,0,?::uuid)
                """, r.id, call, sha(call), claim);
        return call;
    }
    JsonNode writerIds(Run r, String claim, String call) {
        return object("project_id", r.project, "run_id", r.id, "task_id", "task-main", "call_id", call, "claim_token", claim);
    }
    Reply writerPrepare(Run r, String condition, boolean complete) throws Exception {
        String claim = UUID.randomUUID().toString();
        db.update("UPDATE agent_workflow_run SET status='WORKING',stage='WORKING',claim_token=?::uuid,lease_until=now()+interval '5 minutes' WHERE run_id=?", claim, r.id);
        db.update("""
                INSERT INTO agent_research_task(run_id,task_id,objective,status,acceptance_criteria,plan_version,task_json,claim_token)
                VALUES (?,'task-main','Verify synthetic API conditions','running',ARRAY['Bounded source condition'],1,'{}',?::uuid)
                """, r.id, claim);
        db.update("""
                INSERT INTO kb_document(doc_id,title,source_type,filename,raw_content,content_hash,version,status)
                VALUES ('writer-unicode-doc','Synthetic Unicode source','text','synthetic.md','fixture','synthetic',1,'DONE') ON CONFLICT DO NOTHING
                """);
        db.update("""
                INSERT INTO kb_ragflow_document(legacy_doc_id,dataset_id,document_id,version,content_hash,sync_status)
                VALUES ('writer-unicode-doc','writer-dataset','writer-document',1,'synthetic','DONE') ON CONFLICT DO NOTHING
                """);
        String text = "Document version: 2.0\nDocument conditions: " + condition + "\nThe API allows 100 requests.\n";
        when(ragflow.datasets()).thenReturn(List.of("writer-dataset"));
        when(ragflow.chunk("writer-dataset", "writer-document", "writer-chunk"))
                .thenReturn(object("id", "writer-chunk", "doc_id", "writer-document", "content", text));
        when(ragflow.documentChunkPages(org.mockito.ArgumentMatchers.eq("writer-dataset"),
                org.mockito.ArgumentMatchers.eq("writer-document"), org.mockito.ArgumentMatchers.anyLong()))
                .thenReturn(List.of(object("doc",object("id","writer-document","dataset_id","writer-dataset","run","DONE"),
                        "total",1,"chunks",List.of(object("id","writer-chunk","document_id","writer-document",
                                "dataset_id","writer-dataset","available",true,"content",text,"positions",List.of())))));
        String search = writerTool(r, claim, "search");
        db.update("UPDATE agent_research_operation SET status='SETTLED',safe_result='{}',actual_usage='{}',settled_at=now() WHERE run_id=? AND operation_key=?", r.id, search);
        var searchResult = object("success", true, "tool", "kb_search", "evidence", List.of(object("evidenceId", "writer-source",
                "uriOrChunkKey", "ragflow:writer-dataset:writer-document:writer-chunk", "title", "Synthetic Unicode source")));
        db.update("""
                INSERT INTO agent_workflow_tool_receipt(run_id,call_id,task_id,tool_name,request_fingerprint,status,safe_result,completed_at,claim_token,
                    mcp_execution_status,mcp_safe_result,mcp_claim_token,mcp_started_at,mcp_completed_at)
                VALUES (?,?,'task-main','kb_search',?,'COMPLETED','{}',now(),?::uuid,'COMPLETED',?::jsonb,?::uuid,now(),now())
                """, r.id, search, sha(search), claim, canonical(searchResult), claim);
        String service = "Bearer " + services.issueServiceToken("workflow-sidecar", 60).token();
        String read = writerTool(r, claim, "read");
        var source = http("POST", "/internal/agent/evidence/read", service,
                object("identifiers", writerIds(r, claim, read), "source_id", "writer-source"));
        assertThat(source.status).withFailMessage(source.raw).isEqualTo(200);
        String checkCall = writerTool(r, claim, "check");
        var scope = applicability(); ((ObjectNode) scope).set("conditions", JSON.valueToTree(List.of(condition)));
        var prepared = http("POST", "/internal/agent/evidence/checks/prepare", service,
                object("identifiers", writerIds(r, claim, checkCall), "claims", List.of(object("text", "The API allows 100 requests.", "kind", "factual", "applicability", scope)),
                        "evidence_ids", List.of(source.body.path("evidence_id").asText()), "dispute_round", 0));
        if (!complete) return prepared;
        assertThat(prepared.status).withFailMessage(prepared.raw).isEqualTo(200);
        String claimId = prepared.body.path("request").path("claims").get(0).path("claim_id").asText();
        var response = object("claims", List.of(object("claim_id", claimId, "relations", List.of(object("evidence_id", source.body.path("evidence_id"),
                        "relation", "supports", "quote", "The API allows 100 requests.", "reason", "Synthetic original paragraph")), "limitations", List.of())), "follow_up_actions", List.of());
        var bound = object("value", response, "request_binding", object("check_id", prepared.body.path("check_id"), "request_sha256", prepared.body.path("request_sha256"), "response_sha256", sha(canonical(response))));
        db.update("""
                INSERT INTO agent_research_operation(run_id,operation_key,attempt,kind,purpose,request_hash,status,input_reserved,output_reserved,claim_token)
                VALUES (?,'model:unicode-fixture',1,'MODEL','CHECK',?,'RESERVED',100,100,?::uuid)
                """, r.id, sha("unicode-fixture"), claim);
        db.update("UPDATE agent_research_operation SET status='SETTLED',safe_result=?::jsonb,actual_usage='{}',settled_at=now() WHERE run_id=? AND operation_key='model:unicode-fixture'", canonical(bound), r.id);
        var completed = http("POST", "/internal/agent/evidence/checks/complete", service,
                object("identifiers", writerIds(r, claim, checkCall), "check_id", prepared.body.path("check_id"), "model_call_id", "model:unicode-fixture", "response", response));
        assertThat(completed.status).withFailMessage(completed.raw).isEqualTo(200);
        return completed;
    }
    @ParameterizedTest @ValueSource(ints={600, 1000})
    void productionWriterNonBmpConditionsRemainReadableAtCodepointBoundary(int codepoints) throws Exception {
        var r = run(); String condition = "😀".repeat(codepoints);
        assertThat(condition.codePointCount(0, condition.length())).isEqualTo(codepoints);
        assertThat(condition.length()).isEqualTo(codepoints * 2);
        writerPrepare(r, condition, true);
        clearInvocations(ragflow, vectorStore);
        var before = databaseState(r); var reply = get(r);
        assertThat(reply.status).withFailMessage(reply.raw).isEqualTo(200);
        assertThat(reply.body.path("availability").asText()).isEqualTo("AVAILABLE");
        assertThat(reply.body.path("claims").get(0).path("applicability").path("conditions").get(0).asText()).isEqualTo(condition);
        assertThat(reply.body.path("evidence").get(0).path("applicability").path("conditions").get(0).asText()).isEqualTo(condition);
        assertThat(reply.body.path("claims").get(0).path("decisionStatus").asText()).isEqualTo("supported");
        assertThat(databaseState(r)).isEqualTo(before); verifyNoInteractions(ragflow, vectorStore);
    }
    @Test void overLimitNonBmpConditionsAreRejectedByWriterAndByStoredReadValidation() throws Exception {
        var writer = run(); var rejected = writerPrepare(writer, "😀".repeat(1001), false);
        assertThat(rejected.status).isEqualTo(422);
        assertThat(rejected.body).isEqualTo(object("errorCode", "EVIDENCE_TEXT_INVALID"));
        assertThat(db.queryForObject("SELECT count(*) FROM agent_evidence_check WHERE run_id=?", Integer.class, writer.id)).isZero();
        var invalid = run(); fixture(invalid, List.of("supports"), null, "oversized-condition", false);
        assertThat(get(invalid).body).isEqualTo(object("errorCode", "EVIDENCE_VIEW_INTEGRITY_INVALID"));
        assertThat(get(invalid).status).isEqualTo(409);
    }

    @Test void publicAuthenticationRejectsAnonymousInternalDelegationAndSpoofedHeaders() throws Exception {
        var r = run();
        assertThat(http("GET", path(r), null, null).status).isEqualTo(401);
        assertThat(http("GET", path(r), "Bearer invalid", null).status).isEqualTo(401);
        assertThat(http("GET", path(r), "Bearer " + services.issueServiceToken("fixture", 60).token(), null).status).isEqualTo(401);
        String delegation = services.issueDelegation(r.tenant, r.owner, r.id, "grant-fixture", "task-main", UUID.randomUUID().toString(), List.of("kb_search"), 60).token();
        assertThat(http("GET", path(r), "Bearer " + delegation, null).status).isEqualTo(401);
        var raw = http.send(HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + port + path(r))).header("X-User-Id", r.owner).build(), HttpResponse.BodyHandlers.ofString());
        assertThat(raw.statusCode()).isEqualTo(401);
    }
    @Test void fullScopeIsolationIncludesOtherRunsInSameProjectAndBrowserParametersCannotOverrideScope() throws Exception {
        var r = run(); fixture(r, List.of("supports"));
        assertThat(http("GET", path(r), token(r.tenant, "another-user"), null).status).isEqualTo(404);
        assertThat(http("GET", path(r), token("another-tenant", r.owner), null).status).isEqualTo(404);
        assertThat(http("GET", "/api/research/workflows/missing/evidence", token(r), null).status).isEqualTo(404);
        var other = run(r.tenant, r.owner, r.session, true);
        assertThat(other.project).isEqualTo(r.project);
        assertThat(get(other).body.path("availability").asText()).isEqualTo("NO_RECORDS_YET");
        var reply = http("GET", path(other) + "?tenantId=another-tenant&ownerId=another-user&projectId=" + r.project + "&runId=" + r.id, token(other), null);
        assertThat(reply.body.path("evidence")).isEmpty();
    }
    @Test void ordinaryWorkflowIsExplicitlyUnsupportedAndAnAgentWithNoRowsIsNotAConflictConclusion() throws Exception {
        var ordinary = run("tenant-view", "ordinary-" + UUID.randomUUID(), null, false);
        assertThat(get(ordinary).body.path("availability").asText()).isEqualTo("UNSUPPORTED_MODE");
        var r = run(); var reply = get(r);
        assertThat(reply.status).isEqualTo(200); assertThat(reply.cache).contains("no-store");
        assertThat(reply.body.path("schemaVersion").asText()).isEqualTo("evidence-view/1");
        assertThat(reply.body.path("availability").asText()).isEqualTo("NO_RECORDS_YET");
        assertThat(reply.body.path("limitations").toString()).contains("EMPTY_DOES_NOT_PROVE_NO_CONFLICT");
    }
    @Test void sourceOnlyAndAwaitingCheckRemainRecordedIncomplete() throws Exception {
        var only = run(); insertEvidence(only, evidence(only, 0, null), "");
        assertThat(get(only).body.path("availability").asText()).isEqualTo("RECORDED_INCOMPLETE");
        var pending = run(); fixture(pending, List.of("supports"), null, "", true);
        var view = get(pending).body;
        assertThat(view.path("availability").asText()).isEqualTo("RECORDED_INCOMPLETE");
        assertThat(view.path("checks").get(0).path("status").asText()).isEqualTo("AWAITING_MODEL"); assertThat(view.path("claims")).isEmpty();
    }
    @Test void supportedProjectionKeepsIdentityAndQuoteButOmitsUnrelatedAndSensitiveMaterial() throws Exception {
        var r = run(); var f = fixture(r, List.of("supports")); var reply = get(r);
        assertThat(reply.status).withFailMessage(reply.raw).isEqualTo(200);
        var view = reply.body; assertThat(view.path("availability").asText()).isEqualTo("AVAILABLE");
        var evidence = view.path("evidence").get(0); var claim = view.path("claims").get(0);
        assertThat(evidence.path("identity").path("payloadSha256").asText()).isEqualTo(sha(canonical(f.originals.get(0))));
        assertThat(evidence.path("url").isNull()).isTrue(); assertThat(evidence.path("publishedAt").path("status").asText()).isEqualTo("unknown");
        assertThat(evidence.path("applicability").path("validAt").path("status").asText()).isEqualTo("unknown");
        assertThat(claim.path("decisionStatus").asText()).isEqualTo("supported");
        assertThat(claim.path("publicationState").asText()).isEqualTo("RECORDED_ONLY");
        assertThat(claim.path("evidenceLinks").get(0).path("quote").path("text").asText()).isEqualTo("Source 0 states the API limit.");
        assertThat(reply.raw).doesNotContain("SECRET", "PRIVATE_", "claim_token", "rationale", "prompt", "locator", "snapshot\"", "tenant-view", "/private/fixture");
        verifyNoInteractions(ragflow, vectorStore);
    }
    @Test void actualConflictRequiresBothBoundOpposingRelationsAndInsufficientIsSeparate() throws Exception {
        var conflict = run(); fixture(conflict, List.of("supports", "refutes")); var view = get(conflict).body;
        assertThat(view.path("claims").get(0).path("decisionStatus").asText()).isEqualTo("contested");
        assertThat(view.path("disagreements")).hasSize(1);
        assertThat(view.path("disagreements").get(0).path("supportingEvidenceIds").toString()).contains("evidence-0");
        assertThat(view.path("disagreements").get(0).path("refutingEvidenceIds").toString()).contains("evidence-1");
        var insufficient = run(); fixture(insufficient, List.of("insufficient")); var sparse = get(insufficient).body;
        assertThat(sparse.path("claims").get(0).path("decisionStatus").asText()).isEqualTo("insufficient");
        assertThat(sparse.path("disagreements")).isEmpty();
        assertThat(sparse.path("decisions").get(0).path("gapCodes").toString()).contains("INSUFFICIENT_EVIDENCE");
    }
    @ParameterizedTest @ValueSource(strings={"supports", "refutes"})
    void finalizedInsufficientCanRetainOneDirectionWithoutReportingAConflict(String relation) throws Exception {
        var r = run(); var f = fixture(r, List.of(relation), null, "retained", false);
        var items = List.of(object("claim", f.outcome.at("/records/0"), "decision", f.outcome.at("/records/1")));
        var result = object("run_id", r.id, "approved", true, "answer", "PRIVATE_REPORT_PROSE",
                "answer_sha256", sha("PRIVATE_REPORT_PROSE"), "terminal_status", "INSUFFICIENT_EVIDENCE",
                "claims", items, "citations", List.of("source-0"));
        db.update("INSERT INTO agent_research_publication(run_id,call_id,request_hash,status,answer_hash,citations,result,proof,completed_at) VALUES (?,'publish-retained',?,'COMPLETED',?,?::jsonb,?::jsonb,?::jsonb,now())",
                r.id, sha("retained"), sha("PRIVATE_REPORT_PROSE"), canonical(result.path("citations")), canonical(result), canonical(result));
        db.update("UPDATE agent_workflow_run SET status='INSUFFICIENT_EVIDENCE',final_response=?::jsonb WHERE run_id=?", canonical(result), r.id);
        var reply = get(r);
        assertThat(reply.status).withFailMessage(reply.raw).isEqualTo(200);
        assertThat(reply.body.at("/claims/0/publicationState").asText()).isEqualTo("IN_FINALIZED_REPORT");
        assertThat(reply.body.at("/claims/0/decisionStatus").asText()).isEqualTo("insufficient");
        assertThat(reply.body.at("/claims/0/evidenceLinks/0/relation").asText()).isEqualTo(relation);
        assertThat(reply.body.at("/claims/0/evidenceLinks/0/disposition").asText()).isEqualTo("unresolved");
        assertThat(reply.body.at("/decisions/0/adoptedEvidenceIds")).isEmpty();
        assertThat(reply.body.at("/decisions/0/unresolvedEvidenceIds/0").asText()).isEqualTo("evidence-0");
        assertThat(reply.body.path("disagreements")).isEmpty();
        assertThat(reply.raw).doesNotContain("PRIVATE_REPORT_PROSE", "PRIVATE_MODEL_RATIONALE");
    }
    @ParameterizedTest @ValueSource(strings={"supports", "refutes"})
    void resolvedDecisionCannotMixAdoptedAndUnresolvedSources(String direction) throws Exception {
        var r = run(); fixture(r, List.of(direction, "insufficient"), null, "unresolved-on-resolved", false);
        var reply = get(r);
        assertThat(reply.status).isEqualTo(409);
        assertThat(reply.body).isEqualTo(object("errorCode", "EVIDENCE_VIEW_INTEGRITY_INVALID"));
    }
    @ParameterizedTest @ValueSource(strings={"hash", "receipt", "source", "candidate", "request", "quote", "link", "result", "adopted-overlap"})
    void corruptionFailsClosedWithoutLeakingRawRecords(String corruption) throws Exception {
        var r = run(); fixture(r, List.of("supports"), null, corruption, false); var reply = get(r);
        assertThat(reply.status).withFailMessage(reply.raw).isEqualTo(409);
        assertThat(reply.body).isEqualTo(object("errorCode", "EVIDENCE_VIEW_INTEGRITY_INVALID"));
    }
    @ParameterizedTest @ValueSource(strings={"https://user:password@example.invalid/page", "http://127.0.0.1/private", "https://service.internal/secret", "https://example.org/page?token=private", "file:///private/data", "https://example.org/page#secret"})
    void unsafeOrCredentialBearingUrlsAreUnavailable(String url) throws Exception {
        var r = run(); fixture(r, List.of("supports"), url, "", false); var reply = get(r);
        assertThat(reply.status).withFailMessage(reply.raw).isEqualTo(200); assertThat(reply.body.path("evidence").get(0).path("url").isNull()).isTrue();
        assertThat(reply.raw).doesNotContain(url);
    }
    @Test void safePublicUrlIsProjected() throws Exception {
        var r = run(); fixture(r, List.of("supports"), "https://example.org/source", "", false);
        assertThat(get(r).body.path("evidence").get(0).path("url").asText()).isEqualTo("https://example.org/source");
    }
    @Test void refutedAndDismissedScopeMismatchesStayDistinctFromDisagreement() throws Exception {
        var r = run(); fixture(r, List.of("refutes")); var refuted = get(r).body;
        assertThat(refuted.path("claims").get(0).path("decisionStatus").asText()).isEqualTo("refuted");
        assertThat(refuted.path("claims").get(0).path("evidenceLinks").get(0).path("disposition").asText()).isEqualTo("adopted");
        var other = run(); fixture(other, List.of("supports"), null, "version", false); var rejected = get(other).body;
        assertThat(rejected.path("claims").get(0).path("decisionStatus").asText()).isEqualTo("insufficient");
        assertThat(rejected.path("claims").get(0).path("evidenceLinks").get(0).path("disposition").asText()).isEqualTo("dismissed");
        assertThat(rejected.path("disagreements")).isEmpty();
    }
    @Test void terminalClaimsWithoutSealFailClosedAndCannotPublishCandidateProse() throws Exception {
        var r = run(); var f = fixture(r, List.of("supports"));
        var response = object("answer", "PRIVATE_CANDIDATE_ANSWER", "claims", List.of(object("claim", f.outcome.path("records").get(0), "decision", f.outcome.path("records").get(1))));
        db.update("UPDATE agent_workflow_run SET status='SUCCEEDED',final_response=?::jsonb WHERE run_id=?", canonical(response), r.id);
        var reply = get(r); assertThat(reply.status).isEqualTo(409); assertThat(reply.raw).doesNotContain("PRIVATE_CANDIDATE_ANSWER");
    }
    @Test void capacityReturnsNoMisleadingPartialRecords() throws Exception {
        var r = run();
        for (int i = 0; i <= 256; i++) insertRecord(r, scoped("ResearchPacket", grant(r), "run_id", r.id, "packet_id", "packet-" + i), false);
        var reply = get(r); assertThat(reply.status).isEqualTo(200);
        assertThat(reply.body.path("availability").asText()).isEqualTo("BOUNDED_OUT");
        assertThat(reply.body.path("limits").path("completeProjection").asBoolean()).isFalse();
        assertThat(reply.body.path("evidence")).isEmpty(); assertThat(reply.body.path("claims")).isEmpty();
    }
    @Test void oversizedQuoteIsOmittedWithExactHashAndCodepointRange() throws Exception {
        var r = run(); fixture(r, List.of("supports"), null, "large-quote", false); var reply = get(r);
        assertThat(reply.status).withFailMessage(reply.raw).isEqualTo(200);
        var quote = reply.body.path("claims").get(0).path("evidenceLinks").get(0).path("quote");
        assertThat(quote.path("text").isNull()).isTrue(); assertThat(quote.path("textAvailability").asText()).isEqualTo("OMITTED_SIZE_LIMIT");
        assertThat(quote.path("sha256").asText()).isEqualTo(sha("Q".repeat(1200))); assertThat(quote.path("end").asInt()).isEqualTo(1200);
        assertThat(reply.raw).doesNotContain("UNRELATED_SNAPSHOT_SECRET");
    }
    @ParameterizedTest @ValueSource(strings={"reads", "checks", "bytes"})
    void inputCapsApplyToEveryLedgerWithoutReturningAPartialConclusion(String ledger) throws Exception {
        var r = run();
        if (ledger.equals("reads")) for (int i = 0; i < 129; i++) insertEvidence(r, evidence(r, i, null), "");
        else if (ledger.equals("checks")) for (int i = 0; i < 129; i++) {
            var request = object("check_id", "check-cap-" + i);
            db.update("""
                INSERT INTO agent_evidence_check(check_id,tenant_id,owner_id,project_id,run_id,task_id,call_id,investigation,
                    dispute_round,request_fingerprint,request_sha256,request,status)
                VALUES (?,?,?,?,?,'task-main',?,?,0,?,?,?::jsonb,'AWAITING_MODEL')
                """, "check-cap-" + r.id + "-" + i, r.tenant, r.owner, r.project, r.id, "call-" + i, sha("investigation-" + i), sha("call-" + i), sha(canonical(request)), canonical(request));
        } else for (int i = 0; i < 27; i++) insertRecord(r, scoped("ResearchPacket", grant(r), "run_id", r.id, "packet_id", "packet-" + i, "raw_private", "X".repeat(80000)), false);
        var reply = get(r); assertThat(reply.status).isEqualTo(200); assertThat(reply.body.path("availability").asText()).isEqualTo("BOUNDED_OUT");
        assertThat(reply.body.path("limits").path("completeProjection").asBoolean()).isFalse(); assertThat(reply.body.path("checks")).isEmpty();
    }
    @Test void recordedBlockedCapacityGapIsIncompleteAndNotADisagreement() throws Exception {
        var r = run(); insertEvidence(r, evidence(r, 0, null), "");
        var blocked = object("attempt_id", "blocked-" + r.id, "tenant_id", r.tenant, "owner_id", r.owner, "project_id", r.project, "run_id", r.id,
                "investigation_id", sha(r.id), "dispute_round", 0, "error_code", "EVIDENCE_CAPACITY_EXCEEDED", "evidence_ids", List.of("evidence-0"), "claim_texts", List.of("SECRET_CANDIDATE"));
        db.update("INSERT INTO agent_evidence_blocked_attempt(attempt_id,tenant_id,owner_id,project_id,run_id,investigation,payload,payload_sha256) VALUES (?,?,?,?,?,?,?::jsonb,?)",
                "blocked-" + r.id, r.tenant, r.owner, r.project, r.id, sha(r.id), canonical(blocked), sha(canonical(blocked)));
        var reply = get(r); assertThat(reply.body.path("availability").asText()).isEqualTo("RECORDED_INCOMPLETE");
        assertThat(reply.body.path("blockedAttempts")).hasSize(1); assertThat(reply.body.path("disagreements")).isEmpty(); assertThat(reply.raw).doesNotContain("SECRET_CANDIDATE");
    }
    void seal(Fixture f, String status) {
        var r = f.run;
        var items = List.of(object("claim", f.outcome.path("records").get(0), "decision", f.outcome.path("records").get(1)));
        var result = object("run_id", r.id, "approved", true, "answer_sha256", sha("UNPUBLISHED_PROSE_SECRET"), "answer", "UNPUBLISHED_PROSE_SECRET", "terminal_status", status, "claims", items, "citations", List.of("source-0"));
        var proof = object("run_id", r.id, "terminal_status", status, "approved", true, "answer_sha256", sha("UNPUBLISHED_PROSE_SECRET"), "claims", items);
        db.update("INSERT INTO agent_research_publication(run_id,call_id,request_hash,status,answer_hash,citations,result,proof,completed_at) VALUES (?,'publish-fixture',?,'COMPLETED',?,?::jsonb,?::jsonb,?::jsonb,now())",
                r.id, sha("fixture"), sha("UNPUBLISHED_PROSE_SECRET"), canonical(result.path("citations")), canonical(result), canonical(proof));
        db.update("UPDATE agent_workflow_run SET status=?,stage=?,claim_token=NULL,lease_until=NULL,final_response=?::jsonb WHERE run_id=?", status, status, canonical(result), r.id);
    }
    @Test void terminalReadIsStableAndPublicationMembershipRequiresExactSealWithoutReturningAnswer() throws Exception {
        var r = run();
        seal(fixture(r, List.of("supports")), "SUCCEEDED");
        var before = databaseState(r); var first = get(r); var second = get(r);
        assertThat(first.status).withFailMessage(first.raw).isEqualTo(200); assertThat(second.raw).isEqualTo(first.raw);
        assertThat(first.body.path("publicationState").asText()).isEqualTo("FINALIZED_REPORT");
        assertThat(first.body.at("/claims/0/comparisonKey").asText()).matches("[a-f0-9]{64}");
        assertThat(first.body.path("claims").get(0).path("publicationState").asText()).isEqualTo("IN_FINALIZED_REPORT");
        assertThat(first.raw).doesNotContain("UNPUBLISHED_PROSE_SECRET", "answer\""); assertThat(databaseState(r)).isEqualTo(before);
        verifyNoInteractions(ragflow, vectorStore);
    }
    @ParameterizedTest @ValueSource(strings={"none","claims","proof","projection","foreign-run"})
    void separatedProjectProofIsReadableAndAnyTamperingStillFailsClosed(String corruption) throws Exception {
        var r=run(); var f=fixture(r,List.of("supports"));
        var items=List.of(object("claim",f.outcome.path("records").get(0),"decision",f.outcome.path("records").get(1)));
        var proof=object("run_id",r.id,"approved",true,"answer","PRIVATE_REPORT_PROSE",
                "answer_sha256",sha("PRIVATE_REPORT_PROSE"),"terminal_status","SUCCEEDED",
                "report_status","complete","claims",items,"unfinished_goals",List.of());
        var result=proof.deepCopy();result.set("citations",JSON.valueToTree(List.of("source-0")));
        result.set("claims_projection",object("method","sealed-project-claims/1","sha256",sha(canonical(proof.path("claims"))),
                "proof_sha256",sha(canonical(proof)),"claim_count",1));result.remove("claims");
        var finalized=com.deepresearch.evidence.SealedReportClaims.restore(result,proof);
        if(corruption.equals("claims"))((ObjectNode)proof.path("claims").get(0).path("claim")).put("text","TAMPERED");
        if(corruption.equals("proof"))proof.set("unfinished_goals",JSON.valueToTree(List.of("HIDDEN_GAP")));
        if(corruption.equals("projection"))((ObjectNode)result.path("claims_projection")).put("claim_count",0);
        if(corruption.equals("foreign-run"))proof.put("run_id","foreign-run");
        db.update("INSERT INTO agent_research_publication(run_id,call_id,request_hash,status,answer_hash,citations,result,proof,completed_at) VALUES (?,'publish-projected',?,'COMPLETED',?,?::jsonb,?::jsonb,?::jsonb,now())",
                r.id,sha("projected"),sha("PRIVATE_REPORT_PROSE"),canonical(result.path("citations")),canonical(result),canonical(proof));
        db.update("UPDATE agent_workflow_run SET status='SUCCEEDED',stage='SUCCEEDED',claim_token=NULL,lease_until=NULL,final_response=?::jsonb WHERE run_id=?",canonical(finalized),r.id);
        var before=databaseState(r);var reply=get(r);
        assertThat(reply.status).withFailMessage(reply.raw).isEqualTo(corruption.equals("none")?200:409);
        if(corruption.equals("none")) {
            assertThat(reply.body.path("publicationState").asText()).isEqualTo("FINALIZED_REPORT");
            assertThat(reply.body.path("claims").get(0).path("publicationState").asText()).isEqualTo("IN_FINALIZED_REPORT");
        } else assertThat(reply.body.path("errorCode").asText()).isEqualTo("EVIDENCE_VIEW_INTEGRITY_INVALID");
        assertThat(reply.raw).doesNotContain("PRIVATE_REPORT_PROSE","TAMPERED","HIDDEN_GAP","UNRELATED_SNAPSHOT_SECRET");
        assertThat(databaseState(r)).isEqualTo(before);verifyNoInteractions(ragflow,vectorStore);
    }
    @Test void anEmptyFinalizedInsufficientReportHasPublicationStateButNeverClaimsOrProse() throws Exception {
        var r = run();
        var result = object("run_id", r.id, "approved", true, "answer", "PRIVATE_EMPTY_REPORT", "answer_sha256", sha("PRIVATE_EMPTY_REPORT"),
                "terminal_status", "INSUFFICIENT_EVIDENCE", "claims", List.of(), "citations", List.of());
        db.update("INSERT INTO agent_research_publication(run_id,call_id,request_hash,status,answer_hash,citations,result,proof,completed_at) VALUES (?,'publish-empty',?,'COMPLETED',?,'[]',?::jsonb,?::jsonb,now())",
                r.id, sha("empty"), sha("PRIVATE_EMPTY_REPORT"), canonical(result), canonical(result));
        var interim = get(r); assertThat(interim.body.path("publicationState").asText()).isEqualTo("RECORDED_ONLY");
        db.update("UPDATE agent_workflow_run SET status='INSUFFICIENT_EVIDENCE',final_response=?::jsonb WHERE run_id=?", canonical(result), r.id);
        var reply = get(r); assertThat(reply.status).withFailMessage(reply.raw).isEqualTo(200);
        assertThat(reply.body.path("publicationState").asText()).isEqualTo("FINALIZED_REPORT");
        assertThat(reply.body.path("claims")).isEmpty(); assertThat(reply.raw).doesNotContain("PRIVATE_EMPTY_REPORT");
    }
    String wiki(Run first, Run second) {
        return "/api/research/projects/" + first.project + "/wiki?runId=" + first.id + "&runId=" + second.id;
    }

    @Test void wikiUsesOnlySealedHistoricalReferencesAndLeavesBothRunsUntouched() throws Exception {
        var a = run();
        var b = run(a.tenant, a.owner, a.session, true);
        seal(fixture(a, List.of("supports", "insufficient"), "https://example.org/source", "", false), "SUCCEEDED");
        seal(fixture(b, List.of("refutes"), "https://example.org/hidden?token=PRIVATE_TOKEN", "retained", false,
                "second-evidence-"), "INSUFFICIENT_EVIDENCE");
        var beforeA = databaseState(a);
        var beforeB = databaseState(b);
        clearInvocations(ragflow, vectorStore);
        var reply = http("GET", wiki(a, b), token(a), null);
        assertThat(reply.status).withFailMessage(reply.raw).isEqualTo(200);
        assertThat(reply.cache).contains("no-store");
        assertThat(reply.body.path("schemaVersion").asText()).isEqualTo("project-evidence-wiki/1");
        assertThat(reply.body.path("projectId").asText()).isEqualTo(a.project);
        assertThat(reply.body.path("runIds")).isEqualTo(JSON.valueToTree(List.of(a.id, b.id)));
        assertThat(reply.body.path("trustedAsEvidence").asBoolean(true)).isFalse();
        assertThat(reply.body.path("limitations").toString()).contains("NOT_CURRENT_FACTS", "NO_SOURCE_REFRESH");
        assertThat(reply.body.path("pages")).hasSize(1);
        var page = reply.body.at("/pages/0");
        assertThat(page.path("pageId").asText()).matches("[a-f0-9]{64}");
        assertThat(page.path("ambiguous").asBoolean(true)).isFalse();
        assertThat(page.path("occurrences")).hasSize(2);
        var first = page.at("/occurrences/0");
        var second = page.at("/occurrences/1");
        assertThat(first.path("claimId").asText()).isEqualTo("claim-" + a.id);
        assertThat(first.path("decisionStatus").asText()).isEqualTo("supported");
        assertThat(first.at("/references/0/disposition").asText()).isEqualTo("adopted");
        assertThat(first.at("/references/1/disposition").asText()).isEqualTo("dismissed");
        assertThat(first.at("/references/0/url").asText()).isEqualTo("https://example.org/source");
        assertThat(second.path("runId").asText()).isEqualTo(b.id);
        assertThat(second.path("decisionStatus").asText()).isEqualTo("insufficient");
        assertThat(second.at("/references/0/disposition").asText()).isEqualTo("unresolved");
        assertThat(second.at("/references/0/relation").asText()).isEqualTo("refutes");
        assertThat(second.at("/references/0/evidenceId").asText()).isEqualTo("second-evidence-0");
        assertThat(second.at("/references/0/url").isNull()).isTrue();
        assertThat(second.at("/references/0/quote/sha256").asText()).isEqualTo(sha("Source 0 states the API limit."));
        assertThat(second.at("/references/0/snapshotSha256").asText()).matches("[a-f0-9]{64}");
        assertThat(reply.body.path("sources")).hasSize(2);
        var source = reply.body.at("/sources/0");
        assertThat(source.path("kind").asText()).isEqualTo("web");
        assertThat(source.path("url").isNull()).isTrue();
        assertThat(source.path("sourceKey")).isEqualTo(first.at("/references/0/sourceKey")).isEqualTo(second.at("/references/0/sourceKey"));
        assertThat(source.path("pageIds")).hasSize(1);
        assertThat(source.at("/pageIds/0")).isEqualTo(page.path("pageId"));
        assertThat(reply.raw).doesNotContain("SECRET", "PRIVATE_", "source-0", "locator", "claim_token", "prompt", "tenant-view", a.owner);
        assertThat(http("GET", wiki(a, b), token(a), null).raw).isEqualTo(reply.raw);
        assertThat(databaseState(a)).isEqualTo(beforeA);
        assertThat(databaseState(b)).isEqualTo(beforeB);
        verifyNoInteractions(ragflow, vectorStore);
    }

    @Test void wikiAcceptsEightRunsInSelectionOrderWithoutChoosingALatestVerdict() throws Exception {
        var first = run();
        var ids = new ArrayList<String>();
        for (int i = 0; i < 8; i++) {
            var current = i == 0 ? first : run(first.tenant, first.owner, first.session, true);
            seal(fixture(current, List.of(i % 2 == 0 ? "supports" : "refutes"), null, "", false, "round-" + i + "-"),
                    "SUCCEEDED");
            ids.add(current.id);
        }
        Collections.reverse(ids);
        var path = "/api/research/projects/" + first.project + "/wiki?runId=" + String.join("&runId=", ids);
        var reply = http("GET", path, token(first), null);
        assertThat(reply.status).withFailMessage(reply.raw).isEqualTo(200);
        assertThat(reply.body.path("runIds")).isEqualTo(JSON.valueToTree(ids));
        assertThat(reply.body.path("sources")).hasSize(1);
        assertThat(reply.body.path("pages")).hasSize(1);
        var page = reply.body.at("/pages/0");
        assertThat(page.has("decisionStatus")).isFalse();
        assertThat(page.path("occurrences")).hasSize(8);
        for (int i = 0; i < 8; i++) {
            var occurrence = page.path("occurrences").get(i);
            assertThat(occurrence.path("runId").asText()).isEqualTo(ids.get(i));
            assertThat(occurrence.path("decisionStatus").asText()).isEqualTo(i % 2 == 0 ? "refuted" : "supported");
        }
    }

    @Test void wikiRequiresRepeatedDistinctRunIdsAndNeverTrustsClientScope() throws Exception {
        var a = run();
        var b = run(a.tenant, a.owner, a.session, true);
        var otherProject = run(a.tenant, a.owner, null, true);
        var foreign = run();
        String endpoint = "/api/research/projects/" + a.project + "/wiki";
        assertThat(http("GET", wiki(a, b), null, null).status).isEqualTo(401);
        assertThat(http("GET", wiki(a, b), "Bearer " + services.issueServiceToken("fixture", 60).token(), null).status).isEqualTo(401);
        for (var selection : List.of("", "?runId=a", "?runId=a&runId=", "?runId=a,b", "?runId=a&runId=a",
                "?runId=a&runId=b&runId=c&runId=d&runId=e&runId=f&runId=g&runId=h&runId=i")) {
            var reply = http("GET", endpoint + selection, token(a), null);
            assertThat(reply.status).withFailMessage(reply.raw).isEqualTo(400);
            assertThat(reply.body).isEqualTo(object("errorCode", "WIKI_RUN_SELECTION_INVALID"));
        }
        // An incomplete first run cannot reveal its state when another selection is not owned.
        for (var path : List.of(wiki(a, otherProject), wiki(a, foreign), wiki(a, b).replace(a.project, otherProject.project),
                wiki(a, b).replace(b.id, "missing"), wiki(a, b) + "&runId=" + foreign.id + "&ownerId=" + foreign.owner)) {
            var reply = http("GET", path, token(a), null);
            assertThat(reply.status).withFailMessage(reply.raw).isEqualTo(404);
            assertThat(reply.body).isEqualTo(object("errorCode", "WIKI_NOT_FOUND"));
            assertThat(reply.cache).contains("no-store");
        }
        for (var auth : List.of(token("other-tenant", a.owner), token(a.tenant, "other-owner"))) {
            var reply = http("GET", wiki(a, b) + "&tenantId=" + a.tenant + "&ownerId=" + a.owner, auth, null);
            assertThat(reply.status).isEqualTo(404);
            assertThat(reply.body).isEqualTo(object("errorCode", "WIKI_NOT_FOUND"));
        }
    }

    @Test void wikiRejectsUnsealedOrTamperedSelectionsWithoutAnyPartialReport() throws Exception {
        var a = run();
        var b = run(a.tenant, a.owner, a.session, true);
        seal(fixture(a, List.of("supports")), "SUCCEEDED");
        fixture(b, List.of("refutes"), null, "", false, "other-evidence-");
        var unpublished = http("GET", wiki(a, b), token(a), null);
        assertThat(unpublished.status).isEqualTo(409);
        assertThat(unpublished.body).isEqualTo(object("errorCode", "WIKI_EVIDENCE_UNAVAILABLE"));
        db.update("UPDATE agent_workflow_run SET status='SUCCEEDED',final_response=?::jsonb WHERE run_id=?",
                canonical(object("answer", "SECRET_UNSEALED", "claims", List.of())), b.id);
        var invalid = http("GET", wiki(a, b), token(a), null);
        assertThat(invalid.status).isEqualTo(409);
        assertThat(invalid.body).isEqualTo(object("errorCode", "EVIDENCE_VIEW_INTEGRITY_INVALID"));
        assertThat(invalid.cache).contains("no-store");
        verifyNoInteractions(ragflow, vectorStore);
    }

    Map<String, Object> databaseState(Run r) {
        return db.queryForMap("""
            SELECT status,version,updated_at,final_response::text,
                (SELECT count(*) FROM agent_evidence_record WHERE run_id=?) AS records,
                (SELECT count(*) FROM agent_evidence_check WHERE run_id=?) AS checks,
                (SELECT count(*) FROM agent_research_operation WHERE run_id=?) AS operations,
                (SELECT count(*) FROM agent_workflow_event WHERE run_id=?) AS events
            FROM agent_workflow_run WHERE run_id=?
            """, r.id, r.id, r.id, r.id, r.id);
    }
}
