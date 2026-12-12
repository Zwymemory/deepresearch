package com.deepresearch.workflow;

import com.deepresearch.security.JwtTokenService;
import org.junit.jupiter.api.Test;
import org.springframework.ai.vectorstore.VectorStore;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.context.annotation.Import;
import org.springframework.dao.DataAccessResourceFailureException;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.transaction.TransactionSystemException;
import java.sql.SQLException;
import java.util.List;
import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;

/** Local regression of exception shapes observed in the real PostgreSQL shutdown test. */
@SpringBootTest(properties={"spring.config.import=", "deepresearch.conversation.summary.background-enabled=false"})
@AutoConfigureMockMvc
@ActiveProfiles("unit-test")
@Import(ConversationStorageConfiguredTest.Storage.class)
class ConversationResourceRecoveryTest {
    @Autowired MockMvc http;
    @Autowired JwtTokenService tokens;
    @MockitoBean JdbcTemplate db;
    @MockitoBean VectorStore vectors;
    @MockitoBean ConversationModel model;
    @MockitoBean ConversationSummaryModel summaryModel;

    void response(RuntimeException failure,int expected) throws Exception {
        when(db.queryForList(anyString(),any(Object[].class))).thenThrow(failure);
        org.springframework.mock.web.MockHttpServletResponse reply;
        try {
            reply=http.perform(get("/api/conversation/sessions").header("Authorization",
                tokens.issue("resource-test","owner",List.of("USER"),60L).authorizationHeader()))
                .andReturn().getResponse();
        } catch(jakarta.servlet.ServletException unhandled) {
            // An unhandled original programming failure is HTTP 500 in a real server;
            // MockMvc propagates it rather than dispatching the server's error page.
            assertThat(expected).isEqualTo(500);
            assertThat(unhandled.getCause()).isSameAs(failure);
            verifyNoInteractions(model,summaryModel);
            return;
        }
        assertThat(reply.getStatus()).isEqualTo(expected);
        if(expected==503) {
            assertThat(com.deepresearch.evidence.EvidenceJson.JSON.readTree(reply.getContentAsString())
                .path("errorCode").asText()).isEqualTo("CONVERSATION_STORAGE_UNAVAILABLE");
        }
        assertThat(reply.getContentAsString()).doesNotContain("private-resource-canary",
            "private-rollback-canary","private-integrity-canary");
        verifyNoInteractions(model,summaryModel);
    }

    @Test void anAlreadyBorrowedConnectionFailureIsUnavailableToo() throws Exception {
        response(new DataAccessResourceFailureException("private-resource-canary",
            new SQLException("private-resource-canary","08006")),503);
    }

    @Test void connectionFailureInTheOriginalApplicationExceptionSurvivesRollbackFailure() throws Exception {
        var failure=new TransactionSystemException("private-rollback-canary",
            new SQLException("closed connection without state"));
        failure.initApplicationException(new DataAccessResourceFailureException("private-resource-canary",
            new SQLException("private-resource-canary","08006")));
        response(failure,503);
    }

    @Test void aBrokenRollbackCannotHideTheOriginalIntegrityError() throws Exception {
        var failure=new TransactionSystemException("private-rollback-canary",
            new SQLException("cleanup connection closed","08003"));
        failure.initApplicationException(new DataIntegrityViolationException("private-integrity-canary",
            new SQLException("private-integrity-canary","23505")));
        response(failure,500);
    }
}
