package com.deepresearch.workflow;

import com.deepresearch.security.AuthPrincipal;
import com.deepresearch.service.UserContextService;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.server.ResponseStatusException;
import org.springframework.http.HttpStatus;
import org.springframework.dao.DuplicateKeyException;
import java.nio.charset.StandardCharsets;
import java.text.Normalizer;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.util.*;
import static com.deepresearch.evidence.EvidenceJson.*;
import static com.deepresearch.workflow.ResearchProgressSelectionDtos.*;

/** Explicit preferences and project constraints; not verified evidence or authority. */
@Service
public class PersonalMemoryService {
    static final int LIMIT_BYTES=8192, MAX_SELECTED=8;
    private static final Set<String> KINDS=Set.of("preference","constraint","project_fact","decision");
    private final JdbcTemplate db;
    private final UserContextService users;
    private final ResearchProgressRepository progress;
    public PersonalMemoryService(JdbcTemplate db,UserContextService users,ResearchProgressRepository progress) {
        this.db=db;this.users=users;this.progress=progress;
    }
    void lockOwner(AuthPrincipal p) {
        db.query("SELECT pg_advisory_xact_lock(hashtext(?),hashtext(?))",rs->{return null;},p.tenantId(),p.userId());
    }
    public record Create(String kind,String scope,String projectId,String key,String content,Instant expiresAt) {}
    public record Update(long revision,String content,Instant expiresAt) {}
    public record Revision(long revision) {}
    private static ResponseStatusException invalid(){return new ResponseStatusException(HttpStatus.BAD_REQUEST,"PERSONAL_MEMORY_INVALID");}
    private static ResponseStatusException conflict(){return new ResponseStatusException(HttpStatus.CONFLICT,"PERSONAL_MEMORY_REVISION_CONFLICT");}
    static String text(String value,int max) {
        if(value==null || value.isBlank() || value.codePointCount(0,value.length())>max
            || value.codePoints().anyMatch(c->Character.isISOControl(c)&&c!='\n'&&c!='\t')) throw invalid();
        return value.trim();
    }
    static String key(String value){return text(Normalizer.normalize(text(value,80),Normalizer.Form.NFKC).toLowerCase(Locale.ROOT),80);}
    private AuthPrincipal principal(){return users.currentPrincipalRequired();}
    private void project(String id,AuthPrincipal p){if(id!=null)progress.requireProject(id,p);}
    static Instant instant(Object value) {
        if(value instanceof java.sql.Timestamp timestamp)return timestamp.toInstant();
        if(value instanceof OffsetDateTime offset)return offset.toInstant();
        if(value instanceof Instant time)return time;
        throw new IllegalStateException("Unsupported memory timestamp type");
    }
    static JsonNode record(Map<String,Object> row) {
        Instant expiry=row.get("expires_at")==null?null:instant(row.get("expires_at"));
        return object("memory_id",row.get("memory_id"),"revision",row.get("revision"),"kind",row.get("kind"),
            "scope",row.get("scope"),"project_id",row.get("project_id"),"key",row.get("memory_key"),
            "content",row.get("content"),"source_kind","user","updated_at",instant(row.get("updated_at")).toString(),
            "expires_at",expiry==null?null:expiry.toString(),"status",Boolean.TRUE.equals(row.get("archived"))?"ARCHIVED":
                expiry!=null&&!expiry.isAfter(Instant.now())?"EXPIRED":"ACTIVE");
    }
    private Map<String,Object> owned(String id,AuthPrincipal p,boolean lock) {
        var rows=db.queryForList("SELECT * FROM research_personal_memory WHERE memory_id=? AND tenant_id=? AND owner_id=?"+(lock?" FOR UPDATE":""),id,p.tenantId(),p.userId());
        if(rows.size()!=1)throw new ResponseStatusException(HttpStatus.NOT_FOUND,"PERSONAL_MEMORY_NOT_FOUND");
        var row=rows.get(0);project((String)row.get("project_id"),p);return row;
    }
    private JsonNode saveRevision(String id,AuthPrincipal p) {
        var view=record(owned(id,p,false));
        db.update("INSERT INTO research_personal_memory_revision(memory_id,revision,record) VALUES (?,?,?::jsonb)",id,view.path("revision").asLong(),canonical(view));
        return view;
    }
    @Transactional
    public JsonNode create(Create req) {
        var p=principal();lockOwner(p);if(req==null||req.kind()==null||req.scope()==null||!KINDS.contains(req.kind())||!Set.of("user","project").contains(req.scope()))throw invalid();
        if(req.scope().equals("project")&&(req.projectId()==null||req.projectId().isBlank())||req.scope().equals("user")&&req.projectId()!=null)throw invalid();
        project(req.projectId(),p);String id="pm-"+UUID.randomUUID();
        try {db.update("""
            INSERT INTO research_personal_memory(memory_id,tenant_id,owner_id,project_id,scope,scope_key,kind,memory_key,content,expires_at)
            VALUES (?,?,?,?,?,?,?,?,?,?)
            """,id,p.tenantId(),p.userId(),req.projectId(),req.scope(),req.projectId()==null?"__user__":req.projectId(),req.kind(),key(req.key()),text(req.content(),1600),req.expiresAt()==null?null:OffsetDateTime.ofInstant(req.expiresAt(),java.time.ZoneOffset.UTC));}
        catch(DuplicateKeyException duplicate){throw conflict();}
        return saveRevision(id,p);
    }
    @Transactional(readOnly=true)
    public JsonNode list(String projectId,String query,boolean includeArchived) {
        var p=principal();project(projectId,p);
        if(query!=null&&query.codePointCount(0,query.length())>200)throw invalid();
        String q=query==null?"":query.toLowerCase(Locale.ROOT).trim();
        var rows=db.queryForList("""
            SELECT * FROM research_personal_memory WHERE tenant_id=? AND owner_id=?
              AND (scope='user' OR project_id=?) AND (? OR NOT archived)
              AND (?='' OR strpos(lower(memory_key||' '||content),?)>0)
            ORDER BY updated_at DESC,memory_id LIMIT 200
            """,p.tenantId(),p.userId(),projectId,includeArchived,q,q);
        return object("schema_version","personal-memory-view/1","items",rows.stream().map(PersonalMemoryService::record).toList(),"limit",200,"trusted_as_evidence",false);
    }
    @Transactional
    public JsonNode update(String id,Update req) {
        var p=principal();lockOwner(p);var row=owned(id,p,true);
        if(req==null||req.revision()!=((Number)row.get("revision")).longValue())throw conflict();
        db.update("UPDATE research_personal_memory SET content=?,expires_at=?,revision=revision+1,updated_at=clock_timestamp() WHERE memory_id=?",
            text(req.content(),1600),req.expiresAt()==null?null:OffsetDateTime.ofInstant(req.expiresAt(),java.time.ZoneOffset.UTC),id);
        return saveRevision(id,p);
    }
    @Transactional
    public JsonNode archive(String id,long revision,boolean archive) {
        var p=principal();lockOwner(p);var row=owned(id,p,true);
        if(revision!=((Number)row.get("revision")).longValue())throw conflict();
        if(Boolean.TRUE.equals(row.get("archived"))==archive)return record(row);
        db.update("UPDATE research_personal_memory SET archived=?,revision=revision+1,updated_at=clock_timestamp() WHERE memory_id=?",archive,id);
        return saveRevision(id,p);
    }
    @Transactional(readOnly=true)
    public JsonNode history(String id) {
        var p=principal();owned(id,p,false);
        var rows=db.query("SELECT record::text FROM research_personal_memory_revision WHERE memory_id=? ORDER BY revision DESC LIMIT 100",
            (rs,n)->parse(rs.getString(1)),id);
        return object("memory_id",id,"items",rows,"limit",100);
    }
    JsonNode freeze(String projectId,String question,AuthPrincipal p) {
        project(projectId,p);
        var parameters=new ArrayList<Object>(Arrays.asList(p.tenantId(),p.userId(),projectId));
        var matches=new ArrayList<String>();
        for(String term:LearningNoteText.terms(question).stream().limit(24).toList()) {
            matches.add("lower(memory_key||' '||content) LIKE ? ESCAPE '!'");
            parameters.add("%"+term.replace("!","!!").replace("_","!_").replace("%","!%")+"%");
        }
        String relevant=matches.isEmpty()?"false":"("+String.join(" OR ",matches)+")";
        var rows=db.queryForList("""
            WITH eligible AS (SELECT *,
            """+PersonalMemoryPriority.sqlDimension()+" AS priority_dimension FROM research_personal_memory WHERE tenant_id=? AND owner_id=? AND NOT archived\n"
            +"""
              AND (expires_at IS NULL OR expires_at>clock_timestamp()) AND (scope='user' OR project_id=?)
            """+" AND (kind IN ('constraint','preference') OR "+relevant+")"
            +"), ranked AS (SELECT *,row_number() OVER (PARTITION BY priority_dimension ORDER BY CASE WHEN scope='project' THEN 0 ELSE 1 END,updated_at DESC,memory_id) AS dimension_rank FROM eligible)"
            +" SELECT * FROM ranked ORDER BY CASE WHEN priority_dimension>=0 AND dimension_rank=1 THEN 0 ELSE 1 END,priority_dimension,"
            +"CASE kind WHEN 'constraint' THEN 0 WHEN 'preference' THEN 1 ELSE 2 END,"
            +"CASE WHEN scope='project' THEN 0 ELSE 1 END,updated_at DESC,memory_id LIMIT 200",parameters.toArray());
        // Explicit preferences/constraints apply across questions; facts/decisions require relevance.
        var candidates=rows.stream().filter(row->Set.of("preference","constraint").contains(row.get("kind"))
            ||LearningNoteText.score(question,row.get("memory_key")+" "+row.get("content"))>2).toList();
        var envelope=object("schema_version","personal-memory-context/1","trusted_as_evidence",false,"records",List.of());
        var records=(com.fasterxml.jackson.databind.node.ArrayNode)envelope.path("records");
        for(var row:PersonalMemoryPriority.order(candidates,question)) {
            if(records.size()>=MAX_SELECTED)break;
            ObjectNode item=(ObjectNode)record(row);item.remove("status");records.add(item);
            if(bytes(envelope)>LIMIT_BYTES)records.remove(records.size()-1);
        }
        return envelope;
    }
    private boolean accessible(JsonNode envelope,String projectId,AuthPrincipal p) {
        if(!envelope.isObject()||envelope.size()!=3||!"personal-memory-context/1".equals(envelope.path("schema_version").asText())
            ||!envelope.path("trusted_as_evidence").isBoolean()||envelope.path("trusted_as_evidence").asBoolean()||!envelope.path("records").isArray()
            ||envelope.path("records").size()>MAX_SELECTED||bytes(envelope)>LIMIT_BYTES)return false;
        var seen=new HashSet<String>();
        for(var item:envelope.path("records")) {
            try {
                if(!seen.add(item.path("memory_id").asText()))return false;
                var row=owned(item.path("memory_id").asText(),p,false);
                if(Boolean.TRUE.equals(row.get("archived"))||row.get("project_id")!=null&&!projectId.equals(row.get("project_id")))return false;
                var current=(ObjectNode)record(row);if(!"ACTIVE".equals(current.path("status").asText()))return false;
                current.remove("status");if(!canonical(current).equals(canonical(item)))return false;
            } catch(ResponseStatusException denied){return false;}
        }
        return true;
    }
    @Transactional
    public ValidationResult validate(ValidationRequest req) {
        if(req==null||req.runId()==null||req.claimToken()==null||req.projectionSha256()==null)throw memoryFailure("INVALID");
        var rows=db.queryForList("""
            SELECT a.project_id,a.tenant_id,a.owner_id,w.context_snapshot::text AS context,w.session_id FROM agent_workflow_run w
            JOIN agent_research_run a USING(run_id) JOIN research_project p ON p.project_id=a.project_id AND p.tenant_id=a.tenant_id AND p.owner_id=a.owner_id
            JOIN agent_session s ON s.session_id=w.session_id AND s.user_id=w.user_id
            WHERE w.run_id=? AND w.user_id=a.tenant_id||':'||a.owner_id FOR SHARE OF w
            """,req.runId());
        if(rows.size()!=1)throw memoryFailure("NOT_FOUND");var row=rows.get(0);String project=(String)row.get("project_id");
        var p=new AuthPrincipal((String)row.get("tenant_id"),(String)row.get("owner_id"),List.of());
        var context=parse((String)row.get("context"));var envelope=context.path("personal_memory");var binding=context.path("personal_memory_binding");
        String hash=sha(canonical(envelope));
        if(!hash.equals(req.projectionSha256())||!hash.equals(binding.path("projection_sha256").asText())
            ||!project.equals(binding.path("project_id").asText())||bytes(envelope)!=binding.path("canonical_bytes").asInt())throw memoryFailure("INVALID");
        if(!accessible(envelope,project,p))throw memoryFailure("REVOKED");
        var times=db.query("""
            SELECT clock_timestamp() AS checked_at FROM agent_workflow_run w
            JOIN agent_workflow_grant g ON g.run_id=w.run_id AND g.grant_id=w.grant_id AND g.subject=w.user_id
            WHERE w.run_id=? AND w.claim_token=? AND w.lease_until>clock_timestamp() AND w.deadline_at>clock_timestamp()
              AND g.expires_at>clock_timestamp() AND g.revoked_at IS NULL AND NOT w.cancel_requested
              AND w.status IN ('QUEUED','PLANNING','WORKING','REVIEWING','SYNTHESIZING')
            """,(rs,n)->rs.getObject("checked_at",OffsetDateTime.class).toInstant(),req.runId(),req.claimToken());
        if(times.size()!=1)throw memoryFailure("CLAIM_INVALID");return new ValidationResult(project,hash,times.get(0));
    }
    @Transactional(readOnly=true)
    public JsonNode used(String run) {
        var p=principal();String project=progress.projectForRun(run,p);
        var context=parse(db.queryForObject("SELECT context_snapshot::text FROM agent_workflow_run WHERE run_id=?",String.class,run));
        var envelope=context.path("personal_memory");String hash=context.path("personal_memory_binding").path("projection_sha256").asText();
        boolean available=context.has("personal_memory")&&hash.equals(sha(canonical(envelope)))
            &&project.equals(context.path("personal_memory_binding").path("project_id").asText())
            &&bytes(envelope)==context.path("personal_memory_binding").path("canonical_bytes").asInt()
            &&accessible(envelope,project,p);
        Integer count=hash.isBlank()?0:db.queryForObject("SELECT count(*) FROM agent_research_operation WHERE run_id=? AND kind='MODEL' AND purpose='DECISION' AND status='SETTLED' AND safe_result->'request_binding'->>'personal_memory_sha256'=?",Integer.class,run,hash);
        String status=!context.has("personal_memory")?(context.path("personal_memory_enabled").asBoolean(true)?"EMPTY":"DISABLED"):
            !available?"UNAVAILABLE":envelope.path("records").isEmpty()?"EMPTY":count!=null&&count>0?"USED":"SELECTED";
        return object("schema_version","personal-memory-use/1","run_id",run,"project_id",project,"status",status,
            "planner_input_recorded",available&&count!=null&&count>0,"records",available?envelope.path("records"):List.of(),
            "trusted_as_evidence",false,"message",status.equals("UNAVAILABLE")?"记忆已修改、归档或过期，请重新开始研究。":"偏好与约束仅用于理解需求；实际输入记录不代表事实已核验。");
    }
    static int bytes(JsonNode n){return canonical(n).getBytes(StandardCharsets.UTF_8).length;}
    private static JsonNode parse(String value){try{return JSON.readTree(value);}catch(Exception e){throw memoryFailure("INVALID");}}
    private static ResearchMemoryException memoryFailure(String code){return new ResearchMemoryException("RESEARCH_MEMORY_"+code,!code.equals("CLAIM_INVALID"));}
}
