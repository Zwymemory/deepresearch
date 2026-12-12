package com.deepresearch.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import org.springframework.web.bind.annotation.*;
import static com.deepresearch.workflow.LongTermMemoryDtos.*;
import static com.deepresearch.workflow.ResearchProgressSelectionDtos.*;

/** User-owned discovery and service-authenticated frozen source access. */
@RestController
public class LongTermMemoryController {
    private final LongTermMemoryService memory;
    private final WorkflowAccessService access;
    public LongTermMemoryController(LongTermMemoryService memory,WorkflowAccessService access) {this.memory=memory;this.access=access;}
    @PostMapping("/api/research/projects/{project}/memory/search")
    public JsonNode search(@PathVariable String project,@RequestBody Search request) {return memory.search(project,request);}
    @DeleteMapping("/api/research/projects/{project}/memory/index/{entry}")
    public JsonNode forget(@PathVariable String project,@PathVariable String entry,@RequestParam long indexRevision) {return memory.forget(project,entry,indexRevision);}
    @PostMapping("/internal/agent/memory/long-term/validate")
    public ValidationResult validate(@RequestHeader("Authorization") String token,@RequestBody ValidationRequest request) {access.authenticateInternal(token);return memory.validate(request);}
    @PostMapping("/internal/agent/memory/long-term/read")
    public JsonNode read(@RequestHeader("Authorization") String token,@RequestBody Read request) {access.authenticateInternal(token);return memory.read(request);}
    @PostMapping("/internal/agent/memory/long-term/query")
    public JsonNode query(@RequestHeader("Authorization") String token,@RequestBody Query request) {access.authenticateInternal(token);return memory.query(request);}
}
