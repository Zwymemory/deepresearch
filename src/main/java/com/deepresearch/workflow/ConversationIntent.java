package com.deepresearch.workflow;

import java.util.regex.Pattern;

/** Clause-level exclusions before conservative automatic research handoff; no classifier call. */
final class ConversationIntent {
    private ConversationIntent() {}
    private static final Pattern NEGATED=Pattern.compile("(?:不要|无需|不需要|不用|不必|禁止|不)\\s*(?:再|去|实际|真的|自动|主动)?\\s*(?:联网|上网(?:搜索|查)?|(?:检索|搜索)(?:网页|网络|知识库|外部资料)?|(?:启动|开展|进行)?(?:深度研究|研究))");
    private static final Pattern EXPLICIT=Pattern.compile("联网|上网(?:搜索|查)|(?:检索|搜索)(?:网页|网络|知识库)|(?:查一下|查找|调查).{0,30}(?:来源|资料|网页)|(?:引用|提供).{0,8}(?:官方来源|网页来源)|(?:开始|启动|开展|进行)(?:深度研究|深入调研)");
    private static final Pattern HANDOFF=Pattern.compile("(?iu)(深度研究|深入(?:研究|调研)|联网|上网(?:搜索|查)|(?:搜索|检索)(?:网页|网络|知识库)|(?:最新|实时).{0,16}(?:信息|价格|版本|新闻|资料|官方文档)|(?:查一下|查找|调查).{0,30}(?:来源|资料|网页)|(?:引用|提供).{0,8}(?:官方来源|网页来源))");
    static boolean research(String message) {
        if(ConversationRecall.REQUESTED.matcher(message).find()&&!message.matches("(?s).*(?:网页|网络|知识库|联网|上网|最新|实时|深度研究|深入调研).*"))return false;
        boolean forbidden=NEGATED.matcher(message).find();String positive=NEGATED.matcher(message).replaceAll("");
        String withoutExamples=positive.replaceAll("[“\"][^”\"]*[”\"]|「[^」]*」|‘[^’]*’|『[^』]*』","");
        if(withoutExamples.matches("(?s).*(?:深度研究|联网)(?:是什么|是什么意思|的含义).*"))return false;
        if(forbidden&&!EXPLICIT.matcher(withoutExamples).find())return false;
        return HANDOFF.matcher(withoutExamples).find();
    }
}
