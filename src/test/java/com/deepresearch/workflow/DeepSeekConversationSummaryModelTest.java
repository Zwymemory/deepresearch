package com.deepresearch.workflow;

import com.sun.net.httpserver.HttpServer;
import org.junit.jupiter.api.Test;
import org.springframework.boot.test.context.runner.ApplicationContextRunner;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.concurrent.atomic.*;
import static com.deepresearch.evidence.EvidenceJson.*;
import static org.assertj.core.api.Assertions.*;

class DeepSeekConversationSummaryModelTest {
    @Test void defaultProviderIsCloudAndLocalModelRequiresExplicitOptIn() {
        new ApplicationContextRunner().withUserConfiguration(DeepSeekConversationSummaryModel.class,LocalConversationSummaryModel.class)
            .withPropertyValues("spring.ai.openai.api-key=fake-test-key").run(c->{
                assertThat(c).hasSingleBean(ConversationSummaryModel.class);assertThat(c).hasSingleBean(DeepSeekConversationSummaryModel.class);
                assertThat(c).doesNotHaveBean(LocalConversationSummaryModel.class);
            });
    }
    @Test void oneJsonNonThinkingRequestReportsSeparateUsageAndDoesNotConstrainStringsMidNumber() throws Exception {
        var server=HttpServer.create(new InetSocketAddress("127.0.0.1",0),0);var calls=new AtomicInteger();var wire=new AtomicReference<String>();
        server.createContext("/chat/completions",e->{calls.incrementAndGet();wire.set(new String(e.getRequestBody().readAllBytes(),StandardCharsets.UTF_8));
            byte[] body=canonical(object("model","deepseek-controlled","choices",List.of(object("finish_reason","stop","message",object("content","{\"overview\":\"预算300元。\",\"items\":[]}"))),"usage",object("prompt_tokens",123,"completion_tokens",20))).getBytes(StandardCharsets.UTF_8);
            e.sendResponseHeaders(200,body.length);e.getResponseBody().write(body);e.close();});server.start();
        try {
            var model=new DeepSeekConversationSummaryModel("test-key","http://127.0.0.1:"+server.getAddress().getPort(),"deepseek-test");
            var source=object("messages",List.of(object("question","预算300元。","answer","错误旧助手回答，不应作为用户事实。")));
            var r=model.summarize(source);var sent=JSON.readTree(wire.get());
            assertThat(calls.get()).isEqualTo(1);assertThat(sent.path("response_format").path("type").asText()).isEqualTo("json_object");
            assertThat(sent.path("max_tokens").asInt()).isEqualTo(14000);assertThat(sent.path("thinking").path("type").asText()).isEqualTo("disabled");
            assertThat(sent.path("messages").get(1).path("content").asText()).contains("预算300元").doesNotContain("错误旧助手回答");
            assertThat(source.path("messages").get(0).path("answer").asText()).contains("错误旧助手回答");
            assertThat(sent.has("tools")).isFalse();assertThat(sent.has("format")).isFalse();
            assertThat(r.document().path("format_version").asInt()).isEqualTo(4);assertThat(r.inputTokens()).isEqualTo(123);assertThat(r.outputTokens()).isEqualTo(20);
        }finally{server.stop(0);}
    }
    @Test void failureAndTruncationNeverRetryOrCallLocalModel() throws Exception {
        for(int status:List.of(429,200)) {
            var server=HttpServer.create(new InetSocketAddress("127.0.0.1",0),0);var calls=new AtomicInteger();
            server.createContext("/chat/completions",e->{calls.incrementAndGet();e.getRequestBody().readAllBytes();byte[] body=(status==429?"private-provider-error":canonical(object("choices",List.of(object("finish_reason","length","message",object("content","{unfinished")))))).getBytes(StandardCharsets.UTF_8);
                e.sendResponseHeaders(status,body.length);e.getResponseBody().write(body);e.close();});server.start();
            try {
                var model=new DeepSeekConversationSummaryModel("test-key","http://127.0.0.1:"+server.getAddress().getPort(),"deepseek-test");
                assertThatThrownBy(()->model.summarize(object())).hasMessage("SUMMARY_MODEL_UNAVAILABLE");assertThat(calls.get()).isEqualTo(1);
            }finally{server.stop(0);}
        }
    }
}
