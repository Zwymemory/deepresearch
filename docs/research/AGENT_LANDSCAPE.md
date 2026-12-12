# 研究助手该记住什么，何时回查原文？

如果修订版推翻了旧手册，系统能否解释上次为什么那样答，同时避免把旧依据当成今天的事实？

**本项目保留原文检索，给反复研究的主题提供可重建的[证据 Wiki](../EVIDENCE_WIKI.md)。** 等到问题需要沿多条关系追溯某个时间点，再评估时序图。

## 近一个月里，开发者担心什么

检索窗口为 2026-11-12 至 2026-12-12，优先阅读最近半个月的原帖和评论。下表按主帖日期列出四个与项目相关的讨论。这是有目的的选样，三条来自同一社区，不能据此估算问题发生率。

| 日期与讨论 | 讨论中提出的问题 | 证据边界 |
| --- | --- | --- |
| 12-10 · [Reddit 讨论 DejaVuBench](https://www.reddit.com/r/AI_Agents/comments/1yhtu6g/nvidias_new_agent_memory_benchmark_memory_doubled/) | 一次有效的做法，写入长期记忆后可能丢失适用条件。有人建议同时给出新旧规则，再看系统引用哪一条。 | [12-07 的预印本](https://arxiv.org/abs/2612.10884)报告了不同随机种子间的波动。研究对象是超长任务流，标题中的倍数不能外推到两轮文献核查。 |
| 12-09 · [Reddit 讨论上线后的可靠性](https://www.reddit.com/r/AI_Agents/comments/1yh1068/what_are_the_biggest_challenges_when_building/) | 工具写入成功、检查点尚未保存，进程就重启了。恢复时怎样避免重复执行，又能核实最终状态？ | 评论给出故障注入思路，部分跟帖推介自家工具。帖子没有提供可比较的故障统计。 |
| 12-08 · [Reddit 讨论项目与角色记忆](https://www.reddit.com/r/AI_Agents/comments/1yg5xfn/agents_memory_suggestions_and_opinions/) | 有人主张按项目和角色挑选资料，也有人用有日期、互相链接的 Markdown 页面，定期清理重复项。 | 主要是编码场景的个人经验，未在相同语料和预算下比较 Wiki 与原文检索。 |
| 12-06 · [Hacker News 讨论记忆压缩](https://news.ycombinator.com/item?id=50779419) | [12-07 的一条回复](https://news.ycombinator.com/item?id=50792161)描述了助手把探索性提议当成已同意的决定，还按过时说明运行工具。 | 这是个人经历，无法区分错误发生在写入、召回还是模型采纳时。实验应该分开记录这三步。 |

## 哪些实现值得借鉴

下表核对的是截至 2026-12-12 可读的上游设计、文档与代码。社区讨论的日期窗口不限制设计文档的发表时间。右列区分已落地的做法与后续实验。

| 参考 | 能直接核对的机制 | 在 DeepResearch 中怎样验证 |
| --- | --- | --- |
| [vLLM Semantic Router 配置](https://github.com/vllm-project/semantic-router/blob/main/config/config.yaml)与[路由过程](https://vllm-sr.ai/docs/overview/signal-driven-decisions/) | 分别计算关键词等确定性信号与模型判断，再按逻辑条件和优先级作决策。上游主要选择推理后端。 | 将“是否需要补查”和“允许访问什么来源”分开。用[意图测试](../../src/test/java/com/deepresearch/workflow/ConversationIntentTest.java)对照“不要联网，解释术语”和“不要联网，改查知识库”。[本地模型实验](../../tools/intent/mlx/README.md)中两次高置信误判说明授权不能只看模型分数。 |
| [Karpathy 的 LLM Wiki 原稿](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f) | 这是一份设计说明。原始来源保持只读，模型维护互链页面、内容索引和时间日志，定期查找冲突和过期内容。 | [当前实现](../EVIDENCE_WIKI.md)从获准读取的 2 至 8 轮封存报告按需生成只读索引。每页附轮次、适用条件、来源快照和引用定位。自动改写与定期清理留给后续实验。 |
| [Graphiti 的关系定义](https://github.com/getzep/graphiti/blob/main/graphiti_core/edges.py)与[时序图说明](https://github.com/getzep/graphiti) | 关系可指向来源事件。`valid_at`、`invalid_at` 表示事实的有效期，`expired_at` 记录系统何时将关系标为失效。 | 设计一条延迟收录的修订。分别问“当时生效的规则是什么”和“当时系统已经看过什么”。只有前者应受事后补录影响。 |
| [Langfuse 实验接口](https://langfuse.com/docs/evaluation/experiments/experiments-via-sdk)与[Python 实现](https://github.com/langfuse/langfuse-python/blob/main/langfuse/_client/client.py) | `run_experiment` 支持逐条和整组评分。使用本地数据集时，实验数据仍会发送给配置的 Langfuse 实例。 | 先用本地文件保存合成用例 ID、预期来源、实际命中、耗时和错误类型。若以后接入追踪系统，单独审查发送字段与保留期限。 |
| [Dify 检索节点](https://github.com/langgenius/dify/blob/1.21.0/api/core/workflow/nodes/knowledge_retrieval/knowledge_retrieval_node.py)与[节点文档](https://docs.dify.ai/en/cloud/use-dify/nodes/knowledge-retrieval) | 节点可按元数据筛选文档，再对多库结果重排。 | 同一手册的两个版本同时命中时，记录筛选前后的来源 ID。单独检验范围和权限，避免把排名第一当成采纳理由。 |

**Dify 由 [LangGenius](https://github.com/langgenius) 维护。** [官方仓库](https://github.com/langgenius/dify)于 12-11 发布了 [1.21.0](https://github.com/langgenius/dify/releases/tag/1.21.0)，新增单次运行中每项工具的调用上限等功能。本仓库[固定工作流的历史记录](../WORKFLOW_GUIDE.md)使用 Dify 1.17.0。新版兼容性需要另测。

## 怎样判断 RAG、Wiki 和图各自值不值得做

目前，[项目记忆](../RESEARCH_RUNTIME.md)提供待回查的线索。[可选的 RAGFlow 排序](../../src/main/java/com/deepresearch/workflow/LongTermMemoryRagflowCandidates.java)只对已获准的候选项调整次序。[两轮对比](../RESEARCH_DIFF.md)按范围和结论原文做唯一匹配。RAG 与只读 Wiki 均已实现。将 Wiki 接入生成环节和引入时序图仍是待验证的选择，以下三组质量对照尚未运行。

| 方案 | 最适合回答 | 新增成本与典型误差 |
| --- | --- | --- |
| A · 仅检索原始材料，再据原文作答（RAG） | “哪一段写了超时会重试？” | 每次重新查找。措辞相近的过时版本可能挤掉新版本。 |
| B · A 加可重建的主题 Wiki | “过去三轮都查了什么，哪条争议还没解决？” | 要更新索引和反向链接。摘要可能漏掉前提，来源撤回后派生页也要同步失效。 |
| C · A 加带有效期的关系图 | “修订生效时，哪些产品版本依赖受影响的规则？” | 要维护实体对应、关系时间和来源。误合并同名产品可能影响整条查询路径。 |

### 最小对照实验

从[演示用例](../../README.md#一分钟演示)延伸出五种变化，预先标注每个问题应查到的来源和预期判定。

1. 只补充一份支持原结论的独立证据，判定应保持。
2. 在同一范围内给出纠正旧说法的新证据，应能同时定位两轮原文。
3. 只变更适用版本或生效时间，应分开展示。
4. 撤销某来源的读取权限，未授权正文不得从旧摘要或图关系重新出现。
5. 产品甲、乙依赖同一组件的不同版本。周三才收录周一生效的修订，只影响甲的版本。分别询问周二哪些产品受影响、周二报告能否引用这份修订。前者应答甲，后者应答不能。

三组使用相同的来源快照、访问权限、问题、模型、提示和上下文预算。B、C 只帮助查找候选，最终引用都要回到原文。每个用例重复运行，报告每次结果及波动，另计建索引、更新和查询三个阶段的开销。

- **检索**计算前五项覆盖了多少应命中的授权来源，按当前版和历史版分别统计。
- **采纳**逐条核对引用位置与版本，记录错误沿用旧规则、把范围变化判成反转、遗漏反证的次数。证据不足的回答单列。
- **取舍**若 B 只减少查询开销却增加更多维护成本，保留 A。若 C 在时序和多跳问题上没有稳定改善，暂缓引入图数据库。任何一次越权回显都应阻止启用相应方案。

现有[记忆边界测试](../../src/test/java/com/deepresearch/workflow/LongTermMemoryTest.java)和[对比测试](../../frontend/src/domain/researchDiff.test.ts)可以验证部分基础约束。三组方案是否改善研究质量，需要上述对照实验另行回答。
