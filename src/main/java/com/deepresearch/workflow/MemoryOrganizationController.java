package com.deepresearch.workflow;
import com.fasterxml.jackson.databind.JsonNode;
import org.springframework.web.bind.annotation.*;
@RestController
public class MemoryOrganizationController {
    private final MemoryOrganization memory;
    public MemoryOrganizationController(MemoryOrganization memory){this.memory=memory;}
    @ModelAttribute void requireStorage(){memory.requireStorage();}
    @GetMapping("/api/research/memory-organization")
    public JsonNode get(@RequestParam String sessionId,@RequestParam(required=false) String projectId){return memory.get(sessionId,projectId);}
    @PostMapping("/api/research/memory-organization")
    public JsonNode organize(@RequestBody MemoryOrganization.Organize body){return memory.organize(body);}
    @PostMapping("/api/research/memory-organization/{batch}/candidates/{candidate}")
    public JsonNode decide(@PathVariable String batch,@PathVariable String candidate,@RequestBody MemoryOrganization.Decide body){return memory.decide(batch,candidate,body);}
}
