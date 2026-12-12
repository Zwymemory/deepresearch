# 这句话需要重新查证吗？

“解释一下什么是深度研究”和“去官网查一下这项规定今天还有效吗”都能在对话框里输入。前者可以解释概念，后者需要新证据。分类器只提出下一步建议。用户决定是否发起研究，并在研究表单中选择资料范围与工具权限。

从仓库根目录按[一分钟演示](../README.md#一分钟演示)启动前端，再打开[意图分流回放](http://127.0.0.1:5173/app/?state=intent)。勾选「只看错例」，选择 003，查看模型与原规则的分歧。选择「新题盲测」和「独立确认」，查看[两次复核实验](INTENT_COMPARISON.md)。回放读取仓库中的[逐条结果](../frontend/src/demo/routeComparison.json)，不向服务器发送问题。

![意图分流回放。展示正确数、模型调用次数和单条问题的决策依据。](images/intent-replay.png)

## 从输入到决定

原来有两条入口。研究表单已表达了执行意愿，直接提交研究。[轻量对话服务](../src/main/java/com/deepresearch/workflow/ConversationService.java)的 [ConversationIntent](../src/main/java/com/deepresearch/workflow/ConversationIntent.java) 用正则识别“联网”“检索知识库”“最新版本”等表达，排除部分否定、引文与历史请求，再用追问词、已有上下文和获准召回的会话判断能否作答。原先的研究表单不会先经过这个接口。

现在真实工作台增加「先聊一轮」。[分流器](../src/main/java/com/deepresearch/workflow/ConversationRouter.java)在幂等占位后做决定，保留原来的直接研究入口。下面按先后顺序说明决策。历史和保护规则会检查是否存在独立的取证请求。

| 条件 | 结果 |
| --- | --- |
| 显式选择研究 | 建议转研究，不执行任务 |
| 讨论概念且未检测到附加查证动作 | 留在对话 |
| 原有规则识别到明确的查证要求 | 建议转研究，包括分句后仍有肯定要求的情况 |
| 显式聊天、追问或指定旧会话 | 留在对话，跳过意图模型 |
| 历史提示、部分否定、引述或范围限制 | 通常留在对话。选择模型时，若独立分句含取证动作及资料线索，可复核全文。MLX 还支持扩大多分句复核。见[精确条件](INTENT_COMPARISON.md#怎么改) |
| 未选择模型或消息超过 512 个 Unicode 码点 | 留在对话，跳过意图模型 |
| 请求的模型与服务端选择不一致，或调用失败 | 请用户澄清，不转投其他服务 |
| 模型分数 ≥ 0.9 或 ≤ 0.1 | 分别建议转研究或留在对话 |
| 其余分数 | 请用户澄清 |

留在对话后仍可能需要追问，例如“还是那个吗”缺少可用的指代对象。需要挑选旧会话时，先呈现有权读取的候选。[召回与核验](RESEARCH_RUNTIME.md)有独立权限控制。正则无法可靠解析所有否定范围，模型分数也未经校准。

### 可复核的接口

按[本机服务指南](../scripts/LOCAL_SERVICES.md)连接用户身份和 PostgreSQL。下面是可交给 HTTP 客户端的示例，凭证和幂等键用本地变量替换。

```http
POST /api/conversation/turns
Authorization: Bearer <user-token>
Idempotency-Key: <unique-turn-id>
Content-Type: application/json

{"message":"核对刚刚公布的票务调整","mode":"auto","intentProvider":"mlx","historyRecall":false,"memoryRecall":false}
```

- `mode` 可选 `auto`、`research`、`chat`、`followup`。只有自动模式会请求意图模型。继续对话时带上前一次返回的 `sessionId`。
- `context.routing` 给出实际采用的 `provider`、动作 `action`、原因 `reason` 和可空的 `score`。复核时 `reviewedRule` 记录原来的 `history` 或 `protected_text`。评分包含状态、模型名、研究分数、耗时及可用的分类 token 数。`usage.modelCalls` 只统计回答模型。选择本地分类后，对话回答与后台摘要仍可能使用另外配置的外部服务。
- `HANDOFF` 返回 `research_required`。点「带入研究表单」只复制问题，重置原研究会话，默认仅查知识库，关闭计算器和历史回忆，等待再次确认。`CLARIFY` 返回 `clarification_required`。这两条分支都没有执行回答模型或研究工具。
- 发送超时后用相同请求和原幂等键重试。已完成的结果会重放，进行中或换用其他分类服务复用原键会冲突。改写问题或改变提供方时使用新键。幂等记录无法证明外部服务在网络中断前是否已计费。

## 可选的两种分类服务

服务端读取 [application.yml](../src/main/resources/application.yml) 的环境变量。每轮请求还需显式指定相同的 `intentProvider`。未提供时按规则处理。默认安装不需要分类密钥。

| 服务端 DEEPRESEARCH_INTENT_PROVIDER | 客户端选项 | 如何准备 |
| --- | --- | --- |
| `rules`（默认） | 本地规则 | 无额外依赖 |
| `mlx` | 本机 Qwen LoRA | 按[训练指南](../tools/intent/mlx/README.md)在 Apple Silicon 上训练并启动服务，Java 进程必须能直接访问同一网络命名空间的 `127.0.0.1:8897` |
| `jev` | TypeSafe Jev | 在服务端注入 `TYPESAFE_API_KEY`。可用 `DEEPRESEARCH_JEV_MODEL` 选择账户可用的模型，默认为 `jev-latest`。界面每条消息单独确认外发 |

[Java 客户端](../src/main/java/com/deepresearch/workflow/IntentScorer.java)只发送本轮文本及必要的分类参数，不附加历史、身份、工具权限或报告。文本自身可能包含敏感信息，提交前请检查。MLX 使用固定回环地址。Jev 按 [TypeSafe OpenAPI](https://api.typesafe.ai/openapi.json) 向 `https://api.typesafe.ai/v1/systemone` 发送 `state` 和 `questions.research`，类型为 `noul`，读取 `answers.research.noul` 和 usage。客户端禁用重定向和系统代理，限制 4 个并发、8 KiB 响应。`DEEPRESEARCH_INTENT_TIMEOUT_MS` 默认值 0 表示按提供方选择，MLX 为 3 秒，Jev 为 8 秒。显式设置其他值时限制在 100 至 15000 毫秒之间。选择分类模型的自动对话会为分类另留最多 15 秒，避免挤占原有的 40 秒对话期限。

可选手工检查均从仓库根目录执行，Java 探针仅使用[固定的三条合成问题](../tools/intent/IntentProbe.java)，遇到异常即停止。以下各步骤独立执行。

```bash
# 本机 MLX 已启动时
bash tools/intent/probe.sh --mlx

# 可选的 TypeSafe 密钥校验，只查询模型列表，HTTP 200 后才替换本机文件
python3 tools/intent/jev_key.py

# 仅在接受最多三次计量调用时执行
bash tools/intent/probe.sh --jev-three
```

密钥工具用 macOS 隐藏输入框或交互终端读取，保存位置在仓库外的 `~/.config/deepresearch/jev.key`，权限为 0600。仅手工探针读取此文件。Spring 服务使用自己的环境变量。若模型列表返回 401，先核对[官方密钥说明](https://help.typesafe.ai/articles/8310295754-who-can-create-and-manage-api-keys)，不要继续计量调用。2026-12-12 用实际 Java 客户端和 15 秒探针超时完成两条合成问题的线上连通性检查，均得到可解析的判定。其中一次超过 3 秒，故为 Jev 单独设置默认超时。之后另行测量的 78 条合成问题见 [Jev 对照](INTENT_COMPARISON.md#jev-可以做什么)。仓库不包含付费接口的原始响应或用户凭证。

## 分开评估模型和整套系统

数据均为合成短句。160 条训练、40 条开发、60 条留出测试各自按组分隔。另由未看训练集与模型结果的编写者设计 [40 条独立审计问题](../tools/intent/data/audit.jsonl)，20 条需新证据，20 条只用已有信息。它们专门覆盖容易混淆的表达，不代表线上类别比例。没有使用真实用户对话。

### 同一 MLX 基座，加载适配器前后

| 集合 | 模型 | 正确 | 漏判研究 | 误报研究 | Macro F1 | 交叉熵 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 留出 60 | Qwen3.5-4B 4bit | 44 | 16 | 0 | 0.713 | 0.433 |
| 留出 60 | 加 LoRA | 58 | 1 | 1 | 0.967 | 0.451 |
| 独立 40 | 同一基座 | 22 | 18 | 0 | 0.436 | 0.643 |
| 独立 40 | 加同一 LoRA | 38 | 1 | 1 | 0.950 | 0.681 |

使用相同模板，仅比较下一词 A、B 两个分数。只训练第 32 层的四个投影，共 262,144 个可训练参数。第 6 轮的开发集损失最低。两组正确数均提高，交叉熵也都升高，说明少数错例的惩罚变大。参见[训练设计和留出错例](../tools/intent/mlx/README.md)与[独立集逐条分数](../tools/intent/mlx/audit-models.json)。

### 原系统在 40 条上的决策复盘

下表保留原版策略的数据。后续加入分句复核，见[两批新题的结果](INTENT_COMPARISON.md)。

| 策略 | 正确 | 漏判研究 | 误报研究 | 请求澄清 | 模型判断的样本 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 原有查证正则 | 20 | 20 | 0 | 0 | 0 |
| 新分流器仅用规则 | 20 | 20 | 0 | 0 | 0 |
| 每条都交给 LoRA 二选一 | 38 | 1 | 1 | 0 | 40 |
| Java 规则优先，必要时调用 LoRA | 32 | 7 | 1 | 0 | 19 |

混合策略相对全量分类少处理了 21 条，也多漏了 6 条。003、026、029、036 在引述或否定等保护规则处提前返回，005、040 被历史规则截住。003 的用户明确放弃旧手册，同时要求查官网。038 进入了模型，仍然漏掉了读取新报告的要求。001 则误把历史排班修订当成查证任务。这里的“正确”只评价分流动作，不能推导回答质量、费用降幅或端到端延迟。

已在两批新题上检验复核策略。下一步可以分别标明每个分句允许或禁止的来源。同时统计漏查、误报、澄清、调用次数和越权执行。现有错例适合回归，不宜再作为调参后的新证据。

### 已安装的 Ollama 模型

另用本机 Ollama 的 Q4_K_M 模型，关闭思考，温度 0，每条最多生成一个 token。表中耗时为单机单次顺序测量的中位数和 P95，单位毫秒。GGUF 生成与 MLX 的二选一评分有不同的量化、运行时和解码过程，不能把两表差异归因于模型大小或微调。

| 模型 | 留出正确 | 留出耗时 | 独立正确 | 独立耗时 |
| --- | ---: | ---: | ---: | ---: |
| qwen3.5:4b | 38/60 | 166 / 171 | 37/40 | 176 / 187 |
| qwen3.5:9b | 52/60 | 308 / 334 | 38/40 | 379 / 402 |

[执行脚本](../tools/intent/ollama_baseline.py)只调用已安装的本机模型。[记录](../tools/intent/ollama-results.json)包含模型标识、设置、调用时间与逐条标签。

## 复算与重新测量

以下默认命令不调用模型。Python 3.11+ 复算原始记录，Maven 在已记录分数上重新运行 Java 分流逻辑，检查前端展示的数据。

```bash
python3 -B tools/intent/mlx/verify.py
python3 -B tools/intent/mlx/audit_models.py
python3 -B tools/intent/ollama_baseline.py
python3 -B -m unittest discover -s tools/intent -p 'test_*.py'
python3 -B -m unittest discover -s tools/intent/mlx -p 'test_*.py'
python3 -B tools/intent/compare_metrics.py
mvn -Dtest=ConversationIntentTest,ConversationRouterTest,IntentScorerTest,RouteAuditTest,RouteComparisonTest test
```

上述 `RouteAuditTest` 保留初版分流基线。新版测量见[复核实验的操作说明](INTENT_COMPARISON.md#延迟和复算边界)。要重新测量原策略，请先按[训练指南](../tools/intent/mlx/README.md)启动本机服务。执行 `mvn -Dtest=RouteAuditTest -Dintent.captureMlx=true test`，得到 `target/intent-audit.json`。对照页面使用的 JSON，确认变化后再决定是否更新。若已启动相同的适配器且 Docker 可用，运行 `mvn -Pintegration -Dtest=RouteAuditTest -Dit.test=ConversationIT -Dintent.liveMlx=true verify`，可通过真实 HTTP、JWT 和 PostgreSQL 验证本地分类及幂等重放，回答模型使用模拟实现。两个 Python 对照脚本的 `--capture` 会替换各自的记录文件，建议在单独副本中运行。MLX 脚本用 `--adapter` 指定训练目录。重训后权重哈希可能不同，核验时须使用同一次训练的整组产物。
