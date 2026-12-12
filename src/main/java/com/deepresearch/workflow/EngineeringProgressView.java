package com.deepresearch.workflow;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.util.List;
import static com.deepresearch.evidence.EvidenceJson.*;

/** A derived historical view; authenticated full source snapshots remain archived. */
final class EngineeringProgressView {
    static final String POLICY="engineering-progress-snapshot/1";
    private EngineeringProgressView() { }
    static JsonNode record(JsonNode source) {
        var snapshot=(ObjectNode)source.deepCopy();int omitted=0;
        for(String field:List.of("completed_work","historical_completed_work","unresolved_questions")) {
            for(var goal:snapshot.path(field)) if(goal instanceof ObjectNode item) {
                for(String key:List.of("task_id","taskId")) if(item.remove(key)!=null)omitted++;
                for(var criterion:item.path("criteria")) if(criterion instanceof ObjectNode detail)
                    for(String key:List.of("criterion_id","criterionId","checkIds","claimIds"))
                        if(detail.remove(key)!=null)omitted++;
            }
        }
        return object("source_run_id",source.path("source_run_id"),
                "source_snapshot_sha256",sha(canonical(source)),
                "snapshot_sha256",sha(canonical(snapshot)),"snapshot",snapshot,
                "projection_policy",POLICY,"omitted_native_binding_fields",omitted);
    }
    static boolean matches(JsonNode full,JsonNode projected) {
        return canonical(record(full)).equals(canonical(projected));
    }
}
