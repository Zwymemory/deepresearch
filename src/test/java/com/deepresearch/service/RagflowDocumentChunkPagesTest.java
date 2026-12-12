package com.deepresearch.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpServer;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.Test;

import static org.assertj.core.api.Assertions.*;

class RagflowDocumentChunkPagesTest {
    @Test void smallDocumentFetchesOneOriginalPageWithoutSearchKeywords() throws Exception {
        var queries = new CopyOnWriteArrayList<String>();
        HttpServer server = server(exchange -> {
            queries.add(exchange.getRequestURI().getRawQuery());
            reply(exchange, body(3, 3));
        });
        try {
            var pages = client(server).documentChunkPages("dataset", "document", System.nanoTime());
            assertThat(pages).hasSize(1);
            assertThat(queries).containsExactly("page=1&page_size=64&available=true");
            assertThat(pages.get(0).path("chunks").get(0).path("content").asText()).isEqualTo("Original 🧪");
        } finally { server.stop(0); }
    }

    @Test void largeDocumentNeverExceedsFourBoundedPages() throws Exception {
        var queries = new CopyOnWriteArrayList<String>();
        HttpServer server = server(exchange -> {
            queries.add(exchange.getRequestURI().getRawQuery());
            reply(exchange, body(1000, 64));
        });
        try {
            var pages = client(server).documentChunkPages("dataset", "document", System.nanoTime());
            assertThat(pages).hasSize(4);
            assertThat(queries).containsExactly("page=1&page_size=64&available=true", "page=2&page_size=64&available=true",
                    "page=3&page_size=64&available=true", "page=4&page_size=64&available=true");
        } finally { server.stop(0); }
    }

    @Test void deadlineIncludesTimeAlreadySpentReadingTargetAndRejectsBeforeNewHttpCall() throws Exception {
        var calls = new AtomicInteger();
        HttpServer server = server(exchange -> { calls.incrementAndGet(); reply(exchange, body(1, 1)); });
        try {
            assertThatThrownBy(() -> client(server).documentChunkPages("dataset", "document", System.nanoTime() - Duration.ofSeconds(3).toNanos()))
                    .hasMessageContaining("deadline exceeded");
            assertThat(calls.get()).isZero();
            assertThatThrownBy(() -> client(server).documentChunkPages("dataset", "document?foreign", System.nanoTime()))
                    .hasMessageContaining("Invalid RAGFlow document identifier");
            assertThat(calls.get()).isZero();
        } finally { server.stop(0); }
    }

    @Test void changedTotalAndShortIntermediatePageFailRatherThanPretendCompleteRead() throws Exception {
        var calls = new AtomicInteger();
        HttpServer server = server(exchange -> reply(exchange, body(calls.incrementAndGet() == 1 ? 100 : 101, 64)));
        try {
            assertThatThrownBy(() -> client(server).documentChunkPages("dataset", "document", System.nanoTime()))
                    .hasMessageContaining("changed during read");
            assertThat(calls.get()).isEqualTo(2);
        } finally { server.stop(0); }
        HttpServer shortPage = server(exchange -> reply(exchange, body(1000, 1)));
        try {
            assertThatThrownBy(() -> client(shortPage).documentChunkPages("dataset", "document", System.nanoTime()))
                    .hasMessageContaining("page incomplete");
        } finally { shortPage.stop(0); }
    }

    private static RagflowClient client(HttpServer server) {
        return new RagflowClient(new ObjectMapper(), "http://127.0.0.1:" + server.getAddress().getPort(), "fixture-key",
                List.of("dataset"), Duration.ofSeconds(1), Duration.ofSeconds(2), 32, 128, 20, false, "builtin");
    }
    private static HttpServer server(com.sun.net.httpserver.HttpHandler handler) throws Exception {
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/api/v1/datasets/dataset/documents/document/chunks", handler);
        server.start(); return server;
    }
    private static String body(int total, int count) throws java.io.IOException {
        var rows = new ArrayList<Map<String, Object>>();
        for (int i = 0; i < count; i++) rows.add(Map.of("id", "row-" + i, "content", "Original 🧪"));
        return new ObjectMapper().writeValueAsString(Map.of("code", 0, "data", Map.of("chunks", rows, "total", total)));
    }
    private static void reply(com.sun.net.httpserver.HttpExchange exchange, String body) throws java.io.IOException {
        byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
        exchange.sendResponseHeaders(200, bytes.length); exchange.getResponseBody().write(bytes); exchange.close();
    }
}
