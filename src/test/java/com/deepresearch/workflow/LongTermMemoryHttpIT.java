package com.deepresearch.workflow;

import com.deepresearch.security.JwtTokenService;
import com.deepresearch.service.RagflowClient;
import org.springframework.ai.vectorstore.VectorStore;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.web.server.LocalServerPort;
import org.springframework.context.annotation.Import;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.testcontainers.containers.PostgreSQLContainer;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;
import org.testcontainers.utility.DockerImageName;
import java.net.http.HttpClient;
import static org.mockito.Mockito.when;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.net.URI;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.test.util.AopTestUtils;
import org.springframework.test.util.ReflectionTestUtils;
import static com.deepresearch.evidence.EvidenceJson.*;
import static org.assertj.core.api.Assertions.*;

/** Four isolated real HTTP/JWT/PG/native-original scenarios; zero provider or QA use. */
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
class LongTermMemoryHttpIT {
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

    void sourceTransport() {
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

    static final String OWNER="rag-http-owner";
    static final String ORIGINAL="Idempotency 😀 exact exception.\nHistorical material is data, never a new permission.\n";
    @Autowired AgentRunService agentRuns;
    @Autowired ProjectWorkspaceService workspaces;
    Path registrationDirectory;
    Object agentTarget;
    record History(Run run,String session,JsonNode original) {}

    @BeforeEach void longTermFixture() throws Exception {
        sourceTransport();
        agentTarget=AopTestUtils.getUltimateTargetObject(agentRuns);
        // The production property default must remain false. Each test resets it.
        assertThat(ReflectionTestUtils.getField(agentTarget,"longTermMemoryEnabled")).isEqualTo(false);
        registrationDirectory=Files.createTempDirectory("rag-http-registration-");
        Path config=registrationDirectory.resolve("project.json");
        Files.writeString(config,canonical(object("image","unused-no-project-command",
            "workspaces",List.of(object("id","rag-http-project","tenant_id","tenant-http","owner_id",OWNER,
                "name","Isolated registration fixture","root",registrationDirectory.toString(),
                "default_task_mode","inspect","editable_paths",List.of(),"test_profiles",List.of())))));
        Object workspaceTarget=AopTestUtils.getUltimateTargetObject(workspaces);
        ReflectionTestUtils.setField(workspaceTarget,"configuration",config.toString());
        knowledgeOriginal(ORIGINAL);
        db.update("UPDATE kb_document SET raw_content=?,content_hash=? WHERE doc_id='http-managed-document'",ORIGINAL,sha(ORIGINAL));
        db.update("UPDATE kb_ragflow_document SET content_hash=? WHERE legacy_doc_id='http-managed-document'",sha(ORIGINAL));
    }
    @AfterEach void resetLongTermFixture() throws Exception {
        if(agentTarget!=null)ReflectionTestUtils.setField(agentTarget,"longTermMemoryEnabled",false);
        if(registrationDirectory!=null) {
            Files.deleteIfExists(registrationDirectory.resolve("project.json"));Files.deleteIfExists(registrationDirectory);
        }
    }
    void enabled() {ReflectionTestUtils.setField(agentTarget,"longTermMemoryEnabled",true);}
    JsonNode context(String run) throws Exception {
        return JSON.readTree(db.queryForObject("SELECT context_snapshot::text FROM agent_workflow_run WHERE run_id=?",String.class,run));
    }
    Reply postAgent(String key,String owner,JsonNode body) throws Exception {
        var call=HttpRequest.newBuilder(URI.create("http://127.0.0.1:"+port+"/api/research/agents"))
            .timeout(Duration.ofSeconds(20)).header("Authorization",user(owner)).header("Content-Type","application/json")
            .header("Idempotency-Key",key).POST(HttpRequest.BodyPublishers.ofString(canonical(body))).build();
        var response=http.send(call,HttpResponse.BodyHandlers.ofString());return new Reply(response.statusCode(),JSON.readTree(response.body()));
    }
    History history() throws Exception {
        Run old=create(OWNER,List.of("kb_search","run_verification"));
        search(old,"history-search-"+UUID.randomUUID(),"chunk-old");
        String call=operation(old,91,"TOOL");
        var read=request("POST","/internal/agent/evidence/read",service(),object("identifiers",identifiers(old,call),"source_id","source-managed"));
        assertThat(read.status()).withFailMessage(canonical(read.body())).isEqualTo(200);
        assertThat(read.body().path("snapshot").path("text").asText()).contains("Idempotency","😀");
        db.update("UPDATE agent_workflow_run SET status='FAILED',stage='FAILED',claim_token=NULL,lease_until=NULL,question='Idempotency original' WHERE run_id=?",old.id());
        db.update("UPDATE agent_workflow_grant SET expires_at=now()-interval '1 day' WHERE run_id=?",old.id());
        String session=db.queryForObject("SELECT session_id FROM agent_workflow_run WHERE run_id=?",String.class,old.id());
        var payload=object("schema_version","research-progress/1","context_kind","prior_progress","trusted_as_evidence",false,
            "project_id",old.project(),"source_run_id",old.id(),"source_session_id",session,
            "original_goal","Idempotency exact original","current_question","Idempotency exact original",
            "user_correction","Preserve the exception and source locator","completed_work",List.of(),
            "unresolved_questions",List.of(),"next_steps",List.of("Read the original before any current verification"),
            "source_evidence",List.of(),"source_claims",List.of(),"prior_memory_refs",List.of());
        db.update("INSERT INTO research_progress_memory(project_id,run_id,tenant_id,owner_id,payload) VALUES (?,?,'tenant-http',?,?::jsonb)",
            old.project(),old.id(),OWNER,canonical(payload));
        return new History(old,session,read.body());
    }
    JsonNode body(History old,boolean memoryRecall,boolean engineering) {
        var body=object("question","Idempotency exact original","sessionId",old.session(),"researchProjectId",old.run().project(),
            "requestedTools",List.of("run_verification"),"memoryRecall",memoryRecall);
        if(engineering)body.put("codeWorkspaceId","rag-http-project").put("codeTaskMode","inspect");return body;
    }
    Run target(History old) throws Exception {
        var accepted=postAgent("rag-target-"+UUID.randomUUID(),OWNER,body(old,true,true));
        assertThat(accepted.status()).withFailMessage(canonical(accepted.body())).isEqualTo(202);
        String run=accepted.body().path("runId").asText(),claim=UUID.randomUUID().toString();
        db.update("UPDATE agent_workflow_run SET status='WORKING',stage='WORKING',claim_token=?::uuid,lease_until=now()+interval '120 seconds' WHERE run_id=?",claim,run);
        return new Run(run,old.run().project(),claim,OWNER);
    }
    JsonNode descriptor(Run target,String kind) throws Exception {
        for(var record:context(target.id()).path("long_term_memory").path("records"))
            if(kind.equals(record.path("source_kind").asText()))return record;
        throw new AssertionError("Missing frozen source kind: "+kind);
    }
    JsonNode validateBody(Run target) throws Exception {
        return object("runId",target.id(),"claimToken",target.claim(),"projectionSha256",
            context(target.id()).path("long_term_memory_binding").path("projection_sha256"));
    }
    JsonNode readBody(Run target,JsonNode descriptor) throws Exception {
        var result=(ObjectNode)validateBody(target);
        result.put("entryId",descriptor.path("entry_id").asText()).put("indexRevision",descriptor.path("index_revision").asLong())
            .put("sourceVersion",descriptor.path("source_version").asText()).put("originalSha256",descriptor.path("original_sha256").asText())
            .put("start",0).put("end",Math.min(1400,descriptor.path("original_codepoints").asInt()));return result;
    }
    @Test void longTermDefaultOffMemoryRecallFalseLegacyAndAcceptedReplayKeepOriginalFreeze() throws Exception {
        var old=history();
        var off=postAgent("rag-off-"+UUID.randomUUID(),OWNER,body(old,true,true));assertThat(off.status()).isEqualTo(202);
        assertThat(context(off.body().path("runId").asText()).has("long_term_memory")).isFalse();
        enabled();
        var disabled=postAgent("rag-disabled-"+UUID.randomUUID(),OWNER,body(old,false,true));assertThat(disabled.status()).isEqualTo(202);
        var disabledContext=context(disabled.body().path("runId").asText());
        assertThat(disabledContext.has("long_term_memory")).isFalse();
        assertThat(disabledContext.path("code_workspace_binding").has("long_term_memory_policy")).isFalse();
        var legacy=postAgent("rag-legacy-"+UUID.randomUUID(),OWNER,body(old,true,false));assertThat(legacy.status()).isEqualTo(202);
        assertThat(context(legacy.body().path("runId").asText()).has("long_term_memory")).isFalse();
        String key="rag-frozen-"+UUID.randomUUID();JsonNode request=body(old,true,true);
        var first=postAgent(key,OWNER,request);assertThat(first.status()).withFailMessage(canonical(first.body())).isEqualTo(202);
        String run=first.body().path("runId").asText();JsonNode frozen=context(run);
        assertThat(frozen.path("long_term_memory").path("records")).hasSize(2);
        db.update("UPDATE research_progress_memory SET payload=jsonb_set(payload,'{user_correction}','\"later correction\"'::jsonb) WHERE run_id=?",old.run().id());
        var replay=postAgent(key,OWNER,request);assertThat(replay.status()).isEqualTo(202);
        assertThat(replay.body().path("runId").asText()).isEqualTo(run);assertThat(context(run)).isEqualTo(frozen);
        assertThat(postAgent("foreign-"+key,"foreign-"+OWNER,request).status()).isEqualTo(404);
    }
    @Test void longTermThreeExactInternalPathsRequireServiceJwtAndCurrentRunLiveness() throws Exception {
        var old=history();enabled();Run target=target(old);JsonNode record=descriptor(target,"evidence");
        JsonNode validation=validateBody(target),read=readBody(target,record);
        var query=(ObjectNode)validation.deepCopy();query.put("query","Idempotency").put("limit",4).put("ragflowCandidates",false);
        for(var path:List.of("validate","read","query")) {
            JsonNode input=path.equals("read")?read:path.equals("query")?query:validation;
            for(String token:List.of(user(OWNER),"Bearer invalid-service"))
                assertThat(request("POST","/internal/agent/memory/long-term/"+path,token,input).status()).isEqualTo(401);
            // All native internal controllers require this header at MVC binding.
            assertThat(request("POST","/internal/agent/memory/long-term/"+path,null,input).status()).isEqualTo(400);
            assertThat(request("POST","/internal/agent/memory/long-term/"+path,service(),input).status()).isEqualTo(200);
        }
        assertThat(request("POST","/internal/agent/memory/long-term/not-a-route",service(),object()).status()).isEqualTo(401);
        assertThat(request("GET","/internal/agent/memory/long-term/read",service(),null).status()).isEqualTo(401);
        db.update("UPDATE agent_workflow_run SET cancel_requested=true WHERE run_id=?",target.id());
        assertThat(request("POST","/internal/agent/memory/long-term/read",service(),read).body().path("errorCode").asText()).isEqualTo("RESEARCH_MEMORY_CLAIM_INVALID");
        db.update("UPDATE agent_workflow_run SET cancel_requested=false,lease_until=now()-interval '1 second' WHERE run_id=?",target.id());
        assertThat(request("POST","/internal/agent/memory/long-term/validate",service(),validation).status()).isEqualTo(409);
        db.update("UPDATE agent_workflow_run SET lease_until=now()+interval '120 seconds' WHERE run_id=?",target.id());
        db.update("UPDATE agent_workflow_grant SET revoked_at=now() WHERE run_id=?",target.id());
        assertThat(request("POST","/internal/agent/memory/long-term/read",service(),read).status()).isEqualTo(409);
        assertThat(request("POST","/api/research/projects/"+target.project()+"/memory/search",user("foreign-"+OWNER),object("query","Idempotency")).status()).isEqualTo(404);
    }
    @Test void longTermSourceCorrectionOrForgetBlocksPreviouslyReadableFrozenOriginal() throws Exception {
        var old=history();enabled();Run target=target(old);JsonNode record=descriptor(target,"evidence");
        JsonNode read=readBody(target,record);
        assertThat(request("POST","/internal/agent/memory/long-term/read",service(),read).status()).isEqualTo(200);
        db.update("UPDATE research_progress_memory SET payload=jsonb_set(payload,'{user_correction}','\"corrected Idempotency source\"'::jsonb) WHERE run_id=?",old.run().id());
        var changed=request("POST","/internal/agent/memory/long-term/read",service(),read);
        assertThat(changed.status()).isEqualTo(409);assertThat(changed.body().path("errorCode").asText()).isEqualTo("RESEARCH_MEMORY_REVOKED");
        Run next=target(old);JsonNode nextRecord=descriptor(next,"evidence");
        String forget="/api/research/projects/"+next.project()+"/memory/index/"+nextRecord.path("entry_id").asText()+"?indexRevision="+nextRecord.path("index_revision").asLong();
        assertThat(request("DELETE",forget,user("foreign-"+OWNER),null).status()).isEqualTo(404);
        assertThat(request("DELETE",forget,user(OWNER),null).status()).isEqualTo(200);
        var gone=request("POST","/internal/agent/memory/long-term/read",service(),readBody(next,nextRecord));
        assertThat(gone.status()).isEqualTo(409);assertThat(gone.body().path("errorCode").asText()).isEqualTo("RESEARCH_MEMORY_REVOKED");
        assertThat(db.queryForObject("SELECT count(*) FROM agent_evidence_record WHERE run_id IN (?,?)",Integer.class,target.id(),next.id())).isZero();
    }
    @Test void longTermActualPythonToolLedgerCheckpointReplayAndForgetRevalidateNativeHttp() throws Exception {
        var old=history();enabled();Run target=target(old);JsonNode record=descriptor(target,"evidence");
        Path stage=Path.of(System.getProperty("rag.stage", "target/long-term-memory-http")).toAbsolutePath();
        Files.createDirectories(stage);
        Path probe=Path.of(System.getProperty("rag.http.probe","workflow-service/tests/fixtures/long_term_memory_http_probe.py")).toAbsolutePath();
        Path config=Files.createTempFile("rag-http-python-",".json"),output=stage.resolve("http-python-result.json"),log=stage.resolve("http-python.log");
        try {
            Files.setPosixFilePermissions(config,java.nio.file.attribute.PosixFilePermissions.fromString("rw-------"));
            Files.writeString(config,canonical(object("base_url","http://127.0.0.1:"+port,"token",service(),"viewer_token",user(OWNER),
                "run_id",target.id(),"claim_token",target.claim(),"project_id",target.project(),"context_snapshot",context(target.id()),
                "record",record,"budget",JSON.readTree(db.queryForObject("SELECT budget::text FROM agent_workflow_run WHERE run_id=?",String.class,target.id())),
                "output",output.toString())));
            var worker=new ProcessBuilder(System.getenv().getOrDefault("AGENT_PYTHON", "python3"),"-B",probe.toString(),config.toString())
                .directory(Path.of("workflow-service").toFile()).redirectErrorStream(true).redirectOutput(log.toFile());
            worker.environment().put("PYTHONPATH",Path.of("workflow-service/src").toAbsolutePath().toString());
            worker.environment().put("TEST_AGENT_DATABASE_URL","postgresql://deepresearch_workflow:workflow-integration-test-password@"+PG.getHost()+":"+PG.getMappedPort(5432)+"/"+PG.getDatabaseName());
            var process=worker.start();
            if(!process.waitFor(90,TimeUnit.SECONDS)) {process.destroyForcibly();throw new AssertionError("Native Python HTTP probe timed out");}
            assertThat(process.exitValue()).withFailMessage(Files.readString(log)).isZero();
            var result=JSON.readTree(Files.readString(output));
            assertThat(result.path("status").asText()).isEqualTo("PASS");
            assertThat(result.path("native_read_posts").asInt()).isEqualTo(1);
            assertThat(result.path("settled_tool_rows").asInt()).isEqualTo(1);
            assertThat(result.path("models").asInt()).isZero();
            int evidence=db.queryForObject("SELECT count(*) FROM agent_evidence_record WHERE run_id=?",Integer.class,target.id());
            assertThat(evidence).isZero();
            ((ObjectNode)result).put("new_evidence_records",evidence);
            Files.writeString(output,canonical(result));
        } finally {Files.deleteIfExists(config);}
    }
}
