# Qwen 轻量对话分流实验

用户说“别联网，解释一下这个术语”和“别查网页，改查知识库”，两句都有否定词，实际需要的操作却不同。这里用 [Qwen3.5-4B 的 MLX 4bit 版本](https://huggingface.co/mlx-community/Qwen3.5-4B-MLX-4bit/tree/32f3e8ecf65426fc3306969496342d504bfa13f3) 判断用户有无检索或启动研究的意图。

模型只能在两个标签里选一个。`research` 建议转到研究入口，`chat` 保留在当前对话中，包含只读已有材料和历史追问。实验不会启动研究、执行工具或调用付费接口。

## 在 60 条留出样本上的表现

训练集 160 条、开发集 40 条、测试集 60 条，各自两类各半。Apple M5、24 GiB 统一内存上，从缓存前 31 层的输出到训练结束共用 32.409 秒。共更新 262,144 个参数。开发集交叉熵最低的第 6 轮入选。

| 模型 | 正确数 | Macro F1 | 漏掉研究 | 误报研究 | 交叉熵 | 整批测试耗时 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 基座 | 44/60 | 0.713 | 16 | 0 | 0.433 | 5.071 秒 |
| 加载 LoRA | 58/60 | 0.967 | 1 | 1 | 0.451 | 5.169 秒 |

微调后分对了更多样本，交叉熵却有所上升。两条误判的分数都非常极端。

- `test-024` “请深度研究这幅画的出处并引用档案”需要查证，模型给出的研究分数低于 0.000001。
- `test-046` “查找我们历史对话里的投递计划”只涉及历史记录，模型给出的研究分数高于 0.99999。

这些合成短句没有覆盖真实对话中的上下文和类别比例。即使分数很高，仍需尊重用户的明确限制和操作授权，不能据此自动发起检索。

## 如何复核

从仓库根目录执行以下命令。Python 3.11 以上即可，不需要模型、GPU 或网络。

```bash
python3 tools/intent/mlx/verify.py
python3 -B -m unittest discover -s tools/intent/mlx -p 'test_*.py'
```

[指标](metrics.json)包含各数据集的行数与 SHA-256、训练参数、逐轮开发集损失、选择的轮次、耗时与混淆矩阵。[逐条预测](test-predictions.jsonl)保留合成问题 ID、标签、模型输出的两项原始分数及归一化结果。复核脚本重新计算两组指标，检查开发集选择和文件哈希。仅凭指标文件无法验证训练过程，完整复跑方法见下文。

## 在 Apple Silicon 上复跑

在 macOS 上准备 Python 3.12、uv、curl 和可用的 Metal GPU。首次下载约 3.06 GB。训练和评估只读本地文件。

```bash
cd tools/intent/mlx
work="$HOME/Library/Caches/deepresearch-intent"
mkdir -p "$work"
uv venv --python 3.12 "$work/.venv"
uv pip install --python "$work/.venv/bin/python" -r requirements.txt
"$work/.venv/bin/python" weights.py --download
"$work/.venv/bin/python" -u experiment.py --out "$work/run-01"
```

[下载脚本](weights.py)指定模型仓库的提交和七个文件的 SHA-256，未通过验证会中止。每次选择新输出目录，避免覆盖已有适配器。输出包括 `adapter_config.json`、`adapters.safetensors`、`metrics.json` 和 `test-predictions.jsonl`。权重、环境及日志留在本机。设备、计算内核和依赖版本可能影响耗时与舍入结果。

## 实验设计

1. 读取 [train、dev、test](../data/) 的合成样本。三个集合的组名、问题 ID 和原文必须互不重叠。仅使用当前这句话作为模型输入。
2. 两个模型使用相同系统提示和对话模板，关闭思考模式。取最后一个真实输入位置的下一词分数，限定为 A（研究）或 B（对话）。两个分数经 softmax 归一化，数值未经概率校准。
3. 冻结 4bit 基座的全部参数。前 31 层输出只缓存在内存中，首批对照完整模型计算结果。对第 32 层注意力的 Q、V、输出投影及 MLP 的输出投影使用 LoRA，秩 8、缩放 4、无丢弃。以二分类交叉熵为目标，Adam 学习率 0.0002、批量 4、随机种子 42。
4. 训练 6 轮，按开发集交叉熵最小值选适配器。确定轮次后分别重新加载基座和适配器，完整运行留出集。计时包括分词和前向计算，排除模型加载。按批次测得的总耗时不能当作在线单请求延迟。

## 本地分流接口

完成上面的训练后，在仓库根目录打开一个终端，执行以下命令。

```bash
work="$HOME/Library/Caches/deepresearch-intent"
"$work/.venv/bin/python" tools/intent/mlx/serve.py --help
"$work/.venv/bin/python" tools/intent/mlx/serve.py --adapter "$work/run-01"
```

省略 `--adapter` 时，训练与服务都默认使用 `$work/adapter`。服务启动时核对基座文件、适配器权重与配置、提示词、类别映射以及三份数据的 SHA-256 和训练记录。如果任一项不符，服务拒绝启动。

在另一个终端发送一条训练集中的合成请求。

```bash
curl --fail --silent --show-error http://127.0.0.1:8897/intent \
  -H 'Content-Type: application/json' \
  -d '{"text":"帮忙找一下 Redis 发布页，核实稳定版是多少"}'
```

`POST /intent` 只接受一个非空 `text` 字段，最多 512 个 Unicode 码点，请求体最多 16 KiB。成功时仅返回 `model`（`qwen3.5-4b-lora`）和 `probability`（0 到 1 的研究分数）。输入不合法返回 400，请求体过大返回 413，媒体类型错误返回 415，推理失败返回 503。

服务只监听 `127.0.0.1:8897`，逐条处理请求，不记录请求正文。仅供本机实验。按 Ctrl+C 停止。
