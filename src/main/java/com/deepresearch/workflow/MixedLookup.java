package com.deepresearch.workflow;

import java.util.regex.Pattern;

/** Identifies a possible independent lookup in an otherwise protected turn.
 *  It may request classification, never grant a tool or select the search scope. */
final class MixedLookup {
    private MixedLookup() {}

    // Ignore commands inside quoted examples, including an unfinished quote. Keep a barrier
    // between the two sides so a verb cannot bind to an unrelated source across the quote.
    private static final Pattern EXAMPLES = Pattern.compile(
            "“[^”]*(?:”|$)|「[^」]*(?:」|$)|『[^』]*(?:』|$)|‘[^’]*(?:’|$)|\"[^\"]*(?:\"|$)|`[^`]*(?:`|$)");
    private static final Pattern BOUNDARY = Pattern.compile("[，。！？；、,;!?\\r\\n]+|但是|不过|而是|转而|同时|另外");
    private static final Pattern NEGATED = Pattern.compile(
            "不(?:要|用|必|准|许|能|得|再|需要|允许|可|想|去|查|搜|看|找|核)|无需|无须|禁止|别|切勿|"
            + "没有让|没让|没要|取消|暂缓|先不|暂不|以后再|下次再");
    private static final Pattern EXISTING = Pattern.compile(
            "上次|旧对话|历史对话|聊天记录|刚才|上文|上面|前文|上一(?:条|轮)|已(?:有|给|提供|贴)|"
            + "我(?:给|贴|发|提供)|这(?:段话|句话|两段)|翻译|改写|举例|示例|什么意思|怎么(?:查|搜)|如何(?:查|搜)");
    private static final Pattern ACTION = Pattern.compile(
            "核对|核实|核验|查证|查阅|查找|查询|查一下|找出|找一下|调取|调出|拉取|读取|打开|下载|"
            + "收集|搜集|获取|检索|搜索|翻阅|比对|对照|确认|(?:^|请|改|再|去|只|帮我|帮忙|重新)[查搜翻看]|[里中上][查搜找]");
    private static final Pattern MATERIAL = Pattern.compile(
            "官网|网站|网页|平台|系统|门户|目录|[\\p{IsHan}]库|公告|通告|规定|新规|政策|条款|法规|公示|新闻|"
            + "文档|原文|手册|档案|报告|数据|记录|日志|清单|订单|工单|文件|表格|报表|来源|原始|"
            + "今[年月天]|本[周月年]|近期|最近|目前|最新|现行|实时|现在|刚刚|公布|发布|更新|生效");

    // Local-only ablation: an independent clause can imply a need for new material
    // without the verb or object being in a fixed vocabulary. A quoted example
    // cannot supply the second clause. Never apply this broader path to hosted calls.
    static boolean hasIndependentClause(String message) {
        int parts = 0;
        boolean candidate = false;
        for (String clause : BOUNDARY.split(EXAMPLES.matcher(message).replaceAll(" "))) {
            clause = clause.strip();
            if (clause.isEmpty()) continue;
            parts++;
            if (clause.codePointCount(0, clause.length()) >= 4 && !NEGATED.matcher(clause).find()
                    && !EXISTING.matcher(clause).find()) candidate = true;
        }
        return parts >= 2 && candidate;
    }

    static boolean needsReview(String message) {
        for (String clause : BOUNDARY.split(EXAMPLES.matcher(message).replaceAll("，"))) {
            clause = clause.strip();
            if (clause.isEmpty() || NEGATED.matcher(clause).find() || EXISTING.matcher(clause).find()) continue;
            if (ACTION.matcher(clause).find() && MATERIAL.matcher(clause).find()) return true;
        }
        return false;
    }
}
