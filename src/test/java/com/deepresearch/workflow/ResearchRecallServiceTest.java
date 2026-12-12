package com.deepresearch.workflow;

import com.deepresearch.security.AuthPrincipal;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.util.List;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import static com.deepresearch.evidence.EvidenceJson.*;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.Mockito.*;

class ResearchRecallServiceTest {
    final ResearchProgressRepository repository=mock(ResearchProgressRepository.class);
    final ResearchRecallService recall=new ResearchRecallService(repository,mock(JdbcTemplate.class));
    final AuthPrincipal owner=new AuthPrincipal("tenant","owner",List.of("USER"));
    final AuthPrincipal outsider=new AuthPrincipal("tenant","outsider",List.of("USER"));
    ObjectNode row() {
        return object("schema_version","research-progress/1","context_kind","prior_progress","trusted_as_evidence",false,
            "project_id","old-project","source_run_id","old-run","source_session_id","old-session",
            "original_goal","长期记忆原文复用","completed_work",List.of(),"unresolved_questions",List.of(),
            "next_steps",List.of(),"source_evidence",List.of(),"source_claims",List.of());
    }
    @Test void automaticSelectionUsesDedicatedOwnedCandidateWindowWithEarlyExclusions() {
        JsonNode snapshot=row();
        when(repository.recallCandidates(owner,"explicit-project","target-session")).thenReturn(List.of(snapshot));
        when(repository.referencesAccessible("old-project",owner,snapshot)).thenReturn(true);
        when(repository.evidence("old-project","old-run",owner)).thenReturn(List.of());
        var selected=recall.select("长期记忆原文复用","target-session","explicit-project",owner);
        assertThat(selected.path("records")).hasSize(1);
        verify(repository).recallCandidates(owner,"explicit-project","target-session");
        verify(repository,never()).saved(null,owner,null);
        assertThat(selected.path("records").get(0).path("snapshot")).isEqualTo(snapshot);
        assertThat(selected.path("trusted_as_evidence").asBoolean()).isFalse();
    }
    @Test void deletionCorrectionOwnershipAndRevokedReferencesInvalidateTheWholeFrozenEnvelope() {
        JsonNode snapshot=row();
        when(repository.recallCandidates(owner,null,"target-session")).thenReturn(List.of(snapshot));
        when(repository.referencesAccessible("old-project",owner,snapshot)).thenReturn(true);
        when(repository.evidence("old-project","old-run",owner)).thenReturn(List.of());
        when(repository.saved("old-project",owner,"old-run")).thenReturn(List.of(snapshot));
        var frozen=recall.select("长期记忆原文复用","target-session",null,owner);
        assertThat(recall.accessible(frozen,owner)).isTrue();
        // Same content under another user cannot be silently accepted or reselected.
        when(repository.saved("old-project",outsider,"old-run")).thenReturn(List.of());
        assertThat(recall.accessible(frozen,outsider)).isFalse();
        ObjectNode changed=snapshot.deepCopy();changed.put("user_correction","原文已变化，重新核查");
        when(repository.saved("old-project",owner,"old-run")).thenReturn(List.of(changed));
        assertThat(recall.accessible(frozen,owner)).isFalse();
        when(repository.saved("old-project",owner,"old-run")).thenReturn(List.of());
        assertThat(recall.accessible(frozen,owner)).isFalse();
        when(repository.saved("old-project",owner,"old-run")).thenReturn(List.of(snapshot));
        when(repository.referencesAccessible("old-project",owner,snapshot)).thenReturn(false);
        assertThat(recall.accessible(frozen,owner)).isFalse();
        assertThat(frozen.path("records").get(0).path("snapshot")).isEqualTo(snapshot);
    }
    @Test void mutableCallerInputCannotChangeAnAlreadyFrozenProjection() {
        ObjectNode snapshot=row();
        when(repository.recallCandidates(owner,null,"target-session")).thenReturn(List.of(snapshot));
        when(repository.referencesAccessible("old-project",owner,snapshot)).thenReturn(true);
        when(repository.evidence("old-project","old-run",owner)).thenReturn(List.of());
        var frozen=recall.select("长期记忆原文复用","target-session",null,owner);
        String original=canonical(frozen);
        snapshot.put("user_correction","later mutation");
        assertThat(canonical(frozen)).isEqualTo(original);
        assertThat(ResearchRecallService.validEnvelope(frozen)).isTrue();
    }
}
