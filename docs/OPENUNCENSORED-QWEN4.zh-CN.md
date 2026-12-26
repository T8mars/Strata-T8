# OpenUncensored Qwen4-35B-A3B 本机接入

从 **0.2.30-t8.2** 开始，两种 Windows 发行包均附带可选的 SQV1 时序组件。整合包不附带主权重或这个模型的视觉权重。

**30 系看不到「原生视频」？** `0.2.30-t8.2` 不含 sm_86 的 SQV1 引擎。请更新完整组件，确认选的是下列两种主权重之一，且对应的 mmproj 在同一目录。点「检查目录」→「原生视频」→「保存并进入」（运行中选「保存并切换模型」）。VisionReady 自带的 Qwen3.8 投影器不能代替 Qwen4 的 mmproj。其他量化或发版不一定支持 SQV1。30 系已核对机器码和模拟启动配置，未做真机推理。

## 模型和路径

从 [作者的同一固定版 GGUF](https://huggingface.co/OpenUncensored/Qwen4-35B-A3B-Uncensored-GGUF/tree/81a0b3d826fcfb27cdc3a04ee91df94218a451d7) 取以下文件，放入同一个独立目录。在 Strata 模型设置选择该目录，不要把模型复制到整合包内。

| 文件 | 用途 | 大小 |
| --- | --- | ---: |
| `Qwen4-35B-A3B-Uncensored-Q4_K_M.gguf` | 单体 Q4_K_M 主权重，文本所需 | 36.01 GB |
| `mmproj-Qwen4-35B-A3B-Uncensored-BF16.gguf` | 可选视觉编码器，图片和两种视频模式共用 | 0.90 GB |

只做文本时不需要第二个文件。在模型卡片下方选择「图片和视频」或「原生视频」并保存，程序会启用 CPU 视觉，不混用其他 Qwen 的视觉权重。此入口没有 MTP／Loop；不要额外下载辅助主模型。首次准备生成可复用的转换缓存，原 GGUF 仍需保留；要把缓存放到其他盘，在启动前设置绝对目录 `STRATA_T8_MODEL_CACHE`。预留额外磁盘空间，不要把未校验的 `.part` 改名导入。

API ID：`qwen4-35b-a3b-openuncensored-q4_k_m`。客户端以模型设置可复制的 ID 或当前服务 `GET /v1/models` 为准。

## 另一套兼容档：AtomicChat AD-Q4_K_M

[AtomicChat 固定版](https://huggingface.co/AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF/tree/cad1f6be6a0dfaf5fa1fbdd47b2f7a18dd547681) 是不同发布者的构建，不是上面的 OpenUncensored 权重。目录含单体 `Qwen4-35B-A3B-Uncensored-AD-Q4_K_M.gguf`（38.58 GB）；如需视觉，同目录使用该发布的 `mmproj-Qwen4-35B-A3B-BF16.gguf`（0.903 GB），不要混用。能证明同版的是 SHA-256，而不是文件夹名字。

API ID：`qwen4-35b-a3b-atomicchat-ad-q4_k_m`。加载已有文件不需要重新下载，无匹配 projector 时只提供文本。下面的 CUDA 13 / sm_86、sm_89、sm_120 原生设定同样属于实验候选，不会在普通启动时自动打开。

## 视频：多图与真正的时序编码是两条路

- **抽帧多图**使用普通 Qwen4 图片读取器，每帧单独编码；不需要专用时序组件。
- **原生时序（实验）**默认关闭。0.2.31-t8.6 的组件适用于 Windows NVIDIA CUDA 13、`sm_86`（RTX 30）、`sm_89` 或 `sm_120`（含 RTX 5090），视觉编码在 CPU。模型设置启用后，会校验两份组件及 GPU 条件。启动后的引擎和编码器都要完成 SQV1 握手；`GET /v1/status` 的 `native_verified` 代表握手，不代表模型盲测已通过。失败时报错，不切成多图。
- **源帧率**按实际帧时间戳分段，适用于变帧率。分析的秒数不等于帧数上限；每次请求仍有上下文、像素和时长预算。超过整片分段预算时缩短范围，不能把处理前几秒当作处理全片。
- **语音**不是模型的原生音频能力。可选 [Confucius4-R2T2 2B 配置](VIDEO-SPEECH.zh-CN.md) 或导入已有时标字幕。转录默认关闭。启用后对白和画面按源视频时间结合，转录内容不能替代画面证据。
- [ComfyUI 节点](https://github.com/T8mars/Comfyui-Strata-T8) 连接正在运行的 Strata API，不从 ComfyUI 直接加载这些权重。长视频用 `StrataVideoAnalyzeFull`；`sampling_strategy=source` 单独选择原始帧率。

## 从源码构建

在 VS 2022 x64 工具环境中用 CMake + Ninja 构建。语言引擎源为 `vendor/strata/engine`，开启 CUDA、Native Experts、Own CPU Quant、Q6K Experts，关闭其它可选模型目标和测试，指定 `STRATA_GEOMETRY=q4_lite`和`CMAKE_CUDA_ARCHITECTURES=89-real;120-real`，目标 `strata`。视觉源为 `tools/vision`，`LLAMA_DIR` 指向 llama.cpp **`59b716523f1ba73be12a9f0f51eb4c072b7fa523`**，`STRATA_VISION_CUDA=OFF`、`STRATA_PORTABLE=ON`，目标 `strata-vision`。

只有经过 QA 并写入 `data/portable-qwen4-temporal.json` 的二进制放在 `runtime/qwen4-temporal-v2`；本机重编译文件不一定具有相同 SHA。不要替换已签名的上游 stock 组件。Native 路由复用它的已验证依赖和独立的本地二进制。从源码打包时，仅在明确使用 `--include-qwen4-temporal` 后打入两份固定 SHA 的程序，不包含任何 Qwen4 权重。

## 本机验收与限制

Windows、RTX 4060 Ti（16 GB 显存）、128 GB 内存：两套模型均完成实际文字、图片和原生视频推理。网页及 ComfyUI 都用源帧率分析了同一段 12 秒测试视频（24 FPS、288 帧、18 段），保留片尾变化，并将两段语音转录对白与画面对照。转录时间是句段级，不是逐词或口型对齐。

在 OpenUncensored 的 8 个简单运动样片中，原生编码直接提问答对 7 个；加入实际帧几何数据作为辅助后答对 8 个，抽帧多图也答对 8 个。辅助数据只反映可测的画面变化，不是物体身份或运动判定。小样本不能说明原生更准；复杂场景或方向不确定时，仍建议对照抽帧结果。

感谢 Strata、OpenUncensored、AtomicChat、Qwen、llama.cpp 和 Confucius4-R2T2 项目。

### 维护者：重建 CUDA 组件

在 VS 2022 x64 开发者命令行配置 CUDA 13、CMake 和 Ninja 后运行 `python tools/build_cuda_addons.py`。
输出在 `.portable-build/cuda-addons/`。仅复查已有产物可加 `--inspect-only`。
脚本用 cuobjdump 分别检查 SQV1 的 sm_86、sm_89、sm_120 和 DeepSeek 的 sm_89、sm_120 原生机器码，不会安装程序或改写校验值。通过实机验证后再更新 SQV1 清单及 DeepSeek 加速引擎的 SHA-256。
