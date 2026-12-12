package com.deepresearch.workflow;

import java.util.*;
import java.util.regex.Pattern;

/** Reserve the latest applicable representative of each critical output dimension.
 * Full, versioned records are retained; this never invents a shortened preference. */
final class PersonalMemoryPriority {
    // Shared by PostgreSQL candidate ordering and the in-memory bounded selector.
    static final List<String> DIMENSIONS=List.of(
        "末尾|结尾|最后一行|后缀|签名|尾注|footer|suffix|signature|end .*with",
        "隐私|保密|敏感|泄露|凭据|密钥|privacy|confidential|credential",
        "输出语言|回复语言|回答语言|中文|英文|汉语|英语|language|chinese|english");
    static int dimension(Map<String,Object> row) {
        if(!Set.of("preference","constraint").contains(row.get("kind")))return -1;
        String text=row.get("memory_key")+" "+row.get("content");
        for(int i=0;i<DIMENSIONS.size();i++)if(Pattern.compile(DIMENSIONS.get(i),Pattern.CASE_INSENSITIVE).matcher(text).find())return i;
        return -1;
    }
    static String sqlDimension() {
        var sql=new StringBuilder("CASE WHEN kind IN ('preference','constraint') THEN CASE ");
        for(int i=0;i<DIMENSIONS.size();i++)sql.append("WHEN memory_key||' '||content ~* '").append(DIMENSIONS.get(i)).append("' THEN ").append(i).append(' ');
        return sql.append("ELSE -1 END ELSE -1 END").toString();
    }
    static List<Map<String,Object>> order(List<Map<String,Object>> candidates,String question) {
        Comparator<Map<String,Object>> recency=Comparator
            .comparingInt((Map<String,Object> r)->"project".equals(r.get("scope"))?0:1)
            .thenComparing(r->PersonalMemoryService.instant(r.get("updated_at")),Comparator.reverseOrder())
            .thenComparing(r->r.get("memory_id").toString());
        var pinned=new TreeMap<Integer,Map<String,Object>>();
        for(var row:candidates) {
            int dim=dimension(row);if(dim<0)continue;
            var old=pinned.get(dim);if(old==null||recency.compare(row,old)<0)pinned.put(dim,row);
        }
        var result=new ArrayList<>(pinned.values());
        var ids=new HashSet<Object>();result.forEach(row->ids.add(row.get("memory_id")));
        candidates.stream().filter(row->!ids.contains(row.get("memory_id")))
            .sorted(Comparator.comparingInt((Map<String,Object> r)->"constraint".equals(r.get("kind"))?0:"preference".equals(r.get("kind"))?1:2)
                .thenComparing(Comparator.comparingDouble((Map<String,Object> r)->LearningNoteText.score(question,r.get("memory_key")+" "+r.get("content"))).reversed())
                .thenComparing(recency)).forEach(result::add);
        return result;
    }
    private PersonalMemoryPriority(){}
}
