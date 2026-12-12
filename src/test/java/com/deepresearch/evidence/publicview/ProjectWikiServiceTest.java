package com.deepresearch.evidence.publicview;

import com.deepresearch.evidence.publicview.ProjectWikiDtos.Page;
import org.junit.jupiter.api.Test;

import java.util.List;

import static com.deepresearch.evidence.EvidenceJson.sha;
import static com.deepresearch.evidence.publicview.EvidenceViewDtos.*;
import static com.deepresearch.evidence.publicview.ProjectWikiService.project;
import static org.assertj.core.api.Assertions.*;

class ProjectWikiServiceTest {
    private final Tagged unknown = new Tagged("unknown", null);
    private final Applicability scope = new Applicability(unknown, unknown, List.of());
    private final String key = sha("subject-1");
    private final String published = "IN_FINALIZED_REPORT";
    private final Quote omitted = new Quote(0, 1001, sha("Q".repeat(1001)), null, "OMITTED_SIZE_LIMIT");

    private EvidenceRef ref(String id, int version, String sourceId, String kind, String title) {
        var identity = new Identity("Evidence", id, version, sha(id), null);
        return new EvidenceRef(identity, sourceId, kind, title, null, unknown, null, sha(id + version), scope);
    }

    private Claim claim(String id, String comparisonKey, String kind, String text, String state, EvidenceRef... refs) {
        var identity = new Identity("Claim", id, 1, sha(id), null);
        var links = List.of(refs).stream().map(ref -> new Link(ref.identity().recordId(), ref.identity().version(),
                "insufficient", "dismissed", omitted)).toList();
        return new Claim(identity, text, kind, scope, "insufficient", "check", true, state, links, comparisonKey);
    }

    private View view(String runId, List<EvidenceRef> evidence, Claim... claims) {
        var decisions = List.of(claims).stream().map(c -> {
            var id = c.identity().recordId();
            return new Decision(new Identity("DecisionRecord", "decision-" + id, 1, sha(id), null), id,
                    c.decisionStatus(), "policy-" + runId, List.of(), List.of(),
                    c.evidenceLinks().stream().map(l -> new Dismissed(l.evidenceId())).toList(), List.of());
        }).toList();
        return new View("evidence-view/1", runId, "INSUFFICIENT_EVIDENCE", "AVAILABLE", "FINALIZED_REPORT",
                new Limits(256, 128, 128, 128, 262144, true), List.of(), evidence, List.of(claims),
                decisions, List.of(), List.of(), List.of());
    }

    @Test void matchesOnlyExactScopeKindAndTextAndIgnoresUnpublishedClaimsAndSources() {
        var unused = ref("internal", 1, "hidden", "web", "Hidden");
        var first = view("r1", List.of(unused),
                claim("c1", key, "factual", "A", published),
                claim("c2", key, "factual", "A", "RECORDED_ONLY", unused));
        var second = view("r2", List.of(),
                claim("c3", key, "factual", "A", published),
                claim("c4", sha("subject-2"), "factual", "A", published),
                claim("c5", key, "estimate", "A", published),
                claim("c6", key, "factual", "a", published),
                claim("c7", key, "factual", "A ", published));
        var wiki = project("project", List.of(first, second));
        assertThat(wiki.pages()).hasSize(5).noneMatch(Page::ambiguous);
        assertThat(wiki.pages()).extracting(Page::pageId).doesNotHaveDuplicates();
        assertThat(wiki.pages().get(0).occurrences()).extracting(ProjectWikiDtos.Occurrence::claimId).containsExactly("c1", "c3");
        assertThat(wiki.sources()).isEmpty();
        var reversed = project("project", List.of(second, first));
        assertThat(reversed.runIds()).containsExactly("r2", "r1");
        assertThat(reversed.pages().get(0).pageId()).isEqualTo(wiki.pages().get(0).pageId());
        assertThat(reversed.pages().get(0).occurrences()).extracting(ProjectWikiDtos.Occurrence::policyVersion)
                .containsExactly("policy-r2", "policy-r1");
    }

    @Test void sameRunDuplicatesSplitTheWholeGroupAndKeepAllBacklinks() {
        var src = ref("a", 1, "source", "knowledge", "Title");
        var first = view("r1", List.of(src), claim("c1", key, "factual", "A", published, src),
                claim("c2", key, "factual", "A", published, src));
        var second = view("r2", List.of(), claim("c3", key, "factual", "A", published));
        var wiki = project("p", List.of(first, second));
        assertThat(wiki.pages()).hasSize(3).allMatch(Page::ambiguous).allMatch(p -> p.occurrences().size() == 1);
        assertThat(wiki.pages()).extracting(Page::pageId).doesNotHaveDuplicates();
        assertThat(wiki.sources()).singleElement().satisfies(source ->
                assertThat(source.pageIds()).containsExactly(wiki.pages().get(0).pageId(), wiki.pages().get(1).pageId()));
    }

    @Test void sourceIndexUsesKindAndStableIdButEachReferenceKeepsItsOwnVersionAndOmittedQuoteHash() {
        var v1 = ref("a", 1, "source", "controlled_test", "Old");
        var v2 = ref("a", 2, "source", "controlled_test", "Title");
        var changed = ref("b", 1, "source", "controlled_test", "Renamed");
        var differentKind = ref("c", 1, "source", "knowledge", "Title");
        var differentId = ref("d", 1, "other", "controlled_test", "Title");
        var first = view("r1", List.of(v1, v2, differentKind, differentId),
                claim("c1", key, "factual", "A", published, v2, differentKind, differentId));
        var second = view("r2", List.of(changed), claim("c2", key, "factual", "A", published, changed),
                claim("c3", key, "factual", "B", published, changed));
        var wiki = project("p", List.of(first, second));
        assertThat(wiki.sources()).hasSize(3).extracting(ProjectWikiDtos.Source::sourceKey).doesNotHaveDuplicates();
        var source = wiki.sources().get(0);
        assertThat(source.title()).isNull();
        assertThat(source.pageIds()).containsExactlyElementsOf(wiki.pages().stream().map(Page::pageId).toList());
        var observations = wiki.pages().get(0).occurrences();
        var ref = observations.get(0).references().get(0);
        assertThat(ref.sourceKey()).isEqualTo(source.sourceKey()).isEqualTo(observations.get(1).references().get(0).sourceKey());
        assertThat(ref.title()).isEqualTo("Title");
        assertThat(ref.evidenceVersion()).isEqualTo(2);
        assertThat(ref.snapshotSha256()).isEqualTo(v2.snapshotSha256());
        assertThat(ref.quote()).isEqualTo(omitted);
    }

    @Test void missingBindingsCannotBeFilledFromAnotherRunOrOmittedFromTheSelection() {
        var src = ref("a", 1, "same", "knowledge", "Title");
        var first = view("r1", List.of(src), claim("c1", key, "factual", "A", published, src));
        var broken = view("r2", List.of(), claim("c2", key, "factual", "A", published, src));
        assertThatThrownBy(() -> project("p", List.of(first, broken))).isInstanceOf(EvidenceViewService.IntegrityFailure.class);
        var noScope = view("r2", List.of(), claim("c2", null, "factual", "A", published));
        var noPublication = view("r2", List.of(), claim("c2", key, "factual", "A", "RECORDED_ONLY"));
        for (var unavailable : List.of(noScope, noPublication))
            assertThatThrownBy(() -> project("p", List.of(first, unavailable))).isInstanceOf(ProjectWikiService.Unavailable.class);
    }
}
