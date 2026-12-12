package com.deepresearch.workflow;
import com.fasterxml.jackson.databind.JsonNode;
import org.junit.jupiter.api.Test;
import java.util.*;
import static com.deepresearch.evidence.EvidenceJson.*;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.Mockito.*;
import static org.mockito.ArgumentMatchers.*;

class MemoryOrganizationIT extends ConversationIT {
    @Test void mixedStatementsAreCheckedIndependentlyButStillRequireConfirmation() throws Exception {
        String owner=owner(),session=seed(owner,0),durable="我长期习惯先看结论。",temporary="接下来10分钟默认用英文。";
        String t=factSource(session,owner,temporary+"\n"+durable+"这道题怎么解？");
        propose(proposal("habit","临时语言",t,temporary),proposal("habit","说明结构",t,durable));
        var batch=organize(owner,session);assertThat(batch.path("candidates")).hasSize(1);
        assertThat(batch.path("candidates").get(0).path("content").asText()).isEqualTo(durable);
        assertThat(memories(owner)).isZero();assertThat(decide(owner,batch,batch.path("candidates").get(0),"confirm",null).status()).isEqualTo(200);
        assertThat(memories(owner)).isEqualTo(1);
    }
    JsonNode proposal(String category,String key,String turn,String quote){return object("category",category,"key",key,"turnId",turn,"quote",quote);}
    void propose(JsonNode... candidates){doReturn(new ConversationModel.Reply(canonical(object("candidates",List.of(candidates))),"controlled-deepseek",120L,80L,false)).when(model).proposeMemory(anyString(),anyString());}
    JsonNode organize(String owner,String session) throws Exception {
        var result=request("POST","/api/research/memory-organization",owner,null,object("sessionId",session));assertThat(result.status()).withFailMessage(result.body().toString()).isEqualTo(200);return result.body().path("batch");
    }
    Reply decide(String owner,JsonNode batch,JsonNode candidate,String action,JsonNode conflict) throws Exception {
        return request("POST","/api/research/memory-organization/"+batch.path("batchId").asText()+"/candidates/"+candidate.path("candidateId").asText(),owner,null,
            object("action",action,"expectedMemoryId",conflict==null?null:conflict.path("memory_id"),"expectedRevision",conflict==null?null:conflict.path("revision")));
    }
    JsonNode remember(String owner,String key,String content) throws Exception{return request("POST","/api/research/memories",owner,null,object("kind","preference","scope","user","key",key,"content",content)).body();}
    int memories(String owner){return db.queryForObject("SELECT count(*) FROM research_personal_memory WHERE owner_id=?",Integer.class,owner);}
    @Test void proposalsRequireConfirmationAndRepeatedOrganizationAndConfirmAreFree() throws Exception {
        String owner=owner(),session=seed(owner,0),q="我长期习惯用中文回答。";String t=factSource(session,owner,q);
        propose(proposal("habit","输出语言",t,q));var b=organize(owner,session);assertThat(b.path("status").asText()).isEqualTo("READY");assertThat(memories(owner)).isZero();
        var c=b.path("candidates").get(0);assertThat(c.path("review").asText()).isEqualTo("NEW");assertThat(organize(owner,session)).isEqualTo(b);verify(model,times(1)).proposeMemory(anyString(),anyString());
        var applied=decide(owner,b,c,"confirm",null);assertThat(applied.status()).isEqualTo(200);assertThat(memories(owner)).isEqualTo(1);
        assertThat(decide(owner,b,c,"confirm",null).status()).isEqualTo(200);assertThat(memories(owner)).isEqualTo(1);
        assertThat(request("GET","/api/research/memory-organization?sessionId="+session,owner,null,null).body()).isEqualTo(applied.body());
        assertThat(request("GET","/api/research/memory-organization?sessionId="+session,owner(),null,null).status()).isEqualTo(404);
        assertThat(decide(owner(),b,c,"confirm",null).status()).isEqualTo(404);
    }
    @Test void duplicatesMergeConflictsUseExactRevisionAndArchiveCannotResurrect() throws Exception {
        String owner=owner(),session=seed(owner,0),q="我长期习惯用中文回答。";var old=remember(owner,"输出语言",q);String t=factSource(session,owner,q);
        propose(proposal("habit","不同名字",t,q));var b=organize(owner,session);var c=b.path("candidates").get(0);assertThat(c.path("review").asText()).isEqualTo("DUPLICATE");
        assertThat(decide(owner,b,c,"confirm",old).status()).isEqualTo(200);assertThat(memories(owner)).isEqualTo(1);
        assertThat(db.queryForObject("SELECT revision FROM research_personal_memory WHERE memory_id=?",Long.class,old.path("memory_id").asText())).isEqualTo(1);
        String q2="以后我默认用英文回答。";String t2=factSource(session,owner,q2);propose(proposal("habit","输出语言",t2,q2));b=organize(owner,session);c=b.path("candidates").get(0);assertThat(c.path("review").asText()).isEqualTo("CONFLICT");
        assertThat(decide(owner,b,c,"confirm",null).status()).isEqualTo(409);
        request("PATCH","/api/research/memories/"+old.path("memory_id").asText(),owner,null,object("revision",1,"content","我平时用双语回答。"));
        assertThat(decide(owner,b,c,"confirm",old).status()).isEqualTo(409);
        var current=request("GET","/api/research/memories",owner,null,null).body().path("items").get(0);
        assertThat(decide(owner,b,c,"confirm",current).status()).isEqualTo(200);assertThat(memories(owner)).isEqualTo(1);
        request("DELETE","/api/research/memories/"+old.path("memory_id").asText()+"?revision=3",owner,null,null);
        String s2=seed(owner,0);String t3=factSource(s2,owner,q2);propose(proposal("habit","输出语言",t3,q2));b=organize(owner,s2);c=b.path("candidates").get(0);assertThat(c.path("review").asText()).isEqualTo("BLOCKED");
        assertThat(decide(owner,b,c,"confirm",c.path("conflict")).status()).isEqualTo(409);assertThat(decide(owner,b,c,"reject",null).status()).isEqualTo(200);
    }
    @Test void temporaryAndUnsupportedSourcesExcludedRejectedSourcesStayRejected() throws Exception {
        String owner=owner(),session=seed(owner,0),q="这次请用英文，我长期习惯不变。",keep="我的经验：下次发布前先验证回滚。";
        String t=factSource(session,owner,q),t2=factSource(session,owner,keep);
        propose(proposal("habit","语言",t,q),proposal("experience","发布",t2,keep),proposal("habit","假来源","fake","以后简短"));var b=organize(owner,session);
        assertThat(b.path("candidates")).hasSize(1);assertThat(b.path("excludedCount").asInt()).isEqualTo(1);var c=b.path("candidates").get(0);
        assertThat(c.path("kind").asText()).isEqualTo("decision");assertThat(decide(owner,b,c,"reject",null).status()).isEqualTo(200);
        factSource(session,owner,"换个话题：周末去散步。");b=organize(owner,session);assertThat(b.path("candidates").get(0).path("state").asText()).isEqualTo("REJECTED");assertThat(memories(owner)).isZero();
    }
    @Test void changedSourcePreventsPromotionAndProviderFailureNeverRetries() throws Exception {
        String owner=owner(),session=seed(owner,0),q="我平时习惯先看结论。",t=factSource(session,owner,q);propose(proposal("habit","结构",t,q));var b=organize(owner,session);var c=b.path("candidates").get(0);
        factSource(session,owner,"更正：不要保存上述习惯。");assertThat(decide(owner,b,c,"confirm",null).status()).isEqualTo(409);assertThat(memories(owner)).isZero();
        doThrow(new IllegalStateException("controlled-error")).when(model).proposeMemory(anyString(),anyString());b=organize(owner,session);assertThat(b.path("status").asText()).isEqualTo("FAILED");
        organize(owner,session);verify(model,times(2)).proposeMemory(anyString(),anyString());assertThat(memories(owner)).isZero();
    }
    @Test void concurrentOrganizationReservesOnlyOneModelCall() throws Exception {
        String owner=owner(),session=seed(owner,0),q="我长期习惯先看结论。",t=factSource(session,owner,q);
        var entered=new java.util.concurrent.CountDownLatch(1);var release=new java.util.concurrent.CountDownLatch(1);
        doAnswer(inv->{entered.countDown();assertThat(release.await(5,java.util.concurrent.TimeUnit.SECONDS)).isTrue();return new ConversationModel.Reply(canonical(object("candidates",List.of(proposal("habit","结构",t,q)))),"controlled",10L,10L,false);}).when(model).proposeMemory(anyString(),anyString());
        var pool=java.util.concurrent.Executors.newSingleThreadExecutor();
        try {
            var first=pool.submit(()->organize(owner,session));assertThat(entered.await(5,java.util.concurrent.TimeUnit.SECONDS)).isTrue();
            var second=organize(owner,session);assertThat(second.path("status").asText()).isEqualTo("RUNNING");release.countDown();
            var ready=first.get(5,java.util.concurrent.TimeUnit.SECONDS);assertThat(ready.path("batchId")).isEqualTo(second.path("batchId"));assertThat(ready.path("status").asText()).isEqualTo("READY");verify(model,times(1)).proposeMemory(anyString(),anyString());
        }finally{release.countDown();pool.shutdownNow();}
    }
    @Test void projectExperiencesRemainScopedAndForeignProjectsDenied() throws Exception {
        String owner=owner(),session=seed(owner,0),q="复盘经验：下次上线先验证回滚。",t=factSource(session,owner,q),project="project-"+UUID.randomUUID();
        db.update("INSERT INTO research_project(project_id,tenant_id,owner_id,session_id) VALUES (?,'chat-tenant',?,?)",project,owner,"isolated-"+UUID.randomUUID());
        propose(proposal("experience","发布复盘",t,q));var result=request("POST","/api/research/memory-organization",owner,null,object("sessionId",session,"projectId",project));
        assertThat(result.status()).isEqualTo(200);var b=result.body().path("batch");var c=b.path("candidates").get(0);assertThat(c.path("scope").asText()).isEqualTo("project");assertThat(decide(owner,b,c,"confirm",null).status()).isEqualTo(200);
        assertThat(request("GET","/api/research/memories",owner,null,null).body().path("items")).isEmpty();
        assertThat(request("GET","/api/research/memories?projectId="+project,owner,null,null).body().path("items")).hasSize(1);
        String other=owner(),otherSession=seed(other,0);assertThat(request("POST","/api/research/memory-organization",other,null,object("sessionId",otherSession,"projectId",project)).status()).isEqualTo(404);
    }
    @Test void expiredMemoryAndDifferentKindsCannotBeSilentlyRevivedOrConverted() throws Exception {
        String owner=owner(),session=seed(owner,0),q="我长期习惯先看结论。",t=factSource(session,owner,q);var old=remember(owner,"结构",q);
        db.update("UPDATE research_personal_memory SET expires_at=now()-interval '1 day' WHERE memory_id=?",old.path("memory_id").asText());propose(proposal("habit","结构",t,q));var b=organize(owner,session);var c=b.path("candidates").get(0);
        assertThat(c.path("review").asText()).isEqualTo("BLOCKED");assertThat(decide(owner,b,c,"confirm",c.path("conflict")).status()).isEqualTo(409);
        assertThat(decide(owner,b,c,"reject",null).status()).isEqualTo(200);
        assertThat(db.queryForObject("SELECT revision FROM research_personal_memory WHERE memory_id=?",Long.class,old.path("memory_id").asText())).isEqualTo(1);
    }
    @Test void truncatedOrUnknownResultIsRecordedOnceWithoutAnyPromotion() throws Exception {
        String owner=owner(),session=seed(owner,0),q="我长期习惯用中文。";factSource(session,owner,q);
        doReturn(new ConversationModel.Reply("{", "controlled",100L,100L,true)).when(model).proposeMemory(anyString(),anyString());var b=organize(owner,session);
        assertThat(b.path("status").asText()).isEqualTo("FAILED");assertThat(b.path("usage").path("modelCalls").asInt()).isEqualTo(1);assertThat(b.path("candidates")).isEmpty();organize(owner,session);verify(model,times(1)).proposeMemory(anyString(),anyString());assertThat(memories(owner)).isZero();
    }

    @Test void activeConversationBlocksOrganizationAndConfirmation() throws Exception {
        String owner=owner(),session=seed(owner,0),q="我平时习惯先看结论。",t=factSource(session,owner,q);propose(proposal("habit","结构",t,q));
        db.update("UPDATE light_conversation_session SET active_turn_id='pending-message' WHERE session_id=?",session);
        assertThat(request("POST","/api/research/memory-organization",owner,null,object("sessionId",session)).status()).isEqualTo(409);verify(model,never()).proposeMemory(anyString(),anyString());
        db.update("UPDATE light_conversation_session SET active_turn_id=NULL WHERE session_id=?",session);var b=organize(owner,session);var c=b.path("candidates").get(0);
        db.update("UPDATE light_conversation_session SET active_turn_id='pending-message' WHERE session_id=?",session);assertThat(decide(owner,b,c,"confirm",null).status()).isEqualTo(409);assertThat(memories(owner)).isZero();
    }

}
