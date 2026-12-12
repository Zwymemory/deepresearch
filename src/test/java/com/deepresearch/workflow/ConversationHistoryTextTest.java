package com.deepresearch.workflow;

import org.junit.jupiter.api.Test;
import static org.assertj.core.api.Assertions.*;
import static com.deepresearch.evidence.EvidenceJson.*;
import java.nio.charset.StandardCharsets;
import java.util.List;

class ConversationHistoryTextTest {
    @Test void longUnicodeSourcesKeepExactOffsetsAndFindLateNumericFields() {
        String text="背景说明。".repeat(1400)+"\n设备网关端口9127，备份03:45，保留14天。\n新更正：月费385元，禁止自动外发。";
        var terms=ConversationHistoryText.terms("回到最开始那个系统，"+"请按约定说明。".repeat(20)+"最后列端口、备份和每月成本。");
        assertThat(terms).contains("端口","备份","每月");
        var found=ConversationHistoryText.ranked(text,terms);assertThat(found).anySatisfy(p->assertThat(p.text()).contains("9127","03:45"));
        for(var p:ConversationHistoryText.passages(text+"\n🙂".repeat(1000))) {
            assertThat(p.text()).isEqualTo((text+"\n🙂".repeat(1000)).substring(p.start(),p.end()));
            assertThat(p.text().getBytes(StandardCharsets.UTF_8)).hasSizeLessThanOrEqualTo(1800);
        }
    }
    @Test void exactLongQuestionAnchorsPreserveNumbersAndNegationWithoutTakingEntireQuestion() {
        String q="背景。".repeat(1200)+"\n一次性成本2875元，每月385元，观察期八个月。\n设备端口9127，备份03:45，禁止自动邮件。";
        var input=object("messages",List.of(object("turnId","source-long","question",q,"answer","尚未验证。")));
        var output=object("overview","方案尚未验证。","items",List.of(object("kind","fact","text","一次性成本2875元。","turnIds",List.of("source-long"))));
        var result=ConversationSummaries.validate(output,input);String anchors=result.path("anchors").toString();
        assertThat(anchors).contains("2875","385","9127","03:45","禁止自动邮件");
        for(var a:result.path("anchors"))assertThat(a.path("text").asText()).isEqualTo(q.substring(a.path("start").asInt(),a.path("end").asInt()));
    }
    @Test void budgetBoundariesNeverSplitAnOrdinaryAmountOrTime() {
        String source="a".repeat(1795)+" 4200.50元与03:45备份。";
        var slices=ConversationHistoryText.passages(source);
        assertThat(slices).anySatisfy(p->assertThat(p.text()).contains("4200.50"));
        assertThat(slices).anySatisfy(p->assertThat(p.text()).contains("03:45"));
    }
    @Test void numberedChitchatCannotEvictImportantOriginalConstraints() {
        var messages=JSON.createArrayNode();
        for(int i=0;i<20;i++)messages.add(object("turnId","chat-"+i,"question","学习记录第"+i+"轮。","answer","继续。"));
        var previous=object("anchors",List.of(object("turnId","budget-original","text","预算300元，禁止自动邮件。")));
        var result=ConversationSummaries.validate(object("overview","背景。","items",List.of()),object("previousSummary",previous,"messages",messages));
        assertThat(result.path("anchors").toString()).contains("budget-original","300元","禁止自动邮件");
    }
    @Test void unfinishedAndUnsupportedNumericSummariesAreRejectedInsteadOfPublishedReady() {
        var input=object("messages",List.of(object("turnId","s","question","预算300元。","answer","预算300元。")));
        var unfinished=object("overview","项目。","items",List.of(object("kind","fact","text","预算300元（余量30","turnIds",List.of("s"))));
        assertThatThrownBy(()->ConversationSummaries.validate(unfinished,input)).hasMessage("SUMMARY_INVALID_OUTPUT");
        var invented=object("format_version",2,"overview","项目。","items",List.of(object("kind","fact","text","预算30元。","turnIds",List.of("s"))));
        assertThatThrownBy(()->ConversationSummaries.validate(invented,input)).hasMessage("SUMMARY_INVALID_OUTPUT");
        var good=object("format_version",2,"overview","预算300元。","items",List.of());
        assertThat(ConversationSummaries.validate(good,input).path("overview").asText()).isEqualTo("预算300元。");
    }
}
