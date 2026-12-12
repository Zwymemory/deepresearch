package com.deepresearch.workflow;

import org.junit.jupiter.api.Test;
import static org.assertj.core.api.Assertions.*;
import static com.deepresearch.evidence.EvidenceJson.*;
import java.util.List;

class AgentReportProjectionTest {
    @Test void boundedLedgerReferencesFullClaimsWithoutLosingAnyQuoteAtFinalization() {
        var claims=JSON.valueToTree(List.of(object("claim",object("text","checked result"),
                "citations",List.of(object("quote",object("text","完整证据😀".repeat(9000)))))));
        var proof=object("run_id","owned-run","answer","已核验。","answer_sha256",sha("已核验。"),
                "terminal_status","INSUFFICIENT_EVIDENCE","report_status","partial",
                "claims",claims,"unfinished_goals",List.of("still unresolved"));
        var original=proof.deepCopy();var result=proof.deepCopy();
        AgentReportProjection.referenceClaims(result,proof);
        assertThat(canonical(result).getBytes(java.nio.charset.StandardCharsets.UTF_8).length).isLessThan(2000);
        assertThat(result.has("claims")).isFalse();
        assertThat(proof).isEqualTo(original);
        var restored=AgentReportProjection.restoreClaims(result,proof);
        assertThat(restored.path("claims")).isEqualTo(claims);
        assertThat(restored.path("terminal_status").asText()).isEqualTo("INSUFFICIENT_EVIDENCE");
        assertThat(restored.path("unfinished_goals")).isEqualTo(proof.path("unfinished_goals"));
        for(String field:List.of("run_id","answer_sha256","terminal_status","answer","report_status")) {
            var foreign=proof.deepCopy();foreign.put(field,"foreign");
            assertThatThrownBy(()->AgentReportProjection.restoreClaims(result,foreign))
                    .hasMessageContaining("publication claims proof invalid");
        }
        var changed=proof.deepCopy();changed.set("claims",JSON.createArrayNode());
        assertThatThrownBy(()->AgentReportProjection.restoreClaims(result,changed))
                .hasMessageContaining("publication claims proof invalid");
        var droppedGap=proof.deepCopy();droppedGap.set("unfinished_goals",JSON.createArrayNode());
        assertThatThrownBy(()->AgentReportProjection.restoreClaims(result,droppedGap))
                .hasMessageContaining("publication claims proof invalid");
        assertThat(AgentReportProjection.restoreClaims(original,proof)).isSameAs(original);
    }
    @Test void displayCopiesAreBoundedWhileAllCheckedClaimQuotesAndTheirHashAreRetained() {
        String quote="实际原文😀".repeat(700);
        var occurrence=object("evidence_id","e-1","quote",object("text",quote,"start",0,"end",quote.codePointCount(0,quote.length())),
            "disposition","adopted","source",object("title","actual source"));
        var citation=occurrence.deepCopy();citation.set("occurrences",JSON.valueToTree(List.of(occurrence,occurrence)));
        var checked=object("claims",List.of(object("claim",object("text","verified result"),"citations",List.of(occurrence))),"citations",List.of(citation),
            "report_status","partial","unfinished_goals",List.of("Unresolved real goal"));
        var untouched=checked.deepCopy();
        var result=checked.deepCopy();result.set("citation_details",checked.path("citations"));
        result.set("citationDetails",JSON.valueToTree(List.of(object("sourceId","owned-source","excerpt",quote+quote))));
        int beforeLength=canonical(result).length();
        AgentReportProjection.apply(result,checked);
        assertThat(checked).isEqualTo(untouched);
        assertThat(result.path("claims")).isEqualTo(checked.path("claims"));
        assertThat(result.path("unfinished_goals")).isEqualTo(checked.path("unfinished_goals"));
        assertThat(result.path("report_status").asText()).isEqualTo("partial");
        assertThat(result.has("citation_details")).isFalse();
        var preview=result.path("citationDetails").get(0);
        assertThat(preview.path("excerpt").asText().codePointCount(0,preview.path("excerpt").asText().length())).isEqualTo(1600);
        assertThat(preview.path("excerptTruncated").asBoolean()).isTrue();
        assertThat(result.path("citation_details_projection").path("original_sha256").asText()).isEqualTo(sha(canonical(checked.path("citations"))));
        assertThat(canonical(result).length()).isLessThan(beforeLength);
    }
    @Test void duplicateSmallQuotesAreShownOnceAndRetainOccurrenceCount() {
        var source=object("quote",object("text","same original"),"occurrences",List.of(object("quote",object("text","same original")),object("quote",object("text","same original"))));
        var checked=object("citations",List.of(source));
        var result=object("citationDetails",List.of(object("sourceId","s","excerpt","")));
        AgentReportProjection.apply(result,checked);
        assertThat(result.path("citationDetails").get(0).path("excerpt").asText()).isEqualTo("same original");
        assertThat(result.path("citationDetails").get(0).path("originalQuoteCount").asInt()).isEqualTo(2);
        assertThat(result.path("citationDetails").get(0).path("excerptTruncated").asBoolean()).isFalse();
    }
}
