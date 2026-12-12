package com.deepresearch.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.Test;
import java.util.*;
import static com.deepresearch.evidence.EvidenceJson.*;
import static org.assertj.core.api.Assertions.*;

class AgentLiteralRequirementTextTest {
    static ObjectNode binding() {
        return object("memory_reliability_policy","memory-reliability/9",
            "instruction_policy","agent-obligation-instruction/4",
            "requirement_text_policy","question-span-literal/1");
    }
    static ObjectNode wire(String q,List<List<Integer>> selections,boolean sameScope) {
        var units=AgentQuestionSegments.mapping(q).path("segments");var rows=JSON.createArrayNode();
        for(int i=0;i<selections.size();i++) {
            var refs=JSON.createArrayNode();for(int j:selections.get(i)) refs.add(units.get(j).path("segment_id"));
            rows.add(object("text","Planner expansion "+i,"kind","factual","segment_ids",refs,
                "applicability",object("subject",sameScope?"same":"scope-"+i,"version",unknown("Not established"),
                    "valid_at",unknown("Not established"),"conditions",List.of())));
        }
        return object("planner_contract",AgentObligationContext.PLANNER,"claims_contract",AgentObligationContext.CLAIMS,
            "obligations",rows,"constraints",List.of());
    }
    static ObjectNode receipt(String q,JsonNode raw,JsonNode projected,JsonNode policy) {
        var map=AgentQuestionSegments.mapping(q);
        var value=object("planner_contract",AgentObligationContext.PLANNER,"requirements",projected);
        var bound=object("planner_contract",AgentObligationContext.PLANNER,"claims_contract",AgentObligationContext.CLAIMS,
            "continuation_contract","agent-frozen-requirements/2","planning_phase","initial",
            "planner_settlement_contract","agent-planner-settlement/1","question_mapping_version",AgentQuestionSegments.MAPPING,
            "question_sha256",map.path("question_sha256"),"question_mapping_sha256",map.path("mapping_sha256"),
            "planner_declaration",canonical(raw),"wire_response_sha256",sha(canonical(raw)),"response_sha256",sha(canonical(value)));
        policy.fields().forEachRemaining(e->bound.set(e.getKey(),e.getValue()));
        return object("value",value,"request_binding",bound);
    }
    @Test void rawObligationRolesExcludeSourceAndLiteralFooterButKeepTheirAnchorsAndConditions() {
        String q="根据知识库；比较机制😀；回复末尾DONE。";
        var raw=wire(q,List.of(List.of(1)),false);var units=AgentQuestionSegments.mapping(q).path("segments");
        raw.set("constraints",JSON.valueToTree(List.of(
            object("role","source","segment_ids",List.of(units.get(0).path("segment_id")),"obligation_indices",List.of(0)),
            object("role","output","segment_ids",List.of(units.get(2).path("segment_id")),"obligation_indices",List.of(0)))));
        var adapted=AgentObligationContext.adapt(q,raw);String before=canonical(raw);
        var projected=AgentObligationContext.literalDrafts(q,adapted,raw,binding());
        assertThat(projected.get(0).path("text").asText()).isEqualTo("比较机制😀；").doesNotContain("DONE");
        assertThat(projected.get(0).path("question_spans")).isEqualTo(adapted.get(0).path("question_spans"));
        assertThat(projected.get(0).path("applicability")).isEqualTo(adapted.get(0).path("applicability"));
        assertThat(canonical(projected.get(0).path("applicability"))).contains("回复末尾DONE。");
        assertThat(canonical(raw)).isEqualTo(before);
    }
    @Test void explicitFailureAndValidationRequestsAreNotRemoved() {
        String q="说明失败条件😀；给出验证方法。";var raw=wire(q,List.of(List.of(0,1)),false);
        var projected=AgentObligationContext.literalDrafts(q,AgentObligationContext.adapt(q,raw),raw,binding());
        assertThat(projected.get(0).path("text").asText()).isEqualTo(q);
    }
    @Test void anyLongUnicodeObligationFallsBackWholeGroupWithoutTruncation() {
        String q="😀".repeat(401)+"；短问题。";var raw=wire(q,List.of(List.of(0),List.of(1)),false);
        var adapted=AgentObligationContext.adapt(q,raw);
        assertThat(AgentObligationContext.literalDrafts(q,adapted,raw,binding())).isEqualTo(adapted);
    }
    @Test void canonicalDuplicateAfterScopeNormalizationFallsBackWholeGroup() {
        String q="同一用户问题。";var raw=wire(q,List.of(List.of(0),List.of(0)),true);
        var adapted=AgentObligationContext.adapt(q,raw);
        ((ObjectNode)adapted.get(0).path("applicability")).set("conditions",JSON.valueToTree(List.of("b","a")));
        ((ObjectNode)adapted.get(1).path("applicability")).set("conditions",JSON.valueToTree(List.of("a","b")));
        assertThat(AgentObligationContext.literalDrafts(q,adapted,raw,binding())).isEqualTo(adapted);
    }
    @Test void rawDeclarationHashAndProjectedNativeValueRemainSeparateAndReplayExactly() {
        String q="说明当前机制。";var raw=wire(q,List.of(List.of(0)),false);String unchanged=canonical(raw);
        var projected=AgentObligationContext.literalDrafts(q,AgentObligationContext.adapt(q,raw),raw,binding());
        var receipt=receipt(q,raw,projected,binding());
        assertThat(AgentObligationContext.declarations(q,receipt)).isEqualTo(projected);
        assertThat(receipt.path("request_binding").path("planner_declaration").asText()).isEqualTo(unchanged);
        assertThat(receipt.path("request_binding").path("wire_response_sha256").asText()).isEqualTo(sha(unchanged));
        assertThat(receipt.path("request_binding").path("response_sha256").asText()).isEqualTo(sha(canonical(receipt.path("value"))));
        assertThat(AgentObligationContext.declarations(q,receipt)).isEqualTo(projected);
        ((ObjectNode)receipt.path("value").path("requirements").get(0)).put("text","Changed after freezing");
        ((ObjectNode)receipt.path("request_binding")).put("response_sha256",sha(canonical(receipt.path("value"))));
        assertThat(AgentObligationContext.declarations(q,receipt).isNull()).isTrue();
    }
    @Test void markedProjectionRequiresNativeNineAndExactTrustedBindingWhileUnmarkedLegacyStaysReadable() {
        assertThat(AgentObligationContext.nativePolicyMatches(object("memory_reliability_policy","memory-reliability/9"),binding())).isTrue();
        assertThat(AgentObligationContext.nativePolicyMatches(object("memory_reliability_policy","memory-reliability/8"),binding())).isFalse();
        assertThat(AgentObligationContext.nativePolicyMatches(object("memory_reliability_policy","memory-reliability/9"),object())).isTrue();
        String q="原问题。";var raw=wire(q,List.of(List.of(0)),false);var adapted=AgentObligationContext.adapt(q,raw);
        for(String field:List.of("memory_reliability_policy","instruction_policy","requirement_text_policy")) {
            var changed=binding();changed.put(field,"foreign/9");
            assertThatThrownBy(()->AgentObligationContext.literalDrafts(q,adapted,raw,changed)).isInstanceOf(RuntimeException.class);
            assertThat(AgentObligationContext.nativePolicyMatches(object("memory_reliability_policy","memory-reliability/9"),changed)).isFalse();
        }
        assertThat(AgentObligationContext.literalDrafts(q,adapted,raw,object())).isEqualTo(adapted);
    }
    @Test void tenProjectionRequiresMatchingNativeSnapshotAndPreservesNineReplay() {
        String q="说明当前机制。";var raw=wire(q,List.of(List.of(0)),false);
        var ten=binding();ten.put("memory_reliability_policy","memory-reliability/10");
        var projected=AgentObligationContext.literalDrafts(q,AgentObligationContext.adapt(q,raw),raw,ten);
        assertThat(projected.get(0).path("text").asText()).isEqualTo(q);
        assertThat(AgentObligationContext.declarations(q,receipt(q,raw,projected,ten))).isEqualTo(projected);
        assertThat(AgentObligationContext.nativePolicyMatches(object("memory_reliability_policy","memory-reliability/10"),ten)).isTrue();
        assertThat(AgentObligationContext.nativePolicyMatches(object("memory_reliability_policy","memory-reliability/9"),ten)).isFalse();
        assertThat(AgentObligationContext.nativePolicyMatches(object("memory_reliability_policy","memory-reliability/10"),binding())).isFalse();
        assertThat(AgentObligationContext.nativePolicyMatches(object("memory_reliability_policy","memory-reliability/9"),binding())).isTrue();
        assertThat(AgentObligationContext.nativePolicyMatches(object("memory_reliability_policy","memory-reliability/10"),object())).isTrue();
    }

}
