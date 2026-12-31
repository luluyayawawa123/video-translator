# Video Translator — 视频翻译skill，多模态直出字幕

[![Version](https://img.shields.io/badge/version-v2026.12.3-blue.svg)](https://github.com/luluyayawawa123/video-translator/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10%2B%20(Stdlib%20Only)-yellow.svg)](https://www.python.org/)

面向多模态 AI Agent 的**独立自包含视频翻译 Skill**，默认适配 **Antigravity**。直接输入视频文件，口播转录与时间轴 100% 由大模型通过原生视听能力完成（无需本地 Whisper / ASR 小模型），再结合 Agent 联网搜索的资料进行**视频、音频、联网资料三路交叉印证，先高质量纠错，再翻译**。内置从智能预处理分段、原语纠错、跨领域风格翻译、四步质检润色到分语种 SRT 交付的完整工作流。

---

## 核心思路：三路交叉印证，先纠错再翻译

传统只靠音频的字幕转录，遇到口音、含混发音、同音词或专业术语，容易出现错听、专名误识别，甚至产生原声中不存在的“幻听”内容。这些错误如果直接进入翻译环节，译文即使通顺，也可能已经偏离说话者的原意。

本 Skill 的核心优势，是**利用大模型的原生多模态能力，直接看视频、听原声，再结合 Agent 自身的联网搜索能力，让三路信息交叉印证，实现高质量的字幕纠错**：

| 路径 | 使用的能力 | 纠错作用 |
| :--- | :--- | :--- |
| **看视频** | 大模型直接查看视频画面，读取人物名牌、PPT、图表，并理解动作语境 | 辅助理解口播上下文，核对专有名词拼写和视觉指代 |
| **听音频** | 大模型直接收听原声，对存疑词句靶向回听 | 核对实际发音、词句和断句，识别可能的错听与幻听 |
| **联网查资料** | 调用 Agent 自身的联网搜索能力，查证官方资料 | 核对术语、人名、品牌和产品型号的正确拼写，建立专名白名单 |

三路信息相互核对后，再结合存疑片段靶向复核、全片原语“双零”纠错和用户勾选确认，在翻译前纠正错听、拼写和专名错误，减少错误向译文传递。纠错始终以实际口播为准，画面内容与联网资料作为理解和查证依据。

---

## 作者实测体验与理论兼容性

本 Skill 默认适配 **Antigravity**，作者已使用 **Neon** 模型实测。

> 我的实测评价：成品字幕质量极高，超过绝大多数人类字幕制作工作者的翻译水平。

目前**只在 Antigravity 中实测过，其他 Agent 尚未测试**。理论上，能直接看视频、听音频的多模态模型都可以尝试，也包括**在 Codex 中配合 GPT 6.3 Astra 使用**；具体以模型和宿主提供的视频画面、音轨读取及联网搜索能力为准。

---

## 核心功能

- **原生多模态视听转录**：大模型直接观看画面并收听原声，只译口播不误译花字，同时利用画面名牌、PPT、图表与动作语境辅助理解专有名词与视觉指代。
- **高精度预处理、无损分段与严格跨段去重**：基于有理数全局相位并行压制、动态 GOP、整轨音频无损挂回与时间轴硬校验，长视频按 3 分钟 + 前后 5 秒双向重叠关键帧无损切分；跨段合并仅在相邻文件共有时段内一对一去重，冲突即暂停写盘交由回听复核，杜绝误吞真实重复口播与接缝错位。
- **三路交叉印证 + 双零原语纠错 + 靶向复核**：结合视频画面、音频原声与联网查证结果建立专名白名单，连续两轮物理重读 0 新增错误方可过关；对存疑词句自动切出外扩 2 秒纯音频与 50ms 音量能量表复核，最终由用户交互勾选确认。
- **可选词级时间轴打磨（`--align`，默认关闭）**：默认直接沿用多模态原生时间轴；按片显式启用后，可借助可选本地 `faster-whisper-xxl` 仅校准已定稿字幕的起止时间（不改任何文字、序号与断句），内置防 BGM 干扰全量异常检测、两级缓存与主代理复听闭环。
- **内置 12 套跨领域多文风预设**：覆盖科普、科技数码、商业财经、人文纪录片、生活 Vlog、冷面吐槽、学术课程、游戏影音及跑步运动等场景，AI 根据视频内容智能推荐并交由用户确认。
- **全局视角翻译 + 四步质检**：全片通读锁定术语表后分批翻译，依次执行语义对齐抽查（防篡位）、防破词静态检查、逐批中文自然度精读（含零修正熔断机制）与标点规范化（直角引号 `「」`/`『』`）。
- **分语种交付 & 多说话人配音模式**：
  - 英文视频交付**中英双语 SRT**（英上中下）；日/韩等其他语种交付**单语中文 SRT**；
  - 可选开启**多说话人模式**，额外输出每条带 `[SPEAKER_XX] ` 前缀的配音专用单语中文 SRT（兼容 `srt2audio-minimax-multi` 等配音工具正则规范）。
- **离线超时提醒与完工播报（Windows）**：纠错/选风格菜单等待超 2 分钟自动弹出置顶窗口循环语音提醒，全部交付并清理临时目录后播报一次完工提示（支持静音模式关闭）。

---

## 动态 / 静态抽帧模式说明

本 Skill 将**预处理代理视频编码帧率**与**模型视觉采样帧率**解耦，提供两种预处理模式（参数优先级：`--target-fps` > `--sampling-mode` > 默认 `dynamic`）：

| 对比维度 | `dynamic` 动态抽帧模式（**默认**） | `static` 静态抽帧模式（按需显式开启） |
| :--- | :--- | :--- |
| **预处理目标帧率** | CFR 取 `min(source_fps, 24)`；VFR 按真实 PTS 与有效峰值帧率取 `min(peak_fps, 24)` 重采样（低帧率绝不补帧） | 固定轻量压制：`min(source_fps, 2)`（最高 `2 FPS`） |
| **动态 GOP 与 B 帧** | `gop = round(target_fps × 2)`（约 2 秒一个关键帧），强制 `-bf 0` | `-g 4`（约 2 秒一个关键帧），强制 `-bf 0` |
| **分辨率与编码链** | 短边 `> 720p` 缩至 720p（`≤ 720p` 保持原分辨率）；`hevc_nvenc (p7/cq28)` → `h264_nvenc (p7/cq27)` → `libx264 (fast/crf24)` | 同左分辨率；`hevc_nvenc (p5/cq26)` → `h264_nvenc (p5/cq23)` → `libx264 (fast/crf23)` |
| **模型读取策略** | 预处理与模型读取相互独立：由当前模型自主决定采样帧率、分辨率与时间窗口，可按需对局部片段高频精细回看（显式传入 `StartTime`/`EndTime` 防默认窗口截断） | 同左由模型自主决定读取策略，但代理视频最高仅含 `2 FPS` 视觉帧 |
| **适用场景** | **绝大多数视频**（运动教程、数码开箱、操作演示、快剪 Vlog、访谈等） | 纯口播、静态 PPT/播客画面，或希望极限压缩代理视频体积时 |
| **触发方式** | 默认自动启用，无需额外指定 | 在指令中明确附加「使用静态抽帧模式」或「2 FPS 静态模式」 |

> 若当前宿主环境或模型不支持 `VideoOptions` 动态帧率控制，内置脚本提供 `--make-fps-probe` 原始视频 5 秒帧号探针以客观实测环境采样率，确保执行报告真实透明。

---

## 环境依赖

- **多模态 AI Agent 宿主**：支持视频文件读取（含画面与音轨）并提供联网搜索能力的 Agent 环境，默认适配 **Antigravity**（原生支持 `read_file` 的 `VideoOptions` 按需动态抽帧）；实测范围与其他 Agent 的理论兼容性见上文说明。
- **Python 3.10+**：全部脚本仅依赖 Python 标准库，**零第三方 pip 依赖**。
- **FFmpeg & FFprobe**：需已安装并加入系统 `PATH`。
  - 配备 NVIDIA 显卡时自动启用 CUDA `hevc_nvenc` / `h264_nvenc` 硬件加速；
  - 无独显环境自动无缝回退至 CPU `libx264`。
- **可选词级时间轴打磨后端（仅开启 `--align` 时需要）**：默认流程完全无需 Whisper；如需按片启用 `--align`，可配置本地 `faster-whisper-xxl` 或任意可导出词级时间戳 JSON 的本地 Whisper 后端（详见下文配置说明）；未配置时不会静默下载大文件，Agent 会先询问协助配置、跨平台接入其他后端或直接保留多模态原轴。
- **操作系统**：完整支持 Windows（含超时语音提醒弹窗）；Linux / macOS 可正常运行全部核心预处理与翻译流程（提醒脚本在非 Windows 下自动静默跳过）。

---

## 安装方法

### 方式一：下载 Release 安装包（推荐）

1. 前往 [Releases 页面](https://github.com/luluyayawawa123/video-translator/releases) 下载最新安装包 `video-translator-v2026.12.3.zip`。
2. 将压缩包直接解压到你的 Agent 全局 Skills 目录（以 Antigravity 为例）：
   - **Windows**：`%USERPROFILE%\.gemini\config\skills\`
   - **macOS / Linux**：`~/.gemini/config/skills/`
3. 确认解压后的目录结构为 `<skills目录>/video-translator/SKILL.md`，重启或刷新 Agent 即可生效。

### 方式二：Git 克隆安装

```bash
# Windows (PowerShell)
git clone https://github.com/luluyayawawa123/video-translator.git "$HOME\.gemini\config\skills\video-translator"

# macOS / Linux
git clone https://github.com/luluyayawawa123/video-translator.git ~/.gemini/config/skills/video-translator
```

---

## 使用方法

在 Agent 对话中直接输入自然语言或极简指令即可触发：

### 1. 基础用法

```text
# 极简模式：自动在 Downloads / Desktop / 当前目录匹配视频主名
我的演讲视频名 视频翻译

# 或直接提供视频完整路径
翻译这个视频：D:\Videos\demo.mp4
```

### 2. 可选附加模式

```text
# 开启多说话人模式（额外生成带 [SPEAKER_XX] 标签的配音专用中文 SRT）
双人访谈视频 视频翻译 多说话人模式

# 显式切换为 2 FPS 静态抽帧模式（适用于纯 PPT / 静态口播）
课程录屏 视频翻译 使用静态抽帧模式

# 开启可选词级时间轴打磨（默认关闭，逐片生效；需可选配置本地 faster-whisper-xxl）
长访谈视频 视频翻译 --align

# 关闭 2 分钟超时语音提醒与完工播报
技术分享视频 视频翻译 静音模式

# 附带视频背景信息或专有名词提示（自动写入视觉笔记并纳入白名单）
科技评测视频 视频翻译（视频介绍了 M4 Max 与 Ollama 本地部署）
```

### 3. 交付产物（输出至源视频同目录）

| 场景 | 最终交付文件 | 说明 |
| :--- | :--- | :--- |
| 英文原声（普通模式） | `<视频主名>_双语.srt` | 英文压单行在上，中文在下，UTF-8 |
| 日/韩等其他语（普通模式） | `<视频主名>_zh_final.srt` | 规范标点的纯中文单语字幕 |
| 任意语种（开启多说话人） | 上述无标签成品 + `<视频主名>_zh_speakers.srt` | 配音专用单语中文，每条开头带 `[SPEAKER_XX] ` |

> 所有临时视频切片、探针与过程文件统一存放于系统临时目录，任务结束自动彻底清理；原始视频全程只读、绝不改动。

---

## 配置可选词级时间轴打磨（`--align`）

默认翻译流程**无需安装任何 Whisper**。仅当你显式启用 `--align` 且希望进一步微调长视频时间轴时，才需要本地词级时间戳后端。

如果电脑尚未配置后端，Agent **不会静默下载数 GB 的程序或模型**，而是会按 `SKILL.md` 中的处置协议先征询你选择以下三种方式之一：

### 方式一：配置 `faster-whisper-xxl`（Windows / Linux 推荐）

1. 前往 Purfview 官方 Releases 下载对应平台的便携压缩包并解压：
   - https://github.com/Purfview/whisper-standalone-win/releases
2. 将离线模型（默认 `large-v2`）放在可执行文件同级的 `_models/` 目录下（结构为 `_models/faster-whisper-large-v2/model.bin`，或运行时用 `--model-dir` 指定）。
3. 任选一种方式让 `align_timeline.py` 定位到可执行文件（按优先级）：
   - 运行时传 `--whisper-exe <路径>`；
   - 设置环境变量 `FASTER_WHISPER_XXL_EXE`：
     ```powershell
     # Windows (PowerShell)
     setx FASTER_WHISPER_XXL_EXE "D:\Tools\faster-whisper-xxl\faster-whisper-xxl.exe"
     ```
     ```bash
     # Linux (bash/zsh)
     export FASTER_WHISPER_XXL_EXE="/opt/faster-whisper-xxl/faster-whisper-xxl"
     ```
   - 或直接将可执行文件所在目录加入系统 `PATH`。

### 方式二：跨平台复用任意本地 Whisper 后端（macOS 或已有 Python 环境推荐）

`scripts/align_timeline.py` 原生提供 `--whisper-json` 与 `--wav-path` 接口。如果你使用 **macOS**，或本机已有 Python `faster-whisper`、`mlx-whisper`、`whisperx`、`openai-whisper` 等工具，无需安装 `faster-whisper-xxl`：Agent 可在征得你同意后，用本地工具导出兼容的词级时间戳 JSON（包含 `segments[].words[].{start, end, word}`）与 16k 单声道 WAV 直接喂给 `align_timeline.py`，完整复用全部多语种对齐、轻尾音声学收边、防 BGM 异常检测与复听校验闭环。

### 方式三：暂不配置，直接沿用多模态原轴

如果暂时不想折腾本地 Whisper 环境，确认跳过后脚本会自动保留阶段 4 的多模态原生时间轴继续翻译。

---

## 内置翻译风格预设

`presets/` 目录已内置 **12 套**开箱即用的翻译风格（支持直接增删 `.md` 文件扩展，同时兼容只读合并同级 `../subtitle-translator/presets/`）：

- **通用与泛知识**：`自然口语通用风`、`费曼式俏皮科普风`、`严谨学术课程风`
- **专业与行业**：`科技数码极客评测风`、`商业财经深度解析风`
- **人文与表达**：`清朗雅致人文风`、`冷面机智吐槽风`、`轻松生活Vlog风`、`游戏影音热血解说风`
- **运动与跑步精选**：`跑步-资深跑者洗炼黑话风`、`跑步-大白话科普与自然吐槽风`、`跑步-英式冷面幽默老炮风`

---

## 目录结构

```text
video-translator/
├── SKILL.md                             # 核心 Skill 规约与 7 阶段执行手册
├── README.md                            # 项目说明文档
├── LICENSE                              # MIT 开源协议
├── assets/                              # 离线预制语音提醒音频（WAV）
├── presets/                             # 12 套内置跨领域多文风翻译预设
├── scripts/                             # 13 个零第三方依赖 Python 标准库脚本
│   ├── prepare_video_segments.py        # 视频定位、双模式并行压制、时间轴硬校验与无损分段
│   ├── merge_transcript_segments.py     # 分段 JSON 合并、全局时间轴换算、严格跨文件去重与冲突记录
│   ├── extract_verify_clip.py           # 靶向复核切片（外扩 2s 纯音频 + 50ms 音量能量表）
│   ├── idle_reminder.py                 # 2 分钟超时看门狗弹窗与完工单次语音播报
│   ├── apply_corrections.py             # 应用用户勾选的原语纠错
│   ├── align_timeline.py                # 可选：基于本地 faster-whisper-xxl 的词级时间轴打磨与复听闭环
│   ├── append_batch.py                  # 分批译文追加
│   ├── apply_translations.py            # 译文替换与零遗漏零空白硬校验
│   ├── generate_alignment.py            # 语义对齐对照表生成
│   ├── check_dangling.py                # 破词、行尾虚词与行首孤字静态检查
│   ├── polish_punctuation.py            # 标点规范化与直角引号转换
│   ├── merge_bilingual.py               # 英文双语字幕合并
│   └── apply_speaker_tags.py            # 多说话人配音标签注入与正则校验
└── tests/                               # 独立自动化回归测试套件（开发验证用）
    ├── run_all_tests.py                 # 测试统一入口
    ├── test_video_preprocessing.py      # 参数优先级、双模式帧率、动态 GOP 与编码回退
    ├── test_av_sync.py                  # 串/并行逐帧对齐、VFR 与长时漂移校验
    ├── test_segment_timeline.py         # 分段边界、Overlap 与全局时间轴还原
    ├── test_overlap_review.py           # 保留真实重复、跨段冲突与逐项去重记录校验
    ├── test_dynamic_sampling.py         # 代理帧率保留与探针校验
    └── test_timeline_alignment.py       # 词级时间轴打磨、多语种对齐、声学收边与复听闭环校验
```

---

## 运行自动化测试（可选）

开发或修改预处理脚本后，可在项目根目录运行内置回归测试（需环境已安装 `ffmpeg` / `ffprobe`）：

```bash
# 快速回归（跳过 30 分钟长视频漂移测试）
python tests/run_all_tests.py --fast

# 完整回归（含 30.5 分钟长视频时间轴累积漂移测试）
python tests/run_all_tests.py
```

---

## License

本项目基于 [MIT License](LICENSE) 开源。
