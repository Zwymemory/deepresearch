package com.deepresearch.workflow;

import com.deepresearch.security.AuthPrincipal;
import com.fasterxml.jackson.databind.JsonNode;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Service;
import java.nio.charset.StandardCharsets;
import java.time.OffsetDateTime;
import java.util.*;
import static com.deepresearch.evidence.EvidenceJson.*;
import static com.deepresearch.workflow.ConversationService.*;

/** Owner-checked read-only browsing. A lost browser selection never deletes a conversation. */
@Service
public class ConversationArchive {
    private final JdbcTemplate db;
    public ConversationArchive(JdbcTemplate db){this.db=db;}
    Map<String,Object> owned(String id,AuthPrincipal p,boolean lock) {
        var rows=db.queryForList("SELECT * FROM light_conversation_session WHERE session_id=? AND tenant_id=? AND owner_id=?"+(lock?" FOR UPDATE":""),id,p.tenantId(),p.userId());
        if(rows.size()!=1)throw error(HttpStatus.NOT_FOUND,"CONVERSATION_NOT_FOUND");
        return rows.get(0);
    }
    Map<String,Object> source(String id,AuthPrincipal p) {
        var rows=db.queryForList("""
            SELECT r.project_id,w.question,w.final_response::text AS response
            FROM agent_workflow_run w JOIN agent_research_run r USING(run_id)
            JOIN research_project p ON p.project_id=r.project_id AND p.tenant_id=r.tenant_id AND p.owner_id=r.owner_id
            WHERE w.run_id=? AND r.tenant_id=? AND r.owner_id=? AND w.user_id=?
              AND w.status IN ('SUCCEEDED','INSUFFICIENT_EVIDENCE') AND w.final_response IS NOT NULL
            """,id,p.tenantId(),p.userId(),p.storageUserId());
        if(rows.size()!=1)throw error(HttpStatus.NOT_FOUND,"CONVERSATION_SOURCE_NOT_FOUND");return rows.get(0);
    }
    Map<String,Object> accessible(String id,AuthPrincipal p) {
        var row=owned(id,p,false);if(row.get("source_run_id")!=null)source((String)row.get("source_run_id"),p);return row;
    }
    static String encode(JsonNode value){return Base64.getUrlEncoder().withoutPadding().encodeToString(canonical(value).getBytes(StandardCharsets.UTF_8));}
    static JsonNode decode(String value) {
        try {if(value.length()>512)throw new IllegalArgumentException();return JSON.readTree(Base64.getUrlDecoder().decode(value));}
        catch(Exception invalid){throw error(HttpStatus.BAD_REQUEST,"CONVERSATION_CURSOR_INVALID");}
    }
    static int limit(int value){if(value<1||value>100)throw error(HttpStatus.BAD_REQUEST,"CONVERSATION_PAGE_INVALID");return value;}
    static String timestamp(Object value){return value instanceof java.sql.Timestamp t?t.toInstant().toString():value.toString();}
    public JsonNode list(AuthPrincipal p,int size,String cursor) {
        limit(size);var args=new ArrayList<Object>(List.of(p.tenantId(),p.userId()));String boundary="";
        if(cursor!=null&&!cursor.isBlank()) {
            var c=decode(cursor);
            try {args.add(OffsetDateTime.parse(c.path("at").asText()));if(c.path("id").asText().isBlank())throw new IllegalArgumentException();args.add(c.path("id").asText());}
            catch(Exception invalid){throw error(HttpStatus.BAD_REQUEST,"CONVERSATION_CURSOR_INVALID");}
            boundary=" AND (s.updated_at,s.session_id)<(?,?)";
        }
        args.add(size+1);
        var rows=db.queryForList("""
            SELECT s.*, (SELECT left(t.message,100) FROM light_conversation_turn t WHERE t.session_id=s.session_id ORDER BY t.turn_seq LIMIT 1) AS title,
              (SELECT count(*) FROM light_conversation_turn t WHERE t.session_id=s.session_id) AS turn_count
            FROM light_conversation_session s WHERE s.tenant_id=? AND s.owner_id=?
            """+boundary+" ORDER BY s.updated_at DESC,s.session_id DESC LIMIT ?",args.toArray());
        var items=JSON.createArrayNode();String next=null;
        for(int i=0;i<Math.min(size,rows.size());i++) {
            var r=rows.get(i);
            items.add(object("sessionId",r.get("session_id"),"title",r.get("title")==null?"新对话":r.get("title"),"sourceRunId",r.get("source_run_id"),
                "createdAt",timestamp(r.get("created_at")),"updatedAt",timestamp(r.get("updated_at")),"turnCount",r.get("turn_count"),"pending",r.get("active_turn_id")!=null));
            if(i==size-1&&rows.size()>size)next=encode(object("at",timestamp(r.get("updated_at")),"id",r.get("session_id")));
        }
        return object("items",items,"nextCursor",next);
    }
    public JsonNode page(AuthPrincipal p,String id,int size,String before) {
        limit(size);var row=accessible(id,p);var args=new ArrayList<Object>(List.of(id));String boundary="";
        if(before!=null&&!before.isBlank()) {
            var c=decode(before);if(!id.equals(c.path("session").asText())||!c.path("seq").canConvertToLong()||c.path("seq").asLong()<1)throw error(HttpStatus.BAD_REQUEST,"CONVERSATION_CURSOR_INVALID");
            boundary=" AND turn_seq<?";args.add(c.path("seq").asLong());
        }
        args.add(size+1);
        var rows=db.queryForList("SELECT turn_id,turn_seq,message,status,model_calls,result::text AS result,created_at FROM light_conversation_turn WHERE session_id=?"+boundary+" ORDER BY turn_seq DESC LIMIT ?",args.toArray());
        var turns=new ArrayList<JsonNode>();JsonNode pending=JSON.nullNode();long earliest=0;
        for(int i=0;i<Math.min(size,rows.size());i++) {
            var value=rows.get(i);earliest=((Number)value.get("turn_seq")).longValue();
            if(value.get("result")!=null)turns.add(parse((String)value.get("result")));
            else if("failed".equals(value.get("status")))turns.add(unknownTurn(value,id,(String)row.get("source_run_id")));
            else pending=object("turnId",value.get("turn_id"),"message",value.get("message"),"status","executing");
        }
        Collections.reverse(turns);boolean more=rows.size()>size;
        return object("sessionId",id,"sourceRunId",row.get("source_run_id"),"turns",turns,"pendingTurn",pending,"hasMore",more,
            "nextBefore",more?encode(object("session",id,"seq",earliest)):null);
    }
}
