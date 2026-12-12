package com.deepresearch.workflow;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import static org.assertj.core.api.Assertions.*;
import static com.deepresearch.evidence.EvidenceJson.*;
import java.util.List;
class MemoryOrganizationRulesTest {
    @ParameterizedTest
    @ValueSource(strings={"Today, I prefer brief replies.","Tomorrow I prefer brief replies.",
            "I prefer brief replies for 2 hours.","I prefer brief replies for 2 days.",
            "I always use CSV for two hours.","I always prefer terse replies today."})
    void englishTemporaryRequirementsCannotBecomeGlobalHabits(String text) {
        assertThat(MemoryOrganizationRules.allowed("habit",text,text)).as(text).isFalse();
    }
    @ParameterizedTest
    @ValueSource(strings={"I always use English.","I prefer concise technical explanations.",
            "I always prefer brief replies.","I prefer tomorrowland examples.",
            "I prefer todayish sample identifiers."})
    void durableEnglishPreferencesAreAcceptedWithoutMistakingWordFragmentsForTimeScope(String text) {
        assertThat(MemoryOrganizationRules.allowed("habit",text,text)).as(text).isTrue();
    }
    @Test void temporaryScopesAndQuestionsNeverBecomeHabits() {
        for(String text:List.of("这次先详细一点，以后按之前的习惯。","今天用英文，长期偏好不变。","以后是不是用中文？","临时要求：以后用中文。","例如：以后都用英文。","我默认用中文，api_key=secret","For this turn I prefer English","我长期习惯用中文，但不要把这个习惯存入记忆。","我长期习惯先看结论，不需要替我保存。","这只是例子：我以后都用中文。","转述：他以后喜欢详细解释。"))
            assertThat(MemoryOrganizationRules.allowed("habit",text,text)).as(text).isFalse();
    }
    @Test void exactSourceAndDurabilityRequired() {
        assertThat(MemoryOrganizationRules.allowed("habit","我长期习惯先看结论。","我长期习惯先看结论。")).isTrue();
        assertThat(MemoryOrganizationRules.allowed("habit","请简短回答。","请简短回答。")).isFalse();
        assertThat(MemoryOrganizationRules.allowed("habit","我长期习惯先看结论。","我长期习惯先看详细结论。")).isFalse();
        assertThat(MemoryOrganizationRules.allowed("experience","我的经验：下次发布前先验证回滚。","我的经验：下次发布前先验证回滚。")).isTrue();
        assertThat(MemoryOrganizationRules.allowed("experience","服务端口8080。","服务端口8080。")).isFalse();
    }
    @Test void validatesSourceDedupAndProjectExperienceScope() {
        var src=object("turnId","t1","question","我长期习惯用中文。");var exp=object("turnId","t2","question","复盘经验：下次先验证回滚。");
        var habit=object("category","habit","key","输出语言","turnId","t1","quote",src.path("question"));
        var experience=object("category","experience","key","发布经验","turnId","t2","quote",exp.path("question"));
        var result=MemoryOrganizationRules.validate(object("candidates",List.of(habit,habit,experience,object("category","habit","key","伪造","turnId","t3","quote","以后用英文"))),JSON.valueToTree(List.of(src,exp)),"project-1");
        assertThat(result).hasSize(2);assertThat(result.get(0).path("scope").asText()).isEqualTo("user");
        assertThat(result.get(1).path("scope").asText()).isEqualTo("project");assertThat(result.get(1).path("kind").asText()).isEqualTo("decision");
    }

    @Test void boundedDurationsNeverBecomeDurableEvenWhenTheyContainDefaultOrAlways() {
        for(String text:List.of("接下来10分钟默认用英文。","这场演示期间我习惯只看结论。","本次会议期间默认不要代码。","会话期间一直用英文。","未来两小时默认简短。","直到演示结束默认只用英文。","For the next 10 minutes always use English.","During this demo I prefer English.","我只在明天的面试时习惯先讲结论。","Tonight I always use English.","I prefer English for 10 minutes."))
            assertThat(MemoryOrganizationRules.allowed("habit",text,text)).as(text).isFalse();
    }
    @Test void independentDurableStatementsSurviveAnUnrelatedTemporaryRequestOrQuestion() {
        String durable="我长期习惯先看结论。";
        for(String message:List.of("今天先讲例子。"+durable,"这次先用英文；"+durable,"这道题怎么解？"+durable,durable+"今天能讲一个例子吗？",durable+"\n这场演示期间先用英文。"))
            assertThat(MemoryOrganizationRules.allowed("habit",message,durable)).as(message).isTrue();
    }
    @Test void aProposalCannotRemoveScopeNegationOrQuotationContext() {
        for(String message:List.of("这次先用英文，我长期习惯先看结论。","我长期习惯先看结论，但仅限这次。","我长期习惯先看结论，但不要保存。","引用示例：\n我长期习惯先看结论。","这场演示期间：\n我长期习惯先看结论。","这场演示期间：\n先讲重点。\n我长期习惯先看结论。","他说：“先讲重点。\n我长期习惯先看结论。”","```text\n我长期习惯先看结论。\n```"))
            assertThat(MemoryOrganizationRules.allowed("habit",message,"我长期习惯先看结论。")).as(message).isFalse();
        assertThat(MemoryOrganizationRules.allowed("habit","我长期习惯先看结论。不要保存任何记忆。","我长期习惯先看结论。")).isFalse();
    }

    @Test void stablePreferencesAndRetrospectiveLessonsAreNotTemporary() {
        String habit="我的固定偏好是使用中文解释。",lesson="今天复盘得到一条经验：以后发布前先验证回滚。";
        assertThat(MemoryOrganizationRules.allowed("habit",habit,habit)).isTrue();
        assertThat(MemoryOrganizationRules.allowed("experience",lesson,lesson)).isTrue();
        assertThat(MemoryOrganizationRules.allowed("experience","今天复盘得到一条经验：以后发布前先验证回滚，但只限这次。","今天复盘得到一条经验：以后发布前先验证回滚，但只限这次。")).isFalse();
    }
}
