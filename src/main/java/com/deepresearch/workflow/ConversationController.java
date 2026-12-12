package com.deepresearch.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import jakarta.validation.Valid;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.server.ResponseStatusException;
import org.springframework.jdbc.CannotGetJdbcConnectionException;
import org.springframework.transaction.CannotCreateTransactionException;
import org.springframework.transaction.TransactionSystemException;
import org.springframework.dao.DataAccessResourceFailureException;
import java.sql.SQLException;
import java.util.Map;

@RestController
@RequestMapping("/api/conversation")
public class ConversationController {
    private final ConversationService service;
    public ConversationController(ConversationService service){this.service=service;}
    @ModelAttribute void requireStorage(){service.requireStorage();}
    @PostMapping("/turns")
    public JsonNode turn(@RequestHeader("Idempotency-Key") String key,@RequestBody @Valid ConversationService.Request request) {
        return service.turn(key,request);
    }
    @GetMapping("/history-search") public JsonNode historySearch(@RequestParam(defaultValue="") String q,@RequestParam(required=false) String excludeSessionId,@RequestParam(defaultValue="5") int limit){return service.historySearch(q,excludeSessionId,limit);}
    @GetMapping("/sessions") public JsonNode sessions(@RequestParam(defaultValue="20") int limit,@RequestParam(required=false) String cursor){return service.sessions(limit,cursor);}
    @GetMapping("/sessions/{session}") public JsonNode session(@PathVariable String session,@RequestParam(defaultValue="40") int limit,@RequestParam(required=false) String before){return service.session(session,limit,before);}
    @GetMapping("/sessions/{session}/summary") public JsonNode summary(@PathVariable String session){return service.summary(session);}
    @GetMapping("/sessions/{session}/facts") public JsonNode facts(@PathVariable String session){return service.facts(session);}
    @GetMapping("/sessions/{session}/facts/{topic}/history") public JsonNode factHistory(@PathVariable String session,@PathVariable String topic,@RequestParam String field){return service.factHistory(session,topic,field);}
    @PostMapping("/sessions/{session}/summary") public ResponseEntity<JsonNode> organize(@PathVariable String session){return ResponseEntity.accepted().body(service.organize(session));}
    @ExceptionHandler(ResponseStatusException.class)
    ResponseEntity<Map<String,String>> rejected(ResponseStatusException error) {
        return ResponseEntity.status(error.getStatusCode()).body(Map.of("errorCode",error.getReason()==null?"CONVERSATION_INVALID":error.getReason()));
    }
    @ExceptionHandler({CannotGetJdbcConnectionException.class,CannotCreateTransactionException.class,TransactionSystemException.class,DataAccessResourceFailureException.class})
    ResponseEntity<Map<String,String>> storageUnavailable(Exception error) {
        if (error instanceof TransactionSystemException t && !connectionFailure(t.getApplicationException()==null?t:t.getApplicationException())) throw t;
        return ResponseEntity.status(503).body(Map.of("errorCode","CONVERSATION_STORAGE_UNAVAILABLE"));
    }
    private boolean connectionFailure(Throwable e){for(int i=0;i<8&&e!=null;i++,e=e.getCause()){if(e instanceof SQLException s&&s.getSQLState()!=null&&s.getSQLState().startsWith("08"))return true;}return false;}
}
