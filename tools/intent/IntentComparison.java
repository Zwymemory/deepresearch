package com.deepresearch.workflow;

import java.io.BufferedWriter;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import static com.deepresearch.evidence.EvidenceJson.*;

/** Manual full-coverage measurement. Only pinned synthetic prompts, never application turns. */
final class IntentComparison {
    private static final Set<String> MISSES = Set.of("audit-003", "audit-005", "audit-026",
            "audit-029", "audit-036", "audit-040");
    private record Example(String id, String text) {}

    private static List<Example> examples(String file, String digest) throws Exception {
        byte[] bytes = Files.readAllBytes(Path.of("tools/intent/data", file));
        if (!sha(bytes).equals(digest)) throw new IllegalArgumentException("Unrecognized synthetic dataset");
        var result = new ArrayList<Example>();
        for (String line : new String(bytes, StandardCharsets.UTF_8).lines().toList()) {
            var row = JSON.readTree(line);
            result.add(new Example(row.required("id").asText(), row.required("text").asText()));
        }
        return result;
    }

    public static void main(String[] args) throws Exception {
        if (args.length != 1 || !Set.of("--mlx", "--confirm-mlx", "--jev-78").contains(args[0]))
            throw new IllegalArgumentException("Choose --mlx, --confirm-mlx or --jev-78 (up to 78 metered requests)");
        boolean hosted = args[0].equals("--jev-78");
        boolean confirmation = args[0].equals("--confirm-mlx");
        var questions = new ArrayList<Example>();
        if (confirmation) {
            questions.addAll(examples("confirm-v3.jsonl",
                    "4ef5ee6425539dfab398f9f28150e8eb6487aeebf728f8da36fccdcaa4634bdb"));
        } else {
            questions.addAll(examples("audit.jsonl",
                    "6462c9702544daaa6935d69f27ce359c3be96558dfc4d2b0a9d02e696b53502b"));
            if (hosted) questions.removeIf(q -> !MISSES.contains(q.id()));
            questions.addAll(examples("holdout-v2.jsonl",
                    "0c903200a68fc6318688a202c2e1293b93a5d2c2a3db8959b1a8c4328d168a8a"));
        }
        int expected = confirmation ? 80 : hosted ? 78 : 112;
        if (questions.size() != expected) throw new IllegalArgumentException("Unexpected sample count");
        String provider = hosted ? "jev" : "mlx";
        var client = new IntentScorer(provider, hosted ? IntentProbe.privateKey() : "", "jev-latest", 15000);
        // CREATE_NEW also prevents a second invocation from repeating an interrupted paid batch.
        Path path = Path.of("target", confirmation ? "comparison-confirm.jsonl" : "comparison-" + provider + ".jsonl");
        try (BufferedWriter out = Files.newBufferedWriter(path, StandardOpenOption.CREATE_NEW, StandardOpenOption.WRITE)) {
            int sent = 0;
            for (Example example : questions) {
                var score = client.score(example.text());
                out.write(canonical(object("id", example.id(), "score", score)));
                out.newLine();
                out.flush();
                sent++;
                if (sent % 10 == 0 || sent == questions.size()) System.out.println(provider + " " + sent + "/" + questions.size());
                if (!"ok".equals(score.state())) {
                    System.err.println("Stopped at " + example.id() + " (" + score.state() + "). No automatic retry.");
                    System.exit(1);
                }
            }
        }
    }
}
