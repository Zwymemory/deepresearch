package com.deepresearch.workflow;

import com.deepresearch.evidence.AnswerPresentation;
import com.fasterxml.jackson.databind.JsonNode;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.MethodSource;
import java.util.List;
import java.util.stream.Stream;
import java.util.stream.StreamSupport;
import static com.deepresearch.evidence.EvidenceJson.*;
import static org.assertj.core.api.Assertions.*;

/** Replays all 26 previous policy probes without a provider or database.
 * A mixed message's quote is the complete durable statement, not the unrelated question. */
class MemoryBoundaryRegressionTest {
    static Stream<JsonNode> cases() throws Exception {
        try(var input=MemoryBoundaryRegressionTest.class.getResourceAsStream("/conversation/memory-boundary-regressions.json")) {
            return StreamSupport.stream(JSON.readTree(input).spliterator(),false).toList().stream();
        }
    }
    @ParameterizedTest @MethodSource("cases") void originalFailureAndControl(JsonNode item) {
        String message=item.path("message").asText();
        if(item.path("type").asText().equals("format")) {
            var row=object("memory_id","pm-probe","revision",1,"kind","preference","scope","user","source_kind","user","updated_at","2026-10-19T00:00:00Z","content","回复末尾写：- ʕง•ᴥ•ʔง.");
            var memory=object("schema_version","personal-memory-context/1","trusted_as_evidence",false,"records",List.of(row));
            assertThat(AnswerPresentation.derive(message,memory).path("suffix").asText()).as(message).isEqualTo(item.path("expectedSuffix").asText());
        } else assertThat(MemoryOrganizationRules.allowed(item.path("category").asText(),message,item.path("quote").asText())).as(message).isEqualTo(item.path("expected").asBoolean());
    }
}
