package com.deepresearch.workflow;

import org.junit.jupiter.api.Test;
import java.util.List;
import static com.deepresearch.evidence.EvidenceJson.*;
import static org.assertj.core.api.Assertions.*;

class ConversationSummaryExcerptTest {
    @Test void fallbackPreservesExactUserNumbersAndExcludesSecretsAndAssistantAssertions() {
        var input=object("messages",List.of(
            object("turnId","one","question","天湖笔记站：预算3200元，目前只是计划。","answer","预算99999元，已上线。"),
            object("turnId","two","question","临时预算口令token=PRIVATE_TEST_ONLY。","answer","do not use")));
        var excerpt=ConversationSummaries.validate(ConversationSummaries.sourceExcerpt(input),input);
        assertThat(excerpt.toString()).contains("3200元","只是计划").doesNotContain("PRIVATE_TEST_ONLY","99999","已上线");
        assertThat(ConversationSummaries.render(excerpt)).contains("原文摘录");
    }
    @Test void failedUserTurnNeverSuppliesAnAssistantAnswerEvenIfPartialOutputIsStored() {
        var result=object("answer","PRIVATE_PARTIAL_OUTPUT");
        assertThat(ConversationUserTurns.answer("failed",result)).isEmpty();
        assertThat(ConversationUserTurns.answer("executing",result)).isEmpty();
        assertThat(ConversationUserTurns.answer("completed",result)).isEqualTo("PRIVATE_PARTIAL_OUTPUT");
        assertThat(ConversationUserTurns.source("failed")).isTrue();assertThat(ConversationUserTurns.source("executing")).isFalse();
    }
}
