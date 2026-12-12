package com.deepresearch.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import org.junit.jupiter.api.Test;
import java.util.*;
import java.util.concurrent.atomic.AtomicInteger;
import static com.deepresearch.evidence.EvidenceJson.*;
import static org.assertj.core.api.Assertions.*;

class ResearchRecallAssemblerTest {
    JsonNode row(String run,String goal) {
        return object("schema_version","research-progress/1","context_kind","prior_progress","trusted_as_evidence",false,
            "project_id","project","source_run_id",run,"source_session_id","old-"+run,"original_goal",goal,
            "completed_work",List.of(),"unresolved_questions",List.of(object("goal","仍须核查","criteria",List.of("同硬件"))),
            "next_steps",List.of("复核原文"),"source_evidence",List.of(),"source_claims",List.of());
    }
    @Test void relevantUnrelatedVersionAndDisputeStayUntrusted() {
        var old=(com.fasterxml.jackson.databind.node.ObjectNode)row("old","Kafka 检索延迟 v1.0");
        old.set("source_claims",JSON.valueToTree(List.of(object("decision_status","contested"))));
        var selected=ResearchRecallAssembler.assemble("Kafka 检索延迟 v2.0","new",List.of(old),r->List.of());
        assertThat(selected.path("records").size()).isEqualTo(1);
        assertThat(selected.path("records").get(0).path("applicability").toString()).contains("VERSION_DIFFERENCE","DISPUTED_OR_UNVERIFIED","unknown");
        assertThat(selected.path("trusted_as_evidence").asBoolean()).isFalse();
        assertThat(ResearchRecallAssembler.assemble("香蕉种植土壤与浇水条件","new",List.of(old),r->List.of()).path("records")).isEmpty();
        assertThat(ResearchRecallAssembler.assemble("如何研究版本条件以及相关问题","new",List.of(old),r->List.of()).path("records")).isEmpty();
    }
    @Test void inaccessibleWholeRecordsAndDuplicateNativeSourcesAreOmitted() {
        var source=object("source_key","same-original","independent_evidence",false);
        var selected=ResearchRecallAssembler.assemble("Kafka 检索延迟","new",List.of(row("a","Kafka 检索延迟"),row("b","Kafka 检索延迟")),r->List.of(source));
        assertThat(selected.path("records").size()).isEqualTo(1);assertThat(selected.path("selection").path("duplicates").asInt()).isEqualTo(1);
        assertThat(ResearchRecallAssembler.assemble("Kafka","new",List.of(row("a","Kafka")),r->null).path("records")).isEmpty();
        assertThat(ResearchRecallAssembler.assemble("Kafka","old-a",List.of(row("a","Kafka")),r->List.of()).path("records")).isEmpty();
    }
    @Test void boundedWholeSnapshotsAndSemanticFieldsOnlyRanking() {
        var huge=(com.fasterxml.jackson.databind.node.ObjectNode)row("huge","Kafka 检索延迟");huge.put("user_correction","x".repeat(9000));
        var noise=(com.fasterxml.jackson.databind.node.ObjectNode)row("noise","香蕉种植");noise.put("source_run_id","Kafka-retrieval-latency");
        var out=ResearchRecallAssembler.assemble("Kafka 检索延迟","new",List.of(huge,noise,row("ok","Kafka 检索延迟")),r->List.of());
        assertThat(out.path("records").size()).isEqualTo(1);assertThat(ResearchRecallAssembler.bytes(out)).isLessThanOrEqualTo(8192);
        assertThat(out.path("selection").path("omitted").asInt()).isEqualTo(1);
    }
    @Test void chineseCompletedPendingCorrectionsAndNextStepsCanRecallAnOlderQuestion() {
        var completed=(com.fasterxml.jackson.databind.node.ObjectNode)row("completed","另一个主题");
        completed.set("completed_work",JSON.valueToTree(List.of(object("goal","长期记忆压缩策略","completion_verified",true))));
        var pending=(com.fasterxml.jackson.databind.node.ObjectNode)row("pending","另一个主题");
        pending.set("unresolved_questions",JSON.valueToTree(List.of(object("goal","等待测量", "criteria",
            List.of(object("text","长期记忆压缩策略的原文保留","criterion_id","irrelevant-id","status","uncovered"))))));
        var correction=(com.fasterxml.jackson.databind.node.ObjectNode)row("correction","另一个主题");
        correction.put("user_correction","长期记忆压缩策略仅适用已保存原文的场景，下一次保留原文摘录。");
        var next=(com.fasterxml.jackson.databind.node.ObjectNode)row("next","另一个主题");
        next.set("next_steps",JSON.valueToTree(List.of("长期记忆压缩策略")));
        for(var item:List.of(completed,pending,correction,next)) {
            var out=ResearchRecallAssembler.assemble("如何继续研究长期记忆压缩策略？","new",List.of(item),r->List.of());
            assertThat(out.path("records")).hasSize(1);
            assertThat(out.path("records").get(0).path("snapshot")).isEqualTo(item);
            assertThat(out.path("records").get(0).path("reason").path("matched_fields")).isNotEmpty();
        }
        assertThat(ResearchRecallAssembler.tokens("如何研究版本条件以及相关问题")).isEmpty();
        assertThat(ResearchRecallAssembler.assemble("幂等","new",List.of(row("focused","幂等")),r->List.of()).path("records")).hasSize(1);
    }
    @Test void laterRelevantRecordSurvivesTwentyNewerUnrelatedRecordsAndNoFallbackIsInvented() {
        var rows=new ArrayList<JsonNode>();
        for(int i=0;i<30;i++) rows.add(row("recent-"+i,"香蕉种植土壤"));
        rows.add(row("older","长期记忆原文复用"));
        var count=new AtomicInteger();
        var selected=ResearchRecallAssembler.assemble("长期记忆原文复用","new",rows,r->{count.incrementAndGet();return List.of();});
        assertThat(selected.path("records")).hasSize(1);
        assertThat(selected.path("records").get(0).path("source_run_id").asText()).isEqualTo("older");
        assertThat(selected.path("selection").path("candidate_count").asInt()).isEqualTo(31);
        assertThat(selected.path("selection").path("unrelated").asInt()).isEqualTo(30);
        assertThat(count).hasValue(1);
        count.set(0);
        assertThat(ResearchRecallAssembler.assemble("火箭燃料与发动机","new",rows,r->{count.incrementAndGet();return List.of();}).path("records")).isEmpty();
        assertThat(count).hasValue(0);
    }
    @Test void nestedIdsAndStatusesNeverCreateRelevanceAndRepeatedTermsNeverBoostRank() {
        var noise=(com.fasterxml.jackson.databind.node.ObjectNode)row("noise","香蕉种植");
        noise.put("run_status","springboot-memory");
        noise.set("completed_work",JSON.valueToTree(List.of(object("goal","浇水", "task_id","springboot-memory",
            "criteria",List.of(object("criterion_id","springboot-memory", "claimIds",List.of("springboot-memory"),"text","土壤"))))));
        assertThat(ResearchRecallAssembler.assemble("springboot memory","new",List.of(noise),r->List.of()).path("records")).isEmpty();
        var repeated=(com.fasterxml.jackson.databind.node.ObjectNode)row("repeat","Kafka Kafka Kafka 检索延迟");
        var single=row("single","Kafka 检索延迟");
        var result=ResearchRecallAssembler.assemble("Kafka 检索延迟","new",List.of(single,repeated),r->List.of(object("source_key",r.path("source_run_id").asText())));
        assertThat(result.path("records").get(0).path("reason").path("score"))
            .isEqualTo(result.path("records").get(1).path("reason").path("score"));
        assertThat(result.path("records").get(0).path("source_run_id").asText()).isEqualTo("single");
    }
    @Test void sameNativeSourceNeverErasesDifferentVersionsConditionsCorrectionsOrDisputes() {
        var source=object("source_key","same-original","independent_evidence",false);
        for(String difference:List.of("version","condition","correction","dispute","completion")) {
            var a=(com.fasterxml.jackson.databind.node.ObjectNode)row("a","Kafka 检索延迟 v1.0");
            var b=(com.fasterxml.jackson.databind.node.ObjectNode)row("b","Kafka 检索延迟 v1.0");
            switch(difference) {
                case "version" -> b.put("current_question","Kafka 检索延迟 v2.0");
                case "condition" -> {
                    a.set("unresolved_questions",JSON.valueToTree(List.of(object("goal","Kafka 检索延迟", "criteria",List.of("缓存开启且超时 100 ms")))));
                    b.set("unresolved_questions",JSON.valueToTree(List.of(object("goal","Kafka 检索延迟", "criteria",List.of("缓存关闭且超时 200 ms")))));
                }
                case "correction" -> b.put("user_correction","旧测量不适用生产环境，需重新测量");
                case "dispute" -> b.set("source_claims",JSON.valueToTree(List.of(object("decision_status","contested","freshness","fresh"))));
                case "completion" -> {
                    a.set("completed_work",JSON.valueToTree(List.of(object("goal","测量延迟","completion_verified",false))));
                    b.set("completed_work",JSON.valueToTree(List.of(object("goal","测量延迟","completion_verified",true))));
                }
            }
            var result=ResearchRecallAssembler.assemble("Kafka 检索延迟 v3.0","new",List.of(a,b),r->List.of(source));
            assertThat(result.path("records")).withFailMessage(difference+": "+result).hasSize(2);
            assertThat(result.path("selection").path("duplicates").asInt()).isZero();
        }
    }
    @Test void duplicateSnapshotsWithoutSourcesDoNotDominateAndDifferentSourcesAreFavored() {
        var duplicate=ResearchRecallAssembler.assemble("Kafka 检索延迟","new",List.of(row("a","Kafka 检索延迟"),row("b","Kafka 检索延迟")),r->List.of());
        assertThat(duplicate.path("records")).hasSize(1);
        assertThat(duplicate.path("selection").path("duplicates").asInt()).isEqualTo(1);
        var rows=new ArrayList<JsonNode>();
        for(int i=0;i<4;i++) {
            var item=(com.fasterxml.jackson.databind.node.ObjectNode)row("same-"+i,"Kafka 检索延迟");
            item.put("user_correction","第 "+i+" 次测量"); rows.add(item);
        }
        rows.add(row("independent","Kafka 检索延迟"));
        var result=ResearchRecallAssembler.assemble("Kafka 检索延迟","new",rows,r->List.of(object("source_key",
            r.path("source_run_id").asText().equals("independent")?"other-original":"same-original")));
        assertThat(result.path("records")).hasSize(3);
        assertThat(result.path("records")).anyMatch(r->r.path("source_run_id").asText().equals("independent"));
    }
    @Test void wideRetrievalAndProvenanceChecksRemainBoundedAndUtf8SnapshotsStayWhole() {
        var rows=new ArrayList<JsonNode>();
        for(int i=0;i<250;i++) rows.add(row("run-"+i,"Kafka 检索延迟"));
        var checks=new AtomicInteger();
        var result=ResearchRecallAssembler.assemble("Kafka 检索延迟","new",rows,r->{checks.incrementAndGet();return null;});
        assertThat(checks).hasValue(40);
        assertThat(result.path("records")).isEmpty();
        assertThat(result.path("selection").path("candidate_limit").asInt()).isEqualTo(200);
        assertThat(result.path("selection").path("candidate_count").asInt()).isEqualTo(200);
        assertThat(result.path("selection").path("omitted").asInt()).isEqualTo(160);
        var huge=(com.fasterxml.jackson.databind.node.ObjectNode)row("huge-chinese","Kafka 检索延迟");
        huge.put("user_correction","原始摘录不可篡改".repeat(1000));
        var small=row("small-chinese","Kafka 检索延迟");
        var bounded=ResearchRecallAssembler.assemble("Kafka 检索延迟","new",List.of(huge,small),r->List.of());
        assertThat(ResearchRecallAssembler.bytes(bounded)).isLessThanOrEqualTo(8192);
        assertThat(bounded.path("records")).hasSize(1);
        assertThat(bounded.path("records").get(0).path("snapshot")).isEqualTo(small);
        assertThat(bounded.path("records").get(0).path("snapshot_sha256").asText()).isEqualTo(sha(canonical(small)));
    }
    @Test void repeatedSourceFreeRunsDoNotExhaustAccessWorkBeforeAnOlderDistinctLead() {
        var rows=new ArrayList<JsonNode>();
        for(int i=0;i<60;i++) rows.add(row("repeated-"+i,"Kafka 检索延迟"));
        rows.add(row("older-distinct","Kafka 检索延迟的冷启动测量"));
        var checks=new AtomicInteger();
        var out=ResearchRecallAssembler.assemble("Kafka 检索延迟","new",rows,r->{checks.incrementAndGet();return List.of();});
        assertThat(checks).hasValue(2);
        assertThat(out.path("selection").path("duplicates").asInt()).isEqualTo(59);
        assertThat(out.path("records")).hasSize(2).anyMatch(r->r.path("source_run_id").asText().equals("older-distinct"));
    }
    @Test void outputAndProvenanceInstructionsNeverPromoteAnUnrelatedCriterion() {
        var unrelated=(com.fasterxml.jackson.databind.node.ObjectNode)row("banana","个人技术调研");
        unrelated.set("unresolved_questions",JSON.valueToTree(List.of(object("goal","香蕉种植土壤",
            "criteria",List.of("保留原文、版本与环境","Cite original sources with versions and environments")))));
        var target=(com.fasterxml.jackson.databind.node.ObjectNode)row("memory","个人技术调研");
        target.set("unresolved_questions",JSON.valueToTree(List.of(object("goal","长期记忆压缩策略",
            "criteria",List.of("保留原文、版本与环境")))));
        for(String question:List.of("长期记忆压缩策略如何保留原文？", "长期记忆压缩策略，保留原文、版本与环境。",
            "长期记忆压缩策略，请列出来源并附上原文引用。")) {
            var out=ResearchRecallAssembler.assemble(question,"new",List.of(unrelated,target),r->List.of());
            assertThat(out.path("records")).withFailMessage(question+": "+out).hasSize(1);
            assertThat(out.path("records").get(0).path("source_run_id").asText()).isEqualTo("memory");
            assertThat(out.path("records").get(0).path("reason").path("matched_terms").toString()).doesNotContain("保留","留原");
        }
        assertThat(ResearchRecallAssembler.assemble("Kafka retrieval latency; cite original sources with versions and environments",
            "new",List.of(unrelated),r->List.of()).path("records")).isEmpty();
        assertThat(ResearchRecallAssembler.assemble("请保留原文、版本与环境","new",List.of(unrelated),r->List.of()).path("records")).isEmpty();
    }
    @Test void substantiveCriteriaRemainSearchableAfterOutputInstructionsAreMasked() {
        var target=(com.fasterxml.jackson.databind.node.ObjectNode)row("criteria-only","另一个主题");
        target.set("unresolved_questions",JSON.valueToTree(List.of(object("goal","等待测量", "criteria",
            List.of(object("text","长期记忆压缩策略的原文保留机制"))))));
        var out=ResearchRecallAssembler.assemble("长期记忆压缩策略，请保留原文、版本与环境","new",List.of(target),r->List.of());
        assertThat(out.path("records")).hasSize(1);
        assertThat(out.path("records").get(0).path("reason").path("matched_fields").toString()).contains("unresolved_questions");
        assertThat(ResearchRecallAssembler.assemble("原文保留机制","new",List.of(target),r->List.of()).path("records")).hasSize(1);
    }
    @Test void reorderedEquivalentWorkDeduplicatesWithoutReorderingFrozenOriginals() {
        var version=object("goal","Kafka 检索延迟 v1.0", "status","done", "completion_verified",true,
            "criteria",List.of(object("text","缓存开启时延迟 100 ms", "status","resolved")));
        var rate=object("goal","Kafka 冷启动测量", "status","blocked", "completion_verified",false,
            "criteria",List.of(object("text","缓存关闭时延迟 200 ms", "status","uncovered")));
        var a=(com.fasterxml.jackson.databind.node.ObjectNode)row("newer","Kafka 检索延迟");
        a.set("completed_work",JSON.valueToTree(List.of(version,rate)));
        var b=(com.fasterxml.jackson.databind.node.ObjectNode)row("older","Kafka 检索延迟");
        b.set("completed_work",JSON.valueToTree(List.of(rate,version)));
        var out=ResearchRecallAssembler.assemble("Kafka 检索延迟","new",List.of(a,b),r->List.of(object("source_key","original")));
        assertThat(out.path("records")).hasSize(1);
        assertThat(out.path("selection").path("duplicates").asInt()).isEqualTo(1);
        assertThat(out.path("records").get(0).path("snapshot")).isEqualTo(a);
        assertThat(out.path("records").get(0).path("snapshot_sha256").asText()).isEqualTo(sha(canonical(a)));
        assertThat(b.path("completed_work").get(0)).isEqualTo(rate);
    }
    @Test void reorderedWorkKeepsEachGoalsConditionsAndStatusesAssociated() {
        var a=(com.fasterxml.jackson.databind.node.ObjectNode)row("a","Kafka 检索延迟");
        var b=(com.fasterxml.jackson.databind.node.ObjectNode)row("b","Kafka 检索延迟");
        a.set("completed_work",JSON.valueToTree(List.of(
            object("goal","Kafka 暖启动", "completion_verified",true,"criteria",List.of("缓存开启 100 ms")),
            object("goal","Kafka 冷启动", "completion_verified",false,"criteria",List.of("缓存关闭 200 ms")))));
        b.set("completed_work",JSON.valueToTree(List.of(
            object("goal","Kafka 冷启动", "completion_verified",true,"criteria",List.of("缓存开启 100 ms")),
            object("goal","Kafka 暖启动", "completion_verified",false,"criteria",List.of("缓存关闭 200 ms")))));
        var out=ResearchRecallAssembler.assemble("Kafka 检索延迟","new",List.of(a,b),r->List.of(object("source_key","original")));
        assertThat(out.path("records")).hasSize(2);
        assertThat(out.path("selection").path("duplicates").asInt()).isZero();
    }
}
