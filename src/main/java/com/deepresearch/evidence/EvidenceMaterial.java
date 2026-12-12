package com.deepresearch.evidence;

import com.fasterxml.jackson.databind.JsonNode;
import java.util.*;
import static com.deepresearch.evidence.EvidenceJson.*;

/** Content/version identity for supplements; receipt IDs and read times are not material. */
public final class EvidenceMaterial {
    public static final String POLICY = "project-check-material-supplement/1";
    public static final String ERROR = "CHECK_SUPPLEMENT_NEEDS_NEW_ORIGINAL";
    private static final Set<String> RESEARCH = Set.of("search", "read_source", "recheck_version", "seek_counterevidence");
    private static final Set<String> INCIDENTAL = Set.of("artifact_id", "job_id", "completed_at", "started_at", "observed_at", "recorded_at", "duration_ms", "elapsed_ms");
    private static final List<String> READ_FIELDS = List.of("schema_version", "profile", "workspace", "workspace_revision", "base_snapshot_sha256", "operation", "path", "file_sha256", "start", "end", "total_lines", "complete_file", "content");
    private EvidenceMaterial() { }
    public static boolean needsResearch(JsonNode result) {
        for (var action : result.path("follow_up_actions")) if (RESEARCH.contains(action.path("action").asText())) return true;
        return false;
    }
    public static boolean hasNew(List<JsonNode> current, JsonNode previous) {
        var old = new HashSet<String>(); previous.forEach(e -> old.add(key(e)));
        return current.stream().map(EvidenceMaterial::key).anyMatch(k -> !old.contains(k));
    }
    public static String key(JsonNode evidence) {
        JsonNode snapshot=evidence.path("snapshot"), source=evidence.path("source");
        JsonNode content=JSON.valueToTree(snapshot.path("sha256").asText());
        if ("controlled_test".equals(source.path("kind").asText()) && "test_observation".equals(snapshot.path("kind").asText())
                && "test_result".equals(source.path("locator").path("kind").asText())) {
            try {
                var receipt=JSON.readTree(snapshot.path("text").asText());
                if (receipt.isObject() && "verification-receipt/1".equals(receipt.path("schema_version").asText())
                        && "project-workspace/1".equals(receipt.path("profile").asText())) {
                    var material=JSON.createObjectNode();
                    if ("read".equals(receipt.path("operation").asText()) && receipt.path("content").isTextual())
                        READ_FIELDS.forEach(field -> material.set(field,receipt.has(field)?receipt.get(field):JSON.nullNode()));
                    else receipt.fields().forEachRemaining(field -> { if(!INCIDENTAL.contains(field.getKey()))material.set(field.getKey(),field.getValue()); });
                    content=material;
                }
            } catch(com.fasterxml.jackson.core.JsonProcessingException ignored) { /* Literal malformed JSON remains distinct bytes. */ }
        }
        return canonical(object("kind",source.path("kind"),"snapshot_kind",snapshot.path("kind"),"content",content,
            "version",tag(evidence.path("applicability").path("version")),"valid_at",tag(evidence.path("applicability").path("valid_at"))));
    }
    private static JsonNode tag(JsonNode value) {
        return object("status",value.path("status"),"value","known".equals(value.path("status").asText())?value.path("value"):null);
    }
}
