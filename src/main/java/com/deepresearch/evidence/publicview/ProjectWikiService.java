package com.deepresearch.evidence.publicview;

import com.deepresearch.security.AuthPrincipal;
import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Isolation;
import org.springframework.transaction.annotation.Transactional;

import java.util.*;

import static com.deepresearch.evidence.EvidenceJson.*;
import static com.deepresearch.evidence.publicview.EvidenceViewDtos.*;
import static com.deepresearch.evidence.publicview.EvidenceViewService.IntegrityFailure;
import static com.deepresearch.evidence.publicview.ProjectWikiDtos.*;

@ConditionalOnProperty(name = {"deepresearch.workflow.enabled", "deepresearch.agent.evidence.enabled"}, havingValue = "true")
@Service
public class ProjectWikiService {
    private static final int MAX_RUNS = 8;
    private static final List<String> LIMITATIONS = List.of("HISTORICAL_RECORDS_ONLY", "NOT_CURRENT_FACTS",
            "NO_SOURCE_REFRESH", "SELECTED_RUNS_ONLY", "NO_INFERRED_MATCHES");

    private final EvidenceViewQuery query;
    private final EvidenceViewService evidence;
    private final ObjectMapper publicJson;

    public ProjectWikiService(EvidenceViewQuery query, EvidenceViewService evidence, ObjectMapper publicJson) {
        this.query = query;
        this.evidence = evidence;
        this.publicJson = publicJson;
    }

    /** All authorization, publication seals and citations are read in the same database snapshot. */
    @Transactional(readOnly = true, isolation = Isolation.REPEATABLE_READ)
    public Wiki read(String projectId, List<String> runIds, AuthPrincipal principal) {
        if (runIds == null || runIds.size() < 2 || runIds.size() > MAX_RUNS
                || runIds.stream().anyMatch(id -> id == null || !id.matches("[A-Za-z0-9_.:-]{1,64}"))
                || new HashSet<>(runIds).size() != runIds.size()) throw new InvalidSelection();
        if (!query.ownsRuns(projectId, runIds, principal)) throw new NotFound();

        var views = runIds.stream().map(id -> evidence.read(id, principal)).toList();
        var wiki = project(projectId, views);
        // Repeated references may fan out a long source title or URL. Never truncate a page or its backlinks.
        try {
            if (publicJson.writeValueAsBytes(wiki).length > MAX_RUNS * EvidenceViewQuery.RESPONSE_BYTES)
                throw new Unavailable();
        } catch (JsonProcessingException invalid) {
            throw new IntegrityFailure();
        }
        return wiki;
    }

    static Wiki project(String projectId, List<View> views) {
        var groups = new LinkedHashMap<PageKey, List<Observation>>();
        var sources = new LinkedHashMap<String, SourceIndex>();
        for (var view : views) {
            if (!"evidence-view/1".equals(view.schemaVersion()) || !"AVAILABLE".equals(view.availability())
                    || !view.limits().completeProjection() || !"FINALIZED_REPORT".equals(view.publicationState())
                    || !Set.of("SUCCEEDED", "INSUFFICIENT_EVIDENCE").contains(view.runStatus())) throw new Unavailable();

            var records = new HashMap<EvidenceKey, EvidenceRef>();
            for (var ref : view.evidence()) {
                var key = new EvidenceKey(ref.identity().recordId(), ref.identity().version());
                if (records.put(key, ref) != null) throw new IntegrityFailure();
            }
            var decisions = new HashMap<String, Decision>();
            for (var decision : view.decisions())
                if (decisions.put(decision.claimId(), decision) != null) throw new IntegrityFailure();

            var published = new HashSet<String>();
            for (var claim : view.claims()) {
                if (!"IN_FINALIZED_REPORT".equals(claim.publicationState())) continue;
                if (claim.comparisonKey() == null || !claim.comparisonKey().matches("[0-9a-f]{64}")) throw new Unavailable();
                var id = claim.identity().recordId();
                var decision = decisions.get(id);
                if (!published.add(id) || decision == null || !decision.decisionStatus().equals(claim.decisionStatus()))
                    throw new IntegrityFailure();
                var refs = new ArrayList<Reference>();
                for (var link : claim.evidenceLinks()) {
                    var ref = records.get(new EvidenceKey(link.evidenceId(), link.evidenceVersion()));
                    if (ref == null) throw new IntegrityFailure();
                    String key = sha(canonical(object("kind", ref.kind(), "sourceId", ref.sourceId())));
                    sources.computeIfAbsent(key, ignored -> new SourceIndex(key, ref)).observe(ref);
                    refs.add(new Reference(key, link.evidenceId(), link.evidenceVersion(), ref.snapshotSha256(),
                            link.relation(), link.disposition(), link.quote(), ref.title(), ref.url()));
                }
                var occurrence = new Occurrence(view.runId(), id, claim.decisionStatus(), decision.policyVersion(), List.copyOf(refs));
                var key = new PageKey(claim.comparisonKey(), claim.kind(), claim.text());
                groups.computeIfAbsent(key, ignored -> new ArrayList<>()).add(new Observation(claim.applicability(), occurrence));
            }
            if (published.isEmpty()) throw new Unavailable();
        }

        var pages = new ArrayList<Page>();
        groups.forEach((key, group) -> {
            // Same-run duplicates make any cross-run pairing arbitrary. Keep every occurrence individually.
            boolean ambiguous = group.stream().map(o -> o.occurrence().runId()).distinct().count() != group.size();
            if (ambiguous) {
                for (var item : group) pages.add(key.page(List.of(item), true));
            } else pages.add(key.page(group, false));
        });
        for (var page : pages) for (var occurrence : page.occurrences()) for (var ref : occurrence.references())
            sources.get(ref.sourceKey()).pageIds.add(page.pageId());
        return new Wiki("project-evidence-wiki/1", projectId, views.stream().map(View::runId).toList(),
                false, LIMITATIONS, List.copyOf(pages), sources.values().stream().map(SourceIndex::toSource).toList());
    }

    private record EvidenceKey(String id, int version) { }
    private record Observation(Applicability applicability, Occurrence occurrence) { }
    private record PageKey(String comparisonKey, String kind, String text) {
        Page page(List<Observation> group, boolean ambiguous) {
            var identity = object("comparisonKey", comparisonKey, "kind", kind, "text", text);
            var first = group.get(0);
            if (ambiguous) identity.put("runId", first.occurrence().runId()).put("claimId", first.occurrence().claimId());
            return new Page(sha(canonical(identity)), text, kind, first.applicability(), ambiguous,
                    group.stream().map(Observation::occurrence).toList());
        }
    }

    private static final class SourceIndex {
        final String key, kind;
        final Set<String> pageIds = new LinkedHashSet<>();
        String title, url;

        SourceIndex(String key, EvidenceRef first) {
            this.key = key;
            kind = first.kind();
            title = first.title();
            url = first.url();
        }

        // A source can move or be renamed. Each historical reference retains its own public metadata.
        void observe(EvidenceRef ref) {
            if (!Objects.equals(title, ref.title())) title = null;
            if (!Objects.equals(url, ref.url())) url = null;
        }

        Source toSource() { return new Source(key, kind, title, url, List.copyOf(pageIds)); }
    }

    static final class InvalidSelection extends RuntimeException { }
    static final class NotFound extends RuntimeException { }
    static final class Unavailable extends RuntimeException { }
}
