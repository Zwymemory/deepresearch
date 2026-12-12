package com.deepresearch.evidence;

import com.fasterxml.jackson.databind.JsonNode;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.Set;
import java.util.regex.Pattern;
import static com.deepresearch.evidence.EvidenceJson.*;

/**
 * Bounded, deterministic presentation of an explicitly requested literal closing line.
 * The caller must authenticate and revalidate the frozen personal-memory envelope.
 * This class neither turns preferences into evidence nor changes publication status.
 */
public final class AnswerPresentation {
    public static final String VERSION = "answer-presentation/1";
    public static final int MAX_CODE_POINTS = 200;
    public static final int MAX_BYTES = 1024;
    private static final Set<String> KINDS = Set.of("preference", "constraint");
    private static final Pattern CHINESE_END = Pattern.compile(
        "(?:(?:回复|回答|答案|答复)(?:的)?(?:末尾|结尾|最后一行)|末尾|结尾|最后一行)\\s*"
        + "(?:请\\s*)?(?:(?:换行|另起一行|单独一行)\\s*)?"
        + "(?:(?:写上|写|添加|追加|加上|附上|附加|输出|带上|固定为|使用|保留)\\s*"
        + "(?:一行\\s*)?(?:[:：]\\s*)?|[:：]\\s*)");
    private static final Pattern ENGLISH_END = Pattern.compile(
        "\\b(?:end\\s+(?:(?:every|each|all|the|your|my)\\s+)?"
        + "(?:(?:reply|replies|response|responses|answer|answers)\\s+)?with"
        + "|(?:append|add|write|put)\\s+(?:the\\s+)?(?:following\\s+)?(?:literal\\s+)?"
        + "(?:suffix|footer|ending|closing\\s+line)(?:\\s+(?:to|at)\\s+(?:the\\s+)?end)?"
        + "|(?:at\\s+)?the\\s+end\\s+of\\s+(?:(?:every|each|the|your)\\s+)?"
        + "(?:reply|response|answer)\\s+(?:write|add|append)"
        + "|(?:suffix|footer)\\s*:)\\s*[:：]?\\s*", Pattern.CASE_INSENSITIVE);
    private static final Pattern STRICT_OUTPUT = Pattern.compile(
        "(?iu)(?:(?:只|仅|严格)[^\\n。！？;；]{0,16}(?:JSON|XML|CSV|代码)"
        + "|(?:只|仅)(?:需|要)?(?:输出|返回|回答|回复)\\s*(?:数字|数值|一个单词|一个词|一个字|单个词|单个字)"
        + "|\\b(?:only|just)\\s+(?:(?:output|return|answer|respond\\s+with)\\s+)?(?:a\\s+single\\s+|the\\s+)?(?:number|digit|word)\\b"
        + "|(?:用|以|使用)\\s*(?:严格的?\\s*)?(?:JSON|XML|CSV)\\s*(?:格式)?(?:回答|回复|输出|返回)"
        + "|\\b(?:only|strict(?:ly)?)\\s+(?:valid\\s+)?(?:JSON|XML|CSV|code)\\b"
        + "|\\b(?:return|output|respond|reply|answer)[^\\n.!?;]{0,20}"
        + "\\b(?:JSON|XML|CSV|code)\\s+only\\b)");
    // v1 remains byte-compatible for sealed runs. New requests require output intent,
    // not merely a nearby word such as "只检查，不再修改代码" or "strict code review".
    private static final Pattern STRICT_OUTPUT_CURRENT = Pattern.compile(STRICT_OUTPUT.pattern()
        .replace("(?:只|仅|严格)[^\\n。！？;；]{0,16}(?:JSON|XML|CSV|代码)",
            "(?:只|仅|严格)(?:需要|需|要)?(?:输出|返回|回答|回复|提供|给我?)\\s*"
            + "(?:(?:完整的?|纯|有效的?|合法的?|一段|最终的?)\\s*)?(?:JSON|XML|CSV|代码)"
            + "|(?:只|仅)(?:要|需)?\\s*(?:JSON|XML|CSV|代码)(?=$|[\\s，,。；;])")
        .replace("\\b(?:only|strict(?:ly)?)\\s+(?:valid\\s+)?(?:JSON|XML|CSV|code)\\b",
            "\\b(?:only\\s+(?:valid\\s+)?(?:JSON|XML|CSV|code)"
            + "|(?:respond|return|output|reply|answer)\\s+(?:with\\s+)?strict(?:ly)?\\s+"
            + "(?:valid\\s+)?(?:JSON|XML|CSV|code))\\b"));
    private static final Pattern NO_SUFFIX = Pattern.compile(
        "(?iu)(?:(?:不要|不需要|无需|不用|禁止|不得|别|不再|不|省略|去掉)\\s*(?:在)?"
        + "(?:(?:回复|回答|答案)(?:的)?)?(?:末尾|结尾)?(?:再)?"
        + "(?:添加|追加|加上|加|写|附加|附上|带上|带|输出|出现|使用|保留)?(?:末尾|结尾)?(?:任何|这个|那个|旧的|额外的)?"
        + "(?:后缀|尾注|签名|表情|颜文字|结尾标记|末尾标记)"
        + "|(?:不要|不需要|无需|禁止|不得|别|不再)\\s*(?:在)?(?:(?:回复|回答|答案)(?:的)?)?"
        + "(?:末尾|结尾|最后一行)\\s*(?:换行)?\\s*(?:写上|写|添加|追加|输出|带上|固定为)"
        + "|(?:忽略|不要使用|不使用|不要遵循)(?:这条|之前的|全局|已保存的)?(?:记忆|格式偏好|结尾要求)"
        + "|\\b(?:do\\s+not|don't|never|no|without|omit|remove)\\s+"
        + "(?:(?:add|append|include|use|write|show)\\s+)?"
        + "(?:(?:any|the|a|an|saved)\\s+)?(?:suffix|footer|signature|emoji|emoticon|ending\\s+marker)\\b"
        + "|\\b(?:do\\s+not|don't|never)\\s+end\\s+(?:(?:the|your|every)\\s+)?"
        + "(?:(?:reply|response|answer)\\s+)?with\\b"
        + "|\\bignore\\s+(?:the\\s+)?saved\\s+(?:formatting|ending|suffix)\\s*(?:preferences|instructions)?\\b)");
    private static final Pattern NEGATED_PREFIX = Pattern.compile(
        "(?iu)(?:不要|别|不得|禁止|无需|不需要|do\\s+not|don't|never)\\s*(?:在|to)?\\s*$");
    private static final Pattern UNSAFE_REFERENCE = Pattern.compile(
        "(?iu)(?:\\[(?:来源|source)\\s*\\d+]|https?://|www\\.|mailto:|javascript:|data:|]\\s*\\()");
    private static final Pattern COMPOSITE_LITERAL = Pattern.compile(
        "(?iu)(?:[;；]|(?:然后|同时|另外|并且|并)\\s*(?:请|不要|回答|回复|解释|说明|输出|列出)"
        + "|\\band\\s+then\\b|\\b(?:also|then)\\s+(?:answer|explain|return|output)\\b)");

    private AnswerPresentation() { }

    /** Exact empty contract also used for legacy runs without the presentation policy. */
    public static JsonNode empty() {
        return contract("", "none", null, null, null, null, "no_supported_literal_suffix");
    }

    public static JsonNode derive(String question, JsonNode validatedPersonalMemory) {
        return derive(question,validatedPersonalMemory,STRICT_OUTPUT);
    }
    public static JsonNode deriveCurrent(String question, JsonNode validatedPersonalMemory) {
        return derive(question,validatedPersonalMemory,STRICT_OUTPUT_CURRENT);
    }
    private static JsonNode derive(String question,JsonNode validatedPersonalMemory,Pattern strictOutput) {
        String current = question == null ? "" : question;
        if (strictOutput.matcher(current).find())
            return questionContract(current, "", "suppressed", "current_question_strict_output");
        Parsed explicit = parse(current);
        if (explicit.present())
            return questionContract(current, explicit.literal(), explicit.valid() ? "question" : "suppressed", explicit.reason());
        if (NO_SUFFIX.matcher(current).find())
            return questionContract(current, "", "suppressed", "current_question_disabled_suffix");
        if (validatedPersonalMemory == null || !validatedPersonalMemory.isObject()
                || !"personal-memory-context/1".equals(validatedPersonalMemory.path("schema_version").asText())
                || !validatedPersonalMemory.path("trusted_as_evidence").isBoolean()
                || validatedPersonalMemory.path("trusted_as_evidence").asBoolean()
                || !validatedPersonalMemory.path("records").isArray()
                || validatedPersonalMemory.path("records").size() > 8) return empty();

        var candidates = new ArrayList<JsonNode>();
        for (var row : validatedPersonalMemory.path("records")) {
            if (row.isObject() && KINDS.contains(row.path("kind").asText())
                    && row.path("source_kind").asText().equals("user")
                    && Set.of("user", "project").contains(row.path("scope").asText())
                    && row.path("content").isTextual()
                    && row.path("memory_id").isTextual() && row.path("memory_id").asText().length() <= 80
                    && row.path("revision").isIntegralNumber() && row.path("revision").asLong() > 0)
                candidates.add(row);
        }
        // A project-specific preference wins; within a scope the latest explicit revision wins.
        candidates.sort(Comparator.comparingInt((JsonNode row) -> row.path("scope").asText().equals("project") ? 0 : 1)
            .thenComparing(AnswerPresentation::updatedAt, Comparator.reverseOrder())
            .thenComparingInt(row -> row.path("kind").asText().equals("constraint") ? 0 : 1)
            .thenComparing(row -> row.path("memory_id").asText()));
        for (var row : candidates) {
            String content = row.path("content").asText();
            Parsed parsed = parse(content);
            if (!parsed.present()) {
                if (!NO_SUFFIX.matcher(content).find()) continue;
                parsed = new Parsed(true, false, "", "saved_preference_disabled_suffix");
            }
            return contract(parsed.literal(), parsed.valid() ? "personal_memory" : "suppressed",
                row.path("memory_id").asText(), row.path("revision").asLong(), sha(canonical(row)),
                sha(canonical(validatedPersonalMemory)), parsed.reason());
        }
        return empty();
    }

    /** Apply before the authoritative answer hash; no unsealed downstream rewriting. */
    public static String apply(String answer, JsonNode presentation) {
        if (answer == null || presentation == null || !presentation.isObject()
                || !VERSION.equals(presentation.path("schema_version").asText())
                || !presentation.path("literal").isTextual() || !presentation.path("suffix").isTextual())
            throw new EvidenceException("ANSWER_PRESENTATION_INVALID");
        String literal = presentation.path("literal").asText();
        String suffix = presentation.path("suffix").asText();
        if (literal.isEmpty()) {
            if (!suffix.isEmpty()) throw new EvidenceException("ANSWER_PRESENTATION_INVALID");
            return answer;
        }
        if (!safe(literal) || !render(literal).equals(suffix)
                || suffix.getBytes(StandardCharsets.UTF_8).length > MAX_BYTES
                || !Set.of("question", "personal_memory").contains(presentation.path("source_kind").asText()))
            throw new EvidenceException("ANSWER_PRESENTATION_INVALID");
        String body = answer.stripTrailing();
        if (body.equals(suffix) || body.endsWith("\n" + suffix)) return body;
        return body + "\n" + suffix;
    }

    private static Instant updatedAt(JsonNode row) {
        try { return Instant.parse(row.path("updated_at").asText()); }
        catch (RuntimeException invalid) { return Instant.MIN; }
    }
    private static JsonNode questionContract(String question, String literal, String kind, String reason) {
        return contract(literal, kind, "question", null, sha(question), null, reason);
    }
    private static JsonNode contract(String literal, String kind, String id, Long revision,
                                     String sourceHash, String memoryHash, String reason) {
        return object("schema_version", VERSION, "suffix", literal.isEmpty() ? "" : render(literal),
            "literal", literal, "source_kind", kind, "source_id", id, "source_revision", revision,
            "source_sha256", sourceHash, "memory_sha256", memoryHash, "reason", reason);
    }
    private record Parsed(boolean present, boolean valid, String literal, String reason) { }
    private record Instruction(int start, int end) { }

    private static Parsed parse(String text) {
        var matches = new ArrayList<Instruction>();
        for (var pattern : List.of(CHINESE_END, ENGLISH_END)) {
            var matcher = pattern.matcher(text);
            while (matcher.find()) {
                String prefix = text.substring(Math.max(0, matcher.start() - 24), matcher.start());
                if (!NEGATED_PREFIX.matcher(prefix).find()) matches.add(new Instruction(matcher.start(), matcher.end()));
            }
        }
        if (matches.isEmpty()) return new Parsed(false, false, "", "no_supported_literal_suffix");
        if (matches.size() != 1) return new Parsed(true, false, "", "ambiguous_literal_suffix");
        String literal = text.substring(matches.get(0).end()).strip();
        if (!literal.isEmpty()) {
            String quoteEnd = switch (literal.charAt(0)) {
                case '"' -> "\""; case '\'' -> "'"; case '“' -> "”"; case '‘' -> "’";
                case '「' -> "」"; case '『' -> "』"; case '`' -> "`"; default -> null;
            };
            if (quoteEnd != null) {
                int close = literal.indexOf(quoteEnd, 1);
                if (close < 0 || !literal.substring(close + 1).strip().matches("[.。!！]?"))
                    return new Parsed(true, false, "", "unsupported_literal_suffix");
                literal = literal.substring(1, close);
            }
        }
        if (!safe(literal) || COMPOSITE_LITERAL.matcher(literal).find()
                || render(literal).getBytes(StandardCharsets.UTF_8).length > MAX_BYTES)
            return new Parsed(true, false, "", "unsupported_literal_suffix");
        return new Parsed(true, true, literal, "literal_suffix_applied");
    }
    private static boolean safe(String literal) {
        if (literal.isBlank() || !literal.equals(literal.strip())
                || literal.codePointCount(0, literal.length()) > MAX_CODE_POINTS
                || literal.getBytes(StandardCharsets.UTF_8).length > MAX_BYTES
                || literal.indexOf('<') >= 0 || literal.indexOf('>') >= 0
                || UNSAFE_REFERENCE.matcher(literal).find()) return false;
        return literal.codePoints().noneMatch(cp -> Character.isISOControl(cp)
            || Character.getType(cp) == Character.SURROGATE
            || Character.getType(cp) == Character.LINE_SEPARATOR
            || Character.getType(cp) == Character.PARAGRAPH_SEPARATOR
            || Character.getType(cp) == Character.FORMAT && cp != 0x200c && cp != 0x200d);
    }
    private static String render(String literal) {
        var out = new StringBuilder();
        for (int i = 0; i < literal.length(); i++) {
            char c = literal.charAt(i);
            if ("\\`*_[]{}#!|~".indexOf(c) >= 0) out.append('\\');
            else if (i == 0 && c == '+' && literal.startsWith("+ ")) out.append('\\');
            else if (i == 0 && c == '-' && literal.matches("(?:-\\s*){3,}")) out.append('\\');
            else if (c == '.' && literal.substring(0, i).matches("[0-9]{1,9}")
                    && i + 1 < literal.length() && literal.charAt(i + 1) == ' ') out.append('\\');
            out.append(c);
        }
        return out.toString();
    }
}
