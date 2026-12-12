package com.deepresearch.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import java.nio.charset.StandardCharsets;
import java.util.*;
import java.util.regex.Pattern;
import static com.deepresearch.evidence.EvidenceJson.*;

/** Extractive, bounded source passages. Offsets are Java UTF-16 indices into the original field. */
final class ConversationHistoryText {
    private ConversationHistoryText() {}
    record Passage(int start,int end,String text) {}
    private static final Pattern CRITICAL=Pattern.compile("\\d|禁止|不能|不得|必须|更正|改为|改成|未验证|未完成|尚未|未知|人工确认");
    private static final Set<String> STOP=Set.of("回到","最早","最初","最开","开始","刚才","之前","这个","那个","请按","请问","给我","什么","多少","我们","一个","一下","需要","请给","不要","原来","最终","后来");
    static List<Passage> passages(String text) {
        var out=new ArrayList<Passage>();int from=0;
        for(int i=0;i<=text.length();i++) {
            if(i==text.length()||text.charAt(i)=='\n') {
                int end=i;while(from<end&&Character.isWhitespace(text.charAt(from)))from++;
                while(end>from&&Character.isWhitespace(text.charAt(end-1)))end--;
                for(int start=from;start<end;) {
                    int stop=start,used=0,lastBoundary=-1;
                    while(stop<end) {int cp=text.codePointAt(stop),n=new String(Character.toChars(cp)).getBytes(StandardCharsets.UTF_8).length;if(used+n>1800)break;used+=n;stop+=Character.charCount(cp);if("。！？；.!?;".indexOf(cp)>=0&&!(cp=='.'&&stop>start+1&&stop<end&&Character.isDigit(text.charAt(stop-2))&&Character.isDigit(text.charAt(stop))))lastBoundary=stop;}
                    if(stop<end&&lastBoundary>start)stop=lastBoundary;
                    if(stop<end&&token(text.charAt(stop-1))&&token(text.charAt(stop))) {
                        int safe=stop;while(safe>start&&token(text.charAt(safe-1))&&stop-safe<128)safe--;
                        if(safe>start&&stop-safe<128)stop=safe;
                    }
                    out.add(new Passage(start,stop,text.substring(start,stop)));start=stop;
                }
                from=i+1;
            }
        }
        return out;
    }
    private static boolean token(char c){return c<128&&(Character.isLetterOrDigit(c)||".:/-_,%".indexOf(c)>=0);}
    static List<String> terms(String question) {
        var important=new LinkedHashSet<String>();
        for(var group:List.of(List.of("成本","费用","预算","一次性","每月","月费","观察期","总额","余量"),
                List.of("端口","服务","前端","后端","数据库","本地模型"),List.of("备份","恢复","保留期","保留","时间")))
            if(group.stream().anyMatch(question::contains))important.addAll(group);
        var latin=Pattern.compile("[A-Za-z0-9_][A-Za-z0-9_.:-]{1,40}").matcher(question);
        while(latin.find())important.add(latin.group().toLowerCase(Locale.ROOT));
        var han=Pattern.compile("[\\p{IsHan}]{2,}").matcher(question);var candidates=new LinkedHashSet<String>();
        while(han.find()){String word=han.group();for(int i=0;i<word.length()-1;i++){String term=word.substring(i,i+2);if(!STOP.contains(term))candidates.add(term);}}
        var all=new ArrayList<>(candidates);int slots=Math.max(0,48-important.size());
        if(all.size()<=slots)important.addAll(all);else for(int i=0;i<slots;i++)important.add(all.get((int)((long)i*(all.size()-1)/Math.max(1,slots-1))));
        return important.stream().limit(48).toList();
    }
    static int score(String text,List<String> terms) {
        String lower=text.toLowerCase(Locale.ROOT);int score=0;
        for(String term:terms)if(lower.contains(term))score+=term.length()>2?5:3;
        return score;
    }
    static int importance(String text) {
        if(!CRITICAL.matcher(text).find())return 0;
        int score=1;var numbers=Pattern.compile("\\d+(?:[.:/-]\\d+)*").matcher(text);while(numbers.find())score+=2;
        for(String term:List.of("一次性","每月","月费","成本","预算","端口","备份","保留","禁止","更正","改为","人工确认"))if(text.contains(term))score+=5;
        return score;
    }
    static List<Passage> ranked(String text,List<String> terms) {
        return passages(text).stream().filter(p->terms.isEmpty()?importance(p.text())>0:score(p.text(),terms)>0)
            .sorted(Comparator.<Passage>comparingInt(p->score(p.text(),terms)*10+importance(p.text())).reversed().thenComparingInt(Passage::start)).toList();
    }
    static JsonNode quote(String id,Passage p){return object("turnId",id,"text",p.text(),"start",p.start(),"end",p.end(),"offsetUnit","utf16");}
    static boolean sameQuestion(String left,String right){String normalized=right.replaceAll("\\s+","");return normalized.codePointCount(0,normalized.length())>=24&&left.replaceAll("\\s+","").equals(normalized);}
    static boolean balanced(String text) {
        var stack=new ArrayDeque<Character>();String opens="（([【",closes="）)]】";
        for(char c:text.toCharArray()){int i=opens.indexOf(c),j=closes.indexOf(c);if(i>=0)stack.push(c);else if(j>=0&&(stack.isEmpty()||stack.pop()!=opens.charAt(j)))return false;}
        return stack.isEmpty();
    }
}
