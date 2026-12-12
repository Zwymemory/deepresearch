package com.deepresearch.workflow;

import com.deepresearch.security.JwtTokenService;
import com.deepresearch.service.RagflowClient;
import com.deepresearch.service.RagflowDocumentRegistry;
import com.deepresearch.evidence.*;
import com.fasterxml.jackson.databind.JsonNode;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.context.TestConfiguration;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Import;
import org.springframework.context.annotation.Primary;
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
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.util.List;
import java.util.UUID;
import static com.deepresearch.evidence.EvidenceJson.*;
import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.when;

/** Real HTTP, JWT filters/services, Flyway and PG. Only retrieval/provider transport is substituted. */
@SpringBootTest(webEnvironment=SpringBootTest.WebEnvironment.RANDOM_PORT,properties={
    "deepresearch.memory.auto-save.scheduler-enabled=false",
    "deepresearch.workflow.enabled=true", "deepresearch.agent.evidence.enabled=true",
    "spring.autoconfigure.exclude=org.springframework.ai.vectorstore.pgvector.autoconfigure.PgVectorStoreAutoConfiguration",
    "spring.ai.openai.api-key=isolated-http-model-key", "spring.ai.zhipuai.api-key=isolated-http-embedding-key",
    "deepresearch.elasticsearch.url=http://127.0.0.1:1", "deepresearch.rerank.enabled=false",
    "server.shutdown=immediate", "spring.lifecycle.timeout-per-shutdown-phase=1s",
    "spring.config.import="
})
@ActiveProfiles("integration-test")
@Testcontainers
@org.springframework.test.annotation.DirtiesContext(
    classMode=org.springframework.test.annotation.DirtiesContext.ClassMode.AFTER_CLASS)
@Import(AgentHttpPostgresIT.ControlledOriginalTransport.class)
class AgentHttpPostgresIT {
    /** Substitute DNS/HTTP bytes only; all native source/check/publication gates remain real. */
    @TestConfiguration
    static class ControlledOriginalTransport {
        @Bean @Primary EvidenceService controlledEvidenceService(AgentEvidenceAuthority authority,
                EvidenceStore store, RagflowClient ragflow, RagflowDocumentRegistry registry) throws Exception {
            var address=java.net.InetAddress.getByName("93.184.215.14");
            var web=new SafeWebReader(host -> {
                if(!host.equals("docs.example.test")) throw new IllegalArgumentException("Unconfigured offline original");
                return List.of(address);
            },(uri,addresses,remaining,maxBytes) -> {
                assertThat(uri.getHost()).isEqualTo("docs.example.test");
                String text;
                if(uri.getPath().matches("/capacity/[2-9]")) {
                    int index=Integer.parseInt(uri.getPath().substring("/capacity/".length()));
                    text="Document version: 2.0\nVersion 2.0 allows "+(index==5?20:100)
                        +" requests per minute.\nCapacity original "+index+".\n";
                } else {
                    assertThat(uri.toString()).isEqualTo("https://docs.example.test/policy");
                    text="Document version: 2.0\nVersion 2.0 allows 100 requests per minute.\nControlled original web policy.\n";
                }
                return new SafeWebReader.Response(200,java.util.Map.of("content-type","text/plain; charset=utf-8"),
                        text.getBytes(java.nio.charset.StandardCharsets.UTF_8),address);
            });
            return new EvidenceService(authority,store,new ManagedSourceReader(web,ragflow,registry,authority));
        }
    }
    @Container static final PostgreSQLContainer<?> PG=new PostgreSQLContainer<>(DockerImageName.parse("pgvector/pgvector:pg16"))
        .withDatabaseName("deepresearch").withUsername("deepresearch").withPassword("deepresearch")
        .withInitScript("init-workflow-role.sql");
    @DynamicPropertySource static void database(DynamicPropertyRegistry properties) {
        properties.add("spring.datasource.url",PG::getJdbcUrl);
        properties.add("spring.datasource.username",PG::getUsername);
        properties.add("spring.datasource.password",PG::getPassword);
    }
    @LocalServerPort int port;
    @Autowired JdbcTemplate db;
    @Autowired JwtTokenService users;
    @Autowired WorkflowTokenService services;
    @Autowired AgentEvidenceAuthority authority;
    @MockitoBean VectorStore vectorStore;
    @MockitoBean RagflowClient ragflow;
    final HttpClient http=HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
    static final String TEXT="Document version: 2.0\nVersion 2.0 allows 100 requests.\n";
    record Run(String id,String project,String claim,String user) {}
    record Reply(int status,JsonNode body) {}

    @BeforeEach void sourceTransport() {
        // This class owns a disposable database. Earlier scenarios may intentionally
        // leave runs queued or with expired leases; do not let a later Python worker
        // claim those runs instead of the scenario under test.
        db.update("TRUNCATE agent_session CASCADE");
        when(ragflow.datasets()).thenReturn(List.of("dataset-http"));
        knowledgeOriginal(TEXT);
        String document="http-managed-document";
        db.update("""
            INSERT INTO kb_document(doc_id,title,source_type,filename,raw_content,content_hash,version,status)
            VALUES (?,'managed','text','managed.md','text','h',1,'DONE') ON CONFLICT (doc_id) DO NOTHING
            """,document);
        db.update("""
            INSERT INTO kb_ragflow_document(legacy_doc_id,dataset_id,document_id,version,content_hash,sync_status)
            VALUES (?,'dataset-http','document-http',1,'h','DONE') ON CONFLICT DO NOTHING
            """,document);
    }
    /** Both RAGFlow endpoints describe the same controlled document revision. */
    void knowledgeOriginal(String original) {
        when(ragflow.chunk("dataset-http","document-http","chunk-old"))
            .thenReturn(object("id","chunk-old","doc_id","document-http","content",original));
        when(ragflow.documentChunkPages(org.mockito.ArgumentMatchers.eq("dataset-http"),
                org.mockito.ArgumentMatchers.eq("document-http"),org.mockito.ArgumentMatchers.anyLong()))
            .thenReturn(List.of(object("doc",object("id","document-http","dataset_id","dataset-http","run","DONE"),
                "total",1,"chunks",List.of(object("id","chunk-old","document_id","document-http",
                    "dataset_id","dataset-http","available",true,"content",original,"positions",List.of())))));
    }
    String service() { return "Bearer "+services.issueServiceToken("workflow-sidecar",60).token(); }
    String user(String name) { return users.issue("tenant-http",name,List.of("USER"),60L).authorizationHeader(); }
    Reply request(String method,String path,String token,JsonNode body) throws Exception {
        var builder=HttpRequest.newBuilder(URI.create("http://127.0.0.1:"+port+path)).timeout(Duration.ofSeconds(20));
        if (token!=null) builder.header("Authorization",token);
        if (body!=null) builder.header("Content-Type","application/json");
        if (path.equals("/api/research/agents")) builder.header("Idempotency-Key","http-"+UUID.randomUUID());
        builder.method(method,body==null?HttpRequest.BodyPublishers.noBody():HttpRequest.BodyPublishers.ofString(canonical(body)));
        var response=http.send(builder.build(),HttpResponse.BodyHandlers.ofString());
        return new Reply(response.statusCode(),response.body().isBlank()?object():JSON.readTree(response.body()));
    }
    Run create(String owner) throws Exception {
        return create(owner,List.of("kb_search"));
    }
    Run create(String owner,List<String> tools) throws Exception { return create(owner,tools,null,null); }
    Run create(String owner,List<String> tools,String project,String session) throws Exception {
        var body=object("question","Investigate API limits","requestedTools",tools);
        if(project!=null) body.put("researchProjectId",project).put("sessionId",session);
        var reply=request("POST","/api/research/agents",user(owner),body);
        assertThat(reply.status()).withFailMessage(reply.body().toString()).isEqualTo(202);
        String run=reply.body().path("runId").asText(),claim=UUID.randomUUID().toString();
        db.update("UPDATE agent_workflow_run SET status='WORKING',stage='WORKING',claim_token=?::uuid,lease_until=now()+interval '120 seconds' WHERE run_id=?",claim,run);
        db.update("""
            INSERT INTO agent_research_task(run_id,task_id,objective,status,acceptance_criteria,plan_version,task_json,claim_token)
            VALUES (?,'task-main','Investigate API limits','running',ARRAY['Scoped source decision'],1,'{}',?::uuid)
            """,run,claim);
        return new Run(run,db.queryForObject("SELECT project_id FROM agent_research_run WHERE run_id=?",String.class,run),claim,owner);
    }
    JsonNode identifiers(Run run,String call) { return object("project_id",run.project(),"run_id",run.id(),"task_id","task-main","call_id",call,"claim_token",run.claim()); }
    String operation(Run run,int step,String purpose) {
        String key="tool-"+sha(run.id()+":"+step).substring(0,32);
        db.update("""
            INSERT INTO agent_research_operation(run_id,operation_key,attempt,kind,purpose,request_hash,status,input_reserved,output_reserved,claim_token)
            VALUES (?,?,1,'TOOL',?,?,'RESERVED',0,0,?::uuid)
            """,run.id(),key,purpose,sha(key),run.claim());
        return key;
    }
    void search(Run run,String parent,String chunk) {
        JsonNode body=object("success",true,"tool","kb_search","evidence",List.of(object("evidenceId","source-managed","uriOrChunkKey","ragflow:dataset-http:document-http:"+chunk,"title","Original source")));
        db.update("""
            INSERT INTO agent_research_operation(run_id,operation_key,attempt,kind,purpose,request_hash,status,input_reserved,output_reserved,claim_token)
            VALUES (?,?,1,'TOOL','TOOL',?,'RESERVED',0,0,?::uuid)
            """,run.id(),parent,sha(parent),run.claim());
        db.update("UPDATE agent_research_operation SET status='SETTLED',safe_result='{}',actual_usage='{}',settled_at=now() WHERE run_id=? AND operation_key=?",run.id(),parent);
        db.update("""
            INSERT INTO agent_workflow_tool_receipt(run_id,call_id,task_id,tool_name,request_fingerprint,status,safe_result,completed_at,claim_token,
                mcp_execution_status,mcp_safe_result,mcp_claim_token,mcp_started_at,mcp_completed_at)
            VALUES (?,?,'task-main','kb_search',?,'COMPLETED','{}',now(),?::uuid,'COMPLETED',?::jsonb,?::uuid,now(),now())
            """,run.id(),parent,sha(parent),run.claim(),canonical(body),run.claim());
    }
    void capacitySearch(Run run) {
        String parent=operation(run,80,"TOOL");
        var originals=JSON.createArrayNode();
        for(int i=2;i<=9;i++) originals.add(object("evidenceId","source-capacity-"+i,
            "uriOrChunkKey","https://docs.example.test/capacity/"+i,"title","Original source policy "+i));
        var result=object("success",true,"tool","web_search","evidence",originals);
        db.update("UPDATE agent_research_operation SET status='SETTLED',safe_result='{}',actual_usage='{}',settled_at=now() WHERE run_id=? AND operation_key=?",run.id(),parent);
        db.update("""
            INSERT INTO agent_workflow_tool_receipt(run_id,call_id,task_id,tool_name,request_fingerprint,status,safe_result,completed_at,claim_token,
                mcp_execution_status,mcp_safe_result,mcp_claim_token,mcp_started_at,mcp_completed_at)
            VALUES (?,?,'task-main','web_search',?,'COMPLETED','{}',now(),?::uuid,'COMPLETED',?::jsonb,?::uuid,now(),now())
            """,run.id(),parent,sha(parent),run.claim(),canonical(result),run.claim());
    }
    void supportedCheck(Run run) throws Exception {
        search(run,"search-older","chunk-old");
        String read=operation(run,1,"TOOL");
        JsonNode payload=object("identifiers",identifiers(run,read),"source_id","source-managed");
        assertThat(request("POST","/internal/agent/evidence/read",user(run.user()),payload).status()).isEqualTo(401);
        assertThat(request("POST","/internal/agent/evidence/read","Bearer invalid-jwt",payload).status()).isEqualTo(401);
        var source=request("POST","/internal/agent/evidence/read",service(),payload);
        assertThat(source.status()).withFailMessage(source.body().toString()).isEqualTo(200);
        String check=operation(run,2,"TOOL");
        JsonNode scope=object("subject","API limits","version",known("2.0"),"valid_at",unknown("Date not established"),"conditions",List.of());
        var prepared=request("POST","/internal/agent/evidence/checks/prepare",service(),object("identifiers",identifiers(run,check),"claims",List.of(object("text","Version 2.0 allows 100 requests.","kind","factual","applicability",scope)),"evidence_ids",List.of(source.body().path("evidence_id").asText()),"dispute_round",0));
        assertThat(prepared.status()).withFailMessage(prepared.body().toString()).isEqualTo(200);
        String claim=prepared.body().path("request").path("claims").get(0).path("claim_id").asText();
        var response=object("claims",List.of(object("claim_id",claim,"relations",List.of(object("evidence_id",source.body().path("evidence_id").asText(),"relation","supports","quote",object("start",0,"end",TEXT.codePointCount(0,TEXT.length()),"text",TEXT,"sha256",sha(TEXT)),"reason","Complete synthetic source paragraph")),"limitations",List.of())),"follow_up_actions",List.of());
        var bound=object("value",response,"request_binding",object("check_id",prepared.body().path("check_id"),"request_sha256",prepared.body().path("request_sha256"),"response_sha256",sha(canonical(response))));
        db.update("""
            INSERT INTO agent_research_operation(run_id,operation_key,attempt,kind,purpose,request_hash,status,input_reserved,output_reserved,claim_token)
            VALUES (?,'model:synthetic-check',1,'MODEL','CHECK',?,'RESERVED',100,100,?::uuid)
            """,run.id(),sha("synthetic-model"),run.claim());
        db.update("UPDATE agent_research_operation SET status='SETTLED',safe_result=?::jsonb,actual_usage='{}',settled_at=now() WHERE run_id=? AND operation_key='model:synthetic-check'",canonical(bound),run.id());
        String standard="Scoped source decision",criterion=AgentCompletionService.criterionId(run.id(),"task-main",0,standard);
        JsonNode expected=AgentCompletionService.normalize(prepared.body().path("request").path("claims").get(0));
        db.update("INSERT INTO agent_research_investigation_progress(run_id,investigation,current_call_id,claim_token) VALUES (?,?,?,?::uuid)",run.id(),prepared.body().path("investigation_id").asText(),check,run.claim());
        db.update("INSERT INTO agent_research_criterion(run_id,task_id,criterion_id,criterion_index,criterion_text,expected_claim,expected_hash,investigation,last_call_id,dependency_snapshot,claim_token) VALUES (?,'task-main',?,0,?,?::jsonb,?,?,?,'{}',?::uuid)",run.id(),criterion,standard,canonical(expected),sha(canonical(expected)),prepared.body().path("investigation_id").asText(),check,run.claim());
        var completed=request("POST","/internal/agent/evidence/checks/complete",service(),object("identifiers",identifiers(run,check),"check_id",prepared.body().path("check_id"),"model_call_id","model:synthetic-check","response",response));
        assertThat(completed.status()).withFailMessage(completed.body().toString()).isEqualTo(200);
        db.update("UPDATE agent_research_operation SET status='SETTLED',safe_result=?::jsonb,actual_usage='{}',settled_at=now() WHERE run_id=? AND operation_key=?",canonical(object("records",completed.body().path("records"),"check_id",prepared.body().path("check_id"),"gaps",List.of())),run.id(),check);
        db.update("UPDATE agent_research_task SET status='done' WHERE run_id=?",run.id());
    }
    Reply publish(Run run,int step) throws Exception {
        return request("POST","/internal/agent/publication",service(),object("identifiers",identifiers(run,operation(run,step,"PUBLICATION"))));
    }
    JsonNode finalizeBody(Run run,JsonNode report,String status) {
        return object("claimToken",run.claim(),"status",status,"answer",report.path("answer"),"citations",report.path("citations"));
    }

    @Test void registeredProcessReceiptCanBeReadOnlyInItsOwnAuthorizedRun() throws Exception {
        Run run=create("registered-process",List.of("run_verification"));
        var execution=new RegisteredVerificationService("target/it-registered-verification","python3");
        var receipt=execution.execute("{\"profile\":\"cache-key-isolation/1\",\"strategy\":\"query_only\"}");
        assertThat(JSON.readTree(receipt.text()).path("failures").asInt()).isEqualTo(5);
        // Actual process, simulated completed MCP envelope: HTTP/JWT/read fences remain real.
        String parent=operation(run,40,"TOOL"),source="verification:"+receipt.id();
        var body=object("success",true,"tool","run_verification","evidence",List.of(object(
            "evidenceId",source,"uriOrChunkKey",source,"title","registered cache fixture","excerpt",receipt.text())));
        db.update("UPDATE agent_research_operation SET status='SETTLED',safe_result='{}',actual_usage='{}',settled_at=now() WHERE run_id=? AND operation_key=?",run.id(),parent);
        db.update("""
            INSERT INTO agent_workflow_tool_receipt(run_id,call_id,task_id,tool_name,request_fingerprint,status,safe_result,completed_at,claim_token,
                mcp_execution_status,mcp_safe_result,mcp_claim_token,mcp_started_at,mcp_completed_at)
            VALUES (?,?,'task-main','run_verification',?,'COMPLETED','{}',now(),?::uuid,'COMPLETED',?::jsonb,?::uuid,now(),now())
            """,run.id(),parent,sha(parent),run.claim(),canonical(body),run.claim());
        // Match the artifact directory through the same authority used by this HTTP service.
        org.springframework.test.util.ReflectionTestUtils.setField(authority,"verifications",execution);
        String read=operation(run,41,"TOOL");
        var result=request("POST","/internal/agent/evidence/read",service(),object("identifiers",identifiers(run,read),"source_id",source));
        assertThat(result.status()).withFailMessage(result.body().toString()).isEqualTo(200);
        var evidence=result.body();
        assertThat(evidence.path("source").path("kind").asText()).isEqualTo("controlled_test");
        assertThat(evidence.path("snapshot").path("text").asText()).isEqualTo(receipt.text());
        assertThat(evidence.path("source").path("version").path("value").asText()).isEqualTo("cache-key-isolation/1");
        var publicView=request("GET","/api/research/workflows/"+run.id()+"/evidence",user(run.user()),null);
        assertThat(publicView.status()).withFailMessage(publicView.body().toString()).isEqualTo(200);
        assertThat(publicView.body().path("evidence").get(0).path("kind").asText()).isEqualTo("controlled_test");
        assertThat(publicView.body().path("evidence").get(0).path("url").isNull()).isTrue();
        assertThat(publicView.body().toString()).doesNotContain("process.log","profile.py","claim_token");
        assertThat(request("GET","/api/research/workflows/"+run.id()+"/evidence",user("other-view-owner"),null).status()).isEqualTo(404);
        Run other=create("other-registered-process",List.of("run_verification"));
        var denied=request("POST","/internal/agent/evidence/read",service(),object("identifiers",identifiers(other,operation(other,42,"TOOL")),"source_id",source));
        assertThat(denied.status()).isEqualTo(404);
        java.nio.file.Files.writeString(java.nio.file.Path.of("target/it-registered-verification").resolve(receipt.id()).resolve("process.log"),"forged pass");
        var changed=request("POST","/internal/agent/evidence/read",service(),object("identifiers",identifiers(run,operation(run,43,"TOOL")),"source_id",source));
        assertThat(changed.status()).isEqualTo(422);
        assertThat(changed.body().path("errorCode").asText()).isEqualTo("VERIFICATION_ARTIFACT_UNAVAILABLE");
    }

    @Test void nativeWindowRejectsConflictingTargetBeforeEvidenceIsStored() throws Exception {
        Run run=create("conflicting-window-owner");
        assertThat(db.queryForObject("SELECT context_snapshot->>'memory_reliability_policy' FROM agent_workflow_run WHERE run_id=?",String.class,run.id()))
            .isEqualTo("memory-reliability/10");
        search(run,"search-conflicting-window","chunk-old");
        // Deliberately change only one endpoint: production must keep rejecting this race.
        when(ragflow.chunk("dataset-http","document-http","chunk-old"))
            .thenReturn(object("id","chunk-old","doc_id","document-http","content",TEXT+"Changed revision."));
        String read=operation(run,1,"TOOL");
        var rejected=request("POST","/internal/agent/evidence/read",service(),
            object("identifiers",identifiers(run,read),"source_id","source-managed"));
        assertThat(rejected.status()).isEqualTo(422);
        assertThat(rejected.body().path("errorCode").asText()).isEqualTo("SOURCE_KB_CONTEXT_CHANGED");
        assertThat(db.queryForObject("SELECT count(*) FROM agent_evidence_record WHERE run_id=?",Integer.class,run.id())).isZero();
        assertThat(db.queryForObject("SELECT status FROM agent_evidence_read_receipt WHERE run_id=? AND call_id=?",String.class,run.id(),read))
            .isEqualTo("FAILED");
        assertThat(db.queryForObject("SELECT error_code FROM agent_evidence_read_receipt WHERE run_id=? AND call_id=?",String.class,run.id(),read))
            .isEqualTo("SOURCE_KB_CONTEXT_CHANGED");
    }

    @Test void explicitReadParentSurvivesNewerHitsAndCannotEscapeOwnershipOrRevocation() throws Exception {
        Run run=create("explicit-parent-owner"), other=create("explicit-parent-foreign");
        search(run,"parent-original","chunk-old");
        search(run,"parent-later","chunk-new");
        search(other,"parent-foreign","chunk-old");
        String child=operation(run,1,"TOOL");
        var payload=object("identifiers",identifiers(run,child),"source_id","source-managed",
                "parent_receipt_id","parent-original");
        var first=request("POST","/internal/agent/evidence/read",service(),payload);
        assertThat(first.status()).withFailMessage(first.body().toString()).isEqualTo(200);
        assertThat(first.body().path("source").path("locator").path("chunk_id").asText()).isEqualTo("chunk-old");
        assertThat(db.queryForObject("SELECT metadata->>'parent_receipt_id' FROM agent_evidence_read_receipt WHERE run_id=? AND call_id=?",
                String.class,run.id(),child)).isEqualTo("parent-original");
        assertThat(request("POST","/internal/agent/evidence/read",service(),payload).body()).isEqualTo(first.body());
        assertThat(db.queryForObject("SELECT count(*) FROM agent_evidence_read_receipt WHERE run_id=?",Integer.class,run.id())).isEqualTo(1);
        assertThat(db.queryForObject("SELECT status FROM agent_research_operation WHERE run_id=? AND operation_key=?",String.class,run.id(),child))
                .isEqualTo("SETTLED");

        var switched=payload.deepCopy(); switched.put("parent_receipt_id","parent-later");
        var conflict=request("POST","/internal/agent/evidence/read",service(),switched);
        assertThat(conflict.status()).isEqualTo(422);
        assertThat(conflict.body().path("errorCode").asText()).isEqualTo("READ_IDEMPOTENCY_CONFLICT");
        var foreign=object("identifiers",identifiers(run,operation(run,2,"TOOL")),"source_id","source-managed",
                "parent_receipt_id","parent-foreign");
        assertThat(request("POST","/internal/agent/evidence/read",service(),foreign).status()).isEqualTo(404);
        var blank=object("identifiers",identifiers(run,operation(run,3,"TOOL")),"source_id","source-managed",
                "parent_receipt_id","");
        assertThat(request("POST","/internal/agent/evidence/read",service(),blank).status()).isBetween(400,499);
        assertThat(db.queryForObject("SELECT count(*) FROM agent_evidence_read_receipt WHERE run_id=?",Integer.class,run.id())).isEqualTo(1);

        db.update("UPDATE agent_workflow_grant SET revoked_at=clock_timestamp() WHERE run_id=?",run.id());
        assertThat(db.queryForObject("SELECT status FROM agent_workflow_run WHERE run_id=?",String.class,run.id())).isEqualTo("WORKING");
        assertThat(request("POST","/internal/agent/evidence/read",service(),payload).status()).isEqualTo(403);
        assertThat(db.queryForObject("SELECT count(*) FROM agent_evidence_read_receipt WHERE run_id=?",Integer.class,run.id())).isEqualTo(1);
    }

    @Test void partialReportPreservesReliableEvidenceAndBindsExactTerminalStatusOverHttp() throws Exception {
        Run run=create("partial-owner");
        assertThat(request("GET","/api/research/workflows/"+run.id(),user("another-owner"),null).status()).isEqualTo(404);
        supportedCheck(run);
        // A later same source ID hit points elsewhere. Publication must revalidate the old receipt.
        search(run,"search-later","chunk-new");
        db.update("INSERT INTO agent_research_task(run_id,task_id,objective,status,acceptance_criteria,plan_version,task_json,claim_token) SELECT run_id,'task-unfinished','Independent goal','pending',ARRAY['Independent scoped decision'],2,'{}',claim_token FROM agent_research_task WHERE run_id=? AND task_id='task-main'",run.id());
        var publication=publish(run,3);
        assertThat(publication.status()).withFailMessage(publication.body().toString()).isEqualTo(200);
        var report=publication.body();
        assertThat(report.path("report_status").asText()).isEqualTo("partial");
        assertThat(report.path("citations").get(0).asText()).isEqualTo("kb:ragflow:dataset-http:document-http:chunk-old");
        assertThat(report.path("unfinished_goals")).isNotEmpty();
        assertThat(report.path("answer").asText()).contains("Independent scoped decision");
        String path="/internal/research/workflows/"+run.id()+"/finalize";
        assertThat(request("POST",path,service(),finalizeBody(run,report,"SUCCEEDED")).status()).isEqualTo(400);
        var altered=finalizeBody(run,report,"INSUFFICIENT_EVIDENCE");
        ((com.fasterxml.jackson.databind.node.ObjectNode)altered).put("answer",report.path("answer").asText()+" Unchecked assertion");
        assertThat(request("POST",path,service(),altered).status()).isEqualTo(400);
        db.update("UPDATE agent_workflow_run SET status='FINALIZING',stage='FINALIZING' WHERE run_id=?",run.id());
        assertThat(request("POST",path,service(),finalizeBody(run,report,"INSUFFICIENT_EVIDENCE")).status()).isEqualTo(200);
        var view=request("GET","/api/research/workflows/"+run.id(),user(run.user()),null);
        assertThat(view.body().path("status").asText()).isEqualTo("INSUFFICIENT_EVIDENCE");
        assertThat(view.body().path("finalResponse").path("report_status").asText()).isEqualTo("partial");
        assertThat(view.body().path("finalResponse").path("citations")).isEqualTo(report.path("citations"));
    }
    @Test void emptyReportIsDeterministicAndCannotForgeCrossRunProjectOrStaleLease() throws Exception {
        Run run=create("gap-owner"), other=create("other-run-owner");
        String call=operation(run,4,"PUBLICATION");
        var ids=identifiers(run,call);
        var forged=ids.deepCopy();
        ((com.fasterxml.jackson.databind.node.ObjectNode)forged).put("project_id",other.project());
        assertThat(request("POST","/internal/agent/publication",service(),object("identifiers",forged)).status()).isEqualTo(409);
        var report=request("POST","/internal/agent/publication",service(),object("identifiers",ids));
        assertThat(report.status()).withFailMessage(report.body().toString()).isEqualTo(200);
        assertThat(report.body().path("report_status").asText()).isEqualTo("insufficient");
        assertThat(report.body().path("citations").isEmpty()).isTrue();
        assertThat(request("POST","/internal/agent/publication",service(),object("identifiers",ids)).body()).isEqualTo(report.body());
        db.update("UPDATE agent_workflow_run SET lease_until=now()-interval '1 second' WHERE run_id=?",run.id());
        assertThat(publish(run,5).status()).isEqualTo(403);
        assertThat(request("POST","/api/research/workflows/"+other.id()+"/cancel",user(other.user()),object()).status()).isEqualTo(200);
        assertThat(publish(other,6).status()).isEqualTo(403);
    }
    @Test void originalReceiptMustBelongToThisRunAndPublicationReadsRespectUnifiedBudget() throws Exception {
        Run run=create("budget-owner"), other=create("receipt-owner");
        supportedCheck(run);
        search(other,"cross-run-receipt","chunk-old");
        String call=operation(run,7,"PUBLICATION");
        var grant=authority.authorize(service(),"publish_evidence",new com.deepresearch.evidence.EvidenceDtos.Identifiers(run.project(),run.id(),"task-main",call,run.claim()));
        org.assertj.core.api.Assertions.assertThatThrownBy(()->authority.originalCandidate(grant,"source-managed","cross-run-receipt"))
            .isInstanceOf(com.deepresearch.evidence.EvidenceException.class);
        db.update("UPDATE agent_workflow_run SET budget=jsonb_set(budget,'{maxToolCalls}','4') WHERE run_id=?",run.id());
        var denied=request("POST","/internal/agent/publication",service(),object("identifiers",identifiers(run,call)));
        assertThat(denied.status()).withFailMessage(denied.body().toString()).isEqualTo(429);
        assertThat(db.queryForObject("SELECT count(*) FROM agent_research_source_validation WHERE run_id=?",Integer.class,run.id())).isZero();
    }

    JsonNode criterionHttpScenario(String mode) throws Exception {
        return criterionHttpScenario(mode,"criteria-owner-"+mode,null,null);
    }
    JsonNode criterionHttpScenario(String mode,String owner,String project,String session) throws Exception {
        return criterionHttpScenario(mode,owner,project,session,false);
    }
    JsonNode criterionHttpScenario(String mode,String owner,String project,String session,boolean extraPending) throws Exception {
        boolean mixed=mode.equals("obligations-auto-mixed");
        boolean capacity=mode.startsWith("obligations-capacity-");
        int sourceCount=capacity?(mode.contains("five")?5:8):1;
        boolean reference=mode.equals("obligations-reference");
        boolean reliability=mode.equals("obligations-reliability")||mode.equals("obligations-reliability7")||mode.equals("obligations-reliability8")||mode.equals("obligations-reliability9")||mode.equals("obligations-reliability10");
        Run run=create(owner,mixed||capacity?List.of("kb_search","web_search"):List.of("kb_search"),project,session);
        if(capacity) db.update("""
            UPDATE agent_workflow_run SET context_snapshot=context_snapshot ||
              '{"code_workspace_binding":{"evidence_selection_policy":"project-check-sources/2","evidence_capacity_policy":"project-evidence-capacity/1"}}'::jsonb,
              budget=budget || '{"projectEngineering":true,"maxToolCalls":48,"maxDecisionSteps":56}'::jsonb
            WHERE run_id=?
            """,run.id());
        if(reference) db.update("UPDATE agent_workflow_run SET context_snapshot=context_snapshot || '{\"memory_reliability_policy\":\"memory-reliability/5\"}'::jsonb WHERE run_id=?",run.id());
        if(reliability) db.update("UPDATE agent_workflow_run SET context_snapshot=jsonb_set(context_snapshot,'{memory_reliability_policy}',to_jsonb(?::text)) WHERE run_id=?",mode.equals("obligations-reliability10")?"memory-reliability/10":mode.equals("obligations-reliability9")?"memory-reliability/9":mode.equals("obligations-reliability8")?"memory-reliability/8":mode.equals("obligations-reliability7")?"memory-reliability/7":"memory-reliability/6",run.id());
        String objective=mode.equals("refuted")?"Verify API document version":"Verify API document version and per-minute request rate";
        if(mode.startsWith("obligations-")) objective="Using the Original source policy; verify API document version; verify per-minute request rate; quote the policy.";
        if(mixed) objective="Using knowledge and web originals; verify API document version; verify per-minute request rate; quote both originals.";
        if(mode.equals("segments-complete")) objective="Verify API document version; verify per-minute request rate";
        var criteria=mode.equals("refuted")?List.of("Verify the API document version"):List.of("Verify the API document version","Verify the per-minute request rate");
        db.update("UPDATE agent_workflow_run SET question=? WHERE run_id=?",objective,run.id());
        db.update("UPDATE agent_research_task SET objective=?,acceptance_criteria=CAST(? AS text[]) WHERE run_id=? AND task_id='task-main'",objective,"{\""+String.join("\",\"",criteria)+"\"}",run.id());
        if(extraPending) db.update("""
            INSERT INTO agent_research_task(run_id,task_id,objective,status,acceptance_criteria,plan_version,task_json,claim_token)
            SELECT run_id,'task-auth','Verify authentication header','pending',ARRAY['Read authentication original'],1,'{}',claim_token
            FROM agent_research_task WHERE run_id=? AND task_id='task-main'
            """,run.id());
        String original=mode.startsWith("obligations-")||mode.equals("complete")||mode.equals("segments-complete")?"Document version: 2.0\nVersion 2.0 allows 100 requests per minute.\n":"Document version: 2.0\nThis source specifies version 2.0 only; the per-minute request rate is not stated.\n";
        knowledgeOriginal(original);
        search(run,"search-criteria-"+mode,"chunk-old");
        if(capacity) capacitySearch(run);
        db.update("UPDATE agent_workflow_run SET status='PLANNING',stage='PLANNING' WHERE run_id=?",run.id());
        var config=java.nio.file.Files.createTempFile("completion-http-",".json");
        var output=java.nio.file.Path.of("target/criterion-http-"+mode+".json").toAbsolutePath();
        var log=java.nio.file.Path.of("target/criterion-http-"+mode+".log").toAbsolutePath();
        java.nio.file.Files.writeString(config,canonical(object("mode",mode,"run",run.id(),"claim",run.claim(),"url","http://127.0.0.1:"+port,
            "token",service(),"viewer_token",user(run.user()),"objective",objective,"criteria",criteria,"output",output.toString(),"source_count",sourceCount,
            "budget",JSON.readTree(db.queryForObject("SELECT budget::text FROM agent_workflow_run WHERE run_id=?",String.class,run.id())),
            "grant",db.queryForObject("SELECT grant_id FROM agent_workflow_run WHERE run_id=?",String.class,run.id()))));
        if(mode.startsWith("obligations-auto")) db.update("DELETE FROM agent_research_task WHERE run_id=?",run.id());
        try {
            var builder=new ProcessBuilder(System.getenv().getOrDefault("AGENT_PYTHON","python3"),"-B",mode.startsWith("obligations-")?"tests/fixtures/obligation_http_probe.py":"tests/fixtures/completion_http_probe.py")
                .directory(java.nio.file.Path.of("workflow-service").toFile()).redirectErrorStream(true).redirectOutput(log.toFile());
            builder.environment().put("PYTHONPATH",java.nio.file.Path.of("workflow-service/src").toAbsolutePath().toString());
            builder.environment().put("PYTHONDONTWRITEBYTECODE","1");builder.environment().put("COMPLETION_TEST_CONFIG",config.toString());
            builder.environment().put("TEST_AGENT_DATABASE_URL","postgresql://deepresearch_workflow:workflow-integration-test-password@"+PG.getHost()+":"+PG.getMappedPort(5432)+"/"+PG.getDatabaseName());
            if(mode.startsWith("obligations-auto")) builder.environment().put("TEST_NATIVE_FIXTURE_DATABASE_URL","postgresql://"+PG.getUsername()+":"+PG.getPassword()+"@"+PG.getHost()+":"+PG.getMappedPort(5432)+"/"+PG.getDatabaseName());
            var process=builder.start();assertThat(process.waitFor(50,java.util.concurrent.TimeUnit.SECONDS)).isTrue();
            assertThat(process.exitValue()).withFailMessage(java.nio.file.Files.readString(log)).isZero();
            var result=JSON.readTree(java.nio.file.Files.readString(output));var report=result.path("report");
            boolean legacy=mode.equals("legacy");
            assertThat(db.queryForObject("SELECT count(*) FROM agent_research_requirements WHERE run_id=?",Integer.class,run.id())).isEqualTo(legacy?0:1);
            assertThat(db.queryForObject("SELECT count(*) FROM agent_research_requirement_binding WHERE run_id=?",Integer.class,run.id())).isEqualTo(legacy?0:criteria.size());
            assertThat(db.queryForObject("SELECT count(*) FROM agent_research_operation WHERE run_id=? AND kind='MODEL' AND purpose='DECISION' AND status='SETTLED'",Integer.class,run.id())).isEqualTo(legacy?0:mixed?5:reference?2:reliability?3:mode.equals("obligations-auto-recovery")?6:mode.equals("obligations-auto")?3:1);
            assertThat(db.queryForObject("SELECT count(*) FROM agent_research_operation WHERE run_id=? AND kind='MODEL'",Integer.class,run.id())).isEqualTo(legacy?1:capacity?3:mixed?6:reference?4:reliability?5:mode.equals("obligations-auto-recovery")?8:mode.equals("obligations-auto")?4:2);
            if(reliability) {
                assertThat(db.queryForObject("SELECT count(*) FROM agent_research_operation WHERE run_id=? AND purpose='DECISION' AND status='UNKNOWN'",Integer.class,run.id())).isEqualTo(1);
                assertThat(db.queryForObject("SELECT count(*) FROM agent_evidence_check WHERE run_id=? AND status='COMPLETED'",Integer.class,run.id())).isEqualTo(1);
                assertThat(db.queryForObject("SELECT count(*) FROM agent_research_publication WHERE run_id=?",Integer.class,run.id())).isEqualTo(1);
                assertThat(db.queryForList("SELECT expected_claim->>'text' FROM agent_research_criterion WHERE run_id=? ORDER BY criterion_index",String.class,run.id()))
                    .containsExactly("Document version is 2.0.","Version 2.0 allows 100 requests per minute.");
            }
            if(mode.equals("obligations-reliability10")) {
                var source=JSON.readTree(db.queryForObject("SELECT payload::text FROM agent_evidence_record WHERE run_id=? AND record_type='Evidence'",String.class,run.id()));
                assertThat(source.path("snapshot").path("text").asText()).isEqualTo(original);
                assertThat(source.path("source").path("locator").path("kind").asText()).isEqualTo("knowledge_document_window");
                assertThat(source.path("source").path("locator").path("complete_available_parsed_document").asBoolean()).isTrue();
                assertThat(source.path("source").path("locator").path("snapshot_sha256").asText()).isEqualTo(sha(original));
            }
            if(reference) {
                assertThat(db.queryForObject("SELECT count(*) FROM agent_evidence_check WHERE run_id=? AND status='COMPLETED'",Integer.class,run.id())).isEqualTo(2);
                assertThat(db.queryForObject("SELECT count(*) FROM agent_research_publication WHERE run_id=?",Integer.class,run.id())).isEqualTo(1);
                var retried=JSON.readTree(db.queryForObject("SELECT safe_result::text FROM agent_research_operation WHERE run_id=? AND purpose='DECISION' ORDER BY created_at DESC LIMIT 1",String.class,run.id()));
                var rawReference=JSON.readTree(retried.path("request_binding").path("planner_declaration").asText());
                assertThat(rawReference.path("claims")).isEmpty();
                assertThat(rawReference.path("investigation_id").asText()).isNotBlank();
                assertThat(retried.path("value").path("claims").size()).isEqualTo(2);
            }
            if(mixed) {
                assertThat(db.queryForObject("SELECT output_reserved FROM agent_research_operation WHERE run_id=? AND purpose='CHECK'",Integer.class,run.id())).isEqualTo(4096);
                assertThat(db.queryForObject("SELECT (actual_usage->>'output_tokens')::int FROM agent_research_operation WHERE run_id=? AND purpose='CHECK'",Integer.class,run.id())).isEqualTo(1536);
                // One publication plus its budgeted native source revalidation.
                assertThat(db.queryForObject("SELECT count(*) FROM agent_research_publication WHERE run_id=?",Integer.class,run.id())).isEqualTo(1);
                assertThat(db.queryForObject("SELECT count(*) FROM agent_evidence_check WHERE run_id=? AND status='COMPLETED'",Integer.class,run.id())).isEqualTo(1);
            }
            String status=mode.startsWith("obligations-auto")||reference||reliability||mode.equals("obligations-complete")||mode.equals("complete")||mode.equals("segments-complete")||mode.equals("refuted")?"SUCCEEDED":"INSUFFICIENT_EVIDENCE";
            if(mode.startsWith("obligations-")) {
                var declared=JSON.readTree(db.queryForObject("SELECT safe_result::text FROM agent_research_operation WHERE run_id=? AND purpose='DECISION' ORDER BY created_at LIMIT 1",String.class,run.id()));
                assertThat(declared.path("request_binding").path("planner_contract").asText()).isEqualTo(AgentObligationContext.PLANNER);
                var checked=JSON.readTree(db.queryForObject("SELECT request::text FROM agent_evidence_check WHERE run_id=? ORDER BY dispute_round DESC LIMIT 1",String.class,run.id()));
                assertThat(checked.path("protocol_version").asText()).isEqualTo(capacity?EvidenceCapacity.PROTOCOL:"evidence-check/3");
                assertThat(checked.path("original_context").path("constraints").size()).isEqualTo(2);
                assertThat(new AgentObligationContext(db).required(run.id())).isTrue();
            }
            if(mode.equals("segments-complete")) {
                var declared=JSON.readTree(db.queryForObject("SELECT safe_result::text FROM agent_research_operation WHERE run_id=? AND purpose='DECISION'",String.class,run.id()));
                assertThat(declared.path("request_binding").path("planner_contract").asText()).isEqualTo(AgentQuestionSegments.PLANNER);
                var wire=JSON.readTree(declared.path("request_binding").path("planner_declaration").asText());
                assertThat(wire.path("planner_contract").asText()).isEqualTo(AgentQuestionSegments.PLANNER);
                String mappingHash=AgentQuestionSegments.mapping(objective).path("mapping_sha256").asText();
                assertThat(declared.path("request_binding").path("question_mapping_sha256").asText()).isEqualTo(mappingHash);
                var stored=JSON.readTree(db.queryForObject("SELECT manifest::text FROM agent_research_requirements WHERE run_id=?",String.class,run.id()));
                assertThat(AgentRequirementCompletionService.validManifest(stored,run.id(),objective,AgentQuestionSegments.declarations(objective,declared))).isTrue();
            }
            assertThat(report.path("terminal_status").asText()).isEqualTo(status);
            if(status.equals("SUCCEEDED")) assertThat(report.path("unfinished_goals")).isEmpty();
            else {assertThat(report.path("unfinished_goals")).isNotEmpty();assertThat(report.path("answer").asText()).contains("Verify the per-minute request rate");}
            String path="/internal/research/workflows/"+run.id()+"/finalize";
            assertThat(request("POST",path,service(),finalizeBody(run,report,status.equals("SUCCEEDED")?"INSUFFICIENT_EVIDENCE":"SUCCEEDED")).status()).isEqualTo(400);
            var altered=finalizeBody(run,report,status);((com.fasterxml.jackson.databind.node.ObjectNode)altered).put("answer",report.path("answer").asText()+" unchecked addition");
            assertThat(request("POST",path,service(),altered).status()).isEqualTo(400);
            db.update("UPDATE agent_workflow_run SET status='FINALIZING',stage='FINALIZING' WHERE run_id=?",run.id());
            assertThat(request("POST",path,service(),finalizeBody(run,report,status)).status()).isEqualTo(200);
            assertThat(request("POST",path,service(),finalizeBody(run,report,status)).status()).isEqualTo(200);
            assertThat(request("GET","/api/research/workflows/"+run.id(),user(run.user()),null).body().path("status").asText()).isEqualTo(status);
            var view=request("GET","/api/research/workflows/"+run.id()+"/evidence",user(run.user()),null);
            assertThat(view.status()).withFailMessage(view.body().toString()).isEqualTo(200);
            assertThat(view.body().path("claims")).isNotEmpty();
            if(capacity) assertCapacityEvidenceView(run,sourceCount,mode.endsWith("uncovered"),view.body());
            return report;
        } finally {java.nio.file.Files.deleteIfExists(config);}
    }
    void assertCapacityEvidenceView(Run run,int count,boolean uncovered,JsonNode view) throws Exception {
        var checks=db.queryForList("""
            SELECT check_id,request::text AS request,result::text AS result,request_sha256,response_sha256
            FROM agent_evidence_check WHERE run_id=? ORDER BY dispute_round
            """,run.id());
        assertThat(checks).hasSize(2);
        String fifth=db.queryForObject("SELECT record_id FROM agent_evidence_record WHERE run_id=? AND record_type='Evidence' AND payload->'source'->>'source_id'='source-capacity-5'",String.class,run.id());
        var obligations=new AgentObligationContext(db);
        for(int round=0;round<checks.size();round++) {
            var row=checks.get(round);var checked=JSON.readTree((String)row.get("request"));var result=JSON.readTree((String)row.get("result"));
            assertThat(checked.path("protocol_version").asText()).isEqualTo(EvidenceCapacity.PROTOCOL);
            assertThat(checked.path("evidence")).hasSize(count);
            assertThat(checked.path("prior_relations")).hasSize(round==0?0:uncovered?count:2*count);
            assertThat(result.path("verification").path("protocol_version").asText()).isEqualTo(EvidenceCapacity.PROTOCOL);
            assertThat(obligations.attested(run.id(),"task-main",checked,result,(String)row.get("request_sha256"),(String)row.get("response_sha256"))).isTrue();
            for(var record:result.path("records")) if("Claim".equals(record.path("record_type").asText())) {
                assertThat(record.path("evidence_links")).hasSize(count);
                if(record.path("text").asText().contains("per minute")) {
                    assertThat(record.path("decision_status").asText()).isEqualTo(uncovered?"insufficient":"contested");
                    assertThat(java.util.stream.StreamSupport.stream(record.path("evidence_links").spliterator(),false)
                        .filter(link->fifth.equals(link.path("evidence_id").asText())).findFirst().orElseThrow().path("relation").asText()).isEqualTo("refutes");
                    if(round==1 && !uncovered) {
                        var proposal=AgentObligationContext.find(result.path("verification").path("response").path("claims"),"claim_id",record.path("claim_id").asText());
                        var relabeled=AgentObligationContext.find(proposal.path("relations"),"evidence_id",fifth);
                        assertThat(relabeled.path("relation").asText()).isEqualTo("supports");
                        assertThat(relabeled.path("source_alignment").asText()).isEqualTo("wrong_source");
                    }
                }
            }
        }
        assertThat(view.path("limits").path("completeProjection").asBoolean()).isTrue();
        assertThat(view.path("publicationState").asText()).isEqualTo("FINALIZED_REPORT");
        assertThat(view.path("evidence")).hasSize(count==8?9:count);
        assertThat(view.path("checks")).hasSize(2);
        assertThat(view.path("claims")).hasSize(4);
        for(var claim:view.path("claims")) {
            assertThat(claim.path("evidenceLinks")).hasSize(count);
            for(var link:claim.path("evidenceLinks")) assertThat(link.path("quote").path("text").asText()).isNotBlank();
        }
        assertThat(view.path("disagreements")).hasSize(uncovered?0:2);
        if(!uncovered) for(var disagreement:view.path("disagreements"))
            assertThat(disagreement.path("refutingEvidenceIds")).contains(JSON.valueToTree(fifth));
        assertThat(view.path("blockedAttempts")).hasSize(count==8?2:0);
        for(var blocked:view.path("blockedAttempts")) {
            assertThat(blocked.path("errorCode").asText()).isEqualTo("EVIDENCE_CAPACITY_EXCEEDED");
            assertThat(blocked.path("resolvedByLaterCheck").asBoolean()).isFalse();
        }
        assertThat(view.toString()).doesNotContain("claim_token","request_binding","raw_response","workflow-sidecar");
        assertThat(request("GET","/api/research/workflows/"+run.id()+"/evidence",user("capacity-other-owner"),null).status()).isEqualTo(404);
        // Protocol downgrades fail attestation; SQL also prevents rewriting a
        // completed receipt. Removing the frozen native flag invalidates the view.
        var row=checks.get(1);String check=(String)row.get("check_id");
        var checked=JSON.readTree((String)row.get("request"));var result=JSON.readTree((String)row.get("result"));
        var mismatched=result.deepCopy();((com.fasterxml.jackson.databind.node.ObjectNode)mismatched.path("verification")).put("protocol_version","evidence-check/3");
        assertThat(obligations.attested(run.id(),"task-main",checked,mismatched,(String)row.get("request_sha256"),(String)row.get("response_sha256"))).isFalse();
        org.assertj.core.api.Assertions.assertThatThrownBy(()->
            db.update("UPDATE agent_evidence_check SET result=?::jsonb WHERE check_id=?",canonical(mismatched),check))
            .hasMessageContaining("completed evidence receipts and checks are immutable");
        db.update("UPDATE agent_workflow_run SET context_snapshot=context_snapshot #- '{code_workspace_binding,evidence_capacity_policy}' WHERE run_id=?",run.id());
        try {
            assertThat(obligations.attested(run.id(),"task-main",checked,result,(String)row.get("request_sha256"),(String)row.get("response_sha256"))).isFalse();
            assertThat(request("GET","/api/research/workflows/"+run.id()+"/evidence",user(run.user()),null).status()).isEqualTo(409);
        } finally {
            db.update("UPDATE agent_workflow_run SET context_snapshot=jsonb_set(context_snapshot,'{code_workspace_binding,evidence_capacity_policy}',to_jsonb(?::text)) WHERE run_id=?",EvidenceCapacity.POLICY,run.id());
        }
        assertThat(request("GET","/api/research/workflows/"+run.id()+"/evidence",user(run.user()),null).status()).isEqualTo(200);
    }
    @Test void freshDefaultGraphSearchReadCheckAndPublicationUseNewNativeContract() throws Exception {criterionHttpScenario("obligations-auto");}
    @Test void fiveOriginalsKeepFifthCounterevidenceThroughNativeHttpSqlAndPublicView() throws Exception {criterionHttpScenario("obligations-capacity-five");}
    @Test void eightOriginalsRetainContradictionAndNinthCapacityBlockInFinalPublicView() throws Exception {criterionHttpScenario("obligations-capacity-eight");}
    @Test void eightOriginalsCannotCompleteAnUncoveredOriginalObligation() throws Exception {criterionHttpScenario("obligations-capacity-eight-uncovered");}
    @Test void longRunStatusShowsLatestChronologicalWindowWithoutChangingFullEventHistoryOrOwnership() throws Exception {
        Run run=create("trace-owner"),other=create("another-trace-owner");
        for(int i=1;i<=75;i++) db.update("""
            INSERT INTO agent_workflow_event(run_id,event_key,role,type,safe_payload)
            VALUES (?,?,'AGENT','TRACE_PROGRESS',jsonb_build_object('step',?::int))
            """,run.id(),"trace-window-"+i,i);
        db.update("INSERT INTO agent_workflow_event(run_id,event_key,role,type,safe_payload) VALUES (?,'foreign-last','AGENT','FOREIGN_PROGRESS','{}')",other.id());
        var response=request("GET","/api/research/workflows/"+run.id(),user(run.user()),null);
        assertThat(response.status()).isEqualTo(200);
        var trace=response.body().path("trace");assertThat(trace.size()).isEqualTo(50);
        assertThat(trace.get(0).path("payload").path("step").asInt()).isEqualTo(26);
        assertThat(trace.get(49).path("payload").path("step").asInt()).isEqualTo(75);
        long previous=0;
        for(var event:trace) {
            assertThat(event.path("eventId").asLong()).isGreaterThan(previous);
            previous=event.path("eventId").asLong();
            assertThat(event.path("type").asText()).isEqualTo("TRACE_PROGRESS");
        }
        assertThat(request("GET","/api/research/workflows/"+run.id(),user(other.user()),null).status()).isEqualTo(404);
        // SSE/cursor replay retains the full log; the status window deletes nothing.
        var all=db.queryForList("SELECT event_id FROM agent_workflow_event WHERE run_id=? ORDER BY event_id",Long.class,run.id());
        assertThat(all.size()).isGreaterThan(75);
        assertThat(all.get(0)).isLessThan(trace.get(0).path("eventId").asLong());
    }
    @Test void freshMixedOriginalsAndLargerCheckCompleteThroughNativeAttestation() throws Exception {criterionHttpScenario("obligations-auto-mixed");}
    @Test void freshDefaultGraphChangesSearchAfterWrongNamedSourceAndRecovers() throws Exception {criterionHttpScenario("obligations-auto-recovery");}
    @Test void obligationReferencesAndNativeAlignmentCanCompleteThroughHttpSql() throws Exception {criterionHttpScenario("obligations-complete");}
    @Test void exactInvestigationReferenceCanRetryThroughActualPythonHttpSqlAndSeal() throws Exception {criterionHttpScenario("obligations-reference");}
    @Test void boundedDecisionRepairAndUnfrozenDraftCurationCanPublishThroughActualHttpSql() throws Exception {criterionHttpScenario("obligations-reliability");}
    @Test void logicalEntailmentPolicyRetainsNativeCurationReplayAndPublicationGuards() throws Exception {criterionHttpScenario("obligations-reliability7");}
    @Test void focusedQuestionPolicyRetainsNativeCurationReplayAndPublicationGuards() throws Exception {criterionHttpScenario("obligations-reliability8");}
    @Test void sourceFirstPolicyRetainsNativeCurationReplayAndPublicationGuards() throws Exception {criterionHttpScenario("obligations-reliability9");}
    @Test void claimsOnlyPolicyRetainsNativeCurationReplayAndPublicationGuards() throws Exception {criterionHttpScenario("obligations-reliability10");}
    @Test void truthfulIrrelevantClaimsDoNotCompleteOriginalObligations() throws Exception {criterionHttpScenario("obligations-irrelevant");}
    @Test void absenceOfMentionDoesNotCompleteOriginalObligations() throws Exception {criterionHttpScenario("obligations-absence");}
    @Test void wrongNamedSourceDoesNotCompleteOriginalObligations() throws Exception {criterionHttpScenario("obligations-source");}
    @Test void classificationFailureBlocksEvenTruthfulSelectedSubset() throws Exception {criterionHttpScenario("obligations-partition");}
    @Test void uncoveredStoredRateCriterionStaysPartialThroughActualPythonJwtAndSql() throws Exception {criterionHttpScenario("partial");}
    @Test void allBoundCriteriaCanCompleteThroughActualPythonJwtAndSql() throws Exception {criterionHttpScenario("complete");}
    @Test void segmentPlannerCanPublishBothCriteriaThroughOfflineAdapterActualPythonJwtAndSql() throws Exception {criterionHttpScenario("segments-complete");}
    @Test void legacyUnboundChecksDoNotCompleteNativeStandardsThroughActualHttp() throws Exception {criterionHttpScenario("legacy");}
    @Test void validRefutationCanSatisfyVerificationCriterionThroughActualHttp() throws Exception {
        var report=criterionHttpScenario("refuted");assertThat(report.path("claims").get(0).path("claim").path("decision_status").asText()).isEqualTo("refuted");
    }
}
