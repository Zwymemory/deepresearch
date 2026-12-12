package com.deepresearch.workflow;

import com.deepresearch.service.UserContextService;
import com.fasterxml.jackson.databind.JsonNode;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.http.ResponseEntity;
import java.util.Map;
import java.util.List;

@RestController
@org.springframework.boot.autoconfigure.condition.ConditionalOnProperty(
        name={"deepresearch.workflow.enabled","deepresearch.agent.evidence.enabled"},havingValue="true")
public class ProjectWorkspaceController {
    private final ProjectWorkspaceService projects;
    private final UserContextService users;
    public ProjectWorkspaceController(ProjectWorkspaceService projects,UserContextService users) {
        this.projects=projects;this.users=users;
    }
    @GetMapping("/api/research/code-workspaces")
    public List<JsonNode> available() {return projects.available(users.currentPrincipalRequired());}
    @GetMapping("/api/research/agents/{runId}/code-workspace")
    public JsonNode review(@PathVariable String runId) {
        return projects.review(users.currentPrincipalRequired(),runId);
    }
    @ExceptionHandler(IllegalArgumentException.class)
    public ResponseEntity<Map<String,String>> rejected(IllegalArgumentException invalid) {
        String code=invalid.getMessage();
        return ResponseEntity.status(409).body(Map.of("errorCode",
                code!=null && code.matches("PROJECT_[A-Z_]+")?code:"PROJECT_REVIEW_UNAVAILABLE"));
    }
}
