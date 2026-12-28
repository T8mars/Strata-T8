# Strata-T8

**By T8star**

**DeepSeek 1214 新选项**：两种 Windows 整合包均内置 0.1.91 独立引擎。选择已有的 OpenUncensored 1214 和配套 DSpark，在「模型设置 → DeepSeek 推理速度」选择「T8 智能加速」并保存。保留 6 专家，仅文本。重复资料问答可试智能档；普通短问建议保留默认 Full。详见[使用与回退](docs/DEEPSEEK-T8.zh-CN.md)。

## 版本 · 0.2.44-t8.1

**Muse-Glimmer 1.5 30B**：[按文件选择接入方式](docs/GLIMMER-T8.zh-CN.md)。已有 ComfyUI 单文件可接本机文本服务；已有 GGUF 可用配套独立引擎，不必同时下载。两种方式均不默认启用草稿。

**可选 CPU 加速**：W4A8 文本单文件另有 Windows 独立入口，需自行构建本机内核。可选择 DFlash 自动、关闭或始终尝试；自动模式会在草稿没有速度优势时退回主模型。支持同一会话的前缀复用。已用 W4A8 实测文本生成，不代表不同格式、显卡或任务都有同等收益。

## 保留功能


- **DeepSeek 上下文**：8K 是默认值，不再是硬上限。1214 纯文本长对话可在聊天输入框旁勾选「自动压缩」（默认关闭），为回答预留空间，不改本地记录。可在「模型设置 → 运行设置」手动填写，或从聊天页快捷切换到 16K、32K、64K、128K。实际可用长度取决于模型包、显存和内存。
- **稳定性更新**：修复视频分段边界重复、语音转录时间对齐和聊天记录恢复问题。改进 Qwen4 模式恢复、DeepSeek 档位校验与一键更新。
- **DeepSeek 推理速度**：OpenUncensored 1214 配合 DSpark 新增「均衡 · 4 专家」（仅文本）和「轻量 · 3 专家」（文本或视觉）。已移除 2 专家档；旧 2 专家配置通过启动器加载时回到完整质量，原视觉档保持 3 专家。重要推理建议使用 6 专家。
- **显卡兼容**：Qwen4 SQV1 新增 sm_86（RTX 30 系），保留 sm_89、sm_120。DeepSeek 1214 专用文本加速组件仍为 sm_89、sm_120。30 系和 5090 只核验了机器码和模拟配置，未做真机推理。
- **启动检查**：再次打开已有启动器会刷新版本并显示检查时间，网络中断后可重试。无需重新安装模型。
- [DeepSeek 1214 离线导入](docs/DEEPSEEK-T8.zh-CN.md)，区分官方版、OpenUncensored 和 1017。OpenUncensored 1214 已实测文字、图片、视频抽帧与工具调用。
- OpenUncensored 1214（带 DSpark）：Windows 整合包已内置独立加速引擎（CUDA 13，SM 8.9 / 12.0，含 RTX 5090）。从「DeepSeek 推理速度」选择「质量优先」，再点「保存并切换模型」。仅文本，保留完整路由。需要视觉请选择完整质量（Full）。

- 聊天界面默认中文，右上角可切换英文。设置页顶部固定「进入聊天」。从任意消息创建分支，删除对话前会请求确认。
- Qwen4 新配置默认 32K 上下文。聊天设置旁可选择长度，确认后重启服务。长视频建议使用分段分析；超出生成预算时提示原因，不再只显示一个空白气泡。
- 支持 [OpenUncensored 与 AtomicChat Qwen4 的模型和视觉权重](docs/OPENUNCENSORED-QWEN4.zh-CN.md)。将主 GGUF 和同版 mmproj 放在同一目录，在模型卡片下方选择「仅文本」「图片和视频」或「原生视频」，保存后进入聊天。
- 原生视频为可选实验功能，限 Windows x64、NVIDIA CUDA 13、sm_86、sm_89 或 sm_120（含 RTX 5090），使用 CPU 视觉。首次安装如需 Q4 Lite 0.1.79 CUDA 13 引擎，可在「新版模型专用引擎」中离线导入包内的 `runtime/qwen4-offline/strata-q4-lite-0.1.79-windows-x86_64-cuda-cuda13.tar.gz`。请先检查所需引擎是否匹配。

[Strata](https://github.com/Niko1221/Strata) 的 Windows 整合发行版，提供网页聊天及 OpenAI / Anthropic API。[ComfyUI 节点](https://github.com/T8mars/Comfyui-Strata-T8) 在独立仓库维护和发布。

**内置 Python、锁定依赖、NVIDIA/AMD 引擎及运行库。VisionReady 另含视觉权重、配置模板和许可证；主模型与 MTP 独立分发。** 无需安装 Python、Git 或 CUDA Toolkit，仍需兼容显卡驱动。

## 新模型（0.2.26 附带适配）

**Qwen4-35B-A3B：** 本机已验证 Unsloth `UD-Q4_K_XL` 的两片 GGUF。文本需要两片；图片和抽帧视频另需同一发布的 `mmproj-BF16.gguf`。不要使用 Qwen3.8 或其他家族的投影器。来源：[ModelScope](https://modelscope.cn/models/unsloth/Qwen4-35B-A3B-GGUF) · [Hugging Face 固定修订](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/tree/85a51187d937d87d799be9a10fa30732ee31432c)。

**OrcaRouter Qwen4 Abliterated：** 支持导入 [Mix-31G / Mix-33G](https://huggingface.co/orcarouter/Qwen4-35B-A3B-abliterated-GGUF/tree/b2a21ecd9c38ee6ce71a56015c21cadd74d0a40a) 的单文件结构。每档各放一个目录，在设置页选择该目录，安装签名 Qwen4 NVIDIA 引擎。首次转换另需预留约 27 GB；只支持文本，不支持图片、视频、内置 MTP 或 Loop。模型仓库需登录并同意访问，整合包不下载或附带此权重。Mix-31G 已用 RTX 4060 Ti 16 GB、2048 上下文实测文本；Mix-33G 仅核对文件结构与导入配置，未跑整模型。

1. 将两片 GGUF（及可选投影器）放在同一个独立目录。主模型不放进程序目录，亦不随包分发。
2. 双击 **Strata-T8.exe**，选择该目录并检查。展开“新版模型专用引擎”，核对名称和大小，可下载匹配的签名引擎，或导入离线 `.tar.gz`。这一步不下载模型。
3. 选择 CPU 视觉或仅文本，点击“保存并进入”。首次准备会在模型目录旁的 `.strata-t8-cache` 生成可复用索引；不要删原始 GGUF。客户端使用设置页可复制的 ID；本量化为 `qwen4-35b-a3b-ud-q4_k_xl`，以当前服务的 `/v1/models` 为准。

上面列出的 Unsloth 双片 Qwen4 使用抽帧多图，不能代替支持原生视频的单体版本。打开视频设置、勾选语音转录后，CPU 转录器按时间戳把对白与画面一起送入模型；默认不转录。旧 Qwen 的 T8 原生视频仍走原来的 CUDA 引擎和读头。DeepSeek V4.1 保留独立旧引擎；不要用新版 Control 替换它。

Inkling 2 Mini、Ling-3.2-Air、Tencent Hy4-Flash 本轮仅做代码和无权重检查，未下载真机推理权重。Hy4 AngelSlim GGUF 只走 NVIDIA CUDA 13 通用引擎，不能用 Hy4 的 `.strata` 专用引擎。家族来源、格式和可选文件以 [上游 v0.2.26](https://github.com/Niko1221/Strata/releases/tag/v0.2.26) 为准。感谢上游 Strata、模型作者及 Unsloth。

## 下载与启动

从 [最新 Release](https://github.com/T8mars/Strata-T8/releases/latest) 下载发行资产：

| 资产 | 用途 |
| --- | --- |
| VisionReady-NoMainModel.zip | 推荐，包含视觉编码器 |
| Portable-NoModels.zip | 不含模型权重，需另行安装视觉权重才能分析图片和视频 |

1. 解压运行包，双击 **Strata-T8.exe**，直接打开本地模型设置页；没有主模型也可以进入。`START-HERE.bat` 保留兼容。
2. 选择收到的完整 **Strata-data** 模型目录，点击 **保存并进入**。模型可放在其他磁盘，页面会检查文件、保存配置并启动服务。
3. 后续启动自动进入聊天；在 **模型设置** 点击其他模型卡片即可自动停止当前服务并切换，正在生成的回答会中断。手动输入路径后点 **保存并切换模型**。SC117 变体显示为 **SC117 Uncensored**。关闭启动窗口或按 Ctrl+C 停止。

端口被占用时自动选择空闲端口，以页面显示的地址为准。尚无模型可在设置页主动下载并准备官方 IQ3_S；需要勾选约 89GB 的流量和磁盘说明，普通启动不会下载模型。[模型设置说明](docs/MODEL-SETUP.zh-CN.md)

大于单个附件限制的完整包会分为 `.zip.001` 等分卷。下载同版本同类型的全部分卷、`.parts.json`、`*-ASSEMBLE.ps1` 和 `*-ASSEMBLE.bat`，放在同一目录，双击 `*-ASSEMBLE.bat` 校验并合成 ZIP，再解压。已安装用户继续使用一键组件更新。

Release 附 SHA256，VERIFY-PACKAGE.bat 检查解压文件。请下载发行资产，Source code ZIP 不含运行环境。[整合包说明](README-PORTABLE.zh-CN.md)

## 可选视频对白分析

视频分析设置中可勾选“自动转录语音并分析对白”，默认关闭。使用外置 Confucius4-R2T2 2B Q4_K_M 主模型与配套音频 projector，约 1.46 GB；模型路径独立设置，默认 CPU 转录，按真实时间范围关联对白与画面。支持已有时标字幕、字幕校对和 SRT/JSON 导出。语音权重不进入运行包。[模型安装、路径和使用说明](docs/VIDEO-SPEECH.zh-CN.md)

## 视频进度与更新

可选原片复用、分段与汇总进度恢复、自适应采样和跨段参考，默认关闭，详见[视频进度说明](docs/VIDEO-PROGRESS.zh-CN.md)。完整离线安装入口为 `Strata-T8.exe`；分发时压缩整个文件夹，保留包内运行环境。一键更新可复用未变化的组件，并保留成功升级的离线回退备份。[组件更新与回退](docs/COMPONENT-UPDATES.zh-CN.md)

## ComfyUI

独立 [Strata-T8 节点](https://github.com/T8mars/Comfyui-Strata-T8) 提供 Git 和 Release ZIP 安装，Publisher `t8star`，节点 ID `strata-t8`。Registry 版本审核通过后可在 ComfyUI-Manager 搜索安装。节点仓库提供模型路径、连接配置与示例工作流，涵盖文本、图片、批量分镜和视频分析。

支持文本生成、扩写/翻译、正负提示词、结构化分镜、JSON 提取、图片描述/反推/OCR、批量处理和服务控制。同卡推理结束后确认语言与视觉引擎释放，再返回下游采样；API key 保存在本机，工作流只存档案名称。

[节点说明](https://github.com/T8mars/Comfyui-Strata-T8#readme) · [实机验收](docs/VALIDATION-COMFYUI-T8.md) · [第七组 20 轮检查](docs/AUDIT-20-ROUND7-T8.md)

## 模型下载

默认 GSQ-RCO IQ3_S：主模型两份 GGUF 合计约 **83.62GB**，另需约 **5.22GB** 的 MTP 辅助权重及预处理空间。

| 来源 | 地址 |
| --- | --- |
| ModelScope，优先 | [主模型与视觉权重](https://modelscope.cn/models/ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF) · [MTP checkpoint](https://modelscope.cn/models/Qwen/Qwen3.8-Flash-Next) |
| 国内镜像 | [IQ3_S GGUF](https://hf-mirror.com/ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF/tree/main/IQ3_S) |
| Hugging Face | [IQ3_S GGUF](https://huggingface.co/ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF/tree/main/IQ3_S) · [MTP checkpoint](https://huggingface.co/Qwen/Qwen3.8-Flash-Next) · [固定视觉版本](https://huggingface.co/ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF/tree/ed59f92082b1e93c0e96d60a8b11aab089b52f09) |

收到完整 Strata-data 可直接导入。自行准备用 PREPARE-MODEL.bat，按 ModelScope → 国内镜像 → Hugging Face 下载缺失文件并核对 SHA256，只提取 MTP 所需张量。普通启动和更新不下载主模型或 MTP。VisionReady 内置 **907,543,008 字节**的 BF16 mmproj，首次看图无需补下载。

| 路径 | 内容 |
| --- | --- |
| Strata-T8/vision/weights/mmproj-Qwen3.8-Flash-Next-BF16.gguf | 整合包内置视觉编码器 |
| Strata-data/portable-model.json | 完整模型数据描述 |
| Strata-data/models/IQ3_S/ | 两个主模型 GGUF 分片 |
| Strata-data/packs/iq3_s/ | 预处理专家包与分词器 |
| Strata-data/mtp/rt/ | MTP experts.bin、dense.bin、dense.txt |

Strata-data 可位于运行包内、旁边或导入的其他路径；仅下载主模型 GGUF 后需运行 PREPARE-MODEL.bat 完成准备。

## DeepSeek 本地模型

支持独立的 DeepSeek-V4.1-Flash-1017 和 1214 pack 目录，默认 Full 完整质量，可选择 Faster，DeepSeek 上下文默认 8192，不是上限。在「模型设置 → 运行设置 → 上下文长度」填写 16384、32768 等数值，保存后重启服务。整合包最高 131072（128K），模型包声明的上限更小时以模型包为准。上下文包含输入和输出，越长越占显存和内存。具备完整视觉塔的 pack 可在「视觉模式」中选择「NVIDIA GPU 视觉」，默认关闭；已有文本 pack 可继续使用。视频按时间戳抽帧，可附带转录对白，不支持 Qwen 原生时序编码。[文件要求、模型来源与导入](docs/DEEPSEEK-T8.zh-CN.md)。

## 环境与更新

Windows 10 1903+/11 x64、AVX2 CPU、SSD。NVIDIA RTX 20/30/40/50 系列建议 12GB 以上显存、驱动 580+；IQ3_S 建议 96GB 以上 RAM。RTX 4060 Ti 16GB / 128GB RAM 的验证范围见[本版验收](docs/VALIDATION-UPSTREAM-0213-T8.md)和[此前硬件基线](docs/VALIDATION-UPSTREAM-026-T8.md)。AMD 文本兼容以[上游列表](docs/AMD_HIP.md)为准，尚无 AMD 实机验收，Windows AMD 视觉暂不支持。

启动时后台自动检查版本；模型设置页提供 **检查更新 / 一键更新**，聊天页 About 也可进入。更新窗口显示下载、校验、备份与安装进度，网络中断可自动重试，完成后重新打开模型设置页；模型与配置保留，失败回滚。命令行仍可在退出服务后运行 **UPDATE-PORTABLE.bat**。旧 NoModels 用户先更新，再用 **INSTALL-VISION.bat** 切换；节点通过自己的 Manager/仓库更新后重启 ComfyUI。

仓库每日检查上游正式版本并生成升级候选；完成合并审查和回归验收后，再手动触发发布。用户整合包仍自动检查 T8 正式版，并支持一键更新。[更新机制](docs/UPDATING-T8.md)

整合包 **0.2.44-t8.1** 接入上游 [v0.2.44](https://github.com/Niko1221/Strata/releases/tag/v0.2.44) 控制组件，保留 0.2.31 兼容路径。整合包保留基础引擎 **0.1.59**，Qwen4 可使用签名引擎 **0.1.79**。兼容 [ComfyUI 节点 1.3.6](https://github.com/T8mars/Comfyui-Strata-T8/releases/tag/v1.3.6)（协议 1）。保留 T8 的 EXE、模型切换、局域网 API、完整时长视频分段、进度恢复、语音转录和音画联合分析。已有模型无需重新下载。详见 [Release](https://github.com/T8mars/Strata-T8/releases/latest) 和[更新说明](docs/UPDATING-T8.md)。

上游在适用 NVIDIA 配置中默认启用专家尾部跳过和实测 PCIe 分配，回答可能略有变化。需要恢复此前行为，可在运行配置的 `env` 对象设置 `"STRATA_ROUTE_TAIL_SKIP":"0"` 和 `"STRATA_PCIE_FRAC_DEFAULT":"old"`，然后重启；已有显式 `--pcie-frac` 参数继续优先。上游性能数字取决于硬件与模型，不代表本机速度。

OpenAI Base URL：页面所示服务地址加 `/v1`（空闲时默认 `http://127.0.0.1:8080/v1`）；Anthropic：`/v1/messages`；Responses：`/v1/responses`。默认仅本机。在模型设置页展开 **API 访问设置**，选择 **开放局域网 API**、生成并复制至少 16 位 API Key，再保存；已运行的服务自动重启。就绪后复制 **局域网 Base URL** 和实际模型 ID 给同一局域网的客户端，填写相同密钥。设置页仍只在本机开放。[访问设置](docs/MODEL-SETUP.zh-CN.md#局域网-api)

源码 [MIT](LICENSE)，视觉权重 [Apache-2.0](vision/LICENSE.txt)，其他组件保留随附许可证。感谢 [Niko1221/Strata](https://github.com/Niko1221/Strata)、[Qwen](https://huggingface.co/Qwen)、[ISTA-DASLab](https://huggingface.co/ISTA-DASLab)、[ComfyUI](https://github.com/Comfy-Org/ComfyUI) 和社区贡献者。[上游 README](README-UPSTREAM.md)

## T8star 与资源

**By T8star** · [整合包仓库](https://github.com/T8mars/Strata-T8) · [ComfyUI 节点仓库](https://github.com/T8mars/Comfyui-Strata-T8)

| 链接 | 地址 |
| --- | --- |
| B站 | [B站](https://space.bilibili.com/385085361) |
| YouTube | [YouTube](https://www.youtube.com/@T8star-Aix/) |
| API | [API](https://api.seedance.nz/sign-up?aff=5f4w) |
| 免费画廊 | [免费画廊](https://www.openzhenzhen.com) |
| 在线 AI 应用 | [在线 AI 应用](https://www.runninghub.ai/zh-cn/user-center/1907375370302308353/userPost?inviteCode=rh-v1121) |
| ComfyUI 整合包 | [ComfyUI 整合包](https://pan.quark.cn/s/264edb7e36bd) |
| Hugging Face | [Hugging Face](https://huggingface.co/t8star) |

**本地可选扩展：** Qwen4 的 MTP 与 Loop 默认关闭。需要时在模型运行设置中单独勾选；不下载辅助权重。GGUF 的 MTP 使用模型目录下已制备的 `mtp-rt/`，原生档使用匹配的 `Qwen4-35B-A3B-MTP.strata`；Loop 使用同目录经校验的 `Qwen4-35B-A3B-Loop.safetensors`，仅限上游支持的后端。Windows 两项不同时启用。Qwen3.6、Ornith 可选择含对应 GGUF 的目录，视觉文件必须是该家族的投影器。
