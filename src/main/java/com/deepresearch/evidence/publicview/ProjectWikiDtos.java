package com.deepresearch.evidence.publicview;

import java.util.List;

import static com.deepresearch.evidence.publicview.EvidenceViewDtos.Applicability;
import static com.deepresearch.evidence.publicview.EvidenceViewDtos.Quote;

/** A historical index over selected publications. No model prose, raw source locators or stored snapshots. */
public final class ProjectWikiDtos {
    private ProjectWikiDtos() { }

    public record Wiki(String schemaVersion, String projectId, List<String> runIds, boolean trustedAsEvidence,
                       List<String> limitations, List<Page> pages, List<Source> sources) { }
    public record Page(String pageId, String text, String kind, Applicability applicability,
                       boolean ambiguous, List<Occurrence> occurrences) { }
    public record Occurrence(String runId, String claimId, String decisionStatus, String policyVersion,
                             List<Reference> references) { }
    public record Reference(String sourceKey, String evidenceId, int evidenceVersion, String snapshotSha256,
                            String relation, String disposition, Quote quote, String title, String url) { }
    public record Source(String sourceKey, String kind, String title, String url, List<String> pageIds) { }
}
