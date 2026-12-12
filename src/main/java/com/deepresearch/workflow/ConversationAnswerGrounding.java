package com.deepresearch.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import java.util.regex.Pattern;

/** Narrow abstention guard: missing records cannot establish a negative completion/payment state. */
final class ConversationAnswerGrounding {
    private ConversationAnswerGrounding() {}
    record Result(String text,boolean adjusted) {}
    private static final Pattern RESTORE_ABSENT=Pattern.compile("(?:没有提供|未提供|未给出|没有|缺少|无).{0,20}(?:恢复|演练).{0,12}(?:日志|记录|证据|字段)|(?:恢复|演练).{0,12}(?:日志|记录|证据).{0,8}(?:未提供|缺失|没有)");
    private static final Pattern PAYMENT_ABSENT=Pattern.compile("(?:没有提供|未提供|未给出|没有|缺少|无).{0,12}(?:付款|支付|发票).{0,8}(?:记录|凭证|证明)?");
    private static final Pattern RESTORE_KNOWN=Pattern.compile("(?:恢复演练|备份演练).{0,8}(?:尚未完成|未完成|没有完成|还没做|未执行)|(?:尚未完成|未完成|没有完成|还没做|未执行).{0,8}(?:恢复演练|备份演练)");
    private static final Pattern PAYMENT_KNOWN=Pattern.compile("(?:我|我们|本项目|这笔款).{0,8}(?:尚未支付|未支付|还没付款|尚未付款|未付款)");
    private static final Pattern RESTORE_ASSERTION=Pattern.compile("尚未完成|还未完成|尚未执行|还没完成");
    private static final Pattern PAYMENT_ASSERTION=Pattern.compile("尚未支付完成|未支付完成|尚未支付|还未支付|未支付|尚未付款|还未付款");
    static Result apply(String answer,JsonNode input) {
        StringBuilder sources=new StringBuilder(input.path("current_question").asText()).append('\n');
        for(var row:input.path("recent_turns"))sources.append(row.path("question").asText()).append('\n');
        for(var row:input.path("historical_user_quotes"))sources.append(row.path("text").asText()).append('\n');
        for(var row:input.path("original_history_lookback"))sources.append(row.path("question").asText()).append('\n');
        for(var row:input.path("source_snapshots"))sources.append(row.path("text").asText()).append('\n');
        for(var topic:input.path("topic_facts").path("topics"))for(var f:topic.path("fields"))sources.append(f.path("value").asText()).append('\n');
        for(var row:input.path("cross_session_memory").path("user_sources"))sources.append(row.path("question").asText()).append('\n');
        for(var topic:input.path("cross_session_memory").path("topic_facts").path("topics"))for(var f:topic.path("fields"))sources.append(f.path("value").asText()).append('\n');
        String source=sources.toString();
        boolean restore=RESTORE_ABSENT.matcher(source).find()&&!RESTORE_KNOWN.matcher(source).find();
        boolean payment=PAYMENT_ABSENT.matcher(source).find()&&!PAYMENT_KNOWN.matcher(source).find();
        var lines=answer.split("\n",-1);boolean changed=false;
        for(int i=0;i<lines.length;i++) {
            String before=lines[i];
            if(restore&&(before.contains("恢复")||before.contains("演练"))){lines[i]=lines[i].replaceAll("(?:未执行|未演练)\\s*[/／、]\\s*未验证","未验证，是否执行无法确认");lines[i]=qualify(lines[i],RESTORE_ASSERTION,"缺少完成记录，无法确认是否完成");}
            if(payment&&(before.contains("支付")||before.contains("付款"))){lines[i]=lines[i].replaceAll("未付款\\s*[/／、]\\s*未核(?:实|验)","付款未核实，无法确认是否已付款");lines[i]=qualify(lines[i],PAYMENT_ASSERTION,"缺少付款记录，无法确认是否已支付");}
            changed|=!before.equals(lines[i]);
        }
        return new Result(String.join("\n",lines),changed);
    }
    private static String qualify(String line,Pattern assertion,String replacement) {
        var m=assertion.matcher(line);var out=new StringBuilder();int end=0;
        while(m.find()) {
            String prefix=line.substring(Math.max(0,m.start()-18),m.start());
            if(prefix.matches("(?s).*(?:不能|不可|无法|不应|不要|不代表|不等于|不足以).{0,10}$"))continue;
            out.append(line,end,m.start()).append(replacement);end=m.end();
        }
        return out.append(line.substring(end)).toString();
    }
}
