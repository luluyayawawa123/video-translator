---
name: video-translator
description: 多模态视频直接翻译为 SRT 字幕工具。输入对象是视频文件（而非已有 SRT 字幕），由当前多模态大模型直接观看画面并收听原声完成原语转录、全片双零原语纠错（含用户交互勾选）、AI 推荐并询问翻译风格、全局翻译质检与分语种交付（英文交付双语 SRT，日/韩等其他语交付单语中文 SRT）；可选开启多说话人模式，额外交付适配 srt2audio-minimax-multi 配音工具的带 [SPEAKER_XX] 标签单语中文 SRT。当用户说「视频翻译」「翻译视频」「翻译这个视频」「把视频翻译成字幕」「给视频做字幕」，或输入极简指令「<无后缀视频名> 视频翻译」（如「别只练马拉松，这会让你停滞不前 视频翻译」，可附加「多说话人模式」）时必须触发本 skill。若输入对象是已有 SRT 文件请使用 subtitle-translator；若需硬编码烧录字幕请使用 subtitle-burner。
metadata:
  version: 2026.12.3
  updated-at: '2026-12-31'
---

# 多模态视频翻译 (Video Translator)

> **核心定位**：完全独立自包含的视频翻译 Skill。直接输入视频文件，100% 由当前多模态大模型通过视听能力完成口播转录与时间轴输出（不依赖本地 ASR 小模型），内置完整的预处理分段、双零原语纠错、靶向复核、多领域翻译风格预设库、全局翻译质检、双语合并与多说话人标签脚本，**零外部 Skill 依赖，解压即用**（若同级存在 `subtitle-translator/presets/` 亦可自动兼容只读合并）。

---

## 👑 最高指令与诚实铁律

1. **绝对验证者心态，质量优先拒绝求快**：严禁凭上下文记忆“脑内核对”。所有物理文件检查、双零纠错复核、预设读取、对齐抽查、自然度精读和成品抽检，必须产生真实的 `read_file` / 脚本调用记录。
2. **视频帧采样率诚实汇报铁律（重中之重）**：
   - **绝不写死固定帧率结论，绝不允许编造或臆测采样率、工具参数或调用结果！**
   - 必须严格区分以下四个独立概念，不得混为一谈：
     1. **源视频原生帧率**（`source_fps`，由 `ffprobe` 实测）；
     2. **代理视频实际编码帧率**（`actual_output_fps`，由 `prepare_video_segments.py` 压制后实测）；
     3. **模型请求的读取参数**。记录当次实际指定的采样设置，未指定的项目标明“由工具决定”。
     4. **工具实返的帧数与时间范围、模型实际查看的范围**。分别记录可核实的信息，不能由代理帧率或请求参数推算实际识别帧数。
   - **预处理与模型读取相互独立**。预处理默认使用 `dynamic` 动态模式，代理视频最高 `24 FPS`。仅在用户明确要求时使用 `static` 静态模式，代理视频最高 `2 FPS`。模型遵守用户选定的预处理模式，两种模式下均自主决定如何读取。
   - **采样核验**。若工具不支持或忽略采样参数，使用 `--make-fps-probe` 生成源片探针，核对帧号与时间戳。恒定帧率时可用 `source_fps / ΔF` 估算探针的采样率。无法确认的指标写“不确定”，不得把探针结果当作全片实际读取帧率。
3. **只译口播，不译画面花字**：严格只转录并翻译说话人的口播内容。画面中的标题花字、名牌、PPT、参数卡片、数据图表**不单独生成字幕条目**，仅作为辅助理解上下文与校对专有名词（人名、品牌、型号）拼写的依据。
4. **主代理原轴为默认时间轴。** 由多模态大模型直接视听完成转录、纠错和自然意群断句。只有用户明确要求打磨时才执行阶段 4.5，Whisper 仅校准 `start/end`。不得用 Whisper、VAD 或本地小模型替代听写或改变文字、序号、条数、断句和说话人。
5. **独立自包含与预设目录约定**：
   - **全部自包含、零外部依赖**：预处理分段、纠错替换、分批写入、译文校验、语义对齐、防破词检查、标点规范化、双语合并、多说话人标签、超时提醒与内置翻译风格预设（`presets/`）均自包含于本 Skill 安装目录 `<SKILL_DIR>`（例如 `~/.gemini/config/skills/video-translator/`）下，不依赖其他 Skill 即可独立运行。
   - **可选只读兼容**：若同级目录存在 `../subtitle-translator/presets/`，阶段 5 枚举风格时可一并只读合并（同名预设以本 Skill 内置 `presets/` 或用户自定义目录为准，按需去重），方便多 Skill 用户统一维护个人风格库。
6. **源文件安全与工作目录整洁**：
   - 严禁移动、重命名或修改原始视频。
   - 所有临时视频切片、探针视频、临时 JSON/TXT 统一存放在系统临时目录 `%TEMP%\video_translator_...\ `（Linux/macOS 为 `/tmp/video_translator_.../`），收尾强制清理并校验零残留。
   - 源视频所在目录（未提供路径时默认优先搜索系统 `Downloads` 目录）只保留原视频、中间 SRT（`_raw.srt` 原轴备份、`_raw_corrected.srt`、仅本片启用且成功时的 `_raw_aligned.srt` 时间轴打磨版、英文时的中文最终版 SRT；开启多说话人时另留 `_raw_speakers.srt`）与最终交付 SRT。
7. **多说话人模式（默认关闭，显式开启）**：
   - **默认不开通**。仅当用户提示词明确要求开启（如「多说话人」「启用多说话人模式」「区分说话人」「带说话人标签」等）时激活。
   - 标签格式兼容多说话人配音工具规范（对齐 `srt2audio-minimax-multi` 的 `srt_parser.py` 正则 `r'\[SPEAKER_(\d+)\]\s*'`）：每条字幕正文开头为 `[SPEAKER_00] `、`[SPEAKER_01] `、`[SPEAKER_02] `……（半角中括号 + 大写 `SPEAKER_` + 两位数字从 `00` 递增 + 1 个半角空格），**100% 逐条覆盖、禁止漏标**。
   - 最终必须**双交付**：
     1. **普通观看/烧录用 SRT（绝对不带任何说话人标签）**：英文交付 `<视频主名>_双语.srt`，日/韩等其他语交付 `<视频主名>_zh_final.srt`；
     2. **配音专用单语中文 SRT（强制单语，每句开头带 `[SPEAKER_XX] `）**：`<视频主名>_zh_speakers.srt`（含商业广告屏蔽句也原样保留，不做删减，与普通字幕条数 100% 一致）。
8. **超时音频提醒与完工播报（默认开启）**：
   - 默认开启；仅当用户提示词明确要求「静音模式」「关闭提醒」「不要播报」时跳过全部语音提醒。
   - **2 分钟看门狗机制（重要：必须使用 `watch` + `IsDaemon: true, WaitMsBeforeAsync: 500`，且与 `ask_question` 在同一轮并行调用）**：Windows 宿主在普通 `run_command` 退出时会通过 Job Object 清理派生子进程，因此**必须**用 `run_command(..., WaitMsBeforeAsync=500, IsDaemon=true)` 运行 `idle_reminder.py watch --stage <proofread|style> --delay 120`，并与 `ask_question` 在**同一轮并行发起**（确保菜单弹出与 2 分钟倒计时同步零时差）；**收到 `ask_question` 返回后的第一步必须立刻执行 `idle_reminder.py cancel --all`**。2 分钟内提交则全程静音无打扰；超时 2 分钟自动弹出置顶大按钮窗口并循环播报 16-bit 机械电音提醒，点窗口关闭或直接提交菜单均瞬间静音。
   - **完工单次播报**：阶段 7 全部交付并清理临时目录后，同步运行 `idle_reminder.py play-done`（`WaitMsBeforeAsync=10000`，约 7 秒播完 1 遍「叮 + 完工提示」后自动结束，不循环、不弹窗）。

---

## Python 运行环境

所有脚本仅依赖 **Python 3.10+ 标准库**与系统 `ffmpeg`/`ffprobe`（零第三方 Python 依赖）：
- 优先使用当前工作区或用户已配置的虚拟环境解释器（如 `.venv\Scripts\python.exe` 或 `.venv/bin/python`）；
- 若无虚拟环境，直接使用系统 `PATH` 中的 `python` / `python3` 即可；
- 下文命令示例中的 `$vtSkill` 指本 `SKILL.md` 所在的实际安装目录（通常为 `$HOME\.gemini\config\skills\video-translator`），`$py` 指实际选定的 Python 解释器路径。

---

## ⚠️ 强制任务进度看板 (Checklist)

> **铁律：禁止预借打钩与批量打钩**。每一个 `[x]` 必须建立在已真实执行的工具调用和物理文件产出之上。在关键阶段回复中必须附带并更新本看板。

```markdown
### 📋 视频翻译进度看板
- [ ] 阶段 1：解析指令并定位源视频 (已确认绝对路径、原生帧率、时长与编码)
- [ ] 阶段 2：精确关键帧无损分段与采样率核验 (已生成临时 manifest.json；实际视频帧采样率已实测或诚实标明不确定)
- [ ] 阶段 3：多模态逐段转录并合并完整原语 SRT (凭证：已执行 merge_transcript_segments.py、记录临时 visual_notes.md，已回听所有分段边界并核对去重记录，产出 ___ 条)
- [ ] 阶段 4：全片原语双零纠错 + 用户交互勾选确认 (凭证：已建术语白名单、完成连续两轮 0 新增错误物理精读、经 ask_question 审核并应用纠错)
- 阶段 4.5（可选）：默认标注「未启用，沿用原轴」。仅启用后记录对齐、异常复听和校验结果，降级时注明原因。
- [ ] 阶段 5：AI 推荐并询问翻译风格 (凭证：已动态列举 presets/ 并经 ask_question 确认，已 read_file 读取预设原文)
- [ ] 阶段 6：全片全局视角翻译 + 完整四步质检润色 (凭证：已全局通读建术语表、完成 6.1 对齐抽查 / 6.2 防破词基础查 / 6.3 自然度逐批精读 / 6.4 标点规范化)
- [ ] 阶段 7：分语种最终交付 + 清理临时目录 + 输出完整报告 (凭证：已验收成品首中尾，临时切片目录已确认彻底删除)
```

---

## 工作流程

### 阶段 1：极简指令解析与视频定位

**时间轴打磨默认关闭，逐片生效。** 两种输入方式都仅在本片指令包含明确的 `--align` 或「启用时间轴打磨」「精细打轴」「用 Whisper 校准字幕时间」等要求时开启。否定、讨论功能或泛泛要求高质量均不开启。将本片选择记入 `visual_notes.md`，续做时沿用。此开关由 Skill 解析，不传给预处理或对齐脚本。

支持两种输入方式：
1. **完整路径 / 拖拽视频**：直接使用该绝对路径。
2. **极简触发指令**：用户常输入 `<无后缀视频名> 视频翻译`（例如 `别只练马拉松，这会让你停滞不前     视频翻译`，或附加 `启用多说话人模式`）。
   - 自动检测用户是否明确要求开启**多说话人模式**（未明确提及则默认关闭）；
   - 自动检测用户是否明确要求使用**静态抽帧模式**（如「使用静态抽帧模式」「使用 2 FPS 预处理」「使用原来的静态压制方案」「开启低流量静态模式」）；**未明确提及则必须默认使用 `dynamic` 动态模式**——即使判断视频是 PPT、演讲或静态画面，也不得未经用户要求擅自切换为 `static` 模式；
   - **用户附带背景信息支持**：若用户在指令中额外贴入了视频原标题、作者名、内容简介、专业名词或领域背景，先将其与视频主名分离（不要把简介文字混进文件名检索），并在阶段 2 生成 `temp_dir` 后立即写入 `<temp_dir>\visual_notes.md` 顶部作为全程上下文与初始专名白名单；
   - 自动剥离触发词（「视频翻译」「翻译视频」「--align」「启用时间轴打磨」「精细打轴」「启用多说话人模式」「多说话人」「静态抽帧模式」「低流量静态模式」等）与多余空白，提取出干净的视频主名；
   - 调用内置脚本定位并探测源视频（搜索优先级：系统 `Downloads` 目录 → `Desktop` → 当前目录；支持 `.mp4/.mkv/.webm/.mov/.avi/.m4v`，自动排除含 `_hevc_`/`_h264_`/`_burned` 的已压制副本）：

```powershell
# $py 替换为当前虚拟环境或系统 python；$vtSkill 替换为本 Skill 实际安装目录
$py = "python"
$vtSkill = "$HOME\.gemini\config\skills\video-translator"
& $py "$vtSkill\scripts\prepare_video_segments.py" "<提取的视频主名或绝对路径>" --probe-only
```

- 唯一匹配：向用户简短汇报找到的源视频路径、时长、分辨率、编码、体积及**源视频原生帧率 `native_fps`**。
- 多个候选：列出候选路径请用户确认。
- 未找到：明确报错并告知已搜索目录，不猜测替换其他视频。

---

### 阶段 2：精确关键帧无损分段与采样率核验

#### 2.1 双模式全局预处理压制与无损分段原则（严格先整片压制，再分段；主代理亲看保有一手记忆）
- **严格顺序**：先对整支源视频执行多进程并行压制 → `concat` 无损拼成完整 1 份 `<temp_dir>\compressed_full.mp4` 并整轨挂回原视频音频 → 再对该完整代理视频做精确关键帧无损分段（**顺序绝不颠倒**）。
- **双采样模式与参数优先级**（优先级：**显式 `--target-fps` > `--sampling-mode` 预设 > 默认 `dynamic` 模式**）：
  1. **`dynamic` 动态采样模式（默认开启，`--sampling-mode dynamic`）**：
     - 恒定帧率（CFR）视频：`target_fps = min(source_fps, 24)`（例如 `60→24`、`30→24`、`29.97→24`、`25→24`、`24→24`、`23.976→23.976`、`15→15`、`10→10`），**绝不对低帧率视频做无意义重复补帧**；
     - 可变帧率（VFR）视频：基于实际 packet PTS 间隔检测 VFR，按实际 PTS 与有效峰值帧率取 `min(effective_peak_fps, 24)` 重采样，严禁仅依赖容器平均帧率、绝不改变原播放速度与音画同步；
     - 为模型后续局部动态高帧率回看保留充足视觉帧。
  2. **`static` 静态采样模式（默认关闭，仅用户明确要求时传 `--sampling-mode static`）**：
     - 完整保留原有 `2 FPS` 轻量化预处理方案：`target_fps = min(source_fps, 2)`，`-g 4`。
     - **严禁 Agent 自行决定从 `dynamic` 降级到 `static`**。
- **核心编码与全局时间轴精度参数**：
  - **动态 GOP 与关 B 帧**：`gop_size = max(1, round(target_fps * 2))`（目标最大关键帧间隔约 2 秒：如 `2 FPS → -g 4`、`10 FPS → -g 20`、`15 FPS → -g 30`、`24 FPS → -g 48`）；继续强制 `-bf 0` 关闭 B 帧，并由脚本用 `ffprobe` 实测校验实际关键帧分布；
  - **有理数全局相位并行压制**：使用 Python `Fraction` 精准处理 `24000/1001`、`30000/1001`、`60000/1001`、`24/1`、`30/1`、`60/1` 等有理数帧率；按全局输出帧编号划分并行边界（段长尽量对齐 `gop_size` 整数倍），每段通过 `-ss <keyframe> -copyts` + 全局 `fps` 网格 + `trim=start_pts=<start_frame>` + `setpts=PTS-STARTPTS` + `-r <num>/<den>` + `-video_track_timescale` 压制，确保与单进程连续压制逐帧对齐、零采样相位漂移、零接缝误差；
  - **分辨率**：短边 `> 720p`（含 1080p / 2K / 4K，兼顾横竖屏不拉伸）缩至 **720p**；短边 `≤ 720p` 保持原分辨率不放大；
  - **编码器回退链（按采样模式分档，NVENC 并发冲突自动串行退避重试最多 3 次）**：
    - `dynamic` 动态模式（默认）：优先 CUDA `hevc_nvenc -preset p7 -rc vbr -cq 28 -b:v 0` → 不可用或失败时回退 `h264_nvenc -preset p7 -rc vbr -cq 27 -b:v 0` → 继续不可用时回退 CPU `libx264 -preset fast -crf 24`；
    - `static` 静态模式（2 FPS，保持不变）：优先 CUDA `hevc_nvenc -preset p5 -rc vbr -cq 26 -b:v 0` → 回退 `h264_nvenc -preset p5 -rc vbr -cq 23 -b:v 0` → 回退 CPU `libx264 -preset fast -crf 23`；
  - **音频整轨挂回与起点保护**：不分段，从原视频整轨挂回；兼容 MP4（`aac`/`mp3`/`ac3`/`eac3`/`alac`）优先 `-c:a copy`，其余或封装失败时兜底整轨 `aac 96k`，保留 `+faststart` 与原始音视频相对起点偏移；
  - **强化时间轴硬校验**：校验音频时长差 `≤ 0.1s`、视频时长差 `≤ 1/actual_fps + 0.1s`、首帧视频 PTS、首个有效音频时间戳、音视频相对起点、全局 PTS 单调连续性、并行接缝误差、输出总帧数与累积漂移；任一硬指标失败即拒绝继续；
  - **探针保护**：`--make-fps-probe` 探针始终基于**原始源视频**生成，绝不受代理压制帧率干扰。
- **无损分段规则（预处理编码帧率与模型采样帧率相互独立，绝不因 24 FPS 缩短分段步长）**：
  - 压制后总时长 `≤ 210 秒` 时免切分直用完整代理视频；
  - 长视频步长仍为 **`180 秒`（3 分钟）**，尾片 `≤ 45 秒` 并入前段，前后各 **`5 秒` 双向重叠（Overlap）**，在目标起点之前最近关键帧处 `-c copy` 无损切分，并按 `t_key - clip_v_start_sec` 精准记录 `clip_offset_sec` 写入 `manifest.json`。
- **主代理亲看与全局视角保障**：由主代理亲自逐段观看并收听切片（不外包给子代理，保证后续纠错与翻译吃满一手多模态记忆红利）；阶段 3 结束后立即合并为全片完整原语 SRT，阶段 4 纠错、阶段 5 风格判定、阶段 6 翻译与质检全部基于**整片完整原语 SRT 全局通读**执行。

执行预处理与分段（默认 `dynamic` 模式；仅用户明确要求静态模式时追加 `--sampling-mode static`；需要探针核验时加 `--make-fps-probe`）：

```powershell
# 默认动态模式（最高 24 FPS）
& $py "$vtSkill\scripts\prepare_video_segments.py" "<源视频绝对路径>"

# 静态模式（仅用户明确要求低流量/2 FPS/静态模式时使用）
& $py "$vtSkill\scripts\prepare_video_segments.py" "<源视频绝对路径>" --sampling-mode static
```

记录返回的 `temp_dir`、`manifest_path`、`stats`（及中文统计摘要）、`segments` 与 `fps_probe`。

#### 2.2 模型自主读取与覆盖核验

- **自主读取**。当前模型根据自身能力、视频内容、任务需要和当次工具能力，自主决定读取方式、采样帧率、分辨率、单次读取范围和回看策略。动态与静态预处理均不指定首轮帧率、场景档位或固定窗口时长。
- **防止默认窗口截断**。按 `manifest.json` 中每个切片的实际 `clip_duration_sec` 核对范围。使用支持毫秒时间参数的 `read_file` / `VideoOptions` 时，显式传入 `StartTime`、`EndTime`。整段读取用 `StartTime=0` 和 `EndTime=ceil(clip_duration_sec * 1000)`，分次读取时按各次实际范围传入。工具接口或容量变化时，按当次能力处理。
- **核验完整性**。逐段核对画面和连续原声从开头到实际片尾的覆盖情况，包括前后重叠与尾段。遇到分页、截断或缺口，补齐未覆盖的部分。遇到切词、断音或前后不连贯，跨过断点回听完整原句。无法补齐时标明具体区间，暂停该处转录，不凭语义补词。
- **时间换算**。读切片用本地时间，回查原片用全局时间。按 `t_local = t_global - clip_offset_sec` 换算，分段 JSON 只写本地时间，合并时统一加一次偏移。
- **原片细节复核**。代理画面不足以辨认关键细节时，可从原片按需提取对应区间复核，避免反复上传整部原片。

---

### 阶段 3：多模态逐段转录 → 合并完整原语 SRT

1. **按 `seg_index` 顺序逐段观看画面、收听原声**。读取策略由当次模型自主决定。按阶段 2.2 核实实际覆盖，按原声断句，保留真实重复与改口。
   - **只转录说话人口播**（严禁把屏幕花字、PPT 标题、名牌文字单独做成字幕）；
   - **同步落盘视觉上下文笔记（`<temp_dir>\visual_notes.md`，不写入字幕，收尾自动随临时目录清理）**：
     每看完一段，把以下三类高价值视觉语境按全局时间简明追加到 `<temp_dir>\visual_notes.md`，确保长视频后半段即使早期画面在上下文里变淡，纠错与翻译依然带着真实画面语境、不蜕化成纯文字翻译：
     - **专名与屏幕拼写**：画面中出现的人名名牌、品牌、型号、PPT 术语准确拼写（用于阶段 4 白名单）；
     - **画面指代与动作语境**：说话人指代画面元素（如 "this right here / look at this chart / on this side"）、关键图表/示意图变化、动作演示或镜头切换，标注对应大致时间与画面内容（用于阶段 6 精准翻译指代词）；
     - **人物气质与表达特征**：说话人的身份、语气、语速、幽默感与情绪转折（用于阶段 5 风格推荐与阶段 6 语气把控）；
     - **【仅多说话人模式】全片说话人档案表**：首次见到新说话人时分配递增编号（`SPEAKER_00`、`SPEAKER_01`……，画外旁白也独立分配编号），记录其性别、衣着、外貌/名牌、音色特点。**每次读取下一段视频前必须先 `read_file` 对照 `visual_notes.md` 里的说话人档案**，保证同一人在全片始终使用同一 `SPEAKER_XX` 编号，绝不跨段飘号！
   - **断句与时间戳规范**：
     - 100% 由多模态视听能力按每段切片的本地时间（`00:00:00,000` 起）输出自然意群断句，单条控制在 1 句话或 1 个完整意群（英语通常 1~5 秒）；多说话人模式下，不同说话人的发言必须拆分为独立条目（不把两个人的话混进同一条）；
     - 保留说话人真实口语，不擅自替他改语法；
     - 对于落在本段后 5 秒缓冲内才收尾的跨界句，务必完整听完并标出真实结尾时间，不要生硬掐断；
     - 每段转录完成后写入 `%TEMP%\video_translator_...\transcripts\seg_XXX.json`（普通模式仅 `start/end/text`；多说话人模式每条必须附加 `"speaker": "SPEAKER_XX"`）：

```json
[
  {"start": "00:00:00,400", "end": "00:00:03,200", "text": "One of the most common mistakes I see with marathoners"},
  {"start": "00:00:03,200", "end": "00:00:06,900", "text": "is they get in the trap of racing marathon after marathon."}
]
```
> 多说话人模式示例条目：`{"start": "00:00:00,400", "end": "00:00:03,200", "speaker": "SPEAKER_00", "text": "..."}`

2. **全局绝对时间轴合并与边界核查**：
   所有分段转录 JSON 写入完毕后，执行合并脚本（自动加精确关键帧偏移 `clip_offset_sec`、仅在相邻文件实际重叠区核对同一次发声并去重、输出到源视频同目录 `<视频主名>_raw.srt`；多说话人模式追加 `--multi-speaker`，同时强校验 100% 逐条带标签，产出 `<视频主名>_raw_speakers.srt` 与 `<temp_dir>\speaker_map.json`）：

```powershell
# 普通模式
& $py "$vtSkill\scripts\merge_transcript_segments.py" "<temp_dir>\manifest.json" "<temp_dir>\transcripts"
# 多说话人模式（仅用户明确开启时使用）
& $py "$vtSkill\scripts\merge_transcript_segments.py" "<temp_dir>\manifest.json" "<temp_dir>\transcripts" --multi-speaker
```

3. **强制分段边界人工复核**：
   - 自动去重只匹配相邻文件实际共有时段内的一对一记录。文本仅忽略大小写、空白差异和句末标点，保留词界、数字和单位。正文、说话人须一致，公共发声时长至少覆盖较长条目的 70%。保留同一文件内的重复、不同时间的相同句和仅在一边出现的口播。
   - 逐项核查 `boundaries` 中交界前后各 2 条字幕、`gap_warning`、`deduplicated` 的保留句 `kept`、移除句 `removed` 和时间重合比例 `shared_fraction`、`unpaired` 非归属侧的单边条目及 `conflicts`。即使没有报警，也要逐处对照两段 JSON、跨界连续原声与合并结果，排查漏句、半截残句、重复收录和误吞真实重复。
   - 若返回 `status=review_required`（退出码 2），本轮未写入字幕。按 `conflicts` 的全局时间回听原片完整语句，核实原话、说话人和时间，修正相应 `seg_XXX.json` 再合并。不得为消除冲突硬改时间或删除真实口播。发现其他接缝问题时同样复核重跑。仅允许明确指定本次新建的 `--output` 和需要的 `--speakers-output` 后加 `--overwrite`。核实 `status=merged` 并回读实际结果，在 `visual_notes.md` 记录各边界的核查与修正结果。
   - 确认并报告检测到的原语语种（英语 / 日语 / 韩语 / 其他）及总条数。

---

### 阶段 4：全片原语双零纠错 + 用户交互勾选确认（全局视角）

> 基于**全片完整 `<视频主名>_raw.srt`** 与**多模态画面/原声复核能力**独立执行原语纠错，不依赖外部 Skill。

1. **建立专有名词白名单（先查证、不误伤）**：
   - 调用 `read_file` 读取 `<temp_dir>\visual_notes.md`，提取用户提供的背景信息以及画面名牌/PPT 中亲眼看到的真实拼写（如人名、鞋款、科技术语）；
   - 对字幕中的专业术语、人名、最新产品型号，主动调用 `search_web` 联网查证官方正确拼写，形成白名单保护库；
   - 若视频涉及高度专业垂直领域且联网检索后仍有无法确定的专名拼写，主动询问用户补充白名单。
2. **核心纠错准则**：
   - **只纠「听错 / 拼错 / 专名错误 / 断句粘连」**，**绝不纠说话者本人的真实口语、语法时态、口误、介词习惯、冠词缺失或口语缩略（gonna/wanna 等）**；
   - **分语种检查重点**：英语重点查同音/近音词、专名、断句粘连；日语重点查同音异字汉字、助词（は/が/を/に）、外来语片假名；韩语重点查同音异字、助词（은/는、이/가）、连写/分写错误；
   - **声学自检与保守原则**：每提一条修改必须核验两词发音（音节、元音、重音）确实相近，绝不仅凭“语义上觉得更合理”去改词；拿不准的宁可漏报、不可误报；
   - **局部靶向多模态复核（统一使用内置脚本，严禁手写 `-c copy` 切短片）**：对拿不准的专名、轻声尾音、含糊发音或多说话人归属争议条目，**必须**调用 `extract_verify_clip.py`（自动前后各外扩 `2.0 秒`、精准重编码输出纯音频 `.mp3` 并打印目标区间前后 1 秒的 50ms 音量 dB 能量表，彻底规避时间轴偏早误差与 `-c copy` 切尾问题）；调用 `read_file` 听纯音频并结合波形能量核实（遇轻声尾音可加 `--loudnorm`，需看画面名牌或口型时可用 `--frames-fps <抽图帧率>`，数值由当次模型决定）：

```powershell
& $py "$vtSkill\scripts\extract_verify_clip.py" "<源视频绝对路径>" "<起始时间>" "<结束时间>" "<temp_dir>\verify" --tag "id<序号>" --loudnorm
```
   - **【仅多说话人模式】跨段说话人编号复核**：在纠错的同时顺带复核 `speaker_map.json` 与边界处的说话人归属是否一致；若发现某条归错人，修正 `speaker_map.json` 并在应用纠错后用 `apply_speaker_tags.py --overwrite` 同步刷新 `<源视频目录>/<视频主名>_raw_speakers.srt`。
3. **强制双零自查循环（Double-Zero Self-Loop Protocol）**：
   - 每一轮检查都必须真实调用 `read_file` **逐行重读完整物理文件** `<视频主名>_raw.srt`，绝不允许脑内核对；
   - 只要本轮还发现哪怕 1 处新错误，就必须无条件开启下一轮真实重读；
   - 即使第 $N$ 轮发现 0 处新错误，也必须再执行第 $N+1$ 轮全篇重读确认；**只有连续两轮均发现 0 处新错误**时才可跳出循环。记录每一轮发现的新错误数量供最终报告展示。
4. **纠错报告与交互式审核**：
   - **纠错理由必须说人话（大白话）**，一眼看懂视频原意是什么、误记成了什么，严禁堆砌音标或语法术语；
   - 错误 > 5 处时，将 Markdown 纠错报告保存为 artifact；≤ 5 处直接在对话中展示表格；
   - 使用 `ask_question`（`is_multi_select: true`）让用户勾选要采纳的纠错条目（超过 10 条则每批 8~10 条分批展示），选项格式：`#序号: "原词" → "纠正词" — 简要大白话理由`；未勾选条目保持原文不变。
   - **【默认开启】2 分钟超时音频提醒**：在调用 `ask_question` **前**以 **`run_command(..., WaitMsBeforeAsync=500, IsDaemon=true)`** 启动看门狗，**收到用户返回后的第一时间立即执行 `cancel --all`**（分批询问时每批均执行此对操作；用户明确指定静音模式时跳过）：

```powershell
# 弹出纠错菜单前执行（调用 run_command 时务必设置 IsDaemon=true, WaitMsBeforeAsync=500）
& $py "$vtSkill\scripts\idle_reminder.py" watch --stage proofread --delay 120
# 收到 ask_question 返回后立刻执行（普通同步调用）
& $py "$vtSkill\scripts\idle_reminder.py" cancel --all
```
5. **应用纠错**：
   - 若有采纳条目，将采纳列表写入 `<temp_dir>\corrections.json`，调用本 Skill 内置脚本生成 `<源视频目录>/<视频主名>_raw_corrected.srt`：

```powershell
& $py "$vtSkill\scripts\apply_corrections.py" "<_raw.srt绝对路径>" "<temp_dir>\corrections.json"
```

   - 无采纳条目用本次 `_raw.srt`，有采纳用本次 `_raw_corrected.srt`。该文件是阶段 4 定稿，也是默认的下游原语 SRT。
   - **未启用打磨时直接进入阶段 5。** 跳过整个阶段 4.5，不运行 Whisper、修补或打磨复听校验，不生成或读取旧的 `_raw_aligned.srt`。多人模式用本次定稿与说话人映射同步原语标签。

---

### 阶段 4.5：可选词级时间轴打磨（仅本片明确启用时执行）

> **目的**：消除多模态模型在长视频上的时间轴漂移，同时防止背景音乐/伴奏拉歪 Whisper 时间轴。默认复用用户本地可选配置的 `faster-whisper-xxl`（支持通过 `--whisper-exe`、环境变量 `FASTER_WHISPER_XXL_EXE` 或系统 `PATH` 定位）与本地 `large-v2` 模型（CUDA + 原识别精度），也支持通过 `--whisper-json` 接入任意其他本地 Whisper 后端产出的词级时间戳；仅校准已断句、已纠错原语 SRT 的 `start / end` 并做保护轻声尾音的轻量声学收边，**原文字、序号、条数与断句 100% 保持不变**，且不覆盖源视频目录中的 `_raw.srt` 与 `_raw_corrected.srt` 备份。

0. **缺少依赖时的 AI 处置协议（关键）**：
   - `align_timeline.py` 按优先级定位可执行文件：`--whisper-exe` > 环境变量 `FASTER_WHISPER_XXL_EXE` > 系统 `PATH` 中的 `faster-whisper-xxl(.exe)`；离线模型默认定位同级 `_models/faster-whisper-<model>/model.bin`（或通过 `--model-dir` 指定），脚本自身禁止静默触发联网下载。
   - **若本机尚未安装 `faster-whisper-xxl` 或缺少离线模型**（运行步骤 1 返回 `fallback_kept_original` 且提示缺少 exe 或模型）：**严禁未经用户同意擅自下载大体积程序/模型，也严禁自行用 Whisper 替代听写**。必须立即向用户说明缺失情况，并提供以下 3 种标准处理方式由用户选择：
     1. **协助安装 `faster-whisper-xxl`（Windows / Linux 推荐）**：征得用户同意后，引导或协助从 Purfview 官方 Releases（`https://github.com/Purfview/whisper-standalone-win/releases`）获取 `faster-whisper-xxl` 与离线模型（放入同级 `_models/faster-whisper-large-v2/`，含 `model.bin`），设置环境变量 `FASTER_WHISPER_XXL_EXE`（或传入 `--whisper-exe` / `--model-dir`）后重跑步骤 1。
     2. **跨平台接入其他本地 Whisper 后端（macOS 或已有 `faster-whisper` / `mlx-whisper` / `whisperx` / `openai-whisper`）**：无需重写对齐与复听算法！征得用户同意后，先用 `ffmpeg -vn -ac 1 -ar 16000 -c:a pcm_s16le` 导出 16k 单声道 WAV 到 `<temp_dir>\timeline_align\audio_16k.wav`，再用用户环境可用的本地 Whisper 工具（或经同意在虚拟环境安装 `faster-whisper` 等）导出词级时间戳 JSON（格式为 `{"language": "<lang>", "segments": [{"start": 0.0, "end": 3.0, "words": [{"start": 0.1, "end": 0.4, "word": " Hello"}]}]}`），随后传入 `--whisper-json` 与 `--wav-path` 调用 `align_timeline.py`：
        ```powershell
        & $py "$vtSkill\scripts\align_timeline.py" "<源视频绝对路径>" "<阶段4定稿原语SRT绝对路径>" `
            --whisper-json "<词级时间戳JSON路径>" `
            --wav-path "<temp_dir>\timeline_align\audio_16k.wav" `
            --output-srt "<源视频目录>\<视频主名>_raw_aligned.srt" `
            --output-json "<temp_dir>\aligned_timeline.json" `
            --lang "<原语代码，如 en / ja / ko>"
        ```
        即可完整复用脚本内置的多语种对齐、轻尾音声学收边、防 BGM 6 项异常检测与复听校验闭环。
     3. **本次跳过打磨，沿用多模态原轴**：用户选择不配置时，如实记录降级原因并沿用阶段 4 定稿直接进入阶段 5。

1. **执行词级时间轴对齐（内置稳定性保护与两级缓存）**：
   以阶段 4 的定稿原语 SRT（有采纳纠错用 `<视频主名>_raw_corrected.srt`，无采纳用 `<视频主名>_raw.srt`）为输入，运行内置脚本（临时 16k WAV 与 Whisper JSON 缓存放在 `<temp_dir>`，阶段 7.2 自动清除）：

```powershell
& $py "$vtSkill\scripts\align_timeline.py" "<源视频绝对路径>" "<阶段4定稿原语SRT绝对路径>" `
    --output-srt "<源视频目录>\<视频主名>_raw_aligned.srt" `
    --output-json "<temp_dir>\aligned_timeline.json" `
    --temp-dir "<temp_dir>" `
    --lang "<原语代码，如 en / ja / ko>"
```

   - **稳定性保护**：脚本仅为 Whisper 子进程注入 `CT2_CUDA_ALLOCATOR=cub_caching` 与 `CT2_CUDA_CACHING_ALLOCATOR_CONFIG=2,6,27,1073741824`；启动 60 秒内临时故障自动重试一次，显存不足时将配置末项降至 `536870912` 重试，连续 120 秒无进展自动终止并保留原轴继续。
   - **缓存复用**：相同输入（原片/语种/模型/`source_hash` 一致）直接复用有效对齐结果（绝不覆盖已修正时间轴与 `reviewed_ids`）；仅改纠错稿时自动复用已校验的 16k WAV 与 Whisper 词级 JSON 秒级重映射；原片、语种或模型变更自动失效。
   - 记录本次脚本返回的 `output_srt` 实际路径。重名时可能自动顺延，后续修补、复核、交付均以本次路径为准。若因缺失 exe/模型返回 `fallback_kept_original`，先按上文「步骤 0 缺少依赖时的 AI 处置协议」询问用户；若因推理超时/硬件故障降级或用户选择跳过，记录原因并沿用阶段 4 定稿进入阶段 5。

2. **主代理全量复听异常条目（防 BGM 干扰，无 30 条截断）**：
   - 脚本以主代理原始时间轴为参照，**即使词匹配率 100% 也逐条检查**：未匹配/低匹配/跨度收缩、提前出现 ≥ 0.5 秒、延迟消失 ≥ 0.5 秒、任一端偏移 ≥ 1.0 秒、英文单词持续 ≥ 1.6 秒或日韩单字持续 ≥ 0.9 秒、句内相邻匹配词间隔 ≥ 1.5 秒、短句异常拉长或整条字幕持续 ≥ 8.0 秒，并**完整返回全部** `review_candidates` 与 `pending_review_ids`（不截断前 30 条）。
   - 若 `pending_review_ids` 非空，**主代理必须逐条亲自调用 `extract_verify_clip.py` + `read_file`（`AudioOptions`）复听每一个异常片段**，严格以真实人声的开口与结束时间修正时间轴，排除歌曲、伴奏与噪声干扰；Whisper 明显失准或证据不足时，**优先保留主代理原轴**。
   - 将全部复听结论写入 `<temp_dir>\timeline_patch.json`（每项支持三种写法：手动修正 `{"id":12,"start":45.12,"end":47.80,"reason":"人声开口45.12"}`、优先回退原轴 `{"id":15,"keep_original":true,"reason":"伴奏干扰，保留原轴"}`、确认候选轴无误 `{"id":18,"keep_aligned":true,"reason":"复听确认准确"}`；确认无误的编号也可用 `--mark-reviewed 18,22` 快捷登记），执行修补并同步更新统计报告与 `reviewed_ids`：

```powershell
& $py "$vtSkill\scripts\align_timeline.py" --patch "<temp_dir>\timeline_patch.json" `
    --output-srt "<本次返回的 output_srt 绝对路径>" `
    --output-json "<temp_dir>\aligned_timeline.json"
```

3. **进入下游前强制防遗漏校验（禁止漏听）**：
   进入阶段 5/6 前，必须运行校验命令核对 `source_hash` 一致且 `pending_review_ids` 为空（若返回退出码 2 说明有漏听或原语已变，须先自动补听/重映射后再继续）：

```powershell
& $py "$vtSkill\scripts\align_timeline.py" --verify-reviewed --verify-srt "<阶段4定稿原语SRT绝对路径>" `
    --output-json "<temp_dir>\aligned_timeline.json"
```

4. **下游基准与多说话人同步**：
   - 对齐成功并通过复听校验后，将本次 `output_srt` 设为下游原语 SRT，供阶段 6 翻译、阶段 7 双语合并和交付使用。
   - **【仅多说话人模式】**：对齐、复听修补且 `--verify-reviewed` 通过后，基于本次 `output_srt` 重新运行 `apply_speaker_tags.py --overwrite` 同步刷新 `<源视频目录>\<视频主名>_raw_speakers.srt`，确保多说话人原语版时间轴一致。

---

### 阶段 5：AI 综合判定推荐风格 + 询问用户（内置多领域预设库）

1. **动态枚举预设（内置优先，可选兼容外部共享目录）**：
   先读取本 Skill 目录下 `<SKILL_DIR>\presets\` 中的全部 `.md` 文件名；若同级存在 `..\subtitle-translator\presets\` 目录，也可一并只读合并列出（按文件名去重）。
2. **AI 综合判定默认推荐风格**：
   结合阶段 3 观看视频掌握的**题材领域、说话人身份气质、语速与幽默程度**，从现有预设中挑出 **1 个最契合的风格**作为默认推荐，准备一句简明推荐理由。
3. **强制向用户确认（必须全量列出所有预设，严禁截断或只挑个别几个）**：
   - **【默认开启】2 分钟超时音频提醒**：在调用 `ask_question` **前**以 **`run_command(..., WaitMsBeforeAsync=500, IsDaemon=true)`** 启动看门狗，**收到用户返回后的第一时间立即执行 `cancel --all`**（用户指定静音模式时跳过）：

```powershell
# 弹出风格菜单前执行（IsDaemon=true, WaitMsBeforeAsync=500）
& $py "$vtSkill\scripts\idle_reminder.py" watch --stage style --delay 120
# 收到 ask_question 返回后立刻执行
& $py "$vtSkill\scripts\idle_reminder.py" cancel --all
```

   - 使用 `ask_question` 展示选项：将 AI 判定的**推荐风格置顶**并加 `(Recommended)` 前缀（附简短推荐理由），随后将 `presets\` 目录下的**其余全部 `.md` 预设文件一个不漏地全部列入选项**（严禁缩减、严禁只选 6~8 个或用“等”字省略）；同时提示用户也可通过「其他」输入自定义风格。
4. **物理读取所选预设**：
   用户确认后，**必须真实调用 `read_file` 完整读取**所选预设 `.md` 文件的物理原文，严禁凭记忆套用。

---

### 阶段 6：全片全局视角翻译 + 内置四步质检与标点规范化

> 本阶段所有翻译规则与校验脚本均内置于本 Skill，全部中间加工文件在 `<temp_dir>` 内完成，仅将定稿中文 SRT 输出到源视频目录，保持目录整洁。

1. **一次性全局通读与全局术语锚定**：
   - 调用 `read_file` 完整通读本次下游原语 SRT（默认或降级时用阶段 4 定稿，仅打磨成功且复听校验通过时用本次 `output_srt`，≤500KB 全片通读），并**一并调用 `read_file` 读取 `<temp_dir>\visual_notes.md`**，把用户附带背景、全片画面指代、图表语境和人物气质完整带入翻译；
   - 提炼并在内部固定：**全片核心主题、统一的专业术语中译对照表、说话人语气与人称称谓**，确保第 1 条到最后 1 条口径 100% 统一；遇到指代画面元素的台词，结合 `visual_notes.md` 准确翻译（仍须遵守不加括号注释原则）。
2. **分批翻译与写入（约 30 条/批，带上一批末 5 条译文衔接）**：
   - 必须严格遵守以下翻译纪律：
     - **广告屏蔽**：精准区分纯商业推广广告（App、课程、网站、赞助口播）与常规点赞/订阅互动；互动话术正常翻译，纯商业广告段落每一句强制替换为 `广告内容不会翻译`；
     - **零遗漏、零空白、序号严格一一对应、时间轴绝对不可触碰**；
     - **口语自然与长度控制**：单行尽量 ≤ 32 个中文字符，符合所选预设风格，忠于原意不乱加料；
     - **严禁括号注释**：绝对不允许在译文中使用括号 `（）`/`()` 添加任何额外解释或背景补充；
     - **严禁破词与断意群**：不把「数词+计量单位」（如 `1.6克`）或专有名词拆分跨行；行尾不留孤立介连词（在/对/和/以及），行首不掉孤字助词（了/的/个）。
   - 每批写入 `<temp_dir>\batch.json` 并调用内置追加脚本（先将本次下游原语 SRT 复制到 `<temp_dir>\work_src.srt`，确保下游译文继承精准时间轴且不在源视频目录产生半成品）：

```powershell
Copy-Item -LiteralPath "<本次下游原语SRT绝对路径>" -Destination "<temp_dir>\work_src.srt" -Force
& $py "$vtSkill\scripts\append_batch.py" "<temp_dir>\batch.json" "<temp_dir>\translations.json"
```

   - 全部分批完成后调用内置校验替换脚本（条数不一致或有空白会直接报错拒绝生成）：

```powershell
& $py "$vtSkill\scripts\apply_translations.py" "<temp_dir>\work_src.srt" "<temp_dir>\translations.json"
```

3. **内置四步质检（每步均须真实工具调用记录，严禁脑内核对）**：
   - **6.1 语义对齐审查（防篡位）**：
     调用 `generate_alignment.py` 生成 `<temp_dir>\alignment.txt`，提取每 5 行抽查样本写入临时文件并真实调用 `read_file` 逐项核对中英语义；若发现合并错位立即定位修正并重跑 `apply_translations.py`：
     ```powershell
     & $py "$vtSkill\scripts\generate_alignment.py" "<temp_dir>\work_src.srt" "<temp_dir>\work_src_translated.srt" "<temp_dir>\alignment.txt"
     ```
   - **6.2 基础与防破词审查**：
     调用 `check_dangling.py` 生成 `<temp_dir>\dangling_report.txt` 并真实调用 `read_file` 逐行通读检查空白、术语统一、数词单位破词、行尾虚词/行首孤字与明显误译；如有修正，写 `<temp_dir>\basic_fixes.json` 调用局部替换：
     ```powershell
     & $py "$vtSkill\scripts\check_dangling.py" "<temp_dir>\work_src_translated.srt" "<temp_dir>\dangling_report.txt"
     & $py "$vtSkill\scripts\apply_translations.py" "<temp_dir>\work_src_translated.srt" "<temp_dir>\basic_fixes.json" "_basic" --partial
     ```
   - **6.3 中文表达自然度审查（每 50 条逐批物理精读）**：
     切换为挑剔的第三方资深中文编辑角色，每 50 条真实调用 `read_file` 逐行精读上一步物理 SRT 并在对话输出 **【批次 N 审阅记录】**（检查风格符合度、翻译腔、搭配不当、语气断裂、过度烂梗），执行**零修正熔断机制**（全片审完若修正数为 0 必须触发熔断重查）；汇总写入 `<temp_dir>\natural_fixes.json` 并局部替换：
     ```powershell
     & $py "$vtSkill\scripts\apply_translations.py" "<上一步SRT路径>" "<temp_dir>\natural_fixes.json" "_natural" --partial
     ```
   - **6.4 标点规范化并输出定稿中文 SRT 到源视频目录**：
     调用内置 `polish_punctuation.py`（行中保留逗号句号、行尾去除逗号句号、引号转直角引号 `「」`/`『』`），再将产物落盘为 `<源视频目录>\<视频主名>_zh_final.srt`（不覆盖已有文件）：
     ```powershell
     & $py "$vtSkill\scripts\polish_punctuation.py" "<上一步SRT路径>" "_final"
     Copy-Item -LiteralPath "<上一步SRT去后缀>_final.srt" -Destination "<源视频目录>\<视频主名>_zh_final.srt"
     ```
   - **原语突发漏错闭环**：若在翻译或质检中又发现某条原语有漏网听写错误，遵循“以原语为准”原则，先征得用户确认（或记录修正）同步更新定稿原语 SRT 与对应译文，确保双语两侧完全一致。

---

### 阶段 7：分语种交付 + 强制清理临时目录 + 完整执行报告

#### 7.1 按原语语种分流交付与成品验收
- **若原语为英文（交付普通双语 SRT）**：
  - 调用本 Skill 内置 `merge_bilingual.py`（英文规范化压单行在上、清理重复英文的中文在下、编号与时间轴强校验、UTF-8、不覆盖已有文件；英文原语与阶段 6 使用同一份下游原语 SRT）：

```powershell
& $py "$vtSkill\scripts\merge_bilingual.py" "<本次下游英文原语SRT绝对路径>" "<源视频目录>\<视频主名>_zh_final.srt" "<源视频目录>\<视频主名>_双语.srt"
```

  - 注意：若目标文件名已存在，改传省略第三参数或使用顺延后缀 `_双语_2.srt`，绝不覆盖用户已有文件。
  - **成品验收**：真实调用 `read_file` 抽读生成双语 SRT 的**首、中、尾**，核实英文在上、中文在下、语义对应、无重复英文，并检查脚本返回 JSON 中的异常计数（`changed_timestamps` / `original_only_ids`）。
- **若原语为日文、韩文或其他非英文语言（交付普通单语中文 SRT）**：
  - 直接以阶段 6.4 产出的最终无标签中文 SRT（`<源视频目录>\<视频主名>_zh_final.srt`）作为普通观看/烧录交付文件（不合并为双语）；
  - **成品验收**：真实调用 `read_file` 抽读最终中文 SRT 的**首、中、尾**，确认条数完整、时间轴正常、标点规范、不含任何说话人标签。
- **【仅当用户明确开启多说话人模式】额外生成并交付配音专用带标签单语中文 SRT**：
  - 严禁基于双语 SRT 生成，必须基于阶段 6.4 定稿的无标签单语中文 SRT（`<源视频目录>\<视频主名>_zh_final.srt`，商业广告屏蔽句原样保留不删减）调用脚本注入 `[SPEAKER_XX] `，输出 `<源视频目录>\<视频主名>_zh_speakers.srt`：

```powershell
& $py "$vtSkill\scripts\apply_speaker_tags.py" "<最终无标签中文SRT>" "<temp_dir>\speaker_map.json" "<源视频目录>\<视频主名>_zh_speakers.srt"
```

  - 脚本自动校验：输入非双语、条数序号 100% 一一对应、零漏标、且 100% 通过 `srt2audio-minimax-multi` 同款正则 `r'\[SPEAKER_(\d+)\]\s*'` 回读解析。
  - **成品验收**：真实调用 `read_file` 抽读 `<视频主名>_zh_speakers.srt` 的**首、中、尾**，确认格式为 `[SPEAKER_00] 中文译文`、纯单语无英文混入、说话人切换合理。

#### 7.2 强制清理临时目录（严禁残留）
任务交付前，必须执行清理脚本彻底删除本次创建的所有临时视频切片、探针视频与过程文件，并校验返回 `"exists_after": false`：

```powershell
& $py "$vtSkill\scripts\prepare_video_segments.py" --cleanup "<temp_dir绝对路径>"
```

同时确认 `<源视频目录>` 内**没有任何临时切片 `.mp4`、临时 `.json` 或 `.txt`**，只保留原始视频、中间 SRT（`_raw.srt`、有纠错时的 `_raw_corrected.srt`、打磨成功时的 `_raw_aligned.srt`、英文时的 `_zh_final.srt`；多说话人模式另含 `_raw_speakers.srt`）和最终交付 SRT。

#### 7.2.5 完工单次语音播报（默认开启）
确认所有成品交付与临时目录清理完成后，触发单次「叮 + 完工」语音播报（只播 1 遍不循环；用户指定静音模式时跳过）：

```powershell
& $py "$vtSkill\scripts\idle_reminder.py" play-done
```

#### 7.3 强制最终执行报告模板
最终回复必须清晰呈现以下全部信息（不可遗漏，尤其不可省略采样率说明）：

```markdown
### 📊 视频翻译执行报告

#### 1. 视频采样率与多模态读取说明（质量评估依据）
- **源视频**：[文件名](file:///...)（分辨率、编码、总时长、源视频原生帧率 `XX fps`、`CFR/VFR`、原始体积 `X MB / X MiB`）
- **执行模型**：<人类可读模型名>
- **预处理模式与代理编码**：<`dynamic` 动态模式 / `static` 静态模式>｜编码器 `<hevc_nvenc/h264_nvenc/libx264>`｜代理实际帧率 `<actual_output_fps> FPS`（目标 `<target_fps> FPS`，GOP `<gop_size>`，短边最高 720p）｜压制体积 `X MB → Y MB`（节省 `Z MB`，`P%`）｜分段合计 `S MB`｜预处理耗时 `T 秒`
- **模型采样读取情况**：<首轮实际请求或由工具决定、实返帧数与时间范围、实际查看范围、复看次数与区间、采样参数及探针或回退结果，无法确认的指标写“不确定”>
- **音频读取状态**：<实际听取的原声范围、断点及补听结果、是否仍有缺失区间>
- **无损分段策略**：<免切分 / 按 180s（3 分钟）+ 5s 双向重叠无损切分，共 N 段>
- **多说话人模式**：<未开启 / 已开启（共识别 K 位说话人）>

#### 2. 原语转录、双零纠错与时间轴打磨统计
- **识别语种**：<英语 / 日语 / 韩语 / ...>（总计 N 条字幕）
- **接缝与去重核查**：<核对数 / 总数、去重数、单边条目、冲突区间与回听修正结果>
- **双零纠错**：共执行 X 轮检查，发现 Y 处错误（第 1 轮 a 处，第 2 轮 b 处，……，连续两轮 0 新增），用户采纳 Z 处
- **词级时间轴打磨**：默认仅写「未启用，沿用主代理原轴」。启用后按实际结果填写以下统计：
  <成功 / 降级保留原轴>｜引擎 `faster-whisper-xxl (large-v2 / CUDA / CT2 cub_caching)`｜缓存复用 `<cache_level>`｜词匹配率 `XX%`（条匹配 `M/N`）｜偏移 `≥0.5s` 共 `A` 条、`≥1.0s` 共 `B` 条（中位 `Xs` / 最大 `Ys`）｜声学收边 `C` 条｜防 BGM 待复听总数 `D` 条、已复听 `R` 条（手动微调 `E` 条、回退原轴 `F` 条、确认候选 `G` 条、遗漏 `0` 条）

#### 3. 翻译与质检汇总
- **翻译风格**：<选用的预设名或自定义说明>
- **质检修正**：6.1 语义对齐修正 _ 处｜6.2 基础/防破词修正 _ 处｜6.3 自然度润色 _ 处｜6.4 标点规范化 _ 行

#### 4. 交付与留档文件（源视频所在目录）
- **普通最终交付（无标签）**：[<视频主名>_双语.srt / <视频主名>_zh_final.srt](file:///...)（首中尾抽检通过）
- **【仅多说话人模式】配音专用交付（带标签单语中文）**：[<视频主名>_zh_speakers.srt](file:///...)（已通过 srt2audio 正则校验与首中尾抽检）
- **【仅多说话人模式】说话人对照表**（供 `srt2audio-minimax-multi` 映射音色参考）：
  - `SPEAKER_00`：<角色/性别/特征描述>（共 X 条）
  - `SPEAKER_01`：<角色/性别/特征描述>（共 Y 条）
- **保留的中间文件**：
  - 原始转录 SRT（原轴备份）：[...]（多说话人模式另附带标签原语 `_raw_speakers.srt`）
  - 纠错后原语 SRT：[...]（如有）
  - 仅打磨成功时附上本次 `output_srt` 的实际链接。
  - 最终中文 SRT：[...]（英文双语任务时列出）
- **临时文件清理**：已彻底清除 `<temp_dir>`，源视频目录无临时文件残留。
```

---

## 目录结构与维护指南

```text
video-translator/
├── SKILL.md                             # 本说明文档（流程规则、纠错标准、翻译与质检纪律）
├── assets/                              # 离线预制 8-bit/16-bit 机械电音提醒音频（零联网瞬响）
│   ├── remind_proofread.wav             # 阶段 4 纠错菜单超时 2 分钟循环提醒
│   ├── remind_style.wav                 # 阶段 5 风格菜单超时 2 分钟循环提醒
│   └── notify_done.wav                  # 阶段 7 全部完工单次「叮 + 语音」播报
├── presets/                             # 内置跨行业多文风翻译风格预设库（可自由增删 .md 文件）
├── scripts/                             # 全部自包含脚本（仅依赖 Python 标准库 + ffmpeg/ffprobe；可选本地 faster-whisper-xxl）
│   ├── prepare_video_segments.py        # 视频定位、双模式(dynamic≤24FPS/static≤2FPS)有理数全局相位并行压制+动态GOP+音频整轨挂回+强化时间轴硬校验、3分钟无损分段、FPS探针与清理
│   ├── merge_transcript_segments.py     # 分段JSON换算全局绝对时间轴、跨文件去重与冲突记录、多说话人映射
│   ├── extract_verify_clip.py           # 靶向纠错复核切片（前后各扩2s + 纯音频MP3 + 50ms音量dB波形 + 可选抽图）
│   ├── idle_reminder.py                 # 2分钟超时看门狗置顶弹窗循环提醒 + 完工单次播报（纯标准库 winsound+tkinter）
│   ├── apply_corrections.py             # 应用用户勾选的原语纠错项
│   ├── align_timeline.py                # 可选：基于本地 faster-whisper-xxl 的原语 SRT 词级时间轴打磨、轻量声学收边与复听 patch 闭环
│   ├── append_batch.py                  # 分批翻译结果安全追加
│   ├── apply_translations.py            # 译文全量/局部替换与零遗漏零空白硬校验
│   ├── generate_alignment.py            # 生成中英逐条语义对照文件（6.1 防篡位抽查）
│   ├── check_dangling.py                # 数值单位破词、行尾虚词、行首孤字静态排查（6.2）
│   ├── polish_punctuation.py            # 行中保留/行尾去逗号句号、引号转直角引号「」『』（6.4）
│   ├── merge_bilingual.py               # 英文双语合并（英上压单行、中下去重英文、UTF-8、不覆盖）
│   └── apply_speaker_tags.py            # 多说话人单语标签注入与 srt2audio 正则强校验
└── tests/                               # 独立自动化回归测试套件（仅开发维护或主动验证时运行，日常翻译不触发）
    ├── run_all_tests.py                 # 回归测试统一入口（支持 --fast）
    ├── test_video_preprocessing.py      # 参数优先级、双模式目标帧率、动态 GOP、编码器/回退与清理校验
    ├── test_av_sync.py                  # 串行/并行逐帧对齐、多帧率含 VFR、30min 长时漂移与音频起点对齐校验
    ├── test_segment_timeline.py         # 179~361s 分段边界、Overlap、clip_offset_sec 与字幕时间轴还原校验
    ├── test_overlap_review.py           # 保留真实重复、跨段冲突与逐项去重记录校验
    ├── test_dynamic_sampling.py         # 代理帧率保留、探针生成与无降帧校验
    └── test_timeline_alignment.py       # 词级时间轴打磨、英/日/韩对齐、轻尾音声学收边与降级兜底校验
```

> **零外部依赖声明**：本 Skill 完全独立自包含；如用户同时安装了 `subtitle-translator`，阶段 5 会自动兼容只读合并同级 `../subtitle-translator/presets/` 中的个人预设。
