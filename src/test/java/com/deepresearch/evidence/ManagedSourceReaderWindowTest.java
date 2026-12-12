package com.deepresearch.evidence;

import com.deepresearch.security.AuthPrincipal;
import com.deepresearch.service.RagflowClient;
import com.deepresearch.service.RagflowDocumentRegistry;
import com.fasterxml.jackson.databind.JsonNode;
import java.util.List;
import java.util.UUID;
import java.util.function.Supplier;
import org.junit.jupiter.api.Test;

import static com.deepresearch.evidence.EvidenceJson.*;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class ManagedSourceReaderWindowTest {
    static final EvidenceAuthority.Candidate CANDIDATE = KnowledgeDocumentWindowTest.CANDIDATE;
    static final String ORIGINAL = "Original target 🧪";
    static final String NEIGHBOR = "Historical references require current original verification.";

    @Test void nativePolicyReadsCurrentSameDocumentAndPublicationRereadProducesIdenticalSnapshot() {
        var fixture = new Fixture(true);
        var first = fixture.reader.read(null, CANDIDATE);
        var publication = fixture.reader.read(null, CANDIDATE);
        assertThat(first.text()).isEqualTo(ORIGINAL + "\n\n" + NEIGHBOR);
        assertThat(publication.text()).isEqualTo(first.text());
        assertThat(publication.rawResponseHash()).isEqualTo(first.rawResponseHash());
        assertThat(publication.locator()).isEqualTo(first.locator());
        verify(fixture.ragflow, times(2)).documentChunkPages(eq("dataset"), eq("document"), anyLong());
        verify(fixture.registry, times(4)).active("dataset", "document");
    }

    @Test void oldPoliciesKeepExactSingleChunkAndDoNotFetchNeighborPages() {
        var fixture = new Fixture(false);
        var old = fixture.reader.read(null, CANDIDATE);
        assertThat(old.text()).isEqualTo(ORIGINAL);
        assertThat(old.locator()).isEqualTo(object("kind", "knowledge_chunk", "dataset_id", "dataset",
                "document_id", "document", "chunk_id", "target"));
        assertThat(old.rawResponseHash()).isEqualTo(sha(ORIGINAL));
        assertThat(old.truncated()).isFalse();
        verify(fixture.ragflow, never()).documentChunkPages(anyString(), anyString(), anyLong());
    }

    @Test void revokedDocumentAfterWindowFetchAndConflictingTargetNeverProduceSnapshot() {
        var fixture = new Fixture(true);
        when(fixture.registry.active("dataset", "document")).thenReturn(true, false);
        assertThatThrownBy(() -> fixture.reader.read(null, CANDIDATE)).hasMessageContaining("EVIDENCE_ACCESS_DENIED");
        when(fixture.registry.active("dataset", "document")).thenReturn(true);
        fixture.pages("Changed target", NEIGHBOR);
        assertThatThrownBy(() -> fixture.reader.read(null, CANDIDATE)).hasMessageContaining("SOURCE_KB_CONTEXT_CHANGED");
    }

    @Test void publicationRereadObservesChangedNeighborRatherThanReplayingOldChunkText() {
        var fixture = new Fixture(true);
        var first = fixture.reader.read(null, CANDIDATE);
        fixture.pages(ORIGINAL, "Changed adjacent original.");
        var reread = fixture.reader.read(null, CANDIDATE);
        assertThat(sha(reread.text())).isNotEqualTo(sha(first.text()));
        // EvidenceService compares these exact snapshot hashes before publication.
    }

    @Test void sameTextButNewOversizeAdjacentChunkChangesCompletenessAndFailsPublicationScopeGuard() {
        var fixture = new Fixture(true);
        var first = fixture.reader.read(null, CANDIDATE);
        when(fixture.ragflow.documentChunkPages(eq("dataset"), eq("document"), anyLong())).thenReturn(List.of(
                KnowledgeDocumentWindowTest.page(3, List.of(KnowledgeDocumentWindowTest.row("target", ORIGINAL),
                        KnowledgeDocumentWindowTest.row("neighbor", NEIGHBOR), KnowledgeDocumentWindowTest.row("new-large", "x".repeat(10001))))));
        var reread = fixture.reader.read(null, CANDIDATE);
        assertThat(reread.text()).isEqualTo(first.text());
        assertThat(first.locator().path("complete_available_parsed_document").asBoolean()).isTrue();
        assertThat(reread.locator().path("complete_available_parsed_document").asBoolean()).isFalse();
        assertThatThrownBy(() -> EvidenceService.assertKnowledgeWindowUnchanged(first.locator(), reread.locator()))
                .hasMessageContaining("PUBLICATION_SOURCE_CHANGED");
    }

    @Test void publicationScopeGuardIgnoresOnlyTransportHashAndLeavesLegacyChunkSemanticsUnchanged() {
        var fixture = new Fixture(true);
        var first = fixture.reader.read(null, CANDIDATE);
        var newTransport = ((com.fasterxml.jackson.databind.node.ObjectNode) first.locator()).deepCopy();
        newTransport.put("raw_response_sha256", sha("changed remote metadata, same selected scope"));
        assertThatCode(() -> EvidenceService.assertKnowledgeWindowUnchanged(first.locator(), newTransport)).doesNotThrowAnyException();
        newTransport.put("truncated", true);
        assertThatThrownBy(() -> EvidenceService.assertKnowledgeWindowUnchanged(first.locator(), newTransport))
                .hasMessageContaining("PUBLICATION_SOURCE_CHANGED");
        assertThatCode(() -> EvidenceService.assertKnowledgeWindowUnchanged(object("kind", "knowledge_chunk"), newTransport)).doesNotThrowAnyException();
    }

    @Test void alreadyCompletedReadReturnsSealedBytesWithoutAnyNewReaderOrPolicyFetch() {
        var authority = mock(EvidenceAuthority.class);
        var store = mock(EvidenceStore.class);
        var reader = mock(SourceReader.class);
        String claim = UUID.randomUUID().toString();
        var grant = new EvidenceAuthority.Grant(new AuthPrincipal("tenant", "owner", List.of()), "project", "run", "task", "call", claim);
        var ids = new EvidenceDtos.Identifiers("project", "run", "task", "call", claim);
        var source = object("source_id", "source", "locator", object("kind", "knowledge_chunk", "dataset_id", "dataset",
                "document_id", "document", "chunk_id", "target"));
        var record = object("run_id", "run", "project_id", "project", "tenant_id", "tenant", "owner_id", "owner",
                "receipt_id", "read-old", "source", source, "snapshot", object("text", ORIGINAL, "sha256", sha(ORIGINAL)),
                "availability", "available", "validity", "unassessed");
        var metadata = object("snapshot_sha256", sha(ORIGINAL), "source_id", "source",
                "source_metadata_sha256", sha(canonical(source)), "evidence_sha256", sha(canonical(record)));
        String fingerprint = sha(canonical(object("source_id", "source", "candidate", CANDIDATE)));
        when(authority.authorize("token", "read_source", ids)).thenReturn(grant);
        when(authority.active(grant)).thenReturn(true);
        when(authority.candidate(grant, "source")).thenReturn(CANDIDATE);
        when(store.transaction(eq(grant), any())).thenAnswer(invocation -> ((Supplier<?>) invocation.getArgument(1)).get());
        when(store.beginRead(grant, "source", "search", fingerprint)).thenReturn(new EvidenceStore.ReadState("read-old", "COMPLETED", fingerprint, record));
        when(store.readMetadata(grant, "read-old")).thenReturn(metadata);
        assertThat(new EvidenceService(authority, store, reader).read("token", new EvidenceDtos.ReadRequest(ids, "source"))).isSameAs(record);
        verifyNoInteractions(reader);
        verify(authority, never()).knowledgeContextRequired(any());
        verify(store, never()).completeRead(any(), anyString(), anyString(), any(), any());
    }

    static final class Fixture {
        final RagflowClient ragflow = mock(RagflowClient.class);
        final RagflowDocumentRegistry registry = mock(RagflowDocumentRegistry.class);
        final EvidenceAuthority authority = mock(EvidenceAuthority.class);
        final ManagedSourceReader reader = new ManagedSourceReader(new SafeWebReader(), ragflow, registry, authority);
        Fixture(boolean context) {
            when(ragflow.datasets()).thenReturn(List.of("dataset"));
            when(registry.active("dataset", "document")).thenReturn(true);
            when(authority.knowledgeContextRequired(null)).thenReturn(context);
            when(ragflow.chunk("dataset", "document", "target")).thenReturn(object("id", "target", "doc_id", "document", "kb_id", "dataset", "content_with_weight", ORIGINAL));
            pages(ORIGINAL, NEIGHBOR);
        }
        void pages(String target, String neighbor) {
            when(ragflow.documentChunkPages(eq("dataset"), eq("document"), anyLong())).thenReturn(List.of(
                    KnowledgeDocumentWindowTest.page(2, List.of(KnowledgeDocumentWindowTest.row("target", target), KnowledgeDocumentWindowTest.row("neighbor", neighbor)))));
        }
    }
}
