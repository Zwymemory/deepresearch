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
