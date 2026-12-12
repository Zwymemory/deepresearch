package com.deepresearch.evidence.publicview;

import com.deepresearch.evidence.publicview.EvidenceViewDtos.Applicability;
import com.deepresearch.evidence.publicview.EvidenceViewDtos.Tagged;
import com.deepresearch.evidence.publicview.EvidenceViewQuery.Scope;
import java.util.List;
import org.junit.jupiter.api.Test;

import static com.deepresearch.evidence.EvidenceJson.object;
import static com.deepresearch.evidence.publicview.EvidenceViewService.comparisonKey;
import static org.assertj.core.api.Assertions.assertThat;

class ClaimComparisonKeyTest {
    private final Scope a = new Scope("t", "u", "p", "run-a");
    private final Tagged unknown = new Tagged("unknown", null);
    private final Tagged version = new Tagged("known", "2");
    private final Applicability scope = new Applicability(version, unknown, List.of("A", "B"));

    @Test void equivalentOffsetsAndDuplicateConditionsDoNotHideAMatchButDistinctInstantsStaySeparate() {
        var claim = object("kind", "factual", "applicability", object("subject", "queue"));
        var utc = new Applicability(version, new Tagged("known", "2026-01-01T00:00:00.123456780Z"), List.of("A", "B"));
        var offset = new Applicability(version, new Tagged("known", "2026-01-01T08:00:00.12345678+08:00"), List.of("B", "A", "A"));
        var later = new Applicability(version, new Tagged("known", "2026-01-01T00:00:00.123456781Z"), List.of("A", "B"));
        assertThat(comparisonKey(a, claim, utc)).isEqualTo(comparisonKey(a, claim, offset))
                .isNotEqualTo(comparisonKey(a, claim, later)).isNotEqualTo(comparisonKey(a, claim, scope));
    }

    @Test void equalityIgnoresRoundMetadataAndConditionOrderButKeepsScopeAndOwnership() {
        var claim = object("kind", "fact", "applicability", object("subject", "queue"), "claim_id", "first");
        String key = comparisonKey(a, claim, scope);
        var other = new Scope("t", "u", "p", "run-b");
        assertThat(comparisonKey(other, claim.deepCopy().put("claim_id", "new").put("decision_status", "contested"),
                new Applicability(version, unknown, List.of("B", "A")))).isEqualTo(key);
        for (var owner : List.of(new Scope("t", "u", "p2", "run-b"),
                new Scope("t", "u2", "p", "run-b"), new Scope("t2", "u", "p", "run-b"))) {
            assertThat(comparisonKey(owner, claim, scope)).isNotEqualTo(key);
        }
        assertThat(comparisonKey(a, claim.deepCopy().put("kind", "forecast"), scope)).isNotEqualTo(key);
        assertThat(comparisonKey(a, claim, new Applicability(unknown, unknown, scope.conditions()))).isNotEqualTo(key);
        assertThat(comparisonKey(a, claim, new Applicability(version, unknown, List.of("A")))).isNotEqualTo(key);
        assertThat(comparisonKey(a, claim, new Applicability(version,
                new Tagged("known", "2026-01-01T00:00:00Z"), scope.conditions()))).isNotEqualTo(key);
        claim.putObject("applicability").put("subject", "other");
        assertThat(comparisonKey(a, claim, scope)).isNotEqualTo(key);
        claim.remove("applicability");
        assertThat(comparisonKey(a, claim, scope)).isNull();
    }
}
