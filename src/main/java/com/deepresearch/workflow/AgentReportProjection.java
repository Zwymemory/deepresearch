package com.deepresearch.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.util.LinkedHashSet;
import static com.deepresearch.evidence.EvidenceJson.*;

/** Bounded UI previews; complete checked quotes remain in claims and the sealed proof. */
final class AgentReportProjection {
    private AgentReportProjection() {}
    static void referenceClaims(ObjectNode result,JsonNode proof) {
        result.set("claims_projection",object("method","sealed-project-claims/1",
                "sha256",sha(canonical(proof.path("claims"))),
                "proof_sha256",sha(canonical(proof)),
                "claim_count",proof.path("claims").size(),
                "authority","Exact checked claims and full quotes in this publication's sealed proof."));
        result.remove("claims");
    }
    static JsonNode restoreClaims(JsonNode result,JsonNode proof) {
        return com.deepresearch.evidence.SealedReportClaims.restore(result,proof);
    }
    static void apply(ObjectNode result,JsonNode checked) {
        var full=checked.path("citations");
        result.remove("citation_details");
        result.set("citation_details_projection",object("method","project-report-projection/1",
            "original_sha256",sha(canonical(full)),"source_count",full.size(),
            "authority","Complete original quote occurrences remain in claims[*].citations and the sealed publication proof."));
        int index=0;
        for(var detail:result.path("citationDetails")) {
            var source=full.get(index++);
            var quotes=new LinkedHashSet<String>();
            var occurrences=source.path("occurrences");
            if(occurrences.isArray())for(var occurrence:occurrences)quotes.add(occurrence.path("quote").path("text").asText());
            else quotes.add(source.path("quote").path("text").asText());
            String text=String.join("\n\n",quotes);
            int length=text.codePointCount(0,text.length());
            var object=(ObjectNode)detail;
            object.put("excerpt",length>1600?text.substring(0,text.offsetByCodePoints(0,1600)):text);
            object.put("excerptTruncated",length>1600);
            object.put("originalQuoteCount",occurrences.isArray()?occurrences.size():1);
            object.put("excerptAuthority","Display preview; see original evidence for full text.");
        }
    }
}
