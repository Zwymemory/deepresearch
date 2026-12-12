package com.deepresearch.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpHandler;
import com.sun.net.httpserver.HttpServer;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.URI;
import java.net.http.*;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.ArrayList;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;

import static com.deepresearch.evidence.EvidenceJson.JSON;
import static com.deepresearch.evidence.EvidenceJson.object;
import static org.assertj.core.api.Assertions.assertThat;

/** Inspect the production request, then redirect the test transport itself to an ephemeral loopback server. */
class IntentScorerTest {
    private static final String KEY = "fixture-SECRET-key";
    private static final String MESSAGE = "这周有新的研究吗？";
    private static final String JEV_RESPONSE = """
            {"model":"jev-2026","answers":{"research":{"type":"noul","noul":0.87}},
             "usage":{"input_tokens":120,"output_tokens":0}}
            """;
    private static final String MLX_RESPONSE = """
            {"model":"qwen3.5-4b-lora","probability":0.125}
            """;
    private static final HttpClient CLIENT = IntentScorer.httpClient();

    private HttpServer server;
    private URI local;
    private final AtomicInteger calls = new AtomicInteger();
    private final AtomicReference<URI> target = new AtomicReference<>();
    private final AtomicReference<Request> seen = new AtomicReference<>();

    private record Request(String method, String path, String authorization, String contentType, JsonNode body) { }

    @BeforeEach void start() throws IOException {
        server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        local = URI.create("http://127.0.0.1:" + server.getAddress().getPort());
        server.start();
    }

    @AfterEach void stop() { server.stop(0); }

    private void handle(HttpHandler handler) {
        server.createContext("/", exchange -> {
            try (exchange) {
                calls.incrementAndGet();
                var headers = exchange.getRequestHeaders();
                seen.set(new Request(exchange.getRequestMethod(), exchange.getRequestURI().toString(),
                        headers.getFirst("Authorization"), headers.getFirst("Content-Type"), JSON.readTree(exchange.getRequestBody())));
                handler.handle(exchange);
            }
        });
    }

    private static void respond(HttpExchange exchange, int status, String body) throws IOException {
        exchange.getResponseHeaders().set("Content-Type", "application/json");
        exchange.sendResponseHeaders(status, 0); // Chunked; never trust a declared length to enforce the cap.
        exchange.getResponseBody().write(body.getBytes(StandardCharsets.UTF_8));
    }

    private IntentScorer scorer(String provider, String key, Duration timeout) {
        return new IntentScorer(provider, key, "jev-latest", timeout, (request, handler) -> {
            target.set(request.uri());
            var copy = HttpRequest.newBuilder(request, (k, v) -> true)
                    .uri(local.resolve(request.uri().getRawPath())).build();
            return CLIENT.sendAsync(copy, handler);
        });
    }

    private IntentScorer scorer(String provider) { return scorer(provider, KEY, Duration.ofSeconds(3)); }

    private static void failure(IntentScorer.Score score, String state) {
        assertThat(score.state()).isEqualTo(state);
        assertThat(score.probability()).isNull();
        assertThat(score.model()).isNull();
        assertThat(score.inputTokens()).isNull();
        assertThat(score.outputTokens()).isNull();
        assertThat(score.elapsedMs()).isNotNegative();
        assertThat(score.toString()).doesNotContain(KEY, MESSAGE, "PRIVATE", "Bearer");
    }

    @Test void remoteAndLocalDefaultsHaveSeparateBoundedBudgets() {
        assertThat(IntentScorer.timeoutFor(" JEV ", 0)).isEqualTo(Duration.ofSeconds(8));
        assertThat(IntentScorer.timeoutFor("mlx", 0)).isEqualTo(Duration.ofSeconds(3));
        assertThat(IntentScorer.timeoutFor("jev", 2200)).isEqualTo(Duration.ofMillis(2200));
        assertThat(IntentScorer.timeoutFor("jev", 1)).isEqualTo(Duration.ofMillis(100));
        assertThat(IntentScorer.timeoutFor("mlx", 90000)).isEqualTo(Duration.ofSeconds(15));
    }

    @Test void jevSendsExactlyOneNoulQuestionWithOnlyTheCurrentMessageAndReportsUsage() {
        handle(exchange -> respond(exchange, 200, JEV_RESPONSE));
        var client = scorer("jev");
        var score = client.score(MESSAGE);
        assertThat(client.provider()).isEqualTo("jev");
        assertThat(score.state()).isEqualTo("ok");
        assertThat(score.probability()).isEqualTo(0.87);
        assertThat(score.model()).isEqualTo("jev-2026");
        assertThat(score.inputTokens()).isEqualTo(120);
        assertThat(score.outputTokens()).isZero();
        assertThat(score.elapsedMs()).isNotNegative();
        assertThat(target.get()).isEqualTo(URI.create("https://api.typesafe.ai/v1/systemone"));
        assertThat(calls.get()).isOne();
        var request = seen.get();
        assertThat(request.method()).isEqualTo("POST");
        assertThat(request.path()).isEqualTo("/v1/systemone");
        assertThat(request.authorization()).isEqualTo("Bearer " + KEY);
        assertThat(request.contentType()).isEqualTo("application/json");
        var instructions = request.body().at("/questions/research/instructions").asText();
        assertThat(instructions).contains("检索", "实时", "回忆", "材料", "否定").doesNotContain(KEY, MESSAGE);
        assertThat(request.body()).isEqualTo(object("model", "jev-latest", "state", MESSAGE, "questions",
                object("research", object("type", "noul", "instructions", instructions))));
    }

    @Test void mlxReceivesOnlyTextAndNeverTheConfiguredJevSecret() {
        handle(exchange -> respond(exchange, 200, MLX_RESPONSE));
        String message = "😀".repeat(512);
        var score = scorer("mlx").score(message);
        assertThat(score.state()).isEqualTo("ok");
        assertThat(score.probability()).isEqualTo(0.125);
        assertThat(score.model()).isEqualTo("qwen3.5-4b-lora");
        assertThat(score.inputTokens()).isNull();
        assertThat(score.outputTokens()).isNull();
        assertThat(target.get()).isEqualTo(URI.create("http://127.0.0.1:8897/intent"));
        assertThat(calls.get()).isOne();
        assertThat(seen.get()).isEqualTo(new Request("POST", "/intent", null, "application/json", object("text", message)));
    }

    @Test void disabledOrInvalidRequestsNeverReachTransport() {
        failure(scorer("rules").score(MESSAGE), "disabled");
        assertThat(scorer("unsupported").provider()).isEqualTo("rules");
        failure(scorer("unsupported").score(MESSAGE), "disabled");
        failure(scorer("jev", " ", Duration.ofSeconds(1)).score(MESSAGE), "disabled");
        failure(scorer("jev").score(null), "invalid");
        failure(scorer("jev").score("   "), "invalid");
        failure(scorer("mlx").score("😀".repeat(513)), "invalid");
        failure(scorer("jev").score("\uD800"), "invalid");
        assertThat(target.get()).isNull();
    }

    @ParameterizedTest @ValueSource(ints = {307, 401, 403, 429, 500, 503})
    void neverFollowsRedirectsRetriesOrReturnsProviderErrors(int status) {
        handle(exchange -> {
            exchange.getResponseHeaders().set("Location", local.resolve("/leak").toString());
            respond(exchange, status, "PRIVATE " + MESSAGE + KEY);
        });
        failure(scorer("jev").score(MESSAGE), switch (status) {
            case 401, 403 -> "auth_failed";
            case 429 -> "rate_limited";
            default -> "unavailable";
        });
        assertThat(calls.get()).isOne();
    }

    @ParameterizedTest @ValueSource(strings = {"-0.0001", "1.1", "1e999", "NaN", "null", "true", "\"0.9\""})
    void rejectsNonNumericAndOutOfRangeProbabilities(String number) {
        handle(exchange -> respond(exchange, 200, MLX_RESPONSE.replace("0.125", number)));
        failure(scorer("mlx").score(MESSAGE), "invalid");
    }

    @ParameterizedTest @ValueSource(strings = {"0", "1"})
    void acceptsBothProbabilityEndpoints(String number) {
        handle(exchange -> respond(exchange, 200, JEV_RESPONSE.replace("0.87", number)));
        assertThat(scorer("jev").score(MESSAGE).probability()).isEqualTo(Double.parseDouble(number));
    }

    @ParameterizedTest @ValueSource(strings = {"{}", "<html>PRIVATE</html>", "{\"probability\":1,\"model\":\"mlx\"}",
            "wrong-type", "wrong-question", "negative-usage", "missing-usage", "secret", "duplicate", "trailing", "oversized"})
    void malformedResponsesAreNeverCoercedOrPartiallyRead(String variant) {
        String payload = switch (variant) {
            case "wrong-type" -> JEV_RESPONSE.replace("\"type\":\"noul\"", "\"type\":\"score\"");
            case "wrong-question" -> JEV_RESPONSE.replace("research", "other");
            case "negative-usage" -> JEV_RESPONSE.replace("120", "-1");
            case "missing-usage" -> JEV_RESPONSE.replace("output_tokens", "missing");
            case "secret" -> JEV_RESPONSE.replace("jev-2026", KEY);
            case "duplicate" -> JEV_RESPONSE.replace("0.87", "0.87,\"noul\":0.2");
            case "trailing" -> JEV_RESPONSE + "{}";
            case "oversized" -> JEV_RESPONSE + " ".repeat(16384);
            default -> variant;
        };
        handle(exchange -> respond(exchange, 200, payload));
        failure(scorer("jev").score(MESSAGE), "invalid");
        assertThat(calls.get()).isOne();
    }

    @Test void totalDeadlineIncludesAnUnfinishedBodyAfterSuccessfulHeaders() {
        var release = new CountDownLatch(1);
        var sentHeaders = new CountDownLatch(1);
        handle(exchange -> {
            exchange.sendResponseHeaders(200, 0);
            exchange.getResponseBody().write('{');
            exchange.getResponseBody().flush();
            sentHeaders.countDown();
            try { release.await(5, TimeUnit.SECONDS); }
            catch (InterruptedException e) { Thread.currentThread().interrupt(); }
        });
        try {
            var score = scorer("mlx", KEY, Duration.ofMillis(500)).score(MESSAGE);
            failure(score, "timeout");
            assertThat(sentHeaders.getCount()).isZero();
            assertThat(score.elapsedMs()).isLessThan(3000);
            assertThat(calls.get()).isOne();
        } finally {
            release.countDown();
        }
    }

    @Test void excessRequestsAreRejectedImmediatelyAndSlotsRecoverAfterTransportFailure() throws Exception {
        var accepted = new CountDownLatch(4);
        var pending = new CompletableFuture<HttpResponse<byte[]>>();
        var client = new IntentScorer("jev", KEY, "jev-latest", Duration.ofSeconds(5), (request, handler) -> {
            calls.incrementAndGet();
            accepted.countDown();
            return pending;
        });
        var pool = Executors.newFixedThreadPool(4);
        var inFlight = new ArrayList<Future<IntentScorer.Score>>();
        try {
            for (int i = 0; i < 4; i++) inFlight.add(pool.submit(() -> client.score(MESSAGE)));
            assertThat(accepted.await(3, TimeUnit.SECONDS)).isTrue();
            failure(client.score(MESSAGE), "busy");
            assertThat(calls.get()).isEqualTo(4);
            pending.completeExceptionally(new IOException("PRIVATE " + KEY));
            for (var call : inFlight) failure(call.get(2, TimeUnit.SECONDS), "unavailable");
            failure(client.score(MESSAGE), "unavailable");
            assertThat(calls.get()).isEqualTo(5);
        } finally {
            pending.cancel(true);
            pool.shutdownNow();
        }
    }
}
