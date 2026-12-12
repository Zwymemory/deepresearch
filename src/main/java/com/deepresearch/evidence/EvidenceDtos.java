package com.deepresearch.evidence;

import com.fasterxml.jackson.databind.JsonNode;
import java.util.List;

/** Request bodies select objects, never supply an authenticated owner/tenant. */
public final class EvidenceDtos {
    private EvidenceDtos() { }
    public record Identifiers(String project_id, String run_id, String task_id, String call_id, String claim_token) { }
    public record ReadRequest(Identifiers identifiers, String source_id, String section, String parent_receipt_id) {
        public ReadRequest(Identifiers identifiers,String source_id) {this(identifiers,source_id,null,null);}
        public ReadRequest(Identifiers identifiers,String source_id,String section) {this(identifiers,source_id,section,null);}
    }
    public record ClaimSpec(String text, String kind, JsonNode applicability) { }
    public record ClaimReference(String requirement_id,String criterion_id) { }
    public record PrepareRequest(Identifiers identifiers, List<ClaimSpec> claims,
                                 List<String> evidence_ids, int dispute_round, String parent_check_id, String investigation_id,
                                 String claims_contract,String requirements_ref,List<ClaimReference> claim_references) {
        public PrepareRequest(Identifiers identifiers,List<ClaimSpec> claims,List<String> evidence_ids,int dispute_round,String parent_check_id,String investigation_id) {
            this(identifiers,claims,evidence_ids,dispute_round,parent_check_id,investigation_id,null,null,null);
        }
        public PrepareRequest(Identifiers identifiers, List<ClaimSpec> claims, List<String> evidence_ids, int dispute_round, String parent_check_id) {
            this(identifiers, claims, evidence_ids, dispute_round, parent_check_id, null,null,null,null);
        }
    }
    public record CompleteRequest(Identifiers identifiers, String check_id, String model_call_id,
                                  JsonNode response) { }
    public record PacketRequest(Identifiers identifiers, List<String> check_ids) { }
    public record PublishRequest(Identifiers identifiers, String packet_id, List<String> claim_ids) { }
    public record ReportRequest(Identifiers identifiers) { }
    public record InvestigationRequest(Identifiers identifiers, String investigation_id, String check_id) {
        public InvestigationRequest(Identifiers identifiers, String investigation_id) {
            this(identifiers, investigation_id, null);
        }
    }
    public record PreparedCheck(String check_id, String request_sha256, JsonNode request,
                                boolean requires_model, RecordResult immediate_result, String investigation_id, List<String> required_evidence_ids) {
        public PreparedCheck(String check_id, String request_sha256, JsonNode request, boolean requires_model, RecordResult immediate_result) {
            this(check_id, request_sha256, request, requires_model, immediate_result, null, List.of());
        }
    }
    @com.fasterxml.jackson.annotation.JsonInclude(com.fasterxml.jackson.annotation.JsonInclude.Include.NON_NULL)
    public record RecordResult(List<JsonNode> records, List<JsonNode> follow_up_actions,
                               boolean semantic_truth_guaranteed,JsonNode verification) {
        public RecordResult(List<JsonNode> records,List<JsonNode> follow_up_actions,boolean semantic_truth_guaranteed) {
            this(records,follow_up_actions,semantic_truth_guaranteed,null);
        }
    }
}
