package com.deepresearch.workflow;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;
import java.net.URI;
import java.net.http.*;
import java.time.Duration;
import java.util.List;
import static com.deepresearch.evidence.EvidenceJson.*;

@Component
public final class HttpConversationModel implements ConversationModel {
    private final String key,model;
    private final URI endpoint;
    private final HttpClient client;
    public HttpConversationModel(@Value("${spring.ai.openai.api-key}") String key,
            @Value("${spring.ai.openai.base-url:https://api.deepseek.com}") String base,
            @Value("${spring.ai.openai.chat.options.model:deepseek-v4-flash}") String model) {
        this.key=key;this.model=model;this.endpoint=URI.create(base.replaceAll("/+$","")+"/chat/completions");
        this.client=HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).followRedirects(HttpClient.Redirect.NEVER).build();
    }
    @Override public Reply answer(String system,String input) {return generate(system,input,1024,false);}
    @Override public Reply proposeMemory(String system,String input) {return generate(system,input,3072,true);}
    private Reply generate(String system,String input,int tokens,boolean json) {
        var body=object("model",model,"messages",List.of(object("role","system","content",system),
            object("role","user","content",input)),"max_tokens",tokens,"temperature",0.3,"stream",false);
        if(json)body.set("response_format",object("type","json_object"));
        if(model.startsWith("deepseek"))body.set("thinking",object("type","disabled"));
        var request=HttpRequest.newBuilder(endpoint).timeout(Duration.ofSeconds(json?45:25))
            .header("Authorization","Bearer "+key).header("Content-Type","application/json")
            .POST(HttpRequest.BodyPublishers.ofString(canonical(body))).build();
        try {
            var response=client.send(request,HttpResponse.BodyHandlers.ofByteArray());
            {
                byte[] bytes=response.body();
                if(response.statusCode()!=200 || bytes.length>65536)throw new IllegalStateException("CONVERSATION_MODEL_UNAVAILABLE");
                var value=JSON.readTree(bytes);var choice=value.path("choices").path(0);
                String text=choice.path("message").path("content").asText("");
                if(text.isBlank() || text.length()>16000)throw new IllegalStateException("CONVERSATION_MODEL_INVALID");
                var usage=value.path("usage");
                return new Reply(text,value.path("model").asText(model),
                    usage.path("prompt_tokens").isIntegralNumber()?usage.path("prompt_tokens").asLong():null,
                    usage.path("completion_tokens").isIntegralNumber()?usage.path("completion_tokens").asLong():null,
                    "length".equals(choice.path("finish_reason").asText()));
            }
        } catch(InterruptedException interrupted) {
            Thread.currentThread().interrupt();throw new IllegalStateException("CONVERSATION_MODEL_RESULT_UNKNOWN");
        } catch(Exception failure) {
            // Do not expose provider bodies, headers, keys or URLs, and never retry.
            throw new IllegalStateException("CONVERSATION_MODEL_RESULT_UNKNOWN");
        }
    }
}
