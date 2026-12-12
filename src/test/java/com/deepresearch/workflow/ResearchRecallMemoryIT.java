package com.deepresearch.workflow;

import com.deepresearch.security.AuthPrincipal;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.util.List;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import static com.deepresearch.evidence.EvidenceJson.*;
import static org.assertj.core.api.Assertions.*;

/** Focused HTTP/JWT/PostgreSQL recall regression. No model or search fixture is invoked. */
class ResearchRecallMemoryIT extends MemoryContinuationIT {
    @org.springframework.beans.factory.annotation.Autowired ResearchRecallService recall;
    AuthPrincipal principal(String owner) { return new AuthPrincipal("tenant-http",owner,List.of("USER")); }
    ObjectNode pending(Run run,String topic) {
        return object("schema_version","research-progress/1","context_kind","prior_progress","trusted_as_evidence",false,
            "project_id",run.project(),"source_run_id",run.id(),
            "source_session_id",db.queryForObject("SELECT session_id FROM agent_workflow_run WHERE run_id=?",String.class,run.id()),
            "original_goal","个人技术调研","completed_work",List.of(),
            "unresolved_questions",List.of(object("goal",topic,"criteria",List.of("保留原文、版本与环境"))),
            "next_steps",List.of(),"source_evidence",List.of(),"source_claims",List.of());
    }
    String start(String owner,String topic) throws Exception {
        var response=post("/api/research/agents",owner,"recall-v2-"+UUID.randomUUID(),
            object("question",topic,"requestedTools",List.of("kb_search"),"memoryRecall",true));
        assertThat(response.status()).withFailMessage(response.body().toString()).isEqualTo(202);
        return response.body().path("runId").asText();
    }
    JsonNode context(String run) throws Exception {
        return JSON.readTree(db.queryForObject("SELECT context_snapshot::text FROM agent_workflow_run WHERE run_id=?",String.class,run));
    }
    @Test void olderThanTwentyOwnedPendingMemoryIsRecalledAndUpdatesDeletionRevokeFrozenUse() throws Exception {
        String owner="recall-v2-"+UUID.randomUUID();
        Run older=history(owner);var p=principal(owner);var original=pending(older,"长期记忆压缩策略");
        memory.save(older.project(),older.id(),p,original);
        db.update("UPDATE research_progress_memory SET saved_at=now()-interval '30 days' WHERE run_id=?",older.id());
        for(int i=0;i<25;i++) {
            Run recent=history(owner);
            memory.save(recent.project(),recent.id(),p,pending(recent,"香蕉种植土壤"));
        }
        Run foreign=history("foreign-"+owner);
        memory.save(foreign.project(),foreign.id(),principal(foreign.user()),pending(foreign,"长期记忆压缩策略"));
        Run deleted=history(owner);
        memory.save(deleted.project(),deleted.id(),p,pending(deleted,"长期记忆压缩策略"));
        assertThat(request("DELETE","/api/research/projects/"+deleted.project()+"/progress/runs/"+deleted.id(),user(owner),null).status()).isEqualTo(200);
        assertThat(memory.saved(null,p,null)).noneMatch(r->r.path("source_run_id").asText().equals(older.id()));
        String run=start(owner,"长期记忆压缩策略如何保留原文？");
        var recalled=context(run).path("recalled_progress");
        assertThat(recalled.path("records")).hasSize(1);
        assertThat(recalled.path("records").get(0).path("snapshot")).isEqualTo(original);
        assertThat(recalled.path("records").get(0).path("reason").path("matched_fields").toString()).contains("unresolved_questions");
        assertThat(recalled.path("selection").path("candidate_limit").asInt()).isEqualTo(200);
        assertThat(recalled.toString()).doesNotContain(foreign.id(),deleted.id());
        assertThat(ResearchRecallAssembler.bytes(recalled)).isLessThanOrEqualTo(8192);
        assertThat(recalled.path("trusted_as_evidence").asBoolean()).isFalse();
        assertThat(request("GET","/api/research/agents/"+run+"/memory-recall",user("outsider"),null).status()).isEqualTo(404);
        assertThat(request("GET","/api/research/agents/"+run+"/memory-recall",user(owner),null).body().path("status").asText()).isEqualTo("SELECTED");
        assertThat(request("PATCH","/api/research/projects/"+older.project()+"/progress/runs/"+older.id(),user(owner),
            object("note","纠正：压缩后仍需保留原文引用，版本 2.0 要重新核查")).status()).isEqualTo(200);
        var revoked=request("GET","/api/research/agents/"+run+"/memory-recall",user(owner),null).body();
        assertThat(revoked.path("status").asText()).isEqualTo("UNAVAILABLE");
        assertThat(revoked.path("records")).isEmpty();
        // New runs may select the corrected snapshot; the old run keeps its original hash.
        String updated=start(owner,"长期记忆压缩策略如何保留原文？");
        assertThat(context(updated).path("recalled_progress").toString()).contains("纠正：压缩后仍需保留原文引用");
        assertThat(context(run).path("recalled_progress")).isEqualTo(recalled);
        assertThat(request("DELETE","/api/research/projects/"+older.project()+"/progress/runs/"+older.id(),user(owner),null).status()).isEqualTo(200);
        assertThat(request("GET","/api/research/agents/"+updated+"/memory-recall",user(owner),null).body().path("status").asText()).isEqualTo("UNAVAILABLE");
        assertThat(context(start(owner,"长期记忆压缩策略如何保留原文？")).path("recalled_progress").path("records")).isEmpty();
    }
    @Test void candidateWindowKeepsOwnerProjectSessionAndDeletionBoundaries() throws Exception {
        String owner="recall-scope-"+UUID.randomUUID();var p=principal(owner);
        Run a=history(owner),b=history(owner),foreign=history("foreign-"+owner);
        String session=db.queryForObject("SELECT session_id FROM agent_workflow_run WHERE run_id=?",String.class,a.id());
        assertThat(memory.recallCandidates(p,a.project(),null)).allMatch(r->!r.path("project_id").asText().equals(a.project()))
            .anyMatch(r->r.path("source_run_id").asText().equals(b.id()))
            .noneMatch(r->r.path("source_run_id").asText().equals(foreign.id()));
        assertThat(memory.recallCandidates(p,null,session)).noneMatch(r->r.path("source_run_id").asText().equals(a.id()));
        memory.delete(b.project(),b.id(),p);
        assertThat(memory.recallCandidates(p,null,null)).noneMatch(r->r.path("source_run_id").asText().equals(b.id()));
        assertThat(memory.recallCandidates(principal("outsider"),null,null)).isEmpty();
        var frozen=recall.select("方案检索效果与延迟","fresh-session",null,p);
        assertThat(frozen.path("records")).hasSize(1);
        assertThat(recall.accessible(frozen,p)).isTrue();
        db.update("UPDATE agent_session SET user_id=? WHERE session_id=?","tenant-http:outsider",session);
        assertThat(memory.recallCandidates(p,null,null)).isEmpty();
        assertThat(memory.saved(a.project(),p,a.id())).isEmpty();
        assertThat(recall.accessible(frozen,p)).isFalse();
    }
}
