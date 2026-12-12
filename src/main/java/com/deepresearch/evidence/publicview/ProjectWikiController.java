package com.deepresearch.evidence.publicview;

import com.deepresearch.service.UserContextService;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.http.CacheControl;
import org.springframework.http.ResponseEntity;
import org.springframework.util.MultiValueMap;
import org.springframework.web.bind.annotation.*;

import java.util.Map;

@ConditionalOnProperty(name = {"deepresearch.workflow.enabled", "deepresearch.agent.evidence.enabled"}, havingValue = "true")
@RestController
public class ProjectWikiController {
    private final ProjectWikiService wiki;
    private final UserContextService users;

    public ProjectWikiController(ProjectWikiService wiki, UserContextService users) {
        this.wiki = wiki;
        this.users = users;
    }

    @GetMapping("/api/research/projects/{projectId}/wiki")
    public ResponseEntity<ProjectWikiDtos.Wiki> get(@PathVariable String projectId,
                                                     @RequestParam MultiValueMap<String, String> params) {
        // Preserve repeated parameters exactly. A comma-separated string is not a selection of runs.
        var result = wiki.read(projectId, params.get("runId"), users.currentPrincipalRequired());
        return ResponseEntity.ok().cacheControl(CacheControl.noStore()).body(result);
    }

    @ExceptionHandler(ProjectWikiService.InvalidSelection.class)
    ResponseEntity<Map<String, String>> invalidSelection() { return error(400, "WIKI_RUN_SELECTION_INVALID"); }

    @ExceptionHandler(ProjectWikiService.NotFound.class)
    ResponseEntity<Map<String, String>> notFound() { return error(404, "WIKI_NOT_FOUND"); }

    @ExceptionHandler(ProjectWikiService.Unavailable.class)
    ResponseEntity<Map<String, String>> unavailable() { return error(409, "WIKI_EVIDENCE_UNAVAILABLE"); }

    @ExceptionHandler(EvidenceViewService.IntegrityFailure.class)
    ResponseEntity<Map<String, String>> invalid() { return error(409, "EVIDENCE_VIEW_INTEGRITY_INVALID"); }

    private ResponseEntity<Map<String, String>> error(int status, String code) {
        return ResponseEntity.status(status).cacheControl(CacheControl.noStore()).body(Map.of("errorCode", code));
    }
}
