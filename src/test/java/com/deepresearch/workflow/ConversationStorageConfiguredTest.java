package com.deepresearch.workflow;

import com.deepresearch.security.JwtTokenService;
import org.junit.jupiter.api.Test;
import org.springframework.ai.vectorstore.VectorStore;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.context.TestConfiguration;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Import;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.transaction.PlatformTransactionManager;
import javax.sql.DataSource;
import java.util.List;
import static org.mockito.Mockito.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

/** A real Spring transaction-manager type, isolated mocked JDBC transport, no network/model. */
@SpringBootTest(properties={"spring.config.import=", "deepresearch.conversation.summary.background-enabled=false"})
@AutoConfigureMockMvc
@ActiveProfiles("unit-test")
@Import(ConversationStorageConfiguredTest.Storage.class)
class ConversationStorageConfiguredTest {
    @TestConfiguration static class Storage {
        @Bean PlatformTransactionManager transactionManager() {
            return new DataSourceTransactionManager(mock(DataSource.class));
        }
    }
    @Autowired MockMvc http;
    @Autowired JwtTokenService tokens;
    @MockitoBean JdbcTemplate db;
    @MockitoBean VectorStore vectors;
    @MockitoBean ConversationModel model;
    @MockitoBean ConversationSummaryModel summaryModel;
    @Test void conversationRemainsAvailableWithStorageEvenWhenResearchWorkflowIsDisabled() throws Exception {
        when(db.queryForList(anyString(),any(Object[].class))).thenReturn(List.of());
        clearInvocations(model,summaryModel);
        String authorization=tokens.issue("storage-test","owner",List.of("USER"),60L).authorizationHeader();
        http.perform(get("/api/conversation/sessions").header("Authorization",authorization))
                .andExpect(status().isOk()).andExpect(jsonPath("$.items").isEmpty());
        verifyNoInteractions(model,summaryModel);
    }
}
