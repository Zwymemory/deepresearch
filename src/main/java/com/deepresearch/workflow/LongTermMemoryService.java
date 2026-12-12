package com.deepresearch.workflow;

import com.deepresearch.security.AuthPrincipal;
import com.deepresearch.service.UserContextService;
import com.fasterxml.jackson.databind.JsonNode;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import static com.deepresearch.evidence.EvidenceJson.*;
import static com.deepresearch.workflow.LongTermMemoryDtos.*;
import static com.deepresearch.workflow.ResearchProgressSelectionDtos.*;

/** Project research material recall; descriptors/pages never create factual Evidence. */
@Service
public class LongTermMemoryService {
    public static final String POLICY="long-term-memory/1", VERSION="long-term-memory-context/1";
    public static final int MAX_RECORDS=4, LIMIT_BYTES=8192, MAX_PAGE=1400;
    private static final Set<String> RECORD_FIELDS=Set.of("entry_id","index_revision","source_kind",
        "source_run_id","source_id","source_version","original_sha256","original_codepoints",
        "topic","version_key","preview","cautions");
    private final LongTermMemoryRepository repository;
    private final UserContextService users;
    private final JdbcTemplate db;
    @Autowired(required=false) private LongTermMemoryRagflowCandidates ragflow;
    public LongTermMemoryService(LongTermMemoryRepository repository,UserContextService users,JdbcTemplate db) {
        this.repository=repository;this.users=users;this.db=db;
    }
    private record OwnedRun(String run,String project,AuthPrincipal principal,JsonNode context) {}
    record Material(LongTermMemoryRepository.Entry entry,LongTermMemoryRepository.Source source) {}
    private static ResearchMemoryException failure(String suffix) {
        return new ResearchMemoryException("RESEARCH_MEMORY_"+suffix,!"CLAIM_INVALID".equals(suffix));
    }
    static int bytes(JsonNode value) { return canonical(value).getBytes(StandardCharsets.UTF_8).length; }
    private static boolean exact(JsonNode value,Set<String> fields) {
        if(!value.isObject()||value.size()!=fields.size())return false;
        var actual=new HashSet<String>();value.fieldNames().forEachRemaining(actual::add);return actual.equals(fields);
    }
    private static boolean hash(String text) {return text!=null&&text.matches("[a-f0-9]{64}");}
    private static String bounded(String text,int max,boolean optional) {
        if(text==null || text.isBlank()) {if(optional)return null;throw failure("INVALID");}
        if(text.codePointCount(0,text.length())>max || text.codePoints().anyMatch(c->Character.isISOControl(c)&&c!='\n'&&c!='\t'))throw failure("INVALID");
        return text;
    }
    private static JsonNode parse(String value) {
        try{return JSON.readTree(value);}catch(Exception invalid){throw failure("INVALID");}
    }
    private static int limit(Integer requested) {
        int limit=requested==null?MAX_RECORDS:requested;if(limit<1||limit>10)throw failure("INVALID");return limit;
    }
    private static JsonNode selection(int max,String mode,String reason,int omitted,boolean scanTruncated) {
        return object("method","local-source-index/1","candidate_limit",LongTermMemoryRepository.CANDIDATE_LIMIT,
            "max_records",max,"limit_bytes",LIMIT_BYTES,"mode",mode,"degraded_reason",reason,"omitted",omitted,
            "scan_truncated",scanTruncated);
    }
    private static JsonNode envelope(String schema,String project,List<JsonNode> records,JsonNode selection) {
        return object("schema_version",schema,"trusted_as_evidence",false,"project_id",project,
            "records",records,"selection",selection);
    }
    private List<Material> select(String project,AuthPrincipal p,Search request,int queryLimit) {
        repository.requireProject(project,p);
        String query=bounded(request.query(),queryLimit,false),topic=bounded(request.topic(),160,true),version=bounded(request.version(),160,true);
        var result=new ArrayList<Material>();var seen=new HashSet<String>();
        for(var hit:repository.query(project,p,query,topic,version)) {
            var entry=repository.find(project,p,hit.entry().id());
            var source=repository.current(project,p,entry);
            if(source==null || entry.revision()!=hit.entry().revision() || !seen.add(source.originalSha()))continue;
            result.add(new Material(entry,source));
        }
        return result;
    }
    private static JsonNode fit(String schema,String project,List<Material> materials,int max,int omitted,boolean scanTruncated,String mode,String reason) {
        var records=new ArrayList<JsonNode>();int skipped=omitted;
        for(var material:materials) {
            if(records.size()>=max){skipped++;continue;}
            records.add(material.source().descriptor(material.entry().revision()));
            // Reserve room for counters; no original is truncated to fit a prompt.
            if(bytes(envelope(schema,project,records,selection(max,mode,reason,skipped,scanTruncated)))>LIMIT_BYTES-128) {
                records.remove(records.size()-1);skipped++;
            }
        }
        return envelope(schema,project,records,selection(max,mode,reason,skipped,scanTruncated));
    }
    @Transactional
    public JsonNode search(String project,Search request) {
        if(request==null)throw failure("INVALID");var p=users.currentPrincipalRequired();
        repository.requireProject(project,p);int max=limit(request.limit());
        bounded(request.query(),500,false);bounded(request.topic(),160,true);bounded(request.version(),160,true);
        boolean scanTruncated=repository.refresh(project,p);
        return fit("long-term-memory-search/1",project,select(project,p,request,500),max,0,scanTruncated,"local_only","RAGFLOW_DISABLED");
    }
    /** Called once inside run creation; local SQL only, never provider transport. */
    @Transactional
    public Projection freeze(String project,String question,AuthPrincipal p) {
        // AgentCreateRequest @Size(max=4000) is the existing public create limit.
        // Unlike manual search, an internal freeze must not discard its tail.
        bounded(question,4000,false);repository.requireProject(project,p);
        boolean scanTruncated=repository.refresh(project,p);
        var request=new Search(question,null,null,MAX_RECORDS);
        var context=fit(VERSION,project,select(project,p,request,4000),MAX_RECORDS,0,scanTruncated,"local_only","RAGFLOW_DISABLED");
        return new Projection(context,object("project_id",project,"projection_sha256",sha(canonical(context)),
            "canonical_bytes",bytes(context),"policy",POLICY));
    }
    static boolean validContext(JsonNode context,String project) {
        if(!exact(context,Set.of("schema_version","trusted_as_evidence","project_id","records","selection"))
            || !VERSION.equals(context.path("schema_version").asText())
            || !context.path("trusted_as_evidence").isBoolean() || context.path("trusted_as_evidence").asBoolean()
            || !project.equals(context.path("project_id").asText()) || !context.path("records").isArray()
            || context.path("records").size()>MAX_RECORDS || bytes(context)>LIMIT_BYTES)return false;
        var selection=context.path("selection");
        if(!exact(selection,Set.of("method","candidate_limit","max_records","limit_bytes","mode","degraded_reason","omitted","scan_truncated"))
            || !"local-source-index/1".equals(selection.path("method").asText())
            || !selection.path("candidate_limit").isIntegralNumber() || selection.path("candidate_limit").asInt()!=LongTermMemoryRepository.CANDIDATE_LIMIT
            || !selection.path("max_records").isIntegralNumber() || selection.path("max_records").asInt()!=MAX_RECORDS
            || !selection.path("limit_bytes").isIntegralNumber() || selection.path("limit_bytes").asInt()!=LIMIT_BYTES
            || !"local_only".equals(selection.path("mode").asText())
            || !"RAGFLOW_DISABLED".equals(selection.path("degraded_reason").asText())
            || !selection.path("omitted").isIntegralNumber() || !selection.path("omitted").canConvertToInt() || selection.path("omitted").asInt()<0
            || !selection.path("scan_truncated").isBoolean())return false;
        var ids=new HashSet<String>();
        for(var row:context.path("records")) {
            if(!exact(row,RECORD_FIELDS) || !row.path("entry_id").asText().matches("lmi-[a-f0-9]{40}")
                || !ids.add(row.path("entry_id").asText()) || !row.path("index_revision").isIntegralNumber()
                || !row.path("index_revision").canConvertToLong() || row.path("index_revision").asLong()<1
                || !Set.of("progress","evidence").contains(row.path("source_kind").asText())
                || !row.path("source_run_id").isTextual() || row.path("source_run_id").asText().isBlank()
                || !row.path("source_id").isTextual() || row.path("source_id").asText().isBlank()
                || !hash(row.path("source_version").asText()) || !hash(row.path("original_sha256").asText())
                || !row.path("original_codepoints").isIntegralNumber() || !row.path("original_codepoints").canConvertToInt()
                || row.path("original_codepoints").asInt()<1 || !row.path("topic").isTextual()
                || row.path("topic").asText().codePointCount(0,row.path("topic").asText().length())>160
                || !row.path("version_key").isTextual() || !row.path("preview").isTextual()
                || row.path("preview").asText().codePointCount(0,row.path("preview").asText().length())>256
                || !row.path("cautions").equals(JSON.valueToTree(List.of("REVERIFY_BEFORE_USE","HISTORICAL_SOURCE","NOT_INDEPENDENT_EVIDENCE"))))return false;
        }
        return true;
    }
    private OwnedRun owned(ValidationRequest request) {
        if(request==null||request.runId()==null||request.claimToken()==null||!hash(request.projectionSha256()))throw failure("INVALID");
        var rows=db.queryForList("""
            SELECT a.project_id,a.tenant_id,a.owner_id,w.context_snapshot::text AS context FROM agent_workflow_run w
            JOIN agent_research_run a USING(run_id)
            JOIN research_project p ON p.project_id=a.project_id AND p.tenant_id=a.tenant_id AND p.owner_id=a.owner_id
            JOIN agent_session s ON s.session_id=w.session_id AND s.user_id=w.user_id
            WHERE w.run_id=? AND w.user_id=a.tenant_id||':'||a.owner_id FOR SHARE OF w
            """,request.runId());
        if(rows.size()!=1)throw failure("NOT_FOUND");var row=rows.get(0);
        return new OwnedRun(request.runId(),row.get("project_id").toString(),new AuthPrincipal(
            row.get("tenant_id").toString(),row.get("owner_id").toString(),List.of()),parse(row.get("context").toString()));
    }
    private Instant live(OwnedRun run,ValidationRequest request) {
        // Only the target run's execution grant is live. Historical grants are never reused.
        var times=db.query("""
            SELECT clock_timestamp() AS checked_at FROM agent_workflow_run w
            JOIN agent_workflow_grant g ON g.run_id=w.run_id AND g.grant_id=w.grant_id AND g.subject=w.user_id
            WHERE w.run_id=? AND w.claim_token=? AND w.user_id=? AND w.lease_until>clock_timestamp()
              AND w.deadline_at>clock_timestamp() AND NOT w.cancel_requested
              AND g.expires_at>clock_timestamp() AND g.revoked_at IS NULL
              AND 'run_verification'=ANY(w.requested_scopes) AND 'run_verification'=ANY(g.scopes)
              AND w.status IN ('QUEUED','PLANNING','WORKING','REVIEWING','SYNTHESIZING')
            """,(rs,n)->rs.getObject("checked_at",OffsetDateTime.class).toInstant(),run.run(),request.claimToken(),run.principal().storageUserId());
        if(times.size()!=1)throw failure("CLAIM_INVALID");return times.get(0);
    }
    private List<Material> available(OwnedRun run,String requestedHash) {
        JsonNode snapshot=run.context(),context=snapshot.path("long_term_memory"),binding=snapshot.path("long_term_memory_binding");
        if(!snapshot.path("personal_memory_enabled").asBoolean(false)
            || !POLICY.equals(snapshot.path("code_workspace_binding").path("long_term_memory_policy").asText())
            || !validContext(context,run.project())
            || !exact(binding,Set.of("project_id","projection_sha256","canonical_bytes","policy"))
            || !run.project().equals(binding.path("project_id").asText()) || !POLICY.equals(binding.path("policy").asText())
            || !sha(canonical(context)).equals(requestedHash) || !requestedHash.equals(binding.path("projection_sha256").asText())
            || !binding.path("canonical_bytes").isIntegralNumber() || binding.path("canonical_bytes").asInt()!=bytes(context))throw failure("INVALID");
        repository.requireProject(run.project(),run.principal());
        var materials=new ArrayList<Material>();
        for(var record:context.path("records")) {
            var entry=repository.find(run.project(),run.principal(),record.path("entry_id").asText());
            var source=repository.current(run.project(),run.principal(),entry);
            if(source==null || !canonical(source.descriptor(entry.revision())).equals(canonical(record)))throw failure("REVOKED");
            materials.add(new Material(entry,source));
        }
        return materials;
    }
    @Transactional
    public ValidationResult validate(ValidationRequest request) {
        OwnedRun run=owned(request);live(run,request);available(run,request.projectionSha256());
        return new ValidationResult(run.project(),request.projectionSha256(),live(run,request));
    }
    @Transactional
    public JsonNode read(Read request) {
        if(request==null||request.entryId()==null||request.indexRevision()==null||request.indexRevision()<1
            || !hash(request.sourceVersion())||!hash(request.originalSha256())||request.start()==null||request.end()==null)throw failure("INVALID");
        var validation=new ValidationRequest(request.runId(),request.claimToken(),request.projectionSha256());
        OwnedRun run=owned(validation);live(run,validation);
        Material material=available(run,request.projectionSha256()).stream().filter(m->m.entry().id().equals(request.entryId())).findFirst().orElseThrow(()->failure("REVOKED"));
        var source=material.source();
        if(material.entry().revision()!=request.indexRevision() || !source.version().equals(request.sourceVersion())
            || !source.originalSha().equals(request.originalSha256()))throw failure("REVOKED");
        int start=request.start(),end=request.end(),total=source.codepoints();
        if(start<0||start>=end||end>total||end-start>MAX_PAGE)throw failure("INVALID");
        String original=source.original(),text=original.substring(original.offsetByCodePoints(0,start),original.offsetByCodePoints(0,end));
        var page=object("schema_version","long-term-memory-page/1","trusted_as_evidence",false,
            "entry_id",source.entryId(),"index_revision",material.entry().revision(),"source_kind",source.kind(),
            "source_run_id",source.runId(),"source_id",source.sourceId(),"source_version",source.version(),
            "original_sha256",source.originalSha(),"page_sha256",sha(text),"offset_unit","unicode_codepoint",
            "start",start,"end",end,"total_codepoints",total,"text",text);
        // Re-resolve native sources and live authority after materializing the page.
        available(run,request.projectionSha256());live(run,validation);return page;
    }
    @Transactional
    public JsonNode query(Query request) {
        if(request==null)throw failure("INVALID");
        String question=bounded(request.query(),500,false),topic=bounded(request.topic(),160,true),version=bounded(request.version(),160,true);
        int max=limit(request.limit());var validation=new ValidationRequest(request.runId(),request.claimToken(),request.projectionSha256());
        OwnedRun run=owned(validation);live(run,validation);
        var materials=new ArrayList<>(available(run,request.projectionSha256()).stream()
            .filter(m->LearningNoteText.score(question,m.source().searchText())>0)
            .filter(m->topic==null||m.source().topic().toLowerCase(java.util.Locale.ROOT).contains(topic.toLowerCase(java.util.Locale.ROOT)))
            .filter(m->version==null||version.equals(m.source().versionKey())||version.equals(m.source().version())).toList());
        materials.sort(java.util.Comparator.comparingInt((Material m)->LearningNoteText.score(question,m.source().searchText())).reversed());
        String mode="local_only",reason="RAGFLOW_DISABLED";
        if(Boolean.TRUE.equals(request.ragflowCandidates())&&ragflow!=null) {
            var ranked=ragflow.rank(question,materials);materials=new ArrayList<>(ranked.materials());mode=ranked.mode();reason=ranked.reason();
        }
        var checked=available(run,request.projectionSha256());
        if("local_with_ragflow_candidates".equals(mode)) {
            var before=new java.util.HashMap<String,JsonNode>();for(var material:materials)before.put(material.entry().id(),material.source().remote());
            if(checked.stream().anyMatch(m->before.containsKey(m.entry().id())&&!java.util.Objects.equals(before.get(m.entry().id()),m.source().remote()))) {
                mode="local_only";reason="RAGFLOW_VERSION_CHANGED";
                materials=new ArrayList<>(checked.stream().filter(m->before.containsKey(m.entry().id())).toList());
                materials.sort(java.util.Comparator.comparingInt((Material m)->LearningNoteText.score(question,m.source().searchText())).reversed());
            }
        }
        var result=fit("long-term-memory-search/1",run.project(),materials,max,0,
            run.context().path("long_term_memory").path("selection").path("scan_truncated").asBoolean(),mode,reason);
        live(run,validation);return result;
    }
    @Transactional
    public JsonNode forget(String project,String id,long revision) {
        if(revision<1)throw failure("INVALID");var p=users.currentPrincipalRequired();repository.requireProject(project,p);
        var entry=repository.find(project,p,id);if(entry==null)throw failure("NOT_FOUND");
        if(entry.forgotten()&&entry.revision()==revision+1)return object("entry_id",id,"index_revision",entry.revision(),"forgotten",true);
        if(!repository.forget(project,p,id,revision))throw failure("REVOKED");
        return object("entry_id",id,"index_revision",revision+1,"forgotten",true);
    }
}
