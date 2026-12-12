package com.deepresearch.workflow;

import com.deepresearch.security.JwtTokenService;
import org.junit.jupiter.api.Test;
import org.springframework.ai.vectorstore.VectorStore;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.web.server.LocalServerPort;
import org.springframework.test.annotation.DirtiesContext;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.testcontainers.containers.PostgreSQLContainer;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;
import org.testcontainers.utility.DockerImageName;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.util.List;
import static com.deepresearch.evidence.EvidenceJson.JSON;
import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.verifyNoInteractions;

/** Real HTTP/JWT/PostgreSQL failure; the container belongs only to this test class. */
@SpringBootTest(webEnvironment=SpringBootTest.WebEnvironment.RANDOM_PORT,properties={
    "spring.config.import=", "deepresearch.workflow.enabled=true",
    "deepresearch.agent.evidence.enabled=true",
    "deepresearch.memory.auto-save.scheduler-enabled=false",
    "deepresearch.conversation.summary.background-enabled=false",
    "spring.datasource.hikari.connection-timeout=500",
    "spring.datasource.hikari.validation-timeout=250",
    "spring.autoconfigure.exclude=org.springframework.ai.vectorstore.pgvector.autoconfigure.PgVectorStoreAutoConfiguration",
    "spring.ai.openai.api-key=isolated-outage-key",
    "spring.ai.zhipuai.api-key=isolated-outage-embedding-key",
    "deepresearch.elasticsearch.url=http://127.0.0.1:1", "server.shutdown=immediate"
})
@ActiveProfiles("integration-test")
@Testcontainers
@DirtiesContext(classMode=DirtiesContext.ClassMode.AFTER_CLASS)
class ConversationDatabaseOutageIT {
    @Container static final PostgreSQLContainer<?> PG=new PostgreSQLContainer<>(
        DockerImageName.parse("pgvector/pgvector:pg16"))
        .withDatabaseName("deepresearch").withUsername("deepresearch")
        .withPassword("deepresearch").withInitScript("init-workflow-role.sql");
    @DynamicPropertySource static void database(DynamicPropertyRegistry properties) {
        properties.add("spring.datasource.url",PG::getJdbcUrl);
        properties.add("spring.datasource.username",PG::getUsername);
        properties.add("spring.datasource.password",PG::getPassword);
    }
    @Autowired JwtTokenService tokens;
    @LocalServerPort int port;
    @MockitoBean VectorStore vectors;
    @MockitoBean ConversationModel model;
    @MockitoBean ConversationSummaryModel summaryModel;
    final HttpClient http=HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(3)).build();

    HttpResponse<String> request(String path,String body) throws Exception {
        var builder=HttpRequest.newBuilder(URI.create("http://127.0.0.1:"+port+path))
            .timeout(Duration.ofSeconds(10))
            .header("Authorization",tokens.issue("outage-test","owner",List.of("USER"),60L)
                .authorizationHeader());
        if(body==null) builder.GET();
        else builder.header("Content-Type","application/json")
            .header("Idempotency-Key","outage-turn")
            .POST(HttpRequest.BodyPublishers.ofString(body));
        return http.send(builder.build(),HttpResponse.BodyHandlers.ofString());
    }

    @Test void actualDatabaseShutdownProducesSafe503BeforeAnyProviderCall() throws Exception {
        assertThat(request("/api/conversation/sessions",null).statusCode()).isEqualTo(200);
        // Stop only this disposable PostgreSQL, never the developer's running database.
        PG.stop();
        for(var response:List.of(request("/api/conversation/sessions",null),
                request("/api/conversation/turns","{\"message\":\"hello\",\"mode\":\"chat\"}"))) {
            assertThat(response.statusCode()).isEqualTo(503);
            var body=JSON.readTree(response.body());
            assertThat(body.size()).isEqualTo(1);
            assertThat(body.path("errorCode").asText()).isEqualTo("CONVERSATION_STORAGE_UNAVAILABLE");
        }
        verifyNoInteractions(model,summaryModel);
    }
}
