package com.deepresearch.workflow;

import com.deepresearch.evidence.AnswerPresentation;
import com.deepresearch.evidence.EvidenceAuthority;
import com.deepresearch.evidence.EvidenceException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.springframework.jdbc.core.JdbcTemplate;
import java.util.*;
import static com.deepresearch.evidence.EvidenceJson.*;

/** Server-owned presentation input, kept separate from factual claims and evidence. */
public final class AgentReportPresentation {
    private final JdbcTemplate db;
    public AgentReportPresentation(JdbcTemplate db) { this.db=db; }

    /** Caller holds the run lock; selected memory rows stay share-locked until seal/finalize. */
    public JsonNode current(String run,boolean lock) {
        var rows=db.queryForList("""
            SELECT a.project_id,a.tenant_id,a.owner_id,w.question,w.context_snapshot::text AS context
            FROM agent_workflow_run w JOIN agent_research_run a USING(run_id)
            JOIN research_project p ON p.project_id=a.project_id AND p.tenant_id=a.tenant_id AND p.owner_id=a.owner_id
            JOIN agent_session s ON s.session_id=w.session_id AND s.user_id=w.user_id
            WHERE w.run_id=? AND w.user_id=a.tenant_id||':'||a.owner_id
            """,run);
        if(rows.size()!=1)throw EvidenceException.denied();
        var row=rows.get(0);JsonNode context;
        try{context=JSON.readTree((String)row.get("context"));}
        catch(Exception invalid){throw new EvidenceException("REPORT_PRESENTATION_INVALID");}
        // Never reinterpret already accepted legacy runs with a newer output policy.
        String policy=context.path("answer_presentation_policy").asText();
        if(!Set.of("answer-presentation/1","answer-presentation/2").contains(policy))
            return AnswerPresentation.empty();
        JsonNode personal=JSON.nullNode();
        if(context.has("personal_memory")) {
            personal=context.path("personal_memory");var binding=context.path("personal_memory_binding");
            if(!personal.isObject()||personal.size()!=3||!"personal-memory-context/1".equals(personal.path("schema_version").asText())
                ||!personal.path("trusted_as_evidence").isBoolean()||personal.path("trusted_as_evidence").asBoolean()
                ||!personal.path("records").isArray()||personal.path("records").size()>8
                ||PersonalMemoryService.bytes(personal)>8192
                ||!sha(canonical(personal)).equals(binding.path("projection_sha256").asText())
                ||!row.get("project_id").equals(binding.path("project_id").asText())
                ||PersonalMemoryService.bytes(personal)!=binding.path("canonical_bytes").asInt())
                throw new EvidenceException("REPORT_PRESENTATION_INVALID");
            var selected=new TreeMap<String,JsonNode>();
            for(var item:personal.path("records"))
                if(selected.put(item.path("memory_id").asText(),item)!=null)
                    throw new EvidenceException("REPORT_PRESENTATION_INVALID");
            for(var item:selected.values()) {
                var memories=db.queryForList("SELECT * FROM research_personal_memory WHERE memory_id=? AND tenant_id=? AND owner_id=?"+(lock?" FOR SHARE":""),
                    item.path("memory_id").asText(),row.get("tenant_id"),row.get("owner_id"));
                if(memories.size()!=1)throw new EvidenceException("RESEARCH_MEMORY_REVOKED");
                var memory=memories.get(0);
                if(memory.get("project_id")!=null&&!row.get("project_id").equals(memory.get("project_id")))
                    throw new EvidenceException("RESEARCH_MEMORY_REVOKED");
                var current=(ObjectNode)PersonalMemoryService.record(memory);
                if(!"ACTIVE".equals(current.path("status").asText()))throw new EvidenceException("RESEARCH_MEMORY_REVOKED");
                current.remove("status");
                if(!canonical(current).equals(canonical(item)))throw new EvidenceException("RESEARCH_MEMORY_REVOKED");
            }
        }
        return "answer-presentation/2".equals(policy)
                ?AnswerPresentation.deriveCurrent((String)row.get("question"),personal)
                :AnswerPresentation.derive((String)row.get("question"),personal);
    }

    public JsonNode current(EvidenceAuthority.Grant grant,boolean lock) {
        var owned=db.queryForObject("SELECT count(*) FROM agent_research_run WHERE run_id=? AND project_id=? AND tenant_id=? AND owner_id=?",Integer.class,
            grant.runId(),grant.projectId(),grant.principal().tenantId(),grant.principal().userId());
        if(owned==null||owned!=1)throw EvidenceException.denied();
        return current(grant.runId(),lock);
    }

    /** Older seals have no format field and remain compatible only with the empty legacy policy. */
    public static boolean matches(JsonNode current,JsonNode sealed) {
        return sealed.isMissingNode()||sealed.isNull()?canonical(current).equals(canonical(AnswerPresentation.empty())):
            canonical(current).equals(canonical(sealed));
    }
}
