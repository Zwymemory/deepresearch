package com.deepresearch.workflow;

import com.sun.net.httpserver.HttpServer;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.atomic.*;
import org.junit.jupiter.api.Test;
import static com.deepresearch.evidence.EvidenceJson.*;
import static org.assertj.core.api.Assertions.*;

class LocalConversationSummaryModelTest {
    @Test void localJsonCallIsBoundedNonThinkingAndSeparatelyReportsUsage() throws Exception {
        var server=HttpServer.create(new InetSocketAddress("127.0.0.1",0),0);var calls=new AtomicInteger();var wire=new AtomicReference<String>();
        server.createContext("/api/chat",e->{calls.incrementAndGet();wire.set(new String(e.getRequestBody().readAllBytes(),StandardCharsets.UTF_8));
            byte[] body=canonical(object("done",true,"done_reason","stop","model","local-qwen-actual","message",object("content","{\"overview\":\"整理完成\",\"items\":[]}"),"prompt_eval_count",150,"eval_count",30)).getBytes(StandardCharsets.UTF_8);
            e.sendResponseHeaders(200,body.length);e.getResponseBody().write(body);e.close();});server.start();
        try {
            var model=new LocalConversationSummaryModel("http://127.0.0.1:"+server.getAddress().getPort(),"qwen-test");var r=model.summarize(object("messages",java.util.List.of()));
            var input=JSON.readTree(wire.get());assertThat(calls.get()).isEqualTo(1);assertThat(input.path("think").asBoolean(true)).isFalse();assertThat(input.path("format").path("type").asText()).isEqualTo("object");
            assertThat(input.path("options").path("num_ctx").asInt()).isEqualTo(16384);assertThat(input.has("tools")).isFalse();assertThat(input.has("Authorization")).isFalse();
            assertThat(r.inputTokens()).isEqualTo(150);assertThat(r.outputTokens()).isEqualTo(30);assertThat(r.model()).isEqualTo("local-qwen-actual");
        }finally{server.stop(0);}
    }
    @Test void noRemoteFallbackOrAutomaticRetryOnLocalFailure() throws Exception {
        assertThatThrownBy(()->new LocalConversationSummaryModel("https://api.example.com","m")).isInstanceOf(IllegalArgumentException.class);
        var server=HttpServer.create(new InetSocketAddress("127.0.0.1",0),0);var calls=new AtomicInteger();
        server.createContext("/api/chat",e->{calls.incrementAndGet();byte[] body="private error".getBytes(StandardCharsets.UTF_8);e.sendResponseHeaders(429,body.length);e.getResponseBody().write(body);e.close();});server.start();
        try {
            var model=new LocalConversationSummaryModel("http://127.0.0.1:"+server.getAddress().getPort(),"local");
            assertThatThrownBy(()->model.summarize(object())).hasMessage("SUMMARY_LOCAL_MODEL_UNAVAILABLE");assertThat(calls.get()).isEqualTo(1);
        }finally{server.stop(0);}
    }
    @Test void structuredOutputBoundsCitationGrowthAndRejectsTruncatedResponsesWithoutRetry() throws Exception {
        var format=LocalConversationSummaryModel.schema(object("messages",java.util.List.of(object("turnId","original-id"))));
        var items=format.path("properties").path("items");
        assertThat(items.path("maxItems").asInt()).isEqualTo(5);
        var citations=items.path("items").path("properties").path("turnIds");
        assertThat(citations.path("maxItems").asInt()).isEqualTo(1);
        assertThat(citations.path("items").path("enum").get(0).asText()).isEqualTo("original-id");
        var server=HttpServer.create(new InetSocketAddress("127.0.0.1",0),0);var calls=new AtomicInteger();
        server.createContext("/api/chat",e->{calls.incrementAndGet();e.getRequestBody().readAllBytes();
            byte[] body=canonical(object("done",true,"done_reason","length","message",object("content","{unfinished"))).getBytes(StandardCharsets.UTF_8);
            e.sendResponseHeaders(200,body.length);e.getResponseBody().write(body);e.close();});server.start();
        try {
            var model=new LocalConversationSummaryModel("http://127.0.0.1:"+server.getAddress().getPort(),"local");
            assertThatThrownBy(()->model.summarize(object())).hasMessage("SUMMARY_LOCAL_MODEL_UNAVAILABLE");
            assertThat(calls.get()).isEqualTo(1);
        }finally{server.stop(0);}
    }
    @Test void summaryCannotInventSourceIdsAndExactCorrectionsAreRetainedOutsideParaphrase() {
        var input=object("previousSummary",null,"messages",java.util.List.of(object("turnId","t1","question","更正：预算为1200元，禁止自动发邮件。","answer","收到")));
        var bad=object("overview","摘要","items",java.util.List.of(object("kind","fact","text","1200元","turnIds",java.util.List.of("foreign-id"))));
        assertThatThrownBy(()->ConversationSummaries.validate(bad,input)).hasMessage("SUMMARY_INVALID_OUTPUT");
        var good=object("overview","项目进展","items",java.util.List.of(object("kind","correction","text","预算1200元","turnIds",java.util.List.of("t1"))));
        var validated=ConversationSummaries.validate(good,input);
        assertThat(validated.path("anchors").get(0).path("text").asText()).isEqualTo("更正：预算为1200元，禁止自动发邮件。");
    }
}
