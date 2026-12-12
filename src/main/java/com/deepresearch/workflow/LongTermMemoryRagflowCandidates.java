package com.deepresearch.workflow;

import com.deepresearch.service.RagflowClient;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

/** Optional existing-KB ranking. Remote text never becomes a descriptor or original. */
@Component
public class LongTermMemoryRagflowCandidates {
    private final RagflowClient client;
    private final boolean enabled;
    public LongTermMemoryRagflowCandidates(RagflowClient client,
            @Value("${deepresearch.memory.long-term-ragflow-candidates:false}") boolean enabled) {
        this.client=client;this.enabled=enabled;
    }
    record Ranked(List<LongTermMemoryService.Material> materials,String mode,String reason) {
        Ranked {materials=List.copyOf(materials);}
    }
    Ranked rank(String question,List<LongTermMemoryService.Material> materials) {
        if(!enabled)return new Ranked(materials,"local_only","RAGFLOW_DISABLED");
        var allowed=new HashMap<String,LongTermMemoryService.Material>();var documents=new java.util.LinkedHashSet<String>();
        var scopedDatasets=new java.util.LinkedHashSet<String>();
        Set<String> datasets=Set.copyOf(client.datasets());
        for(var material:materials) {
            var remote=material.source().remote();if(remote==null||!datasets.contains(remote.path("dataset_id").asText()))continue;
            String key=remote.path("dataset_id").asText()+":"+remote.path("document_id").asText()+":"+remote.path("chunk_id").asText();
            allowed.put(key,material);documents.add(remote.path("document_id").asText());scopedDatasets.add(remote.path("dataset_id").asText());
        }
        if(documents.isEmpty())return new Ranked(materials,"local_only","RAGFLOW_NO_AUTHORIZED_LOCATOR");
        try {
            client.requireConfigured();
            // Use the existing transport with an explicitly narrowed dataset scope.
            // The generic KB method uses all configured datasets and an optional
            // expansion flag, neither of which is appropriate for private recall.
            var response=client.request("POST","/api/v1/retrieval",Map.ofEntries(
                Map.entry("question",question),Map.entry("dataset_ids",List.copyOf(scopedDatasets)),
                Map.entry("document_ids",List.copyOf(documents)),Map.entry("page",1),Map.entry("page_size",20),
                Map.entry("knn_top_k",20),Map.entry("knn_num_candidates",40),Map.entry("rerank_candidates_count",20),
                Map.entry("keyword",false),Map.entry("include_knowledge_compilation",false),Map.entry("similarity_threshold",0.2)));
            var chunks=response.path("chunks");if(!chunks.isArray())return new Ranked(materials,"local_only","RAGFLOW_UNAVAILABLE");
            var scores=new HashMap<String,Double>();
            for(var chunk:chunks) {
                String key=chunk.path("dataset_id").asText()+":"+chunk.path("document_id").asText()+":"+chunk.path("id").asText();
                var material=allowed.get(key);if(material==null)continue;
                // Identity already includes authoritative local document version/hash.
                // Remote preview/version labels have no authority and are never copied.
                double score=chunk.path("similarity").asDouble(0);if(!Double.isFinite(score))continue;
                scores.merge(material.entry().id(),score,Math::max);
            }
            if(scores.isEmpty())return new Ranked(materials,"local_only","RAGFLOW_NO_MATCH");
            var ranked=new ArrayList<>(materials);
            ranked.sort(Comparator.comparingDouble((LongTermMemoryService.Material m)->scores.getOrDefault(m.entry().id(),-Double.MAX_VALUE)).reversed());
            return new Ranked(ranked,"local_with_ragflow_candidates",null);
        } catch(RuntimeException unavailable) {return new Ranked(materials,"local_only","RAGFLOW_UNAVAILABLE");}
    }
}
