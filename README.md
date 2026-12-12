# DeepResearch

[![CI](https://github.com/Zwymemory/deepresearch/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Zwymemory/deepresearch/actions/workflows/ci.yml)
[![License MIT](https://img.shields.io/badge/license-MIT-507153)](LICENSE)

**同一个问题，上次有证据支持，这次为什么被反驳了？**

DeepResearch 是一个可以继续研究、核对原文、比较两轮报告的开源工作台。它把每条结论、适用条件、判定和引用的证据快照保存在一起。再次研究后，你可以看到哪些判定改变了，哪些只换了依据，哪些因为措辞或范围不同还需要自己判断。

[一分钟演示](#一分钟演示) · [两轮对比规则](docs/RESEARCH_DIFF.md) · [记忆与核验机制](docs/RESEARCH_RUNTIME.md) · [部署与历史评测](docs/WORKFLOW_GUIDE.md)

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

## 用自己的资料研究

| 想做的事 | 从哪里开始 |
| --- | --- |
| 比较两次真实研究 | 按[本机服务指南](scripts/LOCAL_SERVICES.md)配置 Java、Python、PostgreSQL、RAGFlow 和模型凭证。选择「自主研究（候选）」，完成后保存进度。在「研究档案」中载入同一项目继续研究，再点「对比两轮研究」。 |
| 使用已启动的后端 | 在 `frontend/` 执行 `DEEPRESEARCH_API_PROXY=http://127.0.0.1:8080 npm run dev`，打开 [真实工作台](http://127.0.0.1:5173/app/)，连接用户身份。React 独立构建。 |
| 复现固定编排和检索 | 见 [LangGraph、RAGFlow 与 Dify 指南](docs/WORKFLOW_GUIDE.md)。固定编排的报告可核对引用。跨轮比较需要自主研究的证据视图。 |
| 了解对话记忆和代码实验 | 见[运行机制](docs/RESEARCH_RUNTIME.md)。对话、个人偏好和项目实验各有 API 与启用条件。真实代码工作区需由服务端预先注册。 |

真实研究、资料入库和后台摘要可能产生费用。已有数据库升级前请先备份，新版 Flyway 迁移至 V34。请勿提交本地配置、凭证或真实会话数据。

## 一条结论如何进入对比页

```mermaid
flowchart LR
    U["React 工作台"] --> J["Java · 身份与任务"]
    J --> P["Python · 规划与核查"]
    M["历史进度与纠正"] -->|提供线索| P
    P -->|受限工具调用| T["检索 / 原文 / 受控实验"]
    T --> E["来源快照与引文"]
    E --> V["Java · 核对证据与发布条件"]
    V --> R["封存报告与判定"]
    R -->|两次只读查询| D["按范围与原文对比"]
```

- **续研**会重新检查身份和来源可用性。旧进度能指出上次没查清什么，不能单独证明本轮结论。
- **核验**保留支持、反驳、争议和证据不足四类判定。被排除的材料与已采纳材料分别展示。任务预算耗尽时，草稿仍与正式报告分开。
- **对比**使用服务端生成的项目范围标识和逐字相同的结论原文。重复匹配、单侧记录和改写都不会计为判定改变。任一轮证据不完整时停止比较。
- **恢复**依赖持久任务、检查点、租约与写入校验。页面通过 SSE 游标续传，重连无需再次提交研究。

## 代码与验证

| 模块 | 阅读入口 |
| --- | --- |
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
mvn test
(cd workflow-service && uv sync --locked --extra test)
workflow-service/.venv/bin/python -m pytest workflow-service/tests -m 'not integration'
# Docker 可用时运行数据库、检索及跨服务集成测试
AGENT_PYTHON="$PWD/workflow-service/.venv/bin/python" mvn -Pintegration verify
```

## 使用边界

这是一个工程原型。引用可追溯不保证判断正确，测试只能说明对应输入与环境下的观察结果。共享知识库尚无文档级租户隔离，默认 Compose 配置仅适合本机。历史评测均绑定当时的版本和样本，不代表新版在任意任务上的成功率。

[安全说明](SECURITY.md) · [贡献指南](CONTRIBUTING.md) · [公开发布检查](docs/PUBLIC_RELEASE.md) · [MIT 许可证](LICENSE) · [第三方声明](THIRD_PARTY_NOTICES.md)
