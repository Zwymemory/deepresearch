package com.deepresearch.workflow;

import com.deepresearch.security.AuthPrincipal;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import jakarta.annotation.PreDestroy;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;
import java.nio.charset.StandardCharsets;
import java.util.*;
import java.util.concurrent.*;
import java.util.regex.Pattern;
import static com.deepresearch.evidence.EvidenceJson.*;
import static com.deepresearch.workflow.ConversationService.*;

/** Bounded incremental summaries with original history, ownership, fenced publication and a separate cost ledger. */
@Service
public class ConversationSummaries {
    static final int TRIGGER_BYTES=18000,TAIL_BYTES=7500,BATCH_BYTES=15000,SUMMARY_BYTES=4500;
    private final JdbcTemplate db;private final ConversationArchive archive;private final ConversationSummaryModel model;private final ConversationFacts facts;
    private final TransactionTemplate tx;private final boolean enabled,background;
    private final ExecutorService worker=new ThreadPoolExecutor(1,1,0,TimeUnit.SECONDS,new ArrayBlockingQueue<>(4),r->{var t=new Thread(r,"conversation-summary");t.setDaemon(true);return t;},new ThreadPoolExecutor.AbortPolicy());
    public ConversationSummaries(JdbcTemplate db,ConversationArchive archive,ConversationSummaryModel model,@org.springframework.lang.Nullable PlatformTransactionManager transactions,ConversationFacts facts,
            @Value("${deepresearch.conversation.summary.enabled:true}") boolean enabled,
            @Value("${deepresearch.conversation.summary.background-enabled:true}") boolean background) {
        this.db=db;this.archive=archive;this.model=model;this.facts=facts;this.tx=transactions==null?null:new TransactionTemplate(transactions);this.enabled=enabled;this.background=background;
    }
    @PreDestroy void close(){worker.shutdownNow();}
    record Turn(String id,long seq,String question,String answer) {
        JsonNode input(){return object("turnId",id,"question",question,"answer",answer);}
        int size(){return bytes(input());}
    }
    List<Turn> turns(String session,long after,long before,int limit,boolean descending) {
        return db.query("SELECT turn_id,turn_seq,message,status,result::text FROM light_conversation_turn WHERE session_id=? AND status IN ('completed','failed') AND turn_seq>? AND turn_seq<? ORDER BY turn_seq "+(descending?"DESC":"ASC")+" LIMIT ?",
            (rs,n)->new Turn(rs.getString(1),rs.getLong(2),rs.getString(3),ConversationUserTurns.answer(rs.getString(4),json(rs.getString(5)))),session,after,before,limit);
    }
    // A content fingerprint (not an authorization token) detects edited/retracted prefixes, even after a restart.
    String fingerprint(String session,long through) {
        // Keep existing successful-only fingerprints compatible. Failed turns fingerprint only
        // committed user text, including rows whose expired attempt has no result JSON.
        return db.queryForObject("SELECT md5(coalesce(string_agg(turn_id||':'||request_hash||':'||CASE WHEN status='failed' THEN md5(message)||':failed-user' ELSE md5(result::text) END,',' ORDER BY turn_seq),'')) FROM light_conversation_turn WHERE session_id=? AND status IN ('completed','failed') AND turn_seq<=?",String.class,session,through);
    }
    Map<String,Object> head(String session) {
        var rows=db.queryForList("SELECT * FROM light_conversation_summary WHERE session_id=? AND status='ready' ORDER BY revision DESC LIMIT 1",session);
        if(rows.isEmpty())return null;var r=rows.get(0);
        return Objects.equals(r.get("source_fingerprint"),fingerprint(session,((Number)r.get("covered_through")).longValue()))?r:null;
    }
    long count(String session){return db.queryForObject("SELECT count(*) FROM light_conversation_turn WHERE session_id=? AND status IN ('completed','failed')",Long.class,session);}
    static JsonNode json(Object value){return value==null?JSON.nullNode():parse(value.toString());}
    public JsonNode view(AuthPrincipal p,String session) {archive.accessible(session,p);return view(session);}
    JsonNode view(String session) {
        var rows=db.queryForList("SELECT * FROM light_conversation_summary WHERE session_id=? ORDER BY revision DESC LIMIT 1",session);
        var h=head(session);Map<String,Object> latest=rows.isEmpty()?null:rows.get(0);
        String status=latest==null?"none":latest.get("status").toString();
        if("ready".equals(status)&&h==null)status="stale";
        var usage=db.queryForMap("SELECT coalesce(sum(model_calls),0) AS calls,CASE WHEN count(*) FILTER (WHERE model_calls=1 AND input_tokens IS NULL)>0 THEN NULL ELSE sum(input_tokens) END AS inputs,CASE WHEN count(*) FILTER (WHERE model_calls=1 AND output_tokens IS NULL)>0 THEN NULL ELSE sum(output_tokens) END AS outputs FROM light_conversation_summary WHERE session_id=?",session);
        var fallback=h==null?failedExcerpt(session,latest):JSON.nullNode();
        return object("status",status,"revision",latest==null?null:latest.get("revision"),"coveredTurns",h==null?0:h.get("covered_turns"),
            "totalCompletedTurns",count(session),"sourceTurnIds",h==null?List.of():json(h.get("source_turn_ids")),"text",h==null?(fallback.isNull()?"":render(fallback)):facts.display(session)+"\n对话摘要：\n"+h.get("summary_text"),
            "summaryMode",h==null?(fallback.isNull()?"none":"source_excerpt"):json(h.get("document")).path("summaryMode").asText("model"),
            "completedAnswerTurns",db.queryForObject("SELECT count(*) FROM light_conversation_turn WHERE session_id=? AND status='completed'",Long.class,session),
            "topicMemory",facts.stats(session),
            "model",latest==null?null:latest.get("model"),"usage",object("modelCalls",usage.get("calls"),"inputTokens",usage.get("inputs"),"outputTokens",usage.get("outputs")),
            "errorCode",latest==null?null:latest.get("error_code"),"updatedAt",latest==null?null:latest.get("updated_at").toString());
    }
    /** Select by input size, not by a fixed eight-turn ceiling. Whole recent pairs stay intact when they fit. */
    List<Turn> tail(String session,long after,int budget) {
        var chosen=new ArrayList<Turn>();int used=0;
        for(var turn:turns(session,after,Long.MAX_VALUE,1000,true)) {
            if(!chosen.isEmpty()&&used+turn.size()>budget)break;
            chosen.add(turn);used+=turn.size();
        }
        return chosen;
    }
    public JsonNode schedule(AuthPrincipal p,String session) {
        archive.accessible(session,p);
        if(!enabled)return view(session);
        String job=tx.execute(ignored->{
            archive.owned(session,p,true);
            // Ambiguous in-flight local work is never automatically sent again after a restart.
            db.update("UPDATE light_conversation_summary SET status='failed',error_code='SUMMARY_RESULT_UNKNOWN',updated_at=clock_timestamp(),cooldown_until=clock_timestamp()+interval '10 minutes' WHERE session_id=? AND status IN ('queued','running') AND lease_until<clock_timestamp()",session);
            if(db.queryForObject("SELECT count(*) FROM light_conversation_summary WHERE session_id=? AND (status IN ('queued','running') OR cooldown_until>clock_timestamp())",Integer.class,session)>0)return null;
            var h=head(session);
            // Rebuild legacy constrained summaries once from original sources, while retaining them for display until publication.
            if(h!=null&&json(h.get("document")).path("format_version").asInt()<4)h=null;
            long after=h==null?0:((Number)h.get("covered_through")).longValue();
            long active=db.queryForObject("SELECT coalesce(sum(octet_length(message)+CASE WHEN status='completed' THEN coalesce(octet_length(result->>'answer'),0) ELSE 0 END+160),0) FROM light_conversation_turn WHERE session_id=? AND status IN ('completed','failed') AND turn_seq>?",Long.class,session,after);
            var catalog=facts.catalog(session);
            // An explicit correction must not wait for a full compression window.
            boolean correction=!catalog.isEmpty()&&turns(session,after,Long.MAX_VALUE,256,false).stream().anyMatch(t->Pattern.compile("更正[:：]|二次更正|改为|改成|再次调时|澄清[:：]|撤回").matcher(t.question()).find());
            if(!correction&&active+(h==null?0:bytes(json(h.get("document"))))<TRIGGER_BYTES)return null;
            var recent=tail(session,0,TAIL_BYTES);if(recent.isEmpty())return null;
            long keepFrom=recent.get(recent.size()-1).seq();
            var previous=h==null?JSON.nullNode():json(h.get("document"));
            int batchBudget=Math.min(BATCH_BYTES,24000-bytes(previous)-bytes(catalog)-256);
            var batch=new ArrayList<Turn>();int size=0;
            for(var turn:turns(session,after,correction?Long.MAX_VALUE:keepFrom,256,false)) {
                if(size+turn.size()>batchBudget)break;batch.add(turn);size+=turn.size();
            }
            // A single huge old turn cannot be falsely marked fully summarized from a clipped excerpt.
            if(batch.isEmpty())return null;
            long through=batch.get(batch.size()-1).seq();String id="cs-"+UUID.randomUUID();
            int revision=db.queryForObject("SELECT coalesce(max(revision),0)+1 FROM light_conversation_summary WHERE session_id=?",Integer.class,session);
            var messages=JSON.createArrayNode();var ids=JSON.createArrayNode();for(var turn:batch){messages.add(turn.input());ids.add(turn.id());}
            var input=object("previousSummary",previous,"messages",messages,"topicCatalog",catalog);
            if(bytes(input)>24000)return null;
            long covered=db.queryForObject("SELECT count(*) FROM light_conversation_turn WHERE session_id=? AND status IN ('completed','failed') AND turn_seq<=?",Long.class,session,through);
            db.update("INSERT INTO light_conversation_summary(summary_id,session_id,revision,status,covered_through,covered_turns,source_turn_ids,source_fingerprint,previous_summary_id,input) VALUES (?,?,?,'queued',?,?,?::jsonb,?,?,?::jsonb)",
                id,session,revision,through,covered,canonical(ids),fingerprint(session,through),h==null?null:h.get("summary_id"),canonical(input));
            return id;
        });
        if(job!=null&&background)dispatch(job);
        return view(session);
    }
    private void dispatch(String id){try{worker.execute(()->runJob(id));}catch(RejectedExecutionException busy){/* durable queued work is picked up later */}}
    @Scheduled(fixedDelayString="${deepresearch.conversation.summary.poll-ms:10000}")
    void resumeQueued(){if(enabled&&background&&tx!=null){
        db.update("UPDATE light_conversation_summary SET status='failed',error_code='SUMMARY_RESULT_UNKNOWN',updated_at=clock_timestamp(),cooldown_until=clock_timestamp()+interval '10 minutes' WHERE status IN ('queued','running') AND lease_until<clock_timestamp()");
        for(String id:db.queryForList("SELECT summary_id FROM light_conversation_summary WHERE status='queued' AND lease_until>clock_timestamp() ORDER BY created_at LIMIT 4",String.class))dispatch(id);
    }}
    /** Claim, call once, validate and atomically publish. Kept package-visible for controlled local integration tests. */
    void runJob(String id) {
        if(db.update("UPDATE light_conversation_summary SET status='running',updated_at=clock_timestamp() WHERE summary_id=? AND status='queued' AND model_calls=0 AND lease_until>clock_timestamp()",id)!=1)return;
        var row=db.queryForMap("SELECT * FROM light_conversation_summary WHERE summary_id=?",id);String session=row.get("session_id").toString();
        ConversationSummaryModel.Reply reply=null;
        try {
            var owner=db.queryForMap("SELECT tenant_id,owner_id FROM light_conversation_session WHERE session_id=?",session);
            var p=new AuthPrincipal(owner.get("tenant_id").toString(),owner.get("owner_id").toString(),List.of("USER"));
            archive.accessible(session,p);
            if(!row.get("source_fingerprint").equals(fingerprint(session,((Number)row.get("covered_through")).longValue())))throw new IllegalStateException("SUMMARY_SOURCE_CHANGED");
            if(db.update("UPDATE light_conversation_summary SET model_calls=1 WHERE summary_id=? AND status='running' AND model_calls=0 AND lease_until>clock_timestamp()",id)!=1)throw new IllegalStateException("SUMMARY_RESULT_UNKNOWN");
            reply=model.summarize(json(row.get("input")));
            var input=json(row.get("input"));JsonNode document;
            try {document=validate(reply.document(),input);}
            catch(IllegalStateException invalid) {
                if(!"SUMMARY_INVALID_OUTPUT".equals(invalid.getMessage()))throw invalid;
                // No second model request. Source excerpts cannot invent a kind, amount or execution status.
                document=validate(sourceExcerpt(input),input);
                ((com.fasterxml.jackson.databind.node.ObjectNode)document).put("summaryMode","source_excerpt").put("generationError","SUMMARY_INVALID_OUTPUT");
            }
            var updates=facts.prepare(session,reply.document().path("factUpdates"),json(row.get("input")));
            String text=render(document);
            if(text.isBlank()||text.getBytes(StandardCharsets.UTF_8).length>SUMMARY_BYTES)throw new IllegalStateException("SUMMARY_INVALID_OUTPUT");
            var result=reply;var publishedDocument=document;
            tx.executeWithoutResult(ignored->{
                archive.owned(session,p,true);archive.accessible(session,p);
                if(!row.get("source_fingerprint").equals(fingerprint(session,((Number)row.get("covered_through")).longValue())))throw new IllegalStateException("SUMMARY_SOURCE_CHANGED");
                facts.apply(session,id,updates.patches());
                db.update("UPDATE light_conversation_summary SET fact_rejections=?::jsonb,fact_proposal=?::jsonb,fact_policy_version=? WHERE summary_id=?",canonical(updates.rejections()),canonical(result.document().path("factUpdates").isArray()?result.document().path("factUpdates"):JSON.createArrayNode()),ConversationFactPolicy.VERSION,id);
                int published=db.update("UPDATE light_conversation_summary SET status='ready',document=?::jsonb,summary_text=?,model=?,input_tokens=?,output_tokens=?,updated_at=clock_timestamp() WHERE summary_id=? AND status='running' AND lease_until>clock_timestamp()",
                    canonical(publishedDocument),text,result.model(),result.inputTokens(),result.outputTokens(),id);
                if(published!=1)throw new IllegalStateException("SUMMARY_RESULT_UNKNOWN");
            });
        } catch(Exception failure) {
            String code=failure instanceof IllegalStateException&&Set.of("SUMMARY_SOURCE_CHANGED","SUMMARY_INVALID_OUTPUT","SUMMARY_RESULT_UNKNOWN","FACT_INVALID_OUTPUT","FACT_SOURCE_MISMATCH","FACT_TOPIC_MISMATCH","FACT_DUPLICATE_FIELD").contains(failure.getMessage())?failure.getMessage():"SUMMARY_MODEL_UNAVAILABLE";
            db.update("UPDATE light_conversation_summary SET status='failed',error_code=?,model=?,input_tokens=?,output_tokens=?,updated_at=clock_timestamp(),cooldown_until=clock_timestamp()+interval '10 minutes' WHERE summary_id=? AND status='running'",
                code,reply==null?null:reply.model(),reply==null?null:reply.inputTokens(),reply==null?null:reply.outputTokens(),id);
        }
    }
    /** A transparent, bounded extractive fallback; originals remain the authority and stay archived. */
    static JsonNode sourceExcerpt(JsonNode input) {
        var items=JSON.createArrayNode();var messages=new ArrayList<JsonNode>();input.path("messages").forEach(messages::add);
        Collections.reverse(messages);int used=0;
        for(var message:messages) {
            String q=message.path("question").asText(),id=message.path("turnId").asText();
            for(var passage:ConversationHistoryText.ranked(q,List.of())) {
                String text=passage.text();
                if(containsCredential(text))continue;
                int cost=bytes(JSON.valueToTree(text));if(cost>800||used+cost>2800)continue;
                items.insert(0,object("kind",text.matches("(?s).*(?:更正|改为|改成|撤回).*" )?"correction":"fact","text",text,"turnIds",List.of(id)));
                used+=cost;break;
            }
            if(items.size()>=4)break;
        }
        return object("format_version",4,"overview","自动摘要暂不可用，以下为用户原文摘录，尚未核验；完整对话仍可回看。","items",items);
    }
    static boolean containsCredential(String text) {
        return text.matches("(?is).*(?:(?:api[_ -]?key|password|token|secret|密码|密钥|口令)\\s*(?:[:=：]|是|为)\\s*\\S+|bearer\\s+[a-z0-9_.-]+|sk-[a-z0-9]).*");
    }
    JsonNode failedExcerpt(String session,Map<String,Object> latest) {
        if(latest==null||!"failed".equals(latest.get("status"))||latest.get("input")==null)return JSON.nullNode();
        if(!Objects.equals(latest.get("source_fingerprint"),fingerprint(session,((Number)latest.get("covered_through")).longValue())))return JSON.nullNode();
        try{return validate(sourceExcerpt(json(latest.get("input"))),json(latest.get("input")));}
        catch(IllegalStateException invalid){return JSON.nullNode();}
    }
    static JsonNode validate(JsonNode document,JsonNode input) {
        if(document==null||!document.isObject()||!document.path("overview").isTextual()||!document.path("items").isArray()
            ||document.path("items").size()>8||bytes(object("overview",document.path("overview"),"items",document.path("items")))>6000)throw new IllegalStateException("SUMMARY_INVALID_OUTPUT");
        var allowed=new HashSet<String>();for(var m:input.path("messages"))allowed.add(m.path("turnId").asText());
        for(var item:input.path("previousSummary").path("items"))for(var id:item.path("turnIds"))allowed.add(id.asText());
        for(var a:input.path("previousSummary").path("anchors"))allowed.add(a.path("turnId").asText());
        if(!ConversationHistoryText.balanced(document.path("overview").asText()))throw new IllegalStateException("SUMMARY_INVALID_OUTPUT");
        if(document.path("format_version").asInt()>=2)validateNumbers(document,input);
        var clean=object("format_version",4,"overview",document.path("overview").asText());var items=JSON.createArrayNode();
        for(var item:document.path("items")) {
            if(!Set.of("fact","decision","correction","open_question","exercise").contains(item.path("kind").asText())||!item.path("text").isTextual()
                ||item.path("text").asText().isBlank()||!item.path("turnIds").isArray()||item.path("turnIds").isEmpty())throw new IllegalStateException("SUMMARY_INVALID_OUTPUT");
            if(!ConversationHistoryText.balanced(item.path("text").asText()))throw new IllegalStateException("SUMMARY_INVALID_OUTPUT");
            for(var id:item.path("turnIds"))if(!id.isTextual()||!allowed.contains(id.asText()))throw new IllegalStateException("SUMMARY_INVALID_OUTPUT");
            items.add(object("kind",item.path("kind"),"text",item.path("text"),"turnIds",item.path("turnIds")));
        }
        clean.set("items",items);
        // Exact user corrections / task anchors survive rewriting. These remain historical data, not global preferences.
        var anchors=new LinkedHashMap<String,JsonNode>();
        for(var anchor:input.path("previousSummary").path("anchors"))if(!containsCredential(anchor.path("text").asText()))anchors.put(anchor.path("turnId").asText()+":"+anchor.path("start").asInt(-1),anchor);
        for(var message:input.path("messages")) {
            String id=message.path("turnId").asText(),question=message.path("question").asText();
            if(containsCredential(question))continue;
            if(!Pattern.compile("记住|更正|改为|改成|纠正|不要|不得|不能|必须|练习题|题目|暗号|代号|目标|预算|端口|截止|\\d+(?:\\.\\d+)?\\s*(?:元|克|毫升|GB|秒|分钟|天|月|年|%|人|个)").matcher(question).find())continue;
            if(bytes(object("turnId",id,"text",question))<=1800)anchors.put(id+":-1",object("turnId",id,"text",question));
            else {
                // Preserve ranked exact paragraphs from long questions, never clip a number or a sentence.
                var selected=ConversationHistoryText.ranked(question,List.of()).stream().limit(4).sorted(Comparator.comparingInt(ConversationHistoryText.Passage::start)).toList();
                for(var passage:selected)anchors.put(id+":"+passage.start(),ConversationHistoryText.quote(id,passage));
            }
        }
        var kept=JSON.createArrayNode();int used=0;var reversed=new ArrayList<>(anchors.values());Collections.reverse(reversed);
        for(var anchor:reversed)if(kept.size()<12&&used+bytes(anchor)<=3500){kept.insert(0,anchor);used+=bytes(anchor);}
        clean.set("anchors",kept);return clean;
    }
    static void validateNumbers(JsonNode document,JsonNode input) {
        var original=new StringBuilder();
        for(var message:input.path("messages"))original.append(message.path("question").asText()).append(' ').append(message.path("answer").asText()).append(' ');
        original.append(input.path("previousSummary").path("overview").asText());
        for(var item:input.path("previousSummary").path("items"))original.append(' ').append(item.path("text").asText());
        for(var anchor:input.path("previousSummary").path("anchors"))original.append(' ').append(anchor.path("text").asText());
        var allowed=numbers(original.toString());var text=new StringBuilder(document.path("overview").asText());
        for(var item:document.path("items"))text.append(' ').append(item.path("text").asText());
        if(!allowed.containsAll(numbers(text.toString())))throw new IllegalStateException("SUMMARY_INVALID_OUTPUT");
    }
    static Set<String> numbers(String text) {
        var values=new HashSet<String>();var matcher=Pattern.compile("[0-9]+(?:[.:/\\-][0-9]+)*%?").matcher(text);
        while(matcher.find()) {String number=matcher.group();if(number.length()>1)values.add(number);}
        return values;
    }
    static String render(JsonNode document) {
        var s=new StringBuilder(document.path("overview").asText());
        var names=Map.of("fact","事实","decision","决定","correction","更正","open_question","待解决","exercise","练习题");
        for(var item:document.path("items"))s.append("\n- ").append(names.getOrDefault(item.path("kind").asText(),"事项")).append("：").append(item.path("text").asText());
        // Exact anchors are sent separately, so they do not cause the narrative summary to overflow.
        return s.toString();
    }
    JsonNode history(AuthPrincipal p,String session,String question) {
        archive.accessible(session,p);var h=head(session);long covered=h==null?0:((Number)h.get("covered_through")).longValue();
        var doc=h==null?JSON.nullNode():json(h.get("document"));
        if(h==null) {var failed=db.queryForList("SELECT * FROM light_conversation_summary WHERE session_id=? ORDER BY revision DESC LIMIT 1",session);if(!failed.isEmpty())doc=failedExcerpt(session,failed.get(0));}
        int rawBudget=Math.max(TAIL_BYTES,TRIGGER_BYTES-(h==null?0:bytes(doc)));
        // Even if a small correction batch also indexed recent turns, keep their
        // full dialogue for referential followups; field coverage is not deletion.
        var selected=tail(session,0,rawBudget);
        Collections.reverse(selected);var history=JSON.createArrayNode();long first=Long.MAX_VALUE;boolean repeated=false;
        for(var t:selected){first=Math.min(first,t.seq());boolean duplicate=ConversationHistoryText.sameQuestion(t.question(),question);repeated|=duplicate;var pair=object("turnId",t.id(),"turnSequence",t.seq(),"question",t.question(),"answer",duplicate?"":t.answer());
            if(bytes(pair)>18000)pair=object("question",clip(t.question(),4000),"answer",clip(t.answer(),4000),"truncated",true);history.add(pair);}
        long omitted=db.queryForObject("SELECT count(*) FROM light_conversation_turn WHERE session_id=? AND status IN ('completed','failed') AND turn_seq>? AND turn_seq<?",Long.class,session,covered,first);
        var projection=facts.select(session,question);var recalled=facts.sources(session,projection,question,first);
        var seen=new HashSet<String>();for(var row:recalled)seen.add(row.path("turnId").asText());
        for(var row:lookback(session,first,question))if(!seen.contains(row.path("turnId").asText())&&bytes(recalled)+bytes(row)<9500){recalled.add(row);seen.add(row.path("turnId").asText());}
        return object("history",history,"summary",h==null?(doc.isNull()?"":render(doc)):h.get("summary_text"),"anchors",doc.path("anchors"),"lookback",recalled,
            "omitted",omitted>0||repeated||count(session)>history.size(),"view",view(session));
    }
    /** Same-session detail recovery only; no cross-session memory search or extra model call. */
    ArrayNode lookback(String session,long before,String question) {
        var terms=ConversationHistoryText.terms(question);var result=JSON.createArrayNode();if(terms.isEmpty()||before==0)return result;
        var args=new ArrayList<Object>(List.of(session,before));StringJoiner where=new StringJoiner(" OR ");
        for(String term:terms){where.add("strpos(lower(message),?)>0 OR (status='completed' AND strpos(lower(result->>'answer'),?)>0)");args.add(term);args.add(term);}
        var rows=db.query("SELECT turn_id,turn_seq,message,status,result::text FROM light_conversation_turn WHERE session_id=? AND turn_seq<? AND status IN ('completed','failed') AND ("+where+") ORDER BY turn_seq "+(question.matches("(?s).*(最早|最初|第一|最开始).*" )?"ASC":"DESC")+" LIMIT 128",
            (rs,n)->new Turn(rs.getString(1),rs.getLong(2),rs.getString(3),ConversationUserTurns.answer(rs.getString(4),json(rs.getString(5)))),args.toArray());
        record Candidate(Turn turn,ConversationHistoryText.Passage passage,boolean user,int score) {}
        var candidates=new ArrayList<Candidate>();
        for(var turn:rows) {
            if(ConversationHistoryText.sameQuestion(turn.question(),question))continue;
            for(var passage:ConversationHistoryText.ranked(turn.question(),terms))candidates.add(new Candidate(turn,passage,true,ConversationHistoryText.score(passage.text(),terms)*10+ConversationHistoryText.importance(passage.text())+10));
            for(var passage:ConversationHistoryText.ranked(turn.answer(),terms))candidates.add(new Candidate(turn,passage,false,ConversationHistoryText.score(passage.text(),terms)*5));
        }
        candidates.sort(Comparator.comparingInt(Candidate::score).reversed().thenComparing(Comparator.comparingLong((Candidate c)->c.turn().seq()).reversed()));
        var grouped=new LinkedHashMap<String,List<Candidate>>();int used=0,passages=0;
        for(var candidate:candidates) {
            String id=candidate.turn().id();var chosen=grouped.get(id);
            if(chosen==null&&grouped.size()>=4||chosen!=null&&chosen.size()>=4||passages>=8)continue;
            int cost=bytes(ConversationHistoryText.quote(id,candidate.passage()))+200;
            if(used+cost>9000)continue;
            grouped.computeIfAbsent(id,ignored->new ArrayList<>()).add(candidate);used+=cost;passages++;
        }
        for(var chosen:grouped.values()) {
            chosen.sort(Comparator.comparingInt(c->c.passage().start()));
            var questions=new ArrayList<String>();var answers=new ArrayList<String>();var ranges=JSON.createArrayNode();
            for(var c:chosen){(c.user()?questions:answers).add(c.passage().text());ranges.add(object("role",c.user()?"user":"assistant","start",c.passage().start(),"end",c.passage().end()));}
            var turn=chosen.get(0).turn();result.add(object("turnId",turn.id(),"turnSequence",turn.seq(),"question",String.join("\n[…原文间隔…]\n",questions),
                "answer",String.join("\n[…原文间隔…]\n",answers),"excerpted",true,"offsetUnit","utf16","sourceRanges",ranges));
        }
        return result;
    }
}
