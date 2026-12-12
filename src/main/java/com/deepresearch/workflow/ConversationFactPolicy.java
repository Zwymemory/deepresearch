package com.deepresearch.workflow;

import java.util.regex.Pattern;

/** Checks what the cited clause actually asserts, independently of model labels. */
final class ConversationFactPolicy {
    static final int VERSION=2;
    private static final String UNITS="毫秒|分钟|小时|毫升|公斤|个月|元|克|人|间|晚|天|月|年|个|秒|%";
    private static final Pattern CHANGE=Pattern.compile("更正|改为|改成|调整为|更新为|(?:由|从).{0,16}改|改[0-9零一二三四五六七八九十]|设为|定为|确定为");
    private static final Pattern REQUEST=Pattern.compile("请|要求|请求|复盘|回忆|回查|取回|演算|计算|核算|做(?=[零一二三四五六七八九十百千万两0-9])|列出|输出|给出|解释|说明|假设|反事实|举例|例如|是不是|是否|是多少|是什么");
    private static final Pattern REJECTED=Pattern.compile("不采纳|未采纳|不采用|未获批准|不能覆盖|不得覆盖|不应覆盖|不是.{0,10}更正|未经.{0,10}确认");
    private static final Pattern ALTERNATIVE=Pattern.compile("草稿|假设|反事实|错误|候选|建议|示例|例子");
    static String clause(String source,String quote,String value) {
        int q=source.indexOf(quote),v=quote.indexOf(value);if(q<0||v<0)return "";
        int at=q+v,start=at,end=at+value.length();
        while(start>0&&"。；;\n，,！？?".indexOf(source.charAt(start-1))<0)start--;
        while(end<source.length()&&"。；;\n，,！？?".indexOf(source.charAt(end))<0)end++;
        return source.substring(start,end);
    }
    /** Widen a bare number only to an exact source token, never manufacture a unit. */
    static String sourceValue(String value,String quote) {
        if(!value.matches("[0-9]+(?:\\.[0-9]+)?"))return value;
        var m=Pattern.compile("(?<![0-9.])"+Pattern.quote(value)+"(?![0-9.])\\s*(?:"+UNITS+")").matcher(quote);
        String found=null;
        while(m.find()){if(found!=null&&!found.equals(m.group()))return value;found=m.group();}
        return found==null?value:found;
    }
    static boolean asserted(String field,String value,String state,String quote,String source) {
        String c=clause(source,quote,value);if(c.isBlank())return false;
        // Denying a proposed/example value is not a retraction of the confirmed field.
        if(REJECTED.matcher(source).find()&&ALTERNATIVE.matcher(source).find())return false;
        if("retracted".equals(state))return Pattern.compile("撤回|取消|作废|废止|不再采用").matcher(c).find();
        if(Pattern.compile("假设|反事实|举例|例如").matcher(c).find())return false;
        if(field.matches(".*(?:原方|原始|基准|基础).*(?:人数|份数|人份).*")) {
            if(!Pattern.compile("原方|原始配方|基准配方|基础配方").matcher(c).find())return false;
        }
        if(CHANGE.matcher(c).find())return !c.contains("？")&&!c.contains("?");
        if(REQUEST.matcher(c).find()) {
            // Explicit restrictions can be expressed as requests, unlike requests to explain them.
            return field.matches(".*(?:权限|约束|限制|规则|要求).*")
                &&value.matches(".*(?:禁止|不得|不允许|不要|必须|需经|只可|仅可).*")
                &&!Pattern.compile("解释|说明|回忆|回查|假设|是否").matcher(c).find();
        }
        return true;
    }
    private ConversationFactPolicy(){}
}
