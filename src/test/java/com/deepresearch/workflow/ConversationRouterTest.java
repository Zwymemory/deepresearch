package com.deepresearch.workflow;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import static com.deepresearch.workflow.ConversationRouter.Action.*;
import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.*;

class ConversationRouterTest {
    private final IntentScorer scorer = mock(IntentScorer.class);
    private final ConversationRouter router = new ConversationRouter(scorer);

    static ConversationService.Request request(String message, String provider) {
        return new ConversationService.Request(message, "auto", null, null, null, null, null, provider);
    }

    @Test void explicitAndExistingDecisionsNeverCallTheOptionalScorer() {
        for (String text : new String[]{"请联网检索最新版本", "不要联网，改为检索知识库","解释一下什么是负载均衡，然后联网查一下官方资料"})
            assertThat(router.decide(request(text, "jev")).action()).isEqualTo(HANDOFF);
        for (String text : new String[]{"帮我回忆上次谈的方案", "禁止上网，分析材料", "翻译“搜索知识库”", "只用已有信息回答",
                "深度研究通常用在什么情况下", "请解释引用官方来源的作用", "😀".repeat(513)})
            assertThat(router.decide(request(text, "jev")).action()).isEqualTo(CONVERSE);
        assertThat(router.decide(request("新任务", null)).action()).isEqualTo(CONVERSE);
        for (String mode : new String[]{"chat", "followup", "research"}) {
            var decision = router.decide(new ConversationService.Request("新任务", mode, null, null, null, null, null, "jev"));
            assertThat(decision.action()).isEqualTo(mode.equals("research") ? HANDOFF : CONVERSE);
        }
        verifyNoInteractions(scorer);
    }

    @ParameterizedTest @ValueSource(strings={
            "不用找旧规定，去官网核对本月修订的条款。",
            "帮我找出本月公布的收费表，不要直接付款。",
            "上次说的是北区。这回请调取南区的记录。",
            "不要查公开课平台，改查学习中心知识库。"})
    void separateAffirmativeRequestMayReceiveOneFullMessageReview(String message) {
        when(scorer.provider()).thenReturn("mlx");
        when(scorer.score(message)).thenReturn(new IntentScorer.Score("ok",0.97,"local",null,null,1));
        var decision = router.decide(request(message,"mlx"));
        assertThat(decision.action()).isEqualTo(HANDOFF);
        assertThat(decision.reviewedRule()).isEqualTo(message.startsWith("上次") ? "history" : "protected_text");
        assertThat(decision.view().path("reviewedRule").asText()).isEqualTo(decision.reviewedRule());
        assertThat(decision.view().toString()).doesNotContain(message);
        verify(scorer).score(message);
    }

    @Test void protectedExamplesAndExplicitScopeNeverOptIntoScoring() {
        String text = "上次说的是北区。这回调取南区的记录。";
        for (String prompt : new String[]{"翻译“请查官网，核对今年的公告”。", "只解释「读取工单」是什么意思。",
                "不要去官网核对今年公告，按我贴的内容整理。","上次请你核对官网，今天只回忆那段对话。",
                "别去找更多职位了。只看上面这两份岗位说明。","请把‘调取记录’改写成一句话。",
                "不要再查公告，核对我提供的文件即可。","翻译下面这段话：“请查最新公告",text + "长".repeat(513)})
            assertThat(router.decide(request(prompt, "jev")).action()).isEqualTo(CONVERSE);
        assertThat(router.decide(request(text,"rules")).action()).isEqualTo(CONVERSE);
        assertThat(router.decide(request(text,null)).action()).isEqualTo(CONVERSE);
        assertThat(router.decide(new ConversationService.Request(text,"auto",null,null,null,null,"conv-source","jev")).action())
                .isEqualTo(CONVERSE);
        verifyNoInteractions(scorer);
    }

    @Test void mixedRequestStillHonorsConsentAndCanBeDeclinedOrDeferred() {
        String text = "上次谈过这个。这回请调取新记录。";
        when(scorer.provider()).thenReturn("jev");
        assertThat(router.decide(request(text, "mlx")).reason()).isEqualTo("provider_mismatch");
        verify(scorer, never()).score(anyString());
        when(scorer.score(text)).thenReturn(new IntentScorer.Score("ok",0.01,"jev",1,1,1),
                new IntentScorer.Score("ok",0.48,"jev",1,1,1),
                new IntentScorer.Score("timeout",null,null,null,null,10));
        assertThat(router.decide(request(text,"jev")).action()).isEqualTo(CONVERSE);
        assertThat(router.decide(request(text,"jev")).reason()).isEqualTo("uncertain");
        assertThat(router.decide(request(text,"jev")).reason()).isEqualTo("scorer_unavailable");
        verify(scorer, times(3)).score(text);
    }

    @Test void anImplicitSecondClauseCanBeReviewedLocallyButNeverBroadensHostedScope() {
        String message = "不要直接报名。下周的班还有名额吗？";
        assertThat(router.decide(request(message, "jev")).reason()).isEqualTo("protected_text");
        assertThat(router.decide(request("翻译“上周的班。还有名额吗？”", "mlx")).reason()).isEqualTo("protected_text");
        assertThat(router.decide(request("上次讨论的内容", "mlx")).reason()).isEqualTo("history");
        verifyNoInteractions(scorer);
        when(scorer.provider()).thenReturn("mlx");
        when(scorer.score(message)).thenReturn(new IntentScorer.Score("ok", 0.98, "local", null, null, 1));
        var result = router.decide(request(message, "mlx"));
        assertThat(result.action()).isEqualTo(HANDOFF);
        assertThat(result.reviewedRule()).isEqualTo("protected_text");
        verify(scorer).score(message);
    }

    @Test void aClientOptingIntoLocalScoringCanNeverTriggerTheHostedProvider() {
        when(scorer.provider()).thenReturn("jev");
        var decision = router.decide(request("比较两种做法", "mlx"));
        assertThat(decision.action()).isEqualTo(CLARIFY);
        assertThat(decision.reason()).isEqualTo("provider_mismatch");
        verify(scorer, never()).score(anyString());
    }

    @ParameterizedTest @ValueSource(doubles={0,0.1,0.11,0.5,0.89,0.9,1})
    void aScoreCanOnlyRecommendHandoffOrAbstainOrPassToConversation(double probability) {
        when(scorer.provider()).thenReturn("mlx");
        String prompt = "请帮忙核对现行条款";
        when(scorer.score(prompt)).thenReturn(new IntentScorer.Score("ok",probability,"local",null,null,11));
        var result = router.decide(request(prompt,"mlx"));
        assertThat(result.action()).isEqualTo(probability >= 0.9 ? HANDOFF : probability <= 0.1 ? CONVERSE : CLARIFY);
        assertThat(result.view().toString()).doesNotContain(prompt);
        verify(scorer).score(prompt);
    }

    @ParameterizedTest @ValueSource(strings={"unavailable","invalid","timeout","disabled","busy"})
    void failedScoreDoesNotGenerateAnAnswerOrStartResearch(String state) {
        when(scorer.provider()).thenReturn("jev");
        when(scorer.score(anyString())).thenReturn(new IntentScorer.Score(state,null,null,null,null,13));
        var decision=router.decide(request("明天开馆吗","jev"));
        assertThat(decision.action()).isEqualTo(CLARIFY);
        assertThat(decision.skipRecall()).isTrue();
        assertThat(decision.view().at("/score/state").asText()).isEqualTo(state);
    }
}
