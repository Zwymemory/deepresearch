package com.deepresearch.workflow;

import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.attribute.PosixFilePermissions;
import java.util.List;
import static com.deepresearch.evidence.EvidenceJson.*;

/** Manual smoke test of the production HTTP client. No credentials in argv or the output. */
public class IntentProbe {
    public static void main(String[] args) throws Exception {
        boolean remaining = args.length == 1 && "--jev-remaining-two".equals(args[0]);
        boolean paid = remaining || args.length == 1 && "--jev-three".equals(args[0]);
        if (!paid && !(args.length == 1 && "--mlx".equals(args[0])))
            throw new IllegalArgumentException("Choose --mlx or --jev-three (three metered requests)");
        String key = paid ? privateKey() : "";
        var provider = paid ? "jev" : "mlx";
        var scorer = new IntentScorer(provider, key, "jev-latest", paid ? 15000 : 3000);
        // Hardcoded public fixtures only. Never read user turns or run the answering service.
        var questions = List.of("查查运营商刚刚公布的收费规则", "把我提供的计费表转成算式",
                "Browse for fresh shipping notices about Rotterdam");
        int i = 0;
        for (String question : questions) {
            if (i == 0 && remaining) { i++; continue; }
            var score = scorer.score(question);
            System.out.println(canonical(object("case", ++i, "provider", provider, "score", score)));
            if (!"ok".equals(score.state())) System.exit(1);
        }
    }

    static String privateKey() throws Exception {
        Path file = Path.of(System.getProperty("user.home"), ".config", "deepresearch", "jev.key");
        if (!Files.isRegularFile(file, LinkOption.NOFOLLOW_LINKS) || Files.size(file)>1025 ||
                !PosixFilePermissions.toString(Files.getPosixFilePermissions(file)).equals("rw-------"))
            throw new IllegalArgumentException("Expected a private key file with mode 0600");
        return Files.readString(file).strip();
    }
}
