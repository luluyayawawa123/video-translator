# Video Translator — 多模态视频直接翻译 Skill

[![Version](https://img.shields.io/badge/version-v2026.12.2-blue.svg)](https://github.com/luluyayawawa123/video-translator/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10%2B%20(Stdlib%20Only)-yellow.svg)](https://www.python.org/)

面向多模态 AI Agent（如 Antigravity）的**独立自包含视频翻译 Skill**。直接输入视频文件，100% 由多模态大模型通过原生视听能力完成口播转录与时间轴输出（无需本地 Whisper / ASR 小模型），内置从智能预处理分段、双零原语纠错、跨领域风格翻译、四步质检润色到分语种交付的完整工作流。

---

## 核心功能

- **纯多模态视听转录**：大模型直接观看画面并收听原声，只译口播不误译花字，同时利用画面名牌、PPT、图表与动作语境辅助理解专有名词与视觉指代。
- **高精度预处理与无损分段**：基于有理数全局相位并行压制、动态 GOP、整轨音频无损挂回与时间轴硬校验，长视频按 3 分钟 + 前后 5 秒双向重叠关键帧无损切分，杜绝接缝错位与音画漂移。
- **双零原语纠错 + 靶向复核**：自动建立专名白名单，连续两轮物理重读 0 新增错误方可过关；对存疑词句自动切出外扩 2 秒纯音频与 50ms 音量能量表复核，最终由用户交互勾选确认。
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
| **模型首轮通看** | 使用原生 `VideoOptions` 按 **`1 FPS` + 音画同读** 通看每段切片 | 按 `1 FPS` 音画同读 |
| **局部精细回看** | 遇动作示范、花字闪现、画面指代或口型/术语歧义时，仅对数秒精准区间按需提至 **`2–24 FPS`** 与更高分辨率 | 最高仅支持回看到 **`2 FPS`** |
| **适用场景** | **绝大多数视频**（运动教程、数码开箱、操作演示、快剪 Vlog、访谈等） | 纯口播、静态 PPT/播客画面，或希望极限压缩代理视频体积时 |
| **触发方式** | 默认自动启用，无需额外指定 | 在指令中明确附加「使用静态抽帧模式」或「2 FPS 静态模式」 |

> 若当前宿主环境或模型不支持 `VideoOptions` 动态帧率控制，内置脚本提供 `--make-fps-probe` 原始视频 5 秒帧号探针以客观实测环境采样率，确保执行报告真实透明。

---

## 环境依赖

- **多模态 AI Agent 宿主**：支持视频文件读取（含画面与音轨）的 Agent 环境，推荐 **Antigravity**（原生支持 `read_file` 的 `VideoOptions` 按需动态抽帧）。
- **Python 3.10+**：全部脚本仅依赖 Python 标准库，**零第三方 pip 依赖**。
- **FFmpeg & FFprobe**：需已安装并加入系统 `PATH`。
  - 配备 NVIDIA 显卡时自动启用 CUDA `hevc_nvenc` / `h264_nvenc` 硬件加速；
  - 无独显环境自动无缝回退至 CPU `libx264`。
- **操作系统**：完整支持 Windows（含超时语音提醒弹窗）；Linux / macOS 可正常运行全部核心预处理与翻译流程（提醒脚本在非 Windows 下自动静默跳过）。

---

## 安装方法

### 方式一：下载 Release 安装包（推荐）

1. 前往 [Releases 页面](https://github.com/luluyayawawa123/video-translator/releases) 下载最新安装包 `video-translator-v2026.12.2.zip`。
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
├── scripts/                             # 12 个零第三方依赖 Python 标准库脚本
│   ├── prepare_video_segments.py        # 视频定位、双模式并行压制、时间轴硬校验与无损分段
│   ├── merge_transcript_segments.py     # 分段 JSON 合并、全局时间轴换算与边界去重
│   ├── extract_verify_clip.py           # 靶向复核切片（外扩 2s 纯音频 + 50ms 音量能量表）
│   ├── idle_reminder.py                 # 2 分钟超时看门狗弹窗与完工单次语音播报
│   ├── apply_corrections.py             # 应用用户勾选的原语纠错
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
    └── test_dynamic_sampling.py         # 代理帧率保留与探针校验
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
