package com.deepresearch.evidence;

import com.fasterxml.jackson.databind.JsonNode;
import java.time.Instant;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Objects;

import static com.deepresearch.evidence.EvidenceJson.*;

/** A bounded snapshot of ordered parsed originals, never a reconstructed upload. */
final class KnowledgeDocumentWindow {
    private static final int MAX_TEXT = 10000;
    private static final int MAX_INCLUDED_CHUNKS = 32;
    private static final int PAGE_SIZE = 64;
    private static final int MAX_PAGES = 4;
    private static final String SEPARATOR = "\n\n";

    private KnowledgeDocumentWindow() { }

    static SourceReader.Document select(EvidenceAuthority.Candidate candidate, JsonNode targetOriginal,
                                        String targetText, List<JsonNode> pages) {
        if (pages == null || pages.isEmpty() || pages.size() > MAX_PAGES)
            throw new EvidenceException("SOURCE_KB_CONTEXT_INVALID");
        if (targetOriginal.hasNonNull("compile_kwd")
                || targetOriginal.has("available_int") && targetOriginal.path("available_int").asInt() != 1)
            throw new EvidenceException("SOURCE_KB_CHUNK_UNAVAILABLE");
        List<Chunk> chunks = new ArrayList<>();
        var seen = new HashSet<String>();
        String documentMetadata = null;
        int total = -1;
        int targetIndex = -1;
        for (int p = 0; p < pages.size(); p++) {
            JsonNode page = pages.get(p), doc = page.path("doc"), rows = page.path("chunks");
            if (!doc.isObject() || !candidate.documentId().equals(doc.path("id").asText())
                    || !candidate.datasetId().equals(doc.path("dataset_id").asText()))
                throw new EvidenceException("SOURCE_KB_IDENTITY_CHANGED");
            if (doc.hasNonNull("run") && !"DONE".equals(doc.path("run").asText()))
                throw new EvidenceException("SOURCE_KB_CONTEXT_CHANGED");
            String metadata = canonical(doc);
            if (documentMetadata != null && !documentMetadata.equals(metadata))
                throw new EvidenceException("SOURCE_KB_CONTEXT_CHANGED");
            documentMetadata = metadata;
            if (!page.path("total").isIntegralNumber() || !page.path("total").canConvertToInt()
                    || page.path("total").asInt() <= 0 || total >= 0 && total != page.path("total").asInt())
                throw new EvidenceException("SOURCE_KB_CONTEXT_INVALID");
            total = page.path("total").asInt();
            int expected = Math.min(PAGE_SIZE, total - p * PAGE_SIZE);
            if (!rows.isArray() || expected <= 0 || rows.size() != expected)
                throw new EvidenceException("SOURCE_KB_CONTEXT_INVALID");
            for (JsonNode row : rows) {
                String id = row.path("id").asText();
                if (!id.matches("[A-Za-z0-9_-]{1,128}") || !seen.add(id))
                    throw new EvidenceException("SOURCE_KB_CONTEXT_INVALID");
                if (!candidate.documentId().equals(row.path("document_id").asText())
                        || !candidate.datasetId().equals(row.path("dataset_id").asText())
                        || row.hasNonNull("doc_id") && !candidate.documentId().equals(row.path("doc_id").asText())
                        || row.hasNonNull("kb_id") && !candidate.datasetId().equals(row.path("kb_id").asText()))
                    throw new EvidenceException("SOURCE_KB_IDENTITY_CHANGED");
                if (!row.path("available").isBoolean() || !row.path("available").asBoolean()
                        || row.hasNonNull("compile_kwd"))
                    throw new EvidenceException("SOURCE_KB_CHUNK_UNAVAILABLE");
                String original = originalText(row);
                if (candidate.chunkId().equals(id)) {
                    targetIndex = chunks.size();
                    if (!targetText.equals(original)) throw new EvidenceException("SOURCE_KB_CONTEXT_CHANGED");
                }
                chunks.add(new Chunk(id, original, row.path("positions").deepCopy()));
            }
        }
        boolean completeListing = chunks.size() == total;
        if (!completeListing && pages.size() != MAX_PAGES)
            throw new EvidenceException("SOURCE_KB_CONTEXT_INVALID");
        String rawHash = sha(canonical(object("target_original", targetOriginal, "ordered_pages", pages)));
        if (targetIndex < 0) {
            if (completeListing) throw new EvidenceException("SOURCE_KB_CONTEXT_CHANGED");
            // The separately fetched original is still valid. A bounded scan must
            // never turn an unlocated target into an unrelated context window.
            Chunk target = new Chunk(candidate.chunkId(), targetText, targetOriginal.path("position_int").deepCopy());
            return document(candidate, List.of(target), -1, -1, total, false,
                    "target_outside_bounded_scan", rawHash);
        }
        int start = targetIndex, end = targetIndex + 1;
        int length = codepoints(targetText);
        boolean leftBlocked = false, rightBlocked = false;
        while ((!leftBlocked || !rightBlocked) && end - start < MAX_INCLUDED_CHUNKS) {
            if (!leftBlocked) {
                if (start == 0) leftBlocked = true;
                else {
                    int cost = codepoints(chunks.get(start - 1).text()) + SEPARATOR.length();
                    if (length + cost <= MAX_TEXT) { start--; length += cost; }
                    else leftBlocked = true;
                }
            }
            if (!rightBlocked && end - start < MAX_INCLUDED_CHUNKS) {
                if (end == chunks.size()) rightBlocked = true;
                else {
                    int cost = codepoints(chunks.get(end).text()) + SEPARATOR.length();
                    if (length + cost <= MAX_TEXT) { end++; length += cost; }
                    else rightBlocked = true;
                }
            }
        }
        boolean all = completeListing && start == 0 && end == total;
        return document(candidate, chunks.subList(start, end), start, end, total, all,
                all ? "all_available_noncompiled_parsed_chunks" : "bounded_contiguous_chunk_window", rawHash);
    }

    private static String originalText(JsonNode row) {
        JsonNode content = row.get("content"), weighted = row.get("content_with_weight");
        if (content != null && !content.isNull() && weighted != null && !weighted.isNull()
                && !content.equals(weighted)) throw new EvidenceException("SOURCE_KB_ORIGINAL_AMBIGUOUS");
        JsonNode original = content != null && !content.isNull() ? content : weighted;
        // Each HTTP body remains capped at 4 MiB; selection, not clipping, supplies
        // the stricter final evidence cap. A large adjacent block need not be used.
        return text(original != null && original.isTextual() ? original.textValue() : null, 4 * 1024 * 1024);
    }

    private static SourceReader.Document document(EvidenceAuthority.Candidate candidate, List<Chunk> chunks,
            int start, int end, int total, boolean complete, String extent, String rawHash) {
        StringBuilder body = new StringBuilder();
        var included = new ArrayList<JsonNode>();
        for (Chunk chunk : chunks) {
            if (!body.isEmpty()) body.append(SEPARATOR);
            int offset = body.codePointCount(0, body.length());
            body.append(chunk.text());
            included.add(object("chunk_id", chunk.id(), "positions_sha256", sha(canonical(chunk.positions())),
                    "snapshot_start_codepoint", offset, "snapshot_end_codepoint", offset + codepoints(chunk.text()),
                    "original_sha256", sha(chunk.text())));
        }
        String original = text(body.toString(), MAX_TEXT);
        var locator = object("kind", "knowledge_document_window", "schema_version", "knowledge-window/1",
                "dataset_id", candidate.datasetId(), "document_id", candidate.documentId(), "chunk_id", candidate.chunkId(),
                "included_chunk_ids", chunks.stream().map(Chunk::id).toList(), "included_chunks", included,
                "extent", extent, "document_chunk_total", total, "start_chunk_index", start < 0 ? null : start,
                "end_chunk_index_exclusive", end < 0 ? null : end, "complete_available_parsed_document", complete,
                "truncated", !complete, "separator", SEPARATOR, "snapshot_sha256", sha(original),
                "raw_response_sha256", rawHash);
        return new SourceReader.Document(original, candidate.title(), locator, "document_chunk",
                Instant.now(), rawHash, !complete, false);
    }

    private static int codepoints(String text) { return text.codePointCount(0, text.length()); }
    private record Chunk(String id, String text, JsonNode positions) {
        private Chunk { Objects.requireNonNull(id); Objects.requireNonNull(text); }
    }
}
