package com.deepresearch.evidence;

import com.deepresearch.security.AuthPrincipal;
import com.fasterxml.jackson.databind.JsonNode;
import java.time.Instant;
import java.util.List;

/** Implemented by the control plane; hashes/model text are never capabilities. */
public interface EvidenceAuthority {
    Grant authorize(String authorization, String operation, EvidenceDtos.Identifiers identifiers);
    boolean active(Grant grant);
    default void assertCheckCallBinding(Grant grant,String fingerprint) { }
    default boolean obligationChecksRequired(Grant grant) { return false; }
    /** Server-frozen policy, never selected by a candidate or model request. */
    default boolean knowledgeContextRequired(Grant grant) { return false; }
    /** Frozen by the server for new project runs, never a model-selectable limit. */
    default boolean expandedEvidenceChecksRequired(Grant grant) { return false; }
    default boolean wideCheckPayloadRequired(Grant grant) { return false; }
    default JsonNode checkReplayMetadata(String authorization, EvidenceDtos.Identifiers ids,
                                         String investigation, String checkId) { throw EvidenceException.denied(); }
    /** New frozen project policy; a completed check needs new material before a supplement. */
    default boolean materialSupplementRequired(Grant grant) { return false; }
    default JsonNode obligationContext(Grant grant,String manifest,List<EvidenceDtos.ClaimReference> refs) { throw EvidenceException.denied(); }
    Candidate candidate(Grant grant, String sourceId);
    /** Resolve the exact completed search receipt stored by read_source, never the newest hit. */
    default Candidate originalCandidate(Grant grant, String sourceId, String parentReceiptId) { throw EvidenceException.denied(); }
    /** Native control-plane goals; request/model bodies cannot declare their own completion. */
    default List<ReportGoal> reportGoals(Grant grant) { throw EvidenceException.denied(); }
    /** Current server-owned proof covering all research, including unbound and failed investigations. */
    default JsonNode reportState(Grant grant) { throw EvidenceException.denied(); }
    /** Non-factual formatting, derived only from the current question and validated user memories. */
    default JsonNode reportPresentation(Grant grant) { return AnswerPresentation.empty(); }
    /** New server-frozen project runs keep the full proof separate from the bounded ledger view. */
    default boolean separateProjectReportProof(Grant grant) { return false; }
    /** Joins B's database transaction: fence + complete the budgeted read_source receipt. */
    void commitRead(Grant grant, String sourceId, JsonNode evidence, String receiptId);
    /** Verify A's completed budgeted check call binds these exact request/response bytes. */
    String modelReceipt(Grant grant, String checkId, String requestHash, String modelCallId, String responseHash);
    default Observation controlledObservation(Grant grant, Candidate candidate) { throw EvidenceException.denied(); }
    /** Reserve a bounded live KB validation through A's ledger, or replay its completed hash. */
    default PublicationReadPermit publicationRead(Grant grant, JsonNode evidence) { throw EvidenceException.denied(); }
    default void completePublicationRead(Grant grant, PublicationReadPermit permit, String snapshotHash, String errorCode) { throw EvidenceException.denied(); }

    record Grant(AuthPrincipal principal, String projectId, String runId, String taskId,
                 String callId, String claimToken) { }
    record Candidate(String sourceId, String kind, String url, String datasetId, String documentId,
                     String chunkId, String title, String parentReceiptId,
                     @com.fasterxml.jackson.annotation.JsonInclude(com.fasterxml.jackson.annotation.JsonInclude.Include.NON_NULL) String section) {
        public Candidate(String sourceId,String kind,String url,String datasetId,String documentId,String chunkId,String title,String parentReceiptId) {
            this(sourceId,kind,url,datasetId,documentId,chunkId,title,parentReceiptId,null);
        }
    }
    /** Trusted tool observation obtained by the port, never accepted from an HTTP/model body. */
    record Observation(String artifactId, String text, Instant observedAt) { }
    record PublicationReadPermit(String operationId, String completedSnapshotHash) { }
    record ReportCriterion(String criterionId, String text, String status,
                           List<String> checkIds, List<String> claimIds, List<String> gaps) { }
    record ReportGoal(String taskId, String text, String status, boolean completionVerified,
                      List<ReportCriterion> criteria, List<String> gaps) {
        /** Legacy status strings do not prove coverage of the native acceptance criteria. */
        public ReportGoal(String taskId, String text, String status) {
            this(taskId, text, status, false, List.of(), List.of("Legacy goal has no verified acceptance-criterion mapping"));
        }
    }

    static EvidenceAuthority denyAll() {
        return new EvidenceAuthority() {
            public Grant authorize(String a, String o, EvidenceDtos.Identifiers i) { throw EvidenceException.denied(); }
            public boolean active(Grant g) { return false; }
            public Candidate candidate(Grant g, String s) { throw EvidenceException.denied(); }
            public void commitRead(Grant g, String s, JsonNode e, String r) { throw EvidenceException.denied(); }
            public String modelReceipt(Grant g, String c, String q, String m, String r) { throw EvidenceException.denied(); }
        };
    }
}
