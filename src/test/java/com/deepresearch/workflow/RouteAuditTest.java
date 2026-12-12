package com.deepresearch.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import org.junit.jupiter.api.Test;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

import static com.deepresearch.evidence.EvidenceJson.*;
import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.*;

/**
 * Replay the actual Java policy on an independently written synthetic set.
 * Only the explicit capture command may score examples on the loopback MLX server.
 * The live run writes under target/, never into the checked-in UI or training set.
 */
class RouteAuditTest {
    @Test void replayPolicy() throws Exception {
        boolean capture = Boolean.getBoolean("intent.captureMlx");
        var data = Path.of("tools/intent/data");
        var file = data.resolve("audit.jsonl");
        var ablation = JSON.readTree(Files.readAllBytes(Path.of("tools/intent/mlx/audit-models.json")));
        assertThat(ablation.get("setSha256").asText()).isEqualTo(sha(Files.readAllBytes(file)));
        var replay = Path.of("frontend/src/demo/routeReplay.json");
        var stored = capture ? null : JSON.readTree(Files.readAllBytes(replay));
        var client = capture ? new IntentScorer("mlx", "", "", 3000) : null;
        var used = new HashSet<String>();
        var ids = new HashSet<String>();
        var groups = new HashSet<String>();
        for (var split : List.of("train", "dev", "test")) {
            for (String line : Files.readAllLines(data.resolve(split+".jsonl"))) {
                var row = JSON.readTree(line);
                used.add(row.get("text").asText().strip());
                ids.add(row.get("id").asText());
                // The two independently authored evaluation sets share a logistics topic.
                if (!"test".equals(split)) groups.add(row.get("group").asText());
            }
        }
        var results = JSON.createArrayNode();
        var oldRules = new Stats();
        var rules = new Stats();
        var allModel = new Stats();
        var hybrid = new Stats();
        int calls=0;
        for (String line : Files.readAllLines(file)) {
            var row = JSON.readTree(line);
            String id = row.get("id").asText(), text = row.get("text").asText(), label = row.get("label").asText();
            assertThat(Set.of("research", "chat")).contains(label);
            assertThat(used.add(text.strip()) && ids.add(id)).isTrue();
            assertThat(groups).doesNotContain(row.get("group").asText());
            var stub = mock(IntentScorer.class);
            when(stub.provider()).thenReturn("mlx");
            if (!capture) {
                var recorded = stored.get("rows").get(results.size());
                assertThat(recorded.get("id").asText()).isEqualTo(id);
                JsonNode saved = recorded.get("score");
                if (saved.isNumber()) {
                    assertThat(saved.asDouble()).isBetween(0d, 1d);
                    when(stub.score(text)).thenReturn(new IntentScorer.Score("ok", saved.asDouble(), "qwen3.5-4b-lora", null, null, 0));
                }
            }
            var router = new ConversationRouter(capture ? client : stub);
            String old = ConversationIntent.research(text) ? "research" : "chat";
            var independent = ablation.get("rows").get(results.size());
            assertThat(independent.get("id").asText()).isEqualTo(id);
            assertThat(independent.get("gold").asText()).isEqualTo(label);
            String modelOnly = independent.at("/lora/label").asText();
            assertThat(Set.of("research","chat")).contains(modelOnly);
            String rule = action(router.decide(ConversationRouterTest.request(text,"rules")));
            // This fixture documents the original policy that treated every rule as final.
            var choice = original(router, ConversationRouterTest.request(text,"mlx"));
            String finalRoute = action(choice);
            var score = choice.score();
            if (score != null) {
                assertThat(score.state()).isEqualTo("ok");
                assertThat(score.model()).isEqualTo("qwen3.5-4b-lora");
                calls++;
            }
            oldRules.update(old,label);
            allModel.update(modelOnly,label);
            rules.update(rule,label);
            hybrid.update(finalRoute,label);
            results.add(object("id",id, "text",text, "gold",label, "baseline",old, "rules",rule, "route",finalRoute,
                    "modelOnly",modelOnly, "reason",choice.reason(), "score",score==null ? null : score.probability()));
        }
        assertThat(results.size()).isEqualTo(40);
        assertThat(calls).isBetween(1,39);
        var report=object("schema","intent-audit/1", "setSha256",sha(Files.readAllBytes(file)),
                "scoresRequested",calls, "baseline",oldRules.metrics(), "rules",rules.metrics(),
                "hybrid",hybrid.metrics(), "modelOnly",allModel.metrics(), "rows",results);
        if (capture) Files.writeString(Path.of("target/intent-audit.json"),JSON.writerWithDefaultPrettyPrinter().writeValueAsString(report)+"\n");
        else assertThat(report).isEqualTo(stored);
    }

    static ConversationRouter.Decision original(ConversationRouter router, ConversationService.Request request) {
        var first = ConversationRouter.initialRule(request);
        return first != null ? first : router.decide(request);
    }

    static String action(ConversationRouter.Decision decision) {
        return switch(decision.action()) {
            case HANDOFF -> "research";
            case CONVERSE -> "chat";
            case CLARIFY -> "clarify";
        };
    }

    static class Stats {
        int correct,missed,unnecessary,clarified;
        void update(String prediction, String gold) {
            if (prediction.equals(gold)) correct++;
            else if ("clarify".equals(prediction)) clarified++;
            else if ("research".equals(gold)) missed++;
            else unnecessary++;
        }
        JsonNode metrics() {
            return object("correct",correct,"missed",missed,"unnecessary",unnecessary,"clarified",clarified);
        }
    }
}
