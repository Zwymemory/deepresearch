package com.deepresearch.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import org.junit.jupiter.api.Test;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

import static com.deepresearch.evidence.EvidenceJson.*;
import static com.deepresearch.workflow.ConversationRouterTest.request;
import static com.deepresearch.workflow.RouteAuditTest.*;
import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.*;

/** No online requests. Re-use a single stored score across all ablations for each text. */
class RouteComparisonTest {
    private static final Path DATA = Path.of("tools/intent/data");
    private static final Path DEMO = Path.of("frontend/src/demo");
    private static final Map<String,String> HASHES = Map.of(
            "audit", "6462c9702544daaa6935d69f27ce359c3be96558dfc4d2b0a9d02e696b53502b",
            "blind", "0c903200a68fc6318688a202c2e1293b93a5d2c2a3db8959b1a8c4328d168a8a");

    @Test void compareBothPolicies() throws Exception {
        boolean build = Boolean.getBoolean("intent.buildComparison");
        var capture = build ? Files.readAllLines(Path.of("target/comparison-mlx.jsonl")) : List.<String>of();
        var saved = build ? null : JSON.readTree(Files.readAllBytes(DEMO.resolve("routeComparison.json")));
        var original = JSON.readTree(Files.readAllBytes(DEMO.resolve("routeReplay.json"))).required("rows");
        var output = JSON.createObjectNode();
        var texts = new HashSet<String>();
        var groups = new HashSet<String>();
        var ids = new HashSet<String>();
        for (var split : List.of("train","dev","test")) {
            for (var line : Files.readAllLines(DATA.resolve(split + ".jsonl"))) {
                var row = JSON.readTree(line);
                texts.add(row.required("text").asText().strip());
                ids.add(row.required("id").asText());
                groups.add(row.required("group").asText());
            }
        }
        int cursor = 0;
        for (var split : List.of("audit", "blind")) {
            boolean blind = split.equals("blind");
            var file = DATA.resolve(blind ? "holdout-v2.jsonl" : "audit.jsonl");
            assertThat(sha(Files.readAllBytes(file))).isEqualTo(HASHES.get(split));
            var results = output.putArray(split);
            int positives = 0;
            for (String line : Files.readAllLines(file)) {
                int index = results.size();
                var row = JSON.readTree(line);
                String id = row.required("id").asText(), text = row.required("text").asText(), gold = row.required("label").asText();
                assertThat(Set.of("research","chat")).contains(gold);
                if ("research".equals(gold)) positives++;
                assertThat(ids.add(id) && texts.add(text.strip())).isTrue();
                if (blind) assertThat(groups).doesNotContain(row.required("group").asText());
                else groups.add(row.required("group").asText());
                JsonNode record = build ? JSON.readTree(capture.get(cursor++)) : saved.required(split).required(index);
                assertThat(record.required("id").asText()).isEqualTo(id);
                if (build) {
                    record = record.required("score");
                    assertThat(record.required("state").asText()).isEqualTo("ok");
                    assertThat(record.required("model").asText()).isEqualTo("qwen3.5-4b-lora");
                }
                assertThat(record.required("probability").isNumber()).isTrue();
                double p = record.required("probability").asDouble();
                assertThat(p).isBetween(0d,1d);
                var stub = mock(IntentScorer.class);
                when(stub.provider()).thenReturn("mlx");
                when(stub.score(text)).thenReturn(new IntentScorer.Score("ok", p, "qwen3.5-4b-lora", null, null, 0));
                var router = new ConversationRouter(stub);
                var input = request(text,"mlx");
                var before = original(router,input);
                var after = router.decide(input);
                var rules = router.decide(request(text,"rules"));
                if (!blind) {
                    var known = original.get(index);
                    assertThat(id).isEqualTo(known.required("id").asText());
                    assertThat(action(before)).isEqualTo(known.required("route").asText());
                    assertThat(before.reason()).isEqualTo(known.required("reason").asText());
                    assertThat(before.score() != null).isEqualTo(known.required("score").isNumber());
                    assertThat(p >= 0.5 ? "research" : "chat").isEqualTo(known.required("modelOnly").asText());
                }
                if (after.reviewedRule() == null) assertThat(after).isEqualTo(before);
                else {
                    assertThat(before.score()).isNull();
                    assertThat(before.reason()).isIn("protected_text","history").isEqualTo(after.reviewedRule());
                    assertThat(after.score()).isNotNull();
                }
                results.add(object("id",id,"text",text,"gold",gold,"rules",action(rules),
                        "before",action(before),"after",action(after),"modelOnly",p >= 0.5 ? "research" : "chat",
                        "beforeReason",before.reason(),"reason",after.reason(),"probability",p,
                        "scoredBefore",before.score()!=null,"scoredAfter",after.score()!=null,"reviewedRule",after.reviewedRule()));
            }
            assertThat(results.size()).isEqualTo(blind ? 72 : 40);
            assertThat(positives).isEqualTo(results.size()/2);
        }
        if (build) {
            assertThat(cursor).isEqualTo(capture.size());
            Files.writeString(Path.of("target/routeComparison.json"), JSON.writerWithDefaultPrettyPrinter().writeValueAsString(output)+"\n");
        } else assertThat(output).isEqualTo(saved);
    }
}
