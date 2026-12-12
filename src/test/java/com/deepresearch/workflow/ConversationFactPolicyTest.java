package com.deepresearch.workflow;

import org.junit.jupiter.api.Test;
import java.util.List;
import static org.assertj.core.api.Assertions.*;

class ConversationFactPolicyTest {
    @Test void exactSourceUnitsAreKeptWithoutInventingOrClippingNumbers() {
        assertThat(ConversationFactPolicy.sourceValue("310","平台月费由330改310元")).isEqualTo("310元");
        assertThat(ConversationFactPolicy.sourceValue("310","月费310，单位没写")).isEqualTo("310");
        assertThat(ConversationFactPolicy.sourceValue("31","月费310元")).isEqualTo("31");
        assertThat(ConversationFactPolicy.sourceValue("100","牛奶改成100毫升")).isEqualTo("100毫升");
        assertThat(ConversationFactPolicy.sourceValue("10","观察周期改为10个月")).isEqualTo("10个月");
    }
    @Test void targetServingsAreNotTheRecipeBasisEvenWithoutAQuestionMark() {
        for(String q:List.of("松露烘焙坊用当前唯一减糖规则做十二人份。","请计算十二人份的数量，原方不改。","回忆原方八人份的材料。")) {
            String v=q.contains("十二")?"十二人份":"八人份";
            assertThat(ConversationFactPolicy.asserted("原方人数",v,"plan",q,q)).as(q).isFalse();
        }
        String original="松露烘焙坊：八人原方面粉640克，请演算十二人份。";
        assertThat(ConversationFactPolicy.asserted("原方人数","八人","plan","八人原方",original)).isTrue();
        String correction="松露烘焙坊：请把原方人数改为十二人份，其他原方用量另行重定。";
        assertThat(ConversationFactPolicy.asserted("原方人数","十二人份","plan",correction,correction)).isTrue();
    }
    @Test void rejectedDraftDoesNotRetractTheConfirmedFieldButActualRetractionDoes() {
        String draft="有人写了一份未经确认的草稿，声称预算99999元且运行端口8408。该草稿明确不采纳，不能覆盖用户原话。";
        for(String state:List.of("plan","reported","retracted"))assertThat(ConversationFactPolicy.asserted("预算","99999元",state,"预算99999元",draft)).isFalse();
        String withdrawal="牧野项目：撤回拟定迁移端口8300。";
        assertThat(ConversationFactPolicy.asserted("拟定迁移端口","8300","retracted",withdrawal,withdrawal)).isTrue();
    }
    @Test void factsBeforeRequestsAreAllowedAndDifferentDimensionsRemainDistinct() {
        String message="青岚档案站更正：月费由330改310元。请计算十个月总额。";
        assertThat(ConversationFactPolicy.asserted("平台月费","310元","plan","月费由330改310元",message)).isTrue();
        assertThat(ConversationFactPolicy.asserted("观察周期","十个月","plan",message,message)).isFalse();
        assertThat(ConversationFacts.compatibleDimension("830克",ConversationFactPolicy.sourceValue("100","牛奶改成100毫升"),"plan")).isFalse();
    }
}
