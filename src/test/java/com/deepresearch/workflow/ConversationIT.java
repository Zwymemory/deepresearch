package com.deepresearch.workflow;

import com.deepresearch.security.JwtTokenService;
import com.fasterxml.jackson.databind.JsonNode;
import org.junit.jupiter.api.*;
import org.springframework.ai.vectorstore.VectorStore;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.web.server.LocalServerPort;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.*;
import org.springframework.test.annotation.DirtiesContext;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.testcontainers.containers.PostgreSQLContainer;
import org.testcontainers.junit.jupiter.*;
import org.testcontainers.utility.DockerImageName;
import java.net.URI;
import java.net.http.*;
import java.time.Duration;
import java.util.*;
import java.util.concurrent.*;
import static com.deepresearch.evidence.EvidenceJson.*;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.Mockito.*;
import static org.mockito.ArgumentMatchers.*;

/** Real JWT, HTTP and PostgreSQL. Models are mocked unless the loopback-only MLX check is explicitly enabled. */
@SpringBootTest(webEnvironment=SpringBootTest.WebEnvironment.RANDOM_PORT,properties={
    "deepresearch.workflow.enabled=true","deepresearch.agent.evidence.enabled=true",
    "deepresearch.memory.auto-save.scheduler-enabled=false","deepresearch.conversation.summary.background-enabled=false","spring.config.import=",
    "spring.autoconfigure.exclude=org.springframework.ai.vectorstore.pgvector.autoconfigure.PgVectorStoreAutoConfiguration",
    "spring.ai.openai.api-key=isolated-chat-key","spring.ai.zhipuai.api-key=isolated-embedding-key",
    "deepresearch.elasticsearch.url=http://127.0.0.1:1","server.shutdown=immediate"})
@ActiveProfiles("integration-test")
@Testcontainers
@DirtiesContext(classMode=DirtiesContext.ClassMode.AFTER_CLASS)
class ConversationIT {
    @Container static final PostgreSQLContainer<?> PG=new PostgreSQLContainer<>(DockerImageName.parse("pgvector/pgvector:pg16"))
        .withDatabaseName("deepresearch").withUsername("deepresearch").withPassword("deepresearch").withInitScript("init-workflow-role.sql");
    @DynamicPropertySource static void database(DynamicPropertyRegistry properties){properties.add("spring.datasource.url",PG::getJdbcUrl);properties.add("spring.datasource.username",PG::getUsername);properties.add("spring.datasource.password",PG::getPassword);}
    @Autowired JdbcTemplate db;
    @Autowired JwtTokenService tokens;
    @MockitoBean VectorStore vectorStore;
    @MockitoBean ConversationModel model;
    @MockitoBean IntentScorer intent;
    @MockitoBean ConversationSummaryModel summaryModel;
    @Autowired ConversationSummaries summaries;
    @Autowired ConversationFacts facts;
    @Autowired ConversationRecall recall;
    @LocalServerPort int port;
    final HttpClient http=HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
    record Reply(int status,JsonNode body){}
    @BeforeEach void provider(){when(model.answer(anyString(),anyString())).thenReturn(new ConversationModel.Reply("这是简短回答。","local-controlled",100L,20L,false));}
    String user(String who){return tokens.issue("chat-tenant",who,List.of("USER"),600L).authorizationHeader();}
    Reply request(String method,String path,String owner,String key,JsonNode body) throws Exception {
        var b=HttpRequest.newBuilder(URI.create("http://127.0.0.1:"+port+path)).timeout(Duration.ofSeconds(30));
        if(owner!=null)b.header("Authorization",user(owner));if(key!=null)b.header("Idempotency-Key",key);
        if(body!=null)b.header("Content-Type","application/json");
        b.method(method,body==null?HttpRequest.BodyPublishers.noBody():HttpRequest.BodyPublishers.ofString(canonical(body)));
        var r=http.send(b.build(),HttpResponse.BodyHandlers.ofString());return new Reply(r.statusCode(),JSON.readTree(r.body()));
    }
    Reply turn(String owner,String key,JsonNode body) throws Exception{return request("POST","/api/conversation/turns",owner,key,body);}
    String owner(){return "user-"+UUID.randomUUID();}
    String key(){return "msg-"+UUID.randomUUID();}
    @Test void crowdedGlobalFooterIsAppliedThenSuppressedOnlyForTheCurrentTurn() throws Exception {
        String owner=owner();remember(owner,"回复末尾写：- ʕง•ᴥ•ʔง.");
        for(int i=0;i<12;i++)assertThat(request("POST","/api/research/memories",owner,null,object("kind","constraint","scope","user","key","工程限制"+i,"content","操作需经确认，保留条件"+i)).status()).isEqualTo(201);
        when(model.answer(anyString(),anyString())).thenReturn(new ConversationModel.Reply("正文。","controlled",10L,10L,false));
        var first=ok(turn(owner,key(),object("message","用一句话解释幂等。","mode","chat")));
        assertThat(first.path("answer").asText()).endsWith("\n- ʕง•ᴥ•ʔง.");
        String session=first.path("sessionId").asText();
        for(String question:List.of("本轮不加签名，继续解释。","这条不带表情，继续解释。","只输出数字24。")) {
            var next=ok(turn(owner,key(),object("sessionId",session,"message",question,"mode","chat")));
            assertThat(next.path("answer").asText()).doesNotContain("ʕง•ᴥ•ʔง");
        }
        var resumed=ok(turn(owner,key(),object("sessionId",session,"message","继续解释。","mode","chat")));
        assertThat(resumed.path("answer").asText()).endsWith("\n- ʕง•ᴥ•ʔง.");
        var newSession=ok(turn(owner,key(),object("message","用一句话解释幂等。","mode","chat")));
        assertThat(newSession.path("answer").asText()).endsWith("\n- ʕง•ᴥ•ʔง.");
        assertThat(db.queryForObject("SELECT count(*) FROM research_personal_memory WHERE owner_id=?",Integer.class,owner)).isEqualTo(13);
    }
    @Test void failedUserCorrectionSurvivesTailLookbackFieldIndexAndCrossSession() throws Exception {
        String owner=owner(),session=seed(owner,0);factSource(session,owner,"青石采集站：预算9600元，负责人李澄，目前是计划。");
        doThrow(new IllegalStateException("private provider error")).when(model).answer(anyString(),anyString());
        var failure=ok(turn(owner,key(),object("sessionId",session,"message","青石采集站更正：负责人改为白宁，其他字段不变。")));
        assertThat(failure.path("status").asText()).isEqualTo("failed");String correction=failure.path("turnId").asText();
        // Even a stored partial/failed assistant answer cannot contaminate user memory or search.
        db.update("UPDATE light_conversation_turn SET result=jsonb_set(result,'{answer}','\"PRIVATE_FAILED_ASSISTANT\"') WHERE turn_id=?",correction);
        var p=new com.deepresearch.security.AuthPrincipal("chat-tenant",owner,List.of("USER"));
        assertThat(summaries.history(p,session,"青石采集站负责人").toString()).contains("白宁").doesNotContain("PRIVATE_FAILED_ASSISTANT");
        append(session,owner,30,35);
        assertThat(summaries.history(p,session,"青石采集站负责人").path("lookback").toString()).contains("白宁").doesNotContain("PRIVATE_FAILED_ASSISTANT");
        when(summaryModel.summarize(any())).thenAnswer(inv->{JsonNode in=inv.getArgument(0);var delta=JSON.createArrayNode();
            for(var m:in.path("messages"))if(m.path("turnId").asText().equals(correction)){assertThat(m.path("answer").asText()).isEmpty();delta.add(patch("青石采集站","负责人","白宁","plan",m));}
            return new ConversationSummaryModel.Reply(object("overview","保存用户更正，未核验。","items",List.of(),"factUpdates",delta),"controlled",10L,10L);});
        drain(session,owner);assertThat(facts.view(p,session).toString()).contains("白宁");
        var material=recall.material(p,session,"青石采集站负责人");assertThat(material.toString()).contains("白宁").doesNotContain("PRIVATE_FAILED_ASSISTANT");
        assertThat(recall.search(p,"PRIVATE_FAILED_ASSISTANT",null,5).path("items")).isEmpty();
        assertThat(request("GET","/api/conversation/sessions/"+session+"/facts",owner(),null,null).status()).isEqualTo(404);
        db.update("UPDATE light_conversation_turn SET message='原话已撤回。' WHERE turn_id=?",correction);
        assertThat(facts.view(p,session).path("fieldCount").asInt()).isZero();
    }
    @Test void formattingColonsDoNotDetachSelectedDossierAndSameNamesRequireChoice() throws Exception {
        String owner=owner(),source=seed(owner,0);factSource(source,owner,"虚构工程“云帆档案站”：预算7400元，月费260元，周期12个月。");
        var captured=new java.util.concurrent.atomic.AtomicReference<JsonNode>();
        when(model.answer(anyString(),anyString())).thenAnswer(inv->{captured.set(JSON.readTree((String)inv.getArgument(1)));return new ConversationModel.Reply("依据旧档案。","controlled",10L,10L,false);});
        var first=ok(turn(owner,key(),object("message","上次云帆档案站预算是什么？","recallSessionId",source,"mode","followup")));
        String current=first.path("sessionId").asText();
        for(String question:List.of("那它的月费和周期分别是多少？只输出JSON：monthly、months。","继续它的月费，format: JSON")) {
            var next=ok(turn(owner,key(),object("sessionId",current,"message",question,"mode","followup")));
            assertThat(next.path("context").path("crossSessionMemory").path("sourceSessionId").asText()).isEqualTo(source);
            assertThat(captured.get().path("cross_session_memory").toString()).contains("260元","12个月");
        }
        var detour=ok(turn(owner,key(),object("sessionId",current,"message","换个话题：解释Java接口。","mode","chat")));
        assertThat(detour.path("context").path("crossSessionMemory").path("status").asText()).isEqualTo("NOT_REQUESTED");
        String duplicate=seed(owner,0);factSource(duplicate,owner,"另一个独立方案也叫云帆档案站：预算10500元，与此前方案无关。");
        clearInvocations(model);var choice=ok(turn(owner,key(),object("message","上次云帆档案站预算是什么？","historyRecall",true,"mode","followup")));
        assertThat(choice.path("status").asText()).isEqualTo("clarification_required");
        assertThat(choice.path("context").path("crossSessionMemory").path("candidates").toString()).contains(source,duplicate);
        verifyNoInteractions(model);
    }
    @Test void invalidNarrativeUsesExactExcerptsWhileValidFieldUpdatesStillPublish() {
        String owner=owner(),session=seed(owner,0);String id=factSource(session,owner,"天湖笔记站：预算3200元，目前只是计划。");append(session,owner,30,24);
        when(summaryModel.summarize(any())).thenAnswer(inv->{JsonNode in=inv.getArgument(0);var delta=JSON.createArrayNode();for(var m:in.path("messages"))if(m.path("turnId").asText().equals(id))delta.add(patch("天湖笔记站","预算","3200元","plan",m));
            return new ConversationSummaryModel.Reply(object("format_version",4,"overview","模型不合规。","items",List.of(object("kind","plan","text","错误模型数字999999元。","turnIds",List.of(id))),"factUpdates",delta),"controlled",30L,20L);});
        var p=new com.deepresearch.security.AuthPrincipal("chat-tenant",owner,List.of("USER"));summaries.schedule(p,session);summaries.runJob(queuedJob(session));
        var view=summaries.view(p,session);assertThat(view.path("status").asText()).isEqualTo("ready");assertThat(view.path("summaryMode").asText()).isEqualTo("source_excerpt");
        assertThat(view.path("text").asText()).contains("原文摘录").doesNotContain("999999");assertThat(facts.view(p,session).toString()).contains("3200元");
        verify(summaryModel,times(1)).summarize(any());
    }
    @Test void unavailableFirstSummaryExposesSafeExcerptsWithoutClaimingCoverageOrRetrying() {
        String owner=owner(),session=seed(owner,25);var p=new com.deepresearch.security.AuthPrincipal("chat-tenant",owner,List.of("USER"));
        doThrow(new IllegalStateException("private provider details")).when(summaryModel).summarize(any());
        summaries.schedule(p,session);summaries.runJob(queuedJob(session));var view=summaries.view(p,session);
        assertThat(view.path("status").asText()).isEqualTo("failed");assertThat(view.path("coveredTurns").asInt()).isZero();assertThat(view.path("text").asText()).contains("原文摘录").doesNotContain("private provider");
        assertThat(view.path("summaryMode").asText()).isEqualTo("source_excerpt");summaries.schedule(p,session);verify(summaryModel,times(1)).summarize(any());
        db.update("UPDATE light_conversation_turn SET message='changed',result=jsonb_set(result,'{answer}','\"changed\"') WHERE session_id=?",session);
        assertThat(summaries.view(p,session).path("text").asText()).isEmpty();
    }
    String seed(String owner,int count) {
        String id="conv-"+UUID.randomUUID();db.update("INSERT INTO light_conversation_session(session_id,tenant_id,owner_id) VALUES (?,'chat-tenant',?)",id,owner);
        append(id,owner,0,count);return id;
    }
    void append(String session,String owner,int from,int count) {
        for(int i=from;i<from+count;i++) {
            String id="turn-"+UUID.randomUUID();
            String q=i==0?"记住项目代号ORCHID，旧预算800元；目标是完成学习计划。":i==11?"更正：预算改为1200元，禁止自动发送邮件。":i==15?"练习题：已知x+7=15，求x。":"学习记录第"+i+"轮。"+"补充背景资料，结论仍待验证。".repeat(14);
            String a="这是固定的本地验收记录，不是模型推理。".repeat(8);
            var result=object("sessionId",session,"turnId",id,"message",q,"route","chat","status","completed","answer",a,
                "model","fixture-no-model","answer_presentation",com.deepresearch.evidence.AnswerPresentation.empty(),"usage",object("modelCalls",0,"inputTokens",0,"outputTokens",0),
                "context",object("reusedTurns",0,"sourceRunId",null,"sources",List.of()),"createdAt",java.time.Instant.now().toString(),"errorCode",null);
            db.update("INSERT INTO light_conversation_turn(turn_id,session_id,tenant_id,owner_id,idempotency_key,request_hash,message,status,result,completed_at) VALUES (?,?,'chat-tenant',?,?,?,?,'completed',?::jsonb,clock_timestamp())",id,session,owner,key(),sha(q),q,canonical(result));
        }
    }
    JsonNode controlledSummary(JsonNode input) {
        var items=JSON.createArrayNode();for(var item:input.path("previousSummary").path("items"))items.add(item);
        for(var m:input.path("messages"))if(m.path("question").asText().matches("(?s).*(记住|更正|练习题).*"))
            items.add(object("kind",m.path("question").asText().contains("更正")?"correction":"fact","text",m.path("question"),"turnIds",List.of(m.path("turnId").asText())));
        return object("overview","历史整理，未验证事项仍待验证。","items",items);
    }
    void localSummarizer() {
        when(summaryModel.summarize(any())).thenAnswer(inv->new ConversationSummaryModel.Reply(controlledSummary(inv.getArgument(0)),"controlled-local-qwen",300L,100L));
    }
    String queuedJob(String session){return db.queryForObject("SELECT summary_id FROM light_conversation_summary WHERE session_id=? AND status='queued'",String.class,session);}
    String factSource(String session,String owner,String question) {
        String id="turn-"+UUID.randomUUID();var r=object("answer","受控原文，不是模型生成。","answer_presentation",com.deepresearch.evidence.AnswerPresentation.empty());
        db.update("INSERT INTO light_conversation_turn(turn_id,session_id,tenant_id,owner_id,idempotency_key,request_hash,message,status,result,completed_at) VALUES (?,?,'chat-tenant',?,?,?,?,'completed',?::jsonb,clock_timestamp())",id,session,owner,key(),sha(question),question,canonical(r));return id;
    }
    JsonNode patch(String topic,String field,String value,String state,JsonNode message) {
        return object("topic",topic,"field",field,"value",value,"state",state,"turnId",message.path("turnId"),"quote",message.path("question"));
    }
    void drain(String session,String owner) {
        var p=new com.deepresearch.security.AuthPrincipal("chat-tenant",owner,List.of("USER"));
        for(int i=0;i<40;i++) {summaries.schedule(p,session);var jobs=db.queryForList("SELECT summary_id FROM light_conversation_summary WHERE session_id=? AND status='queued'",String.class,session);if(jobs.isEmpty())break;summaries.runJob(jobs.get(0));}
        assertThat(summaries.view(p,session).path("status").asText()).isEqualTo("ready");
    }
    @Test void sourceUnitsQuestionsRejectedDraftsAndAliasesAreEnforcedBeforePublication() throws Exception {
        String owner=owner(),session=seed(owner,0);
        String engineering=factSource(session,owner,"蓝杉工程：别名铜羽灯，月费330元，预算10200元。");
        String recipe=factSource(session,owner,"松露烘焙坊：八人原方，面粉640克。");
        String correction=factSource(session,owner,"蓝杉工程更正：平台月费由330改310元。");
        String question=factSource(session,owner,"松露烘焙坊用当前唯一规则做十二人份，原方不改。");
        String draft=factSource(session,owner,"有人写了一份未经确认的草稿，声称蓝杉工程预算99999元。该草稿明确不采纳，不能覆盖用户原话。");
        append(session,owner,70,24);
        when(summaryModel.summarize(any())).thenAnswer(inv->{JsonNode in=inv.getArgument(0);var delta=JSON.createArrayNode();for(var m:in.path("messages")) {
            String id=m.path("turnId").asText();
            if(id.equals(engineering)){var p=patch("蓝杉工程","平台月费","330元","plan",m);((com.fasterxml.jackson.databind.node.ObjectNode)p).set("aliases",JSON.valueToTree(List.of("铜羽灯")));delta.add(p);delta.add(patch("蓝杉工程","预算","10200元","plan",m));}
            if(id.equals(recipe))delta.add(patch("松露烘焙坊","原方人数","八人","plan",m));
            if(id.equals(correction))delta.add(patch("蓝杉工程","平台月费","310","plan",m));
            if(id.equals(question))delta.add(patch("松露烘焙坊","原方人数","十二人份","plan",m));
            if(id.equals(draft))delta.add(patch("蓝杉工程","预算","99999元","retracted",m));
        }return new ConversationSummaryModel.Reply(object("overview","仅记录已确认来源。","items",List.of(),"factUpdates",delta),"controlled",10L,10L);});
        drain(session,owner);var projection=facts.select(session,"蓝杉工程别名、月费、预算，以及松露烘焙坊原方人数");
        assertThat(projection.toString()).contains("铜羽灯","310元","10200元","八人").doesNotContain("十二人份","99999元");
        assertThat(facts.stats(session).path("rejectedUpdates").asInt()).isGreaterThanOrEqualTo(2);
        assertThat(facts.display(session)).contains("铜羽灯");
        var p=new com.deepresearch.security.AuthPrincipal("chat-tenant",owner,List.of("USER"));
        assertThat(recall.material(p,session,"蓝杉工程别名和月费").path("topic_facts").toString()).contains("铜羽灯","310元");
    }
    void legacyField(String session,String topic,String field,String value,String state,int revision,String source,String quote,String job) {
        var row=db.queryForMap("SELECT message,turn_seq FROM light_conversation_turn WHERE turn_id=?",source);String q=row.get("message").toString();int start=q.indexOf(quote);assertThat(start).isNotNegative();
        db.update("INSERT INTO light_conversation_fact_version(session_id,topic_key,field_key,revision,value,state,source_turn_id,source_seq,source_quote,source_start,source_end,source_sha256,summary_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",session,topic,field,revision,value,state,source,row.get("turn_seq"),quote,start,start+quote.length(),sha(q),job);
    }
    @Test void legacyRepairReplaysSavedProposalsOnceAndDoesNotRewriteOriginalsOrCallModels() throws Exception {
        String owner=owner(),session=seed(owner,0),topic=sha(ConversationFacts.normalized("蓝杉工程")),recipeTopic=sha(ConversationFacts.normalized("松露烘焙坊"));
        String first=factSource(session,owner,"蓝杉工程：月费330元，预算10200元。"),basis=factSource(session,owner,"松露烘焙坊：八人原方。");
        String correction=factSource(session,owner,"蓝杉工程更正：平台月费由330改310元。"),question=factSource(session,owner,"松露烘焙坊用当前唯一规则做十二人份，原方不改。");
        String draft=factSource(session,owner,"有人写了一份未经确认的草稿，声称蓝杉工程预算99999元。该草稿明确不采纳，不能覆盖用户原话。");
        var messages=JSON.createArrayNode();for(var row:db.queryForList("SELECT turn_id,message FROM light_conversation_turn WHERE session_id=? ORDER BY turn_seq",session))messages.add(object("turnId",row.get("turn_id"),"question",row.get("message")));
        var delta=JSON.createArrayNode();for(var m:messages){String id=m.path("turnId").asText();if(id.equals(correction))delta.add(patch("蓝杉工程","平台月费","310","plan",m));if(id.equals(question))delta.add(patch("松露烘焙坊","原方人数","十二人份","plan",m));if(id.equals(draft))delta.add(patch("蓝杉工程","预算","99999元","retracted",m));}
        String job="cs-"+UUID.randomUUID();db.update("INSERT INTO light_conversation_summary(summary_id,session_id,revision,status,covered_through,covered_turns,source_turn_ids,source_fingerprint,input,document,fact_proposal) VALUES (?,?,1,'ready',100,5,'[]'::jsonb,?,?::jsonb,'{}'::jsonb,?::jsonb)",job,session,"0".repeat(32),canonical(object("messages",messages)),canonical(delta));
        db.update("INSERT INTO light_conversation_topic(session_id,topic_key,name,aliases) VALUES (?,?,?,'[]'::jsonb),(?,?,?,'[]'::jsonb)",session,topic,"蓝杉工程",session,recipeTopic,"松露烘焙坊");
        legacyField(session,topic,"平台月费","330元","plan",1,first,"月费330元",job);legacyField(session,topic,"预算","10200元","plan",1,first,"预算10200元",job);
        legacyField(session,topic,"预算","99999元","retracted",2,draft,"预算99999元",job);legacyField(session,recipeTopic,"原方人数","八人","plan",1,basis,"八人原方",job);legacyField(session,recipeTopic,"原方人数","十二人份","plan",2,question,"做十二人份",job);
        var originals=db.queryForList("SELECT message,result::text FROM light_conversation_turn WHERE session_id=? ORDER BY turn_seq",session);clearInvocations(model,summaryModel);
        var view=facts.select(session,"蓝杉工程月费、预算与松露烘焙坊原方人数");assertThat(view.toString()).contains("310元","10200元","八人").doesNotContain("99999元","十二人份");
        Integer count=db.queryForObject("SELECT count(*) FROM light_conversation_fact_version WHERE session_id=?",Integer.class,session);facts.select(session,"蓝杉工程预算");assertThat(db.queryForObject("SELECT count(*) FROM light_conversation_fact_version WHERE session_id=?",Integer.class,session)).isEqualTo(count);
        assertThat(db.queryForObject("SELECT fact_policy_version FROM light_conversation_summary WHERE summary_id=?",Integer.class,job)).isEqualTo(2);
        assertThat(db.queryForList("SELECT message,result::text FROM light_conversation_turn WHERE session_id=? ORDER BY turn_seq",session)).isEqualTo(originals);verifyNoInteractions(model,summaryModel);
        assertThat(request("GET","/api/conversation/sessions/"+session+"/facts",owner(),null,null).status()).isEqualTo(404);
        // A subsequently edited source still revokes the current value; repair cannot resurrect it.
        db.update("UPDATE light_conversation_turn SET message='撤回原话' WHERE turn_id=?",correction);
        assertThat(facts.select(session,"蓝杉工程月费").toString()).doesNotContain("310元","330元");
    }
    @Test void fieldVersionsSurviveEmptySummariesAndMultiTopicRecallUsesIndependentLatestValues() throws Exception {
        String owner=owner(),session=seed(owner,0);
        factSource(session,owner,"云岚项目：预算9900元，计划Java端口8188。");
        factSource(session,owner,"栖岸活动：预算3200元。");append(session,owner,30,24);
        when(summaryModel.summarize(any())).thenAnswer(inv->{JsonNode input=inv.getArgument(0);var delta=JSON.createArrayNode();
            for(var m:input.path("messages")) {String q=m.path("question").asText();
                if(q.startsWith("云岚项目：")){delta.add(patch("云岚项目","预算","9900元","plan",m));delta.add(patch("云岚项目","计划Java端口","8188","plan",m));}
                if(q.startsWith("栖岸活动："))delta.add(patch("栖岸活动","预算","3200元","plan",m));
                if(q.startsWith("云岚项目更正")){delta.add(patch("云岚项目","总预算","11600元","plan",m));delta.add(patch("云岚项目","计划Java端口","其余不变","plan",m));}
                if(q.startsWith("假设云岚"))delta.add(patch("云岚项目","预算","13800元","hypothesis",m));
            }
            return new ConversationSummaryModel.Reply(object("overview","摘要可不再包含这些字段。","items",List.of(),"factUpdates",delta),"controlled-cloud",50L,30L);});
        drain(session,owner);factSource(session,owner,"云岚项目更正：总预算改为11600元，其余不变。");factSource(session,owner,"假设云岚项目预算13800元，只是反例，不是新的决定。");append(session,owner,60,60);drain(session,owner);
        var view=ok(request("GET","/api/conversation/sessions/"+session+"/facts",owner,null,null));
        assertThat(view.path("topicCount").asInt()).isEqualTo(2);assertThat(view.path("fieldCount").asInt()).isEqualTo(3);assertThat(view.path("trusted_as_evidence").asBoolean()).isFalse();
        var cloud=java.util.stream.StreamSupport.stream(view.path("topics").spliterator(),false).filter(t->t.path("name").asText().equals("云岚项目")).findFirst().orElseThrow();
        var versions=ok(request("GET","/api/conversation/sessions/"+session+"/facts/"+cloud.path("topicId").asText()+"/history?field="+java.net.URLEncoder.encode("预算",java.nio.charset.StandardCharsets.UTF_8),owner,null,null));
        assertThat(versions.path("items")).hasSize(2);assertThat(versions.path("items").get(0).path("revision").asInt()).isEqualTo(2);
        assertThat(versions.path("items").get(0).path("value").asText()).isEqualTo("11600元");assertThat(versions.path("items").get(1).path("value").asText()).isEqualTo("9900元");
        assertThat(versions.path("items").get(0).path("source").path("quote").asText()).contains("改为11600元");
        // A row produced by an older release is auditable but cannot replace a
        // number with an inheritance marker after upgrade.
        var legacy=db.queryForMap("SELECT turn_id,turn_seq,message FROM light_conversation_turn WHERE session_id=? AND message LIKE '云岚项目更正%'",session);
        String legacyMessage=legacy.get("message").toString(),job=db.queryForObject("SELECT summary_id FROM light_conversation_summary WHERE session_id=? ORDER BY revision DESC LIMIT 1",String.class,session);
        db.update("INSERT INTO light_conversation_fact_version(session_id,topic_key,field_key,revision,value,state,source_turn_id,source_seq,source_quote,source_start,source_end,source_sha256,summary_id) VALUES (?,?,?,2,'其余不变','plan',?,?,?,0,?,?,?)",session,cloud.path("topicId").asText(),"计划java端口",legacy.get("turn_id"),legacy.get("turn_seq"),legacyMessage,legacyMessage.length(),sha(legacyMessage),job);
        assertThat(facts.select(session,"栖岸活动预算，并单独回忆计划Java端口").path("topics")).hasSize(2);
        assertThat(facts.sources(session,facts.select(session,"云岚项目预算"),"预算",Long.MAX_VALUE).toString()).contains("9900元","8188");
        when(model.answer(anyString(),anyString())).thenAnswer(inv->{var input=JSON.readTree((String)inv.getArgument(1));var selected=input.path("topic_facts").path("topics");
            assertThat(selected).hasSize(2);assertThat(selected.toString()).contains("11600元","3200元","8188").doesNotContain("9900元");
            return new ConversationModel.Reply("两主题的预算分别为11600元、3200元。","controlled-cloud",100L,20L,false);});
        var response=ok(turn(owner,key(),object("sessionId",session,"message","分别回忆云岚项目和栖岸活动的预算与计划端口，不联网。","mode","followup")));
        assertThat(response.path("context").path("topicMemory").path("topics").asInt()).isEqualTo(2);assertThat(response.path("usage").path("modelCalls").asInt()).isEqualTo(1);
        assertThat(request("GET","/api/conversation/sessions/"+session+"/facts",owner(),null,null).status()).isEqualTo(404);
        assertThat(request("GET","/api/conversation/sessions/"+session+"/facts/"+cloud.path("topicId").asText()+"/history?field=budget",owner(),null,null).status()).isEqualTo(404);
    }
    @Test void crossSessionSearchFindsOldUserSourcesAndReturnsAmbiguityWithoutAModel() throws Exception {
        String owner=owner(),a=seed(owner,0),b=seed(owner,0);factSource(a,owner,"白鹭迁移方案：预算9180元，负责人时宁，禁止自动发邮件。");factSource(b,owner,"白鹭迁移方案：另一个独立实验，预算3600元，负责人岑洛。");
        var candidates=ok(request("GET","/api/conversation/history-search?q="+java.net.URLEncoder.encode("上次白鹭迁移方案",java.nio.charset.StandardCharsets.UTF_8),owner,null,null));assertThat(candidates.path("items")).hasSize(2);
        var noCharge=ok(turn(owner,key(),object("message","上次白鹭迁移方案预算是多少？","mode","followup")));
        assertThat(noCharge.path("status").asText()).isEqualTo("clarification_required");assertThat(noCharge.path("usage").path("modelCalls").asInt()).isZero();assertThat(noCharge.path("context").path("crossSessionMemory").path("candidates")).hasSize(2);verifyNoInteractions(model);
        when(model.answer(anyString(),anyString())).thenAnswer(inv->{var input=JSON.readTree((String)inv.getArgument(1));assertThat(input.path("cross_session_memory").toString()).contains("9180","时宁").doesNotContain("3600","岑洛");return new ConversationModel.Reply("白鹭迁移方案预算9180元，负责人时宁。","controlled-cloud",100L,30L,false);});
        String chosenKey=key();var body=object("message","上次白鹭迁移方案预算是多少？","mode","followup","sessionId",noCharge.path("sessionId"),"recallSessionId",a,"historyRecall",true);
        var answer=ok(turn(owner,chosenKey,body));assertThat(answer.path("status").asText()).isEqualTo("completed");assertThat(answer.path("sessionId").asText()).isNotEqualTo(a);assertThat(answer.path("context").path("crossSessionMemory").path("sourceSessionId").asText()).isEqualTo(a);
        assertThat(ok(turn(owner,chosenKey,body))).isEqualTo(answer);verify(model,times(1)).answer(anyString(),anyString());
        assertThat(turn(owner,chosenKey,object("message",body.path("message"),"mode","followup","sessionId",noCharge.path("sessionId"),"recallSessionId",b,"historyRecall",true)).status()).isEqualTo(409);
    }
    @Test void normalNewQuestionsDoNotReadOldSessionsAndDisabledRecallIsNotInjected() throws Exception {
        String owner=owner(),old=seed(owner,0);factSource(old,owner,"风铃工程：预算7760元，负责人林杉。");
        when(model.answer(anyString(),anyString())).thenAnswer(inv->{var input=JSON.readTree((String)inv.getArgument(1));assertThat(input.path("cross_session_memory").isNull()).isTrue();assertThat(input.toString()).doesNotContain("7760","林杉");return new ConversationModel.Reply("事务是一组一起提交或回滚的操作。","controlled-cloud",50L,20L,false);});
        var plain=ok(turn(owner,key(),object("message","请用一句话解释事务","mode","chat")));assertThat(plain.path("context").path("crossSessionMemory").path("status").asText()).isEqualTo("NOT_REQUESTED");
        var disabled=ok(turn(owner,key(),object("message","上次风铃工程预算是多少","mode","chat","historyRecall",false)));assertThat(disabled.path("context").path("crossSessionMemory").path("status").asText()).isEqualTo("DISABLED");
        assertThat(turn(owner,key(),object("message","上次风铃工程预算是多少","historyRecall",false,"recallSessionId",old)).status()).isEqualTo(400);
        var denied=ok(turn(owner,key(),object("message","不要参考旧对话，用一句话解释事务。","mode","chat")));assertThat(denied.path("context").path("crossSessionMemory").path("status").asText()).isEqualTo("DISABLED");
    }
    @Test void crossSessionRecallUsesFreshFieldsSurvivesRestoreAndStopsPublishingWhenSourceChanges() throws Exception {
        String owner=owner(),source=seed(owner,0);factSource(source,owner,"棠湾工程：预算7130元，Java端口8244。");factSource(source,owner,"棠湾工程更正：预算改为8640元，其余不变。");append(source,owner,50,24);
        when(summaryModel.summarize(any())).thenAnswer(inv->{JsonNode in=inv.getArgument(0);var delta=JSON.createArrayNode();for(var m:in.path("messages")){String q=m.path("question").asText();if(q.startsWith("棠湾工程："))delta.add(patch("棠湾工程","预算","7130元","plan",m));if(q.startsWith("棠湾工程更正"))delta.add(patch("棠湾工程","预算","8640元","plan",m));}return new ConversationSummaryModel.Reply(object("overview","独立字段。","items",List.of(),"factUpdates",delta),"controlled-cloud",40L,30L);});drain(source,owner);
        when(model.answer(anyString(),anyString())).thenAnswer(inv->{var input=JSON.readTree((String)inv.getArgument(1));assertThat(input.path("cross_session_memory").path("topic_facts").toString()).contains("8640元").doesNotContain("7130元");return new ConversationModel.Reply("预算8640元，端口8244。","controlled-cloud",100L,30L,false);});
        var first=ok(turn(owner,key(),object("message","上次棠湾工程最后的预算和端口是什么？","mode","followup")));String sid=first.path("sessionId").asText();assertThat(first.path("status").asText()).isEqualTo("completed");
        assertThat(ok(request("GET","/api/conversation/sessions/"+sid,owner,null,null)).path("turns").get(0).path("context").path("crossSessionMemory").path("sourceSessionId").asText()).isEqualTo(source);
        var follow=ok(turn(owner,key(),object("sessionId",sid,"message","那它的预算还有多少？","mode","followup")));assertThat(follow.path("context").path("crossSessionMemory").path("status").asText()).isEqualTo("USED");
        doAnswer(inv->{db.update("UPDATE light_conversation_turn SET message='棠湾工程：来源已变更，不能再引用旧值。' WHERE session_id=? AND message LIKE '棠湾工程更正%'",source);return new ConversationModel.Reply("旧值8640元。","controlled-cloud",100L,20L,false);}).when(model).answer(anyString(),anyString());
        var changed=ok(turn(owner,key(),object("message","上次棠湾工程预算","recallSessionId",source,"mode","followup")));assertThat(changed.path("status").asText()).isEqualTo("failed");assertThat(changed.path("errorCode").asText()).isEqualTo("CONVERSATION_RECALL_CHANGED");assertThat(changed.path("answer").asText()).doesNotContain("8640");assertThat(changed.path("usage").path("modelCalls").asInt()).isEqualTo(1);
    }
    @Test void crossSessionSearchCanFindAssistantProposalsWithoutTreatingThemAsVerifiedFacts() throws Exception {
        String owner=owner(),source=seed(owner,0);String id=factSource(source,owner,"如何保留一个任务的执行进度？");
        var proposal=object("answer","候选方案是WalrusJournal日志，本方案未做实现或验证。","answer_presentation",com.deepresearch.evidence.AnswerPresentation.empty());db.update("UPDATE light_conversation_turn SET result=?::jsonb WHERE turn_id=?",canonical(proposal),id);
        var result=ok(request("GET","/api/conversation/history-search?q=WalrusJournal",owner,null,null));assertThat(result.path("items")).hasSize(1);
        var captured=new java.util.concurrent.atomic.AtomicReference<JsonNode>();when(model.answer(anyString(),anyString())).thenAnswer(inv->{captured.set(JSON.readTree((String)inv.getArgument(1)));return new ConversationModel.Reply("上次只是WalrusJournal候选方案，未实现或验证。","controlled-cloud",40L,30L,false);});
        var answer=ok(turn(owner,key(),object("message","上次WalrusJournal方案是否已验证？","recallSessionId",source,"mode","followup")));assertThat(answer.path("status").asText()).isEqualTo("completed");assertThat(captured.get().path("cross_session_memory").path("historical_answers").toString()).contains("WalrusJournal","未做实现或验证");assertThat(captured.get().path("cross_session_memory").path("trusted_as_evidence").asBoolean()).isFalse();
    }
    @Test void recallNeverCrossesOwnersOrTenantsAndCanFindSourcesBeforeHundredsOfNewerSessions() throws Exception {
        String owner=owner(),old=seed(owner,0);factSource(old,owner,"孤鹤档案方案：唯一暗号南漪，预算7390元。");
        for(int i=0;i<105;i++){String newer=seed(owner,0);factSource(newer,owner,"无关主题记录"+i+"，讨论旅行或做饭。");}
        var result=ok(request("GET","/api/conversation/history-search?q="+java.net.URLEncoder.encode("孤鹤档案",java.nio.charset.StandardCharsets.UTF_8),owner,null,null));assertThat(result.path("items")).hasSize(1);assertThat(result.path("items").get(0).path("sessionId").asText()).isEqualTo(old);
        assertThat(ok(request("GET","/api/conversation/history-search?q="+java.net.URLEncoder.encode("孤鹤档案",java.nio.charset.StandardCharsets.UTF_8),owner(),null,null)).path("items")).isEmpty();
        assertThat(turn(owner(),key(),object("message","上次那个方案","recallSessionId",old)).status()).isEqualTo(404);
        var crossTenant=http.send(HttpRequest.newBuilder(URI.create("http://127.0.0.1:"+port+"/api/conversation/history-search?q=7390")).header("Authorization",tokens.issue("other-tenant",owner,List.of("USER"),600L).authorizationHeader()).GET().build(),HttpResponse.BodyHandlers.ofString());assertThat(JSON.readTree(crossTenant.body()).path("items")).isEmpty();verifyNoInteractions(model);
    }
    @Test void dimensionalChangesCannotErasePriceAndRecallRetainsIntermediateVersionSources() throws Exception {
        String owner=owner(),session=seed(owner,0);
        factSource(session,owner,"澄湾计划：住宿970元，预算9000元。");
        factSource(session,owner,"澄湾计划更正：住宿改为1030元。");
        factSource(session,owner,"澄湾计划：住宿一间房住三晚，联系人简禾。");append(session,owner,60,24);
        when(summaryModel.summarize(any())).thenAnswer(inv->{JsonNode in=inv.getArgument(0);var delta=JSON.createArrayNode();for(var m:in.path("messages")) {
            String q=m.path("question").asText();if(!q.startsWith("澄湾"))continue;
            if(q.contains("970元"))delta.add(patch("澄湾计划","住宿","970元","plan",m));
            if(q.contains("1030元"))delta.add(patch("澄湾计划","住宿","1030元","plan",m));
            if(q.contains("三晚")){delta.add(patch("澄湾计划","住宿","一间房住三晚","plan",m));delta.add(patch("澄湾计划","联系人","简禾","plan",m));}
        }return new ConversationSummaryModel.Reply(object("overview","独立保存参数。","items",List.of(),"factUpdates",delta),"controlled-cloud",50L,30L);});
        drain(session,owner);var projection=facts.select(session,"澄湾计划预算");
        assertThat(projection.toString()).contains("1030元").doesNotContain("970元","一间房住三晚");
        var recalled=facts.sources(session,projection,"住宿",Long.MAX_VALUE);
        assertThat(recalled.toString()).contains("970元","1030元","一间房住三晚");
        long previous=0;for(var row:recalled){assertThat(row.path("turnSequence").asLong()).isGreaterThan(previous);previous=row.path("turnSequence").asLong();}
    }
    @Test void invalidDeltaIsQuarantinedAndEditingASourceRevokesItsCurrentFact() throws Exception {
        String owner=owner(),session=seed(owner,0),id=factSource(session,owner,"白露项目预算2800元。");append(session,owner,40,24);
        when(summaryModel.summarize(any())).thenAnswer(inv->{JsonNode in=inv.getArgument(0);var delta=JSON.createArrayNode();for(var m:in.path("messages"))if(m.path("turnId").asText().equals(id)) {
            delta.add(patch("白露项目","预算","2800元","plan",m));
            delta.add(patch("白露项目","错误金额","280","plan",m)); // A clipped atom of 2800 cannot be promoted.
            delta.add(object("topic","白露项目","field","错误来源","value","2800元","state","plan","turnId","foreign-source","quote","白露项目预算2800元。"));
        }return new ConversationSummaryModel.Reply(object("overview","简要说明。","items",List.of(),"factUpdates",delta),"controlled-cloud",50L,30L);});
        drain(session,owner);var p=new com.deepresearch.security.AuthPrincipal("chat-tenant",owner,List.of("USER"));
        assertThat(facts.view(p,session).path("fieldCount").asInt()).isEqualTo(1);assertThat(facts.stats(session).path("rejectedUpdates").asInt()).isEqualTo(2);
        db.update("UPDATE light_conversation_turn SET message='该原话已撤回。' WHERE turn_id=?",id);
        assertThat(facts.view(p,session).path("fieldCount").asInt()).isZero();assertThat(facts.select(session,"白露项目预算").path("topics")).isEmpty();
    }
    @Test void plannedTargetAndReportedRuntimeRemainSeparateAndRetractionNeverFallsBack() throws Exception {
        String owner=owner(),session=seed(owner,0);String first=factSource(session,owner,"牧野项目：当前运行端口8200。");String second=factSource(session,owner,"牧野项目：拟定迁移端口8300，尚未执行迁移。");append(session,owner,60,24);
        when(summaryModel.summarize(any())).thenAnswer(inv->{JsonNode in=inv.getArgument(0);var delta=JSON.createArrayNode();for(var m:in.path("messages")) {
            if(m.path("turnId").asText().equals(first))delta.add(patch("牧野项目","当前运行端口","8200","reported",m));
            if(m.path("turnId").asText().equals(second))delta.add(patch("牧野项目","拟定迁移端口","8300","plan",m));
            if(m.path("question").asText().contains("撤回拟定"))delta.add(patch("牧野项目","拟定迁移端口","撤回拟定迁移端口8300","retracted",m));
        }return new ConversationSummaryModel.Reply(object("overview","计划不是完成。","items",List.of(),"factUpdates",delta),"controlled-cloud",50L,30L);});
        drain(session,owner);var selected=facts.select(session,"牧野项目端口");assertThat(selected.toString()).contains("8200","reported","8300","plan");
        factSource(session,owner,"牧野项目：撤回拟定迁移端口8300。");
        var p=new com.deepresearch.security.AuthPrincipal("chat-tenant",owner,List.of("USER"));
        summaries.schedule(p,session);String job=queuedJob(session);summaries.runJob(job);
        assertThat(summaries.history(p,session,"它现在的计划与执行状态是什么？").path("history").toString()).contains("撤回拟定迁移端口8300");
        append(session,owner,90,24);drain(session,owner);
        assertThat(facts.select(session,"牧野项目端口").toString()).contains("8200").doesNotContain("8300");
        assertThat(db.queryForObject("SELECT count(*) FROM light_conversation_fact_version WHERE session_id=? AND field_key='拟定迁移端口'",Integer.class,session)).isEqualTo(2);
    }
    @Test void sameUserNameInAnotherTenantCannotListPageOrSummarizeHistory() throws Exception {
        String owner=owner(),session=seed(owner,20);
        String foreign=tokens.issue("different-tenant",owner,List.of("USER"),600L).authorizationHeader();
        for(String path:List.of("/api/conversation/sessions/"+session,"/api/conversation/sessions/"+session+"/summary")) {
            var response=http.send(HttpRequest.newBuilder(URI.create("http://127.0.0.1:"+port+path)).header("Authorization",foreign).GET().build(),HttpResponse.BodyHandlers.ofString());
            assertThat(response.statusCode()).isEqualTo(404);
        }
        var response=http.send(HttpRequest.newBuilder(URI.create("http://127.0.0.1:"+port+"/api/conversation/sessions")).header("Authorization",foreign).GET().build(),HttpResponse.BodyHandlers.ofString());
        assertThat(JSON.readTree(response.body()).path("items")).isEmpty();verifyNoInteractions(model,summaryModel);
    }
    @Test void expiredUnknownSummaryCannotBeChargedAgainAfterRestart() {
        String owner=owner(),session=seed(owner,20);var p=new com.deepresearch.security.AuthPrincipal("chat-tenant",owner,List.of("USER"));
        summaries.schedule(p,session);String job=queuedJob(session);
        db.update("UPDATE light_conversation_summary SET status='running',model_calls=1,lease_until=clock_timestamp()-interval '1 second' WHERE summary_id=?",job);
        summaries.schedule(p,session);summaries.runJob(job);
        assertThat(summaries.view(p,session).path("status").asText()).isEqualTo("failed");
        assertThat(summaries.view(p,session).path("usage").path("modelCalls").asInt()).isEqualTo(1);verifyNoInteractions(summaryModel);
    }
    @Test void answerCommitsBeforeAutomaticSummaryWorkAndKeepsSeparateLedgers() throws Exception {
        String owner=owner(),session=seed(owner,20);
        var answer=ok(turn(owner,key(),object("sessionId",session,"message","概括刚才的学习目标。")));
        assertThat(answer.path("status").asText()).isEqualTo("completed");assertThat(answer.path("usage").path("modelCalls").asInt()).isEqualTo(1);
        var summary=ok(request("GET","/api/conversation/sessions/"+session+"/summary",owner,null,null));
        assertThat(summary.path("status").asText()).isEqualTo("queued");assertThat(summary.path("usage").path("modelCalls").asInt()).isZero();verifyNoInteractions(summaryModel);
    }

    @Test void historyCanBeListedAndAllHundredOriginalTurnsPagedWithoutAnyModelCall() throws Exception {
        String owner=owner(),a=seed(owner,100);seed(owner,1);seed(owner,2);seed(owner(),3);
        var list=ok(request("GET","/api/conversation/sessions?limit=2",owner,null,null));assertThat(list.path("items")).hasSize(2);
        var next=ok(request("GET","/api/conversation/sessions?limit=2&cursor="+list.path("nextCursor").asText(),owner,null,null));assertThat(next.path("items")).hasSize(1);
        var ids=new HashSet<String>();for(var x:list.path("items"))ids.add(x.path("sessionId").asText());for(var x:next.path("items"))ids.add(x.path("sessionId").asText());assertThat(ids).hasSize(3).contains(a);
        var all=new ArrayList<String>();String cursor=null;
        do {
            var page=ok(request("GET","/api/conversation/sessions/"+a+"?limit=30"+(cursor==null?"":"&before="+cursor),owner,null,null));
            for(var t:page.path("turns"))all.add(t.path("turnId").asText());cursor=page.path("nextBefore").isNull()?null:page.path("nextBefore").asText();
        }while(cursor!=null);
        assertThat(new HashSet<>(all)).hasSize(100);assertThat(all).hasSize(100);
        assertThat(request("GET","/api/conversation/sessions/"+a,owner(),null,null).status()).isEqualTo(404);
        assertThat(request("GET","/api/conversation/sessions/"+a+"?before=bad",owner,null,null).status()).isEqualTo(400);
        assertThat(db.queryForObject("SELECT count(*) FROM light_conversation_summary WHERE session_id=?",Integer.class,a)).isZero();verifyNoInteractions(model,summaryModel);
    }
    @Test void compressedLongOriginalCanBeRecoveredByExactPassagesWithoutAnotherModel() throws Exception {
        String owner=owner(),session=seed(owner,0);
        var fixture=JSON.readTree(getClass().getResourceAsStream("/conversation/interleaved-before-repair.json"));
        var sourceIds=new ArrayList<String>();
        for(var row:fixture.path("turns")) {
            String id="turn-"+UUID.randomUUID();sourceIds.add(id);String q=row.path("message").asText();var response=row.path("response").deepCopy();
            ((com.fasterxml.jackson.databind.node.ObjectNode)response).put("turnId",id).put("sessionId",session);
            db.update("INSERT INTO light_conversation_turn(turn_id,session_id,tenant_id,owner_id,idempotency_key,request_hash,message,status,result) VALUES (?,?,'chat-tenant',?,?,?,?,'completed',?::jsonb)",id,session,owner,key(),sha(q),q,canonical(response));
        }
        var p=new com.deepresearch.security.AuthPrincipal("chat-tenant",owner,List.of("USER"));
        summaries.schedule(p,session);String job=queuedJob(session);
        doAnswer(inv->{var input=(JsonNode)inv.getArgument(0);String id=input.path("messages").get(0).path("turnId").asText();
            return new ConversationSummaryModel.Reply(object("overview","仅保留总额。","items",List.of(object("kind","fact","text","方案乙总额3900元。","turnIds",List.of(id)))),"controlled",100L,20L);}).when(summaryModel).summarize(any());
        summaries.runJob(job);
        var recall=summaries.lookback(session,Long.MAX_VALUE,fixture.path("turns").get(5).path("message").asText());
        String recovered=recall.toString();assertThat(recovered).contains("1900","2400","250","5173","8080","11434","55433","02:10");
        assertThat(ConversationService.bytes(recall)).isLessThanOrEqualTo(9000);
        for(var entry:recall) {
            String original=db.queryForObject("SELECT message FROM light_conversation_turn WHERE turn_id=?",String.class,entry.path("turnId").asText());
            for(var range:entry.path("sourceRanges"))if(range.path("role").asText().equals("user"))
                assertThat(entry.path("question").asText()).contains(original.substring(range.path("start").asInt(),range.path("end").asInt()));
        }
        assertThat(summaries.view(p,session).path("status").asText()).isEqualTo("ready");
        assertThat(db.queryForObject("SELECT count(*) FROM light_conversation_turn WHERE session_id=?",Integer.class,session)).isEqualTo(8);
        verifyNoInteractions(model);verify(summaryModel,times(1)).summarize(any());
    }
    @Test void repeatedQuestionDoesNotFeedBackAnEarlierUnsupportedAnswerAsEvidence() throws Exception {
        String owner=owner(),question="我没有提供恢复演练日志。现在能否确认已经完成恢复演练？";
        when(model.answer(anyString(),anyString())).thenReturn(new ConversationModel.Reply("错误旧回答：已经完成恢复演练。","controlled",10L,10L,false));
        var first=ok(turn(owner,key(),object("message",question,"mode","chat")));String session=first.path("sessionId").asText();
        doAnswer(inv->{String input=inv.getArgument(1);assertThat(input).doesNotContain("错误旧回答");
            assertThat(JSON.readTree(input).path("recent_turns")).hasSize(1);
            assertThat(JSON.readTree(input).path("recent_turns").get(0).path("answer").asText()).isEmpty();
            return new ConversationModel.Reply("没有完成记录，不能确认。","controlled",10L,10L,false);}).when(model).answer(anyString(),anyString());
        var result=ok(turn(owner,key(),object("message",question,"mode","chat","sessionId",session)));
        assertThat(result.path("status").asText()).isEqualTo("completed");
        assertThat(db.queryForObject("SELECT count(*) FROM light_conversation_turn WHERE session_id=?",Integer.class,session)).isEqualTo(2);
        verify(model,times(2)).answer(anyString(),anyString());
    }
    @Test void negativeLookupWithQuotedLatestVersionIsOneOrdinaryAnswer() throws Exception {
        var reply=ok(turn(owner(),key(),object("message","假如一份资料的最新适用版本尚不明确，回答时应该说明不确定吗？这里只讨论表达原则，不需要检索，也不要启动研究。","mode","chat")));
        assertThat(reply.path("status").asText()).isEqualTo("completed");assertThat(reply.path("usage").path("modelCalls").asInt()).isEqualTo(1);
        verify(model,times(1)).answer(anyString(),anyString());
    }
    @Test void shortHistoryRetainsMoreThanEightWholeTurnsAndDoesNotSummarize() throws Exception {
        String owner=owner();String session=ok(turn(owner,key(),object("message","你好"))).path("sessionId").asText();
        for(int i=0;i<11;i++)ok(turn(owner,key(),object("sessionId",session,"message","继续说简短一点")));
        var view=ok(request("GET","/api/conversation/sessions/"+session,owner,null,null));
        assertThat(view.path("turns")).hasSize(12);assertThat(view.path("turns").get(11).path("context").path("reusedTurns").asInt()).isGreaterThan(8);
        assertThat(view.path("summary").path("status").asText()).isEqualTo("none");verifyNoInteractions(summaryModel);
    }
    @Test void summariesIncrementAcrossTwentyFiftyAndHundredTurnsWhileOriginalFactsAndCostsSurvive() throws Exception {
        localSummarizer();String owner=owner(),session=seed(owner,20);int previous=0;
        for(int target:List.of(20,50,100)) {
            if(target>20)append(session,owner,previous,target-previous);previous=target;
            for(int i=0;i<20;i++) {
                summaries.schedule(new com.deepresearch.security.AuthPrincipal("chat-tenant",owner,List.of("USER")),session);
                var jobs=db.queryForList("SELECT summary_id FROM light_conversation_summary WHERE session_id=? AND status='queued'",String.class,session);
                if(jobs.isEmpty())break;summaries.runJob(jobs.get(0));
            }
            var summary=ok(request("GET","/api/conversation/sessions/"+session+"/summary",owner,null,null));
            assertThat(summary.path("status").asText()).isEqualTo("ready");assertThat(summary.path("coveredTurns").asInt()).isGreaterThan(0);
        }
        var summary=ok(request("GET","/api/conversation/sessions/"+session+"/summary",owner,null,null));
        assertThat(summary.path("revision").asInt()).isGreaterThan(2);assertThat(summary.path("text").asText()).contains("ORCHID","1200","禁止","x+7=15");
        assertThat(summary.path("usage").path("modelCalls").asInt()).isEqualTo(summary.path("revision").asInt());
        assertThat(db.queryForObject("SELECT count(*) FROM light_conversation_turn WHERE session_id=?",Integer.class,session)).isEqualTo(100);
        when(model.answer(anyString(),anyString())).thenAnswer(inv->{String input=inv.getArgument(1);assertThat(input).contains("ORCHID","1200","x+7=15","history_summary","historical_user_quotes");return new ConversationModel.Reply("预算为1200元，禁止自动发送邮件。","local-controlled",100L,10L,false);});
        var follow=ok(turn(owner,key(),object("sessionId",session,"message","最早的项目代号、最新预算和练习题是什么？","mode","followup")));
        assertThat(follow.path("status").asText()).isEqualTo("completed");assertThat(follow.path("usage").path("modelCalls").asInt()).isEqualTo(1);
        assertThat(follow.path("context").path("historySummary").path("coveredTurns").asInt()).isGreaterThan(8);
    }
    @Test void alreadyCompressedHistoryDoesNotTriggerOneSummaryForEveryNewShortTurn() throws Exception {
        localSummarizer();String owner=owner(),session=seed(owner,30);var p=new com.deepresearch.security.AuthPrincipal("chat-tenant",owner,List.of("USER"));
        for(int i=0;i<10;i++) {summaries.schedule(p,session);var queued=db.queryForList("SELECT summary_id FROM light_conversation_summary WHERE session_id=? AND status='queued'",String.class,session);if(queued.isEmpty())break;summaries.runJob(queued.get(0));}
        int jobs=db.queryForObject("SELECT count(*) FROM light_conversation_summary WHERE session_id=?",Integer.class,session);
        for(int i=0;i<3;i++)ok(turn(owner,key(),object("sessionId",session,"message","继续简短回答")));
        assertThat(db.queryForObject("SELECT count(*) FROM light_conversation_summary WHERE session_id=?",Integer.class,session)).isEqualTo(jobs);
    }
    @Test void summarySchedulingIsDeduplicatedAndReadingNeverStartsWork() throws Exception {
        localSummarizer();String owner=owner(),session=seed(owner,25);
        var p=new com.deepresearch.security.AuthPrincipal("chat-tenant",owner,List.of("USER"));
        summaries.schedule(p,session);String job=queuedJob(session);summaries.schedule(p,session);summaries.view(p,session);
        assertThat(db.queryForObject("SELECT count(*) FROM light_conversation_summary WHERE session_id=?",Integer.class,session)).isEqualTo(1);
        verifyNoInteractions(summaryModel);summaries.runJob(job);summaries.runJob(job);verify(summaryModel,times(1)).summarize(any());
        assertThat(request("POST","/api/conversation/sessions/"+session+"/summary",owner(),null,object()).status()).isEqualTo(404);
    }
    @Test void failedSummaryPreservesOriginalsAndLastGoodSummaryWithoutAutomaticRetry() throws Exception {
        localSummarizer();String owner=owner(),session=seed(owner,25);var p=new com.deepresearch.security.AuthPrincipal("chat-tenant",owner,List.of("USER"));
        summaries.schedule(p,session);summaries.runJob(queuedJob(session));String good=summaries.view(p,session).path("text").asText();
        append(session,owner,25,20);doThrow(new IllegalStateException("private details")).when(summaryModel).summarize(any());
        summaries.schedule(p,session);summaries.runJob(queuedJob(session));var failed=summaries.view(p,session);
        assertThat(failed.path("status").asText()).isEqualTo("failed");assertThat(failed.path("text").asText()).isEqualTo(good);assertThat(failed.toString()).doesNotContain("private details");
        assertThat(failed.path("usage").path("inputTokens").isNull()).isTrue();assertThat(failed.path("usage").path("outputTokens").isNull()).isTrue();
        long calls=failed.path("usage").path("modelCalls").asLong();summaries.schedule(p,session);assertThat(summaries.view(p,session).path("usage").path("modelCalls").asLong()).isEqualTo(calls);
        assertThat(db.queryForObject("SELECT count(*) FROM light_conversation_turn WHERE session_id=?",Integer.class,session)).isEqualTo(45);
    }
    @Test void editedSourceRejectsSummaryPublicationAndInvalidatesOldSummary() throws Exception {
        localSummarizer();String owner=owner(),session=seed(owner,25);var p=new com.deepresearch.security.AuthPrincipal("chat-tenant",owner,List.of("USER"));
        summaries.schedule(p,session);summaries.runJob(queuedJob(session));assertThat(summaries.view(p,session).path("status").asText()).isEqualTo("ready");
        db.update("UPDATE light_conversation_turn SET message=message||'changed',result=jsonb_set(result,'{answer}','\"changed\"') WHERE turn_seq=(SELECT min(turn_seq) FROM light_conversation_turn WHERE session_id=?)",session);
        assertThat(summaries.view(p,session).path("status").asText()).isEqualTo("stale");assertThat(summaries.view(p,session).path("text").asText()).isEmpty();
        summaries.schedule(p,session);String job=queuedJob(session);
        doAnswer(inv->{db.update("UPDATE light_conversation_turn SET result=jsonb_set(result,'{answer}','\"changed twice\"') WHERE turn_seq=(SELECT min(turn_seq) FROM light_conversation_turn WHERE session_id=?)",session);return new ConversationSummaryModel.Reply(controlledSummary(inv.getArgument(0)),"controlled",10L,10L);}).when(summaryModel).summarize(any());
        summaries.runJob(job);assertThat(summaries.view(p,session).path("status").asText()).isEqualTo("failed");assertThat(summaries.view(p,session).path("errorCode").asText()).isEqualTo("SUMMARY_SOURCE_CHANGED");
    }
    JsonNode ok(Reply r){assertThat(r.status()).withFailMessage(canonical(r.body())).isEqualTo(200);return r.body();}
    JsonNode remember(String owner,String content) throws Exception {
        var r=request("POST","/api/research/memories",owner,null,object("kind","preference","scope","user","key","结尾","content",content));
        assertThat(r.status()).isEqualTo(201);return r.body();
    }
    @Test void normalConversationOneCallAndFollowupReusesServerHistoryWithoutResearch() throws Exception {
        String owner=owner();long before=db.queryForObject("SELECT count(*) FROM agent_workflow_run",Long.class);
        var first=ok(turn(owner,key(),object("message","解释什么是幂等")));String session=first.path("sessionId").asText();
        assertThat(first.path("route").asText()).isEqualTo("chat");assertThat(first.path("usage").path("modelCalls").asInt()).isEqualTo(1);
        when(model.answer(anyString(),anyString())).thenAnswer(inv->{String input=inv.getArgument(1);assertThat(input).contains("解释什么是幂等","这是简短回答。");return new ConversationModel.Reply("再举一个例子。","local-controlled",120L,20L,false);});
        var second=ok(turn(owner,key(),object("message","那再举个例子","sessionId",session)));
        assertThat(second.path("route").asText()).isEqualTo("followup");assertThat(second.path("context").path("reusedTurns").asInt()).isEqualTo(1);
        var restored=ok(request("GET","/api/conversation/sessions/"+session,owner,null,null));assertThat(restored.path("turns")).hasSize(2);
        verify(model,times(2)).answer(anyString(),anyString());assertThat(db.queryForObject("SELECT count(*) FROM agent_workflow_run",Long.class)).isEqualTo(before);
    }
    @Test void missingReferentAndResearchHandoffCostZeroAndCreateNoRuns() throws Exception {
        String owner=owner();long before=db.queryForObject("SELECT count(*) FROM agent_workflow_run",Long.class);
        var missing=ok(turn(owner,key(),object("message","这道题的答案是什么")));
        assertThat(missing.path("status").asText()).isEqualTo("clarification_required");
        var research=ok(turn(owner,key(),object("message","请联网检索最新版本")));
        assertThat(research.path("status").asText()).isEqualTo("research_required");
        assertThat(research.path("usage").path("modelCalls").asInt()).isZero();verifyNoInteractions(model);
        assertThat(db.queryForObject("SELECT count(*) FROM agent_workflow_run",Long.class)).isEqualTo(before);
    }
    @Test void explainingResearchOrForbiddingNetworkIsStillOrdinaryConversation() throws Exception {
        var result=ok(turn(owner(),key(),object("message","不要联网，解释一下深度研究是什么意思。")));
        assertThat(result.path("route").asText()).isEqualTo("chat");assertThat(result.path("usage").path("modelCalls").asInt()).isEqualTo(1);
        verify(model,times(1)).answer(anyString(),anyString());
    }
    @Test void globalClosingCurrentOverrideAndMemoryOffAreAppliedWithoutLeakingMarkerToModel() throws Exception {
        String owner=owner();remember(owner,"回复末尾换行写：\n- ʕง•ᴥ•ʔง.");
        when(model.answer(anyString(),anyString())).thenAnswer(inv->{assertThat((String)inv.getArgument(1)).doesNotContain("ʕง");return new ConversationModel.Reply("正文。","controlled",50L,10L,false);});
        var a=ok(turn(owner,key(),object("message","你好")));assertThat(a.path("answer").asText()).endsWith("\n- ʕง•ᴥ•ʔง.");
        var b=ok(turn(owner,key(),object("message","再简短点，本次不要添加后缀","sessionId",a.path("sessionId"))));assertThat(b.path("answer").asText()).isEqualTo("正文。");
        var c=ok(turn(owner,key(),object("message","你好","memoryRecall",false)));assertThat(c.path("answer").asText()).isEqualTo("正文。");
    }
    @Test void sameKeyReplayAndConflictDoNotChargeAgain() throws Exception {
        String owner=owner(),key=key();var body=object("message","你好");var first=ok(turn(owner,key,body));
        assertThat(ok(turn(owner,key,body))).isEqualTo(first);
        assertThat(turn(owner,key,object("message","不同问题")).status()).isEqualTo(409);verify(model,times(1)).answer(anyString(),anyString());
    }
    @Test
    @org.junit.jupiter.api.condition.EnabledIfSystemProperty(named="intent.liveMlx", matches="true")
    void loopbackClassifierHandoffIsIdempotentOverHttp() throws Exception {
        // This opt-in check measures a warm service. Cold loading gets a separate
        // bounded probe with unrelated synthetic text, never a retry of the turn.
        var warmup = new IntentScorer("mlx", "", "", 15000).score("把这一行表格改成一句话");
        assertThat(warmup.state()).as("loopback readiness after %d ms", warmup.elapsedMs()).isEqualTo("ok");
        var client = new IntentScorer("mlx", "", "", 5000);
        String who = owner(), id = key(), question = "核对刚刚公布的票务调整";
        when(intent.provider()).thenReturn(client.provider());
        when(intent.score(question)).thenAnswer(ignored -> client.score(question));
        var body = object("message", question, "intentProvider", "mlx");
        var first = ok(turn(who, id, body));
        assertThat(first.at("/context/routing/score/state").asText()).isEqualTo("ok");
        assertThat(first.at("/context/routing/score/model").asText()).isEqualTo("qwen3.5-4b-lora");
        assertThat(first.path("status").asText()).isEqualTo("research_required");
        assertThat(ok(turn(who, id, body))).isEqualTo(first);
        verify(intent, times(1)).score(question);
        verifyNoInteractions(model);
    }

    @Test void timeoutDuringReviewAsksForScopeWithoutRetryOrAutomaticFallback() throws Exception {
        String who = owner(), id = key(), message = "不要直接报名。下周的班还有名额吗？";
        var body = object("message", message, "intentProvider", "mlx");
        when(intent.provider()).thenReturn("mlx");
        when(intent.score(message)).thenReturn(new IntentScorer.Score("timeout", null, null, null, null, 3000));
        var first = ok(turn(who, id, body));
        assertThat(first.at("/context/routing/score/state").asText()).isEqualTo("timeout");
        assertThat(first.at("/context/routing/reviewedRule").asText()).isEqualTo("protected_text");
        assertThat(first.path("status").asText()).isEqualTo("clarification_required");
        assertThat(first.at("/usage/modelCalls").asInt()).isZero();
        assertThat(ok(turn(who, id, body))).isEqualTo(first);
        verify(intent, times(1)).score(message);
        verifyNoInteractions(model);
    }

    @Test void intentDecisionIsPersistedBeforeReplaysAndNeverStartsResearch() throws Exception {
        long count=db.queryForObject("SELECT count(*) FROM agent_workflow_run",Long.class);
        String who=owner(), id=key(), question="核实刚公布的票务细则";
        var body=object("message",question,"intentProvider","jev");
        when(intent.provider()).thenReturn("jev");
        when(intent.score(question)).thenReturn(new IntentScorer.Score("ok",0.98,"jev-example",17,1,24));
        var first=ok(turn(who,id,body));
        assertThat(first.path("status").asText()).isEqualTo("research_required");
        assertThat(first.at("/usage/modelCalls").asInt()).isZero();
        assertThat(first.at("/context/routing/score/inputTokens").asInt()).isEqualTo(17);
        assertThat(db.queryForObject("SELECT extract(epoch FROM deadline_at-created_at) FROM light_conversation_turn WHERE turn_id=?",
                Double.class, first.path("turnId").asText())).isCloseTo(55d, within(0.2d));
        assertThat(first.at("/context/routing/action").asText()).isEqualTo("HANDOFF");
        assertThat(ok(turn(who,id,body))).isEqualTo(first);
        assertThat(turn(who,id,body.deepCopy().put("intentProvider","mlx")).status()).isEqualTo(409);
        assertThat(turn(who,key(),body.deepCopy().put("intentProvider","other")).status()).isEqualTo(400);
        verify(intent,times(1)).score(question);
        verifyNoInteractions(model);
        assertThat(db.queryForObject("SELECT count(*) FROM agent_workflow_run",Long.class)).isEqualTo(count);
    }
    @Test void reviewingAnIndependentLookupDoesNotIgnoreTheOriginalRestrictionOrCreateARun() throws Exception {
        String owner = owner(), key = key(), message = "不用查外部平台，改查团队知识库。";
        long count = db.queryForObject("SELECT count(*) FROM agent_workflow_run", Long.class);
        var body = object("message", message, "mode", "auto", "intentProvider", "jev");
        when(intent.provider()).thenReturn("jev");
        when(intent.score(message)).thenReturn(new IntentScorer.Score("ok", 0.99, "mock", 40, 2, 12));
        var result = ok(turn(owner, key, body));
        assertThat(result.at("/context/routing/reviewedRule").asText()).isEqualTo("protected_text");
        assertThat(result.path("message").asText()).isEqualTo(message);
        assertThat(result.path("status").asText()).isEqualTo("research_required");
        assertThat(ok(turn(owner,key,body))).isEqualTo(result);
        verify(intent, times(1)).score(message);
        verifyNoInteractions(model);
        assertThat(db.queryForObject("SELECT count(*) FROM agent_workflow_run", Long.class)).isEqualTo(count);
    }

    @Test void ambiguousScoreAsksBeforeCallingTheAnswerModelAndNoHistoryEntersTheClassifier() throws Exception {
        String who=owner(), question="还能开到几点";
        var initial=ok(turn(who,key(),object("message","一家老店")));
        when(intent.provider()).thenReturn("mlx");
        when(intent.score(question)).thenReturn(new IntentScorer.Score("ok",0.5,"local",null,null,15));
        var result=ok(turn(who,key(),object("message",question,"sessionId",initial.path("sessionId").asText(),"intentProvider","mlx")));
        assertThat(result.path("status").asText()).isEqualTo("clarification_required");
        assertThat(result.at("/context/routing/reason").asText()).isEqualTo("uncertain");
        verify(intent).score(question);
        verify(model,times(1)).answer(anyString(),anyString());
    }
    @Test void modelFailureIsPersistedAndNotRetriedBySameKey() throws Exception {
        String owner=owner(),key=key();when(model.answer(anyString(),anyString())).thenThrow(new IllegalStateException("private provider details"));
        var body=object("message","你好");var first=ok(turn(owner,key,body));
        assertThat(first.path("status").asText()).isEqualTo("failed");assertThat(first.toString()).doesNotContain("private provider details");
        assertThat(first.path("usage").path("inputTokens").isNull()).isTrue();assertThat(ok(turn(owner,key,body))).isEqualTo(first);
        verify(model,times(1)).answer(anyString(),anyString());
    }
    @Test void expiredAmbiguousTurnCannotSilentlyInvokeProviderAgain() throws Exception {
        String owner=owner(),key=key();var body=object("message","你好");var first=ok(turn(owner,key,body));
        db.update("UPDATE light_conversation_turn SET status='executing',result=NULL,deadline_at=clock_timestamp()-interval '1 minute' WHERE turn_id=?",first.path("turnId").asText());
        db.update("UPDATE light_conversation_session SET active_turn_id=? WHERE session_id=?",first.path("turnId").asText(),first.path("sessionId").asText());clearInvocations(model);
        var failed=ok(turn(owner,key,body));assertThat(failed.path("status").asText()).isEqualTo("failed");
        assertThat(failed.path("errorCode").asText()).isEqualTo("CONVERSATION_MODEL_RESULT_UNKNOWN");verifyNoInteractions(model);
        assertThat(ok(request("GET","/api/conversation/sessions/"+first.path("sessionId").asText(),owner,null,null)).path("turns")).hasSize(1);
    }
    @Test void foreignSessionAndForeignSourceAreRejectedBeforeModelCall() throws Exception {
        String owner=owner();var first=ok(turn(owner,key(),object("message","你好")));clearInvocations(model);
        assertThat(request("GET","/api/conversation/sessions/"+first.path("sessionId").asText(),owner(),null,null).status()).isEqualTo(404);
        assertThat(turn(owner(),key(),object("message","你好","sessionId",first.path("sessionId"))).status()).isEqualTo(404);
        assertThat(turn(owner,key(),object("message","解释它","sourceRunId","wf-does-not-exist")).status()).isEqualTo(404);verifyNoInteractions(model);
        assertThat(request("POST","/api/conversation/turns",null,key(),object("message","你好")).status()).isEqualTo(401);
    }
    @Test void oneSessionAdmitsOnlyOneProviderRequestWhileHistoryRemainsReadable() throws Exception {
        String owner=owner();var first=ok(turn(owner,key(),object("message","你好")));String session=first.path("sessionId").asText();clearInvocations(model);
        var entered=new CountDownLatch(1);var release=new CountDownLatch(1);
        when(model.answer(anyString(),anyString())).thenAnswer(inv->{entered.countDown();assertThat(release.await(10,TimeUnit.SECONDS)).isTrue();return new ConversationModel.Reply("完成。","controlled",10L,10L,false);});
        var pool=Executors.newSingleThreadExecutor();
        try {
            var running=pool.submit(()->turn(owner,key(),object("message","继续解释","sessionId",session)));
            assertThat(entered.await(10,TimeUnit.SECONDS)).isTrue();
            assertThat(turn(owner,key(),object("message","再次解释","sessionId",session)).status()).isEqualTo(409);
            assertThat(request("GET","/api/conversation/sessions/"+session,owner,null,null).status()).isEqualTo(200);
            release.countDown();ok(running.get(10,TimeUnit.SECONDS));verify(model,times(1)).answer(anyString(),anyString());
        } finally {release.countDown();pool.shutdownNow();}
    }
    @Test void sourceReportFollowupUsesOwnedCitedSnapshotsAndNeverCreatesAnotherResearch() throws Exception {
        String owner=owner();var created=okResearch(owner);String run=created.path("runId").asText();String text="Same key with changed body returns HTTP 409.";
        String project=db.queryForObject("SELECT project_id FROM agent_research_run WHERE run_id=?",String.class,run);
        var evidence=object("schema_version","0.1.0","tenant_id","chat-tenant","owner_id",owner,"project_id",project,"run_id",run,
            "record_type","Evidence","evidence_id","evidence-chat-source","source",object("title","Original policy","locator",object("kind","knowledge_chunk","dataset_id","d","document_id","doc","chunk_id","c")),"snapshot",object("text",text,"sha256",sha(text)));
        db.update("UPDATE agent_workflow_run SET status='SUCCEEDED',stage='SUCCEEDED',final_response=?::jsonb WHERE run_id=?",canonical(object("answer","A checked report","claims",List.of(object("citations",List.of(object("evidence_id","evidence-chat-source")))))),run);
        String receipt="read-chat-"+UUID.randomUUID();
        db.update("INSERT INTO agent_evidence_read_receipt(receipt_id,tenant_id,owner_id,project_id,run_id,task_id,call_id,claim_token,source_id,parent_receipt_id,request_fingerprint,status,record_json,metadata,completed_at) VALUES (?,'chat-tenant',?,?,?,'task-chat','call-chat',?::uuid,'source-chat','search-chat',?,'COMPLETED',?::jsonb,'{}',clock_timestamp())",receipt,owner,project,run,UUID.randomUUID().toString(),sha("read-chat"),canonical(evidence));
        db.update("INSERT INTO agent_evidence_record(tenant_id,owner_id,project_id,record_type,record_id,version,run_id,read_receipt_id,payload,payload_sha256) VALUES ('chat-tenant',?,?,'Evidence','evidence-chat-source',1,?,?,?::jsonb,?)",owner,project,run,receipt,canonical(evidence),sha(canonical(evidence)));
        when(model.answer(anyString(),anyString())).thenAnswer(inv->{String input=inv.getArgument(1);assertThat(input).contains(text,"A checked report");return new ConversationModel.Reply("不能，返回409。[资料1]","controlled",100L,20L,false);});
        long before=db.queryForObject("SELECT count(*) FROM agent_workflow_run",Long.class);
        var result=ok(turn(owner,key(),object("message","那同一个键能改请求体吗","sourceRunId",run)));
        assertThat(result.path("route").asText()).isEqualTo("followup");assertThat(result.path("context").path("sources")).hasSize(1);
        assertThat(result.path("usage").path("modelCalls").asInt()).isEqualTo(1);
        assertThat(db.queryForObject("SELECT count(*) FROM agent_workflow_run",Long.class)).isEqualTo(before);
        clearInvocations(model);assertThat(turn(owner(),key(),object("message","解释它","sourceRunId",run)).status()).isEqualTo(404);verifyNoInteractions(model);
    }
    JsonNode okResearch(String owner) throws Exception {
        var r=request("POST","/api/research/agents",owner,key(),object("question","原研究","requestedTools",List.of("kb_search")));
        assertThat(r.status()).isEqualTo(202);return r.body();
    }
}
