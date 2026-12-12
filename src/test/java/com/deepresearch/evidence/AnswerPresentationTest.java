package com.deepresearch.evidence;

import com.fasterxml.jackson.databind.JsonNode;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import static com.deepresearch.evidence.EvidenceJson.*;
import static org.assertj.core.api.Assertions.*;

class AnswerPresentationTest {
    private static final String MARKER = "- ʕง•ᴥ•ʔง.";
    private static JsonNode row(String id, String scope, String date, String content) {
        return object("memory_id", id, "revision", 3, "scope", scope, "kind", "preference",
            "source_kind", "user", "updated_at", date, "content", content);
    }
    private static JsonNode memory(JsonNode... records) {
        return object("schema_version", "personal-memory-context/1", "trusted_as_evidence", false,
            "records", java.util.List.of(records));
    }
    private static JsonNode saved(String content) {
        return memory(row("pm-suffix", "user", "2026-10-15T10:00:00Z", content));
    }

    @Test void actualSavedUnicodeMarkerSurvivesPublicationBeforeHashing() {
        var records = saved("回复末尾换行写：\n" + MARKER);
        var contract = AnswerPresentation.derive("请介绍构造器注入。", records);
        assertThat(contract.path("schema_version").asText()).isEqualTo(AnswerPresentation.VERSION);
        assertThat(contract.path("source_kind").asText()).isEqualTo("personal_memory");
        assertThat(contract.path("literal").asText()).isEqualTo(MARKER);
        assertThat(contract.path("suffix").asText()).isEqualTo(MARKER);
        assertThat(contract.path("source_id").asText()).isEqualTo("pm-suffix");
        assertThat(contract.path("source_revision").asLong()).isEqualTo(3);
        assertThat(contract.path("memory_sha256").asText()).isEqualTo(sha(canonical(records)));
        String answer = AnswerPresentation.apply("研究报告（已完成）\n有原文支持的结论。", contract);
        assertThat(answer).endsWith("\n" + MARKER);
        assertThat(sha(answer)).isNotEqualTo(sha("研究报告（已完成）\n有原文支持的结论。"));
        assertThat(AnswerPresentation.apply(answer, contract)).isEqualTo(answer);
    }

    @ParameterizedTest @ValueSource(strings = {
        "回答结尾写：任意 Unicode 🌱", "回复末尾换行写：\n任意 Unicode 🌱",
        "End every reply with: 任意 Unicode 🌱", "Always end answers with \"任意 Unicode 🌱\".",
        "At the end of every reply write: 任意 Unicode 🌱", "Append the suffix: 任意 Unicode 🌱",
        "回答最后一行写：“任意 Unicode 🌱”。"
    })
    void recognizesGenericChineseAndEnglishLiteralClosings(String instruction) {
        var contract = AnswerPresentation.derive("介绍依赖注入。", saved(instruction));
        assertThat(contract.path("literal").asText()).isEqualTo("任意 Unicode 🌱");
        assertThat(AnswerPresentation.apply("答案", contract)).isEqualTo("答案\n任意 Unicode 🌱");
    }

    @Test void currentUserInstructionOverridesSavedPreferenceAndCarriesOwnProvenance() {
        String question = "解释注入；回答末尾写：本轮结束";
        var contract = AnswerPresentation.derive(question, saved("回复末尾写：OLD"));
        assertThat(contract.path("literal").asText()).isEqualTo("本轮结束");
        assertThat(contract.path("source_kind").asText()).isEqualTo("question");
        assertThat(contract.path("source_sha256").asText()).isEqualTo(sha(question));
        assertThat(contract.path("memory_sha256").isNull()).isTrue();
    }

    @ParameterizedTest @ValueSource(strings = {
        "请解释注入，不要在回复末尾添加表情。", "请解释注入，不要添加后缀。",
        "解释注入；无需签名。", "Explain injection. Do not append a suffix.",
        "Explain injection without a signature.", "忽略全局记忆，请解释注入。",
        "Explain injection; ignore saved formatting preferences.", "不要在末尾写 OLD。",
        "这次不用加表情。", "这次仅用英文一句话说明幂等，临时不要加结尾签名，不保存到长期记忆。", "本轮不要添加末尾表情。", "这个回答不用保留结尾签名。", "不要在末尾加那个表情。", "Explain injection. Don't end your answer with OLD."
    })
    void explicitNoSuffixSuppressesSavedLiteral(String question) {
        var contract = AnswerPresentation.derive(question, saved("回复末尾写：OLD"));
        assertThat(contract.path("suffix").asText()).isEmpty();
        assertThat(contract.path("source_kind").asText()).isEqualTo("suppressed");
        assertThat(contract.path("reason").asText()).isEqualTo("current_question_disabled_suffix");
        assertThat(AnswerPresentation.apply("原答案", contract)).isEqualTo("原答案");
    }

    @Test void aNewLiteralCanReplaceAnExplicitlyDisabledOldMarker() {
        var contract = AnswerPresentation.derive("不要添加表情；回答末尾写：本轮结束", saved("回复末尾写：OLD"));
        assertThat(contract.path("source_kind").asText()).isEqualTo("question");
        assertThat(contract.path("literal").asText()).isEqualTo("本轮结束");
    }

    @ParameterizedTest @ValueSource(strings = {
        "只输出 JSON。", "请用JSON回答。", "仅提供代码。", "严格返回JSON。",
        "Return only JSON.", "Output JSON only.", "Respond with strict JSON.", "Only code please."
    })
    void strictStructuredOutputSuppressesMemoryFooter(String question) {
        var contract = AnswerPresentation.derive(question, saved("回复末尾写：OLD"));
        assertThat(contract.path("source_kind").asText()).isEqualTo("suppressed");
        assertThat(contract.path("reason").asText()).isEqualTo("current_question_strict_output");
        assertThat(AnswerPresentation.apply("{}", contract)).isEqualTo("{}");
    }

    @ParameterizedTest @ValueSource(strings={
        "本轮只检查，不再修改代码：说明当前测试结果。", "只检查代码，不要修改文件。",
        "严格检查代码并解释 JSON 解析。", "只研究 JSON 解析的机制。",
        "Perform a strict code review and report the current tests.", "Explain strict JSON parsing."
    })
    void codeInspectionAndFormatDiscussionDoNotSuppressANewRequestsGlobalFooter(String question) {
        var current=AnswerPresentation.deriveCurrent(question,saved("回复末尾写："+MARKER));
        assertThat(current.path("source_kind").asText()).isEqualTo("personal_memory");
        assertThat(AnswerPresentation.apply("本次结果",current)).endsWith("\n"+MARKER);
    }
    @ParameterizedTest @ValueSource(strings={"只输出 JSON。","请用JSON回答。","仅提供代码。",
        "严格返回JSON。","只要代码","仅输出完整的代码。","Return only JSON.","Output JSON only.",
        "Respond with strict JSON.","Only code please."})
    void newIntentAwarePolicyStillHonorsExplicitStrictOutputs(String question) {
        assertThat(AnswerPresentation.deriveCurrent(question,saved("回复末尾写："+MARKER))
                .path("reason").asText()).isEqualTo("current_question_strict_output");
    }
    @Test void oldSealedPresentationPolicyKeepsItsPriorExactDecision() {
        String question="本轮只检查，不再修改代码：说明当前测试结果。";
        assertThat(AnswerPresentation.derive(question,saved("回复末尾写："+MARKER)).path("reason").asText())
                .isEqualTo("current_question_strict_output");
        assertThat(AnswerPresentation.deriveCurrent(question,saved("回复末尾写："+MARKER)).path("literal").asText())
                .isEqualTo(MARKER);
    }
    @Test void projectScopeThenNewestRecordWinsIndependentlyOfInputOrder() {
        var global = row("pm-global", "user", "2026-10-15T11:00:00Z", "回复末尾写：GLOBAL");
        var older = row("pm-project-old", "project", "2026-10-14T11:00:00Z", "回复末尾写：OLDER");
        var recent = row("pm-project-new", "project", "2026-10-15T10:00:00Z", "回复末尾写：PROJECT");
        assertThat(AnswerPresentation.derive("解释注入", memory(global, older, recent)).path("literal").asText())
            .isEqualTo("PROJECT");
        assertThat(AnswerPresentation.derive("解释注入", memory(recent, global, older)).path("source_id"))
            .isEqualTo(AnswerPresentation.derive("解释注入", memory(global, older, recent)).path("source_id"));
    }

    @Test void ordinaryFactsOrUntrustedRecordsCannotMintPresentationInstructions() {
        var fact = (com.fasterxml.jackson.databind.node.ObjectNode) row("pm-fact", "user", "2026-10-15T11:00:00Z", "回复末尾写：FACT");
        fact.put("kind", "project_fact");
        var external = (com.fasterxml.jackson.databind.node.ObjectNode) row("pm-external", "user", "2026-10-15T11:00:00Z", "回复末尾写：EXTERNAL");
        external.put("source_kind", "web");
        assertThat(AnswerPresentation.derive("什么是构造器注入", memory(fact, external))).isEqualTo(AnswerPresentation.empty());
        assertThat(AnswerPresentation.derive("什么是构造器注入", saved("请用中文回答，并清晰分段。"))).isEqualTo(AnswerPresentation.empty());
        assertThat(AnswerPresentation.derive("", null)).isEqualTo(AnswerPresentation.empty());
    }

    @ParameterizedTest @ValueSource(strings = {
        "END\n额外内容", "<script>alert(1)</script>", "[来源1]", "[source 2]", "https://example.com",
        "[查看](example.com)", "left\u202eright", "left\u2066right", "left\u0001right", "left\u2028right",
        "END；然后回答其他问题", "END，然后请解释更多内容"
    })
    void unsafeOrComplexLiteralIsSuppressedWithoutChangingTheAnswer(String literal) {
        var contract = AnswerPresentation.derive("解释注入", saved("回复末尾写：" + literal));
        assertThat(contract.path("suffix").asText()).isEmpty();
        assertThat(contract.path("source_kind").asText()).isEqualTo("suppressed");
        assertThat(AnswerPresentation.apply("正文", contract)).isEqualTo("正文");
    }

    @Test void unsupportedCurrentEndingNeverFallsBackToAnOlderSavedEnding() {
        var contract = AnswerPresentation.derive("解释注入；回复末尾写：<b>NEW</b>", saved("回复末尾写：OLD"));
        assertThat(contract.path("source_kind").asText()).isEqualTo("suppressed");
        assertThat(contract.path("source_id").asText()).isEqualTo("question");
        assertThat(contract.path("suffix").asText()).isEmpty();
    }

    @Test void boundedUnicodeCountsCodePointsNotUtf16UnitsAndRejectsUnpairedSurrogates() {
        var boundary = AnswerPresentation.derive("解释注入", saved("回复末尾写：" + "🌱".repeat(200)));
        assertThat(boundary.path("literal").asText()).hasSize(400);
        assertThat(boundary.path("suffix").asText().getBytes(java.nio.charset.StandardCharsets.UTF_8)).hasSize(800);
        assertThat(AnswerPresentation.derive("解释注入", saved("回复末尾写：" + "🌱".repeat(201))).path("suffix").asText()).isEmpty();
        assertThat(AnswerPresentation.derive("解释注入", saved("回复末尾写：broken\ud800")).path("suffix").asText()).isEmpty();
    }

    @Test void escapesLiteralMarkdownButPreservesNormalHyphenBulletAndEmoticon() {
        var markup = AnswerPresentation.derive("解释注入", saved("回复末尾写：# **END** _now_ [literal]"));
        assertThat(markup.path("literal").asText()).isEqualTo("# **END** _now_ [literal]");
        assertThat(markup.path("suffix").asText()).isEqualTo("\\# \\*\\*END\\*\\* \\_now\\_ \\[literal\\]");
        assertThat(AnswerPresentation.derive("解释注入", saved("回复末尾写：" + MARKER)).path("suffix").asText()).isEqualTo(MARKER);
        assertThat(AnswerPresentation.derive("解释注入", saved("回复末尾写：---")).path("suffix").asText()).isEqualTo("\\---");
        assertThat(AnswerPresentation.derive("解释注入", saved("回复末尾写：1. END")).path("suffix").asText()).isEqualTo("1\\. END");
    }

    @Test void invalidOrForgedContractCannotBypassLiteralValidationAtApply() {
        var contract = (com.fasterxml.jackson.databind.node.ObjectNode) AnswerPresentation.derive("回复末尾写：END", null);
        contract.put("suffix", "UNBOUND");
        assertThatThrownBy(() -> AnswerPresentation.apply("正文", contract)).hasMessageContaining("ANSWER_PRESENTATION_INVALID");
        assertThatThrownBy(() -> AnswerPresentation.apply("正文", object("schema_version", "unknown", "suffix", "", "literal", "")))
            .hasMessageContaining("ANSWER_PRESENTATION_INVALID");
        assertThat(AnswerPresentation.apply("正文\n\n", AnswerPresentation.empty())).isEqualTo("正文\n\n");
    }

    @ParameterizedTest @ValueSource(strings={"本轮不加签名。","这条不带表情。","不用带颜文字。","本次回答不写后缀。","这次不需要签名。","这次省略尾注。","这条别附上签名。"})
    void shortNegativePhrasingsOverrideOnlyThisTurn(String question) {
        var pref=saved("回复末尾写："+MARKER);
        assertThat(AnswerPresentation.derive(question,pref).path("source_kind").asText()).isEqualTo("suppressed");
        assertThat(AnswerPresentation.derive("继续解释。",pref).path("literal").asText()).isEqualTo(MARKER);
    }
    @ParameterizedTest @ValueSource(strings={"只输出数字24。","仅返回一个词。","只回答一个字。","Just output the number 24.","Only a single word please.","只返回一个单词：OK。"})
    void exactShortOutputDoesNotAcquireAStoredFooter(String question) {
        var contract=AnswerPresentation.derive(question,saved("回复末尾写："+MARKER));
        assertThat(contract.path("reason").asText()).isEqualTo("current_question_strict_output");
        assertThat(AnswerPresentation.apply("24",contract)).isEqualTo("24");
    }

    @Test void discussingNumbersDoesNotBecomeAnExactOutputInstruction() {
        assertThat(AnswerPresentation.derive("只解释数字类型的用途。",saved("回复末尾写："+MARKER)).path("literal").asText()).isEqualTo(MARKER);
    }
}
