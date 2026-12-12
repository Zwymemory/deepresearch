package com.deepresearch.workflow;

import com.deepresearch.security.AuthPrincipal;
import com.fasterxml.jackson.databind.JsonNode;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.TreeSet;
import java.util.regex.Pattern;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Repository;
import static com.deepresearch.evidence.EvidenceJson.*;

/** Derived retrieval only. Every descriptor/read re-resolves its native owned source. */
@Repository
public class LongTermMemoryRepository {
    static final int SOURCE_LIMIT=5000, CANDIDATE_LIMIT=200;
    private static final String TERMINAL="('SUCCEEDED','INSUFFICIENT_EVIDENCE','FAILED','CANCELLED','TIMED_OUT','BUDGET_EXCEEDED')";
    private final JdbcTemplate db;
    private final ResearchProgressRepository progress;
    public LongTermMemoryRepository(JdbcTemplate db, ResearchProgressRepository progress) {
        this.db=db; this.progress=progress;
    }
    record Source(String entryId, String kind, String runId, String sourceId,
                  String version, String fingerprint, String original, String topic, String searchText,
                  String versionKey, JsonNode remote) {
        Source { remote=remote==null?null:remote.deepCopy(); }
        @Override public JsonNode remote() { return remote==null?null:remote.deepCopy(); }
        String originalSha() { return sha(original); }
        int codepoints() { return original.codePointCount(0,original.length()); }
        JsonNode descriptor(long indexRevision) {
            return object("entry_id",entryId,"index_revision",indexRevision,"source_kind",kind,
                "source_run_id",runId,"source_id",sourceId,"source_version",version,
                "original_sha256",originalSha(),"original_codepoints",codepoints(),"topic",topic,
                "version_key",versionKey,"preview",prefix(original,256),
                "cautions",List.of("REVERIFY_BEFORE_USE","HISTORICAL_SOURCE","NOT_INDEPENDENT_EVIDENCE"));
        }
    }
    record Entry(String id, String kind, String runId, String sourceId, String version,
                 String originalSha, int codepoints, long revision, boolean forgotten) {}
    record Hit(Entry entry, int score) {}

    void requireProject(String project, AuthPrincipal p) { progress.requireProject(project,p); }
    static String entryId(AuthPrincipal p,String project,String kind,String run,String source) {
        return "lmi-"+sha(canonical(object("tenant",p.tenantId(),"owner",p.userId(),"project",project,
            "kind",kind,"run",run,"source",source))).substring(0,40);
    }
    static String prefix(String value,int points) {
        return value.codePointCount(0,value.length())<=points?value:
            value.substring(0,value.offsetByCodePoints(0,points));
    }
    static String boundedBytes(String value,int max) {
        if(value.getBytes(StandardCharsets.UTF_8).length<=max)return value;
        int end=Math.min(value.length(),max);
        while(end>0 && value.substring(0,end).getBytes(StandardCharsets.UTF_8).length>max)end--;
        if(end>0 && Character.isHighSurrogate(value.charAt(end-1)))end--;
        return value.substring(0,end);
    }
    private static JsonNode parse(Object raw) {
        try {return JSON.readTree(raw.toString());}
        catch(Exception invalid){return null;}
    }
    private static List<Object> scope(String project,AuthPrincipal p) {
        return new ArrayList<>(List.of(project,p.tenantId(),p.userId(),p.storageUserId()));
    }
    private String ownedRuns() {
        return " JOIN agent_research_run r ON r.run_id=w.run_id"
            +" JOIN research_project p ON p.project_id=r.project_id AND p.tenant_id=r.tenant_id AND p.owner_id=r.owner_id"
            +" JOIN agent_session s ON s.session_id=w.session_id AND s.user_id=w.user_id"
            +" WHERE r.project_id=? AND r.tenant_id=? AND r.owner_id=? AND w.user_id=?"
            +" AND w.status IN "+TERMINAL
            +" AND NOT EXISTS(SELECT 1 FROM research_progress_auto_save a WHERE a.run_id=w.run_id AND a.status='DELETED')";
    }
    private List<Map<String,Object>> progressRows(String project,AuthPrincipal p,String run) {
        var args=scope(project,p);if(run!=null)args.add(run);
        return db.queryForList("SELECT m.payload::text AS payload,md5(m.payload::text) AS fingerprint,w.run_id FROM agent_workflow_run w"
            +" JOIN research_progress_memory m ON m.run_id=w.run_id"+ownedRuns()
            +" AND m.project_id=r.project_id AND m.tenant_id=r.tenant_id AND m.owner_id=r.owner_id"
            +(run==null?" AND NOT EXISTS (SELECT 1 FROM research_memory_index i WHERE i.tenant_id=r.tenant_id AND i.owner_id=r.owner_id"
                +" AND i.project_id=r.project_id AND i.source_kind='progress' AND i.source_run_id=w.run_id AND i.source_id=w.run_id"
                +" AND (i.forgotten OR i.source_fingerprint=md5(m.payload::text)))":" AND w.run_id=?")
            +" ORDER BY m.saved_at DESC,w.run_id LIMIT "+(SOURCE_LIMIT+1),args.toArray());
    }
    private List<Map<String,Object>> evidenceRows(String project,AuthPrincipal p,String run,String id) {
        var args=scope(project,p);if(run!=null)args.add(run);if(id!=null)args.add(id);
        String sql="SELECT DISTINCT ON(e.record_id) e.payload::text AS payload,e.payload_sha256,e.version,e.payload_sha256||':'||e.version AS fingerprint,w.run_id,e.record_id,"
            +"r.project_id,r.tenant_id,r.owner_id"
            +" FROM agent_workflow_run w JOIN agent_evidence_record e ON e.run_id=w.run_id"+ownedRuns()
            +" AND e.record_type='Evidence' AND e.project_id=r.project_id AND e.tenant_id=r.tenant_id AND e.owner_id=r.owner_id"
            +(run==null?"":" AND w.run_id=?")+(id==null?"":" AND e.record_id=?")
            +" ORDER BY e.record_id,e.version DESC";
        if(run==null)sql="SELECT * FROM ("+sql+") latest WHERE NOT EXISTS (SELECT 1 FROM research_memory_index i"
            +" WHERE i.tenant_id=latest.tenant_id AND i.owner_id=latest.owner_id AND i.project_id=latest.project_id"
            +" AND i.source_kind='evidence' AND i.source_run_id=latest.run_id AND i.source_id=latest.record_id"
            +" AND (i.forgotten OR i.source_fingerprint=latest.fingerprint)) ORDER BY latest.record_id";
        return db.queryForList(sql+" LIMIT "+(SOURCE_LIMIT+1),args.toArray());
    }
    private Source progressSource(String project,AuthPrincipal p,Map<String,Object> row) {
        JsonNode value=parse(row.get("payload"));String run=row.get("run_id").toString();
        if(value==null || !ResearchProgressContextAssembler.valid(value,project)
            || !run.equals(value.path("source_run_id").asText())
            || !progress.referencesAccessible(project,p,value))return null;
        String original=canonical(value),hash=sha(original),text=ResearchRecallAssembler.topic(value);
        if(original.isEmpty() || text.isBlank())return null;
        String topic=prefix(value.path("current_question").asText(value.path("original_goal").asText()),160);
        return new Source(entryId(p,project,"progress",run,run),"progress",run,run,hash,row.get("fingerprint").toString(),original,
            topic,boundedBytes(text,65536),"progress:"+hash,null);
    }
    private Source evidenceSource(String project,AuthPrincipal p,Map<String,Object> row) {
        JsonNode value=parse(row.get("payload"));if(value==null)return null;
        String run=row.get("run_id").toString(),id=row.get("record_id").toString();
        int version=((Number)row.get("version")).intValue();
        if(!"Evidence".equals(value.path("record_type").asText())
            || !"0.1.0".equals(value.path("schema_version").asText())
            || !p.tenantId().equals(value.path("tenant_id").asText())
            || !p.userId().equals(value.path("owner_id").asText())
            || !project.equals(value.path("project_id").asText()) || !run.equals(value.path("run_id").asText())
            || !id.equals(value.path("evidence_id").asText())
            || value.path("version").asInt(1)!=version
            || !sha(canonical(value)).equals(row.get("payload_sha256").toString())
            || !"available".equals(value.path("availability").asText()))return null;
        JsonNode snapshot=value.path("snapshot"),source=value.path("source"),locator=source.path("locator");
        if(!snapshot.path("text").isTextual())return null;
        String text=snapshot.path("text").asText();
        if(text.isEmpty() || !sha(text).equals(snapshot.path("sha256").asText()))return null;
        JsonNode remote=null;String versionKey="record:"+version+":"+sha(text);
        if("knowledge".equals(source.path("kind").asText())) {
            String dataset=locator.path("dataset_id").asText(),document=locator.path("document_id").asText(),chunk=locator.path("chunk_id").asText();
            if(!remoteId(dataset)||!remoteId(document))return null;
            var active=db.queryForList("SELECT m.version,m.content_hash FROM kb_ragflow_document m JOIN kb_document d ON d.doc_id=m.legacy_doc_id"
                +" WHERE m.dataset_id=? AND m.document_id=? AND m.sync_status='DONE' AND d.status='DONE'",dataset,document);
            if(active.size()!=1)return null;
            var mapping=active.get(0);String hash=mapping.get("content_hash").toString();
            if(!hash.matches("[a-f0-9]{64}"))return null;
            // Registry is a current availability gate, never a source of historical
            // version labels. Older Evidence usually did not freeze this metadata.
            JsonNode frozenVersion=locator.path("document_version");
            String frozenHash=locator.path("document_sha256").asText();
            if(frozenVersion.isIntegralNumber()&&frozenVersion.canConvertToInt()&&frozenVersion.asInt()>0
                && frozenHash.matches("[a-f0-9]{64}")) {
                versionKey="kb:"+frozenVersion.asInt()+":"+frozenHash;
                if(remoteId(chunk) && frozenVersion.asInt()==((Number)mapping.get("version")).intValue() && frozenHash.equals(hash))
                    remote=object("dataset_id",dataset,"document_id",document,"chunk_id",chunk,
                        "document_version",frozenVersion.asInt(),"document_sha256",frozenHash);
            }
        } else if("controlled_test".equals(source.path("kind").asText())) {
            JsonNode receipt=parse(text);
            if(receipt!=null && "project-workspace/1".equals(receipt.path("profile").asText())
                && receipt.path("workspace_revision").asText().matches("[a-f0-9]{64}"))
                versionKey="workspace:"+receipt.path("workspace_revision").asText();
        }
        String token=sha(canonical(object("payload_sha256",row.get("payload_sha256"),"version",version,
            "version_key",versionKey)));
        String topic=prefix(source.path("title").asText(source.path("source_id").asText()),160);
        return new Source(entryId(p,project,"evidence",run,id),"evidence",run,id,token,row.get("fingerprint").toString(),text,topic,
            boundedBytes(topic+"\n"+text,65536),versionKey,remote);
    }
    static boolean remoteId(String id) { return id!=null && id.matches("[A-Za-z0-9_-]{1,128}"); }
    boolean refresh(String project,AuthPrincipal p) {
        requireProject(project,p);
        var progresses=progressRows(project,p,null);var evidences=evidenceRows(project,p,null,null);
        for(var row:progresses.stream().limit(SOURCE_LIMIT).toList()) {
            Source source=progressSource(project,p,row);if(source!=null)index(project,p,source);
        }
        for(var row:evidences.stream().limit(SOURCE_LIMIT).toList()) {
            Source source=evidenceSource(project,p,row);if(source!=null)index(project,p,source);
        }
        return progresses.size()>SOURCE_LIMIT||evidences.size()>SOURCE_LIMIT;
    }
    private void index(String project,AuthPrincipal p,Source source) {
        db.update("""
            INSERT INTO research_memory_index(entry_id,tenant_id,owner_id,project_id,source_kind,source_run_id,source_id,
                source_version,source_fingerprint,original_sha256,original_codepoints,topic,version_key,search_text)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(entry_id) DO UPDATE SET
                source_version=excluded.source_version,source_fingerprint=excluded.source_fingerprint,original_sha256=excluded.original_sha256,
                original_codepoints=excluded.original_codepoints,topic=excluded.topic,version_key=excluded.version_key,
                search_text=excluded.search_text,index_revision=research_memory_index.index_revision+1,updated_at=clock_timestamp()
            WHERE NOT research_memory_index.forgotten AND research_memory_index.tenant_id=excluded.tenant_id
              AND research_memory_index.owner_id=excluded.owner_id AND research_memory_index.project_id=excluded.project_id
              AND research_memory_index.source_version IS DISTINCT FROM excluded.source_version
            """,source.entryId(),p.tenantId(),p.userId(),project,source.kind(),source.runId(),source.sourceId(),
            source.version(),source.fingerprint(),source.originalSha(),source.codepoints(),source.topic(),source.versionKey(),source.searchText());
    }
    private static Entry entry(Map<String,Object> row) {
        return new Entry(row.get("entry_id").toString(),row.get("source_kind").toString(),
            row.get("source_run_id").toString(),row.get("source_id").toString(),row.get("source_version").toString(),
            row.get("original_sha256").toString(),((Number)row.get("original_codepoints")).intValue(),
            ((Number)row.get("index_revision")).longValue(),Boolean.TRUE.equals(row.get("forgotten")));
    }
    /** Bounded lexical coverage across the complete question, including its final topic. */
    static List<String> queryTerms(String question) {
        var positions=new LinkedHashMap<String,Integer>();
        var matcher=Pattern.compile("(?i)[a-z][a-z0-9_]{2,}|[\\p{IsHan}]{2,}").matcher(question);
        while(matcher.find()) {
            String word=matcher.group(),lower=word.toLowerCase(java.util.Locale.ROOT);
            for(String term:LearningNoteText.terms(word))
                positions.putIfAbsent(term,matcher.start()+Math.max(0,lower.indexOf(term)));
        }
        var ordered=positions.entrySet().stream().sorted(Comparator.comparingInt((Map.Entry<String,Integer> e)->e.getValue())
            .thenComparing(Map.Entry::getKey)).map(Map.Entry::getKey).toList();
        if(ordered.size()<=24)return ordered;
        var selected=new TreeSet<Integer>();int size=ordered.size();
        for(int i=0;i<8;i++){selected.add(i);selected.add(size-8+i);selected.add(8+i*(size-17)/7);}
        return selected.stream().map(ordered::get).toList();
    }
    List<Hit> query(String project,AuthPrincipal p,String question,String topic,String version) {
        var terms=queryTerms(question);if(terms.isEmpty())return List.of();
        var args=new ArrayList<Object>();String score="0";
        for(String term:terms) {score+=" + CASE WHEN strpos(lower(search_text),?)>0 THEN ? ELSE 0 END";args.add(term);args.add(term.matches("[a-z].*")?4:1);}
        args.add(p.tenantId());args.add(p.userId());args.add(project);
        String filter="";
        if(topic!=null&&!topic.isBlank()){filter+=" AND strpos(lower(topic),lower(?))>0";args.add(topic);}
        if(version!=null&&!version.isBlank()){filter+=" AND (version_key=? OR source_version=?)";args.add(version);args.add(version);}
        return db.queryForList("SELECT * FROM (SELECT *,"+score+" AS score FROM research_memory_index"
            +" WHERE tenant_id=? AND owner_id=? AND project_id=? AND NOT forgotten"+filter+") ranked WHERE score>0"
            +" ORDER BY score DESC,updated_at DESC,entry_id LIMIT "+CANDIDATE_LIMIT,args.toArray()).stream()
            .map(row->new Hit(entry(row),((Number)row.get("score")).intValue())).toList();
    }
    Entry find(String project,AuthPrincipal p,String id) {
        var rows=db.queryForList("SELECT * FROM research_memory_index WHERE entry_id=? AND project_id=? AND tenant_id=? AND owner_id=?",
            id,project,p.tenantId(),p.userId());return rows.size()==1?entry(rows.get(0)):null;
    }
    Source current(String project,AuthPrincipal p,Entry entry) {
        if(entry==null||entry.forgotten())return null;
        List<Map<String,Object>> rows="progress".equals(entry.kind())?progressRows(project,p,entry.runId()):evidenceRows(project,p,entry.runId(),entry.sourceId());
        if(rows.size()!=1)return null;
        Source source="progress".equals(entry.kind())?progressSource(project,p,rows.get(0)):evidenceSource(project,p,rows.get(0));
        if(source==null||!entry.id().equals(source.entryId())||!entry.version().equals(source.version())
            || !entry.originalSha().equals(source.originalSha())||entry.codepoints()!=source.codepoints())return null;
        return source;
    }
    boolean forget(String project,AuthPrincipal p,String id,long revision) {
        return db.update("UPDATE research_memory_index SET forgotten=true,search_text='',topic='',index_revision=index_revision+1,updated_at=clock_timestamp()"
            +" WHERE entry_id=? AND project_id=? AND tenant_id=? AND owner_id=? AND index_revision=? AND NOT forgotten",
            id,project,p.tenantId(),p.userId(),revision)==1;
    }
}
