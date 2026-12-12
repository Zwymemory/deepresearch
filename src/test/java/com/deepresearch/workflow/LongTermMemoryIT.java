package com.deepresearch.workflow;

import com.deepresearch.security.AuthPrincipal;
import com.deepresearch.service.UserContextService;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.nio.file.Path;
import java.util.List;
import java.util.UUID;
import org.flywaydb.core.Flyway;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.testcontainers.containers.PostgreSQLContainer;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;
import org.testcontainers.utility.DockerImageName;
import static com.deepresearch.evidence.EvidenceJson.*;
import static com.deepresearch.workflow.LongTermMemoryDtos.*;
import static com.deepresearch.workflow.ResearchProgressSelectionDtos.*;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.Mockito.*;

/** Actual PostgreSQL + all Flyway + source queries, no provider or remote transport. */
@Testcontainers
class LongTermMemoryIT {
    @Container static final PostgreSQLContainer<?> POSTGRES=new PostgreSQLContainer<>(DockerImageName.parse("pgvector/pgvector:pg16"))
        .withDatabaseName("long_term_memory").withUsername("fixture").withPassword("fixture");
    static JdbcTemplate db;
    final AuthPrincipal owner=new AuthPrincipal("tenant","owner",List.of());
    LongTermMemoryRepository repository;
    LongTermMemoryService service;
    UserContextService users;
    record Run(String id,String project,UUID claim) {}
    @BeforeAll static void database() {
        var data=new DriverManagerDataSource(POSTGRES.getJdbcUrl(),POSTGRES.getUsername(),POSTGRES.getPassword());
        var config=Flyway.configure().dataSource(data);
        String stage=System.getProperty("rag.stage");
        if(stage==null)config.locations("classpath:db/migration");
        else if(java.nio.file.Files.exists(Path.of("src/main/resources/db/migration/V34__long_term_memory_index.sql")))
            config.locations("filesystem:"+Path.of("src/main/resources/db/migration").toAbsolutePath());
        else config.locations("filesystem:"+Path.of("src/main/resources/db/migration").toAbsolutePath(),
            "filesystem:"+Path.of(stage,"src/main/resources/db/migration").toAbsolutePath());
        config.load().migrate();db=new JdbcTemplate(data);
    }
    @BeforeEach void setup() {
        db.execute("TRUNCATE research_project,agent_session,kb_document CASCADE");
        repository=new LongTermMemoryRepository(db,new ResearchProgressRepository(db));
        users=mock(UserContextService.class);when(users.currentPrincipalRequired()).thenReturn(owner);
        service=new LongTermMemoryService(repository,users,db);
    }
    Run run(AuthPrincipal p,String project,boolean historical) {
        return new org.springframework.transaction.support.TransactionTemplate(
            new org.springframework.jdbc.datasource.DataSourceTransactionManager(db.getDataSource()))
            .execute(status->createRun(p,project,historical));
    }
    private Run createRun(AuthPrincipal p,String project,boolean historical) {
        String session=UUID.randomUUID().toString(),run="wf-"+UUID.randomUUID(),grant="grant-"+UUID.randomUUID();UUID claim=UUID.randomUUID();
        db.update("INSERT INTO agent_session(session_id,user_id,title) VALUES (?,?,?)",session,p.storageUserId(),"Memory fixture");
        if(project==null) {
            project="project-"+UUID.randomUUID();
            db.update("INSERT INTO research_project(project_id,tenant_id,owner_id,session_id) VALUES (?,?,?,?)",project,p.tenantId(),p.userId(),session);
        }
        db.update("""
            INSERT INTO agent_workflow_run(run_id,session_id,user_id,question,endpoint,idempotency_key,request_fingerprint,
                graph_thread_id,status,stage,deadline_at,grant_id,claim_token,lease_until,requested_scopes,budget)
            VALUES (?,?,?,'Idempotency original','/api/research/agents',?,?,?, ?,?,now()+interval '10 minutes',?,?::uuid,
                now()+interval '5 minutes',ARRAY['run_verification','read_source'],
                '{"runtime":"agent","maxTasks":16,"maxConcurrency":1,"maxRevisionRounds":2,"maxDecisionSteps":16,"maxModelCalls":24,"maxToolCalls":16,"deadlineSeconds":600,"maxTokens":100000,"maxCostCny":1,"maxInputTokens":120000,"maxOutputTokens":16384}'::jsonb)
            """,run,session,p.storageUserId(),UUID.randomUUID().toString(),sha(run),UUID.randomUUID().toString(),
            historical?"FAILED":"PLANNING",historical?"FAILED":"PLANNING",grant,claim);
        db.update("INSERT INTO agent_workflow_grant(grant_id,run_id,subject,scopes,expires_at) VALUES (?,?,?,ARRAY['run_verification','read_source'],"
            +(historical?"now()-interval '1 day'":"now()+interval '10 minutes'")+")",grant,run,p.storageUserId());
        db.update("INSERT INTO agent_research_run(run_id,project_id,tenant_id,owner_id) VALUES (?,?,?,?)",run,project,p.tenantId(),p.userId());
        return new Run(run,project,claim);
    }
    JsonNode progress(Run run,AuthPrincipal p,String correction) {
        String session=db.queryForObject("SELECT session_id FROM agent_workflow_run WHERE run_id=?",String.class,run.id());
        var payload=object("schema_version","research-progress/1","context_kind","prior_progress","trusted_as_evidence",false,
            "project_id",run.project(),"source_run_id",run.id(),"source_session_id",session,
            "original_goal","Idempotency original","current_question","Idempotency original","user_correction",correction,
            "completed_work",List.of(),"unresolved_questions",List.of(),"next_steps",List.of("Read exact original"),
            "source_evidence",List.of(),"source_claims",List.of(),"prior_memory_refs",List.of());
        db.update("INSERT INTO research_progress_memory(project_id,run_id,tenant_id,owner_id,payload) VALUES (?,?,?,?,?::jsonb)",
            run.project(),run.id(),p.tenantId(),p.userId(),canonical(payload));return payload;
    }
    JsonNode evidence(Run run,AuthPrincipal p,String text,JsonNode locator,boolean knowledge,boolean corruptHash) {
        String id="evidence-"+UUID.randomUUID(),receipt="read-"+UUID.randomUUID();
        var payload=object("record_type","Evidence","schema_version","0.1.0","evidence_id",id,"version",1,"receipt_id",receipt,
            "tenant_id",p.tenantId(),"owner_id",p.userId(),"project_id",run.project(),"run_id",run.id(),
            "source",object("source_id",knowledge?"kb:ragflow:ds:doc:chunk":"https://fixture.invalid/original","kind",knowledge?"knowledge":"web",
                "title","Idempotency original","locator",locator),
            "snapshot",object("kind","document_chunk","text",text,"sha256",sha(text),"encoding","utf-8","offset_unit","unicode_codepoint"),
            "availability","available","freshness","fresh","validity","unassessed");
        db.update("""
            INSERT INTO agent_evidence_read_receipt(receipt_id,tenant_id,owner_id,project_id,run_id,task_id,call_id,claim_token,
                source_id,parent_receipt_id,request_fingerprint,status,record_json,metadata,completed_at)
            VALUES (?,?,?,?,?,'task-fixture',?,?::uuid,'fixture-source','parent-fixture',?,'COMPLETED',?::jsonb,'{}',now())
            """,receipt,p.tenantId(),p.userId(),run.project(),run.id(),"tool-"+UUID.randomUUID(),run.claim(),sha(receipt),canonical(payload));
        db.update("INSERT INTO agent_evidence_record(tenant_id,owner_id,project_id,record_type,record_id,version,run_id,read_receipt_id,payload,payload_sha256)"
            +" VALUES (?,?,?,'Evidence',?,1,?,?,?::jsonb,?)",p.tenantId(),p.userId(),run.project(),id,run.id(),receipt,canonical(payload),corruptHash?sha("wrong"):sha(canonical(payload)));
        return payload;
    }
    Projection freeze(Run target) {
        var projection=service.freeze(target.project(),"Idempotency",owner);
        var context=object("personal_memory_enabled",true,"code_workspace_binding",object("long_term_memory_policy",LongTermMemoryService.POLICY),
            "long_term_memory",projection.context(),"long_term_memory_binding",projection.binding());
        db.update("UPDATE agent_workflow_run SET context_snapshot=?::jsonb WHERE run_id=?",canonical(context),target.id());return projection;
    }
    ValidationRequest validation(Run target,Projection projection) {return new ValidationRequest(target.id(),target.claim(),projection.binding().path("projection_sha256").asText());}
    Read read(Run target,Projection projection,JsonNode descriptor,int start,int end) {
        return new Read(target.id(),target.claim(),projection.binding().path("projection_sha256").asText(),descriptor.path("entry_id").asText(),
            descriptor.path("index_revision").asLong(),descriptor.path("source_version").asText(),descriptor.path("original_sha256").asText(),start,end);
    }
    @Test void historicalGrantExpiryDoesNotExpireOwnedOriginalAndReadNeverCreatesEvidence() {
        var old=run(owner,null,true);progress(old,owner,"保留例外");
        evidence(old,owner,"Idempotency 😀 exact exception",object("kind","web_page","uri","https://fixture.invalid/original"),false,false);
        var foreign=new AuthPrincipal("tenant","foreign",List.of());var another=run(foreign,null,true);progress(another,foreign,"foreign secret");
        var otherProject=run(owner,null,true);progress(otherProject,owner,"other project secret");
        var target=run(owner,old.project(),false);var projection=freeze(target);
        assertThat(projection.context().path("records")).hasSize(2);
        assertThat(canonical(projection.context())).doesNotContain("foreign secret","other project secret");
        assertThat(service.validate(validation(target,projection)).projectId()).isEqualTo(target.project());
        var descriptor=java.util.stream.StreamSupport.stream(projection.context().path("records").spliterator(),false)
            .filter(r->"evidence".equals(r.path("source_kind").asText())).findFirst().orElseThrow();
        long before=db.queryForObject("SELECT count(*) FROM agent_evidence_record",Long.class);
        var page=service.read(read(target,projection,descriptor,12,14));
        assertThat(page.path("text").asText()).isEqualTo("😀 ");
        assertThat(db.queryForObject("SELECT count(*) FROM agent_evidence_record",Long.class)).isEqualTo(before);
        assertThat(db.queryForObject("SELECT count(*) FROM agent_research_task",Integer.class)).isZero();
        assertThatCode(()->service.search(otherProject.project(),new Search("Idempotency",null,null,4))).doesNotThrowAnyException();
        when(users.currentPrincipalRequired()).thenReturn(foreign);
        assertThatThrownBy(()->service.search(old.project(),new Search("Idempotency",null,null,4))).isInstanceOf(org.springframework.web.server.ResponseStatusException.class);
    }
    @Test void nativeProgressCorrectionRevokesOldFreezeWithoutAnyWriteHook() {
        var old=run(owner,null,true);JsonNode payload=progress(old,owner,"old condition");var target=run(owner,old.project(),false);var projection=freeze(target);
        ((ObjectNode)payload).put("user_correction","corrected Idempotency exception");
        db.update("UPDATE research_progress_memory SET payload=?::jsonb,saved_at=clock_timestamp() WHERE run_id=?",canonical(payload),old.id());
        assertThatThrownBy(()->service.validate(validation(target,projection))).isInstanceOf(ResearchMemoryException.class).hasMessageContaining("RESEARCH_MEMORY_REVOKED");
        var next=freeze(target);assertThat(next.context().path("records").get(0).path("index_revision").asLong()).isEqualTo(2);
        assertThat(service.validate(validation(target,next))).isNotNull();
        assertThatThrownBy(()->service.validate(validation(target,projection))).isInstanceOf(ResearchMemoryException.class);
    }
    @Test void forgetSurvivesRefreshAndDeletedProgressCannotReappearAsEvidenceRecall() {
        var old=run(owner,null,true);progress(old,owner,"");
        evidence(old,owner,"Idempotency original",object("kind","web_page","uri","https://fixture.invalid"),false,false);
        var target=run(owner,old.project(),false);var projection=freeze(target);JsonNode descriptor=projection.context().path("records").get(0);
        service.forget(target.project(),descriptor.path("entry_id").asText(),descriptor.path("index_revision").asLong());
        repository.refresh(target.project(),owner);
        assertThat(repository.find(target.project(),owner,descriptor.path("entry_id").asText()).forgotten()).isTrue();
        assertThatThrownBy(()->service.validate(validation(target,projection))).isInstanceOf(ResearchMemoryException.class).hasMessageContaining("RESEARCH_MEMORY_REVOKED");
        db.update("DELETE FROM research_progress_memory WHERE run_id=?",old.id());
        db.update("INSERT INTO research_progress_auto_save(run_id,status) VALUES (?,'DELETED')",old.id());
        assertThat(service.search(target.project(),new Search("Idempotency",null,null,10)).path("records")).isEmpty();
    }
    @Test void unversionedKnowledgeWindowIsLocalHistoricalTextAndNeverRelabeledCurrentKbVersion() {
        String currentHash=sha("current document v9");
        db.update("INSERT INTO kb_document(doc_id,title,source_type,filename,raw_content,content_hash,version,status) VALUES ('doc-local','Fixture','TEXT','fixture.txt','current document v9',?,9,'DONE')",currentHash);
        db.update("INSERT INTO kb_ragflow_document(legacy_doc_id,dataset_id,document_id,version,content_hash,sync_status) VALUES ('doc-local','ds','doc',9,?,'DONE')",currentHash);
        var old=run(owner,null,true);
        evidence(old,owner,"Idempotency historical window v1",object("kind","knowledge_document_window","dataset_id","ds","document_id","doc"),true,false);
        var target=run(owner,old.project(),false);var projection=freeze(target);JsonNode descriptor=projection.context().path("records").get(0);
        assertThat(descriptor.path("version_key").asText()).startsWith("record:1:").doesNotContain("kb:9");
        assertThat(service.search(target.project(),new Search("Idempotency",null,"kb:9:"+currentHash,4)).path("records")).isEmpty();
        assertThat(service.search(target.project(),new Search("Idempotency",null,descriptor.path("version_key").asText(),4)).path("records")).hasSize(1);
        var entry=repository.find(target.project(),owner,descriptor.path("entry_id").asText());
        assertThat(repository.current(target.project(),owner,entry).remote()).isNull();
        assertThat(service.read(read(target,projection,descriptor,0,11)).path("text").asText()).isEqualTo("Idempotency");
        db.update("UPDATE kb_ragflow_document SET sync_status='DELETE_PENDING' WHERE legacy_doc_id='doc-local'");
        assertThatThrownBy(()->service.validate(validation(target,projection))).isInstanceOf(ResearchMemoryException.class).hasMessageContaining("RESEARCH_MEMORY_REVOKED");
    }
    @Test void currentRunGrantRevocationAndWrongClaimStillDenyValidHistoricalMaterial() {
        var old=run(owner,null,true);progress(old,owner,"");var target=run(owner,old.project(),false);var projection=freeze(target);
        assertThatThrownBy(()->service.validate(new ValidationRequest(target.id(),UUID.randomUUID(),projection.binding().path("projection_sha256").asText())))
            .isInstanceOf(ResearchMemoryException.class).hasMessageContaining("RESEARCH_MEMORY_CLAIM_INVALID");
        db.update("UPDATE agent_workflow_grant SET revoked_at=clock_timestamp() WHERE run_id=?",target.id());
        assertThatThrownBy(()->service.validate(validation(target,projection))).isInstanceOf(ResearchMemoryException.class).hasMessageContaining("RESEARCH_MEMORY_CLAIM_INVALID");
    }
    @Test void corruptNativeEvidenceHashCannotBecomeAnIndexedOriginal() {
        var old=run(owner,null,true);evidence(old,owner,"Idempotency forged original",object("kind","web_page","uri","https://fixture.invalid"),false,true);
        var target=run(owner,old.project(),false);
        assertThat(freeze(target).context().path("records")).isEmpty();
        assertThat(db.queryForObject("SELECT count(*) FROM research_memory_index",Integer.class)).isZero();
    }
    @Test void nativeRunDeletionPreservesForgetTombstoneAndNeverRevivesAStaleIndex() {
        var old=run(owner,null,true);progress(old,owner,"");var target=run(owner,old.project(),false);var projection=freeze(target);
        var record=projection.context().path("records").get(0);
        service.forget(target.project(),record.path("entry_id").asText(),record.path("index_revision").asLong());
        db.update("DELETE FROM agent_workflow_run WHERE run_id=?",old.id());
        assertThat(repository.find(target.project(),owner,record.path("entry_id").asText()).forgotten()).isTrue();
        assertThat(service.search(target.project(),new Search("Idempotency",null,null,4)).path("records")).isEmpty();
        assertThatThrownBy(()->service.validate(validation(target,projection))).isInstanceOf(ResearchMemoryException.class).hasMessageContaining("RESEARCH_MEMORY_REVOKED");
    }
    @Test void frozenQueryCannotExpandToNewSourcesAndTenantAndToolScopeAreRechecked() {
        var old=run(owner,null,true);progress(old,owner,"");var target=run(owner,old.project(),false);var projection=freeze(target);
        evidence(old,owner,"Idempotency newly arrived original",object("kind","web_page","uri","https://fixture.invalid/new"),false,false);
        var req=validation(target,projection);
        var query=service.query(new Query(req.runId(),req.claimToken(),req.projectionSha256(),"Idempotency",null,null,10,false));
        assertThat(query.path("records")).hasSize(1);
        assertThat(service.search(target.project(),new Search("Idempotency",null,null,10)).path("records")).hasSize(2);
        when(users.currentPrincipalRequired()).thenReturn(new AuthPrincipal("another-tenant",owner.userId(),List.of()));
        assertThatThrownBy(()->service.search(target.project(),new Search("Idempotency",null,null,4))).isInstanceOf(org.springframework.web.server.ResponseStatusException.class);
        db.update("UPDATE agent_workflow_grant SET scopes=ARRAY['kb_search'] WHERE run_id=?",target.id());
        assertThatThrownBy(()->service.validate(validation(target,projection))).isInstanceOf(ResearchMemoryException.class).hasMessageContaining("RESEARCH_MEMORY_CLAIM_INVALID");
    }
    @Test void fullLegalCreateQuestionCanFindItsOnlyTrailingFilenameWhileManualSearchStaysBounded() {
        var old=run(owner,null,true);
        var original=evidence(old,owner,"RareTailSignalException.java requires the guarded branch.",object("kind","web_page","uri","https://fixture.invalid/tail"),false,false);
        var words=new java.util.ArrayList<String>();for(int i=0;i<150;i++)words.add("contextword"+i);
        String question="OpeningTopic "+String.join(" ",words)+" RareTailSignalException.java";
        assertThat(question.length()).isBetween(501,4000);
        var projection=service.freeze(old.project(),question,owner);
        assertThat(projection.context().path("records")).hasSize(1);
        assertThat(projection.context().path("records").get(0).path("source_id").asText()).isEqualTo(original.path("evidence_id").asText());
        assertThatThrownBy(()->service.search(old.project(),new Search(question,null,null,4)))
            .isInstanceOf(ResearchMemoryException.class).hasMessageContaining("RESEARCH_MEMORY_INVALID");
    }
    @Test void switchingQuestionTopicSelectsThatMaterialAndStillFreezesAtMostFourOriginals() {
        var old=run(owner,null,true);
        for(int i=0;i<5;i++) {
            evidence(old,owner,"ThemeAlpha original number "+i,object("kind","web_page","uri","https://fixture.invalid/alpha/"+i),false,false);
            evidence(old,owner,"ThemeBeta original number "+i,object("kind","web_page","uri","https://fixture.invalid/beta/"+i),false,false);
        }
        var alpha=service.freeze(old.project(),"ThemeAlpha",owner).context();
        var beta=service.freeze(old.project(),"ThemeBeta",owner).context();
        assertThat(alpha.path("records")).hasSize(4);assertThat(beta.path("records")).hasSize(4);
        for(var record:alpha.path("records"))assertThat(record.path("preview").asText()).contains("ThemeAlpha").doesNotContain("ThemeBeta");
        for(var record:beta.path("records"))assertThat(record.path("preview").asText()).contains("ThemeBeta").doesNotContain("ThemeAlpha");
        assertThat(LongTermMemoryService.bytes(alpha)).isLessThanOrEqualTo(8192);
        assertThat(LongTermMemoryService.bytes(beta)).isLessThanOrEqualTo(8192);
    }
    public static void main(String[] args) throws Exception {
        POSTGRES.start();
        try {database();int passed=0;for(var method:LongTermMemoryIT.class.getDeclaredMethods())if(method.isAnnotationPresent(Test.class)) {
            var test=new LongTermMemoryIT();test.setup();
            try {method.invoke(test);passed++;}
            catch(java.lang.reflect.InvocationTargetException failed){throw new AssertionError(method.getName(),failed.getCause());}
        }System.out.println("LongTermMemoryIT: "+passed+" passed (native PostgreSQL, all Flyway)");}
        finally {POSTGRES.stop();}
    }
}
