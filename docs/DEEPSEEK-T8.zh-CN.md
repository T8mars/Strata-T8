# DeepSeek 本地模型

T8 保留独立的 CUDA 引擎 `engine-dsv41` 0.1.59。请选择**准备好的输出目录**，不是原始权重或临时下载目录。

| 来源 | 准备后的 API 模型 ID |
| --- | --- |
| [OpenUncensored 1214](https://huggingface.co/OpenUncensored/DeepSeek-V4.1-Flash-1214-Uncensored) | `deepseek-v4.1-flash-1214-openuncensored` |
| [DeepSeek 官方 1214](https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash-1214) | `deepseek-v4.1-flash-1214` |
| [DeepSeek 官方 1017](https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash-1017) | `deepseek-v4.1-flash-1017` |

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
- **极速 / Turbo**：只对带配套 DSpark 的 OpenUncensored 1214 开放。启用草稿预测和常用专家预加载，同时减少每个 token 使用的专家数。回答可能不够准确。

想用极速档，请点 **发现本机模型 → OpenUncensored 1214 卡片上的「设置极速档」**。这一步仅预选，不会中断当前服务。选择 **仅文本**（2 个专家）或 **NVIDIA GPU 视觉**（3 个专家），再点 **保存并切换模型** 或 **保存并进入**。启用视觉后，纯文字请求也使用 3 个专家。选回 **完整质量** 并保存即可恢复 6 个专家并关闭极速预加载。

本版本上下文最高 8192。需要兼容此 CUDA 13 引擎的 NVIDIA GPU、580 或更新驱动、至少 12GB 显存和 46GB 内存。权重体积、剩余内存和 SSD 速度会影响加载与推理。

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

### 极速档实测

同一天、同一台机器和同一份模型，关闭视觉，先用一道算术题启动引擎。下表是热机后各生成 80 个 token 的解码速度（token/s），各题均未复用提示缓存。不是首字速度。

| 问题 | Full | Turbo |
| --- | ---: | ---: |
| 解释天空为什么是蓝色 | 3.9 | 11.4 |
| Python LRU 缓存 | 4.6 | 11.8 |
| 中文故事 | 4.6 | 11.3 |

- 另测办公键盘建议、短片分镜和 Python 去重，使用高思考模式、种子 2026、输出上限 512。引擎解码分别为 12.0、12.7、13.4 token/s；按收到首个 token 后的实际流式耗时算，为 10.4、12.6、11.7 token/s，均含思考。分镜要求 30 秒，实际只合计 24 秒。对时长、计算或代码正确性有严格要求时建议用 Full 并复核。
- 本机极速档仅文本冷启动时，约 19 秒从本地 SSD 预读了 95.1 GB 的常用专家数据，首次请求约 29 秒才收到首个 token。预读占用内存，不是下载。整合包中的只读文件 `data/deepseek1214-ou.profile` 为 60 KiB 的专家调用计数，来自独立的园艺、备份和数学样例，不含模型权重或对话。
- 开启 GPU 视觉后，3 个专家正确识别了绿色图片和上述两帧与对白的对应关系，两帧测试解码约 8.9 token/s。不要将仅文本速度当成视频分析速度。
