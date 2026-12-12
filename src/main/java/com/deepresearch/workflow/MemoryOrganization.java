package com.deepresearch.workflow;

import com.deepresearch.security.AuthPrincipal;
import com.deepresearch.service.UserContextService;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.support.TransactionTemplate;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.web.server.ResponseStatusException;
import java.nio.charset.StandardCharsets;
import java.time.OffsetDateTime;
import java.util.*;
import static com.deepresearch.evidence.EvidenceJson.*;

/** One-shot, explicitly requested proposals. Only a separate confirmation can change personal memory. */
@Service
public class MemoryOrganization {
    private final JdbcTemplate db;private final UserContextService users;private final PersonalMemoryService memory;
    private final ResearchProgressRepository projects;private final ConversationModel model;private final TransactionTemplate tx;
    public MemoryOrganization(JdbcTemplate db,UserContextService users,PersonalMemoryService memory,
        ResearchProgressRepository projects,ConversationModel model,@org.springframework.lang.Nullable PlatformTransactionManager manager) {
        this.db=db;this.users=users;this.memory=memory;this.projects=projects;this.model=model;tx=manager==null?null:new TransactionTemplate(manager);
    }
    void requireStorage(){if(tx==null)throw error(HttpStatus.SERVICE_UNAVAILABLE,"STORAGE_UNAVAILABLE");}
    public record Organize(String sessionId,String projectId){}
    public record Decide(String action,String expectedMemoryId,Long expectedRevision){}
    private static ResponseStatusException error(HttpStatus status,String code){return new ResponseStatusException(status,"MEMORY_ORGANIZATION_"+code);}
    private static JsonNode parse(Object text){try{return JSON.readTree(text.toString());}catch(Exception e){throw new IllegalStateException("ORGANIZATION_INVALID");}}
    private void authorize(String session,String project,AuthPrincipal p) {
        if(session==null||session.length()>64||project!=null&&(project.isBlank()||project.length()>128))throw error(HttpStatus.BAD_REQUEST,"INVALID");
        if(db.queryForObject("SELECT count(*) FROM light_conversation_session WHERE session_id=? AND tenant_id=? AND owner_id=?",Integer.class,session,p.tenantId(),p.userId())!=1)
            throw error(HttpStatus.NOT_FOUND,"NOT_FOUND");
        if(project!=null)projects.requireProject(project,p);
    }
    private void requireIdle(String session,AuthPrincipal p) {
        var row=db.queryForMap("SELECT active_turn_id FROM light_conversation_session WHERE session_id=? AND tenant_id=? AND owner_id=? FOR SHARE",session,p.tenantId(),p.userId());
        if(row.get("active_turn_id")!=null)throw error(HttpStatus.CONFLICT,"CONVERSATION_BUSY");
    }
    private JsonNode snapshot(String session,AuthPrincipal p) {
        var rows=db.queryForList("SELECT turn_id,message FROM light_conversation_turn WHERE session_id=? AND tenant_id=? AND owner_id=? AND status='completed' ORDER BY turn_seq DESC LIMIT 80",session,p.tenantId(),p.userId());
        var selected=JSON.createArrayNode();int size=0;
        for(var row:rows) {
            var item=object("turnId",row.get("turn_id"),"question",row.get("message"));int n=canonical(item).getBytes(StandardCharsets.UTF_8).length;
            if(size+n>24000)break;selected.insert(0,item);size+=n;
        }
        long total=db.queryForObject("SELECT count(*) FROM light_conversation_turn WHERE session_id=? AND tenant_id=? AND owner_id=? AND status='completed'",Long.class,session,p.tenantId(),p.userId());
        return object("sources",selected,"coverage",object("selectedTurns",selected.size(),"totalTurns",total,"partial",selected.size()<total));
    }
    private Map<String,Object> owned(String batch,AuthPrincipal p,boolean lock) {
        var rows=db.queryForList("SELECT *,sources::text AS source_text,coverage::text AS coverage_text FROM personal_memory_organization WHERE batch_id=? AND tenant_id=? AND owner_id=?"+(lock?" FOR UPDATE":""),batch,p.tenantId(),p.userId());
        if(rows.size()!=1)throw error(HttpStatus.NOT_FOUND,"NOT_FOUND");var row=rows.get(0);authorize((String)row.get("session_id"),(String)row.get("project_id"),p);return row;
    }
    private List<JsonNode> existing(String project,AuthPrincipal p) {
        var rows=db.queryForList("SELECT * FROM research_personal_memory WHERE tenant_id=? AND owner_id=? AND (scope='user' OR project_id=?) ORDER BY updated_at DESC LIMIT 1001",p.tenantId(),p.userId(),project);
        if(rows.size()>1000)throw error(HttpStatus.CONFLICT,"MEMORY_LIMIT");
        return rows.stream().map(PersonalMemoryService::record).toList();
    }
    private JsonNode review(JsonNode proposal,List<JsonNode> records) {
        JsonNode match=null;String normalized=MemoryOrganizationRules.normalized(proposal.path("content").asText());
        for(var record:records) {
            if(!proposal.path("scope").equals(record.path("scope"))||!proposal.path("projectId").asText("").equals(record.path("project_id").asText("")))continue;
            if(proposal.path("kind").equals(record.path("kind"))&&MemoryOrganizationRules.normalized(record.path("content").asText()).equals(normalized)){match=record;break;}
            if(record.path("key").asText().equals(proposal.path("key").asText()))match=record;
        }
        String state=match==null?"NEW":(!"ACTIVE".equals(match.path("status").asText())||!proposal.path("kind").equals(match.path("kind")))?"BLOCKED":
            MemoryOrganizationRules.normalized(match.path("content").asText()).equals(normalized)?"DUPLICATE":"CONFLICT";
        return object("review",state,"conflict",match);
    }
    private JsonNode view(Map<String,Object> row,AuthPrincipal p) {
        String id=(String)row.get("batch_id");var records=existing((String)row.get("project_id"),p);var candidates=JSON.createArrayNode();
        for(var c:db.queryForList("SELECT *,proposal::text AS proposal_text FROM personal_memory_candidate WHERE batch_id=? ORDER BY candidate_id",id)) {
            var proposal=(ObjectNode)parse(c.get("proposal_text"));var review=review(proposal,records);
            proposal.put("candidateId",(String)c.get("candidate_id"));proposal.put("state",(String)c.get("state"));proposal.set("review",review.path("review"));proposal.set("conflict",review.path("conflict"));
            proposal.set("savedMemoryId",JSON.valueToTree(c.get("saved_memory_id")));candidates.add(proposal);
        }
        boolean stale=!row.get("source_sha").equals(sha(canonical(snapshot((String)row.get("session_id"),p))));
        var batch=object("batchId",id,"sessionId",row.get("session_id"),"projectId",row.get("project_id"),"status",row.get("status"),"stale",stale,
            "createdAt",PersonalMemoryService.instant(row.get("created_at")).toString(),"coverage",parse(row.get("coverage_text")),"excludedCount",row.get("excluded_count"),"candidates",candidates,
            "usage",object("modelCalls",row.get("model_calls"),"inputTokens",row.get("input_tokens"),"outputTokens",row.get("output_tokens"),"model",row.get("model")));
        return object("schema_version","memory-organization/1","batch",batch,"trusted_as_evidence",false);
    }
    public JsonNode get(String session,String project) {
        var p=users.currentPrincipalRequired();authorize(session,project,p);
        // A lost process/request cannot leave an apparently running paid request forever. Never retry it here.
        db.update("UPDATE personal_memory_organization SET status='FAILED' WHERE tenant_id=? AND owner_id=? AND session_id=? AND status='RUNNING' AND created_at<clock_timestamp()-interval '90 seconds'",p.tenantId(),p.userId(),session);
        var rows=db.queryForList("SELECT batch_id FROM personal_memory_organization WHERE tenant_id=? AND owner_id=? AND session_id=? AND scope_key=? ORDER BY created_at DESC LIMIT 1",p.tenantId(),p.userId(),session,project==null?"__user__":project);
        return rows.isEmpty()?object("schema_version","memory-organization/1","batch",null,"trusted_as_evidence",false):view(owned((String)rows.get(0).get("batch_id"),p,false),p);
    }
    public JsonNode organize(Organize req) {
        if(req==null)throw error(HttpStatus.BAD_REQUEST,"INVALID");var p=users.currentPrincipalRequired();authorize(req.sessionId(),req.projectId(),p);
        var snap=snapshot(req.sessionId(),p);if(snap.path("sources").isEmpty())throw error(HttpStatus.BAD_REQUEST,"EMPTY");
        String hash=sha(canonical(snap));String id="mo-"+UUID.randomUUID();var fresh=new boolean[]{false};
        String batch=tx.execute(s->{memory.lockOwner(p);requireIdle(req.sessionId(),p);
            int n=db.update("INSERT INTO personal_memory_organization(batch_id,tenant_id,owner_id,session_id,project_id,scope_key,source_sha,sources,coverage,status) VALUES (?,?,?,?,?,?,?,?::jsonb,?::jsonb,'RUNNING') ON CONFLICT (tenant_id,owner_id,session_id,scope_key,source_sha) DO NOTHING",
                id,p.tenantId(),p.userId(),req.sessionId(),req.projectId(),req.projectId()==null?"__user__":req.projectId(),hash,canonical(snap.path("sources")),canonical(snap.path("coverage")));
            fresh[0]=n==1;return db.queryForObject("SELECT batch_id FROM personal_memory_organization WHERE tenant_id=? AND owner_id=? AND session_id=? AND scope_key=? AND source_sha=?",String.class,p.tenantId(),p.userId(),req.sessionId(),req.projectId()==null?"__user__":req.projectId(),hash);});
        if(!fresh[0])return view(owned(batch,p,false),p);
        try {
            var records=existing(req.projectId(),p);var input=object("messages",snap.path("sources"),"existing",records.stream().map(r->object("key",r.path("key"),"content",r.path("content"),"status",r.path("status"))).toList());
            if(canonical(input).getBytes(StandardCharsets.UTF_8).length>40000)throw error(HttpStatus.CONFLICT,"INPUT_LIMIT");
            db.update("UPDATE personal_memory_organization SET model_calls=1 WHERE batch_id=?",batch);
            var reply=model.proposeMemory(MemoryOrganizationRules.PROMPT,canonical(input));
            db.update("UPDATE personal_memory_organization SET model=?,input_tokens=?,output_tokens=? WHERE batch_id=?",reply.model(),reply.inputTokens(),reply.outputTokens(),batch);
            if(reply.truncated())throw new IllegalArgumentException("TRUNCATED");
            String text=reply.answer().trim().replaceAll("^```(?:json)?\\s*|\\s*```$","");var doc=parse(text);
            var proposals=MemoryOrganizationRules.validate(doc,snap.path("sources"),req.projectId());
            tx.executeWithoutResult(s->{memory.lockOwner(p);requireIdle(req.sessionId(),p);var row=owned(batch,p,true);
                if(!"RUNNING".equals(row.get("status"))||!hash.equals(sha(canonical(snapshot(req.sessionId(),p)))))throw error(HttpStatus.CONFLICT,"SOURCE_CHANGED");
                for(var proposal:proposals) {
                    // Ignoring an old source survives subsequent organization of that same source.
                    Integer rejected=db.queryForObject("SELECT count(*) FROM personal_memory_candidate c JOIN personal_memory_organization b USING(batch_id) WHERE b.tenant_id=? AND b.owner_id=? AND b.session_id=? AND c.state='REJECTED' AND c.proposal->'source'= ?::jsonb",Integer.class,p.tenantId(),p.userId(),req.sessionId(),canonical(proposal.path("source")));
                    db.update("INSERT INTO personal_memory_candidate(candidate_id,batch_id,proposal,state) VALUES (?,?,?::jsonb,?)","mc-"+UUID.randomUUID(),batch,canonical(proposal),rejected>0?"REJECTED":"PENDING");
                }
                db.update("UPDATE personal_memory_organization SET status='READY',excluded_count=? WHERE batch_id=?",Math.max(0,snap.path("sources").size()-(int)proposals.stream().map(x->x.path("source").path("turnId").asText()).distinct().count()),batch);
            });
        }catch(Exception failure){db.update("UPDATE personal_memory_organization SET status='FAILED' WHERE batch_id=? AND status='RUNNING'",batch);}
        return view(owned(batch,p,false),p);
    }
    public JsonNode decide(String batch,String candidate,Decide req) {
        if(req==null||!Set.of("confirm","reject").contains(Objects.toString(req.action(),"")))throw error(HttpStatus.BAD_REQUEST,"INVALID");
        var p=users.currentPrincipalRequired();return tx.execute(s->{memory.lockOwner(p);var row=owned(batch,p,true);
            var found=db.queryForList("SELECT *,proposal::text AS proposal_text FROM personal_memory_candidate WHERE candidate_id=? AND batch_id=? FOR UPDATE",candidate,batch);
            if(found.size()!=1)throw error(HttpStatus.NOT_FOUND,"NOT_FOUND");var c=found.get(0);String decision=sha(canonical(object("action",req.action(),"expectedMemoryId",req.expectedMemoryId(),"expectedRevision",req.expectedRevision())));
            if(!"PENDING".equals(c.get("state"))) {
                if(decision.equals(c.get("decision_hash"))||"reject".equals(req.action())&&"REJECTED".equals(c.get("state")))return view(row,p);
                throw error(HttpStatus.CONFLICT,"DECIDED");
            }
            var proposal=parse(c.get("proposal_text"));String saved=null;
            if("confirm".equals(req.action())) {
                requireIdle((String)row.get("session_id"),p);
                if(!"READY".equals(row.get("status"))||!row.get("source_sha").equals(sha(canonical(snapshot((String)row.get("session_id"),p)))))throw error(HttpStatus.CONFLICT,"SOURCE_CHANGED");
                var review=review(proposal,existing((String)row.get("project_id"),p));var conflict=review.path("conflict");
                if("BLOCKED".equals(review.path("review").asText()))throw error(HttpStatus.CONFLICT,"BLOCKED");
                if(!Objects.equals(req.expectedMemoryId(),conflict.isNull()?null:conflict.path("memory_id").asText())||!Objects.equals(req.expectedRevision(),conflict.isNull()?null:conflict.path("revision").asLong()))throw error(HttpStatus.CONFLICT,"REVIEW_CHANGED");
                if(conflict.isNull())saved=memory.create(new PersonalMemoryService.Create(proposal.path("kind").asText(),proposal.path("scope").asText(),proposal.path("projectId").asText(null),proposal.path("key").asText(),proposal.path("content").asText(),null)).path("memory_id").asText();
                else {
                    saved=conflict.path("memory_id").asText();
                    if("CONFLICT".equals(review.path("review").asText()))memory.update(saved,new PersonalMemoryService.Update(conflict.path("revision").asLong(),proposal.path("content").asText(),conflict.path("expires_at").isNull()?null:java.time.Instant.parse(conflict.path("expires_at").asText())));
                }
            }
            db.update("UPDATE personal_memory_candidate SET state=?,saved_memory_id=?,decision_hash=?,decided_at=clock_timestamp() WHERE candidate_id=?","confirm".equals(req.action())?"CONFIRMED":"REJECTED",saved,decision,candidate);
            return view(row,p);
        });
    }
}
