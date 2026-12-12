package com.deepresearch.evidence;

import org.junit.jupiter.api.Test;
import static org.assertj.core.api.Assertions.*;
import static com.deepresearch.evidence.EvidenceJson.*;

class EvidenceMaterialTest {
    @Test void sharedPythonJavaCasesUseTheExactSameContentAndVersionKeys() throws Exception {
        var rows=JSON.readTree(getClass().getResourceAsStream("/evidence-material-v1.json"));
        assertThat(rows).hasSize(9);
        for(var row:rows) assertThat(EvidenceMaterial.key(row.path("evidence")))
            .as(row.path("name").asText()).isEqualTo(row.path("expected_key").asText());
        assertThat(rows.get(3).path("expected_key")).isEqualTo(rows.get(4).path("expected_key"));
        assertThat(rows.get(6).path("expected_key")).isEqualTo(rows.get(7).path("expected_key"));
    }
}
