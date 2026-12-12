package com.deepresearch.workflow;

/** One bounded provider request; no tools, classification, summaries or automatic retries. */
public interface ConversationModel {
    record Reply(String answer,String model,Long inputTokens,Long outputTokens,boolean truncated) {}
    Reply answer(String system,String input);
    /** Separate, explicitly requested memory proposal; implementation must remain one-shot. */
    default Reply proposeMemory(String system,String input){return answer(system,input);}
}
