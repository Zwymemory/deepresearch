package com.deepresearch.workflow;

import com.deepresearch.security.AuthPrincipal;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;
import java.text.Normalizer;
import java.util.*;
import java.util.regex.Pattern;
import static com.deepresearch.evidence.EvidenceJson.*;
import static com.deepresearch.workflow.ConversationService.*;

/** Source-checked, append-only field versions; missing fields in a new summary never erase old facts. */
@Service
public class ConversationFacts {
    private final JdbcTemplate db;private final ConversationArchive archive;private final TransactionTemplate tx;
    static final int INPUT_BYTES=24000,MAX_TOPICS=6;
    public ConversationFacts(JdbcTemplate db,ConversationArchive archive,@org.springframework.lang.Nullable PlatformTransactionManager manager){this.db=db;this.archive=archive;this.tx=manager==null?null:new TransactionTemplate(manager);}
    record Patch(String topic,String name,List<String> aliases,String field,String value,String state,String turnId,long seq,String quote,int start,int end,String hash) {}
    record Prepared(List<Patch> patches,JsonNode rejections) {}
    static String normalized(String value){return Normalizer.normalize(value,Normalizer.Form.NFKC).toLowerCase(Locale.ROOT).replaceAll("[\\s\\p{Punct}，。：；、（）【】]","");}
    static List<String> identifiers(String value){var ids=new ArrayList<String>();var m=Pattern.compile("(?i)[a-z]+[0-9][a-z0-9_.-]*").matcher(value);while(m.find())ids.add(m.group());return ids;}
    static String sourceTopic(String proposed,String source) {
        if(source.contains(proposed))return proposed;
        for(String id:identifiers(proposed))if(source.toLowerCase(Locale.ROOT).contains(id.toLowerCase(Locale.ROOT)))return id;
        throw new IllegalStateException("FACT_TOPIC_MISMATCH");
    }
    static String field(String name) {
        String s=normalized(name).replaceAll("^(?:最新|当前|修订后|原定|原来|最初|更正后)","");
        return switch(s){case "总预算","预算总额","预算上限"->"预算";case "每月平台费","月费","平台每月费用","平台月费用"->"平台月费";
            case "评审日期","上线评审日"->"上线评审日期";default->s;};
    }
    List<Map<String,Object>> topics(String session){return db.queryForList("SELECT topic_key,name,aliases FROM light_conversation_topic WHERE session_id=? ORDER BY created_at,topic_key",session);}
    List<Map<String,Object>> current(String session) {
        reconcile(session);
        // Validate each source on read; an edited/retracted user message cannot retain authority through the ledger.
        var latest=db.queryForList("""
            SELECT f.*,t.message,t.status FROM (
              SELECT DISTINCT ON(topic_key,field_key) * FROM light_conversation_fact_version
              WHERE session_id=? ORDER BY topic_key,field_key,revision DESC
            ) f JOIN light_conversation_turn t ON t.turn_id=f.source_turn_id AND t.session_id=f.session_id
            ORDER BY f.topic_key,f.field_key
            """,session);
        var out=new ArrayList<Map<String,Object>>();
        for(var latestRow:latest) {
            var row=latestRow;
            // Read older, wrongly indexed inheritance markers as no-ops. Actual
            // retractions and changed sources still fail closed, never fall back.
            if(ignoredCurrent(row)) {
                row=null;
                for(var prior:db.queryForList("SELECT f.*,t.message,t.status FROM light_conversation_fact_version f JOIN light_conversation_turn t ON t.turn_id=f.source_turn_id AND t.session_id=f.session_id WHERE f.session_id=? AND f.topic_key=? AND f.field_key=? AND f.revision<? ORDER BY f.revision DESC LIMIT 100",session,latestRow.get("topic_key"),latestRow.get("field_key"),latestRow.get("revision")))
                    if(!ignoredCurrent(prior)){row=prior;break;}
            }
            if(row!=null&&ConversationUserTurns.source(row.get("status").toString())&&sha((String)row.get("message")).equals(row.get("source_sha256")))out.add(row);
        }
        return out;
    }
    static boolean inheritance(String field,String value,String state) {
        if("retracted".equals(state)||field.matches(".*(?:暗号|代号|口令|名字|名称).*"))return false;
        String v=normalized(value),f=normalized(field);
        if(v.matches("(?:不动|不变|未变|照旧|同上|其余不变|其他不变|保持不变|沿用.*|仍按(?:原|最近|上次|之前).*|保持原.*)"))return true;
        if(v.matches(".*(?:沿用|仍按|保持|不要更改|不更改).*(?:最初|之前|上次|最近|原方|原规则|原条件|前述|那条|旧版|前版|修订版).*"))return true;
        if(!v.matches(".*[0-9].*")&&v.matches(".*(?:仍是|仍为|还是|依旧是|依然是).*(?:之前|原来|原先|上次|同一|那份|那批|旧版).*"))return true;
        if(v.matches(".*(?:改为|改成|调整为|更新为|设为|命名).*"))return false;
        boolean concrete=Pattern.compile("[0-9]|[零一二三四五六七八九十百千万两]+(?:元|分钟|秒|天|月|年|克|毫升|人|个)").matcher(v).find();
        return !concrete&&v.matches(".*(?:不变|不动|照旧|同上|沿用).*")
            &&(!f.matches(".*(?:约束|限制|权限|规则|策略|状态|要求).*")||v.contains(f));
    }
    static boolean inherited(Map<String,Object> row){return inheritance(row.get("field_key").toString(),row.get("value").toString(),row.get("state").toString());}
    static boolean ignoredCurrent(Map<String,Object> row){
        // A changed source revokes authority; it must not revive an older field.
        if(!sha(row.get("message").toString()).equals(row.get("source_sha256")))return false;
        return inherited(row)||"hypothesis".equals(row.get("state"))
            ||!ConversationFactPolicy.asserted(row.get("field_key").toString(),row.get("value").toString(),row.get("state").toString(),row.get("source_quote").toString(),row.get("message").toString());}
    /** Repair old derived indexes without a provider request or rewriting originals. */
    void reconcile(String session) {
        if(!Boolean.TRUE.equals(db.queryForObject("SELECT EXISTS(SELECT 1 FROM light_conversation_summary WHERE session_id=? AND status='ready' AND fact_policy_version<?)",Boolean.class,session,ConversationFactPolicy.VERSION)))return;
        tx.executeWithoutResult(ignored->{
            db.queryForList("SELECT session_id FROM light_conversation_session WHERE session_id=? FOR UPDATE",session);
            for(var row:db.queryForList("SELECT summary_id,input,fact_proposal FROM light_conversation_summary WHERE session_id=? AND status='ready' AND fact_policy_version<? ORDER BY revision",session,ConversationFactPolicy.VERSION)) {
                var prepared=prepare(session,parse(row.get("fact_proposal").toString()),parse(row.get("input").toString()));
                apply(session,row.get("summary_id").toString(),prepared.patches());
                db.update("UPDATE light_conversation_summary SET fact_policy_version=?,fact_policy_audit=?::jsonb WHERE summary_id=?",ConversationFactPolicy.VERSION,canonical(object("policyVersion",ConversationFactPolicy.VERSION,"modelCalls",0,"validatedProposals",prepared.patches().size(),"rejections",prepared.rejections())),row.get("summary_id"));
            }
        });
    }
    static JsonNode aliases(Map<String,Object> topic){return parse(topic.get("aliases").toString());}
    static List<String> names(Map<String,Object> topic){var n=new ArrayList<String>();n.add((String)topic.get("name"));for(var a:aliases(topic))n.add(a.asText());return n;}
    /** Names and field keys only, never a lossy copy of current values. */
    JsonNode catalog(String session) {
        var out=JSON.createArrayNode();var rows=current(session);
        for(var topic:topics(session)) {
            var fields=rows.stream().filter(r->r.get("topic_key").equals(topic.get("topic_key"))).map(r->r.get("field_key").toString()).toList();
            var item=object("name",topic.get("name"),"aliases",aliases(topic),"fields",fields);out.add(item);
            if(bytes(out)>10000){out.remove(out.size()-1);break;}
        }
        return out;
    }
    static boolean text(JsonNode n,int limit){return n.isTextual()&&!n.asText().isBlank()&&n.asText().codePointCount(0,n.asText().length())<=limit;}
    Prepared prepare(String session,JsonNode delta,JsonNode input) {
        if(delta.isMissingNode()||delta.isNull())return new Prepared(List.of(),JSON.createArrayNode());
        if(!delta.isArray()||delta.size()>160||bytes(delta)>100000)throw new IllegalStateException("FACT_INVALID_OUTPUT");
        var byKey=new LinkedHashMap<String,Patch>();var rejected=JSON.createArrayNode();var duplicates=new HashSet<String>();int i=0;
        for(var d:delta) {
            try {
                var patch=validate(session,JSON.createArrayNode().add(d),input).stream().findFirst();
                if(patch.isPresent()) {
                    var p=patch.get();String key=p.topic()+":"+p.field()+":"+p.turnId();
                    var old=byKey.get(key);
                    if(old==null)byKey.put(key,p);
                    else if(old.value().equals(p.value())&&old.state().equals(p.state())) { /* exact duplicate, no second version */ }
                    else {
                        String original="";for(var m:input.path("messages"))if(m.path("turnId").asText().equals(p.turnId()))original=m.path("question").asText();
                        var selected=resolveWithinSource(old,p,original);
                        if(selected==null){duplicates.add(key);throw new IllegalStateException("FACT_DUPLICATE_FIELD");}
                        byKey.put(key,selected);
                    }
                }
            }catch(IllegalStateException invalid){rejected.add(object("index",i,"sourceTurnId",d.path("turnId").asText(),"topic",d.path("topic").asText(),"field",d.path("field").asText(),"errorCode",invalid.getMessage()));}
            i++;
        }
        var out=new ArrayList<>(byKey.values());out.removeIf(p->duplicates.contains(p.topic()+":"+p.field()+":"+p.turnId()));out.sort(Comparator.comparingLong(Patch::seq));
        return new Prepared(out,rejected);
    }
    static boolean replacement(Patch p,String source) {
        var matches=Pattern.compile("(?:改为|改成|调整为|更新为|变为|现为|现在为)([^。；\\n]{0,40}?)"+Pattern.quote(p.value())).matcher(source);
        while(matches.find())if(!matches.group(1).matches("(?s).*(?:原来|原先|此前|不是|而非|不再).*"))return true;
        return false;
    }
    static Patch resolveWithinSource(Patch a,Patch b,String source) {
        boolean aa=replacement(a,source),bb=replacement(b,source);
        if(aa!=bb)return aa?a:b;
        // One proposal may preserve a fuller exact clause/unit for the same value.
        if(a.state().equals(b.state())&&(a.value().contains(b.value())||b.value().contains(a.value())))return a.value().length()>=b.value().length()?a:b;
        return null;
    }
    /** Full-document validation before any insert: a malformed delta cannot partially publish. */
    List<Patch> validate(String session,JsonNode delta,JsonNode input) {
        if(delta.isMissingNode()||delta.isNull())return List.of(); // Legacy providers/test doubles remain compatible.
        if(!delta.isArray()||delta.size()>160||bytes(delta)>100000)throw new IllegalStateException("FACT_INVALID_OUTPUT");
        var known=topics(session);var source=new HashMap<String,String>();for(var m:input.path("messages"))source.put(m.path("turnId").asText(),m.path("question").asText());
        var patches=new ArrayList<Patch>();var seen=new HashSet<String>();
        for(var d:delta) {
            if(!text(d.path("topic"),120)||!text(d.path("field"),80)||!text(d.path("value"),400)||!text(d.path("quote"),600)
                    ||!text(d.path("turnId"),64)||!Set.of("plan","reported","unknown","hypothesis","retracted").contains(d.path("state").asText()))throw new IllegalStateException("FACT_INVALID_OUTPUT");
            String id=d.path("turnId").asText(),original=source.get(id),quote=d.path("quote").asText(),value=d.path("value").asText(),name=d.path("topic").asText();
            if(original==null||!original.contains(quote)||!quote.contains(value))throw new IllegalStateException("FACT_SOURCE_MISMATCH");
            value=ConversationFactPolicy.sourceValue(value,quote);
            if(!ConversationFactPolicy.asserted(d.path("field").asText(),value,d.path("state").asText(),quote,original))throw new IllegalStateException("FACT_NON_ASSERTIVE_SOURCE");
            // Hypothetical examples remain in the proposal audit, not in the
            // canonical current field stream, even when they reuse a real key.
            if("hypothesis".equals(d.path("state").asText()))continue;
            if(inheritance(d.path("field").asText(),value,d.path("state").asText()))continue;
            // Numeric atoms must be complete (280 is not a citation for the 2800 substring).
            if(value.matches("[0-9]+(?:[.:/\\-][0-9]+)*%?")&&!Pattern.compile("(?<![0-9])"+Pattern.quote(value)+"(?![0-9])").matcher(quote).find())throw new IllegalStateException("FACT_SOURCE_MISMATCH");
            if(d.path("field").asText().matches("(?s).*(?:密码|密钥|token|secret|api.key).*"))continue;
            String requestedName=name;
            if(known.stream().noneMatch(t->names(t).stream().anyMatch(n->normalized(n).equals(normalized(requestedName)))))name=sourceTopic(name,original);
            String resolvedName=name;
            var match=known.stream().filter(t->names(t).stream().anyMatch(n->normalized(n).equals(normalized(resolvedName)))).findFirst();
            String topicKey=match.isPresent()?match.get().get("topic_key").toString():sha(normalized(name));
            if(match.isPresent()&&names(match.get()).stream().noneMatch(original::contains)
                &&known.stream().anyMatch(t->names(t).stream().anyMatch(original::contains)))throw new IllegalStateException("FACT_TOPIC_MISMATCH");
            if(match.isPresent())name=match.get().get("name").toString();
            else if(!original.contains(name))throw new IllegalStateException("FACT_TOPIC_MISMATCH");
            var alias=new LinkedHashSet<String>();if(match.isPresent())for(var a:aliases(match.get()))alias.add(a.asText());
            for(String idCode:identifiers(name))if(original.toLowerCase(Locale.ROOT).contains(idCode.toLowerCase(Locale.ROOT)))alias.add(idCode);
            if(d.path("aliases").isArray())for(var a:d.path("aliases"))if(text(a,120)&&original.contains(a.asText())&&a.asText().length()>=2)alias.add(a.asText());
            var rows=db.queryForList("SELECT turn_seq,message FROM light_conversation_turn WHERE session_id=? AND turn_id=? AND status IN ('completed','failed')",session,id);
            if(rows.size()!=1||!original.equals(rows.get(0).get("message")))throw new IllegalStateException("FACT_SOURCE_MISMATCH");
            String f=field(d.path("field").asText());if(f.isBlank())throw new IllegalStateException("FACT_INVALID_OUTPUT");
            String key=topicKey+":"+f+":"+id;if(!seen.add(key))throw new IllegalStateException("FACT_DUPLICATE_FIELD");
            int start=original.indexOf(quote);patches.add(new Patch(topicKey,name,alias.stream().limit(8).toList(),f,value,d.path("state").asText(),id,((Number)rows.get(0).get("turn_seq")).longValue(),quote,start,start+quote.length(),sha(original)));
        }
        patches.sort(Comparator.comparingLong(Patch::seq));return patches;
    }
    /** Called inside the summary publication transaction while the owning session is locked. */
    void apply(String session,String summary,List<Patch> patches) {
        for(var p:patches) {
            db.update("INSERT INTO light_conversation_topic(session_id,topic_key,name,aliases) VALUES (?,?,?,?::jsonb) ON CONFLICT(session_id,topic_key) DO UPDATE SET aliases=(SELECT coalesce(jsonb_agg(DISTINCT v),'[]'::jsonb) FROM jsonb_array_elements(light_conversation_topic.aliases||EXCLUDED.aliases) a(v))",session,p.topic(),p.name(),canonical(JSON.valueToTree(p.aliases())));
            var rows=db.queryForList("SELECT * FROM light_conversation_fact_version WHERE session_id=? AND topic_key=? AND field_key=? ORDER BY revision DESC LIMIT 1",session,p.topic(),p.field());
            int revision=1;
            if(!rows.isEmpty()) {
                var old=rows.get(0);if(p.seq()<=((Number)old.get("source_seq")).longValue())continue;
                if(p.value().equals(old.get("value"))&&p.state().equals(old.get("state")))continue;
                // A unit-only annotation or a different dimension cannot replace a stored scalar.
                // The original proposal remains auditable and available through source recall.
                if(!compatibleDimension(old.get("value").toString(),p.value(),p.state()))continue;
                revision=((Number)old.get("revision")).intValue()+1;
            }
            db.update("""
                INSERT INTO light_conversation_fact_version(session_id,topic_key,field_key,revision,value,state,source_turn_id,source_seq,source_quote,source_start,source_end,source_sha256,summary_id)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(session_id,topic_key,field_key,source_turn_id) DO NOTHING
                """,session,p.topic(),p.field(),revision,p.value(),p.state(),p.turnId(),p.seq(),p.quote(),p.start(),p.end(),p.hash(),summary);
        }
    }
    static Set<String> dimensions(String value) {
        var units=new HashSet<String>();var m=Pattern.compile("[0-9零一二三四五六七八九十百千万两]+(?:\\.[0-9]+)?\\s*(毫秒|分钟|小时|毫升|公斤|元|克|人|间|晚|天|月|年|个|秒|%)").matcher(value);
        while(m.find())units.add(m.group(1));return units;
    }
    static boolean compatibleDimension(String previous,String next,String state) {
        if(Set.of("unknown","retracted").contains(state))return true;
        var old=dimensions(previous);var newer=dimensions(next);
        return old.isEmpty()||!Collections.disjoint(old,newer);
    }
    static JsonNode fact(Map<String,Object> r,boolean full) {
        var n=object("field",r.get("field_key"),"value",r.get("value"),"state",r.get("state"),"revision",r.get("revision"),"sourceTurnId",r.get("source_turn_id"),"sourceSequence",r.get("source_seq"));
        if(full){n.set("source",object("quote",r.get("source_quote"),"start",r.get("source_start"),"end",r.get("source_end"),"offsetUnit","utf16","sha256",r.get("source_sha256")));n.put("ignoredAsInheritance",inherited(r));n.put("ignoredAsHypothesis","hypothesis".equals(r.get("state")));}
        return n;
    }
    JsonNode view(String session) {
        var topics=topics(session);var rows=current(session);var out=JSON.createArrayNode();
        for(var t:topics){var fs=JSON.createArrayNode();for(var r:rows)if(r.get("topic_key").equals(t.get("topic_key")))fs.add(fact(r,true));out.add(object("topicId",t.get("topic_key"),"name",t.get("name"),"aliases",aliases(t),"fields",fs));}
        return object("schema_version","conversation-facts/1","scope","session","trusted_as_evidence",false,"topicCount",out.size(),"fieldCount",rows.size(),"topics",out);
    }
    public JsonNode view(AuthPrincipal p,String session){archive.accessible(session,p);return view(session);}
    public JsonNode history(AuthPrincipal p,String session,String topic,String field) {
        archive.accessible(session,p);var out=JSON.createArrayNode();
        for(var r:db.queryForList("SELECT * FROM light_conversation_fact_version WHERE session_id=? AND topic_key=? AND field_key=? ORDER BY revision DESC LIMIT 100",session,topic,field(field)))out.add(fact(r,true));
        return object("schema_version","conversation-fact-history/1","items",out,"trusted_as_evidence",false);
    }
    /** Breadth first across explicit topics; unrelated topics cannot monopolize the input. */
    JsonNode select(String session,String question) {
        var all=topics(session);var chosen=new ArrayList<Map<String,Object>>();String q=normalized(question);
        for(var t:all)if(names(t).stream().anyMatch(n->n.length()>=2&&q.contains(normalized(n))))chosen.add(t);
        var rows=current(session);
        // A compound question can explicitly name one topic and request a
        // distinctive field of another (e.g. its separate recovery objective).
        for(var t:all)if(!chosen.contains(t)&&rows.stream().anyMatch(r->r.get("topic_key").equals(t.get("topic_key"))
                &&r.get("field_key").toString().length()>=4&&q.contains(normalized(r.get("field_key").toString()))
                &&rows.stream().noneMatch(other->other.get("field_key").equals(r.get("field_key"))&&chosen.stream().anyMatch(c->c.get("topic_key").equals(other.get("topic_key"))))))chosen.add(t);
        if(chosen.isEmpty()) {
            // A short referential followup can use the most recent explicitly named topic.
            for(String recent:db.queryForList("SELECT message FROM light_conversation_turn WHERE session_id=? AND status IN ('completed','failed') ORDER BY turn_seq DESC LIMIT 8",String.class,session)) {
                for(var t:all)if(names(t).stream().anyMatch(n->recent.contains(n)))chosen.add(t);
                if(!chosen.isEmpty())break;
            }
        }
        var result=JSON.createArrayNode();int perTopic=Math.max(2500,INPUT_BYTES/Math.max(1,Math.min(MAX_TOPICS,chosen.size())));
        for(var t:chosen.stream().limit(MAX_TOPICS).toList()) {
            var fs=JSON.createArrayNode();var candidates=rows.stream().filter(r->r.get("topic_key").equals(t.get("topic_key")))
                .filter(r->!Set.of("hypothesis","retracted").contains(r.get("state")))
                .sorted(Comparator.<Map<String,Object>>comparingInt(r->ConversationHistoryText.score(r.get("field_key").toString(),ConversationHistoryText.terms(question))).reversed().thenComparing(r->r.get("field_key").toString())).toList();
            for(var r:candidates){fs.add(fact(r,false));if(bytes(fs)>perTopic){fs.remove(fs.size()-1);break;}}
            if(!fs.isEmpty())result.add(object("name",t.get("name"),"aliases",aliases(t),"topicId",t.get("topic_key"),"fields",fs));
        }
        return object("schema_version","conversation-fact-context/1","trusted_as_evidence",false,"topics",result);
    }
    JsonNode usage(JsonNode projection){int count=0;for(var t:projection.path("topics"))count+=t.path("fields").size();return object("topics",projection.path("topics").size(),"fields",count,"bytes",bytes(projection),"trusted_as_evidence",false);}
    /** Pin the user sources of selected fields, so empty followup questions cannot
        crowd the original dossier out of keyword retrieval. No assistant answers. */
    ArrayNode sources(String session,JsonNode projection,String question,long before) {
        // Recall every field-version source, including superseded composite fields.
        // A later room-count update must not hide the separate price correction.
        var ids=new LinkedHashMap<String,Long>();
        for(var topic:projection.path("topics"))
            for(var row:db.queryForList("SELECT DISTINCT source_turn_id,source_seq FROM light_conversation_fact_version WHERE session_id=? AND topic_key=? ORDER BY source_seq DESC",session,topic.path("topicId").asText()))
                ids.put(row.get("source_turn_id").toString(),((Number)row.get("source_seq")).longValue());
        var selected=new ArrayList<JsonNode>();int used=0;
        var newest=ids.entrySet().stream().sorted(Map.Entry.<String,Long>comparingByValue().reversed()).toList();
        for(var entry:newest) {
            String id=entry.getKey();
            var rows=db.queryForList("SELECT message,turn_seq FROM light_conversation_turn WHERE session_id=? AND turn_id=? AND status IN ('completed','failed') AND turn_seq<?",session,id,before);if(rows.isEmpty())continue;
            String q=rows.get(0).get("message").toString();var passages=ConversationHistoryText.passages(q);var text=new StringBuilder();var ranges=JSON.createArrayNode();
            for(var p:passages){if(used+bytes(ConversationHistoryText.quote(id,p))+240>9000)continue;used+=bytes(ConversationHistoryText.quote(id,p))+240;text.append(p.text()).append('\n');ranges.add(object("role","user","start",p.start(),"end",p.end()));}
            if(!text.isEmpty())selected.add(object("turnId",id,"turnSequence",rows.get(0).get("turn_seq"),"question",text.toString(),"answer","","excerpted",true,"offsetUnit","utf16","sourceRanges",ranges,"selectionReason","topic_field_version_source"));
        }
        selected.sort(Comparator.comparingLong(n->n.path("turnSequence").asLong()));var out=JSON.createArrayNode();selected.forEach(out::add);
        return out;
    }
    JsonNode stats(String session){Integer rejected=db.queryForObject("SELECT coalesce(sum(jsonb_array_length(fact_rejections)),0) FROM light_conversation_summary WHERE session_id=?",Integer.class,session);return object("topicCount",topics(session).size(),"fieldCount",current(session).size(),"rejectedUpdates",rejected,"scope","session","trusted_as_evidence",false);}
    String display(String session) {
        var v=view(session);if(v.path("fieldCount").asInt()==0)return "";
        var s=new StringBuilder("字段记忆：独立保存 "+v.path("topicCount").asInt()+" 个主题、"+v.path("fieldCount").asInt()+" 个字段；用户记录，未经外部核验。\n");
        for(var t:v.path("topics")) {
            s.append("\n【").append(t.path("name").asText()).append("】\n");if(!t.path("aliases").isEmpty())s.append("别名/标识：").append(t.path("aliases")).append('\n');int shown=0;
            var shownFields=new ArrayList<JsonNode>();t.path("fields").forEach(shownFields::add);
            shownFields.sort(Comparator.<JsonNode>comparingInt(f->(f.path("revision").asInt()>1?100:0)+(f.path("field").asText().matches(".*(?:预算|费用|成本|月费|端口|日期).*")?10:0)).reversed());
            for(var f:shownFields){s.append(f.path("field").asText()).append("：").append(f.path("value").asText()).append("（v").append(f.path("revision").asInt()).append("，").append(Map.of("plan","计划","reported","用户报告","unknown","未知","hypothesis","假设","retracted","已撤回").get(f.path("state").asText())).append("）\n");if(++shown==10)break;}
            if(s.length()>2800)break;
        }
        return s.toString();
    }
}
