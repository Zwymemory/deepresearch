# 从一份来源反查所有相关结论

在 [离线示例](http://127.0.0.1:5173/app/?state=wiki) 里打开「归档规则」。同一份材料关联了“保留 7 天”和“至少保留 7 天”。两种说法分别建页，便于追查一次修订影响了谁。再看导出超时的条目，可以沿三轮判定找到原始引文、反证和未解决的分歧。示例数据全部为合成数据，启动方式见 [README](../README.md#一分钟演示)。

![项目证据 Wiki 的结论目录、判定轨迹和引文](images/evidence-wiki.png)

## 为什么保留 RAG

| 要回答的问题 | 路径 | 主要风险 |
| --- | --- | --- |
| 手册现在怎么写？ | 本轮重新检索、读取原文，并核验来源可用性 | 旧索引、截断、漏召回 |
| 团队上次依据什么得出这个结论？ | 在所选报告上构建证据 Wiki，按结论翻阅历史 | 同义改写会分成不同页，保留原文供对读 |
| 一份资料修订了，优先复查哪些判断？ | 通过来源反向索引找到关联页面，核对每轮快照和处置 | 引用过的资料可能已被排除，关联不等于依赖或因果 |

这是按需构建的只读索引。每次读取重新校验权限，不调用生成模型，不复制一份可漂移的事实库。它已经具有“结论页 ↔ 来源”的图结构，每条边带着轮次、引用、判定和证据处置。它没有做实体消歧、自动合并同义词或全库多跳推理。历史目录只能提出复查线索，重新研究时仍须核验。是否要引入独立图数据库，取决于跨项目权限、查询深度和规模测试。

## 使用真实报告

按[本地服务指南](../scripts/LOCAL_SERVICES.md)启用工作流和自主研究证据视图，使用同一身份在同一项目完成并保存至少两轮自主研究。从「研究档案」打开「项目证据 Wiki」，依次选择 2 至 8 轮。页面按选择顺序展示，未出现的记录不推定为失效。两轮之间的逐项变化见[研究对比](RESEARCH_DIFF.md)。

```http
GET /api/research/projects/{projectId}/wiki?runId={first}&runId={second}
Authorization: Bearer <user-token>
```

- [查询与授权](../src/main/java/com/deepresearch/evidence/publicview/EvidenceViewQuery.java)先核对整组选项的租户、用户和项目，再在同一只读、可重复读事务里获取各轮已封存完整证据。没有自动补全残缺数据的分支。
- [建页算法](../src/main/java/com/deepresearch/evidence/publicview/ProjectWikiService.java)只接收进入最终报告的论断。范围键、类型和结论原文完全一致才归为一页。同轮重复出现时逐条拆页，标记 `ambiguous`。来源由 `kind` 和 `sourceId` 标识，快照、标题与链接以每次引用为准。标题或链接有冲突时公共值留空。
- [返回结构](../src/main/java/com/deepresearch/evidence/publicview/ProjectWikiDtos.java)使用 `project-evidence-wiki/1`，`trustedAsEvidence=false`。页面包含各轮的判定和引文，来源的 `pageIds` 指回引用它的页面。[前端](../frontend/src/domain/projectWiki.ts)复核请求范围、反向关联和数据形状。搜索只在选中的页面与来源里进行。
- 轮次重复、形式错误或数量越界返回 400。项目或轮次不属于当前身份返回 404。报告不完整、缺少范围键、未含已发布的论断、完整性问题或总响应超过 2 MiB 时整次返回 409。服务关闭返回 503。

## 回归验证

仓库根目录执行。HTTP 测试需要 Docker，浏览器脚本需要本地 Vite 和 Chromium，可设置 `CHROME_PATH`。

```bash
mvn -Pintegration -Dtest=ProjectWikiServiceTest -Dit.test=EvidenceViewHttpIT verify
npm --prefix frontend test -- src/domain/projectWiki.test.ts
PLAYWRIGHT_CORE=/path/to/playwright-core node scripts/frontend-preview/check-evidence-wiki.mjs
```

HTTP 测试使用合成封存记录和独立 PostgreSQL。浏览器测试使用模拟接口，包含拒绝访问、轮次错序、反向链接缺失、切换身份和窄屏布局。
