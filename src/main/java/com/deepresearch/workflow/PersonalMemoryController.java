package com.deepresearch.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import org.springframework.web.bind.annotation.*;
import org.springframework.http.HttpStatus;
import static com.deepresearch.evidence.EvidenceJson.*;
import static com.deepresearch.workflow.ResearchProgressSelectionDtos.*;

@RestController
public class PersonalMemoryController {
    private final PersonalMemoryService memory;
    private final WorkflowAccessService access;
    public PersonalMemoryController(PersonalMemoryService memory,WorkflowAccessService access){this.memory=memory;this.access=access;}
    @GetMapping("/api/research/memories")
    public JsonNode list(@RequestParam(required=false) String projectId,@RequestParam(required=false) String q,
                        @RequestParam(defaultValue="false") boolean includeArchived){return memory.list(projectId,q,includeArchived);}
    @PostMapping("/api/research/memories") @ResponseStatus(HttpStatus.CREATED)
    public JsonNode create(@RequestBody PersonalMemoryService.Create body){return memory.create(body);}
    @PatchMapping("/api/research/memories/{id}")
    public JsonNode update(@PathVariable String id,@RequestBody PersonalMemoryService.Update body){return memory.update(id,body);}
    @DeleteMapping("/api/research/memories/{id}")
    public JsonNode archive(@PathVariable String id,@RequestParam long revision){var value=memory.archive(id,revision,true);return object("memory_id",id,"revision",value.path("revision"),"archived",true);}
    @PostMapping("/api/research/memories/{id}/restore")
    public JsonNode restore(@PathVariable String id,@RequestBody PersonalMemoryService.Revision body){return memory.archive(id,body.revision(),false);}
    @GetMapping("/api/research/memories/{id}/history")
    public JsonNode history(@PathVariable String id){return memory.history(id);}
    @GetMapping("/api/research/agents/{run}/personal-memory")
    public JsonNode used(@PathVariable String run){return memory.used(run);}
    @PostMapping("/internal/agent/memory/personal/validate")
    public ValidationResult validate(@RequestHeader("Authorization") String token,@RequestBody ValidationRequest body){access.authenticateInternal(token);return memory.validate(body);}
}
