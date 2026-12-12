package com.deepresearch.workflow;

import com.sun.net.httpserver.HttpServer;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.atomic.*;
import org.junit.jupiter.api.Test;
import static com.deepresearch.evidence.EvidenceJson.*;
import static org.assertj.core.api.Assertions.*;

class HttpConversationModelTest {
    @Test void singleNonthinkingRequestHasNoToolsAndReturnsActualProviderUsage() throws Exception {
        var server=HttpServer.create(new InetSocketAddress("127.0.0.1",0),0);var count=new AtomicInteger();var wire=new AtomicReference<String>();
        server.createContext("/chat/completions",exchange->{
            count.incrementAndGet();wire.set(new String(exchange.getRequestBody().readAllBytes(),StandardCharsets.UTF_8));
            byte[] response=canonical(object("model","actual-controlled-model","choices",java.util.List.of(object("message",object("content","简短回答。"),"finish_reason","stop")),"usage",object("prompt_tokens",41,"completion_tokens",7))).getBytes(StandardCharsets.UTF_8);
            exchange.sendResponseHeaders(200,response.length);exchange.getResponseBody().write(response);exchange.close();
        });server.start();
        try {
            var model=new HttpConversationModel("isolated-key","http://127.0.0.1:"+server.getAddress().getPort(),"deepseek-test");
            var reply=model.answer("system-rules","input-data");var sent=JSON.readTree(wire.get());
            assertThat(count.get()).isEqualTo(1);assertThat(sent.path("messages")).hasSize(2);
            assertThat(sent.path("max_tokens").asInt()).isEqualTo(1024);assertThat(sent.path("thinking").path("type").asText()).isEqualTo("disabled");
            assertThat(sent.has("tools")).isFalse();assertThat(reply.inputTokens()).isEqualTo(41);assertThat(reply.outputTokens()).isEqualTo(7);
            assertThat(reply.model()).isEqualTo("actual-controlled-model");assertThat(reply.answer()).isEqualTo("简短回答。");
        } finally {server.stop(0);}
    }
    @Test void organizationUsesSeparateBoundedJsonRequest() throws Exception {
        var server=HttpServer.create(new InetSocketAddress("127.0.0.1",0),0);var count=new AtomicInteger();var wire=new AtomicReference<String>();
        server.createContext("/chat/completions",exchange->{count.incrementAndGet();wire.set(new String(exchange.getRequestBody().readAllBytes(),StandardCharsets.UTF_8));
            byte[] response=canonical(object("choices",java.util.List.of(object("message",object("content","{\"candidates\":[]}"),"finish_reason","stop")),"usage",object("prompt_tokens",77,"completion_tokens",9))).getBytes(StandardCharsets.UTF_8);
            exchange.sendResponseHeaders(200,response.length);exchange.getResponseBody().write(response);exchange.close();});server.start();
        try {
            var model=new HttpConversationModel("isolated-key","http://127.0.0.1:"+server.getAddress().getPort(),"deepseek-test");var reply=model.proposeMemory("rules","user sources");var sent=JSON.readTree(wire.get());
            assertThat(count.get()).isEqualTo(1);assertThat(sent.path("max_tokens").asInt()).isEqualTo(3072);
            assertThat(sent.path("response_format").path("type").asText()).isEqualTo("json_object");assertThat(sent.has("tools")).isFalse();assertThat(reply.inputTokens()).isEqualTo(77);
        } finally {server.stop(0);}
    }
    @Test void providerRateLimitDoesNotRetryOrExposePrivateBody() throws Exception {
        var server=HttpServer.create(new InetSocketAddress("127.0.0.1",0),0);var count=new AtomicInteger();
        server.createContext("/chat/completions",exchange->{count.incrementAndGet();byte[] body="private-provider-message".getBytes(StandardCharsets.UTF_8);exchange.sendResponseHeaders(429,body.length);exchange.getResponseBody().write(body);exchange.close();});server.start();
        try {
            var model=new HttpConversationModel("isolated-key","http://127.0.0.1:"+server.getAddress().getPort(),"test");
            assertThatThrownBy(()->model.answer("rules","input")).hasMessage("CONVERSATION_MODEL_RESULT_UNKNOWN");assertThat(count.get()).isEqualTo(1);
        } finally {server.stop(0);}
    }
}
