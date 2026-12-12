package com.deepresearch.evidence;

import org.junit.jupiter.api.Test;
import static org.assertj.core.api.Assertions.assertThat;

class EvidenceVersionMetadataTest {
    @Test void aFragmentWithoutTheHeaderCannotEstablishWholeDocumentAbsence() {
        String document = "Document version: 2.0\nValid at: 2026-10-15T00:00:00Z\n\nF3: Write fencing.";
        String fragment = document.substring(document.indexOf("F3:"));
        assertThat(EvidenceService.declaredVersion(document).path("value").asText()).isEqualTo("2.0");
        assertThat(EvidenceService.declaredTime(document).path("status").asText()).isEqualTo("known");
        var version = EvidenceService.declaredVersion(fragment);
        var time = EvidenceService.declaredTime(fragment);
        assertThat(version.path("status").asText()).isEqualTo("unknown");
        assertThat(version.path("reason").asText()).contains("本次原文快照", "不证明整份文档");
        assertThat(time.path("status").asText()).isEqualTo("unknown");
        assertThat(time.path("reason").asText()).contains("本次原文快照", "不证明整份文档");
    }
}
