package com.deepresearch.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import java.util.UUID;

/** Narrow transport contract; all scope comes from the principal or owned run. */
public final class LongTermMemoryDtos {
    private LongTermMemoryDtos() {}
    public record Search(String query, String topic, String version, Integer limit) {}
    public record Read(String runId, UUID claimToken, String projectionSha256,
                       String entryId, Long indexRevision, String sourceVersion, String originalSha256,
                       Integer start, Integer end) {}
    public record Query(String runId, UUID claimToken, String projectionSha256,
                        String query, String topic, String version, Integer limit,
                        Boolean ragflowCandidates) {}
    public record Projection(JsonNode context, JsonNode binding) {
        public Projection { context=context.deepCopy(); binding=binding.deepCopy(); }
        @Override public JsonNode context() { return context.deepCopy(); }
        @Override public JsonNode binding() { return binding.deepCopy(); }
    }
}
