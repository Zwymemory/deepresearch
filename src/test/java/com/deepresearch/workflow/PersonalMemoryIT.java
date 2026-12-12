package com.deepresearch.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import org.junit.jupiter.api.Test;
import java.nio.file.Path;
import java.util.*;
import static com.deepresearch.evidence.EvidenceJson.*;
import static org.assertj.core.api.Assertions.*;

/** Real HTTP/JWT/PostgreSQL and actual Python adapter; provider transport controlled. */
class PersonalMemoryIT extends MemoryRecallIT {
    @Test void oldCriticalPreferencesSurviveBothCandidateAndWireLimitsAndLatestWins() throws Exception {
        String owner="pm-critical-"+UUID.randomUUID();
        var footer=remember(owner,"preference","user",null,"结尾格式","回复末尾写：- ʕง•ᴥ•ʔง.");
        var language=remember(owner,"preference","user",null,"输出语言","请使用中文回答。");
        var privacy=remember(owner,"constraint","user",null,"隐私边界","不要泄露敏感凭据。");
        for(int i=0;i<205;i++)remember(owner,"constraint","user",null,"工程条件"+i,"任务编号"+i+"；保留工程边界，不自动发布。");
        String run=fresh(owner,"解释幂等概念",true,"critical-"+UUID.randomUUID());
        var frozen=context(run).path("personal_memory");
        assertThat(frozen.path("records")).hasSize(8);assertThat(PersonalMemoryService.bytes(frozen)).isLessThanOrEqualTo(8192);
        assertThat(frozen.toString()).contains(footer.path("memory_id").asText(),language.path("memory_id").asText(),privacy.path("memory_id").asText());
        assertThat(com.deepresearch.evidence.AnswerPresentation.derive("解释幂等",frozen).path("literal").asText()).isEqualTo("- ʕง•ᴥ•ʔง.");
        var newer=remember(owner,"constraint","user",null,"新结尾约定","不用加签名。");
        var newerRun=fresh(owner,"解释幂等概念",true,"newer-"+UUID.randomUUID());
        var disabled=com.deepresearch.evidence.AnswerPresentation.derive("解释幂等",context(newerRun).path("personal_memory"));
        assertThat(disabled.path("source_id").asText()).isEqualTo(newer.path("memory_id").asText());
        assertThat(disabled.path("source_kind").asText()).isEqualTo("suppressed");
        request("DELETE","/api/research/memories/"+newer.path("memory_id").asText()+"?revision=1",user(owner),null);
        var restored=context(fresh(owner,"解释幂等概念",true,"restored-"+UUID.randomUUID())).path("personal_memory");
        assertThat(com.deepresearch.evidence.AnswerPresentation.derive("解释幂等",restored).path("literal").asText()).isEqualTo("- ʕง•ᴥ•ʔง.");
        var old=history(owner);
        var projectFooter=remember(owner,"preference","project",old.project(),"项目签名","回复末尾写：PROJECT");
        String session=db.queryForObject("SELECT session_id FROM agent_workflow_run WHERE run_id=?",String.class,old.id());
        var projectRun=post("/api/research/agents",owner,"scoped-"+UUID.randomUUID(),object("question","解释幂等概念","sessionId",session,"requestedTools",List.of("kb_search")));
        assertThat(projectRun.status()).isEqualTo(202);
        var projectPresentation=com.deepresearch.evidence.AnswerPresentation.derive("解释幂等",context(projectRun.body().path("runId").asText()).path("personal_memory"));
        assertThat(projectPresentation.path("source_id").asText()).isEqualTo(projectFooter.path("memory_id").asText());
        assertThat(projectPresentation.path("literal").asText()).isEqualTo("PROJECT");
    }
    @Test void explicitOwnedProjectCanBeReusedInItsSameSessionWithoutCrossSessionSnapshot() throws Exception {
        String owner="pm-same-session-"+UUID.randomUUID();
        String first=fresh(owner,"请说明任务创建幂等机制",true,"first-"+UUID.randomUUID());
        String project=db.queryForObject("SELECT project_id FROM agent_research_run WHERE run_id=?",String.class,first);
        String session=db.queryForObject("SELECT session_id FROM agent_workflow_run WHERE run_id=?",String.class,first);
        db.update("UPDATE agent_workflow_run SET status='INSUFFICIENT_EVIDENCE',stage='INSUFFICIENT_EVIDENCE' WHERE run_id=?",first);
        var followup=post("/api/research/agents",owner,"follow-"+UUID.randomUUID(),object("question","同一个 key 修改请求体会怎样", "requestedTools",List.of("kb_search"),"researchProjectId",project,"sessionId",session));
        assertThat(followup.status()).withFailMessage(canonical(followup.body())).isEqualTo(202);
        assertThat(db.queryForObject("SELECT project_id FROM agent_research_run WHERE run_id=?",String.class,followup.body().path("runId").asText())).isEqualTo(project);
        assertThat(context(followup.body().path("runId").asText()).has("prior_progress")).isFalse();
    }
    JsonNode remember(String owner,String kind,String scope,String project,String key,String content) throws Exception {
        var reply=request("POST","/api/research/memories",user(owner),object("kind",kind,"scope",scope,"projectId",project,"key",key,"content",content,"expiresAt",null));
        assertThat(reply.status()).withFailMessage(reply.body().toString()).isEqualTo(201);return reply.body();
    }
    @Test void personalMemoryCrudScopeRevisionHistoryAndExpiry() throws Exception {
        String owner="pm-crud-"+UUID.randomUUID();var old=history(owner);var foreign=history("foreign-"+owner);
        var pref=remember(owner,"preference","user",null," 输出风格 ","请用中文，先结论后解释，代码保留。");
        String id=pref.path("memory_id").asText(),path="/api/research/memories/"+id;
        assertThat(pref.path("status").asText()).isEqualTo("ACTIVE");
        assertThat(request("POST","/api/research/memories",user(owner),object("kind","preference","scope","user","key","输出风格","content","duplicate")).status()).isEqualTo(409);
        assertThat(request("POST","/api/research/memories",user(owner),object("scope","user","key","missing-kind","content","bad")).status()).isEqualTo(400);
        assertThat(request("PATCH",path,user(owner),object("revision",9,"content","wrong")).status()).isEqualTo(409);
        var edited=request("PATCH",path,user(owner),object("revision",1,"content","用中文分段说明，保留必要条件。","expiresAt",null));
        assertThat(edited.status()).isEqualTo(200);assertThat(edited.body().path("revision").asLong()).isEqualTo(2);
        assertThat(request("GET",path+"/history",user(owner),null).body().path("items")).hasSize(2);
        assertThat(request("GET",path+"/history",user("foreign-"+owner),null).status()).isEqualTo(404);
        assertThat(request("POST","/api/research/memories",user(owner),object("kind","constraint","scope","project","projectId",foreign.project(),"key","越权","content","bad")).status()).isEqualTo(404);
        remember(owner,"constraint","project",old.project(),"运行环境","项目使用 Java 21，不更换数据库。");
        assertThat(request("GET","/api/research/memories",user(owner),null).body().path("items")).hasSize(1);
        assertThat(request("GET","/api/research/memories?projectId="+old.project(),user(owner),null).body().path("items")).hasSize(2);
        assertThat(request("DELETE",path+"?revision=1",user(owner),null).status()).isEqualTo(409);
        var archived=request("DELETE",path+"?revision=2",user(owner),null);assertThat(archived.status()).isEqualTo(200);
        assertThat(request("GET","/api/research/memories",user(owner),null).body().path("items")).isEmpty();
        assertThat(request("GET","/api/research/memories?includeArchived=true",user(owner),null).body().path("items").get(0).path("status").asText()).isEqualTo("ARCHIVED");
        var restored=request("POST",path+"/restore",user(owner),object("revision",3));
        assertThat(restored.status()).isEqualTo(200);assertThat(restored.body().path("revision").asLong()).isEqualTo(4);
        var expired=request("PATCH",path,user(owner),object("revision",4,"content","旧偏好","expiresAt","2000-01-01T00:00:00Z"));
        assertThat(expired.body().path("status").asText()).isEqualTo("EXPIRED");
        String run=fresh(owner,"Spring Boot 构造器注入",true,"expired-"+UUID.randomUUID());
        assertThat(context(run).has("personal_memory")).isFalse();
        assertThat(request("GET","/api/research/agents/"+run+"/personal-memory",user(owner),null).body().path("status").asText()).isEqualTo("EMPTY");
        assertThat(request("GET",path+"/history",user(owner),null).body().path("items")).hasSize(5);
    }
    @Test void personalMemoryReachesActualPlannerAndRevokesFrozenInput() throws Exception {
        String owner="pm-wire-"+UUID.randomUUID();
        var pref=remember(owner,"preference","user",null,"说明方式","请用中文，简洁分段，保留条件和代码。");
        String run=fresh(owner,"LangGraph 如何恢复研究进度？",true,"used-"+UUID.randomUUID());
        var before=context(run);String hash=before.path("personal_memory_binding").path("projection_sha256").asText();
        assertThat(before.path("personal_memory").path("records")).hasSize(1);
        assertThat(request("GET","/api/research/agents/"+run+"/personal-memory",user(owner),null).body().path("status").asText()).isEqualTo("SELECTED");
        var output=capture(owner,run,Path.of("target/personal-memory").toAbsolutePath(),"personal-wire",null);
        String wire=output.path("calls").get(0).path("wire").path("messages").get(1).path("content").asText();
        assertThat(wire).contains("personal_memory",pref.path("memory_id").asText(),"请用中文");
        var used=request("GET","/api/research/agents/"+run+"/personal-memory",user(owner),null);
        assertThat(used.body().path("status").asText()).isEqualTo("USED");assertThat(used.body().path("planner_input_recorded").asBoolean()).isTrue();
        assertThat(request("PATCH","/api/research/memories/"+pref.path("memory_id").asText(),user(owner),object("revision",1,"content","改为详细中文解释","expiresAt",null)).status()).isEqualTo(200);
        var invalid=request("GET","/api/research/agents/"+run+"/personal-memory",user(owner),null);
        assertThat(invalid.body().path("status").asText()).isEqualTo("UNAVAILABLE");assertThat(invalid.body().path("records")).isEmpty();
        String claim=UUID.randomUUID().toString();db.update("UPDATE agent_workflow_run SET status='PLANNING',claim_token=?::uuid,lease_until=now()+interval '90 seconds',deadline_at=now()+interval '120 seconds' WHERE run_id=?",claim,run);
        var validate=object("runId",run,"claimToken",claim,"projectionSha256",hash);
        assertThat(request("POST","/internal/agent/memory/personal/validate",user(owner),validate).status()).isEqualTo(401);
        var revoked=request("POST","/internal/agent/memory/personal/validate",service(),validate);
        assertThat(revoked.status()).isEqualTo(409);assertThat(revoked.body().path("errorCode").asText()).isEqualTo("RESEARCH_MEMORY_REVOKED");
        String memoryPath="/api/research/memories/"+pref.path("memory_id").asText();
        assertThat(request("PATCH",memoryPath,user(owner),object("revision",2,"content",pref.path("content").asText(),"expiresAt",null)).body().path("revision").asLong()).isEqualTo(3);
        assertThat(request("POST","/internal/agent/memory/personal/validate",service(),validate).body().path("errorCode").asText()).isEqualTo("RESEARCH_MEMORY_REVOKED");
        assertThat(request("DELETE",memoryPath+"?revision=3",user(owner),null).body().path("revision").asLong()).isEqualTo(4);
        assertThat(request("POST",memoryPath+"/restore",user(owner),object("revision",4)).body().path("revision").asLong()).isEqualTo(5);
        assertThat(request("POST","/internal/agent/memory/personal/validate",service(),validate).body().path("errorCode").asText()).isEqualTo("RESEARCH_MEMORY_REVOKED");
        String disabled=fresh(owner,"LangGraph 如何恢复研究进度？",false,"disabled-"+UUID.randomUUID());
        assertThat(context(disabled).has("personal_memory")).isFalse();
        assertThat(request("GET","/api/research/agents/"+disabled+"/personal-memory",user(owner),null).body().path("status").asText()).isEqualTo("DISABLED");
    }
    @Test void personalMemoryProjectIsolationBudgetAndAcceptedReplay() throws Exception {
        String owner="pm-budget-"+UUID.randomUUID();var old=history(owner);
        remember(owner,"constraint","project",old.project(),"工程条件","Java 21，保留 PostgreSQL");
        for(int i=0;i<10;i++)remember(owner,"preference","user",null,"偏好"+i,"中文条件".repeat(260));
        String key="frozen-"+UUID.randomUUID();String run=fresh(owner,"Kafka 资料复用",true,key);var frozen=context(run);
        assertThat(PersonalMemoryService.bytes(frozen.path("personal_memory"))).isLessThanOrEqualTo(8192);
        assertThat(frozen.path("personal_memory").path("records").size()).isBetween(1,8);
        assertThat(frozen.path("personal_memory").toString()).doesNotContain("Java 21");
        var first=frozen.path("personal_memory").path("records").get(0);
        request("DELETE","/api/research/memories/"+first.path("memory_id").asText()+"?revision=1",user(owner),null);
        assertThat(fresh(owner,"Kafka 资料复用",true,key)).isEqualTo(run);assertThat(context(run)).isEqualTo(frozen);
        String session=db.queryForObject("SELECT session_id FROM agent_workflow_run WHERE run_id=?",String.class,old.id());
        var selected=post("/api/research/agents",owner,"project-"+UUID.randomUUID(),object("question","工程约束是什么", "requestedTools",List.of("kb_search"),"sessionId",session));
        assertThat(selected.status()).withFailMessage(selected.body().toString()).isEqualTo(202);
        assertThat(context(selected.body().path("runId").asText()).path("personal_memory").toString()).contains("Java 21");
    }
    @Test void constraintsSurviveLargeArchivesAndArchiveExpiryAndAuthorityRevokeUse() throws Exception {
        String owner="pm-priority-"+UUID.randomUUID();var old=history(owner);
        var constraint=remember(owner,"constraint","user",null,"输出边界","使用中文，保留版本和适用条件。");
        db.update("""
            INSERT INTO research_personal_memory(memory_id,tenant_id,owner_id,project_id,scope,scope_key,kind,memory_key,content)
            SELECT ?||n,'tenant-http',?,?,'project',?,'project_fact','香蕉'||n,'只讨论香蕉土壤，不讨论软件。'
            FROM generate_series(1,205) AS n
            ""","pm-fixture-"+UUID.randomUUID()+"-",owner,old.project(),old.project());
        String session=db.queryForObject("SELECT session_id FROM agent_workflow_run WHERE run_id=?",String.class,old.id());
        var response=post("/api/research/agents",owner,"priority-"+UUID.randomUUID(),object("question","Kafka 资料复用", "sessionId",session,"requestedTools",List.of("kb_search")));
        assertThat(response.status()).isEqualTo(202);String run=response.body().path("runId").asText();var frozen=context(run);
        assertThat(frozen.path("personal_memory").path("records")).hasSize(1);
        assertThat(frozen.path("personal_memory").path("records").get(0).path("memory_id").asText()).isEqualTo(constraint.path("memory_id").asText());
        String claim=UUID.randomUUID().toString();db.update("UPDATE agent_workflow_run SET status='PLANNING',claim_token=?::uuid,lease_until=now()+interval '90 seconds',deadline_at=now()+interval '120 seconds' WHERE run_id=?",claim,run);
        var body=object("runId",run,"claimToken",claim,"projectionSha256",frozen.path("personal_memory_binding").path("projection_sha256"));
        var validated=request("POST","/internal/agent/memory/personal/validate",service(),body);
        assertThat(validated.status()).withFailMessage(validated.body().toString()).isEqualTo(200);
        String fake=operation(new Run(run,old.project(),claim,owner),99,"DECISION");
        db.update("UPDATE agent_research_operation SET status='SETTLED',safe_result=?::jsonb,actual_usage='{}',settled_at=now() WHERE run_id=? AND operation_key=?",
            canonical(object("request_binding",object("personal_memory_sha256",frozen.path("personal_memory_binding").path("projection_sha256")))),run,fake);
        assertThat(request("GET","/api/research/agents/"+run+"/personal-memory",user(owner),null).body().path("status").asText()).isEqualTo("SELECTED");
        var wrong=body.deepCopy();wrong.put("claimToken",UUID.randomUUID().toString());
        assertThat(request("POST","/internal/agent/memory/personal/validate",service(),wrong).body().path("errorCode").asText()).isEqualTo("RESEARCH_MEMORY_CLAIM_INVALID");
        db.update("UPDATE research_personal_memory SET expires_at=now()-interval '1 second' WHERE memory_id=?",constraint.path("memory_id").asText());
        assertThat(request("POST","/internal/agent/memory/personal/validate",service(),body).body().path("errorCode").asText()).isEqualTo("RESEARCH_MEMORY_REVOKED");
        db.update("UPDATE research_personal_memory SET expires_at=NULL,archived=true WHERE memory_id=?",constraint.path("memory_id").asText());
        assertThat(request("POST","/internal/agent/memory/personal/validate",service(),body).body().path("errorCode").asText()).isEqualTo("RESEARCH_MEMORY_REVOKED");
        db.update("UPDATE research_personal_memory SET archived=false WHERE memory_id=?",constraint.path("memory_id").asText());
        db.update("UPDATE agent_workflow_grant SET revoked_at=now() WHERE run_id=?",run);
        assertThat(request("POST","/internal/agent/memory/personal/validate",service(),body).body().path("errorCode").asText()).isEqualTo("RESEARCH_MEMORY_CLAIM_INVALID");
    }
}
