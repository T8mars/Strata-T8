## Strata-T8 0.2.44-t8.1

### Muse-Glimmer 1.5 30B

- **已有 ComfyUI 单文件**：接入本机 ComfyUI 文本服务。**已有 GGUF**：选择主文件，安装匹配的 strata-glimmer 引擎。二选一，不需要重复下载。模型和 ComfyUI 不随包提供。
- **可选 Windows CPU 文本加速**：适用于 W4A8 单文件，需 AVX2 + AVX-VNNI、至少 32 GiB 可用内存和自己的 ComfyUI 环境。独立入口需按文档构建本机内核，不是普通整合包的默认模式。
- **DFlash 自动判断**：独立 CPU 入口可选自动、关闭或始终尝试。自动模式在草稿收益不足时切回主模型。页面区分请求和实际执行，支持在同一对话里复用相同前缀。已实测 W4A8 文本生成；不同内容的收益不同，不承诺固定倍数。外部 ComfyUI 桥接无法确认实际草稿批次。
- **兼容性**：同步上游 0.2.44 控制组件，旧 Hy4.0 和已有配置保留 0.2.31 兼容路径。保留 DeepSeek 1214 智能加速和 Qwen4 SQV1 视频组件。未对所有 GGUF 和显卡组合逐一实测。

[模型选择、CPU 构建及启动说明](https://github.com/T8mars/Strata-T8/blob/v0.2.44-t8.1/docs/GLIMMER-T8.zh-CN.md)

### 下载与升级

- **已有用户**：结束正在生成的对话，在「模型设置」选择「检查更新 → 一键更新」。无需重新下载模型。
- **新安装**：只选一种 Windows x64 整合包，下载同名前缀的 7 个文件（.zip.001、.zip.002、.zip.003、.zip.parts.json、.zip.sha256、.zip-ASSEMBLE.bat、.zip-ASSEMBLE.ps1），放在同一目录。运行 .zip-ASSEMBLE.bat，解压合并后的 ZIP，双击 Strata-T8.exe。其余组件由更新器使用。
- **Portable-NoModels**：含 EXE、Python、引擎和运行依赖，不含模型权重。已有 DeepSeek 或 Qwen4 模型的用户选这个即可。
- **VisionReady-NoMainModel**：仅额外附带 Qwen3.8 视觉投影器，不含主模型、语音模型或 Qwen4、DeepSeek 视觉权重。

[安装指南](https://github.com/T8mars/Strata-T8/blob/v0.2.44-t8.1/README-PORTABLE.zh-CN.md) · [DeepSeek 设置](https://github.com/T8mars/Strata-T8/blob/v0.2.44-t8.1/docs/DEEPSEEK-T8.zh-CN.md) · [本次变更](https://github.com/T8mars/Strata-T8/compare/v0.2.31-t8.6...v0.2.44-t8.1)

## Strata-T8 0.2.31-t8.6

### 两处用户反馈

- **1214 聊久了答案被截断**：8K 是输入、历史和输出共享的窗口。聊天输入框旁新增「自动压缩」（默认关闭）。勾选后，纯文本对话会按实际 token 数给回答留空间，保留系统指令、当前问题和最近对话，较早内容可能摘录或整轮略过。页面显示本轮压缩结果。原始聊天不改写。纯文本问题因历史超长被拒绝时，也可点「仅本次压缩重试」。单条问题过长请缩短或切换更大窗口。
- **Qwen4 35B 的 30 系原生视频**：SQV1 新增 sm_86，保留 sm_89 和 sm_120；30 系和 5090 仅核验原生机器码及模拟配置，非真机实测。请使用 [配套的主 GGUF 和 mmproj](https://github.com/T8mars/Strata-T8/blob/v0.2.31-t8.6/docs/OPENUNCENSORED-QWEN4.zh-CN.md)，检查目录，选「原生视频」后保存。需要 CUDA 13 兼容驱动。DeepSeek 专用文本加速组件仍为 sm_89、sm_120。
- **[ComfyUI 节点 1.3.6](https://github.com/T8mars/Comfyui-Strata-T8/releases/tag/v1.3.6)**：同步字幕、音轨与视频取帧的时间边界，节点与整合包需分别更新。

### DeepSeek 1214：新增 T8 智能加速（试用）

- **怎么开启**：在模型设置选择带配套 DSpark 的 OpenUncensored 1214，选择「DeepSeek 推理速度 → T8 智能加速」，保存并进入。两种 Windows 整合包都含所需引擎，不含 DeepSeek 权重。已有完整模型无需重新下载或转换。
- **什么时候用**：同一份资料连续追问、反复使用相同的系统提示或工具说明，建议试智能档。普通短问不一定更快，**默认仍是 Full**。智能档仅支持文本，切换「图片和视频」会选回完整质量，请重新保存。
- **如何加速**：独立引擎 0.1.91 保留主模型 6 个专家，验证草稿并在低命中时退避。复用完全匹配的提示前缀。在实测的 RTX 4060 Ti 16GB 上，满足内存条件时给长提示单独分配处理空间。
- **看实际效果**：聊天页区分草稿已加载和本轮是否实际参与，显示上轮采纳、复用、正文首字及整轮耗时。采纳率不是加速比，不承诺输出与其他引擎逐字相同。
- **兼容性**：旧模型 ID、上下文设置、Full 和质量优先引擎保留。新引擎在就绪前退出时，条件允许则尝试一次稳定版 Full；不会重发已开始的回答。

### 下载与升级

- **已有用户**：结束正在生成的对话，在「模型设置」选择「检查更新 → 一键更新」。无需重新下载模型。
- **新安装**：只选一种 Windows x64 整合包，下载同名前缀的 7 个文件（.zip.001、.zip.002、.zip.003、.zip.parts.json、.zip.sha256、.zip-ASSEMBLE.bat、.zip-ASSEMBLE.ps1），放在同一目录。运行 .zip-ASSEMBLE.bat，解压合并后的 ZIP，双击 Strata-T8.exe。其余组件由更新器使用。
- **Portable-NoModels**：含 EXE、Python、引擎和运行依赖，不含模型权重。已有 DeepSeek 或 Qwen4 模型的用户选这个即可。
- **VisionReady-NoMainModel**：仅额外附带 Qwen3.8 视觉投影器，不含主模型、语音模型或 Qwen4、DeepSeek 视觉权重。

[安装指南](https://github.com/T8mars/Strata-T8/blob/v0.2.31-t8.6/README-PORTABLE.zh-CN.md) · [DeepSeek 设置](https://github.com/T8mars/Strata-T8/blob/v0.2.31-t8.6/docs/DEEPSEEK-T8.zh-CN.md) · [本次变更](https://github.com/T8mars/Strata-T8/compare/v0.2.31-t8.5...v0.2.31-t8.6)

## Strata-T8 0.2.31-t8.5

### DeepSeek 上下文可调，8K 不再是上限

- 修复手动输入 32768 后，保存、重新打开设置或重建配置时又变回 8192 的问题。已有 8K 配置不会自动升档。
- 在「模型设置 → 运行设置 → 上下文长度」填写 16384（16K）或 32768（32K）等数值，保存后重启服务。聊天页快捷框可选 2K、4K、8K、16K、32K、64K、128K，跳转到设置页确认后才会重启。
- 默认 8192，允许手动输入 512–131072。模型包声明的上限更低时以模型包为准。超过上限会明确提示，不再静默缩短。
- 上下文是输入、历史记录和输出共用的预算，不是单次回复长度。长上下文需要更多显存和内存，建议从 16K 逐步调高。128K 为设置上限，不保证所有设备都能运行。

### 下载与升级

- **已有用户**：结束正在生成的对话，在「模型设置」选择「检查更新 → 一键更新」。无需重新下载模型。
- **新安装**：只选一种 Windows x64 整合包，下载同名前缀的 7 个文件（.zip.001、.zip.002、.zip.003、.zip.parts.json、.zip.sha256、.zip-ASSEMBLE.bat、.zip-ASSEMBLE.ps1），放在同一目录。运行 .zip-ASSEMBLE.bat，解压合并后的 ZIP，双击 Strata-T8.exe。其余组件由更新器使用。
- **Portable-NoModels**：含 EXE、Python、引擎和运行依赖，不含模型权重。已有 DeepSeek 或 Qwen4 模型的用户选这个即可。
- **VisionReady-NoMainModel**：仅额外附带 Qwen3.8 视觉投影器，不含主模型、语音模型或 Qwen4、DeepSeek 视觉权重。

[安装指南](https://github.com/T8mars/Strata-T8/blob/v0.2.31-t8.5/README-PORTABLE.zh-CN.md) · [DeepSeek 设置](https://github.com/T8mars/Strata-T8/blob/v0.2.31-t8.5/docs/DEEPSEEK-T8.zh-CN.md) · [本次变更](https://github.com/T8mars/Strata-T8/compare/v0.2.31-t8.4...v0.2.31-t8.5)

## Strata-T8 0.2.31-t8.4

### 视频、聊天和模型设置修复

- **视频分析**：修复分段交界处重复取帧、带起始时间偏移的视频时间轴不准等问题。改进任务中断后的恢复和异常提示。
- **语音转录**：修正转录时间与视频片段的对齐，处理取消、超时和媒体读取异常。
- **聊天**：修复流式回复、对话分支和历史记录恢复中的异常，改进浏览器存储空间不足时的提示。
- **模型设置**：修复部分 Qwen4 模型无法恢复纯文本或视觉模式、切换模型时手动填写的上下文被覆盖的问题。加强 DeepSeek 1214 档位校验，避免冲突配置误显示为完整质量。
- **启动与更新**：改进启动就绪检测和更新组件检查。已有模型可以继续使用，无需重新下载。

### 下载与升级

- **已有用户**：在模型设置页点击「检查更新 → 一键更新」。建议先结束正在生成的对话。
- **新安装**：只选一种 Windows x64 整合包。下载同名前缀的 7 个文件（.zip.001、.zip.002、.zip.003、.zip.parts.json、.zip.sha256、-ASSEMBLE.bat 和 -ASSEMBLE.ps1）到同一目录。运行 -ASSEMBLE.bat，解压合并后的 ZIP，双击 Strata-T8.exe。组件 ZIP 供自动更新使用，无需另下。
- **Portable-NoModels**：含 EXE、Python、引擎和运行依赖，不含模型权重。已有模型的用户选这个即可。
- **VisionReady-NoMainModel**：仅额外附带 Qwen3.8 视觉投影器，不含主模型、语音模型或 Qwen4、DeepSeek 的视觉权重。

[安装指南](https://github.com/T8mars/Strata-T8/blob/v0.2.31-t8.4/README-PORTABLE.zh-CN.md) · [DeepSeek 设置](https://github.com/T8mars/Strata-T8/blob/v0.2.31-t8.4/docs/DEEPSEEK-T8.zh-CN.md) · [本次变更](https://github.com/T8mars/Strata-T8/compare/v0.2.31-t8.3...v0.2.31-t8.4)

## Strata-T8 0.2.31-t8.3

### DeepSeek 1214：移除 2 专家，新增均衡、轻量档

- **移除 2 专家**：模型设置和整合包命令行不再提供 Sprint、纯文本 Turbo。旧 2 专家配置通过启动器重新加载或配置时，默认回到完整质量（6 专家）。旧版视觉 Turbo 保持 3 专家，显示为「轻量」。
- **均衡（4 专家）**：仅文本，适合对话和写作初稿。开启 GPU 视觉时切回完整质量。
- **轻量（3 专家）**：支持文本、图片和视频抽帧。切换视觉不会再降到 2 专家。图片、视频需要匹配的视觉组件。
- 两个新档位均需 **OpenUncensored DeepSeek V4.1 Flash 1214 + 匹配的 DSpark 草稿模型**。减少专家数仍可能降低准确性。重要推理、计算和代码任务建议用 6 专家。保留 Full、Faster、DSpark 和质量优先。

打开「模型设置 → DeepSeek 推理速度」，选择档位并保存。原模型文件可继续使用。[详细设置与迁移说明](https://github.com/T8mars/Strata-T8/blob/v0.2.31-t8.3/docs/DEEPSEEK-T8.zh-CN.md)

### 下载与升级

- **已有用户**：模型设置页点「检查更新 → 一键更新」。如使用脚本，请将旧的 `--speed sprint` / `--speed turbo` 改成 `--speed full`、`--speed balance4` 或 `--speed light3`。
- **新安装**：只选一种 Windows x64 整合包。下载同名前缀的全部分卷（.001、.002、.003）、.parts.json、.sha256、-ASSEMBLE.bat、-ASSEMBLE.ps1 到同一目录。运行 -ASSEMBLE.bat，解压完整 ZIP 后双击 Strata-T8.exe。组件 ZIP 用于自动更新，不需要单独下载。
- **Portable-NoModels**：含 EXE、Python、引擎和运行依赖，不含模型权重。
- **VisionReady-NoMainModel**：另附 Qwen3.8 视觉投影，不含主模型、语音模型或 DeepSeek 视觉权重。

[安装指南](https://github.com/T8mars/Strata-T8/blob/v0.2.31-t8.3/README-PORTABLE.zh-CN.md) · [上游 Strata v0.2.31](https://github.com/Niko1221/Strata/releases/tag/v0.2.31)

By T8star

## Strata-T8 0.2.31-t8.2

基于 [Strata v0.2.31](https://github.com/Niko1221/Strata/releases/tag/v0.2.31)。本次更新为 RTX 5090 增加原生 CUDA 机器码，并修复启动时版本检查的问题。

- **Qwen4 原生视频**：SQV1 语言引擎同时包含 sm_89 和 sm_120。原生时序仍为可选项，需匹配的 Qwen4 模型与视觉投影，视觉编码仍在 CPU 执行。[模型与设置](https://github.com/T8mars/Strata-T8/blob/v0.2.31-t8.2/docs/OPENUNCENSORED-QWEN4.zh-CN.md)
- **DeepSeek 1214**：OpenUncensored + DSpark 的「质量优先」和「冲刺」两个文本档新增 sm_120 支持。基础引擎不变；如需视觉，请选完整质量并开启视觉，视频采用时间戳抽帧。[模型与设置](https://github.com/T8mars/Strata-T8/blob/v0.2.31-t8.2/docs/DEEPSEEK-T8.zh-CN.md)
- **启动检测**：再次打开运行中的启动器也会刷新版本；合并正在进行的检查，显示检查时间。网络响应中断不再卡住，恢复连接后可重试。保留现有模型和配置。
- **验证范围**：RTX 4060 Ti 已实测 SQV1 和两种 DeepSeek 文本档；RTX 5090 已通过 sm_120 二进制检查与模拟启动配置验证，尚未进行该卡真机推理。

### 下载与升级

- **Portable-NoModels**：包含 EXE、Python 3.12.10、引擎和运行依赖，不含主模型、视觉权重及语音模型。
- **VisionReady-NoMainModel**：在上述环境基础上附带 Qwen3.8 视觉投影和配置，不含主模型或语音模型。
- **全新安装**：只选一个版本，下载同名 ZIP 的所有分卷（.001、.002、.003）、.parts.json、.sha256、-ASSEMBLE.bat、-ASSEMBLE.ps1 到同一文件夹。运行 -ASSEMBLE.bat 后解压完整 ZIP，双击 Strata-T8.exe。组件 ZIP 供自动更新使用，不要逐个解压。
- **已有安装**：在模型设置页点「检查更新 → 一键更新」。旧版检查卡住时，先完全退出启动器再重试，或解压新版到新目录，重新选择已有模型。[安装说明与模型来源](https://github.com/T8mars/Strata-T8/blob/v0.2.31-t8.2/README-PORTABLE.zh-CN.md)

By T8star · 感谢 Strata 上游和各依赖维护者。

## Strata-T8 0.2.31-t8.1

基于 [Strata v0.2.31](https://github.com/Niko1221/Strata/releases/tag/v0.2.31)。原有 Qwen4、DeepSeek 1017 模型目录可继续使用。

- **直接选择模型**：在「本地模型」点「选择 DeepSeek 1214 GGUF」，也可以选已准备好的根目录或 weights 文件夹。换盘后只读取选中的目录，不再回到旧路径。界面会检查主模型和 Engram，分别提示视觉、DSpark 是否可用。仅聊天时可不带这两个可选组件。请保留原目录结构、索引、分词器和文件修改时间。
- **DeepSeek 1214**：离线导入时区分官方版、OpenUncensored 与 1017。使用已准备好的模型目录，视觉需配套视觉塔。视频分析采用带时间戳的抽帧，可叠加语音转录。[模型来源与导入方法](https://github.com/T8mars/Strata-T8/blob/v0.2.31-t8.1/docs/DEEPSEEK-T8.zh-CN.md)
- **质量优先**：两个包均附带独立加速引擎。带 DSpark 的 OpenUncensored 1214 可在 CUDA 13、SM 8.9 显卡上启用，仅文本，保留 6 个专家。默认仍为完整质量（Full）。需要视觉请选 Full。极速和实验性冲刺会减少专家数，可能影响正确性。
- **短回复**：质量优先档下，未指定思考强度和预算、输出上限为 1–47 token 时直接作答，避免思考占满回复。显式设置优先。
- **Qwen4 视频**：保留 SQV1 时序编码组件、分段分析和可选语音转录。[配套模型与视觉文件](https://github.com/T8mars/Strata-T8/blob/v0.2.31-t8.1/docs/OPENUNCENSORED-QWEN4.zh-CN.md)

### 下载与升级

- **VisionReady-NoMainModel**：内置 Windows EXE、Python 3.12.10、运行依赖、基础引擎、CPU 语音运行环境、Qwen3.8 视觉投影和配置。**不含主模型、ASR 权重、MTP 或 drafter**。
- **Portable-NoModels**：同样包含程序和运行环境，但不带视觉权重。
- **全新安装**：下载同一版本同一类型的全部 ZIP 分卷、清单和合并脚本，运行 `-ASSEMBLE.bat` 后解压；如提供完整 ZIP，直接解压。打开 **Strata-T8.exe**，在设置页选模型目录。组件 ZIP 供自动更新，不要逐个解压。
- **已有安装**：从设置页检查更新；失败时保留原目录，按提示重试或手工解压到新目录。模型无需重新下载。各模型下载源和路径见[安装说明](https://github.com/T8mars/Strata-T8/blob/v0.2.31-t8.1/README-PORTABLE.zh-CN.md)。

By T8star · 感谢 Strata 上游和各依赖维护者。

## Strata-T8 0.2.30-t8.2

- **聊天**：默认中文，支持中英文切换；新增删除确认、整段对话分支和从指定消息创建分支。设置页顶部可直接进入聊天。
- **上下文**：Qwen4 新配置默认 32K。聊天框旁可快捷调整，确认后重启服务。为视频回答预留正文空间，生成被截断时显示提示。
- **视频**：模型卡片下直接选择仅文本、图片和视频、原生视频。OpenUncensored / AtomicChat 兼容版本可启用 SQV1 双帧编码（实验，Windows NVIDIA CUDA 13、sm_89、CPU 视觉）。保留抽帧、长视频分段和可选语音转录。
- **模型**：校验并复用已有 Qwen4 缓存，保留对应模型的视觉设置。内含已签名的 Q4 Lite 0.1.79 CUDA 13 离线引擎包。主模型、配套 Qwen4 mmproj 和转录权重仍需单独准备。[模型与安装路径](https://github.com/T8mars/Strata-T8/blob/v0.2.30-t8.2/docs/OPENUNCENSORED-QWEN4.zh-CN.md)

### 下载与升级

- **VisionReady-NoMainModel**：内置 Windows EXE、Python 3.12.10、运行依赖、基础引擎、CPU 语音运行环境、Qwen3.8 视觉投影和配置。**不含主模型、ASR 权重、MTP 或 drafter**。
- **Portable-NoModels**：同样包含程序和运行环境，但不带视觉权重。
- **全新安装**：下载同一版本同一类型的全部 ZIP 分卷、清单和合并脚本，运行 `-ASSEMBLE.bat` 后解压；如提供完整 ZIP，直接解压。打开 **Strata-T8.exe**，在设置页选模型目录。组件 ZIP 供自动更新，不要逐个解压。
- **已有安装**：从设置页检查更新；失败时保留原目录，按提示重试或手工解压到新目录。模型无需重新下载。各模型下载源和路径见[安装说明](https://github.com/T8mars/Strata-T8/blob/v0.2.30-t8.2/README-PORTABLE.zh-CN.md)。

By T8star · 感谢 Strata 上游和各依赖维护者。

## Strata-T8 0.2.26-t8.2

基于 [Strata v0.2.26](https://github.com/Niko1221/Strata/releases/tag/v0.2.26)，建议搭配 [ComfyUI-Strata-T8 1.3.5](https://github.com/T8mars/Comfyui-Strata-T8/releases/tag/v1.3.5)。保留模型目录、配置、API 协议 1 和现有工作流。

- **视频与字幕**：修复下一段视频误用上次手动字幕、短音轨结束后的视频片段误报失败、延迟音轨被截断。历史中的完整分析可从已有证据重新生成。
- **启动与更新**：修正过期引擎方案、离线引擎重装和回退列表；同一文件的下载使用进程锁，避免覆盖续传进度。已校验文件不会因辅助记录写入失败而被误报失败。
- **模型导入**：Q4 PLE 配套文件不完整时可选完整 Q8 PLE；可选视觉投影器不合格时仍能导入完整文本模型。选中的文件仍进行完整校验。
- **交互验收**：在隔离 Chrome 中验证模型 ID 复制、局域网密钥提示、视频时长和字幕预览。测试不包含新一轮真实模型推理。

### 下载与升级

- **VisionReady-NoMainModel**：内置 Windows EXE、Python 3.12.10、运行依赖、基础引擎、CPU 语音运行环境、Qwen3.8 视觉投影和配置。**不含主模型、ASR 权重、MTP 或 drafter**。
- **Portable-NoModels**：同样包含程序和运行环境，但不带视觉权重。
- **全新安装**：下载同一版本同一类型的全部 ZIP 分卷、清单和合并脚本，运行 `-ASSEMBLE.bat` 后解压；如提供完整 ZIP，直接解压。打开 **Strata-T8.exe**，在设置页选模型目录。组件 ZIP 供自动更新，不要逐个解压。
- **已有安装**：从设置页检查更新；失败时保留原目录，按提示重试或手工解压到新目录。模型无需重新下载。各模型下载源和路径见[安装说明](https://github.com/T8mars/Strata-T8/blob/v0.2.26-t8.2/README-PORTABLE.zh-CN.md)。

OpenUncensored／AtomicChat 的专用 Qwen4 原生时序引擎仍不内置于这两种标准发行包。**By T8star** · 感谢 Strata 上游和各依赖维护者。

## Strata-T8 0.2.26-t8.1

同步上游 [Strata v0.2.26](https://github.com/Niko1221/Strata/releases/tag/v0.2.26)。这是 T8 的 Windows 便携版，保留独立 [ComfyUI-Strata-T8](https://github.com/T8mars/Comfyui-Strata-T8) 节点 1.3.4 的接口、模型切换、可复制 API 名称、带密钥的局域网访问、视频分段和可选语音转录。

- **Qwen4 35B A3B**：Unsloth UD-Q4_K_XL 已在 RTX 4060 Ti 16 GB 实测文字、图片及抽帧视频。配套视觉文件请使用对应的 Qwen4 投影，不要与 Qwen3.8 混用。[ModelScope](https://modelscope.cn/models/unsloth/Qwen4-35B-A3B-GGUF) · [Hugging Face](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF)
- **OrcaRouter Qwen4 Abliterated**：新增 Mix-31G / Mix-33G 单文件导入；这两个权重只支持文本，不启用图片、视频、MTP 或 Loop。每档放一个独立目录，模型需从 [Hugging Face](https://huggingface.co/orcarouter/Qwen4-35B-A3B-abliterated-GGUF) 单独获得。首次准备请另外预留约 27 GB。Mix-31G 已用 RTX 4060 Ti 16 GB、2048 上下文实测文本；Mix-33G 未做整模型推理。
- **旧模型与视频**：SC117 的原生时序仍使用配套兼容引擎；Qwen4 的抽帧不标成原生。现有 DeepSeek V4.1-Flash 保留独立兼容引擎。修复模型热切换后残留错误的引擎标记，以及部分新模型可以读图却被视频入口误判的情况。
- **升级**：修复跨盘备份容易占满系统盘、以及清单误写打包机 Python 依赖的问题。两版均可从旧版设置页检查并应用更新。建议首次升级前保留独立备份。

- **任务与字幕**：修复任务列表异步覆盖、删除后误恢复、草稿或附件被改动，以及字幕预览、下载误用上一段视频。迟到音轨前的窗口正确返回无音轨样本，字幕时间修正只裁剪或丢弃越界对白。
- **启动与升级**：切换模型或 API 设置失败时尝试恢复原设置和仍可用的服务；修复更新恢复状态以及离线备份不可用时的按钮显示。Windows 临时安装目录已验证复制失败后回退并可重试。
- **验收范围**：最终本地回归覆盖网页、CPU 解码、可选语音流程、独立节点及 Windows 更新。OpenUncensored／AtomicChat 的专用 Qwen4 原生时序组件仍为本地实验，不内置于两种标准发行包。

### 下载

- **Portable-NoModels**：内置 EXE、Python 3.12.10、依赖、CPU 语音环境和基础引擎；不含模型权重。
- **VisionReady-NoMainModel**：在上面基础上附带 Qwen3.8 视觉投影和配置；不含主模型、ASR 权重或草稿模型。
- 首次安装：将所选版本的全部 ZIP 分卷、对应 `parts.json` 和合并脚本放在同一目录。运行 `-ASSEMBLE.bat`，解压合并后的 ZIP，打开 **Strata-T8.exe**，在设置页选模型目录。组件 ZIP 供旧版自动更新，不用于手工逐个解压。

**By T8star** · 感谢 Strata 上游及各模型、运行时维护者。


## Strata-T8 0.2.13-t8.1

同步上游 **v0.2.13**，Control 与 Windows 引擎更新至 **0.1.59**。独立 ComfyUI 节点继续兼容 **1.3.3 / 协议 1**，现有模型可沿用。

- 同步 DFlash2、GPU 顺序、模型加载、下载等待与错误处理、低显存视觉回落修复；不将上游硬件性能数字当作本机测量。
- 视觉启动严格核对 READY/ENCV，改善额外输出、提前退出、超时、取消及子进程清理。
- 修复 HEAD 重定向意外变为 GET；原生构建来源校验覆盖内置 ggml 与拆分 CMake 中的 KQ 动态库。
- 保留 EXE 无模型设置、模型自动切换及 ID 复制、带密钥局域网 API、完整时长视频分段、可选 ASR 与时间戳对白融合、进度恢复、组件更新及离线恢复。
- 更新 EXE 的内嵌版本信息，使用当前完整环境完成测试；12 秒合成视频的后半段画面和对白联合输入通过实机验证，现有 DeepSeek native 包完成四种 API 短请求。

两种完整环境均包含 **Python 3.12.10、依赖、CPU 语音环境、显卡引擎与 EXE**；VisionReady 另含视觉权重与配置。主模型、MTP、drafter 和 ASR 权重单独安装。验收范围与限制见 [本版验收](docs/VALIDATION-UPSTREAM-0213-T8.md)，分发与升级验证见正式 Release。

## Strata-T8 0.2.12-t8.1

同步上游 **v0.2.12**，Control 与官方 Windows 引擎更新至 **0.1.58**。兼容独立 ComfyUI 节点 **1.3.3 / 协议 1**，现有主模型与视觉权重可继续使用。实际公开版本以 GitHub Release 为准。

- 同步 0.2.11、0.2.12 的工具调用、并行结果顺序、图像方向、请求计时、低显存回落和引擎稳定性修复。
- 同步 DFlash2 与多卡相关改进。便携包普通启动不下载主模型、MTP 或 drafter；不将上游特定硬件的性能数字当作本机测量。
- 保留原生视频 GENIV、完整时长分段、语音转录与时标对白融合、进度恢复、局域网 API、模型自动切换和组件更新。
- 桌面端自定义 API 的保存按钮常驻可见，直接保存刚填写的模型 ID；网页 API Key 增加明确保存按钮，原有自动保存继续有效。
- 修复迁移后懒加载丢失回落参数，以及低显存重试绕过取消和 READY 超时的问题；取消或未确认退出时不启动替代引擎。
- 新聊天目录使用精确的用户权限并传递给新文件，修复 Windows 下显式组权限残留。
- 修复旧回答清理误停新模型、工具结束后打断仍显示缓冲文本，以及 MCP 别名误判歧义。
- 运行环境同步 Pillow 13；兼容旧更新器遗留的空依赖记录，修复升级后无法启动，更新和恢复继续保留用户文件。
- 修复 Windows 重定向模型目录，以及视觉引擎架构清单与实际产物不一致；重复配置保持生成文件不变，避免无谓重编。

验收结果与尚未覆盖的硬件见 [本版验收](docs/VALIDATION-UPSTREAM-0212-T8.md)。

## Strata-T8 0.2.10-t8.1

同步上游 **v0.2.10**，Control 与官方 Windows 引擎更新至 **0.1.56**。兼容独立 ComfyUI 节点 **1.3.3 / 协议 1**。

- 同步 DFlash2 选择与失败回落、低显存适配、已有模型文件复用、组件更新恢复和工具调用改进。
- 保留 EXE、无模型设置、自动切换与模型 ID 复制、带密钥局域网 API、全时长视频分段、原生时序输入、可选 ASR 及音画对白融合、进度恢复和自动更新。
- 修复合并后混合图片/视频重复编码、服务就绪文件重复发布、工具参数校验退化，以及 Windows Python 别名遮挡问题。
- 修复首次懒加载的 token bias 能力检查、Responses 错误参数名和中文程序目录中的 ASR 后端加载。
- 修复同步后桌面 Host 的 Windows 凭据文件显式组权限残留，并让 CI 测试失败正确中止后续构建步骤。
- 修复旧模型库别名在大文件编号下的冲突误判，以及系统时钟未推进时的最近使用预设排序。
- DeepSeek pack 具备完整视觉塔时可选择 GPU 图片识别，默认关闭；已有文本 pack 继续使用，视频仍由 Qwen 分析。
- 聊天记录支持保留视频计划和音画证据，原视频和编码结果不写入聊天存储；历史视频提示重新附加文件。
- 上游同步预检不再遍历全部旧包和模型缓存，继续拒绝文件覆盖和路径越界。

模型、MTP、ASR 权重和私有 roadmap 不随包分发。VisionReady 保留视觉权重与配置。新增能力和实际验收限制见[迁移记录](docs/VALIDATION-UPSTREAM-0210-T8.md)；以正式 Release 状态判断是否已发布。

## Strata-T8 0.2.6-t8.4

修复自动更新和设置页的等待、恢复及诊断问题，保留上游 **v0.2.6**、现有原生引擎和 **ComfyUI 1.3.3 / 协议 1**。[修复与验证范围](https://github.com/T8mars/Strata-T8/blob/v0.2.6-t8.4/docs/MAINTENANCE-026-T8-4.md)

- 更新窗口显示下载大小、速度，以及校验、复制、备份、安装和回退进度。
- 下载中断最多尝试三次，同一次更新可续传已写入的部分；服务器忽略续传时重新下载，完整 SHA256 和清单检查保持不变。
- 更新请求回复丢失后仍可重连；长时间等待不再误报失败，后台失败后尝试重开设置页并显示日志。
- 回退备份校验放入后台，状态页保持响应；拒绝无效回退 ID，修复失败后的按钮状态。
- 模型切换中配置暂不可读时仍可查询状态；展示用的回退值不会用于保存、启动或改写 API Key。
- 减少 Windows 路径检查的命令调用开销，保留逐级链接检查，覆盖超长路径和失效目录链接。
- 上游同步失败保存新的分阶段诊断；涉及 workflow 改动的测试候选保存在带校验信息的 Git bundle 中供审查，避免默认令牌权限不足再次中断。真实源码冲突继续明确停止，不自动覆盖 T8 修改。

完整环境继续包含 **EXE、Python 3.12.10、依赖、CPU 语音环境及显卡引擎**；VisionReady 另含视觉权重与配置。主模型、MTP、语音权重和私有 roadmap 不打包。现有用户使用设置页或 **UPDATE-PORTABLE.bat** 更新；若旧版页面没有进度，请查看更新窗口或 `logs/update-helper.log`。新版更新器的改进在升级完成后生效。

## Strata-T8 0.2.6-t8.3

修复上游 PR 审查中确认的四类问题，保留现有原生引擎、T8 功能与 ComfyUI **1.3.3 / 协议 1**。本版仍基于上游 **v0.2.6**，没有整体合入 v0.2.7。[修复来源与验证范围](https://github.com/T8mars/Strata-T8/blob/v0.2.6-t8.3/docs/MAINTENANCE-026-T8-3.md)

- `strata launch --stop` 任一停止失败时返回非零状态，不再同时提示没有服务运行；全部成功和没有运行项的路径保持正常。
- 查找已有 API Key 时跳过不可读档案，继续查找其他有效配置，避免坏记录使旧 Key 查找失效。
- 运行状态列表读取档案失败时清空对应配置，不再崩溃或串用上一份档案的配置路径。
- 源码 `UPDATE.bat` / `update.sh` 先确认 `origin/main` 存在，再判断是否历史重写；普通分歧保留本地历史，真正旧历史仍保留备份后迁移。

两版完整环境继续包含 **EXE、Python 3.12.10、依赖、CPU 语音环境及显卡引擎**；VisionReady 另含视觉权重与配置。主模型、MTP 和语音权重独立安装。新安装下载全部同名分卷及合并脚本；现有用户在设置页或 `UPDATE-PORTABLE.bat` 使用组件更新。

## Strata-T8 0.2.6-t8.2

集中修复发布后六批审查发现的启动、更新与音视频问题。配套独立 ComfyUI 节点 **1.3.3**，保留上游 v0.2.6、现有引擎和协议 1。[修复与验证范围](https://github.com/T8mars/Strata-T8/blob/v0.2.6-t8.2/docs/AUDIT-026-POSTRELEASE-T8.md)

- 托管配置正确选择 CUDA 12/13、AMD 分型及 DeepSeek 引擎；保留模型 API ID、纯文本限制和已有设置。
- 后台任务或可选更新线程启动失败时显示错误并恢复可操作状态，避免首次设置页被阻断。
- 完善更新与回退的文件校验、取消、重试及自有临时文件清理，保留用户数据和真实备份。
- 视频进度校验原片归属及记录结构；锁定文件清理失败可重试，未知文件保留。
- 补齐语音、视频和节点的取消检查；异常时标返回明确错误，损坏语音缓存可重算，可选语音配置损坏不阻断纯视频。

两版继续提供 **EXE、Python 3.12.10、完整依赖、CPU 语音环境及显卡引擎**；VisionReady 另含视觉权重与配置。主模型、MTP 和语音权重单独安装。完整 ZIP 使用校验分卷；现有用户可在设置页一键更新或运行 `UPDATE-PORTABLE.bat`。私有 roadmap 不发布。

本轮为 CPU/HTTP、网页、轻量进程和更新事务验证，未重新测量大模型 GPU 推理或语音识别准确率。发布前完整测试、环境升级回退及公开更新信息的核对结果另附本版 Release。

## Strata-T8 0.2.6-t8.1

同步上游 **v0.2.6**，拆分应用、Control 与引擎版本管理，保留 T8 的 EXE 和网页入口、SC117、API 模型名称、自动模型切换、局域网鉴权、视频完整时间范围、可选语音对白融合及组件更新。配套独立 ComfyUI 节点 **1.3.2 / 协议 1**。

新增已有 **DeepSeek-V4.1-Flash-1017 本地 pack** 接入，模型路径独立，默认完整 6 专家，Faster 5 专家需主动选择。当前接入为文本、思考与工具调用，最多 8K 上下文；图片和视频继续使用 Qwen/SC117。普通启动和导入不下载主模型。[DeepSeek 模型与限制](https://github.com/T8mars/Strata-T8/blob/v0.2.6-t8.1/docs/DEEPSEEK-T8.zh-CN.md)

完整环境包含 Python 3.12.10、锁定依赖、CUDA 12/13 和 AMD 分型引擎、DeepSeek 引擎及 CPU 语音环境；VisionReady 另含视觉权重。主模型、MTP 与语音权重独立安装。超过单资产限额的完整 ZIP 使用带校验的分卷，自动更新仍走原组件协议。上游定时同步只生成审查分支，验收后由维护者发布。[更新说明](https://github.com/T8mars/Strata-T8/blob/v0.2.6-t8.1/docs/UPDATING-T8.md)

修复工具调用结束时的参数保留、误把普通文本识别为调用、关闭服务时的子进程清理、Windows 配置替换、HEAD 重定向意外下载正文、短请求测速计时与超时分类，以及终端小窗口长路径遮挡保存选项。验证范围和硬件限制记录在 [本版验收](https://github.com/T8mars/Strata-T8/blob/v0.2.6-t8.1/docs/VALIDATION-UPSTREAM-026-T8.md)。

三轮联合检查进一步修复模型切换后的端口显示、DeepSeek 设置与文本模式参数、实际 API 鉴权提示、分卷合并失败重试、ASR 相对路径、视频进度存储与失败重试，以及节点排队时旧进度和连接配置被复用的问题。保留默认关闭的语音与进度功能。[修复与验证范围](https://github.com/T8mars/Strata-T8/blob/v0.2.6-t8.1/docs/AUDIT-026-T8.md)

发布复验补充修复 POSIX 备用进程守护：进程由运行转为休眠后仍能核对身份并清理子进程；僵尸状态不再被当成存活进程。Windows 继续使用已有 Job Object 机制。

## Strata-T8 0.1.45-t8.1

同步上游 **v0.1.45**，升级 CUDA/HIP 引擎，合入模型兼容、提示缓存、工具调用解析、思考设置与配置诊断等稳定修复。新安装在低于 24GB 的 NVIDIA 卡上自动推荐 CPU 视觉编码；保留已有 CPU/GPU 选择及显式参数，实验性功能仍按需开启。

修复上游提示缓存与 T8 视频预检、上下文超限拒绝之间的交互，保留临时视觉文件清理和视觉子进程恢复。模型自动切换、局域网 API、视频完整时长分段、可选语音对白融合、自适应采样、进度恢复、自动更新与离线回退继续可用。配套 ComfyUI **1.3.1**，14 个节点 ID 与协议 1 不变。

3011 项严格回归与 Windows/Linux CI 通过。Windows / RTX 4060 Ti 16GB 与 SC117 IQ3_S 完成真实文本、图片恢复、12 秒原生视频 288 帧的时间覆盖、三段语音转录及真实 ComfyUI 工作流验证；ComfyUI 清空内存缓存后复用了 5 个磁盘阶段。AMD/HIP、Intel/SYCL 为编译验证，没有对应硬件推理结论；不据此宣称长视频理解准确率。

两版内置 **Python 3.12.10、完整依赖、显卡运行库、CPU 语音环境和 EXE**。推荐 VisionReady，另含视觉权重与配置；主模型、MTP 与语音模型独立安装。现有用户在设置页一键更新或运行 `UPDATE-PORTABLE.bat`，模型与设置保留。[模型与路径](https://github.com/T8mars/Strata-T8/blob/main/README.md#模型下载) · [本版验证范围](https://github.com/T8mars/Strata-T8/blob/main/docs/VALIDATION-UPSTREAM-0145-T8.md)

## Strata-T8 0.1.44-t8.1

同步上游 **v0.1.44.1**，更新 CUDA/HIP 引擎及固定依赖源码。包含上游的旧 CPU 启动、CUDA 12.0/12.1 编译、安装时保留既有模型规格、Responses API 思考设置等修复。既有模型可继续使用，普通启动和更新不下载主模型。

保留 T8 的 EXE 启动器、无模型设置页、自动模型切换、完整 API ID 复制、默认关闭的带密钥局域网 API、视频全程分段、可选语音对白融合、进度恢复、组件更新与离线回退。配套 ComfyUI **1.3.0** 和协议 1 继续兼容。

修复视觉子进程意外退出后的恢复：主模型仍驻留时仅重启视觉进程，避免把本程序占用的显存误判为其他程序占用而持续返回 503。RTX 4060 Ti 16GB 实测保留主模型进程并恢复图片问答及提示缓存。12 秒、24 FPS 测试视频在网页原生模式完成 288 帧、20 段，覆盖至 11.96 秒，并结合三段带时间戳的真实语音转录。

两版继续内置 Python **3.12.10**、CPU 语音运行环境、显卡运行库和 EXE；VisionReady 含视觉权重及配置。**主模型、MTP 和语音模型独立安装**。[模型与路径](https://github.com/T8mars/Strata-T8/blob/main/docs/VIDEO-SPEECH.zh-CN.md) · [同步与验证范围](https://github.com/T8mars/Strata-T8/blob/main/docs/VALIDATION-UPSTREAM-01441-T8.md)

## Strata-T8 0.1.42-t8.10

新增 **Strata-T8.exe** 启动器，使用包内 Python，无需管理员权限；分发时压缩完整环境文件夹，批处理入口继续可用。新增默认关闭的**局域网 API**：在模型设置页选择访问范围，生成并复制 API Key 后保存，自动重启模型服务并显示局域网 Base URL。设置页始终只在本机开放；访问设置跨模型及升级保留。

修复网页一键更新的启动移交：确认辅助程序就绪后才停止本启动器拥有的服务；更新程序提前退出、启动超时或停止服务异常时保留设置页并显示错误。进度同时记录到 `logs/update-helper.log`。服务重启后旧网页重新获取会话；连接超时可恢复轮询，长时间断开时显示手动恢复说明。

启动依赖失败时标明具体组件，`CHECK-ENV.bat` 自动生成 `logs/runtime-diagnostics.json`，区分 PyAV 文件缺失、系统 DLL 不可用及运行环境问题，并记录内存余量、NVIDIA 状态、包入口和本地服务标识。诊断不下载或加载模型，不记录 API key、完整引擎参数或聊天内容。完善 64GB 内存及 `llama.cpp` 依赖的说明；没有依据用户截图擅自修改模型、内存算法或显卡参数。

验证覆盖启动入口、真实 Windows 更新辅助程序、更新前后的网页会话、完整 ZIP 与组件更新、配置保留及离线回退。发行包继续包含 Python 3.12.10、CUDA/HIP 引擎和 CPU 语音运行环境；VisionReady 含视觉权重、配置与许可证，主模型、MTP 和语音模型独立安装。上游及原生引擎保持 0.1.42，已有视频、语音对白融合和 ComfyUI 1.3.0 / 协议 1 继续保留，本版不改变原生推理计算。

现有用户从设置页或 `UPDATE-PORTABLE.bat` 升级；旧版网页更新没有响应时，可先关闭本整合包的启动窗口，再运行 `UPDATE-PORTABLE.bat`，完成后双击 `Strata-T8.exe`。首次安装建议下载完整 VisionReady ZIP；GitHub 的 Source code 不包含运行环境。

## Strata-T8 0.1.42-t8.9

新增默认关闭的**原片复用与视频进度恢复**：原片上传一次供分段和语音转录复用，已完成的分析与汇总在本机保存 24 小时；刷新或重启相同服务后可恢复。模型、配置或代码变化时拒绝混用旧结果。修复恢复时 12 秒输入与容器小数时长不一致的问题，保留原选择范围和片尾覆盖。

新增可选**自适应采样与跨段衔接**：在全程均匀覆盖的基础上分配部分预算到像素变化附近，使用上一段末帧与有界历史辅助判断。两种视频模式仍使用采样帧；默认均匀采样和已有语音对白融合继续可用。

**一键更新支持组件复用和成功升级后的离线回退**：校验本地文件，只下载变化或损坏的组件；初次安装继续下载完整 ZIP。成功升级保留经校验的备份，可在模型设置页查看并回退。模型、配置、ASR 缓存和视频进度保留。

配套 ComfyUI 节点 **1.3.0**，保留 14 个节点 ID 与协议 1。上游与 CUDA/HIP 引擎仍为 **0.1.42**，Python **3.12.10** 与 CPU 语音组件随包提供；VisionReady 含视觉权重与配置，主模型、MTP、语音模型、音频 projector 和 VAD 独立安装。既有权重可沿用。

验证覆盖 CPU/HTTP、网页恢复、服务重启、官方 ComfyUI VIDEO/PyTorch、组件校验与更新回退。缓存恢复使用受控模型响应检查重复调用；未据此宣称真实长片理解准确率提升。[视频使用与验证范围](https://github.com/T8mars/Strata-T8/blob/v0.1.42-t8.9/docs/VIDEO-PROGRESS.zh-CN.md) · [组件更新与回退](https://github.com/T8mars/Strata-T8/blob/v0.1.42-t8.9/docs/COMPONENT-UPDATES.zh-CN.md)

## Strata-T8 0.1.42-t8.8

新增默认关闭的**语音转录与音画联合分析**：外置 Confucius4-R2T2 2B Q4_K_M + Q8 音频 projector，模型路径独立设置；对所选范围转录一次，按时间戳关联画面与完整对白，支持手工时标字幕、校对和 SRT/JSON 导出。默认 CPU 转录不卸载驻留主模型。

修复上传后修改时长、FPS 或模式仍沿用旧采样；发送前自动重采样，“整个视频”清除旧范围，原视频时长、分析窗口和实际采样时间分开显示。低帧率空窗口明确记录，后续片段与对白继续分析。媒体解码在一次性进程中执行，异常退出最多干净重试一次；取消、超时和损坏结果明确失败，主服务可恢复后续请求。

配套节点 **1.2.0**，新增 Speech Transcribe 并保留原 13 个节点 ID、协议 1。节点修复首尾空窗口对白、字幕偏移与裁切/拼接时间轴。上游及 CUDA/HIP 主引擎保持 **0.1.42**，既有主模型与视觉权重可沿用。模型卡片显示完整 API ID，支持复制，用于 DSH/OpenAI 客户端配置。

两版均内置 Python **3.12.10**、运行依赖及独立 CPU 语音组件。**主模型、MTP、语音模型、音频 projector 和 VAD 不包含**；VisionReady 含视觉权重、配置与许可，Portable-NoModels 不含权重。默认包不含实验性 CUDA 语音组件。更新保留模型、配置及 ASR 缓存，继续支持一键版本更新与上游自动同步。

12 秒合成视频的真实 HTTP/ASR/native 链路覆盖 0–12 秒并包含片尾证据；24 FPS 分段采样取得 288 个不同 PTS。网页 38 项、视频/语音专项 163 项、节点 419 项通过。对白时间为段级近似，不是逐词或口型对齐；原生库偶发故障底层原因尚未确认，已验证进程隔离和恢复。[模型安装与路径](https://github.com/T8mars/Strata-T8/blob/v0.1.42-t8.8/docs/VIDEO-SPEECH.zh-CN.md) · [验收范围](https://github.com/T8mars/Strata-T8/blob/v0.1.42-t8.8/docs/VALIDATION-VIDEO-SPEECH-T8.md)

## Strata-T8 0.1.42-t8.7

模型设置页和聊天页 About 增加 **By T8star**、整合包/节点仓库，以及可展开的社媒与资源链接。包含 B站、YouTube、API、免费画廊、在线 AI 应用、ComfyUI 整合包和 Hugging Face；外部链接只在用户点击时打开。

设置页启动时自动检查最新正式版本，提供 **检查更新 / 一键更新**。点击后停止本启动器的服务，打开进度窗口，沿用既有 SHA256、文件清单、来源校验和失败回滚流程，完成后重新打开设置页。模型及配置保留，离线检查不阻塞使用；源码 checkout 继续通过 Git 更新。

配套节点 **1.1.3** 更新署名、仓库与资源说明，保留 13 个节点、协议 1 和既有视频功能。两版均内置 Python 3.12.10 与依赖；VisionReady 含视觉权重和配置，主模型/MTP 仍独立分发。[安装与更新](https://github.com/T8mars/Strata-T8/blob/v0.1.42-t8.7/README.md)

## Strata-T8 0.1.42-t8.6

双击 **START-HERE.bat** 直接进入模型设置，没有主模型也能打开。点击其他模型卡片自动校验、停止当前服务并切换，显示进度后进入新模型聊天；手动输入路径仍可保存。启动后台检查新版本，离线可用。

视频分析设置默认折叠，按秒数和每秒观察帧数自动规划；10 秒、24 FPS 规划约 240 帧，逐段观察后汇总。修复上传错误无反馈、浮点边界漏帧及汇总时间范围，保留取消时已完成的段数和观察记录；原始视频与图片 payload 不保存到聊天存储。均匀画面可提供 CPU 像素统计，辅助核对颜色与位移。

配套独立节点 **1.1.2** 新增 Full Video Analyze，直接接 VIDEO 或原始 IMAGE 批次，保留原有节点 ID 与协议 1。12 秒、24 FPS 的 CPU 解码取得 288 个不同 PTS；SC117 IQ3_S / RTX 4060 Ti 16GB / 128GB RAM / 32K 上下文完成 2 秒、48 帧合成片的两模式实际推理，正确汇总红→蓝与白圆向右。复杂动作、真实长片及高密度长窗的 GPU 内容质量尚未验收；两种模式都使用采样帧，声音需另附转写文字。[视频说明与验证范围](https://github.com/T8mars/Strata-T8/blob/v0.1.42-t8.6/docs/VIDEO-ANALYSIS.zh-CN.md)

两版内置 Python **3.12.10**、运行依赖与 CUDA/HIP 引擎；推荐 VisionReady，另含视觉权重、配置和许可证。主模型与 MTP 独立安装，现有权重可沿用。上游与原生引擎仍为 **0.1.42**；退出服务后运行 **UPDATE-PORTABLE.bat** 更新，节点独立安装并重启 ComfyUI。

## Strata-T8 0.1.42-t8.5

恢复网页启动入口的后台版本检查，发现新版本时在启动窗口提示，离线启动继续可用。双击 START-HERE.bat 即可进入模型设置，没有主模型也能打开；保存完整模型目录后进入聊天，聊天页可返回设置并更换模型。已有配置在下次启动时自动使用。

运行中可直接选择其他模型，点击保存后自动停止当前服务并切换；目录或端口输入无效时保留原服务。SC117 Uncensored 显示清晰名称和选中状态，聊天页也显示当前模型。NVIDIA 原生视频继续主动开启，未启用时提供设置位置提示。

两版内置 Python 3.12.10 与依赖，VisionReady 另含视觉权重和配置；主模型/MTP 独立分发。官方 IQ3_S 可在网页确认下载需求后准备，优先 ModelScope、国内镜像，再尝试 Hugging Face。上游和 CUDA/HIP 引擎仍为 0.1.42，独立节点保持 1.1.1、协议 1。参见[模型设置说明](https://github.com/T8mars/Strata-T8/blob/v0.1.42-t8.5/docs/MODEL-SETUP.zh-CN.md)。

## Strata-T8 0.1.42-t8.4

首次启动直接打开本地模型设置页，没有主模型也可进入。支持发现或选择完整模型目录、检查文件、保存配置并进入聊天；聊天页可返回模型设置，停止当前服务后切换模型。页面显示处理进度与日志，端口占用时选择空闲端口。

官方 IQ3_S 可在网页确认约 89GB 的下载需求后下载与准备，沿用 ModelScope → 国内镜像 → Hugging Face 和固定 SHA256。普通启动、目录检查及导入不下载；其他变体使用完整模型包，避免混用权重。模型按需加载，关闭启动窗口结束本启动器的子进程。

两版继续内置 Python 3.12.10 与运行依赖；VisionReady 含视觉权重和配置，主模型/MTP 独立分发。上游与 CUDA/HIP 引擎仍为 0.1.42，配套节点保持 1.1.1 和协议 1。无浏览器启动、导入、更新与既有视频功能继续兼容。安装流程见 [模型设置](https://github.com/T8mars/Strata-T8/blob/v0.1.42-t8.4/docs/MODEL-SETUP.zh-CN.md)。

## Strata-T8 0.1.42-t8.3

修复视频采样与分析的时间、证据、透明度和取消边界：MKV 时间偏移、小数裁剪、拼接时钟、采样预算及元数据一致性；原生末帧配对保留真实证据。配套 ComfyUI 节点 **1.1.1** 修复分组汇总引用、空提示词、混合帧尺寸、独立 alpha 和服务重启后的清理。

显式 PQ/HLG HDR 输入需先转 SDR/sRGB，当前不提供自动 tone mapping。普通 SDR 路径及协议 1 保持兼容；已有主模型、MTP 和视觉权重无需重新下载。

基于上游 **v0.1.42**，复用来源已验证的相同 CUDA/HIP 引擎，未修改原生数学。应用 1543 项、节点 347 项 CPU/HTTP 回归通过；新增输入边界经真实 PyAV、官方 VIDEO 与 torch CPU 复验。本版没有重新验收大模型 GPU 或真实长片理解质量；历史实机范围见[视频验收](https://github.com/T8mars/Strata-T8/blob/v0.1.42-t8.3/docs/VALIDATION-VIDEO-T8.md)。

两版都内置 Python **3.12.10** 与运行依赖；VisionReady 另含视觉权重及配置，主模型/MTP 继续独立分发。退出服务后运行 **UPDATE-PORTABLE.bat**，节点单独更新并重启 ComfyUI。

## Strata-T8 0.1.42-t8.2

新增本地视频上传、真实 PTS 采样及带时间戳的视觉分析，配套 ComfyUI 节点 **1.1.0** 的视频采样、分段分析、汇总和证据输出。NVIDIA 另提供主动开启的双帧原生编码，保留官方视频 token、时间前缀和位置布局；默认文字、图片和协议 1 继续兼容。声音可附字幕或转写文本。

整合包内置固定 PyAV/FFmpeg 依赖及许可记录，CUDA 引擎和视觉 helper 由 T8 固定源码构建并记录七架构、来源和 SHA256。HIP 仍使用上游发行引擎。两版都含 Python；VisionReady 含视觉权重和配置，主模型/MTP 独立安装。退出服务后运行 UPDATE-PORTABLE.bat 升级，原生模式使用 `START-HERE.bat --native-video` 开启。

官方完整处理器黄金对照、CPU/CUDA 视觉数值、官方 IQ3_S 与 SC117 短视频真值、真实 Comfy 队列和资源释放均已有验收；具体范围见[视频说明](https://github.com/T8mars/Strata-T8/blob/v0.1.42-t8.2/docs/VIDEO-ANALYSIS.zh-CN.md)。抽帧覆盖不能代表连续观察，长视频质量与 AMD 原生视频不在本次实机结论内。

## Strata-T8 0.1.42-t8.1

同步 [上游 v0.1.42](https://github.com/Niko1221/Strata/releases/tag/v0.1.42)，含 0.1.41 至 0.1.42 的累计变化，CUDA/HIP 引擎升级到 **0.1.42**。包括请求排队保活、取消后缓存恢复、工具调用与思考处理、上下文边界、Windows AMD RAM/commit 保护，以及多卡、Intel 和旧卡修复。上游适用 NVIDIA 配置的两个新默认加速选项可能改变回答，README 提供恢复旧行为的设置；不把上游速度作为本机测量。

修复模型目录默认值导致的整包导入/启动报错、按需加载首个 logit_bias 请求，以及请求大小配置未接通的问题，保留 T8 的请求总时限、严格 JSON/工具校验、视觉私有缓存、取消释放和更新回滚。独立节点保持 **1.0.7** 和协议 1；两版内置 Python **3.12.10** 与运行依赖，VisionReady 含视觉权重、配置及许可证，主模型/MTP 单独分发。现有模型和配置可沿用，退出服务后运行 UPDATE-PORTABLE.bat 升级。

验证范围、实机记录与资源限制见[本版验收](https://github.com/T8mars/Strata-T8/blob/v0.1.42-t8.1/docs/VALIDATION-UPSTREAM-0142-T8.md)。

## Strata-T8 0.1.40-t8.4

同步 [上游 v0.1.40.4](https://github.com/Niko1221/Strata/releases/tag/v0.1.40.4) 及 0.1.40.3 的累计更新，配套 CUDA/HIP 引擎升级到 **0.1.40.4**。包括 Windows AMD 缓存显存预留和 HIP 完整依赖、网页空回答的对话历史、Tokenizer、MTP、Docker 配置及 Intel Linux 源码修复。T8 的请求超时、进程清理、视觉并发、鉴权和更新回滚继续保留。

独立 ComfyUI 节点保持 **1.0.7** 和协议 1。两版均内置 Python **3.12.10** 与运行依赖；VisionReady 另含视觉权重、配置及许可证，主模型/MTP 独立分发。既有模型与用户配置可直接沿用，退出服务后运行 UPDATE-PORTABLE.bat 升级。验证范围见[本版记录](https://github.com/T8mars/Strata-T8/blob/v0.1.40-t8.4/docs/VALIDATION-UPSTREAM-01404-T8.md)。

**1870 项严格回归**通过，零失败、错误或跳过。RTX 4060 Ti 16GB / 128GB RAM 完成三类 ComfyUI 实际绘图、API 十项生命周期、双引擎退出和显存恢复。Windows AMD、Intel、Pascal 未做本机硬件验收；本包使用 CUDA 13，Pascal 修复属于上游 CUDA 12 版。

## Strata-T8 0.1.40-t8.3

修复 HTTP 慢流可延长读取时限、原生启动返回畸形或零 context 的 READY 时留下子进程，以及连续视觉请求在复制图像嵌入前发生缓存驱逐的问题。非有限环境超时回退默认值，显式 0 仍关闭超时。

与独立节点 **1.0.7** 配套；节点修复 Release ZIP / Registry 安装后的托管启动元数据缺失，并新增打包版本和兼容信息门禁。完整逐轮检查和验证范围见 [第八组报告](https://github.com/T8mars/Strata-T8/blob/v0.1.40-t8.3/docs/AUDIT-20-ROUND8-T8.md)。

沿用上游及 CUDA/HIP 引擎 **0.1.40.2**、Python **3.12.10** 和协议 1。两版均包含运行依赖；VisionReady 含视觉权重、配置及许可证，主模型/MTP 独立分发。既有模型无需重新下载；旧整包运行 UPDATE-PORTABLE.bat 升级，模型、配置和用户文件保留。节点 Registry 审核以官方状态为准。

## Strata-T8 0.1.40-t8.2

同步 [上游 v0.1.40.2](https://github.com/Niko1221/Strata/releases/tag/v0.1.40.2)，更新至 0.1.40.2 CUDA/HIP 引擎。主模型、MTP 和既有视觉权重可直接复用，ComfyUI 节点 1.0.6 与 Protocol 1 保持兼容。

同步引擎的 KV、resident experts、多 GPU 和文件缓存修复；服务新增 READY/ENC 超时、分块 HTTP 请求、EXIF 图片方向校正、多图缓存保护、Responses JSON/工具校验和 Prometheus 输出。保留 T8 的取消清理、双引擎释放、严格 JSON/工具参数检查及更新回滚。实验性参数继续按需显式开启。

自动同步、构建和发布支持四段源码/引擎版本，发行包保持 0.1.40-t8.2，以兼容旧更新器；元数据和 SHA256 记录准确来源。补齐新运行文档，安装器测试隔离于本机安装，Docker 的 POSIX 回归由 Linux CI 执行。

两版均内置 Python 3.12.10、锁定依赖及 NVIDIA/AMD 运行库，不含主模型、MTP 或用户配置。VisionReady 另含固定 BF16 视觉权重、配置和许可证；Portable-NoModels 不含任何权重。附 SHA256 和逐文件清单。[下载与模型路径](https://github.com/T8mars/Strata-T8/blob/v0.1.40-t8.2/README.md)

严格回归通过 1190 项应用、397 项安装器、219 项节点和 8 项分词器测试，无失败或跳过。RTX 4060 Ti 16GB / 128GB RAM 完成文本、图片、结构化批量到实际绘图，以及 API 十项生命周期、双引擎退出和显存恢复复验。AMD、Intel 无本机硬件验收；Windows AMD 视觉暂不支持。节点 Registry 审批仍待确认。[本版验证范围](https://github.com/T8mars/Strata-T8/blob/v0.1.40-t8.2/docs/VALIDATION-UPSTREAM-01402-T8.md)
