package com.deepresearch.evidence;

import com.fasterxml.jackson.databind.JsonNode;
import java.nio.charset.StandardCharsets;

/** Versioned source cardinality; claims, bytes and dispute rounds keep their own bounds. */
public final class EvidenceCapacity {
    private EvidenceCapacity() { }
    public static final String POLICY = "project-evidence-capacity/1";
    public static final String PROTOCOL = "evidence-check/4";
    public static final String PAYLOAD_POLICY = "project-check-payload-capacity/1";
    public static final String TOOL_REFERENCE = "project-check-tool-result/1";
    public static final int PAYLOAD_BYTES = 65536;
    public static final int EXPANDED_PAYLOAD_BYTES = 131072;
    public static int originals(JsonNode request) {
        return PROTOCOL.equals(request.path("protocol_version").asText()) ? 8 : 4;
    }

    public static int utf8Bytes(String value) {
        return value.getBytes(StandardCharsets.UTF_8).length;
    }

    public static boolean toolReference(JsonNode receipt) {
        return receipt!=null && TOOL_REFERENCE.equals(receipt.path("schema_version").asText());
    }

    public static JsonNode toolBody(JsonNode receipt) {
        return toolReference(receipt)?receipt.path("result"):receipt;
    }

    public static boolean matchesToolRecords(JsonNode receipt, JsonNode outcome, String run,
                                              String check, String investigation, boolean wide) {
        if(receipt==null || outcome==null || !outcome.path("records").isArray()) return false;
        if(!toolReference(receipt)) return EvidenceJson.canonical(outcome.path("records"))
                .equals(EvidenceJson.canonical(receipt.path("records")));
        var body=toolBody(receipt);var proof=body.path("verification");var nativeProof=outcome.path("verification");
        return wide && receipt.size()==5 && run.equals(receipt.path("run_id").asText())
                && receipt.path("result_sha256").asText().matches("[0-9a-f]{64}")
                && check.equals(body.path("check_id").asText())
                && investigation.equals(body.path("investigation_id").asText())
                && !body.hasNonNull("errorCode") && !body.hasNonNull("error_code")
                && PROTOCOL.equals(proof.path("protocol_version").asText())
                && proof.path("protocol_version").equals(nativeProof.path("protocol_version"))
                && proof.path("model_call_id").equals(nativeProof.path("model_call_id"))
                && proof.path("request_sha256").equals(nativeProof.path("request_sha256"))
                && proof.path("response_sha256").equals(nativeProof.path("response_sha256"))
                && EvidenceJson.sha(EvidenceJson.canonical(outcome.path("records")))
                    .equals(receipt.path("records_sha256").asText());
    }
}
