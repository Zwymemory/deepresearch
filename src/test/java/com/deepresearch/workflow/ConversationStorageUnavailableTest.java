package com.deepresearch.workflow;

import com.deepresearch.security.JwtTokenService;
import org.junit.jupiter.api.Test;
import org.springframework.ai.vectorstore.VectorStore;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.context.ApplicationContext;
import org.springframework.context.annotation.Import;
import org.springframework.scheduling.TaskScheduler;
import org.springframework.scheduling.support.NoOpTaskScheduler;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.transaction.PlatformTransactionManager;
import java.util.List;
import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.*;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

/** No datastore: keep security/non-storage APIs, explicitly reject persistence, never call a model. */
@SpringBootTest(properties={"spring.config.import=", "deepresearch.conversation.summary.background-enabled=true"})
// Scheduled Dify and notes workers share this JDBC mock. Only requests under test may touch it.
@Import(NoOpTaskScheduler.class)
@AutoConfigureMockMvc
@ActiveProfiles("unit-test")
class ConversationStorageUnavailableTest {
    @Autowired MockMvc http;
    @Autowired JwtTokenService tokens;
    @Autowired ApplicationContext context;
    @Autowired ConversationSummaries summaries;
    @MockitoBean JdbcTemplate db;
    @MockitoBean VectorStore vectors;
    @MockitoBean ConversationModel model;
    @MockitoBean ConversationSummaryModel summaryModel;

    @Test void unavailableStorageIsExplicitAndDoesNotFabricateATransactionOrCallAModel() throws Exception {
        assertThat(context.getBean(TaskScheduler.class)).isInstanceOf(NoOpTaskScheduler.class);
        assertThat(context.getBeansOfType(PlatformTransactionManager.class)).isEmpty();
        clearInvocations(db,model,summaryModel);
        String authorization=tokens.issue("storage-test","owner",List.of("USER"),60L).authorizationHeader();
        http.perform(get("/api/conversation/sessions")).andExpect(status().isUnauthorized());
        http.perform(get("/api/conversation/sessions").header("Authorization",authorization))
                .andExpect(status().isServiceUnavailable())
                .andExpect(content().json("{\"errorCode\":\"CONVERSATION_STORAGE_UNAVAILABLE\"}"));
        http.perform(post("/api/conversation/turns").header("Authorization",authorization)
                .header("Idempotency-Key","storage-unavailable-001").contentType("application/json")
                .content("{\"message\":\"hello\",\"mode\":\"chat\"}"))
                .andExpect(status().isServiceUnavailable())
                .andExpect(content().json("{\"errorCode\":\"CONVERSATION_STORAGE_UNAVAILABLE\"}"));
        for(String path:List.of("/history-search?q=budget","/sessions/unavailable-session",
                "/sessions/unavailable-session/summary","/sessions/unavailable-session/facts",
                "/sessions/unavailable-session/facts/project/history?field=budget"))
            http.perform(get("/api/conversation"+path).header("Authorization",authorization))
                .andExpect(status().isServiceUnavailable())
                .andExpect(content().json("{\"errorCode\":\"CONVERSATION_STORAGE_UNAVAILABLE\"}"));
        http.perform(post("/api/conversation/sessions/unavailable-session/summary").header("Authorization",authorization))
                .andExpect(status().isServiceUnavailable());
        http.perform(get("/api/research/memory-organization?sessionId=unavailable-session").header("Authorization",authorization))
                .andExpect(status().isServiceUnavailable());
        summaries.resumeQueued();
        verifyNoInteractions(db,model,summaryModel);
    }
    @Test void absenceOfStorageDoesNotDisableOrdinaryApplicationOrSecurity() throws Exception {
        http.perform(get("/api/ping")).andExpect(status().isOk());
        String authorization=tokens.issue("storage-test","owner",List.of("USER"),60L).authorizationHeader();
        http.perform(get("/api/agent/bad-cases").header("Authorization",authorization))
                .andExpect(status().isForbidden());
    }
}
