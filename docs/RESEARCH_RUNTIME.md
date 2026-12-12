# 对话、项目记忆与研究核验

用户说“上次计划把服务迁到新端口，今天迁完了吗？”时，历史对话可以找回计划、端口号和后续更正。要回答是否已经迁移，还需要能证明当前状态的原文或测试记录。DeepResearch 在保存、召回和发布三个环节区分这两类信息。

## 一条消息会走哪条路径

「先聊一轮」在对话接口内判断是否需要新材料。分类默认用规则，可单轮选择已经启用的本机 Qwen 或 TypeSafe Jev。[分流说明](INTENT_ROUTING.md)给出了判断顺序、对外发送的字段和错例。直接提交研究仍由研究接口单独校验。比较已发布报告可使用[两轮对比](RESEARCH_DIFF.md)或[证据 Wiki](EVIDENCE_WIKI.md)。

| 用户意图 | 后端入口 | 记录和权限边界 |
| --- | --- | --- |
| 追问或回忆 | [`POST /api/conversation/turns`](../src/main/java/com/deepresearch/workflow/ConversationController.java) | 使用 `Idempotency-Key`。按租户、用户、会话读取历史。摘要可回看原话，主题字段保留修订。识别到需要研究时返回 `research_required`，由调用方另行发起研究。 |
| 保存偏好 | [`/api/research/memories`](../src/main/java/com/deepresearch/workflow/PersonalMemoryController.java) | 用户可直接管理个人或项目范围的记录。通过[对话整理](../src/main/java/com/deepresearch/workflow/MemoryOrganizationController.java)生成的候选项需逐条确认，支持查看修订历史。 |
| 继续研究 | [`POST /api/research/agents`](../src/main/java/com/deepresearch/workflow/AgentRunService.java) | 服务端校验项目归属，冻结本轮选中的历史进度和偏好。用 `researchProjectId` 指定续研项目，使用旧资料时复核读取权限与版本。 |
| 查找项目原文 | [`POST /api/research/projects/{project}/memory/search`](../src/main/java/com/deepresearch/workflow/LongTermMemoryController.java) | [长期索引](../src/main/java/com/deepresearch/workflow/LongTermMemoryService.java)保存进度和证据的检索线索，按版本和哈希回查原文。忘记索引项会留下删除标记，原始研究记录仍在。 |

[对话请求](../src/main/java/com/deepresearch/workflow/ConversationService.java)中的 `historyRecall=false` 关闭跨会话召回，`memoryRecall=false` 关闭个人偏好召回。指定 `sourceRunId` 可复用有权访问的旧资料快照，快照仍代表原先读取时的状态。
自主研究里的 `memoryRecall=false` 会跳过自动进度召回、个人偏好和代码任务的长期记忆选择。显式选定的续研上下文和当前项目的学习笔记由各自路径处理。

## 长任务怎样核查一条结论

1. **控制输入量。** 在绑定代码项目的研究中，[核查工作集](../workflow-service/src/deepresearch_workflow/project_check_working_set.py)保留各调查的当前核查记录、结构化反证、纠正和未完成事项。较早的材料可从[本轮归档](../workflow-service/src/deepresearch_workflow/project_context_archive.py)按页读回。此处理仅改变模型本次看到的内容，检查点保留原记录。
2. **回查证据。** 记忆带有 `trusted_as_evidence=false` 标记。Python 可据此定位待核查问题，Java [证据服务](../src/main/java/com/deepresearch/evidence/EvidenceService.java)核对来源快照、引用区间和适用条件。重复读到旧摘要不会增加一份新证据。
3. **区分记录与发布。** [发布控制器](../src/main/java/com/deepresearch/workflow/AgentPublicationController.java)处理报告封存，[证据视图](../src/main/java/com/deepresearch/evidence/publicview/EvidenceViewService.java)区分仅记录的判断与进入最终报告的判断。模型判断仍可能出错，结论要连同反证和缺口一起读。

## 受控项目实验

[`run_verification`](../src/main/java/com/deepresearch/workflow/RegisteredVerificationService.java) 有两类用途。内置 `cache-key-isolation/1` 在合成用例上比较缓存策略，结果仅适用于该用例。真实 Maven 项目使用 `project-workspace/1`，需由服务端预先注册。

- 管理者在私有配置中绑定租户、用户、允许编辑的文件和固定测试项。调用方通过 [`GET /api/research/code-workspaces`](../src/main/java/com/deepresearch/workflow/ProjectWorkspaceController.java) 选择可见项目，并在研究请求中提供 `codeWorkspaceId` 和包含 `run_verification` 的 `requestedTools`。
- 建议注册时设置 `default_task_mode=inspect`，请求时显式选用 `codeTaskMode=inspect` 或 `repair`。两者都省略时没有只读保证。修复前必须记录基线测试失败，并核对目标文件的哈希。补丁只写入[工作副本](../src/main/resources/verification/project_workspace_v1.py)，原目录保留。副本来自当前磁盘，可能包含尚未提交的代码，注册前应检查可读文件。
- 运行测试需要宿主机 Python、Docker、按镜像 ID 固定的[测试镜像](../tools/project-execution/Dockerfile)和预置依赖的离线 Maven 仓库。测试容器关闭网络，按登记的选择器执行。查看代码、生成补丁、启动测试和取得测试结果是四种不同的记录。只有已完成的回执才能说明对应版本的测试结果。

## 默认配置与升级

下表列出直接启动 Spring 服务时的属性，均以 `deepresearch.` 为前缀。脚本和部署环境可覆盖这些默认值。

| 属性 | 默认值 | 作用 |
| --- | --- | --- |
| [`workflow.enabled`](../src/main/resources/application.yml)、[`agent.evidence.enabled`](../src/main/java/com/deepresearch/workflow/ProjectWorkspaceService.java) | 均关闭 | 工程研究需要同时开启，并配置数据库、执行服务和独立的委派密钥。 |
| [`conversation.summary.enabled`、`conversation.summary.background-enabled`](../src/main/java/com/deepresearch/workflow/ConversationSummaries.java) | 均开启 | 达到整理条件后可后台处理摘要。默认[摘要提供方](../src/main/java/com/deepresearch/workflow/DeepSeekConversationSummaryModel.java)为 `deepseek`，会产生模型用量。 |
| [`memory.auto-save.enabled`、`memory.long-term-enabled`](../src/main/java/com/deepresearch/workflow/AgentRunService.java) | 开启、关闭 | 分别控制研究进度自动保存和代码任务对长期索引的自动选择。 |
| [`memory.long-term-ragflow-candidates`](../src/main/java/com/deepresearch/workflow/LongTermMemoryRagflowCandidates.java) | 关闭 | 可选的远端候选排序。最终读取仍以本地有权访问的来源为准。 |
| [`agent.project.configuration`](../src/main/java/com/deepresearch/workflow/ProjectWorkspaceService.java) | 空 | 未注册代码工作区时，无法运行真实项目实验。 |

从 V26 升级时，先备份 PostgreSQL 数据，再由 Flyway 按序应用[迁移脚本](../src/main/resources/db/migration/)。V27 添加用户与项目偏好及修订，V28–V29 添加对话轮次和摘要，V30–V31 记录主题字段版本及提议，V32 保存偏好整理候选，V33 记录字段策略和审计，V34 建立长期索引。迁移完成后仍需按需开启对应功能。

[本机启动脚本](../scripts/LOCAL_SERVICES.md)依赖已配置的 RAGFlow、模型服务和私有配置，首次初始化会导入示例知识库。它会覆盖部分开关。已有验收版本时，普通 `start` 优先使用该版本，试运行新源码请先停止旧服务再用 `start-current`。前端示例模式不启动这些服务。

## 离线检查

在仓库根目录执行。首次安装依赖需要 Python 3.12、uv 和可用的包源或本地缓存。

```bash
(cd workflow-service && uv sync --locked --extra test)
```

依赖就绪后，以下测试使用本地样本和模拟的 Docker 调用，无需模型密钥、数据库或 Docker 守护进程。

```bash
workflow-service/.venv/bin/python -m pytest \
  workflow-service/tests/test_personal_memory.py \
  workflow-service/tests/test_long_term_memory.py \
  workflow-service/tests/test_project_check_working_set.py \
  workflow-service/tests/test_project_workspace_controller.py
```

数据库与真实服务的行为需要另行验证，可从[迁移测试](../src/test/java/com/deepresearch/FlywayMigrationIT.java)和[对话集成测试](../src/test/java/com/deepresearch/workflow/ConversationIT.java)查看覆盖范围。
