package com.deepresearch.workflow;

import com.deepresearch.security.AuthPrincipal;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.web.server.ResponseStatusException;
import org.springframework.http.HttpStatus;
import java.util.*;
import java.util.regex.Pattern;
import static com.deepresearch.evidence.EvidenceJson.*;
import static com.deepresearch.workflow.ConversationService.*;

/** Owner-scoped, query-time recall. Searching never calls a model or promotes preferences. */
@Service
public class ConversationRecall {
    static final int INPUT_BYTES=12000;
    static final Pattern REQUESTED=Pattern.compile("上次|旧对话|历史对话|跨会话|之前聊|以前聊|还记得|记不记得|以前.*(?:方案|讨论)|之前.*(?:方案|对话)");
    static final Pattern NEGATED=Pattern.compile("(?:不要|不用|不需要|禁止)(?:再)?(?:回忆|回查|参考|读取|使用|搜索)(?:任何)?(?:旧对话|历史对话|以前的对话|之前的对话)");
    static final Pattern FOLLOW=Pattern.compile("它|那个|那么|那再|继续|再算|刚才|前面|回到");
    static final Pattern NEW_TOPIC=Pattern.compile("(?i)^\\s*(?:(?:现在|先|我们|请)\\s*)?(?:换个话题|换到|另一个问题|新话题|switch topics?\\b|new topic\\b)");
    static final Set<String> STOP=Set.of("上次","以前","之前","历史","对话","方案","回忆","回查","还记","记得","项目","计划","请把","请再","请用","不要","不用","本轮","问题","材料");
    private final JdbcTemplate db;private final ConversationArchive archive;private final ConversationFacts facts;
    public ConversationRecall(JdbcTemplate db,ConversationArchive archive,ConversationFacts facts){this.db=db;this.archive=archive;this.facts=facts;}
    record Selection(JsonNode view,JsonNode input,String source,String fingerprint,String question) {}
    static List<String> terms(String q){return ConversationHistoryText.terms(q.replaceAll("上次|旧对话|历史对话|跨会话|之前聊过|以前聊过|还记得|记不记得|那个|那份|方案|计划|之前|以前", " ")).stream().filter(t->!STOP.contains(t)).limit(24).toList();}
    static JsonNode empty(String status){return object("status",status,"candidates",List.of(),"recalledTurns",0,"trusted_as_evidence",false);}
    void accessible(AuthPrincipal p,String id){archive.accessible(id,p);}
    public JsonNode search(AuthPrincipal p,String q,String exclude,int limit) {
        if(q==null)q="";if(q.codePointCount(0,q.length())>500||limit<1||limit>10)throw error(HttpStatus.BAD_REQUEST,"CONVERSATION_RECALL_INVALID");
        if(exclude!=null)archive.accessible(exclude,p);
        final String query=q;var words=terms(q);var params=new ArrayList<Object>();params.add(q.toLowerCase(Locale.ROOT));params.add(q.toLowerCase(Locale.ROOT));
        String score="CASE WHEN EXISTS(SELECT 1 FROM light_conversation_topic k WHERE k.session_id=s.session_id AND (strpos(?,lower(k.name))>0 OR EXISTS(SELECT 1 FROM jsonb_array_elements_text(k.aliases) a WHERE length(a)>1 AND strpos(?,lower(a))>0))) THEN 100 ELSE 0 END";
        for(String term:words){score+=" + CASE WHEN EXISTS(SELECT 1 FROM light_conversation_turn m WHERE m.session_id=s.session_id AND m.status IN ('completed','failed') AND strpos(lower(m.message||' '||CASE WHEN m.status='completed' THEN coalesce(m.result->>'answer','') ELSE '' END),?)>0) THEN 4 ELSE 0 END + CASE WHEN EXISTS(SELECT 1 FROM light_conversation_summary h WHERE h.session_id=s.session_id AND h.status='ready' AND strpos(lower(h.summary_text),?)>0) THEN 2 ELSE 0 END";params.add(term);params.add(term);}
        params.add(p.tenantId());params.add(p.userId());params.add(exclude==null?"":exclude);
        var rows=db.queryForList("SELECT * FROM (SELECT s.session_id,s.updated_at,(SELECT left(m.message,100) FROM light_conversation_turn m WHERE m.session_id=s.session_id AND m.status IN ('completed','failed') ORDER BY m.turn_seq LIMIT 1) AS title,"+score+" AS score FROM light_conversation_session s WHERE s.tenant_id=? AND s.owner_id=? AND s.session_id<>? AND EXISTS(SELECT 1 FROM light_conversation_turn m WHERE m.session_id=s.session_id AND m.status IN ('completed','failed'))) ranked "+(words.isEmpty()?(q.isBlank()?"":"WHERE EXISTS(SELECT 1 FROM light_conversation_topic k WHERE k.session_id=ranked.session_id) OR EXISTS(SELECT 1 FROM light_conversation_turn m WHERE m.session_id=ranked.session_id AND m.status IN ('completed','failed') AND m.message ~ '方案|计划|工程') "):"WHERE score>0 ")+"ORDER BY score DESC,updated_at DESC,session_id LIMIT 40",params.toArray());
        var items=JSON.createArrayNode();
        var knownNames=db.queryForList("SELECT DISTINCT k.name FROM light_conversation_topic k JOIN light_conversation_session s USING(session_id) WHERE s.tenant_id=? AND s.owner_id=? AND strpos(lower(?),lower(k.name))>0 LIMIT 32",String.class,p.tenantId(),p.userId(),q);
        // A name discovered in one source also identifies unquoted same-name sources.
        // Do this before strong-match filtering; otherwise a quoted title can hide an ambiguity.
        var sharedLabels=new LinkedHashSet<String>(knownNames);
        for(var row:rows) {
            String title=row.get("title").toString();
            var quoted=Pattern.compile("[“\"]([^”\"]{2,40})[”\"]").matcher(title);
            while(quoted.find())if(qTextContains(q,quoted.group(1)))sharedLabels.add(quoted.group(1));
            var declared=Pattern.compile("(?:也叫|名为|名称为|项目叫|方案叫)[“\"]?([^，。；：:\"”\\n]{2,30})").matcher(title);
            while(declared.find())if(qTextContains(q,declared.group(1)))sharedLabels.add(declared.group(1));
        }
        for(var row:rows) {
            String id=row.get("session_id").toString();try{archive.accessible(id,p);}catch(ResponseStatusException denied){continue;}
            var matched=JSON.createArrayNode();for(var t:facts.topics(id))if(ConversationFacts.names(t).stream().anyMatch(n->qTextContains(query,n)))matched.add(t.get("name").toString());
            // The preview is original user text, never a generated summary or assistant assertion.
            String title=row.get("title").toString();int confidence=((Number)row.get("score")).intValue();
            var labels=new LinkedHashSet<String>(sharedLabels);String prefix=title.split("[：:。\\n]",2)[0].replaceAll("^[“\"]|[”\"]$","").trim();
            if(prefix.length()>=2&&prefix.length()<=30&&qTextContains(q,prefix))labels.add(prefix);
            var quoted=Pattern.compile("[“\"]([^”\"]{2,40})[”\"]").matcher(title);while(quoted.find())if(qTextContains(q,quoted.group(1)))labels.add(quoted.group(1));
            for(String label:labels)if(db.queryForObject("SELECT EXISTS(SELECT 1 FROM light_conversation_turn WHERE session_id=? AND status IN ('completed','failed') AND strpos(message,?)>0)",Boolean.class,id,label)){confidence=Math.max(confidence,100);if(!matched.toString().contains(label))matched.add(label);}
            String excerpt=preview(id,words);items.add(object("sessionId",id,"title",row.get("title"),"updatedAt",ConversationArchive.timestamp(row.get("updated_at")),"matchedTopics",matched,"excerpt",excerpt,"score",confidence));
        }
        var ranked=new ArrayList<JsonNode>();items.forEach(ranked::add);boolean strong=ranked.stream().anyMatch(n->n.path("score").asInt()>=100);
        ranked.sort(Comparator.comparingInt((JsonNode n)->n.path("score").asInt()).reversed());items.removeAll();
        ranked.stream().filter(n->!strong||n.path("score").asInt()>=100).limit(limit).forEach(items::add);
        return object("items",items,"modelCalls",0,"trusted_as_evidence",false);
    }
    static String qSafe(String q){return q==null?"":q;}
    static boolean qTextContains(String q,String name){return name.length()>1&&ConversationFacts.normalized(q).contains(ConversationFacts.normalized(name));}
    List<Map<String,Object>> rankedTurns(String session,String question,int limit) {
        var args=new ArrayList<Object>();String score="0";
        for(String word:terms(question)){score+=" + CASE WHEN strpos(lower(message),?)>0 THEN 2 ELSE 0 END + CASE WHEN strpos(lower(CASE WHEN status='completed' THEN coalesce(result->>'answer','') ELSE '' END),?)>0 THEN 1 ELSE 0 END";args.add(word);args.add(word);}
        args.add(session);args.add(limit);
        return db.queryForList("SELECT *,"+score+" AS match_score FROM light_conversation_turn WHERE session_id=? AND status IN ('completed','failed') ORDER BY match_score DESC,turn_seq DESC LIMIT ?",args.toArray());
    }
    String preview(String session,List<String> words) {
        var rows=rankedTurns(session,String.join(" ",words),1);if(rows.isEmpty())return "";
        var passages=ConversationHistoryText.passages(rows.get(0).get("message").toString());
        var best=passages.stream().max(Comparator.comparingInt(p->ConversationHistoryText.score(p.text(),words))).orElse(null);
        if(best==null)return "";return best.text().codePoints().limit(140).collect(StringBuilder::new,StringBuilder::appendCodePoint,StringBuilder::append).toString();
    }
    Selection resolve(AuthPrincipal p,ConversationService.Request req,String current) {
        if(Boolean.FALSE.equals(req.historyRecall())||NEGATED.matcher(req.message()).find())return new Selection(empty("DISABLED"),JSON.nullNode(),null,null,req.message());
        String source=nullable(req.recallSessionId()),lookupQuestion=req.message();
        boolean requested=REQUESTED.matcher(req.message()).find();
        long count=db.queryForObject("SELECT count(*) FROM light_conversation_turn WHERE session_id=? AND status IN ('completed','failed')",Long.class,current);
        if(source==null&&count>0) {
            var previous=db.queryForList("SELECT result->'context'->'crossSessionMemory' AS recall FROM light_conversation_turn WHERE session_id=? AND status IN ('completed','failed') ORDER BY turn_seq DESC LIMIT 8",current);
            for(var row:previous)if(row.get("recall")!=null){var recall=parse(row.get("recall").toString());if(!"USED".equals(recall.path("status").asText()))continue;
                String prior=recall.path("sourceSessionId").asText();boolean relevant=!requested&&FOLLOW.matcher(req.message()).find()&&!NEW_TOPIC.matcher(req.message()).find();
                if(!relevant)for(var t:facts.topics(prior))if(ConversationFacts.names(t).stream().anyMatch(n->qTextContains(req.message(),n)))relevant=true;
                if(relevant&&!requested){source=prior;var names=new ArrayList<String>();for(var n:recall.path("matchedTopics"))names.add(n.asText());lookupQuestion=req.message()+" "+String.join(" ",names);break;}
            }
            if(source==null&&!req.message().matches("(?s).*(?:旧对话|历史对话|跨会话|之前聊|以前聊).*"))requested=false;
        }
        if(source==null&&!requested)return new Selection(empty("NOT_REQUESTED"),JSON.nullNode(),null,null,req.message());
        if(source==null) {
            var candidates=search(p,req.message().codePoints().limit(500).collect(StringBuilder::new,StringBuilder::appendCodePoint,StringBuilder::append).toString(),current,5).path("items");
            if(candidates.size()!=1||candidates.get(0).path("score").asInt()<100)return new Selection(object("status",candidates.isEmpty()?"EMPTY":"SELECTION_REQUIRED","candidates",candidates,"recalledTurns",0,"trusted_as_evidence",false),JSON.nullNode(),null,null,req.message());
            source=candidates.get(0).path("sessionId").asText();
        }
        if(source.equals(current))throw error(HttpStatus.BAD_REQUEST,"CONVERSATION_RECALL_SELF");
        var input=material(p,source,lookupQuestion);
        var matched=JSON.createArrayNode();for(var t:input.path("topic_facts").path("topics"))matched.add(t.path("name"));
        var view=object("status","USED","sourceSessionId",source,"title",input.path("title"),"matchedTopics",matched,"candidates",List.of(),"recalledTurns",input.path("user_sources").size(),"trusted_as_evidence",false);
        return new Selection(view,input,source,sha(canonical(input)),lookupQuestion);
    }
    JsonNode material(AuthPrincipal p,String source,String question) {
        archive.accessible(source,p);String title=db.queryForObject("SELECT left(message,100) FROM light_conversation_turn WHERE session_id=? AND status IN ('completed','failed') ORDER BY turn_seq LIMIT 1",String.class,source);
        var selected=(com.fasterxml.jackson.databind.node.ObjectNode)facts.select(source,question);
        if(selected.path("topics").isEmpty())selected=(com.fasterxml.jackson.databind.node.ObjectNode)facts.select(source,question+" "+title);
        var topics=(ArrayNode)selected.path("topics");
        while(bytes(selected)>6500&&!topics.isEmpty()) {var last=topics.get(topics.size()-1);var fields=(ArrayNode)last.path("fields");if(fields.size()>1)fields.remove(fields.size()-1);else topics.remove(topics.size()-1);}
        var quotes=JSON.createArrayNode();var answers=JSON.createArrayNode();var data=object("sourceSessionId",source,"title",title,"topic_facts",selected,"user_sources",quotes,"historical_answers",answers,"trusted_as_evidence",false);
        // object() copies nodes; bind the bounded builders directly before mutating them.
        data.set("user_sources",quotes);data.set("historical_answers",answers);
        var seen=new HashSet<String>();
        for(var quote:facts.sources(source,selected,question,Long.MAX_VALUE)) {quotes.add(quote);if(bytes(data)>INPUT_BYTES){quotes.remove(quotes.size()-1);break;}seen.add(quote.path("turnId").asText());}
        for(var row:rankedTurns(source,question,16)) {
            String id=row.get("turn_id").toString();if(seen.contains(id))continue;
            String raw=row.get("message").toString();var passages=new ArrayList<>(ConversationHistoryText.passages(raw));
            passages.sort(Comparator.comparingInt((ConversationHistoryText.Passage x)->ConversationHistoryText.score(x.text(),terms(question))).reversed());
            if(passages.isEmpty())continue;var best=passages.get(0);
            var quote=object("turnId",id,"turnSequence",row.get("turn_seq"),"question",best.text(),"sourceSha256",sha(raw),"offsetUnit","utf16","sourceRanges",List.of(object("role","user","start",best.start(),"end",best.end())),"excerpted",best.text().length()!=raw.length());
            quotes.add(quote);if(bytes(data)>INPUT_BYTES){quotes.remove(quotes.size()-1);continue;}seen.add(id);
            if(answers.size()<2&&"completed".equals(row.get("status"))&&row.get("result")!=null) {
                String a=withoutClosing(parse(row.get("result").toString()));var old=object("turnId",id,"answer",a.codePoints().limit(600).collect(StringBuilder::new,StringBuilder::appendCodePoint,StringBuilder::append).toString(),"trusted_as_evidence",false);
                answers.add(old);if(bytes(data)>INPUT_BYTES)answers.remove(answers.size()-1);
            }
            if(quotes.size()>=8)break;
        }
        var ordered=new ArrayList<JsonNode>();quotes.forEach(ordered::add);ordered.sort(Comparator.comparingLong(n->n.path("turnSequence").asLong()));quotes.removeAll();ordered.forEach(quotes::add);
        if(quotes.isEmpty()&&topics.isEmpty())throw error(HttpStatus.CONFLICT,"CONVERSATION_RECALL_UNAVAILABLE");return data;
    }
    void validate(AuthPrincipal p,Selection selected) {
        if(selected.source()!=null&&!selected.fingerprint().equals(sha(canonical(material(p,selected.source(),selected.question())))))throw error(HttpStatus.CONFLICT,"CONVERSATION_RECALL_CHANGED");
    }
}
