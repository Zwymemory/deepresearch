package com.deepresearch.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import static com.deepresearch.workflow.ConversationService.withoutClosing;

/** A failed answer does not retract the committed user message. Never reuse its assistant output. */
final class ConversationUserTurns {
    private ConversationUserTurns() {}
    static boolean source(String status) {return "completed".equals(status)||"failed".equals(status);}
    static String answer(String status,JsonNode result) {
        return "completed".equals(status)&&result!=null&&!result.isNull()?withoutClosing(result):"";
    }
}
