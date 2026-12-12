package com.deepresearch.workflow;

import org.junit.jupiter.api.Test;
import java.util.*;
import static com.deepresearch.evidence.EvidenceJson.*;
import static org.assertj.core.api.Assertions.*;

class LearningNotesBudgetTest {
    @Test void correctionAndOriginalRefsSurviveDerivedExcerptBudgetReduction() {
        String correction="请保留原题及注册条件。".repeat(180);
        var entries=JSON.createArrayNode();var refs=JSON.createArrayNode();
        for(int i=0;i<5;i++) {
            String run="run-"+i;
            entries.add(object("run_id",run,"question","构造器注入的原题", "discussed",List.of(object("text","原文中的限定条件。".repeat(80),"start",0,"end",800)),
                    "open_questions",List.of(),"user_correction","","has_exercise",true,"has_code",false));
            refs.add(object("run_id",run,"source_sha256","a".repeat(64),"topic_id","topic","topic_revision",1));
        }
        var notes=object("schema_version","learning-note-context/1","topic_id","topic","title","构造器注入",
                "correction",correction,"mastery","unknown","summary_method",LearningNoteDigest.METHOD,
                "total_entries",130,"entries",entries,"source_refs",refs);
        assertThat(LearningNotesService.bytes(notes)).isGreaterThan(8192);
        LearningNotesService.fitNotes(notes,List.of(Map.of("run_id","run-0"),Map.of("run_id","run-1")));
        assertThat(LearningNotesService.bytes(notes)).isLessThanOrEqualTo(8192);
        assertThat(notes.path("correction").asText()).isEqualTo(correction);
        assertThat(notes.path("entries")).hasSize(1);
        assertThat(notes.path("source_refs")).hasSize(2);
        assertThat(notes.path("source_refs").toString()).contains("run-0","run-1").doesNotContain("run-2");
        assertThat(notes.path("entries").get(0).path("discussed")).isEmpty();
    }
}
