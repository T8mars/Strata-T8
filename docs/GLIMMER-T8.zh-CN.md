# Muse-Glimmer 1.5 30B · 本地接入

适用版本：Strata-T8 0.2.44-t8.1。原始文件与 GGUF 是两种不同的运行方式。按现有资源任选一种，不要重复下载。W4A8 文本单文件已在 CPU 上实际生成；不代表其他格式或显卡已验收。

## 用作者的 Comfy 单文件聊天

1. 从[指定仓库](https://huggingface.co/rzgar/Muse-Glimmer-1.5-30B-Uncensored-Comfy/tree/be91a0136cc523c6ac9b2030f5f5322af78fc977)选择一个原名单文件。建议先验证文本版 `muse_glimmer_1.5_30b_uncensored_comfy_w4a8.safetensors`（约 18.27 GiB 磁盘空间，不代表显存用量）。不另配草稿或 GGUF 投影文件。
2. 放在本机独立 ComfyUI 的 `models/text_encoders`，也可在它的额外模型目录中登记已有文件。不要让同名文件重复出现。启动这个 ComfyUI，确认能看见该文件，且已具备 CLIPLoader、TextGenerateV2、PreviewAny 和匹配的量化算子。不要在同一队列中用节点回调自己，会互相等待。
3. T8「模型设置」→「选择 Muse-Glimmer / DeepSeek 1214 文件」。选择上述文件，检查目录。填写 ComfyUI 端口（默认 8188），与 T8 聊天端口分开。使用本机访问，关闭局域网。先不勾选 DFlash 2，保存后进入聊天。
4. 用简短中文问题测试，再发追问。如果有需要，重新保存并开启内置 DFlash 2 做对照。外部 ComfyUI 无法回传验证批数，聊天页会标明未确认。相同问题下的质量、速度和显存需分别测试。

只接受本机回环连接，使用固定文本工作流，不执行下载的工作流。模型文件在导入时校验；ComfyUI 只提供注册名，不提供可核验的绝对路径，请确认注册名指向所选文件。输入按 UTF-8 字节保守估算，历史作为文本传入，不自动删轮次。生成参数使用固定模板（非采样、关闭思考）。等待期间只发保活，结果整段返回，不虚构 token 速度。关闭聊天不会卸载共享实例的模型；取消只尝试删除本任务的排队项，已开始的任务须在对应 ComfyUI 中处理。ComfyUI 可能保留历史。

即使选择带 `_vision` 的文件，该桥接也只接受文本请求，不能由文件名推定视觉已可用。不支持工具调用。客户端复制设置页的 API 模型 ID 和 Base URL，通过 `/v1/chat/completions` 调用。

## 可选：Windows 独立 CPU 加速（仅 W4A8 文本）

不想占显存、手上已有原版 W4A8 单文件时，可在单独进程运行。它借用本机 ComfyUI 的 Python 和模型实现，**不启动 ComfyUI 队列，不修改安装目录，不加载自定义节点**。这是独立入口，不是共享队列里的勾选项，也不适用于 GGUF、视觉版、DeepSeek 或 Qwen。

- 网页输入框上方可选 **DFlash · 自动 / 关闭 / 始终尝试**。只影响下次请求，不必重启。独立入口默认自动；常规整合包未改变默认策略。
- **自动**先用主模型生成。对短答、重复输入的片段或低置信输出先保持普通推理。高置信时才试草稿。主模型逐批验证；通常每批最多 8 行，长且高度可预测的输出才尝试 16 行。若已提交的 token 太少或实测耗时无优势，就从同一位置切回主模型，不从头生成。试跑本身有开销，不保证每次比关闭更快。
- **关闭**只用主模型，但仍使用 W4A8 内核。**始终尝试**跳过速度判断，用于对照。草稿不兼容时仍会回退。界面只在观察到实际草稿执行且主模型提交结果后才显示「已执行 DFlash」。M8/M16 是验证宽度，不是速度倍率。
- **多轮加速 · 内存 5 分钟**：另行勾选，默认关闭。适用于同一会话里反复引用一份材料。只重用开头完全相同的输入 token，后面有改动就从第一个差异重新计算，不拿旧回复当新答案。第二次问同一材料也未必命中：第一轮变成历史时包装格式会改变。只减少读取输入的时间，不增加正文逐字输出速度。
- 独立进程只暂存一份输入的 token 和计算状态，空闲 5 分钟失效，不把这份缓存写到磁盘。关闭勾选、换对话或离页会请求释放；另一会话、超时、中止、滑动窗口接近覆盖时不沿用私有前缀。网页保存的聊天记录独立于这份缓存。公共模板仍可复用。若不需要任何前缀复用，启动时加 `--no-prefix-cache`。
- 本机 API 可选：同一会话发送相同的 `glimmer_cache_id`（客户端以安全随机源新建 16 字节，转成 32 个小写十六进制字符，不同会话不要共用）。只在 `/health` 返回 `glimmer_turn_cache: true` 时可用。向 `POST /v1/glimmer/forget` 发送仅含该字段的 JSON 可提前释放。不要把这个字段当作 API 密钥。响应的 `reused_tokens` 包括复用的公共模板，不代表额外生成的数量。
- API：`POST /v1/chat/completions` 可加 `"glimmer_draft":"auto"`、`"off"` 或 `"on"`。输出是文本、贪心解码，支持真实 SSE。末帧及非流式结果的 `glimmer_acceleration`、`GET /v1/status` 会显示策略、实际路径、原因和验证批次。仅收到「请求」不等于已加速。
- 上下文 4096 tokens，按渲染后实际 token 数计，包含输入和输出；历史作为文本传入。超限不会静默丢弃历史。只复用逐 token 一致的公共模板前缀，不把旧回答当作本次输出。窗口覆盖、错误、中止后放弃复用。可用 `--no-prefix-cache` 关闭。不同浮点归约或批大小可能使生成措辞不同；不要把批验证等同于逐字一致保证。

### 自行构建和启动

仅在受信任的本地源码与 Python 环境内执行。使用 Windows x64、支持 AVX2 + AVX-VNNI 的 CPU、启动时至少 32 GiB 可用系统内存。实测环境：i7‑14700KF，128 GiB RAM，Python 3.12、ComfyUI 0.50.0（9d14e332）、torch 2.10.0、comfy-kitchen 0.2.45。依赖内部接口，不自动下载依赖，不加载模型目录里的 DLL。需额外安装 x64 MSVC、OpenMP 运行库和支持 AVX-VNNI 内建函数的 Rust 编译器。

在 x64 VS 开发者 PowerShell 中进入本项目根目录，按实际位置替换下列路径。构建目录应为空。请只对自己构建的本机库计算、传入哈希。

```powershell
$py = 'D:\MyComfy\python\python.exe'
$comfy = 'D:\MyComfy\ComfyUI'
$weights = 'D:\Models\muse_glimmer_1.5_30b_uncensored_comfy_w4a8.safetensors'
$out = Join-Path $env:LOCALAPPDATA 'Strata-GlimmerCPU\build'
.\tools\glimmer_native\build.cmd $out
if ($LASTEXITCODE) { throw '构建失败，请检查工具链和空目录。' }
$dll = Join-Path $out 'glimmer_vnni.dll'
$sha = (Get-FileHash -LiteralPath $dll -Algorithm SHA256).Hash.ToLowerInvariant()
& $py -s -B tools/glimmer_native/check.py --model $weights --library $dll --library-sha256 $sha
if ($LASTEXITCODE) { throw '内核校验未通过。' }
& $py -s -B tools/portable_glimmer_cpu.py --model $weights --comfy-root $comfy --work "$out\work" --library $dll --library-sha256 $sha --performance-cores --threads 8 --draft auto --port 18296 --open
```

等待窗口显示 READY，再打开 `http://127.0.0.1:18296/`。启动时会校验完整权重，可能需要一些时间。服务仅限本机、一次一条请求；如果配置了 `STRATA_API_KEY`，仍需鉴权。Ctrl+C 退出。可省略 `--performance-cores` 交给系统调度，或减少 `--threads`。不要在重复启动的窗口中再次加载同一模型。

## 用独立 GGUF 引擎

使用[同作者 GGUF](https://huggingface.co/rzgar/Muse-Glimmer-1.5-30B-NVFP4-Unsloth-Uncensored/tree/9f6f77a440a31f28f60dfbe0a404d82fc4c3af4d)六个主文件之一。直接选择主 GGUF，切勿选择 mmproj 或草稿。通过「新版模型专用引擎」安装或离线导入匹配的签名组件 strata-glimmer。先纯文本、4096、单请求。分词器由引擎从 GGUF 导出。视觉和草稿按需单独开启：

- 图片：主文件同目录的 `mmproj-Muse-Glimmer-1.5-30B-Q8_0.gguf`，选择 CPU 视觉。实际视频能力按服务握手显示，只允许抽帧，不是 Qwen4 原生时序。
- 草稿：主文件同目录的 `dflash-Muse-Glimmer-1.5-30B-Q4_K_M.gguf`。不混用其他草稿。
- 确认文件完整：仓库、修订、文件名、字节数和 SHA-256 见 [固定清单](../data/portable-glimmer.json)。主文件和开启的附件必须校验通过；近似大小或同名不同哈希不兼容。

## 兼容与验证

主控制器以 Strata 0.2.44 为准，Glimmer Windows 引擎以签名清单中的 0.1.94 为准。旧 Hy4.0 和已有配置保留 0.2.31 控制路径。DeepSeek 与 Qwen4 SQV1 沿用各自的引擎，不复用 Glimmer 草稿。更新不替换用户权重。

离线回归用合成文件和本机模拟服务：`python -m unittest tools.test_portable_glimmer`，`node --test tools/test_web_video.cjs`。发布前需要在真实 ComfyUI、实际 GGUF、各目标 GPU 上分别做文本、回退及可选附件验证。
