package com.deepresearch.workflow;

import com.deepresearch.evidence.*;
import com.deepresearch.security.AuthPrincipal;
import java.util.List;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.transaction.PlatformTransactionManager;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class AgentEvidenceSupplementPolicyTest {
    static final EvidenceAuthority.Grant GRANT=new EvidenceAuthority.Grant(
        new AuthPrincipal("tenant","owner",List.of()),"project","run","task","call","claim");
    @Test void onlyTheExactFrozenServerPolicyEnablesTheNewMaterialGate() {
        var db=mock(JdbcTemplate.class);
        var authority=spy(new AgentEvidenceAuthority(mock(AgentRunAuthorization.class),db,mock(PlatformTransactionManager.class)));
        doReturn(true).when(authority).active(GRANT);
        for(String policy:new String[]{null,"project-check-material-supplement/0","project-check-material-supplement/1-forged"}) {
            when(db.queryForObject(anyString(),eq(String.class),eq("run"))).thenReturn(policy);
            assertThat(authority.materialSupplementRequired(GRANT)).isFalse();
        }
        when(db.queryForObject(anyString(),eq(String.class),eq("run"))).thenReturn(EvidenceMaterial.POLICY);
        assertThat(authority.materialSupplementRequired(GRANT)).isTrue();
        verify(db,times(4)).queryForObject(contains("evidence_supplement_policy"),eq(String.class),eq("run"));
    }
    @Test void RevocationBeforeOrDuringFrozenPolicyReadWins() {
        var db=mock(JdbcTemplate.class);
        var authority=spy(new AgentEvidenceAuthority(mock(AgentRunAuthorization.class),db,mock(PlatformTransactionManager.class)));
        doReturn(false).when(authority).active(GRANT);
        assertThatThrownBy(()->authority.materialSupplementRequired(GRANT)).isInstanceOf(EvidenceException.class);
        verifyNoInteractions(db);
        doReturn(true,false).when(authority).active(GRANT);
        when(db.queryForObject(anyString(),eq(String.class),eq("run"))).thenReturn(EvidenceMaterial.POLICY);
        assertThatThrownBy(()->authority.materialSupplementRequired(GRANT)).isInstanceOf(EvidenceException.class);
    }
}
