package com.deepresearch.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import java.net.URI;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.file.*;
import java.util.*;
import static com.deepresearch.evidence.EvidenceJson.*;
import static org.assertj.core.api.Assertions.*;

/** Native HTTP/JWT/Flyway/storage with explicitly synthetic 20-turn answer fixtures. */
class LearningNotesIT extends AgentHttpPostgresIT {
    @Autowired LearningNotesService learning;
    Reply ask(String owner,String session,String project,String question,String key) throws Exception {
        var body=object("question",question,"sessionId",session,"requestedTools",List.of("web_search"),"memoryRecall",false);
        if(project!=null)body.put("researchProjectId",project);
        var req=HttpRequest.newBuilder(URI.create("http://127.0.0.1:"+port+"/api/research/agents"))
            .header("Authorization",user(owner)).header("Content-Type","application/json").header("Idempotency-Key",key)
            .POST(HttpRequest.BodyPublishers.ofString(canonical(body))).build();
        var result=http.send(req,HttpResponse.BodyHandlers.ofString());
        return new Reply(result.statusCode(),JSON.readTree(result.body()));
    }
    JsonNode context(String run) throws Exception {return JSON.readTree(db.queryForObject("SELECT context_snapshot::text FROM agent_workflow_run WHERE run_id=?",String.class,run));}
    @Test void twentyTurnsRecoverEarlyExerciseAcrossTopicSwitchAndNewSessionWithCorrectionAndRevocation() throws Exception {
        String owner="learn-"+UUID.randomUUID(),session="learning-session-"+UUID.randomUUID();
        String first=null,project=null,last=null;
        String exercise="合成练习题：OrderService 需要 PaymentGateway。第1问：用构造器注入并存入 final 字段。第2问：为什么不用自己 new？";
        for(int i=0;i<20;i++) {
            boolean other=i==5||i>=18;
            String question=other?i==5?"先换个话题：请根据 MDN 官方网页，用一小段中文解释 HTTP 响应头 ETag 的用途。只回答这个问题，不出练习。":"HTTP 缓存 ETag 第"+i+"轮":i==0?"Spring Boot 构造器注入，给一道练习":"继续构造器注入：第"+i+"轮的条件";
            var accepted=ask(owner,session,null,question,"learning-"+UUID.randomUUID());
            assertThat(accepted.status()).withFailMessage(accepted.body().toString()).isEqualTo(202);
            last=accepted.body().path("runId").asText();if(first==null) first=last;
            if(i==5) assertThat(context(last).has("learning_memory_binding")).isFalse();
            project=db.queryForObject("SELECT project_id FROM agent_research_run WHERE run_id=?",String.class,last);
            String answer=i==0?exercise:other?"合成资料：HTTP 缓存使用 ETag 验证资源。":"合成资料：构造器接收必需的依赖。第"+i+"轮只讨论示例条件，不代表用户掌握。";
            db.update("UPDATE agent_workflow_run SET status='SUCCEEDED',stage='SUCCEEDED',final_response=?::jsonb,updated_at=clock_timestamp() WHERE run_id=?",
                    canonical(object("answer",answer)),last);
            learning.capture(last);
        }
        var view=request("GET","/api/research/projects/"+project+"/learning-notes",user(owner),null);
        assertThat(view.status()).isEqualTo(200);assertThat(view.body().path("items")).hasSize(2);
        assertThat(view.body().path("items").get(0).path("entries").get(0).path("created_at").asText()).endsWith("Z");
        JsonNode spring=null;for(var topic:view.body().path("items")) if(topic.path("title").asText().contains("构造器"))spring=topic;
        assertThat(spring).isNotNull();assertThat(spring.path("entry_count").asInt()).isEqualTo(17);
        assertThat(spring.path("digest").path("schema_version").asText()).isEqualTo("learning-note-digest/1");
        assertThat(spring.path("digest").path("stats").path("merged_count").asInt()).isGreaterThan(10);
        // Grouped points still lead to the unchanged, owned originals through real HTTP.
        for(var point:spring.path("digest").path("points")) {
            var ref=point.path("representative");
            var original=request("GET","/api/research/projects/"+project+"/learning-notes/sources/"+ref.path("run_id").asText(),user(owner),null);
            assertThat(original.body().path("answer").asText().substring(ref.path("start").asInt(),ref.path("end").asInt())).isEqualTo(point.path("text").asText());
        }
        assertThat(request("GET","/api/research/projects/"+project+"/learning-notes/sources/"+first,user(owner),null).body().path("answer").asText()).isEqualTo(exercise);
        assertThat(request("GET","/api/research/projects/"+project+"/learning-notes",user("foreign"),null).status()).isEqualTo(404);
        String topic=spring.path("topic_id").asText(),note="为什么无需自己 new 我还没理解；请保留 PaymentGateway 原题。";
        assertThat(request("PATCH","/api/research/projects/"+project+"/learning-notes/"+topic,user(owner),object("note",note)).status()).isEqualTo(200);
        // Save ordinary progress through the real API; synthetic reports have no completion proof.
        assertThat(request("PUT","/api/research/projects/"+project+"/progress/runs/"+last,user(owner),object()).status()).isEqualTo(200);
        var resumed=request("POST","/api/research/projects/"+project+"/resume-context",user(owner),object());
        String nextSession=resumed.body().path("target_session_id").asText(),key="learning-resume-"+UUID.randomUUID();
        String question="回到构造器注入那道练习，第二问为什么不用自己 new？";
        var created=ask(owner,nextSession,project,question,key);
        assertThat(created.status()).withFailMessage(created.body().toString()).isEqualTo(202);
        String run=created.body().path("runId").asText();var frozen=context(run);
        var conversation=frozen.path("conversation_context");
        assertThat(conversation.path("schema_version").asText()).isEqualTo("conversation-referents/2");
        assertThat(conversation.path("learning_notes").path("correction").asText()).isEqualTo(note);
        assertThat(conversation.path("learning_notes").path("summary_method").asText()).isEqualTo(LearningNoteDigest.METHOD);
        var excerpts=new ArrayList<String>();
        conversation.path("learning_notes").path("entries").forEach(e->e.path("discussed").forEach(s->excerpts.add(s.path("text").asText())));
        assertThat(new HashSet<>(excerpts)).hasSize(excerpts.size());
        assertThat(conversation.path("reports").get(0).path("answer").asText()).isEqualTo(exercise);
        assertThat(conversation.toString()).doesNotContain("ETag");
        assertThat(LearningNotesService.bytes(conversation)).isLessThanOrEqualTo(32768);
        Path dir=Path.of("target/memory-m5");Files.createDirectories(dir);
        Files.writeString(dir.resolve("twenty-turn-context.json"),canonical(object("fixture_only",true,"turns",20,"topics",view.body(),"context",frozen)));
        String claim=UUID.randomUUID().toString();
        db.update("UPDATE agent_workflow_run SET status='PLANNING',stage='PLANNING',claim_token=?::uuid,lease_until=now()+interval '120 seconds' WHERE run_id=?",claim,run);
        var validation=object("runId",run,"claimToken",claim,"projectionSha256",frozen.path("learning_memory_binding").path("projection_sha256"));
        assertThat(request("POST","/internal/agent/memory/learning/validate",user(owner),validation).status()).isEqualTo(401);
        var valid=request("POST","/internal/agent/memory/learning/validate",service(),validation);
        assertThat(valid.status()).withFailMessage(valid.body().toString()).isEqualTo(200);
        // A correction invalidates active frozen notes; replay never silently adopts new content.
        request("PATCH","/api/research/projects/"+project+"/learning-notes/"+topic,user(owner),object("note","改为先解释 Bean 注册。"));
        assertThat(request("POST","/internal/agent/memory/learning/validate",service(),validation).body().path("errorCode").asText()).isEqualTo("RESEARCH_MEMORY_REVOKED");
        assertThat(ask(owner,nextSession,project,question,key).body().path("runId").asText()).isEqualTo(run);
        assertThat(context(run)).isEqualTo(frozen);
        assertThat(request("DELETE","/api/research/projects/"+project+"/learning-notes/"+topic,user(owner),null).status()).isEqualTo(200);
        learning.capture(first);
        assertThat(request("GET","/api/research/projects/"+project+"/learning-notes",user(owner),null).body().path("items")).hasSize(1);
        assertThat(request("GET","/api/research/projects/"+project+"/learning-notes/sources/"+first,user(owner),null).status()).isEqualTo(404);
    }
    @Autowired org.springframework.transaction.PlatformTransactionManager transactions;
    /** Populate real owned run/grant/source rows efficiently, without 130 unrelated HTTP research requests. */
    void appendHistory(String original,int count) {appendHistory(original,count,"HTTP 缓存 ETag 第","HTTP 缓存使用 ETag 验证资源，仅讨论缓存条件。");}
    void appendHistory(String original,int count,String questionPrefix,String answer) {
        for(int i=0;i<count;i++) {
            String id="wf-history-"+UUID.randomUUID(),grant="grant-history-"+UUID.randomUUID();
            var patch=object("run_id",id,"grant_id",grant,"idempotency_key",id,"graph_thread_id",id,
                    "question",questionPrefix+i+"轮","final_response",object("answer",answer));
            new org.springframework.transaction.support.TransactionTemplate(transactions).executeWithoutResult(status->{
                db.update("INSERT INTO agent_workflow_run SELECT (jsonb_populate_record(NULL::agent_workflow_run,to_jsonb(w)||?::jsonb)).* FROM agent_workflow_run w WHERE run_id=?",
                        canonical(patch),original);
                db.update("INSERT INTO agent_workflow_grant SELECT (jsonb_populate_record(NULL::agent_workflow_grant,to_jsonb(g)||?::jsonb)).* FROM agent_workflow_grant g WHERE run_id=?",
                        canonical(object("run_id",id,"grant_id",grant)),original);
                db.update("INSERT INTO agent_research_run SELECT ?,project_id,tenant_id,owner_id FROM agent_research_run WHERE run_id=?",id,original);
                db.update("UPDATE agent_workflow_run SET created_at=clock_timestamp(),updated_at=clock_timestamp() WHERE run_id=?",id);
            });
            learning.capture(id);
        }
    }
    JsonNode validation(String run) throws Exception {
        String claim=UUID.randomUUID().toString();
        db.update("UPDATE agent_workflow_run SET status='PLANNING',stage='PLANNING',claim_token=?::uuid,lease_until=now()+interval '120 seconds',deadline_at=now()+interval '600 seconds' WHERE run_id=?",claim,run);
        db.update("UPDATE agent_workflow_grant SET expires_at=now()+interval '600 seconds' WHERE run_id=?",run);
        return object("runId",run,"claimToken",claim,"projectionSha256",context(run).path("learning_memory_binding").path("projection_sha256"));
    }
    @Test void olderExerciseAndFrozenReferencesSurviveOneHundredNewerEntriesButRealRevocationDoesNot() throws Exception {
        String owner="archive-"+UUID.randomUUID(),session="history-"+UUID.randomUUID();
        var first=ask(owner,session,null,"Spring Boot 构造器注入，请给一道练习",UUID.randomUUID().toString());
        assertThat(first.status()).withFailMessage(first.body().toString()).isEqualTo(202);
        String original=first.body().path("runId").asText();
        String project=db.queryForObject("SELECT project_id FROM agent_research_run WHERE run_id=?",String.class,original);
        String exercise="练习题：OrderService 需要 PaymentGateway。第1问：用构造器注入存入 final 字段。第2问：为什么不用自己 new？\n```java\nclass OrderService {}\n```";
        String answer="开头资料说明依赖注入的历史条件。\n".repeat(900)+exercise+"\n"+"后面资料只讨论示例适用条件。\n".repeat(900);
        db.update("UPDATE agent_workflow_run SET status='SUCCEEDED',stage='SUCCEEDED',final_response=?::jsonb,updated_at=clock_timestamp() WHERE run_id=?",canonical(object("answer",answer)),original);
        learning.capture(original);
        var follow=ask(owner,session,null,"回到 PaymentGateway 那道练习，第二问为什么不用自己 new？",UUID.randomUUID().toString());
        assertThat(follow.status()).withFailMessage(follow.body().toString()).isEqualTo(202);
        String frozenRun=follow.body().path("runId").asText();var before=context(frozenRun);
        appendHistory(original,130);
        // Archived sources remain accessible by stable run id, and appending history is not revocation.
        var source=request("GET","/api/research/projects/"+project+"/learning-notes/sources/"+original,user(owner),null);
        assertThat(source.status()).withFailMessage(source.body().toString()).isEqualTo(200);
        assertThat(source.body().path("answer_sha256").asText()).isEqualTo(sha(answer));
        assertThat(request("GET","/api/research/agents/"+frozenRun+"/learning-notes",user(owner),null).body().path("status").asText()).isEqualTo("SELECTED");
        var valid=validation(frozenRun);
        assertThat(request("POST","/internal/agent/memory/learning/validate",service(),valid).status()).isEqualTo(200);
        assertThat(context(frozenRun)).isEqualTo(before);
        // Default pages stay bounded; keyword search and the next page recover older original material.
        var recent=request("GET","/api/research/projects/"+project+"/learning-notes?limit=100",user(owner),null);
        assertThat(recent.body().path("has_more").asBoolean()).isTrue();
        var page=request("GET","/api/research/projects/"+project+"/learning-notes?limit=100&offset=100",user(owner),null);
        assertThat(page.body().toString()).contains(original);
        var searched=request("GET","/api/research/projects/"+project+"/learning-notes?query=PaymentGateway&limit=10",user(owner),null);
        assertThat(searched.body().path("items").size()).isEqualTo(1);
        assertThat(searched.body().path("has_more").asBoolean()).isFalse();
        String topic=searched.body().path("items").get(0).path("topic_id").asText();
        assertThat(searched.body().toString()).contains(original);
        assertThat(request("GET","/api/research/projects/"+project+"/learning-notes?limit=101",user(owner),null).status()).isEqualTo(400);
        assertThat(request("GET","/api/research/projects/"+project+"/learning-notes/sources/"+original,user("other-archive-owner"),null).status()).isEqualTo(404);
        // Preserve an allowed 2000-character Chinese correction while shedding derived excerpts to fit.
        String correction="请保留原题及注册条件。".repeat(180);
        assertThat(correction.length()).isLessThanOrEqualTo(2000);
        assertThat(request("PATCH","/api/research/projects/"+project+"/learning-notes/"+topic,user(owner),object("note",correction)).status()).isEqualTo(200);
        assertThat(request("POST","/internal/agent/memory/learning/validate",service(),valid).body().path("errorCode").asText()).isEqualTo("RESEARCH_MEMORY_REVOKED");
        String latest=db.queryForObject("SELECT run_id FROM research_learning_entry WHERE project_id=? ORDER BY source_created_at DESC LIMIT 1",String.class,project);
        assertThat(request("PUT","/api/research/projects/"+project+"/progress/runs/"+latest,user(owner),object()).status()).isEqualTo(200);
        var resume=request("POST","/api/research/projects/"+project+"/resume-context",user(owner),object());
        assertThat(resume.status()).withFailMessage(resume.body().toString()).isEqualTo(200);
        var resumed=ask(owner,resume.body().path("target_session_id").asText(),project,"回到 PaymentGateway 那道练习，第二问为什么不用自己 new？",UUID.randomUUID().toString());
        assertThat(resumed.status()).withFailMessage(resumed.body().toString()).isEqualTo(202);
        String run=resumed.body().path("runId").asText();var frozen=context(run).path("conversation_context");
        assertThat(frozen.path("reports").get(0).path("run_id").asText()).isEqualTo(original);
        assertThat(frozen.path("reports").get(0).path("answer").asText()).contains(exercise);
        assertThat(frozen.path("reports").get(0).path("answer_truncated").asBoolean()).isTrue();
        assertThat(frozen.path("reports").get(0).path("answer_sha256").asText()).isEqualTo(sha(answer));
        assertThat(frozen.path("learning_notes").path("correction").asText()).isEqualTo(correction);
        assertThat(LearningNotesService.bytes(frozen.path("learning_notes"))).isLessThanOrEqualTo(8192);
        assertThat(LearningNotesService.bytes(frozen)).isLessThanOrEqualTo(32768);
        var current=validation(run);
        assertThat(request("POST","/internal/agent/memory/learning/validate",service(),current).status()).isEqualTo(200);
        // Changed source bytes are not silently trusted even if the stored learning entry remains.
        db.update("UPDATE agent_workflow_run SET final_response=?::jsonb WHERE run_id=?",canonical(object("answer",answer+"改动")),original);
        assertThat(request("POST","/internal/agent/memory/learning/validate",service(),current).body().path("errorCode").asText()).isEqualTo("RESEARCH_MEMORY_REVOKED");
        db.update("UPDATE agent_workflow_run SET final_response=?::jsonb WHERE run_id=?",canonical(object("answer",answer)),original);
        assertThat(request("POST","/internal/agent/memory/learning/validate",service(),current).status()).isEqualTo(200);
        request("DELETE","/api/research/projects/"+project+"/learning-notes/"+topic,user(owner),null);
        assertThat(request("GET","/api/research/projects/"+project+"/learning-notes/sources/"+original,user(owner),null).status()).isEqualTo(404);
        assertThat(request("POST","/internal/agent/memory/learning/validate",service(),current).body().path("errorCode").asText()).isEqualTo("RESEARCH_MEMORY_REVOKED");
        Path output=Path.of("target/memory-long-history");Files.createDirectories(output);
        Files.writeString(output.resolve("acceptance.json"),canonical(object("fixture_only",true,"newer_entries",130,"old_source_run",original,"frozen_context",frozen)));
    }

    @Test void relatedTopicAssignmentCanReachBeyondThirtyNewerTopics() throws Exception {
        String owner="topics-"+UUID.randomUUID(),session="topic-session-"+UUID.randomUUID();
        var first=ask(owner,session,null,"Spring Boot 构造器注入",UUID.randomUUID().toString());
        assertThat(first.status()).isEqualTo(202);
        String original=first.body().path("runId").asText();
        db.update("UPDATE agent_workflow_run SET status='SUCCEEDED',stage='SUCCEEDED',final_response=?::jsonb WHERE run_id=?",
                canonical(object("answer","构造器接收必需的依赖，示例限定为容器注册的 Bean。")),original);
        learning.capture(original);
        String topic=db.queryForObject("SELECT topic_id FROM research_learning_entry WHERE run_id=?",String.class,original);
        appendHistory(original,35);
        var later=db.queryForList("SELECT run_id FROM research_learning_entry WHERE project_id=(SELECT project_id FROM research_learning_entry WHERE run_id=?) AND run_id<>?",String.class,original,original);
        for(String run:later) {
            String independent="learn-"+UUID.randomUUID();
            db.update("INSERT INTO research_learning_topic(topic_id,project_id,tenant_id,owner_id,title) SELECT ?,project_id,tenant_id,owner_id,? FROM research_learning_entry WHERE run_id=?",
                    independent,"Independent material "+UUID.randomUUID(),run);
            db.update("UPDATE research_learning_entry SET topic_id=? WHERE run_id=?",independent,run);
        }
        var accepted=ask(owner,session,null,"Spring Boot 构造器注入有哪些接口边界？",UUID.randomUUID().toString());
        assertThat(accepted.status()).withFailMessage(accepted.body().toString()).isEqualTo(202);
        String current=accepted.body().path("runId").asText();
        db.update("UPDATE agent_workflow_run SET status='SUCCEEDED',stage='SUCCEEDED',final_response=?::jsonb WHERE run_id=?",
                canonical(object("answer","这里继续讨论相同构造器注入主题，但不声明用户已经掌握。")),current);
        learning.capture(current);
        assertThat(db.queryForObject("SELECT topic_id FROM research_learning_entry WHERE run_id=?",String.class,current)).isEqualTo(topic);
    }

    @Test void oldExerciseWinsWithinATopicContainingOverOneHundredNewerReports() throws Exception {
        String owner="same-topic-"+UUID.randomUUID(),session="same-topic-"+UUID.randomUUID();
        var first=ask(owner,session,null,"Spring Boot 构造器注入",UUID.randomUUID().toString());
        assertThat(first.status()).isEqualTo(202);
        String original=first.body().path("runId").asText();
        String answer="练习：OrderService 需要 PaymentGateway。第二问为什么不能自己 new？";
        db.update("UPDATE agent_workflow_run SET status='SUCCEEDED',stage='SUCCEEDED',final_response=?::jsonb WHERE run_id=?",canonical(object("answer",answer)),original);
        learning.capture(original);
        appendHistory(original,120,"Spring Boot 构造器注入第","构造器接收必需依赖，仅讨论容器已注册的 Bean。");
        var current=ask(owner,session,null,"构造器注入这道题的答案是什么？",UUID.randomUUID().toString());
        assertThat(current.status()).withFailMessage(current.body().toString()).isEqualTo(202);
        var frozen=context(current.body().path("runId").asText()).path("conversation_context");
        assertThat(frozen.path("reports").get(0).path("run_id").asText()).isEqualTo(original);
        assertThat(frozen.path("reports").get(0).path("answer").asText()).isEqualTo(answer);
        assertThat(frozen.path("learning_notes").path("entries").size()).isLessThanOrEqualTo(5);
    }

}
