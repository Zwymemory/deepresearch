package com.deepresearch.evidence;

import com.fasterxml.jackson.databind.JsonNode;
import java.util.ArrayList;
import java.util.List;
import org.junit.jupiter.api.Test;

import static com.deepresearch.evidence.EvidenceJson.*;
import static org.assertj.core.api.Assertions.*;

class KnowledgeDocumentWindowTest {
    static final EvidenceAuthority.Candidate CANDIDATE = new EvidenceAuthority.Candidate(
            "source", "knowledge", null, "dataset", "document", "target", "Guide", "search");

    static JsonNode row(String id, String text) {
        return object("id", id, "document_id", "document", "dataset_id", "dataset",
                "available", true, "content", text, "positions", List.of(List.of(1, 0, 0, 0, 0)));
    }
    static JsonNode page(int total, List<JsonNode> rows) {
        return object("doc", object("id", "document", "dataset_id", "dataset", "run", "DONE"),
                "total", total, "chunks", rows);
    }
    static SourceReader.Document select(String target, List<JsonNode> pages) {
        return KnowledgeDocumentWindow.select(CANDIDATE,
                object("id", "target", "doc_id", "document", "kb_id", "dataset", "content_with_weight", target), target, pages);
    }

    @Test void completeShortParsedDocumentIncludesAdjacentHistoryBoundaryWithExactOffsetsAndHashes() {
        String first = "# Reading a report 🧪\nSearch previews do not replace originals.";
        String second = "Historical references do not replace current source verification.";
        String third = "References: original guide.";
        var result = select(first, List.of(page(3, List.of(row("target", first), row("second", second), row("third", third)))));
        assertThat(result.text()).isEqualTo(first + "\n\n" + second + "\n\n" + third);
        assertThat(result.locator().path("included_chunk_ids")).isEqualTo(JSON.valueToTree(List.of("target", "second", "third")));
        assertThat(result.locator().path("complete_available_parsed_document").asBoolean()).isTrue();
        assertThat(result.locator().path("extent").asText()).isEqualTo("all_available_noncompiled_parsed_chunks");
        assertThat(result.locator().path("snapshot_sha256").asText()).isEqualTo(sha(result.text()));
        assertThat(result.rawResponseHash()).isEqualTo(result.locator().path("raw_response_sha256").asText());
        assertThat(result.rawResponseHash()).isNotEqualTo(sha(result.text()));
        assertThat(result.truncated()).isFalse();
        assertThat(result.verifiedObservation()).isFalse();
        for (JsonNode chunk : result.locator().path("included_chunks")) {
            int start = chunk.path("snapshot_start_codepoint").asInt(), end = chunk.path("snapshot_end_codepoint").asInt();
            String text = result.text().substring(result.text().offsetByCodePoints(0, start), result.text().offsetByCodePoints(0, end));
            assertThat(sha(text)).isEqualTo(chunk.path("original_sha256").asText());
        }
    }

    @Test void longDocumentChoosesContiguousWholeChunksAroundTargetWithoutClippingUnicode() {
        String large = "🧪".repeat(4000);
        var result = select(large, List.of(page(5, List.of(row("before2", large), row("before", large),
                row("target", large), row("after", large), row("after2", large)))));
        assertThat(result.text().codePointCount(0, result.text().length())).isEqualTo(8002);
        assertThat(result.locator().path("included_chunk_ids")).isEqualTo(JSON.valueToTree(List.of("before", "target")));
        assertThat(result.locator().path("start_chunk_index").asInt()).isEqualTo(1);
        assertThat(result.locator().path("end_chunk_index_exclusive").asInt()).isEqualTo(3);
        assertThat(result.truncated()).isTrue();
        assertThat(result.locator().path("extent").asText()).isEqualTo("bounded_contiguous_chunk_window");
    }

    @Test void oversizeAdjacentChunkDoesNotHideSmallerContiguousOtherSide() {
        String target = "Requested original.";
        var result = select(target, List.of(page(3, List.of(row("large", "x".repeat(10001)),
                row("target", target), row("right", "Necessary condition.")))));
        assertThat(result.text()).isEqualTo(target + "\n\nNecessary condition.");
        assertThat(result.locator().path("included_chunk_ids")).isEqualTo(JSON.valueToTree(List.of("target", "right")));
        assertThat(result.truncated()).isTrue();
    }

    @Test void targetBeyondScanBoundRetainsOnlyVerifiedTargetAndExplicitPartialExtent() {
        var pages = new ArrayList<JsonNode>();
        for (int p = 0; p < 4; p++) {
            var rows = new ArrayList<JsonNode>();
            for (int i = 0; i < 64; i++) rows.add(row("chunk-" + (p * 64 + i), "Original " + i));
            pages.add(page(1000, rows));
        }
        var result = select("Actual target beyond scan", pages);
        assertThat(result.text()).isEqualTo("Actual target beyond scan");
        assertThat(result.locator().path("included_chunk_ids")).isEqualTo(JSON.valueToTree(List.of("target")));
        assertThat(result.locator().path("extent").asText()).isEqualTo("target_outside_bounded_scan");
        assertThat(result.locator().path("start_chunk_index").isNull()).isTrue();
        assertThat(result.truncated()).isTrue();
    }

    @Test void partialListingLocatesTargetOnFourthPageAndNeverClaimsWholeDocument() {
        var pages = new ArrayList<JsonNode>();
        for (int p = 0; p < 4; p++) {
            var rows = new ArrayList<JsonNode>();
            for (int i = 0; i < 64; i++) rows.add(row(p == 3 && i == 50 ? "target" : "chunk-" + (p * 64 + i), "Original"));
            pages.add(page(1000, rows));
        }
        var result = select("Original", pages);
        assertThat(result.locator().path("included_chunk_ids").toString()).contains("target");
        assertThat(result.locator().path("complete_available_parsed_document").asBoolean()).isFalse();
        assertThat(result.truncated()).isTrue();
        assertThat(result.text().codePointCount(0, result.text().length())).isLessThanOrEqualTo(10000);
    }

    @Test void numerousTinyChunksAndHugePositionsStayBoundedWithoutDroppingTarget() {
        var rows = new ArrayList<JsonNode>();
        var positions = new ArrayList<List<Integer>>();
        for (int i = 0; i < 10000; i++) positions.add(List.of(i, 0, 0, 0, 0));
        for (int i = 0; i < 64; i++) {
            var chunk = (com.fasterxml.jackson.databind.node.ObjectNode) row(i == 30 ? "target" : "row-" + i, "x");
            chunk.set("positions", JSON.valueToTree(positions)); rows.add(chunk);
        }
        var result = select("x", List.of(page(64, rows)));
        assertThat(result.locator().path("included_chunk_ids").size()).isEqualTo(32);
        assertThat(result.locator().path("included_chunk_ids").toString()).contains("target");
        assertThat(result.truncated()).isTrue();
        assertThat(result.locator().path("complete_available_parsed_document").asBoolean()).isFalse();
        assertThat(canonical(result.locator()).getBytes(java.nio.charset.StandardCharsets.UTF_8).length).isLessThan(16000);
        for (JsonNode included : result.locator().path("included_chunks")) {
            assertThat(included.has("positions")).isFalse();
            assertThat(included.path("positions_sha256").asText()).isEqualTo(sha(canonical(JSON.valueToTree(positions))));
        }
    }

    @Test void foreignDocumentDatasetAndConflictingIdentityAliasesFailClosed() {
        for (String key : List.of("document_id", "dataset_id", "doc_id", "kb_id")) {
            var foreign = (com.fasterxml.jackson.databind.node.ObjectNode) row("neighbor", "Foreign original");
            foreign.put(key, "foreign");
            assertThatThrownBy(() -> select("Actual", List.of(page(2, List.of(row("target", "Actual"), foreign)))))
                    .hasMessageContaining("SOURCE_KB_IDENTITY_CHANGED");
        }
        var foreignDoc = (com.fasterxml.jackson.databind.node.ObjectNode) page(1, List.of(row("target", "Actual")));
        ((com.fasterxml.jackson.databind.node.ObjectNode) foreignDoc.path("doc")).put("id", "foreign");
        assertThatThrownBy(() -> select("Actual", List.of(foreignDoc))).hasMessageContaining("SOURCE_KB_IDENTITY_CHANGED");
    }

    @Test void changedTargetAliasConflictDisabledAndCompiledRowsFailClosed() {
        assertThatThrownBy(() -> select("Actual", List.of(page(1, List.of(row("target", "Changed"))))))
                .hasMessageContaining("SOURCE_KB_CONTEXT_CHANGED");
        for (String key : List.of("content_with_weight", "available", "compile_kwd")) {
            var modified = (com.fasterxml.jackson.databind.node.ObjectNode) row("target", "Actual");
            if (key.equals("available")) modified.put(key, false);
            else modified.put(key, "Different");
            assertThatThrownBy(() -> select("Actual", List.of(page(1, List.of(modified))))).isInstanceOf(EvidenceException.class);
        }
    }

    @Test void missingTargetDuplicateChunksAndIncompletePaginationDoNotBecomeEvidence() {
        assertThatThrownBy(() -> select("Actual", List.of(page(1, List.of(row("other", "Other"))))))
                .hasMessageContaining("SOURCE_KB_CONTEXT_CHANGED");
        assertThatThrownBy(() -> select("Actual", List.of(page(2, List.of(row("target", "Actual"), row("target", "Actual"))))))
                .hasMessageContaining("SOURCE_KB_CONTEXT_INVALID");
        assertThatThrownBy(() -> select("Actual", List.of(page(1000, List.of(row("target", "Actual"))))))
                .hasMessageContaining("SOURCE_KB_CONTEXT_INVALID");
    }

    @Test void changedPageMetadataOrTotalAndOversizeTargetAreRejected() {
        var rows = new ArrayList<JsonNode>();
        for (int i = 0; i < 64; i++) rows.add(row(i == 0 ? "target" : "row-" + i, "Actual"));
        JsonNode first = page(65, rows);
        var second = (com.fasterxml.jackson.databind.node.ObjectNode) page(65, List.of(row("last", "Actual")));
        ((com.fasterxml.jackson.databind.node.ObjectNode) second.path("doc")).put("run", "RUNNING");
        assertThatThrownBy(() -> select("Actual", List.of(first, second))).hasMessageContaining("SOURCE_KB_CONTEXT_CHANGED");
        assertThatThrownBy(() -> select("Actual", List.of(first, page(66, List.of(row("last", "Actual"))))))
                .hasMessageContaining("SOURCE_KB_CONTEXT_INVALID");
        String huge = "x".repeat(10001);
        assertThatThrownBy(() -> select(huge, List.of(page(1, List.of(row("target", huge))))))
                .hasMessageContaining("EVIDENCE_TEXT_INVALID");
    }
}
