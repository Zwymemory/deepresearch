package com.deepresearch.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import org.springframework.lang.Nullable;
import org.springframework.stereotype.Component;

import java.util.regex.Pattern;

import static com.deepresearch.evidence.EvidenceJson.object;

/** Routes only the current message. Never passes history, tool grants or account details to a scorer. */
@Component
final class ConversationRouter {
    private static final Pattern PROTECTED = Pattern.compile(
            "不要|不需要|无需|无须|别去|禁止|不用|不必|不再|不联网|只按|仅用|仅根据|只用|只解释|仅使用|只基于|"
            + "解释|翻译|改写|什么意思|“|”|\"|「|『|‘|\\x60|(?i:\\b(?:never|without|only|don't|do not|translate|explain)\\b)");
    private static final Pattern CONCEPT = Pattern.compile(
            "(?:解释|说明|介绍|讨论|讲解).{0,28}(?:什么是|含义|好处|作用|区别|定义|原理)|"
            + "(?:深度研究|联网|检索|搜索)(?:一般|通常)?(?:适用|用在|有什么用|怎么用|有何区别)");
    private static final Pattern ADDITIONAL_LOOKUP = Pattern.compile(
            "(?:并|然后|同时|再|请|改为|另行)\\s*(?:去|帮我)?(?:联网|上网|搜索|检索|核实|查证|查询|查一下|找出|启动)");
    private final IntentScorer scorer;

    ConversationRouter(IntentScorer scorer) { this.scorer = scorer; }

    enum Action { CONVERSE, HANDOFF, CLARIFY }

    record Decision(Action action, String reason, String provider, IntentScorer.Score score, String reviewedRule) {
        boolean skipRecall() { return action != Action.CONVERSE; }

        JsonNode view() {
            return object("schemaVersion", "conversation-routing/1", "action", action.name(), "reason", reason,
                    "provider", provider, "score", score, "reviewedRule", reviewedRule);
        }
    }

    private static Decision rule(Action action, String reason) {
        return new Decision(action, reason, "rules", null, null);
    }

    /** First pass, shared by the rules-only path and the optional classifier. */
    @Nullable
    static Decision initialRule(ConversationService.Request request) {
        String message = request.message().strip();
        if ("research".equals(request.mode())) return rule(Action.HANDOFF, "explicit_research");
        if (CONCEPT.matcher(message).find() && !ADDITIONAL_LOOKUP.matcher(message).find())
            return rule(Action.CONVERSE, "concept");
        // Preserve the existing clause-level handoff, including "不要联网，改为检索知识库".
        if (ConversationIntent.research(message)) return rule(Action.HANDOFF, "research_rule");
        if (request.mode() != null && !"auto".equals(request.mode())) return rule(Action.CONVERSE, "explicit_conversation");
        if (request.recallSessionId() != null || ConversationRecall.REQUESTED.matcher(message).find())
            return rule(Action.CONVERSE, "history");
        if (PROTECTED.matcher(message).find()) return rule(Action.CONVERSE, "protected_text");
        String provider = request.intentProvider();
        if (provider == null || "rules".equals(provider)) return rule(Action.CONVERSE, "conversation_rule");
        if (message.codePointCount(0, message.length()) > 512) return rule(Action.CONVERSE, "length_limit");
        return null;
    }

    Decision decide(ConversationService.Request request) {
        var first = initialRule(request);
        String message = request.message().strip();
        String provider = request.intentProvider();
        String reviewed = null;
        if (first != null) {
            // A turn can mention history or restrict one action while requesting another.
            // Explicit history selection, single-source restrictions without a new request,
            // and all other first-pass decisions remain final.
            if (!("history".equals(first.reason()) || "protected_text".equals(first.reason()))
                    || request.recallSessionId() != null || provider == null || "rules".equals(provider)
                    || message.codePointCount(0, message.length()) > 512) return first;
            boolean localReview = "mlx".equals(provider) && MixedLookup.hasIndependentClause(message);
            if (!localReview && !MixedLookup.needsReview(message)) return first;
            reviewed = first.reason();
        }
        // The client still selects exactly one scorer for this turn. Never silently escalate.
        if (!provider.equals(scorer.provider())) return rule(Action.CLARIFY, "provider_mismatch");
        var score = scorer.score(message); // Keep the full text, including the prohibited action.
        if (!"ok".equals(score.state()))
            return new Decision(Action.CLARIFY, "scorer_unavailable", provider, score, reviewed);
        // Operating thresholds on a score, not calibrated likelihoods of success.
        double p = score.probability();
        if (p >= 0.9) return new Decision(Action.HANDOFF, "additional_evidence", provider, score, reviewed);
        if (p <= 0.1) return new Decision(Action.CONVERSE, "existing_context", provider, score, reviewed);
        return new Decision(Action.CLARIFY, "uncertain", provider, score, reviewed);
    }
}
