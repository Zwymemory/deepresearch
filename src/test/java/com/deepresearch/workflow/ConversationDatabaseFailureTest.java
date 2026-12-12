package com.deepresearch.workflow;

import com.deepresearch.security.JwtTokenService;
import org.junit.jupiter.api.Test;
import org.springframework.ai.vectorstore.VectorStore;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.context.annotation.Import;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.jdbc.CannotGetJdbcConnectionException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.test.web.servlet.MockMvc;
import jakarta.servlet.ServletException;
import java.util.List;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.Mockito.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.*;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

/** Actual Spring MVC/security/services; local DB/provider substitutes, no live model or network. */
@SpringBootTest(properties={"spring.config.import=", "deepresearch.conversation.summary.background-enabled=false"})
@AutoConfigureMockMvc
@ActiveProfiles("unit-test")
@Import(ConversationStorageConfiguredTest.Storage.class)
class ConversationDatabaseFailureTest {
    @Autowired MockMvc http;
    @Autowired JwtTokenService tokens;
    @MockitoBean JdbcTemplate db;
    @MockitoBean VectorStore vectors;
    @MockitoBean ConversationModel model;
    @MockitoBean ConversationSummaryModel summaryModel;
    String authorization(){return tokens.issue("db-failure-test","owner",List.of("USER"),60L).authorizationHeader();}

    @Test void temporaryConnectionAndTransactionFailuresAreExplicitAndNeverCallAModel() throws Exception {
        when(db.queryForList(anyString(),any(Object[].class))).thenThrow(
            new CannotGetJdbcConnectionException("private-db-diagnostic-canary"));
        http.perform(get("/api/conversation/sessions").header("Authorization",authorization()))
            .andExpect(status().isServiceUnavailable())
            .andExpect(content().json("{\"errorCode\":\"CONVERSATION_STORAGE_UNAVAILABLE\"}"))
            .andExpect(result->assertThat(result.getResponse().getContentAsString()).doesNotContain("private-db-diagnostic-canary"));
        // The real DataSourceTransactionManager around a disconnected local DataSource fails
        // before reserve can commit a turn or send a provider request.
        http.perform(post("/api/conversation/turns").header("Authorization",authorization())
            .header("Idempotency-Key","db-offline-once").contentType("application/json")
            .content("{\"message\":\"hello\",\"mode\":\"chat\"}"))
            .andExpect(status().isServiceUnavailable())
            .andExpect(content().json("{\"errorCode\":\"CONVERSATION_STORAGE_UNAVAILABLE\"}"));
        verifyNoInteractions(model,summaryModel);
    }

    @Test void integrityErrorsRemainProgrammingFailuresRatherThanPretendingToBeTemporaryOffline() throws Exception {
        when(db.queryForList(anyString(),any(Object[].class))).thenThrow(
            new DataIntegrityViolationException("controlled-programming-error"));
        try {
            var response=http.perform(get("/api/conversation/sessions")
                .header("Authorization",authorization())).andReturn().getResponse();
            assertThat(response.getStatus()).isGreaterThanOrEqualTo(500).isNotEqualTo(503);
        } catch(ServletException expected) {
            assertThat(expected).hasRootCauseInstanceOf(DataIntegrityViolationException.class);
        }
        verifyNoInteractions(model,summaryModel);
    }

    @Test void transactionCleanupWithActualConnectionSqlStateHasSafe503() throws Exception {
        when(db.queryForList(anyString(),any(Object[].class))).thenThrow(
            new org.springframework.transaction.TransactionSystemException("private-rollback-diagnostic",
                new java.sql.SQLNonTransientConnectionException("private-connection-diagnostic","08006")));
        http.perform(get("/api/conversation/sessions").header("Authorization",authorization()))
            .andExpect(status().isServiceUnavailable())
            .andExpect(content().json("{\"errorCode\":\"CONVERSATION_STORAGE_UNAVAILABLE\"}"))
            .andExpect(result->assertThat(result.getResponse().getContentAsString())
                .doesNotContain("private-rollback-diagnostic","private-connection-diagnostic"));
        verifyNoInteractions(model,summaryModel);
    }

    @Test void transactionCleanupWithIntegritySqlStateRemains500() throws Exception {
        var failure=new org.springframework.transaction.TransactionSystemException("controlled-integrity-transaction",
            new java.sql.SQLException("controlled-integrity-error","23505"));
        when(db.queryForList(anyString(),any(Object[].class))).thenThrow(failure);
        try {
            var response=http.perform(get("/api/conversation/sessions")
                .header("Authorization",authorization())).andReturn().getResponse();
            assertThat(response.getStatus()).isEqualTo(500);
        } catch(ServletException expected) {
            assertThat(expected.getCause()).isSameAs(failure);
        }
        verifyNoInteractions(model,summaryModel);
    }
}
