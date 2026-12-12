package com.deepresearch.evidence;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import static com.deepresearch.evidence.EvidenceJson.*;

/** The same exact-proof validation serves finalization and read-only evidence views. */
public final class SealedReportClaims {
    private SealedReportClaims() { }
    public static JsonNode restore(JsonNode result,JsonNode proof) {
        if(!result.has("claims_projection"))return result;
        var projection=result.path("claims_projection");
        var claims=proof.path("claims");
        if(!projection.path("method").asText().equals("sealed-project-claims/1")
                || !claims.isArray() || result.has("claims")
                || projection.path("claim_count").asInt(-1)!=claims.size()
                || !projection.path("sha256").asText().equals(sha(canonical(claims)))
                || !projection.path("proof_sha256").asText().equals(sha(canonical(proof)))
                || !result.path("run_id").equals(proof.path("run_id"))
                || !result.path("answer_sha256").equals(proof.path("answer_sha256"))
                || !result.path("terminal_status").equals(proof.path("terminal_status"))
                || result.path("run_id").asText().isBlank()
                || !sha(proof.path("answer").asText()).equals(result.path("answer_sha256").asText())
                || !result.path("answer").equals(proof.path("answer"))
                || !result.path("report_status").equals(proof.path("report_status")))
            throw new IllegalArgumentException("publication claims proof invalid");
        var restored=(ObjectNode)result.deepCopy();
        restored.set("claims",claims.deepCopy());
        return restored;
    }
}
