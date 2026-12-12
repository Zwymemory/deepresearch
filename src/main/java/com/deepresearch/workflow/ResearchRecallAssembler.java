package com.deepresearch.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.nio.charset.StandardCharsets;
import java.text.Normalizer;
import java.util.*;
import java.util.function.Function;
import java.util.regex.Pattern;
import static com.deepresearch.evidence.EvidenceJson.*;

/** Deterministic lexical recall. Saved histories remain untrusted investigation leads. */
final class ResearchRecallAssembler {
    static final int LIMIT_BYTES = 8192, MAX_RECORDS = 3, CANDIDATE_LIMIT = 200;
    // Provenance can traverse up to 20 ancestors per record. Wider lexical retrieval must
    // not silently multiply that database work by the complete candidate window.
    static final int MAX_ACCESS_CHECKS = 40;
    static final String METHOD = "keyword-fields-diversity/2";
    private static final Set<String> STOP = Set.of(
        "verify", "document", "requirement", "requirements", "investigation", "explain", "outline", "could",
        "would", "should", "does", "have", "more", "same", "data", "question", "evidence", "research", "compare",
        "current", "please", "version", "conditions", "unknown", "api", "the", "and", "with", "from", "this", "that",
        "如何", "什么", "当前", "研究", "问题", "比较", "方案", "版本", "条件", "是否", "继续", "请问", "进行", "相关",
        "一下", "我们", "可以", "需要", "已经", "结果", "结论", "核查", "哪些", "一个", "怎么", "以及", "对于", "支持",
        "情况", "完成", "验证", "分析", "说明", "存在", "新的", "最新", "使用", "争议", "进行中", "请根据", "告诉我");
    private static final Pattern WORD = Pattern.compile("[a-z][a-z0-9_-]{2,}|[\\p{IsHan}]+");
    private static final Pattern VERSION = Pattern.compile("(?i)(?:v|version\\s*|版本\\s*)?(\\d+\\.\\d+(?:\\.\\d+)?)");
    private static final String PROVENANCE_NOUN = "(?:原文(?:摘录|引用|链接)?|来源(?:链接|引用)?|引用(?:来源)?|出处|参考(?:资料|文献)|版本|环境|条件|证据|链接)";
    private static final Pattern OUTPUT_DIRECTIVE = Pattern.compile(
        "(?:请|并|同时|务必|要求|需要|应当|应)?(?:保留|提供|附上|列出|标明|注明|给出|带上|引用|标注|包含)"
            + "(?:必要的?|相关的?|完整的?|可核查的?)?" + PROVENANCE_NOUN
            + "(?:(?:[、,，和与及]|以及|并)" + PROVENANCE_NOUN + ")*"
            + "|\\b(?:cite|include|provide|retain|preserve|list|attach|show|mention)\\s+(?:the\\s+)?"
            + "(?:(?:original|relevant|full)\\s+)?(?:sources?|references?|citations?|quotes?|versions?|environments?|evidence|links?)"
            + "(?:\\s*(?:,|and|with)\\s*(?:their\\s+)?(?:sources?|references?|citations?|quotes?|versions?|environments?|evidence|links?))*",
        Pattern.CASE_INSENSITIVE);
    private static final Pattern HAN_STOP = Pattern.compile(STOP.stream()
        .filter(s -> s.codePoints().allMatch(c -> Character.UnicodeScript.of(c) == Character.UnicodeScript.HAN))
        .sorted(Comparator.comparingInt(String::length).reversed().thenComparing(Function.identity()))
        .map(Pattern::quote).reduce((a, b) -> a + "|" + b).orElse("(?!)"));
    private static final Map<String, Integer> WEIGHTS = Map.of(
        "original_goal", 3, "current_question", 3, "user_correction", 4,
        "completed_work", 2, "historical_completed_work", 2, "unresolved_questions", 2, "next_steps", 1);

    private record Candidate(JsonNode snapshot, Map<String, String> fields, Set<String> matched,
                             Set<String> matchedFields, Set<String> terms, int score) { }
    private record Accessible(Candidate candidate, ObjectNode envelope, Set<String> sources, String contentKey) { }

    static Set<String> tokens(String text) {
        var result = new TreeSet<String>();
        // Remove whole generic phrases before Chinese bigrams, preserving word boundaries.
        String normalized = Normalizer.normalize(Objects.toString(text, ""), Normalizer.Form.NFKC).toLowerCase(Locale.ROOT);
        var matcher = WORD.matcher(HAN_STOP.matcher(normalized).replaceAll(" "));
        while (matcher.find()) {
            String word = matcher.group();
            if (word.codePoints().allMatch(c -> Character.UnicodeScript.of(c) == Character.UnicodeScript.HAN)) {
                int[] points = word.codePoints().toArray();
                for (int i = 0; i + 1 < points.length; i++) {
                    String pair = new String(points, i, 2);
                    if (!STOP.contains(pair)) result.add(pair);
                }
            } else if (!STOP.contains(word)) result.add(word);
        }
        return result;
    }

    /** Only human-authored semantic fields: IDs, hashes, status/error codes cannot improve rank. */
    private static Map<String, String> fields(JsonNode snapshot) {
        var fields = new LinkedHashMap<String, String>();
        for (String name : List.of("original_goal", "current_question", "user_correction"))
            fields.put(name, snapshot.path(name).asText(""));
        for (String name : List.of("completed_work", "historical_completed_work", "unresolved_questions")) {
            var text = new StringBuilder();
            for (JsonNode item : snapshot.path(name)) {
                appendText(text, item.path("goal"));
                appendText(text, item.path("criteria"));
                appendText(text, item.path("gaps"));
            }
            fields.put(name, text.toString());
        }
        var next = new StringBuilder();
        appendText(next, snapshot.path("next_steps"));
        fields.put("next_steps", next.toString());
        return fields;
    }

    private static void appendText(StringBuilder text, JsonNode node) {
        if (node.isTextual()) text.append(node.asText()).append('\n');
        else if (node.isArray()) node.forEach(item -> appendText(text, item));
        else if (node.isObject()) {
            // Native criterion records contain text plus IDs, status and Claim bindings.
            appendText(text, node.path("text"));
            appendText(text, node.path("goal"));
            appendText(text, node.path("gaps"));
        }
    }

    static String topic(JsonNode snapshot) { return String.join("\n", fields(snapshot).values()); }

    static Set<String> versions(String value) {
        var result = new TreeSet<String>();
        var matcher = VERSION.matcher(value);
        while (matcher.find()) result.add(matcher.group(1));
        return result;
    }

    private static Candidate match(JsonNode snapshot, Set<String> query) {
        var fields = fields(snapshot);
        var weights = new TreeMap<String, Integer>();
        var terms = new TreeSet<String>();
        var matchedFields = new TreeSet<String>();
        for (var field : fields.entrySet()) {
            var fieldTerms = tokens(field.getValue());
            terms.addAll(fieldTerms);
            fieldTerms.retainAll(query);
            if (!fieldTerms.isEmpty()) matchedFields.add(field.getKey());
            for (String term : fieldTerms) weights.merge(term, WEIGHTS.get(field.getKey()), Math::max);
        }
        Set<String> matched = weights.keySet();
        boolean distinctive = matched.stream().anyMatch(t -> t.matches("[a-z][a-z0-9_-]{3,}")
            && !Set.of("latency", "performance", "authentication", "retrieval").contains(t));
        // A focused two-character Chinese question (e.g. 幂等) has only one bigram.
        boolean focusedChinese = query.size() == 1 && matched.size() == 1
            && matched.iterator().next().matches("[\\p{IsHan}]{2}");
        if (matched.size() < 2 && !distinctive && !focusedChinese) return null;
        // Repeating a term in many tasks or fields never increases its weight.
        int score = weights.values().stream().mapToInt(Integer::intValue).sum() + 2 * matched.size();
        return new Candidate(snapshot.deepCopy(), fields, new TreeSet<>(matched), matchedFields, terms, score);
    }

    static ObjectNode assemble(String question, String session, List<JsonNode> rows,
                               Function<JsonNode, List<JsonNode>> accessibleSources) {
        // Output/provenance instructions apply to every subject. Their shared words must
        // not make an unrelated subject eligible. Only the query is masked: substantive
        // criterion-only topics and nouns such as 原文摘录机制 remain searchable.
        String normalizedQuestion = Normalizer.normalize(Objects.toString(question, ""), Normalizer.Form.NFKC);
        var query = tokens(OUTPUT_DIRECTIVE.matcher(normalizedQuestion).replaceAll(" "));
        var candidates = new ArrayList<Candidate>();
        int inaccessible = 0, unrelated = 0;
        for (var row : rows.stream().limit(CANDIDATE_LIMIT).toList()) {
            String project = row.path("project_id").asText();
            if (!ResearchProgressContextAssembler.valid(row, project)
                || session.equals(row.path("source_session_id").asText())) { inaccessible++; continue; }
            Candidate candidate = match(row, query);
            if (candidate == null) { unrelated++; continue; }
            candidates.add(candidate);
        }
        // Stable ranking keeps repository recency as the tie-breaker.
        candidates.sort(Comparator.comparingInt(Candidate::score).reversed());
        var available = new ArrayList<Accessible>();
        var representedSourceFreeContent = new HashSet<String>();
        int checked = 0, omitted = 0, duplicates = 0;
        for (var candidate : candidates) {
            String contentKey = contentKey(candidate);
            boolean sourceFree = candidate.snapshot().path("source_evidence").isEmpty()
                && candidate.snapshot().path("prior_memory_refs").isEmpty();
            // Once an accessible source-free lead represents this exact semantic content,
            // repeated runs must not exhaust provenance work before an older distinct lead.
            if (sourceFree && representedSourceFreeContent.contains(contentKey)) { duplicates++; continue; }
            if (checked >= MAX_ACCESS_CHECKS) { omitted++; continue; }
            checked++;
            var sources = accessibleSources.apply(candidate.snapshot());
            if (sources == null) { inaccessible++; continue; }
            var envelope = envelope(candidate, question, sources);
            var keys = new TreeSet<String>();
            for (var source : sources) if (!source.path("source_key").asText().isBlank())
                keys.add(source.path("source_key").asText());
            var record = new Accessible(candidate, envelope, keys, contentKey);
            // Same original(s) + same substantive text is redundant. Different versions,
            // corrections, numbers, conditions or dispute states remain separate records.
            if (available.stream().anyMatch(old -> old.sources().equals(keys)
                    && old.contentKey().equals(record.contentKey()))) { duplicates++; continue; }
            available.add(record);
            if (sourceFree && keys.isEmpty()) representedSourceFreeContent.add(contentKey);
        }
        var out = object("schema_version", "research-recall-context/1", "context_kind", "recalled_progress",
            "trusted_as_evidence", false, "records", List.of(),
            "selection", object("candidate_limit", CANDIDATE_LIMIT, "candidate_count", Math.min(rows.size(), CANDIDATE_LIMIT),
                "max_records", MAX_RECORDS, "limit_bytes", LIMIT_BYTES, "method", METHOD,
                "access_check_limit", MAX_ACCESS_CHECKS, "access_checked", checked,
                "unrelated", unrelated, "inaccessible", inaccessible, "duplicates", duplicates, "omitted", omitted));
        var records = (com.fasterxml.jackson.databind.node.ArrayNode) out.path("records");
        var selected = new ArrayList<Accessible>();
        while (!available.isEmpty()) {
            Accessible next = available.stream().max(Comparator.comparingInt(row -> diversityScore(row, selected))).orElseThrow();
            available.remove(next);
            if (records.size() >= MAX_RECORDS) { omitted++; continue; }
            records.add(next.envelope());
            // Leave room for the final counters; snapshots are never truncated or rewritten.
            if (bytes(out) > LIMIT_BYTES - 128) { records.remove(records.size() - 1); omitted++; continue; }
            selected.add(next);
        }
        ((ObjectNode) out.path("selection")).put("omitted", omitted);
        return out;
    }

    private static ObjectNode envelope(Candidate candidate, String question, List<JsonNode> sources) {
        var snapshot = candidate.snapshot();
        var cautions = new ArrayList<>(List.of("REVERIFY_BEFORE_USE", "TIME_UNKNOWN", "CONDITIONS_UNKNOWN"));
        var oldVersions = versions(String.join("\n", candidate.fields().values()));
        var newVersions = versions(question);
        if (!oldVersions.isEmpty() && !newVersions.isEmpty() && Collections.disjoint(oldVersions, newVersions))
            cautions.add("VERSION_DIFFERENCE");
        else cautions.add("VERSION_APPLICABILITY_UNKNOWN");
        for (var claim : snapshot.path("source_claims"))
            if (Set.of("contested", "refuted", "insufficient").contains(claim.path("decision_status").asText())) {
                cautions.add("DISPUTED_OR_UNVERIFIED"); break;
            }
        return object("source_project_id", snapshot.path("project_id").asText(),
            "source_run_id", snapshot.path("source_run_id").asText(), "snapshot_sha256", sha(canonical(snapshot)), "snapshot", snapshot,
            "reason", object("method", METHOD, "matched_terms", candidate.matched(), "matched_fields", candidate.matchedFields(), "score", candidate.score()),
            "applicability", object("status", "RECHECK_REQUIRED", "cautions", cautions, "mentioned_versions", oldVersions,
                "time", unknown("Saved history has no verified current validity period"), "conditions", unknown("Must verify for the new question")),
            "source_refs", sources);
    }

    private static int diversityScore(Accessible candidate, List<Accessible> selected) {
        int score = candidate.candidate().score() * 100;
        for (var previous : selected) {
            if (!candidate.sources().isEmpty() && !Collections.disjoint(candidate.sources(), previous.sources()))
                score = Math.min(score, candidate.candidate().score() * 65);
            var intersection = new HashSet<>(candidate.candidate().terms());
            intersection.retainAll(previous.candidate().terms());
            var union = new HashSet<>(candidate.candidate().terms());
            union.addAll(previous.candidate().terms());
            if (!union.isEmpty() && intersection.size() * 10 >= union.size() * 8)
                score = Math.min(score, candidate.candidate().score() * 75);
        }
        return score;
    }

    private static String contentKey(Candidate candidate) {
        var content = new TreeMap<String, String>();
        for (String field : List.of("original_goal", "current_question", "user_correction", "next_steps"))
            content.put(field, normalizedContent(candidate.fields().get(field)));
        var states = new ArrayList<String>();
        for (var claim : candidate.snapshot().path("source_claims"))
            states.add(claim.path("decision_status").asText() + ":" + claim.path("freshness").asText());
        Collections.sort(states);
        var workGroups = new TreeMap<String, List<String>>();
        for (String field : List.of("completed_work", "historical_completed_work", "unresolved_questions")) {
            var items = new ArrayList<String>();
            for (var work : candidate.snapshot().path(field)) {
                var criteria = new ArrayList<JsonNode>();
                for (var criterion : work.path("criteria"))
                    criteria.add(criterion.isTextual() ? JSON.valueToTree(normalizedContent(criterion.asText()))
                        : object("text", normalizedContent(criterion.path("text").asText()),
                            "goal", normalizedContent(criterion.path("goal").asText()),
                            "status", criterion.path("status"), "gaps", normalizedStrings(criterion.path("gaps"))));
                items.add(canonical(object("goal", normalizedContent(work.path("goal").asText()),
                    "status", work.path("status"), "completion_verified", work.path("completion_verified"),
                    "criteria", criteria, "gaps", normalizedStrings(work.path("gaps")))));
            }
            // Native obligation IDs include the run ID, so their display order can change
            // between equivalent runs. Sort complete semantic items only for dedup identity;
            // keep each goal associated with its conditions and completion/criterion states.
            Collections.sort(items);
            workGroups.put(field, items);
        }
        return sha(canonical(object("text", content, "claim_states", states, "work", workGroups,
            "run_status", candidate.snapshot().path("run_status"))));
    }

    private static String normalizedContent(String text) {
        return Normalizer.normalize(text, Normalizer.Form.NFKC).toLowerCase(Locale.ROOT)
            .replaceAll("[\\p{Z}\\s]+", " ").strip();
    }

    private static List<String> normalizedStrings(JsonNode values) {
        var strings = new ArrayList<String>();
        for (var value : values) if (value.isTextual()) strings.add(normalizedContent(value.asText()));
        return strings;
    }

    static int bytes(JsonNode value) { return canonical(value).getBytes(StandardCharsets.UTF_8).length; }
}
