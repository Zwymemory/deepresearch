package com.deepresearch.workflow;

import com.deepresearch.evidence.EvidenceAuthority;
import com.deepresearch.evidence.EvidenceException;
import com.deepresearch.security.AuthPrincipal;
import java.util.List;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.transaction.PlatformTransactionManager;

import static org.assertj.core.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class AgentKnowledgeContextPolicyTest {
    static final EvidenceAuthority.Grant GRANT = new EvidenceAuthority.Grant(
            new AuthPrincipal("tenant", "owner", List.of()), "project", "run", "task", "call", "claim");

    @Test void onlyExactServerFrozenPolicyTenEnablesContextRead() {
        var db = mock(JdbcTemplate.class);
        var authority = spy(new AgentEvidenceAuthority(mock(AgentRunAuthorization.class), db, mock(PlatformTransactionManager.class)));
        doReturn(true).when(authority).active(GRANT);
        for (String policy : new String[]{null, "memory-reliability/1", "memory-reliability/8", "memory-reliability/9", "memory-reliability/10-forged"}) {
            when(db.queryForObject(anyString(), eq(String.class), eq("run"))).thenReturn(policy);
            assertThat(authority.knowledgeContextRequired(GRANT)).isFalse();
        }
        when(db.queryForObject(anyString(), eq(String.class), eq("run"))).thenReturn("memory-reliability/10");
        assertThat(authority.knowledgeContextRequired(GRANT)).isTrue();
        verify(db, times(6)).queryForObject(contains("context_snapshot->>'memory_reliability_policy'"), eq(String.class), eq("run"));
    }

    @Test void revokedOrStaleGrantCannotSelectContextPolicy() {
        var db = mock(JdbcTemplate.class);
        var authority = spy(new AgentEvidenceAuthority(mock(AgentRunAuthorization.class), db, mock(PlatformTransactionManager.class)));
        doReturn(false).when(authority).active(GRANT);
        assertThatThrownBy(() -> authority.knowledgeContextRequired(GRANT)).isInstanceOf(EvidenceException.class);
        verifyNoInteractions(db);
        doReturn(true, false).when(authority).active(GRANT);
        when(db.queryForObject(anyString(), eq(String.class), eq("run"))).thenReturn("memory-reliability/10");
        assertThatThrownBy(() -> authority.knowledgeContextRequired(GRANT)).isInstanceOf(EvidenceException.class);
    }
}
