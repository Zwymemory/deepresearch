# DeepResearch

[![CI](https://github.com/Zwymemory/deepresearch/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Zwymemory/deepresearch/actions/workflows/ci.yml)
[![License MIT](https://img.shields.io/badge/license-MIT-507153)](LICENSE)

**同一个问题，上次有证据支持，这次为什么被反驳了？**

DeepResearch 是一个可续研的开源研究工作台。它保存每条结论、适用条件、判定和当时的证据快照。读者可以比较两轮报告，也可以从一份被修订的材料反查哪些结论值得重审。

[一分钟演示](#一分钟演示) · [两轮对比](docs/RESEARCH_DIFF.md) · [证据 Wiki](docs/EVIDENCE_WIKI.md) · [分流对照实验](docs/INTENT_COMPARISON.md) · [服务部署](scripts/LOCAL_SERVICES.md)

![两轮研究对比。A 轮依据初版手册支持自动重试，B 轮依据修订版和一次超时实验反驳同一结论。画面使用合成数据。](docs/images/research-diff.png)

## 一分钟演示

准备 Node.js 24 和 npm。首次安装需要下载依赖。演示使用仓库里的合成数据，无需密钥、模型服务或 Docker。

```bash
git clone https://github.com/Zwymemory/deepresearch.git
cd deepresearch/frontend
npm ci
npm run dev
```

打开 [两轮研究对比](http://127.0.0.1:5173/app/?state=diff)，或从[工作台首页](http://127.0.0.1:5173/app/?demo)进入离线示例。

1. **看判定改变。** A 轮依据初版手册，认定导出超时后会自动重试。B 轮读到修订版，还取得一份 60 秒观察记录。点开「核对出处」，查看引文位置和快照指纹。
2. **看依据变化。** 第二条关于重复提交的结论仍获支持。B 轮增加了一次重放实验，结论没变。
3. **找一句被改写的话。** “保留 7 天”和“至少保留 7 天”相差两个字。页面把它们列为「待对读」，交给读者判断含义是否相同。

示例有 6 个对照项。交换 A、B 后，新增和不再引用的方向会反转。对比只展示可观察的记录差异，不会重跑模型、改写报告或推断模型的内在动机。

## 从一个错例看系统怎么做决定

| 本机演示 | 试着做一次 | 实现原理 |
| --- | --- | --- |
| [意图分流回放](http://127.0.0.1:5173/app/?state=intent) | 勾选「只看错例」，选 003。用户不想翻旧手册，却要查官网。原规则跳过模型。看看复核后，为什么同一句话能转回研究？ | [六条漏判和两批新题](docs/INTENT_COMPARISON.md) |
| [三轮证据 Wiki](http://127.0.0.1:5173/app/?state=wiki) | 找到「归档规则」，看同一来源关联的两种保留期说法。再查导出超时，沿着三轮判定回看各自引文。 | [只读索引、权限和来源反向链接](docs/EVIDENCE_WIKI.md) |

![证据 Wiki 将三轮研究里的结论与来源放在一起，保留各轮引文。](docs/images/evidence-wiki.png)

### 需要查新资料，还是继续对话？

在真实工作台选择「先聊一轮」，可查看分流依据。默认使用规则，也可在服务端启用本机 Qwen3.5-4B LoRA 或 TypeSafe Jev，逐次选择。模型只给建议，点「带入研究表单」后还需确认检索范围和执行。直接提交研究仍保留原来的路径。

**原来有 6 条请求被规则提前拦下。** 例如“不要查公开课平台，改查学习中心知识库”，前半句排除了一个来源，后半句明确指定了另一个。现在先分句，再将可能需要新证据的完整请求交给已选定的分类模型复核。用户仍需确认执行。

| 合成问题 | 原规则 + Qwen | 严格复核 | 本机扩展复核 | 全量 Qwen 同阈值 |
| --- | ---: | ---: | ---: | ---: |
| 40 条旧题，复盘错误 | 32 | 38 | 38 | 38 |
| 72 条新题，检验严格复核 | 55 | 59 | 65 | 65 |
| 80 条独立确认题，检验扩展复核 | 58 | 60 | 63 | 63 |

表中为正确条数，澄清不算正确。扩展方案在看到 72 条结果后设计。在另 80 条确认题上，漏判从 19 降至 13，澄清从 3 增至 4，分类调用从 46 增至 75，误报均为 0。[完整对照报告](docs/INTENT_COMPARISON.md)包含逐条原因、评测边界和 TypeSafe Jev 的 78 次实测汇总。Jev 只按明确选择调用，本机分流不会自动外发给 Jev。

另有 60 条留出测试，在同一 MLX 4bit 基座上加载 LoRA 后，正确数从 44 提高到 58，交叉熵从 0.433 升到 0.451。少数误判的分数非常极端。这些数字衡量合成短句的分流表现，无法代表真实用户的研究成功率。[训练方法与错例](tools/intent/mlx/README.md) · [逐条预测](tools/intent/mlx/test-predictions.jsonl) · [Ollama 4B、9B 对照](docs/INTENT_ROUTING.md#已安装的-ollama-模型)

<details>
<summary>展开查看意图回放截图</summary>

![意图分流回放展示每条样例走过的分支和预期分类。](docs/images/intent-replay.png)

</details>

## 用自己的资料研究

| 想做的事 | 从哪里开始 |
| --- | --- |
| 比较两次真实研究 | 按[本机服务指南](scripts/LOCAL_SERVICES.md)配置 Java、Python、PostgreSQL、RAGFlow 和模型凭证。选择「自主研究（候选）」，完成后保存进度。在「研究档案」中载入同一项目继续研究，再点「对比两轮研究」。 |
| 从来源反查结论 | 在「研究档案」打开「项目证据 Wiki」，选择同一项目 2 至 8 轮已封存的自主研究。支持搜索标题与引文，按来源查看关联记录。 |
| 在对话中试用分流 | 按[分类服务说明](docs/INTENT_ROUTING.md)选择提供方。轻量对话会保存记录，回答和摘要可由外部模型生成。仅做离线演示时请使用上方示例链接。 |
| 使用已启动的后端 | 在 `frontend/` 执行 `DEEPRESEARCH_API_PROXY=http://127.0.0.1:8080 npm run dev`，打开 [真实工作台](http://127.0.0.1:5173/app/)，连接用户身份。React 独立构建。 |
| 复现固定编排和检索 | 见 [LangGraph、RAGFlow 与 Dify 指南](docs/WORKFLOW_GUIDE.md)。固定编排的报告可核对引用。跨轮比较需要自主研究的证据视图。 |
| 了解对话记忆和代码实验 | 见[运行机制](docs/RESEARCH_RUNTIME.md)。对话、个人偏好和项目实验各有 API 与启用条件。真实代码工作区需由服务端预先注册。 |

真实研究、资料入库和后台摘要可能产生费用。已有数据库升级前请先备份，新版 Flyway 迁移至 V34。请勿提交本地配置、凭证或真实会话数据。

## 一条结论如何进入对比页

```mermaid
flowchart LR
    U["React 工作台"] -->|先聊一轮| C["规则 / 可选意图模型"]
    C -->|建议补查，用户确认| J["Java · 身份与任务"]
    U -->|直接提交| J
    J --> P["Python · 规划与核查"]
    M["历史进度与纠正"] -->|提供线索| P
    P -->|受限工具调用| T["检索 / 原文 / 受控实验"]
    T --> E["来源快照与引文"]
    E --> V["Java · 核对证据与发布条件"]
    V --> R["封存报告与判定"]
    R -->|两次只读查询| D["按范围与原文对比"]
    R -->|选择 2 至 8 轮| W["证据 Wiki · 结论与来源互查"]
```

- **续研**会重新检查身份和来源可用性。旧进度能指出上次没查清什么，不能单独证明本轮结论。
- **核验**保留支持、反驳、争议和证据不足四类判定。被排除的材料与已采纳材料分别展示。任务预算耗尽时，草稿仍与正式报告分开。
- **对比**使用服务端生成的项目范围标识和逐字相同的结论原文。重复匹配、单侧记录和改写都不会计为判定改变。任一轮证据不完整时停止比较。
- **知识更新**保留 RAG 检索原文的路径。Wiki 从所选封存报告按需构建，记录当时的判断，只能作为下一轮的线索。一个来源关联多条结论时，可以顺着反向链接找到复查范围。
- **恢复**依赖持久任务、检查点、租约与写入校验。页面通过 SSE 游标续传，重连无需再次提交研究。

## 代码与验证

| 模块 | 阅读入口 |
| --- | --- |
| 意图与模型 | [Java 分流器](src/main/java/com/deepresearch/workflow/ConversationRouter.java) · [本机训练与服务](tools/intent/mlx/) · [策略回归](src/test/java/com/deepresearch/workflow/RouteAuditTest.java) |
| 论断与证据 | [Java 证据视图](src/main/java/com/deepresearch/evidence/publicview/) · [跨轮匹配与差异计算](frontend/src/domain/researchDiff.ts) · [对比界面](frontend/src/features/diff/) |
| 研究与工具 | [自主研究循环](workflow-service/src/deepresearch_workflow/agent_runtime.py) · [固定编排](workflow-service/README.md) · [Java 工具与 MCP](src/main/java/com/deepresearch/mcp/) |
| 检索与评测 | [项目知识包](docs/kb-project/) · [RAGFlow](integrations/ragflow/) · [精排服务](reranker-service/) · [历史评测口径](docs/evaluation/AGENT_EVALUATION_REPORT.md) |
| 前端与部署 | [React 工作台](frontend/README.md) · [服务启动](scripts/LOCAL_SERVICES.md) · [自动检查](.github/workflows/ci.yml) |

从仓库根目录运行。前端先安装依赖，后端推荐 JDK 21、Maven、Python 3.12 和 uv。

```bash
npm --prefix frontend ci
npm --prefix frontend test
npm --prefix frontend run build
make showcase-check
# 使用仓库里的公开记录复算，不下载模型
python3 tools/intent/mlx/verify.py
python3 tools/intent/mlx/audit_models.py
python3 tools/intent/ollama_baseline.py
python3 tools/intent/compare_metrics.py
mvn test
(cd workflow-service && uv sync --locked --extra test)
workflow-service/.venv/bin/python -m pytest workflow-service/tests -m 'not integration'
# Docker 可用时运行数据库、检索及跨服务集成测试
AGENT_PYTHON="$PWD/workflow-service/.venv/bin/python" mvn -Pintegration verify
```

## 设计取舍与演示路线

- [十分钟走读](docs/WALKTHROUGH.md)从一次错误分流开始，接着检查一条结论为什么改变，最后用幂等重放验证后端行为。
- [社区讨论与五个开源参考](docs/research/AGENT_LANDSCAPE.md)说明为什么历史索引用 Wiki、当前事实仍查原文，以及何时需要时序图。
- [国内岗位样本](docs/research/AGENT_HIRING.md)将 9 个职位的工程要求对应到可演示的功能、测试和仍待验证的假设。

## 使用边界

这是一个工程原型。引用可追溯不保证判断正确，测试只能说明对应输入与环境下的观察结果。共享知识库尚无文档级租户隔离，默认 Compose 配置仅适合本机。历史评测均绑定当时的版本和样本，不代表新版在任意任务上的成功率。

[安全说明](SECURITY.md) · [贡献指南](CONTRIBUTING.md) · [公开发布检查](docs/PUBLIC_RELEASE.md) · [MIT 许可证](LICENSE) · [第三方声明](THIRD_PARTY_NOTICES.md)
