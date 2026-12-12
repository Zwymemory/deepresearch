package com.deepresearch.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import org.junit.jupiter.api.Test;
import java.nio.charset.StandardCharsets;
import java.util.*;
import static com.deepresearch.evidence.EvidenceJson.*;
import static org.assertj.core.api.Assertions.*;

class ResearchProgressContextAssemblerTest {
    static JsonNode snapshot(String run,String session,String text) {
        return object("schema_version","research-progress/1","context_kind","prior_progress",
            "trusted_as_evidence",false,"project_id","project","source_run_id",run,"source_session_id",session,
            "original_goal",text,"run_status","FAILED","completed_work",List.of(),
            "unresolved_questions",List.of(object("goal","核验争议","criteria",List.of("保留条件"),"gaps",List.of("来源缺失"))),
            "next_steps",List.of("继续检查"),"source_evidence",List.of(),"source_claims",List.of());
    }
    @Test void preservesWholeSnapshotAndLimitsCandidateWindowAndRecordCount() {
        var rows=new ArrayList<JsonNode>();
        for(int i=0;i<21;i++) rows.add(snapshot("r"+i,"old","原目标😀"));
        var projection=ResearchProgressContextAssembler.assemble("project","target",rows,row->true);
        var envelope=projection.priorProgress();
        assertThat(envelope.path("records")).hasSize(3);
        assertThat(envelope.path("records").get(0).path("snapshot")).isEqualTo(rows.get(0));
        assertThat(envelope.path("selection").path("candidate_count").asInt()).isEqualTo(20);
        assertThat(envelope.path("selection").path("eligible_count").asInt()).isEqualTo(20);
        assertThat(envelope.path("selection").path("omitted")).hasSize(17);
        assertThat(envelope.path("trusted_as_evidence").asBoolean()).isFalse();
        assertThat(projection.canonicalBytes()).isEqualTo(canonical(envelope).getBytes(StandardCharsets.UTF_8).length);
        assertThat(projection.projectionSha256()).isEqualTo(sha(canonical(envelope)));
        ((com.fasterxml.jackson.databind.node.ObjectNode)envelope).put("project_id","mutated");
        assertThat(projection.priorProgress().path("project_id").asText()).isEqualTo("project");
    }
    @Test void skipsUnavailableOwnSessionAndOversizedWithoutTruncatingLaterSnapshot() {
        var good=snapshot("good","old","待办");
        var projection=ResearchProgressContextAssembler.assemble("project","target",List.of(
            snapshot("same","target","same"),snapshot("unavailable","old","x"),
            snapshot("large","old","中".repeat(6000)),good),row->!row.path("source_run_id").asText().equals("unavailable"));
        assertThat(projection.priorProgress().path("records")).hasSize(1);
        assertThat(projection.priorProgress().path("records").get(0).path("snapshot")).isEqualTo(good);
        assertThat(projection.canonicalBytes()).isLessThanOrEqualTo(16384);
        assertThat(projection.priorProgress().path("selection").path("omitted").toString())
            .contains("same_target_session","provenance_unavailable","record_too_large");
    }
    @Test void rejectsEmptyInvalidOrOnlyOversizedAndDoesNotBackfillCandidate21() {
        assertThatThrownBy(()->ResearchProgressContextAssembler.assemble("project","target",List.of(),r->true))
            .isInstanceOf(org.springframework.web.server.ResponseStatusException.class);
        var rows=new ArrayList<JsonNode>();
        for(int i=0;i<20;i++) rows.add(snapshot("r"+i,"target","excluded"));
        rows.add(snapshot("outside-window","old","good"));
        assertThatThrownBy(()->ResearchProgressContextAssembler.assemble("project","target",rows,r->true))
            .isInstanceOf(org.springframework.web.server.ResponseStatusException.class);
        assertThatThrownBy(()->ResearchProgressContextAssembler.assemble("project","target",
            List.of(snapshot("large","old","x".repeat(20000))),r->true))
            .isInstanceOf(org.springframework.web.server.ResponseStatusException.class);
    }
    static JsonNode largeEngineeringSnapshot(String run,String session) {
        var source=(com.fasterxml.jackson.databind.node.ObjectNode)snapshot(run,session,"当前工程条件：保留更正、版本和争议");
        var criteria=new ArrayList<JsonNode>();
        for(int i=0;i<32;i++)criteria.add(object("criterionId","criterion-"+i+"x".repeat(110),
            "text","条件"+i+"：版本v2.1，仍是计划，必须保留", "status","uncovered", "gaps",List.of("尚缺当前核验"),
            "checkIds",List.of("check-"+i+"x".repeat(110)),"claimIds",List.of("claim-"+i+"x".repeat(110))));
        source.set("unresolved_questions",JSON.valueToTree(List.of(object("task_id","old-task","goal","保留32个独立条件", "criteria",criteria,"completion_verified",false))));
        source.put("user_correction","负责人改为沈宁，仍是计划。例子保留task_id字段");
        return source;
    }
    @Test void engineeringSelectionFitsLatestLargeArchiveWithoutDroppingAnyConditionOrChangingSource() {
        var latest=largeEngineeringSnapshot("latest","old");var before=latest.deepCopy();
        var older=snapshot("older","old","older result");
        assertThat(canonical(latest).getBytes(StandardCharsets.UTF_8).length).isGreaterThan(16384);
        var legacy=ResearchProgressContextAssembler.assemble("project","target",List.of(latest,older),r->true);
        assertThat(legacy.priorProgress().path("records").get(0).path("source_run_id").asText()).isEqualTo("older");
        var view=ResearchProgressContextAssembler.assembleEngineering("project","target",List.of(latest,older),r->true);
        assertThat(view.canonicalBytes()).isLessThanOrEqualTo(16384);
        assertThat(view.priorProgress().path("schema_version").asText()).isEqualTo("research-progress-context/2");
        assertThat(view.priorProgress().path("selection").has("omission_policy")).isFalse();
        var selected=view.priorProgress().path("records").get(0);
        assertThat(selected.path("source_run_id").asText()).isEqualTo("latest");
        assertThat(selected.path("source_snapshot_sha256").asText()).isEqualTo(sha(canonical(latest)));
        assertThat(selected.path("snapshot_sha256").asText()).isEqualTo(sha(canonical(selected.path("snapshot"))));
        assertThat(selected.path("snapshot").path("unresolved_questions").get(0).path("criteria")).hasSize(32);
        assertThat(selected.path("snapshot").path("user_correction")).isEqualTo(latest.path("user_correction"));
        assertThat(selected.path("snapshot").path("source_evidence")).isEqualTo(latest.path("source_evidence"));
        for(var criterion:selected.path("snapshot").path("unresolved_questions").get(0).path("criteria")) {
            assertThat(criterion.path("text").asText()).contains("v2.1","仍是计划");
            assertThat(criterion.path("status").asText()).isEqualTo("uncovered");
        }
        assertThat(latest).isEqualTo(before);
    }
    @Test void engineeringRescuesNewestAuthorizedFullRecordWithoutGrowingTheWindow() {
        var rows=new ArrayList<JsonNode>();
        rows.add(snapshot("invalid-"+"x".repeat(20000),"old","invalid source identity"));
        rows.add(snapshot("stale","old","stale provenance"));
        rows.add(snapshot("same-session","target","own session"));
        for(int i=3;i<20;i++) rows.add(snapshot("recent-"+i+"x".repeat(50),"old","中".repeat(4800)));
        rows.add(snapshot("outside-window","old","must never be considered"));
        var before=rows.stream().map(JsonNode::deepCopy).toList();
        var checked=new ArrayList<String>();
        var projection=ResearchProgressContextAssembler.assembleEngineering("project","target",rows,row->{
            String source=row.path("source_run_id").asText();
            checked.add(source);
            return !source.equals("stale");
        });
        var envelope=projection.priorProgress();
        var selection=envelope.path("selection");
        assertThat(envelope.path("records")).hasSize(1);
        assertThat(envelope.path("records").get(0)).isEqualTo(EngineeringProgressView.record(rows.get(3)));
        assertThat(envelope.path("trusted_as_evidence").asBoolean()).isFalse();
        assertThat(selection.path("candidate_count").asInt()).isEqualTo(20);
        assertThat(selection.path("eligible_count").asInt()).isEqualTo(17);
        assertThat(selection.path("omission_policy").asText()).isEqualTo("engineering-progress-omissions/1");
        assertThat(selection.path("omitted_count").asInt()).isEqualTo(19);
        assertThat(selection.path("omitted_reason_counts")).isEqualTo(object(
                "invalid_record",1,"provenance_unavailable",1,"same_target_session",1,"record_too_large",16));
        assertThat(selection.path("omitted_details_truncated").asBoolean()).isTrue();
        assertThat(selection.path("omitted")).hasSize(3);
        assertThat(selection.path("omitted").get(0).path("source_run_id").asText()).isEqualTo("stale");
        assertThat(selection.path("omitted").get(1).path("source_run_id").asText()).isEqualTo("same-session");
        assertThat(selection.path("omitted").get(2).path("source_run_id")).isEqualTo(rows.get(4).path("source_run_id"));
        var full=JSON.createArrayNode();
        for(int i=0;i<20;i++) if(i!=3) full.add(object("source_run_id",rows.get(i).path("source_run_id"),
                "reason",switch(i) { case 0 -> "invalid_record"; case 1 -> "provenance_unavailable";
                    case 2 -> "same_target_session"; default -> "record_too_large"; }));
        assertThat(selection.path("omitted_full_sha256").asText()).isEqualTo(sha(canonical(full)));
        assertThat(projection.canonicalBytes()).isLessThanOrEqualTo(16384);
        assertThat(projection.projectionSha256()).isEqualTo(sha(canonical(envelope)));
        assertThat(checked).hasSize(18).doesNotHaveDuplicates().doesNotContain("outside-window");
        assertThat(rows).isEqualTo(before);
    }
    @Test void compactOmissionsNeverMakesOversizedOrRevokedOriginalSelectable() {
        var huge=snapshot("huge","old","🧪".repeat(5000));
        var revoked=snapshot("revoked","old","would fit if authorized");
        assertThatThrownBy(()->ResearchProgressContextAssembler.assembleEngineering("project","target",
            List.of(huge,revoked),row->!row.path("source_run_id").asText().equals("revoked")))
            .isInstanceOf(ResearchMemoryException.class).hasMessageContaining("RESEARCH_MEMORY_UNAVAILABLE");
    }
    @Test void exactUtf8BudgetAccepts16384AndRejects16385WithoutPartialJson() {
        var base=ResearchProgressContextAssembler.assemble("project","target",List.of(snapshot("r","old","")),r->true);
        int padding=(int)(16384-base.canonicalBytes());
        var exact=ResearchProgressContextAssembler.assemble("project","target",List.of(snapshot("r","old","x".repeat(padding))),r->true);
        assertThat(exact.canonicalBytes()).isEqualTo(16384);
        var below=ResearchProgressContextAssembler.assemble("project","target",List.of(snapshot("r","old","x".repeat(padding-1))),r->true);
        assertThat(below.canonicalBytes()).isEqualTo(16383);
        assertThatThrownBy(()->ResearchProgressContextAssembler.assemble("project","target",
            List.of(snapshot("r","old","x".repeat(padding+1))),r->true))
            .isInstanceOf(org.springframework.web.server.ResponseStatusException.class);
    }
}
