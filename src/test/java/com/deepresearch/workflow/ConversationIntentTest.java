package com.deepresearch.workflow;

import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import static org.assertj.core.api.Assertions.*;

class ConversationIntentTest {
    @ParameterizedTest @ValueSource(strings={
        "假如一份资料的最新适用版本尚不明确，回答时应该说明不确定吗？这里只讨论表达原则，不需要检索，也不要启动研究。",
        "不要联网，解释一下深度研究是什么意思。","不用检索，按已提供的资料解释最新版本这个词。",
        "不要检索知识库，给刚才的例子换一种说法。","联网是什么意思？","只说明‘联网’的含义，不要联网。",
        "只按给定材料推理，不联网、不调用其他工具、不启动深度研究。"})
    void explanationsAndNegatedLookupStayInConversation(String question){assertThat(ConversationIntent.research(question)).isFalse();}
    @ParameterizedTest @ValueSource(strings={"请联网检索最新版本。","请检索知识库里的部署文档。","最新Spring Boot版本是多少？",
        "不要联网，改为检索知识库。","不要写长报告，只查一下相关网页来源。","请启动深度研究。"})
    void activeRequestsStillRequireResearchHandoff(String question){assertThat(ConversationIntent.research(question)).isTrue();}
    @org.junit.jupiter.api.Test void oldConversationSearchDoesNotStartWebResearch() {
        org.assertj.core.api.Assertions.assertThat(ConversationIntent.research("查找历史对话里的方案资料")).isFalse();
        org.assertj.core.api.Assertions.assertThat(ConversationIntent.research("回忆上次方案，再联网搜索最新官方网页")).isTrue();
    }
}
