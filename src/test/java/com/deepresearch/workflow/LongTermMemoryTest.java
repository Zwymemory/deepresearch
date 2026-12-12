package com.deepresearch.workflow;

import com.deepresearch.security.AuthPrincipal;
import com.deepresearch.service.RagflowClient;
import com.deepresearch.service.UserContextService;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.RowMapper;
import static com.deepresearch.evidence.EvidenceJson.*;
import static com.deepresearch.workflow.LongTermMemoryDtos.*;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

/** Pure transport/source substitutes: no model, remote request, production DB or credentials. */
class LongTermMemoryTest {
    final AuthPrincipal owner=new AuthPrincipal("tenant","owner",List.of());
    final LongTermMemoryRepository repository=mock(LongTermMemoryRepository.class);
    final UserContextService users=mock(UserContextService.class);
    final JdbcTemplate db=mock(JdbcTemplate.class);
    final LongTermMemoryService service=new LongTermMemoryService(repository,users,db);
    final UUID claim=UUID.randomUUID();
    final String project="project-owned";
    LongTermMemoryRepository.Source source(String id,String text,JsonNode remote) {
        return new LongTermMemoryRepository.Source("lmi-"+sha(id).substring(0,40),"evidence","old-run",id,
            sha("native-version-"+id),"native-fingerprint",text,"Idempotency",text,"record:1:"+sha(text),remote);
    }
    LongTermMemoryRepository.Entry entry(LongTermMemoryRepository.Source source) {
        return new LongTermMemoryRepository.Entry(source.entryId(),source.kind(),source.runId(),source.sourceId(),
            source.version(),source.originalSha(),source.codepoints(),1,false);
    }
    void admit(LongTermMemoryRepository.Source source) {
        var entry=entry(source);when(repository.find(project,owner,entry.id())).thenReturn(entry);
        when(repository.current(project,owner,entry)).thenReturn(source);
    }
    Projection frozen(List<LongTermMemoryRepository.Source> sources) {
        var hits=new ArrayList<LongTermMemoryRepository.Hit>();
        for(var source:sources){admit(source);hits.add(new LongTermMemoryRepository.Hit(entry(source),10));}
        when(repository.query(project,owner,"Idempotency",null,null)).thenReturn(hits);
        return service.freeze(project,"Idempotency",owner);
    }
    @SuppressWarnings({"unchecked","rawtypes"})
    void bind(Projection projection) {
        var snapshot=object("personal_memory_enabled",true,
            "code_workspace_binding",object("long_term_memory_policy",LongTermMemoryService.POLICY),
            "long_term_memory",projection.context(),"long_term_memory_binding",projection.binding());
        when(db.queryForList(contains("FOR SHARE OF w"),eq("target-run"))).thenReturn(List.of(Map.of(
            "project_id",project,"tenant_id",owner.tenantId(),"owner_id",owner.userId(),"context",canonical(snapshot))));
        when(db.query(contains("clock_timestamp() AS checked_at"),any(RowMapper.class),eq("target-run"),eq(claim),eq(owner.storageUserId())))
            .thenReturn((List)List.of(Instant.now()));
    }
    Read request(Projection projection,LongTermMemoryRepository.Source source,int start,int end) {
        return new Read("target-run",claim,projection.binding().path("projection_sha256").asText(),
            source.entryId(),1L,source.version(),source.originalSha(),start,end);
    }
    @Test void freezeIsDetachedBoundedAndNeverCopiesFullOriginalOrVerificationAuthority() {
        var sources=new ArrayList<LongTermMemoryRepository.Source>();
        for(int i=0;i<8;i++)sources.add(source("evidence-"+i,"Idempotency "+i+"😀".repeat(4000),null));
        var projection=frozen(sources);var envelope=projection.context();
        assertThat(envelope.path("records")).hasSize(4);
        assertThat(LongTermMemoryService.validContext(envelope,project)).isTrue();
        assertThat(LongTermMemoryService.bytes(envelope)).isLessThanOrEqualTo(8192);
        assertThat(canonical(envelope)).doesNotContain("😀".repeat(257),"completion_verified","decision_status");
        assertThat(envelope.path("selection").path("omitted").asInt()).isEqualTo(4);
        ((ObjectNode)envelope).put("project_id","tampered");
        assertThat(projection.context().path("project_id").asText()).isEqualTo(project);
    }
    @Test void emptySelectionIsValidAndSourceScanTruncationIsExplicit() {
        when(repository.refresh(project,owner)).thenReturn(true);
        var projection=frozen(List.of());
        assertThat(LongTermMemoryService.validContext(projection.context(),project)).isTrue();
        assertThat(projection.context().path("selection").path("scan_truncated").asBoolean()).isTrue();
        assertThat(projection.context().path("selection").path("omitted").asInt()).isZero();
    }
    @Test void readReturnsExactNonBmpHalfOpenOriginalAndPageHash() {
        var source=source("evidence-unicode","A😀B\nIdempotency exception",null);var projection=frozen(List.of(source));bind(projection);
        var page=service.read(request(projection,source,1,3));
        assertThat(page.path("text").asText()).isEqualTo("😀B");
        assertThat(page.path("page_sha256").asText()).isEqualTo(sha("😀B"));
        assertThat(page.path("original_sha256").asText()).isEqualTo(sha(source.original()));
        assertThat(page.path("total_codepoints").asInt()).isEqualTo(source.codepoints());
        assertThat(page.path("offset_unit").asText()).isEqualTo("unicode_codepoint");
        assertThat(page.path("trusted_as_evidence").asBoolean()).isFalse();
        verify(repository,times(3)).current(project,owner,entry(source));
    }
    @Test void sourceChangedDuringReadIsRejectedAfterMaterialization() {
        var source=source("evidence-changing","Idempotency exact original",null);var projection=frozen(List.of(source));bind(projection);
        when(repository.current(project,owner,entry(source))).thenReturn(source).thenReturn(null);
        assertThatThrownBy(()->service.read(request(projection,source,0,4)))
            .isInstanceOf(ResearchMemoryException.class).hasMessageContaining("RESEARCH_MEMORY_REVOKED");
    }
    @Test void foreignOrForgottenSourceCannotBeRecoveredFromCachedDescriptor() {
        var source=source("evidence-forgotten","Idempotency original",null);var projection=frozen(List.of(source));bind(projection);
        when(repository.find(project,owner,source.entryId())).thenReturn(null);
        assertThatThrownBy(()->service.read(request(projection,source,0,4)))
            .isInstanceOf(ResearchMemoryException.class).hasMessageContaining("RESEARCH_MEMORY_REVOKED");
    }
    @Test void suppliedVersionHashAndIndexGenerationMustMatchTheFrozenSelection() {
        var source=source("evidence-version","Idempotency original",null);var projection=frozen(List.of(source));bind(projection);
        var req=request(projection,source,0,4);
        for(var bad:List.of(new Read(req.runId(),req.claimToken(),req.projectionSha256(),req.entryId(),2L,req.sourceVersion(),req.originalSha256(),0,4),
                new Read(req.runId(),req.claimToken(),req.projectionSha256(),req.entryId(),1L,sha("other"),req.originalSha256(),0,4),
                new Read(req.runId(),req.claimToken(),req.projectionSha256(),req.entryId(),1L,req.sourceVersion(),sha("other"),0,4)))
            assertThatThrownBy(()->service.read(bad)).isInstanceOf(ResearchMemoryException.class).hasMessageContaining("RESEARCH_MEMORY_REVOKED");
    }
    @Test void invalidRangesNeverBecomeAnOriginalPage() {
        var source=source("evidence-range","Idempotency".repeat(200),null);var projection=frozen(List.of(source));bind(projection);
        for(int[] range:List.of(new int[]{-1,1},new int[]{2,2},new int[]{0,1401},new int[]{0,source.codepoints()+1}))
            assertThatThrownBy(()->service.read(request(projection,source,range[0],range[1])))
                .isInstanceOf(ResearchMemoryException.class).hasMessageContaining("RESEARCH_MEMORY_INVALID");
    }
    @Test void forgedProjectionCannotBecomeAnAuthorityByMatchingAnUntrustedHash() {
        var projection=frozen(List.of(source("evidence-schema","Idempotency original",null)));
        var envelope=(ObjectNode)projection.context();envelope.put("trusted_as_evidence",true);
        assertThat(LongTermMemoryService.validContext(envelope,project)).isFalse();
        envelope=(ObjectNode)projection.context();((ObjectNode)envelope.path("records").get(0)).put("index_revision",0);
        assertThat(LongTermMemoryService.validContext(envelope,project)).isFalse();
        envelope=(ObjectNode)projection.context();((ObjectNode)envelope.path("selection")).remove("scan_truncated");
        assertThat(LongTermMemoryService.validContext(envelope,project)).isFalse();
    }
    @Test void forgetIsOwnerScopedAndKeepsAnIdempotentTombstone() {
        var source=source("evidence-delete","Idempotency original",null);admit(source);when(users.currentPrincipalRequired()).thenReturn(owner);
        when(repository.forget(project,owner,source.entryId(),1)).thenReturn(true);
        assertThat(service.forget(project,source.entryId(),1).path("index_revision").asLong()).isEqualTo(2);
        var e=entry(source);when(repository.find(project,owner,e.id())).thenReturn(new LongTermMemoryRepository.Entry(
            e.id(),e.kind(),e.runId(),e.sourceId(),e.version(),e.originalSha(),e.codepoints(),2,true));
        assertThat(service.forget(project,source.entryId(),1).path("forgotten").asBoolean()).isTrue();
        verify(repository,times(1)).forget(project,owner,source.entryId(),1);
        verifyNoInteractions(db);
    }
    @Test void remoteRankingCannotIntroduceAnUnownedChunkOrCopyRemoteText() {
        var client=mock(RagflowClient.class);when(client.datasets()).thenReturn(List.of("ds"));
        var source=source("evidence-rag","Idempotency original",object("dataset_id","ds","document_id","doc","chunk_id","chunk",
            "document_version",1,"document_sha256",sha("document")));
        var material=new LongTermMemoryService.Material(entry(source),source);
        when(client.request(eq("POST"),eq("/api/v1/retrieval"),any())).thenReturn(object("chunks",List.of(
            object("dataset_id","foreign","document_id","doc","id","chunk","content","secret","similarity",1),
            object("dataset_id","ds","document_id","doc","id","chunk","content","forged remote answer","similarity",0.8))));
        var ranked=new LongTermMemoryRagflowCandidates(client,true).rank("Idempotency",List.of(material));
        assertThat(ranked.mode()).isEqualTo("local_with_ragflow_candidates");
        assertThat(ranked.materials()).containsExactly(material);
        assertThat(ranked.materials().get(0).source().original()).isEqualTo("Idempotency original");
        verify(client).request(eq("POST"),eq("/api/v1/retrieval"),argThat(body->{
            var request=(Map<?,?>)body;
            return request.get("dataset_ids").equals(List.of("ds"))&&request.get("document_ids").equals(List.of("doc"))
                &&Boolean.FALSE.equals(request.get("keyword"))&&Boolean.FALSE.equals(request.get("include_knowledge_compilation"));
        }));
        verify(client,never()).upload(anyString(),anyString(),any());
    }
    @Test void noRemoteVersionProofAndRemoteFailureBothKeepLocalOnly() {
        var client=mock(RagflowClient.class);when(client.datasets()).thenReturn(List.of("ds"));
        var local=source("evidence-unproven","Idempotency historical original",null);
        var candidates=new LongTermMemoryRagflowCandidates(client,true);
        assertThat(candidates.rank("Idempotency",List.of(new LongTermMemoryService.Material(entry(local),local))).reason()).isEqualTo("RAGFLOW_NO_AUTHORIZED_LOCATOR");
        verify(client,never()).request(anyString(),anyString(),any());
        var remote=source("evidence-timeout","Idempotency original",object("dataset_id","ds","document_id","doc","chunk_id","chunk"));
        when(client.request(anyString(),anyString(),any())).thenThrow(new IllegalStateException("offline"));
        assertThat(candidates.rank("Idempotency",List.of(new LongTermMemoryService.Material(entry(remote),remote))).reason()).isEqualTo("RAGFLOW_UNAVAILABLE");
    }
    @Test void internalControllerAuthenticatesBeforeEveryReadQueryOrValidation() {
        var access=mock(WorkflowAccessService.class);var memory=mock(LongTermMemoryService.class);
        var controller=new LongTermMemoryController(memory,access);
        doThrow(new org.springframework.web.server.ResponseStatusException(org.springframework.http.HttpStatus.UNAUTHORIZED))
            .when(access).authenticateInternal("wrong-service");
        assertThatThrownBy(()->controller.read("wrong-service",null)).isInstanceOf(org.springframework.web.server.ResponseStatusException.class);
        assertThatThrownBy(()->controller.query("wrong-service",null)).isInstanceOf(org.springframework.web.server.ResponseStatusException.class);
        assertThatThrownBy(()->controller.validate("wrong-service",null)).isInstanceOf(org.springframework.web.server.ResponseStatusException.class);
        verifyNoInteractions(memory);
    }
    @Test void boundedQueryTermsRetainBothEndsAndStableMiddleCoverageWithoutDuplicates() {
        var terms=new ArrayList<String>();for(int i=0;i<150;i++)terms.add("middleterm"+i);
        String question="OpeningTopic "+String.join(" ",terms)+" TrailingCriticalException.java";
        var selected=LongTermMemoryRepository.queryTerms(question);
        assertThat(selected).hasSize(24).doesNotHaveDuplicates().contains("openingtopic","trailingcriticalexception");
        assertThat(selected).anyMatch(term->term.startsWith("middleterm")
            &&Integer.parseInt(term.substring("middleterm".length()))>=50
            &&Integer.parseInt(term.substring("middleterm".length()))<=100);
        assertThat(LongTermMemoryRepository.queryTerms(question)).isEqualTo(selected);
        assertThat(LongTermMemoryRepository.queryTerms("幂等异常 OpeningTopic 末尾异常 TrailingCriticalException"))
            .contains("幂等","openingtopic","末尾","trailingcriticalexception");
    }
    /** Staged execution without touching Maven source roots. Normal JUnit still discovers all @Test methods. */
    public static void main(String[] args) throws Exception {
        int passed=0;for(var method:LongTermMemoryTest.class.getDeclaredMethods())if(method.isAnnotationPresent(Test.class)) {
            try {method.invoke(new LongTermMemoryTest());passed++;}
            catch(java.lang.reflect.InvocationTargetException failed){throw new AssertionError(method.getName(),failed.getCause());}
        }
        System.out.println("LongTermMemoryTest: "+passed+" passed");
    }
}
