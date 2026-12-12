# DeepResearch 前端（React）

React + TypeScript + Vite 研究工作台。默认连接**同源**的现有公开 API；也提供明确标识、完全不联网的示例模式。现有 V1 页面 `/demo.html` 在迁移期间保持不变。

```bash
npm ci                 # Node >= 20.19
npm run dev            # http://127.0.0.1:5173/app/
npm test               # 适配器与领域纯函数测试（无网络）
npm run lint && npm run typecheck
npm run build          # 输出 dist/，资源基路径 /app/
npm run preview        # http://127.0.0.1:4173/app/
```

### 连接 API（开发）

页面只会把 Bearer Token 发给自身 origin。开发时用 Vite 同源代理（显式开启）：

```bash
DEEPRESEARCH_API_PROXY=http://127.0.0.1:8090 npm run dev   # 预览模拟 API（scripts/frontend-preview/mock_server.py）
DEEPRESEARCH_API_PROXY=http://127.0.0.1:8080 npm run dev   # 本机 Java 服务
```

未设置代理时，真实模式会显示“API 未连接”。示例模式：`/app/?demo`；固定状态：`/app/?state=running|report|partial|cancelled|inspect|compare|compare-recorded|diff|wiki|intent`。

## 对比两轮研究

用 [合成示例](http://127.0.0.1:5173/app/?state=diff) 直接进入，或从「研究档案」选择同一项目的两轮研究。真实模式按身份分别读取两个 `evidence-view/1`，需要后端提供 `comparisonKey`。对比不会创建会话、修改判定或调用模型。匹配与异常处理见[对比指南](../docs/RESEARCH_DIFF.md)。

## 意图回放和证据 Wiki

- [意图分流](http://127.0.0.1:5173/app/?state=intent)只读本地合成记录，支持[原 40 条、盲测 72 条与独立确认 80 条](../docs/INTENT_COMPARISON.md)的逐题比较。真实首页「先聊一轮」可发送对话，单轮选择分类服务。回答与分类的外发边界见[分流说明](../docs/INTENT_ROUTING.md)。
- [证据 Wiki](http://127.0.0.1:5173/app/?state=wiki)按来源反查三轮合成记录。真实模式从项目档案中选择 2 至 8 轮，整组验证来源、顺序和反向链接，详见[接口说明](../docs/EVIDENCE_WIKI.md)。

## 结构

| 目录 | 职责 |
|---|---|
| `src/api/` | HTTP、身份与存储、幂等创建、公开路由、SSE 解析与续传 |
| `src/live/` | 真实控制器（TanStack Query 中的单一运行状态、事件流、取消、身份隔离） |
| `src/domain/` | 契约类型、引用规范化、安全 Markdown、事件 reducer、失败说明 |
| `src/demo/` | 确定性示例数据与本地回放（不引用 `src/api/`） |
| `src/features/` | shell、composer、running、report、evidence、archive、diff |
| `src/ui/`、`src/styles/` | 图标与 Ivory/Smoked 语义令牌 |

文档：[第 1 阶段](../docs/frontend/REACT_M1_2026-10-03.md) · [第 2 阶段](../docs/frontend/REACT_M2_2026-10-03.md) · [集成交接](../docs/frontend/M2_INTEGRATION_HANDOFF.md) · [研究可见性与研究笔记](../docs/frontend/R1_R2_2026-10-05.md) · [研究笔记接入](../docs/frontend/NOTEBOOK_INTEGRATION_2026-10-05.md)。
