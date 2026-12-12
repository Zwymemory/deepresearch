package com.deepresearch.workflow;

import org.junit.jupiter.api.Test;
import java.util.List;
import static org.assertj.core.api.Assertions.*;

class ConversationFactsTest {
    ConversationFacts.Patch patch(String value){return new ConversationFacts.Patch("topic","held-out",List.of(),"预算",value,"plan","source",1,"原话",0,2,"hash");}
    @Test void correctionInOneSourceWinsOverAnOldValueEvenWhenOutputOrderIsReversed() {
        var old=patch("减三分之一");var newer=patch("减20%");String source="不再减三分之一，改为白糖在按人数缩放后减20%。";
        assertThat(ConversationFacts.resolveWithinSource(old,newer,source)).isSameAs(newer);
        assertThat(ConversationFacts.resolveWithinSource(newer,old,source)).isSameAs(newer);
        var amount=patch("9180元");var previous=patch("7000元");
        assertThat(ConversationFacts.resolveWithinSource(amount,previous,"预算改为9180元，原来7000元不再有效。")).isSameAs(amount);
    }
    @Test void ambiguousValuesAreNotGuessedAndFullNegationIsKept() {
        assertThat(ConversationFacts.resolveWithinSource(patch("30元"),patch("40元"),"可能30元，也可能40元，尚未确定。")).isNull();
        var full=patch("禁止自动发送邮件");assertThat(ConversationFacts.resolveWithinSource(patch("发送邮件"),full,"禁止自动发送邮件。")).isSameAs(full);
    }
    @Test void inheritanceMarkersNeverReplaceTheUnchangedValueAndLiteralNamesAreAllowed() {
        for(String v:List.of("不动","不变","其余不变","沿用上次调整","保持原值","周四和周六沿用上次调整","总预算不变","仍是之前那份固定样本","仍为同一批样本"))assertThat(ConversationFacts.inheritance("周六时长",v,"plan")).isTrue();
        assertThat(ConversationFacts.inheritance("活动代号","不动","plan")).isFalse();
        assertThat(ConversationFacts.inheritance("周六时长","撤回","retracted")).isFalse();
        assertThat(ConversationFacts.inheritance("预算","新预算改为6800元，其他不变","plan")).isFalse();
        assertThat(ConversationFacts.inheritance("代码修改约束","保持代码不变","plan")).isFalse();
        assertThat(ConversationFacts.inheritance("禁用食材限制","不能加入的食材沿用最初原方","plan")).isTrue();
        assertThat(ConversationFacts.inheritance("案例数","原来43次，现仍为46次","reported")).isFalse();
        assertThat(ConversationFacts.inheritance("导出限制","导出仍须人工确认","plan")).isFalse();
    }
    @Test void scalarDimensionsCannotBeOverwrittenByAnnotationsOrOtherDimensions() {
        assertThat(ConversationFacts.compatibleDimension("单价改为970元","一间房住三晚","plan")).isFalse();
        assertThat(ConversationFacts.compatibleDimension("830克","标为毫升","reported")).isFalse();
        assertThat(ConversationFacts.compatibleDimension("970元","单价改为1030元","plan")).isTrue();
        assertThat(ConversationFacts.compatibleDimension("970元","无法确定","unknown")).isTrue();
        assertThat(ConversationFacts.inheritance("比例","人数方案仍按最近确定的比例","plan")).isTrue();
        assertThat(ConversationFacts.inheritance("比例","不要更改原方","plan")).isTrue();
    }
    @Test void synthesizedDossierNamesBindOnlyThroughAnIdentifierActuallyPresentInTheSource() {
        assertThat(ConversationFacts.sourceTopic("T72实验","另有实验摘要T72，9个案例。" )).isEqualTo("T72");
        assertThatThrownBy(()->ConversationFacts.sourceTopic("T73实验","只有实验摘要T72。" )).hasMessage("FACT_TOPIC_MISMATCH");
    }
}
