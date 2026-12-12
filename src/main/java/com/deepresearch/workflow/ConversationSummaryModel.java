package com.deepresearch.workflow;

import com.fasterxml.jackson.databind.JsonNode;

/** Separate ledger/provider from conversational answers; never silently falls back to a paid model. */
public interface ConversationSummaryModel {
    record Reply(JsonNode document,String model,Long inputTokens,Long outputTokens) {}
    Reply summarize(JsonNode input);
}
