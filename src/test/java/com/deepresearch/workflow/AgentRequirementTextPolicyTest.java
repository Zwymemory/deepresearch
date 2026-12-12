package com.deepresearch.workflow;

import com.deepresearch.evidence.EvidenceDtos;
import com.deepresearch.evidence.EvidenceException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import static com.deepresearch.evidence.EvidenceJson.*;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

/** Independent native consumption guards; no database, provider or factual fixture promotion. */
class AgentRequirementTextPolicyTest {
    private static final String RUN="run-literal-policy", QUESTION="解释两种机制😀的用途差异。";

    private static ObjectNode policy() {
        return object("memory_reliability_policy","memory-reliability/9",
            "instruction_policy","agent-obligation-instruction/4",
            "requirement_text_policy","question-span-literal/1");
    }
    private static ObjectNode raw() {
        var unit=AgentQuestionSegments.mapping(QUESTION).path("segments").get(0);
        return object("planner_contract",AgentObligationContext.PLANNER,"claims_contract",AgentObligationContext.CLAIMS,
            "obligations",List.of(object("text","Expanded optional failure analysis","kind","factual",
                "segment_ids",List.of(unit.path("segment_id")),"applicability",object(
                    "subject","Two mechanisms","version",unknown("Not established"),
                    "valid_at",unknown("Not established"),"conditions",List.of()))),"constraints",List.of());
    }
    private static ObjectNode receipt(JsonNode raw,JsonNode bound) {
        var adapted=AgentObligationContext.adapt(QUESTION,raw);
        var projected=AgentObligationContext.literalDrafts(QUESTION,adapted,raw,bound);
        var value=object("planner_contract",AgentObligationContext.PLANNER,"requirements",projected);
        var mapping=AgentQuestionSegments.mapping(QUESTION);
        var binding=object("planner_contract",AgentObligationContext.PLANNER,"claims_contract",AgentObligationContext.CLAIMS,
            "continuation_contract","agent-frozen-requirements/2","planning_phase","initial",
            "planner_settlement_contract","agent-planner-settlement/1","question_mapping_version",AgentQuestionSegments.MAPPING,
            "question_sha256",mapping.path("question_sha256"),"question_mapping_sha256",mapping.path("mapping_sha256"),
            "planner_declaration",canonical(raw),"wire_response_sha256",sha(canonical(raw)),
            "response_sha256",sha(canonical(value)));
        bound.fields().forEachRemaining(e->binding.set(e.getKey(),e.getValue()));
        return object("value",value,"request_binding",binding);
    }
    private static ObjectNode manifest(JsonNode drafts) {
        var requirements=new ArrayList<JsonNode>();
        for(var source:drafts) {
            ObjectNode draft=source.deepCopy();
            draft.set("applicability",AgentCompletionService.normalize(object("text",draft.path("text"),
                "kind",draft.path("kind"),"applicability",draft.path("applicability"))).path("applicability"));
            String id="requirement-"+sha(canonical(object("contract_version","agent-original-requirements/1",
                "run_id",RUN,"question_sha256",sha(QUESTION),"declaration",draft))).substring(0,48);
            draft.put("requirement_id",id);requirements.add(draft);
        }
        requirements.sort(Comparator.comparing(row->row.path("requirement_id").asText()));
        var result=object("contract_version","agent-original-requirements/1","run_id",RUN,
            "question_sha256",sha(QUESTION),"question_length",QUESTION.codePointCount(0,QUESTION.length()),
            "requirements",requirements);
        result.put("manifest_sha256",sha(canonical(result)));
        return result;
    }
    private static Map<String,Object> nativeRow(ObjectNode receipt,ObjectNode manifest,String nativePolicy) {
        Map<String,Object> row=new HashMap<>();
        row.put("manifest",canonical(manifest));row.put("question",QUESTION);
        row.put("context_snapshot",canonical(object("memory_reliability_policy",nativePolicy)));
        row.put("receipt",canonical(receipt));row.put("declaration",canonical(receipt));
        row.put("status","SETTLED");row.put("kind","MODEL");row.put("purpose","DECISION");
        return row;
    }
    @Test void nativeContextRejectsGraftedNineMarkerBeforeAnyCriterionAssociationQuery() {
        var receipt=receipt(raw(),policy());var declarations=AgentObligationContext.declarations(QUESTION,receipt);
        var manifest=manifest(declarations);
        assertThat(AgentRequirementCompletionService.validManifest(manifest,RUN,QUESTION,declarations)).isTrue();
        JdbcTemplate db=mock(JdbcTemplate.class);
        when(db.queryForList(anyString(),eq(RUN))).thenReturn(List.of(nativeRow(receipt,manifest,"memory-reliability/8")));
        var reference=new EvidenceDtos.ClaimReference(manifest.path("requirements").get(0).path("requirement_id").asText(),"criterion");
        assertThatThrownBy(()->new AgentObligationContext(db).context(RUN,"task",manifest.path("manifest_sha256").asText(),List.of(reference)))
            .isInstanceOfSatisfying(EvidenceException.class,error->assertThat(error.code()).isEqualTo("ORIGINAL_CONTEXT_INVALID"));
        verify(db,times(1)).queryForList(anyString(),eq(RUN));
        verifyNoMoreInteractions(db);
    }
    @Test void nativeCoverageRejectsGraftedMarkerEvenWithValidProjectedManifestAndHashes() {
        var receipt=receipt(raw(),policy());var declarations=AgentObligationContext.declarations(QUESTION,receipt);
        var manifest=manifest(declarations);
        assertThat(AgentRequirementCompletionService.validManifest(manifest,RUN,QUESTION,declarations)).isTrue();
        JdbcTemplate db=mock(JdbcTemplate.class);
        when(db.queryForList(anyString(),eq(RUN))).thenReturn(List.of(nativeRow(receipt,manifest,"memory-reliability/8")));
        var goals=new AgentRequirementCompletionService(db).goals(RUN,List.of());
        assertThat(goals).hasSize(1);
        assertThat(goals.get(0).taskId()).isEqualTo("original-requirements");
        assertThat(goals.get(0).completionVerified()).isFalse();
        verify(db,times(1)).queryForList(anyString(),eq(RUN));
        verifyNoMoreInteractions(db);
    }
    @Test void wrongMarkerAndMissingRawRoleReferencesCannotUseProjectedReceipt() {
        var raw=raw();var valid=receipt(raw,policy());
        for(String field:List.of("requirement_text_policy","memory_reliability_policy","instruction_policy")) {
            ObjectNode changed=valid.deepCopy();((ObjectNode)changed.path("request_binding")).put(field,"untrusted/99");
            assertThat(AgentObligationContext.declarations(QUESTION,changed).isNull()).as(field).isTrue();
        }
        var adapted=AgentObligationContext.adapt(QUESTION,raw);
        ((ObjectNode)raw.path("obligations").get(0)).remove("segment_ids");
        assertThatThrownBy(()->AgentObligationContext.literalDrafts(QUESTION,adapted,raw,policy())).isInstanceOf(EvidenceException.class);
    }
    @Test void rawDeclarationAndControlledValueHaveSeparateHashResponsibilities() {
        var raw=raw();String untouched=canonical(raw);var receipt=receipt(raw,policy());var binding=receipt.path("request_binding");
        assertThat(canonical(raw)).isEqualTo(untouched);
        assertThat(binding.path("planner_declaration").asText()).isEqualTo(untouched).contains("Expanded optional failure analysis");
        assertThat(binding.path("wire_response_sha256").asText()).isEqualTo(sha(untouched));
        assertThat(binding.path("response_sha256").asText()).isEqualTo(sha(canonical(receipt.path("value"))))
            .isNotEqualTo(binding.path("wire_response_sha256").asText());
        assertThat(receipt.path("value").path("requirements").get(0).path("text").asText()).isEqualTo(QUESTION);
        ObjectNode changed=receipt.deepCopy();((ObjectNode)changed.path("request_binding")).put("wire_response_sha256",binding.path("response_sha256").asText());
        assertThat(AgentObligationContext.declarations(QUESTION,changed).isNull()).isTrue();
    }
    @Test void allUnmarkedOldPoliciesRetainExactDeclarationAndRemainReadableUnderNewDefault() {
        var raw=raw();var adapted=AgentObligationContext.adapt(QUESTION,raw);
        for(int version=1;version<=8;version++) {
            var oldBinding=object("memory_reliability_policy","memory-reliability/"+version,
                "instruction_policy","agent-obligation-instruction/4");
            var receipt=receipt(raw,oldBinding);
            assertThat(AgentObligationContext.literalDrafts(QUESTION,adapted,raw,oldBinding)).isEqualTo(adapted);
            assertThat(AgentObligationContext.declarations(QUESTION,receipt)).isEqualTo(adapted);
            assertThat(AgentObligationContext.nativePolicyMatches(object("memory_reliability_policy","memory-reliability/9"),oldBinding)).isTrue();
            assertThat(canonical(raw)).isEqualTo(receipt.path("request_binding").path("planner_declaration").asText());
        }
    }
}
