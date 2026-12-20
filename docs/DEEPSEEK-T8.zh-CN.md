# DeepSeek 本地模型

T8 保留独立的 CUDA 引擎 `engine-dsv41` 0.1.59。请选择**准备好的输出目录**，不是原始权重或临时下载目录。

| 来源 | 准备后的 API 模型 ID |
| --- | --- |
| [OpenUncensored 1214](https://huggingface.co/OpenUncensored/DeepSeek-V4.1-Flash-1214-Uncensored) | `deepseek-v4.1-flash-1214-openuncensored` |
| [DeepSeek 官方 1214](https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash-1214) | `deepseek-v4.1-flash-1214` |
| [DeepSeek 官方 1017](https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash-1017) | `deepseek-v4.1-flash-1017` |

## 换盘或分发已转换的 1214 模型包

在「本地模型」选择解压后的根目录、包内的 `weights` 文件夹，或点「选择 DeepSeek 1214 GGUF」选其中的主文件。程序只读取所选包，不回退到原电脑路径。选择「仅文本」或「图片和视频」和推理速度，最后保存。可直接从其他盘使用，不必复制到整合包中。

- 主文件和两份 Engram（共享表格式的 47、48 分片）必须放在 `weights/`。单独一份 GGUF 不是完整包。
- 保留根目录的 `ds4.txt`、`tensors.txt`、`engram.bin`、`deepseek-source.json` 和 `tokenizer/`。请保留文件时间和原有子目录结构。不要编辑索引。
- 对已索引的本机转换包，可不分发 `vision/` 和/或 `draft/`。缺少视觉塔仍可聊天，缺少 DSpark 可用 Full 或 Faster。补回原版目录后重新检查并保存。不要混入其他版本的文件。
- 程序根据新位置在整合包的 `.strata-t8-cache/deepseek1214/` 中生成小型运行索引，不改模型原件；不需要 `.writer.lock`。

## 1214：导入与磁盘空间

- **发现本机模型** 显示 1214 原始目录和按字节计算的进度。重新点击可刷新，不会切换服务。两个来源的文件大小相同，不根据大小判断变体。
- OpenUncensored 原始下载约 510.31 GB，包括 48 个权重分片和 5 个配套文件。不要再应用 `edit.safetensors`，不要混入 1017 的模板、词表或视觉权重。
- 普通用户直接选择已准备好的输出目录。转换原始权重需要受信任的本地 ds1017 工具链及其 Python 环境。使用 `--share-engram` 在同卷共享两张表时，下载之外需再留约 329.03 GB。共享的文件不可原地改写。
- 已有官方 1214 对应的 [Unsloth](https://huggingface.co/unsloth/DeepSeek-V4.1-Flash-1214-GGUF) 或 [Maya](https://huggingface.co/peasantsmith/DeepSeek-V4.1-Flash-1214-Maya-GGUF) GGUF 可离线生成索引。这些不是 OpenUncensored 权重。

在整合包目录打开 PowerShell，按实际位置修改路径。`--check` 只检查名称和大小；去掉它才会校验 SHA-256 并生成索引。输出目录必须尚不存在。索引仍依赖原 GGUF，不能移走分片。

```powershell
.\runtime\python\python.exe -X utf8 tools\prepare_deepseek1214.py --provider unsloth --quant UD-IQ2_XXS --source "D:\Models\UD-IQ2_XXS" --out "D:\Models\DS1214-ready" --check
```

可选参数：`--vision` 指定匹配的视觉目录或 mmproj 文件，`--dspark` 指定匹配的草稿模型。仅在完整原始权重转换时可用 `--draft-from-source` 提取草稿模型。不要手工编辑生成的 `deepseek-source.json`、索引或模板。

## 选择模型

在模型设置页选择已准备好的 DeepSeek pack 文件夹。该目录应包含 `ds4.txt`、`tensors.txt`、`engram.bin` 和 `tokenizer/`。索引引用的所有权重分片必须存在；可以保存在其他磁盘，不需要复制到运行包。

保存后会使用独立配置，API 模型 ID 以正在运行的服务为准，可直接在设置页复制。点击 Qwen、SC117 或 DeepSeek 卡片会停止当前服务并切换。

在模型卡片下方的 **DeepSeek 推理速度** 中选择：

- **完整质量 / Full**：默认使用 6 个专家。
- **更快 / Faster**：使用 5 个专家，可能改变回答质量；实际速度须在自己的硬件上比较。
- **DSpark**：仅对包含配套草稿模型的目录开放，默认关闭。不能保证在所有硬件上提速。
- **均衡 / 4 专家**：仅文本。适合对话或写作初稿，开启 GPU 视觉时自动切回完整质量。
- **轻量 / 3 专家**：文本和 GPU 视觉都使用 3 个专家。图片或视频抽帧需要视觉权重。
- **质量优先 / 6 专家**：仅文本，保留全部路由并严格验证草稿，硬件条件见下文。

均衡和轻量档需要带配套 DSpark 的 OpenUncensored 1214，使用标准验证引擎和只读的专家预加载统计。减少专家数仍可能漏掉条件或算错，重要任务请选 6 专家。选择档位后点 **保存并切换模型** 或 **保存并进入**。

**从旧版升级**：从 0.2.31-t8.3 起，整合包不再提供 2 专家。旧 Sprint 和文本 Turbo 配置经启动器加载时默认改为完整质量；原视觉 Turbo 映射到轻量，仍使用 3 个专家。旧脚本请改用 `--speed full`、`--speed balance4` 或 `--speed light3`。不要直接向引擎传入已移除档位的参数。模型无需重新下载。

DeepSeek 上下文默认 8192，不是上限。在「模型设置 → 运行设置 → 上下文长度」填写 16384、32768 等数值，保存后重启服务。整合包最高 131072（128K），模型包声明的上限更小时以模型包为准。上下文包含输入和输出，越长越占显存和内存。需要兼容此 CUDA 13 引擎的 NVIDIA GPU、580 或更新驱动、至少 12GB 显存和 46GB 内存。权重体积、剩余内存和 SSD 速度会影响加载与推理。

已有 native 文本包保持可用，不会自动补下载视觉或 DSpark。启用 GPU 视觉后，视频走带时间戳的抽帧分析；另行开启语音转录可附带对应对白。不是 Qwen4 原生时序编码。

## 可选图片识别

默认关闭。若导入的 pack 同时包含有效的视觉配置、图片 token 和 `vision` / `aligner` 张量，设置页的 **视觉模式** 才能选择 **NVIDIA GPU 视觉**。选择后保存，服务使用 DeepSeek 自带的视觉塔，不要求 Qwen 的 mmproj。仅支持兼容 CUDA 的 NVIDIA 显卡，暂不提供 CPU 视觉或原生视频选项。文本包不会显示为具备视觉能力。

配置字段为 `ds4.txt` 中的 `vision.num_hidden_layers` 和 `image_token_id`，实际张量由 `tensors.txt` 索引；只修改这些字段不能补齐缺失的权重。GPU 视觉在没有显式显存保留参数时预留 900 MiB，该值是启动配置，不是本机视觉显存测量。

## 1017 旧版 native GGUF 的索引准备

仅适用于配方标记为 `native-mxfp4-q8-dense-raw-engram-v1` 的完整两片 native GGUF。`IQ3_XXS.gguf.partial` 等未完成量化文件不能代替完整模型。

在整合包目录运行以下命令，按实际位置修改路径：

```bat
runtime\python\python.exe -X utf8 tools\dsv41\pack_gguf.py --model "D:\ds1017\artifacts\native" --out "E:\Strata-data-deepseek41-native" --raw-engram --chat-template "serve\fixtures\deepseek41\chat_template.jinja"
```

这一步读取文件头并生成索引和分词器，不重新量化、不复制约 502GB 的原始权重，也不补下载视觉或 DSpark。之后选择输出目录。原 GGUF 需要留在索引引用的位置；移动它们后需重新准备索引。

普通的上游兼容 DeepSeek GGUF 不使用 `--raw-engram`。有模板时沿用其模板；缺失模板或 Engram 元数据时，工具会报出缺项，不以其他模型模板替代。转换工具的完整选项见 `tools/dsv41/pack_gguf.py --help`。

## 验证范围

2026-12-16 在 Windows、i7-14700KF、128 GB 内存、RTX 4060 Ti 16 GB 上测试了完整 OpenUncensored 1214，使用独立引擎 0.1.59、8192 上下文和 GPU 视觉。其他来源的 1214 未做完整权重实测。

- Full、Faster 和 DSpark 均答对 7 + 5，能卸载模型。热机输出 1 至 30（60 个输出 token），单次解码分别约 4.9、5.5、9.3 token/s。数列容易预测，不能代表普通聊天的速度或加速比。
- Full 识别出绿色图片，并将 0.1 秒的红色画面与“早安”、11.9 秒的蓝色画面与“再见”配对。测试输入为两张带时间戳的帧和给定对白，不是端到端语音识别测试。
- OpenAI 兼容接口完成指定函数调用和结果回传。Anthropic 兼容接口验证了带工具定义的 token 计数。

### 质量优先（Quality，仅文本）

两个 Windows 发行包均内置独立加速引擎（CUDA 13，SM 8.9 / 12.0，含 RTX 5090），不含模型或 DSpark 权重。选择带 DSpark 的 OpenUncensored 1214，点 **发现本机模型 → 设置质量优先（6 专家）→ 保存并切换模型**。按钮只预选，保存后生效。需要图像或视频请选择完整质量（Full）。

保留每层路由选出的 6 个专家，使用原生 DSpark 严格验证。预加载排序来自独立样例的调用计数，不改变路由。对输出上限不超过 64 token 的贪心文本请求，直接由主模型生成，省去起草开销。这不是输出长度限制。此档不保证每次都答对，也不保证与 Full 逐字一致。未指定思考强度时默认高。仅在使用自动默认值、未指定思考预算且输出上限为 1–47 token 时直接作答，以免思考占满回复。显式设置优先。要求思考但剩余空间很少时，服务会缩短收尾提示，不增加输出上限。上限过低仍可能截断。计算、代码任务请检查聊天设置中的思考强度。

质量优先档默认预留 1250 MiB 显存，缓存优先保留最近用过的专家（LRU），以适应连续切换话题。本地加速引擎另有实验参数 --ssd-policy reuse，延长已重复使用的专家在缓存里的保留时间。实测并非所有任务都提速，因此默认仍用 LRU。在至少有 24 个逻辑处理器的机器上默认用 16 个 CPU 线程。显式设置优先，切回其他模式不继承这些加速参数。

Windows 整合包每次实际加载 OpenUncensored 1214 时都会检查可用物理内存和系统提交余量。专家缓存按较小的一项计算，预留 23–40 GB；不足 27 GB 时先释放其他模型再试。缓存只决定哪些专家常驻内存，不改变每次选择的专家数。启动日志里的 --ssd-cache 以十进制 GB 计。

#### 本机对照（仅供参考）

i7-14700KF、RTX 4060 Ti 16 GB、128 GB 内存。OpenUncensored 1214 MXFP4，仅文本，温度 0，8K 上下文。速度按模型生成的 token 总数除以解码时间，含思考，不含冷启动与读入提示词。

- 只改变每个 token 选用的专家数：15 道不思考的短题，6 专家通过 10 道，2 专家通过 5 道。测试覆盖计算、格式和代码结构，不是通用能力评测。
- 另一组 8 道新题，思考为高，固定 68 GB 缓存、16 线程、1250 MiB 显存预留。Full 与质量优先均通过 8 道；解码分别为 3.74 和 4.68 token/s。整组耗时分别约 312 和 271 秒。
- 短答并非总能更快。同一组 15 道直接回答，近期的 Full 与优化后的质量档均通过 11 道；整组耗时分别约 106 和 113 秒（缓存 71 和 72 GB）。建议按实际任务选择，重要结论仍需核对。

本轮复验（相同硬件、64 GB 专家缓存、6 专家、温度 0，每组排除冷启动）：7 个短输出用例涵盖默认、显式开关思考和正常上限。旧版通过 2/7，5 次正文为空；修正后通过 7/7。7 个请求合计耗时 116.8 秒 → 50.8 秒。这是短回复的改进，不代表长文生成也按此比例提速。
