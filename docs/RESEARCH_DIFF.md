# 如何核对两轮研究的结论

如果一份手册修订了，而测试结果也变了，读者需要同时看到旧结论当时依据了什么、新报告用了哪些原文，以及哪些差异仍需人工确认。对比页从两次已发布的研究读取这些信息，不会把旧报告重新送给模型生成解释。

## 先看一个可重复的例子

在仓库根目录执行 `npm --prefix frontend ci` 和 `npm --prefix frontend run dev`，打开 [离线对比页](http://127.0.0.1:5173/app/?state=diff)。两轮均为[合成样本](../frontend/src/demo/diffPreview.ts)，所有标题、日期、实验和指纹都是示意数据。

| 选择的结论 | A 轮 | B 轮 | 如何解读 |
| --- | --- | --- | --- |
| 超时自动重试一次 | 初版手册支持 | 修订手册及 60 秒观察反驳 | 判定改变。实验只覆盖观察窗口，不能单凭这次试验推断任何时间都不会重试。 |
| 重复提交只生成一个任务 | 规则支持 | 同一规则和新增重放试验支持 | 依据变化，判定未变。 |
| 保留时间 | 保留 7 天 | 至少保留 7 天 | 同一范围内的表述不同，需对读。 |
| 手动重试沿用编号 | 无唯一匹配 | 支持 | 仅 B 轮，不能推断功能刚上线。 |
| 管理员可以取消排队任务 | 支持 | 无唯一匹配 | 仅 A 轮，不能推断能力被移除。 |
| 导出格式为 CSV | 支持 | 支持 | 已比较的证据关系与判定都没变。 |

交换 A、B 可以从相反方向审查。勾选「隐藏未变化」只影响列表显示。点开「核对出处」可查看快照与引文 SHA-256、原文区间、证据版本和核验策略。区间为 Unicode 码点的左闭右开区间。真实数据中，长引文可能只保留指纹和位置。

## 怎样比较自己的两轮研究

1. 按[本机服务指南](../scripts/LOCAL_SERVICES.md)准备后端和凭证。真实运行需开启 `deepresearch.workflow.enabled` 与 `deepresearch.agent.evidence.enabled`。React 单独运行，开发代理见[前端说明](../frontend/README.md)。
2. 在「自主研究（候选）」完成一次研究，保存进度或确认自动保存成功。在「研究档案」打开该项目，载入历史进度，在此项目继续研究。建议保留原命题、产品版本与适用条件，再加入希望核查的新来源或反例。
3. 第二轮报告保存后打开「研究档案」，选择「对比两轮研究」。A 轮可选有其他可比记录的项目，B 轮只显示相同项目的其他候选。A 和 B 表示阅读方向，页面不推断时间先后。
4. 定位发生变化的结论，检查引用关系与采纳状态。例如某段原文仍然出现，但已从“采纳”改为“排除”，不能继续把它当成本次判定的依据。

档案只展示当前用户可访问的最近候选，默认最多 20 条。页面先用保存时的状态筛选 `SUCCEEDED` 或 `INSUFFICIENT_EVIDENCE`。若进度保存得太早，可在报告终态重新保存。历史批注、摘要与进度条目只用于选择研究，不参与判断。

## 数据如何流动

```mermaid
sequenceDiagram
    actor User as 读者
    participant UI as 研究档案
    participant API as Java 证据接口
    participant DB as PostgreSQL
    User->>UI: 选择同一项目的 A 与 B
    loop 每轮独立鉴权
        UI->>API: GET /api/research/workflows/{runId}/evidence
        API->>DB: 限定租户、所有者、项目、运行
        DB-->>API: 记录、回执与发布证明
        API-->>UI: evidence-view/1 或明确失败
    end
    UI->>UI: 按研究范围与原文关联，核对引文差异
    UI-->>User: 并列两轮记录，标出不可比项
```

- [后端](../src/main/java/com/deepresearch/evidence/publicview/EvidenceViewService.java)为 `evidence-view/1` 的每条 claim 增加 `comparisonKey`。这是 `claim-scope/1` 规范化 JSON 的 SHA-256，绑定租户、所有者、项目、论断类型、研究对象、版本、有效时间与条件集合。条件去重后排序，已知时间归一到同一时刻。未知值保持未知，两轮同为未知不意味着现实中一定适用。
- [前端](../frontend/src/domain/researchDiff.ts)先对范围标识和结论原文做唯一匹配，标点、空格和数字均不模糊处理。判定变化优先归类。匹配后同一范围若恰好各剩一条，只作为待对读候选。其余逐条保留在所属轮次。跨轮不使用生成的 claim ID、引用编号、标题或排列顺序。
- 每轮内部按 `(evidenceId, evidenceVersion)` 精确关联证据。跨轮按 `(kind, sourceId)` 分组，对比快照、引文哈希与位置、支持或反驳关系、采纳状态及核验策略版本。重复出现的完全相同记录只计一次。相同标题不代表同一来源，来源数也不代表独立作者数。
- 受控观察可能来自文件读取或测试。重复试验可以生成不同回执 ID，回执更换本身不能证明代码或测试结果变化。若两轮判定不同但缺少可见差异，页面会明确说明原因未知。

## 看不到对比时

| 表现 | 含义与处理 |
| --- | --- |
| 没有两轮可选 | 检查项目是否相同、保存时是否到达终态，以及两条记录是否仍在可见候选内。 |
| 缺少范围标识 | 旧版后端可能不提供 `comparisonKey`。升级服务后重新读取，无需重写历史报告。 |
| 证据视图不可用 | 固定工作流不提供此视图。检查所选身份、证据功能开关与记录完整性，详见[接口契约](agent/FRONTEND_EVIDENCE_READ_API_2026-10-03.md)。 |
| 已有报告，仍提示记录不完整 | 两轮均需 `AVAILABLE`、`completeProjection=true`、`FINALIZED_REPORT`。有未完成读取或超限时，即使部分结论已发布，也不做局部对比。 |
| 记录不匹配或缺失 | 只比较 `IN_FINALIZED_REPORT` 的论断。身份错误、版本缺失、判定或处置不一致时整次停止，不把缺失数据当作结论消失。 |

## 验证

在仓库根目录执行。前两项无需模型，HTTP 集成测试需要 Docker。

```bash
npm --prefix frontend test -- src/domain/researchDiff.test.ts
mvn -Dtest=ClaimComparisonKeyTest test
mvn -Pintegration -Dtest=ClaimComparisonKeyTest -Dit.test=EvidenceViewHttpIT verify
```

[浏览器脚本](../scripts/frontend-preview/check-research-diff.mjs)验证离线模式、受控模拟 API、权限错误、错误运行标识与不完整视图。需要 Node 24、本机 Chromium 和 `playwright-core`。先启动 Vite，再在另一终端运行以下命令。若未安装匹配的 Chromium，可设置 `CHROME_PATH` 指向已安装的 Chrome 可执行文件。

```bash
PLAYWRIGHT_CORE=/path/to/playwright-core node scripts/frontend-preview/check-research-diff.mjs
```

浏览器脚本不会发起真实研究。Java 集成测试使用独立数据库检查接口，两种测试均不衡量模型准确率。
