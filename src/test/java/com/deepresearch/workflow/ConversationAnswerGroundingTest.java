package com.deepresearch.workflow;

import org.junit.jupiter.api.Test;
import java.util.List;
import static com.deepresearch.evidence.EvidenceJson.*;
import static org.assertj.core.api.Assertions.*;

class ConversationAnswerGroundingTest {
    @Test void missingRecordsDoNotBecomeNegativeExecutionOrPaymentFacts() {
        var data=object("current_question","之前没有提供恢复演练日志，也未给出付款记录，现在能确认吗？");
        var result=ConversationAnswerGrounding.apply("恢复演练：**尚未完成**，没有演练日志。\n预算：估算合规、尚未支付完成。",data);
        assertThat(result.adjusted()).isTrue();assertThat(result.text()).contains("无法确认是否完成","无法确认是否已支付").doesNotContain("尚未完成","尚未支付完成");
    }
    @Test void explicitUserNegativeFactsAndUnrelatedTaskStatesArePreserved() {
        var data=object("current_question","恢复演练尚未完成，日志未提供。我还没付款，也未给出付款记录。");
        String answer="恢复演练尚未完成。预算尚未支付。";
        assertThat(ConversationAnswerGrounding.apply(answer,data).text()).isEqualTo(answer);
        var explicit=object("current_question","这个项目尚未完成恢复演练，日志没有提供。");
        assertThat(ConversationAnswerGrounding.apply("恢复演练尚未完成。",explicit).text()).isEqualTo("恢复演练尚未完成。");
        var missing=object("current_question","没有提供恢复演练日志。");
        assertThat(ConversationAnswerGrounding.apply("代码审查尚未完成。",missing).text()).isEqualTo("代码审查尚未完成。");
    }
    @Test void correctAbstentionAndQuotedWarningsAreNotRewritten() {
        var data=object("current_question","未提供恢复演练日志。");
        String answer="无法确认恢复演练是否完成。不能由无日志推断恢复演练尚未完成。";
        assertThat(ConversationAnswerGrounding.apply(answer,data).text()).isEqualTo(answer);
    }
    @Test void unsupportedAssistantStatementsCannotCancelTheUserEvidenceBoundary() {
        var data=object("current_question","请评估是否完成恢复。","original_history_lookback",List.of(object("question","没有提供恢复演练日志。","answer","恢复演练尚未完成。")));
        assertThat(ConversationAnswerGrounding.apply("恢复演练尚未完成。",data).text()).contains("无法确认是否完成");
    }
    @Test void ambiguousUnexecutedSlashUnverifiedCannotTurnAbsenceIntoANegativeFact() {
        var data=object("current_question","没有提供恢复演练日志。");
        var result=ConversationAnswerGrounding.apply("恢复演练没有完成证据，只能记为未执行/未验证。",data);
        assertThat(result.adjusted()).isTrue();assertThat(result.text()).contains("是否执行无法确认").doesNotContain("未执行/未验证");
        var known=object("current_question","恢复演练未执行，日志没有提供。");
        assertThat(ConversationAnswerGrounding.apply("恢复演练未执行/未验证。",known).text()).contains("未执行/未验证");
    }
    @Test void unpaidSlashUnverifiedDoesNotMisstateAPlanAsANegativePaymentFact() {
        var missing=object("current_question","没有提供付款凭证。");
        assertThat(ConversationAnswerGrounding.apply("付款状态为未付款/未核实。",missing).text()).contains("无法确认是否已付款");
        var known=object("current_question","我还没付款，也没有付款凭证。");
        assertThat(ConversationAnswerGrounding.apply("付款状态未付款/未核实。",known).text()).contains("未付款/未核实");
    }
}
