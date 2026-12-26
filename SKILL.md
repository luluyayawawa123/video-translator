---
name: video-translator
description: 多模态视频直接翻译为 SRT 字幕工具。输入对象是视频文件（而非已有 SRT 字幕），由当前多模态大模型直接观看画面并收听原声完成原语转录、全片双零原语纠错（含用户交互勾选）、AI 推荐并询问翻译风格、全局翻译质检与分语种交付（英文交付双语 SRT，日/韩等其他语交付单语中文 SRT）；可选开启多说话人模式，额外交付适配 srt2audio-minimax-multi 配音工具的带 [SPEAKER_XX] 标签单语中文 SRT。当用户说「视频翻译」「翻译视频」「翻译这个视频」「把视频翻译成字幕」「给视频做字幕」，或输入极简指令「<无后缀视频名> 视频翻译」（如「别只练马拉松，这会让你停滞不前 视频翻译」，可附加「多说话人模式」）时必须触发本 skill。若输入对象是已有 SRT 文件请使用 subtitle-translator；若需硬编码烧录字幕请使用 subtitle-burner。
metadata:
  version: 2026.12.2
  updated-at: '2026-12-25'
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
     3. **模型请求的采样帧率**（调用 `read_file` 的 `VideoOptions.FPS` 参数）；
     4. **工具实际返回的画面数量与模型最终识别的画面数量**（若环境不支持或忽略 `VideoOptions`，则回退并如实记录）。
   - **默认启用 `dynamic` 动态采样模式**：预处理默认将视频压制为最高 `24 FPS` 的代理视频，随后由本 Agent 使用 Antigravity 原生 `read_file` 的 `VideoOptions` 先按 `1 FPS` 通看全片，仅在需要看清动作/花字/图表/指代时按需局部提高 `FPS` 与 `MediaResolution`；**除非用户明确要求，禁止擅自切换为 `static`（2 FPS）静态模式**。
   - **兼容性回退与诚实记录**：若当前宿主环境或模型不支持 `VideoOptions` 或实际忽略了 `FPS` 参数，启用 `--make-fps-probe` 生成 5 秒原始探针片并用 `read_file` 亲眼读取相邻可见帧号差 $\Delta F$，计算客观实测采样率 `source_fps / ΔF`；若未执行探针实测或无法确认，**必须诚实标注为 `不确定`**。
3. **只译口播，不译画面花字**：严格只转录并翻译说话人的口播内容。画面中的标题花字、名牌、PPT、参数卡片、数据图表**不单独生成字幕条目**，仅作为辅助理解上下文与校对专有名词（人名、品牌、型号）拼写的依据。
4. **纯多模态时间轴**：字幕起止时间轴 100% 由多模态大模型直接视听产出，禁止调用 Whisper / 本地 VAD / 本地小模型替代识别。
5. **独立自包含与预设目录约定**：
   - **全部自包含、零外部依赖**：预处理分段、纠错替换、分批写入、译文校验、语义对齐、防破词检查、标点规范化、双语合并、多说话人标签、超时提醒与内置翻译风格预设（`presets/`）均自包含于本 Skill 安装目录 `<SKILL_DIR>`（例如 `~/.gemini/config/skills/video-translator/`）下，不依赖其他 Skill 即可独立运行。
   - **可选只读兼容**：若同级目录存在 `../subtitle-translator/presets/`，阶段 5 枚举风格时可一并只读合并（同名预设以本 Skill 内置 `presets/` 或用户自定义目录为准，按需去重），方便多 Skill 用户统一维护个人风格库。
6. **源文件安全与工作目录整洁**：
   - 严禁移动、重命名或修改原始视频。
   - 所有临时视频切片、探针视频、临时 JSON/TXT 统一存放在系统临时目录 `%TEMP%\video_translator_...\ `（Linux/macOS 为 `/tmp/video_translator_.../`），收尾强制清理并校验零残留。
   - 源视频所在目录（未提供路径时默认优先搜索系统 `Downloads` 目录）只保留原视频、中间 SRT（`_raw.srt`、`_raw_corrected.srt`、英文时的中文最终版 SRT；开启多说话人时另留 `_raw_speakers.srt`）与最终交付 SRT。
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
- [ ] 阶段 3：多模态逐段转录并合并完整原语 SRT (凭证：已执行 merge_transcript_segments.py、记录临时 visual_notes.md，已复核所有分段边界，产出 ___ 条)
- [ ] 阶段 4：全片原语双零纠错 + 用户交互勾选确认 (凭证：已建术语白名单、完成连续两轮 0 新增错误物理精读、经 ask_question 审核并应用纠错)
- [ ] 阶段 5：AI 推荐并询问翻译风格 (凭证：已动态列举 presets/ 并经 ask_question 确认，已 read_file 读取预设原文)
- [ ] 阶段 6：全片全局视角翻译 + 完整四步质检润色 (凭证：已全局通读建术语表、完成 6.1 对齐抽查 / 6.2 防破词基础查 / 6.3 自然度逐批精读 / 6.4 标点规范化)
- [ ] 阶段 7：分语种最终交付 + 清理临时目录 + 输出完整报告 (凭证：已验收成品首中尾，临时切片目录已确认彻底删除)
```

---

## 工作流程

### 阶段 1：极简指令解析与视频定位

支持两种输入方式：
1. **完整路径 / 拖拽视频**：直接使用该绝对路径。
2. **极简触发指令**：用户常输入 `<无后缀视频名> 视频翻译`（例如 `别只练马拉松，这会让你停滞不前     视频翻译`，或附加 `启用多说话人模式`）。
   - 自动检测用户是否明确要求开启**多说话人模式**（未明确提及则默认关闭）；
   - 自动检测用户是否明确要求使用**静态抽帧模式**（如「使用静态抽帧模式」「使用 2 FPS 预处理」「使用原来的静态压制方案」「开启低流量静态模式」）；**未明确提及则必须默认使用 `dynamic` 动态模式**——即使判断视频是 PPT、演讲或静态画面，也不得未经用户要求擅自切换为 `static` 模式；
   - **用户附带背景信息支持**：若用户在指令中额外贴入了视频原标题、作者名、内容简介、专业名词或领域背景，先将其与视频主名分离（不要把简介文字混进文件名检索），并在阶段 2 生成 `temp_dir` 后立即写入 `<temp_dir>\visual_notes.md` 顶部作为全程上下文与初始专名白名单；
   - 自动剥离触发词（「视频翻译」「翻译视频」「启用多说话人模式」「多说话人」「静态抽帧模式」「低流量静态模式」等）与多余空白，提取出干净的视频主名；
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

#### 2.2 原生动态抽帧读取策略（Antigravity `read_file` `VideoOptions`）与兼容性回退
当前 Antigravity 环境的原生 `read_file` 工具提供 `VideoOptions`（具体参数上限以当前环境真实工具定义为准；实测支持 `FPS` 默认 `1` / 最高 `24` / 支持小数、`StartTime`/`EndTime` 毫秒区间、`MediaResolution` `low|medium|high`、`ContentLayers` `frames|audio|transcript`，单次最多返回 `600` 帧）：

- **【Dynamic 模式读取策略（默认）】**：
  1. **首轮通看默认 `1 FPS` + 音画同读**：每段切片首次读取时，默认使用 `FPS=1` 且同时读取画面与音频（`ContentLayers=["frames", "audio"]`，默认即可）；**严禁默认按 24 FPS 读取整段或整部视频**；
  2. **按需局部动态高帧率回看**：在转写、字幕纠错、翻译或复核阶段，仅当遇到以下场景时主动局部回看：
     - 人物动作示范、跑步姿势/技术动作分析、快速运动画面；
     - 屏幕文字/名牌/花字短暂闪现、图片/图表/PPT 快速切换；
     - 画面与语音指代关系不清（如 `this / that / here / like this` 等视觉指代）；
     - 语音识别存在歧义、专业术语或型号需要结合画面/口型确认。
  3. **自主选择采样密度（建议参考范围，不必做无意义的多档穷举）**：
     - 全片首轮通看：`1 FPS`；
     - 普通视觉/花字复查：`2–5 FPS`；
     - 常规动作示范：`5–10 FPS`；
     - 快速运动画面：`12–15 FPS`；
     - 精细视觉/口型复核：最高 `24 FPS`（不超过代理视频 `actual_output_fps`）。
  4. **最小开销与时间窗口控制**：
     - 局部复查务必指定精准的 `StartTime` 与 `EndTime`（毫秒），按需提高 `MediaResolution`（如看清小字用 `medium`/`high`）；
     - 仅需核对画面时使用 `ContentLayers=["frames"]`；仅需重听语音时在工具支持下优先单读音频（或使用 `extract_verify_clip.py` 纯音频切片）；避免无意义重复通读整段视频；
     - 严格遵守单次 `600` 帧上限并留足余量（例如 `24 FPS` 单次窗口不超过 `25 秒`，建议控制在 `≤ 20 秒`；`15 FPS` 建议 `≤ 35 秒`；`10 FPS` 建议 `≤ 55 秒`）；
  5. **局部时间与全局时间映射**：分段切片内部的 `StartTime`/`EndTime` 均为该切片本地时间，与原视频全局绝对时间之间严格通过 `manifest.json` 中的 `clip_offset_sec` 换算（`t_local = t_global - clip_offset_sec`），**严禁重复叠加或漏减 `clip_offset_sec`**；
  6. **原始视频极短局部兜底**：若 720p 代理视频仍无法看清极小文字或关键细节，且原始源视频仍在本地，可从原视频仅提取所需数秒极短局部片段做专项复核（或用 `extract_verify_clip.py`），**严禁反复读取或上传完整原始大视频**。
- **【Static 模式读取策略（仅用户显式启用时）】**：
  - 每段首次读取默认 `1 FPS`；需要局部视觉复查时最高提至 `2 FPS`，不得超过代理视频实际有效帧率做无意义重复采样。
- **【工具兼容性回退】**：
  - 若当前模型或宿主环境不支持 `VideoOptions`，或实际工具忽略了 `FPS` 参数：自动采用兼容回退（结合 `--make-fps-probe` 读取 5 秒原始探针片中的帧号差 $\Delta F$，计算 `source_fps / ΔF`），并在最终报告中如实记录回退情况，绝不虚构采样率。

---

### 阶段 3：多模态逐段转录 → 合并完整原语 SRT

1. **逐段调用 `read_file` 观看并收听每个切片**（按 `seg_index` 0, 1, 2... 顺序进行；首次通看默认 `VideoOptions.FPS=1` 同时读画读音，仅在遇动作示范/花字闪现/视觉指代/语音歧义时对局部时间窗口提高 `FPS` 复看）：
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
   所有分段转录 JSON 写入完毕后，执行合并脚本（自动加精确关键帧偏移 `clip_offset_sec`、按归属区间与文本相似度去重、输出到源视频同目录 `<视频主名>_raw.srt`；多说话人模式追加 `--multi-speaker`，同时强校验 100% 逐条带标签，产出 `<视频主名>_raw_speakers.srt` 与 `<temp_dir>\speaker_map.json`）：

```powershell
# 普通模式
& $py "$vtSkill\scripts\merge_transcript_segments.py" "<temp_dir>\manifest.json" "<temp_dir>\transcripts"
# 多说话人模式（仅用户明确开启时使用）
& $py "$vtSkill\scripts\merge_transcript_segments.py" "<temp_dir>\manifest.json" "<temp_dir>\transcripts" --multi-speaker
```

3. **强制分段边界人工复核**：
   - 仔细核查脚本 JSON 输出中的每一项 `boundaries`（每处分段交界的前 2 条与后 2 条字幕，以及是否触发 `gap_warning`）；
   - 若发现交界处有漏句、半截残句或重复句，修正对应 `seg_XXX.json` 后重跑合并（加 `--overwrite` 覆写本次新建的 `_raw.srt`），直到每一处边界严丝合缝！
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
   - **局部靶向多模态复核（统一使用内置脚本，严禁手写 `-c copy` 切短片）**：对拿不准的专名、轻声尾音、含糊发音或多说话人归属争议条目，**必须**调用 `extract_verify_clip.py`（自动前后各外扩 `2.0 秒`、精准重编码输出纯音频 `.mp3` 并打印目标区间前后 1 秒的 50ms 音量 dB 能量表，彻底规避时间轴偏早误差与 `-c copy` 切尾问题）；调用 `read_file` 听纯音频并结合波形能量核实（遇轻声尾音可加 `--loudnorm`，需看画面名牌/口型可加 `--frames-fps 5`）：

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

   - 若 0 错误或用户全未采纳，直接以 `<视频主名>_raw.srt` 作为定稿原语进入阶段 5。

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
   - 调用 `read_file` 完整通读阶段 4 定稿的原语 SRT（≤500KB 全片通读），并**一并调用 `read_file` 读取 `<temp_dir>\visual_notes.md`**，把用户附带背景、全片画面指代、图表语境和人物气质完整带入翻译；
   - 提炼并在内部固定：**全片核心主题、统一的专业术语中译对照表、说话人语气与人称称谓**，确保第 1 条到最后 1 条口径 100% 统一；遇到指代画面元素的台词，结合 `visual_notes.md` 准确翻译（仍须遵守不加括号注释原则）。
2. **分批翻译与写入（约 30 条/批，带上一批末 5 条译文衔接）**：
   - 必须严格遵守以下翻译纪律：
     - **广告屏蔽**：精准区分纯商业推广广告（App、课程、网站、赞助口播）与常规点赞/订阅互动；互动话术正常翻译，纯商业广告段落每一句强制替换为 `广告内容不会翻译`；
     - **零遗漏、零空白、序号严格一一对应、时间轴绝对不可触碰**；
     - **口语自然与长度控制**：单行尽量 ≤ 32 个中文字符，符合所选预设风格，忠于原意不乱加料；
     - **严禁括号注释**：绝对不允许在译文中使用括号 `（）`/`()` 添加任何额外解释或背景补充；
     - **严禁破词与断意群**：不把「数词+计量单位」（如 `1.6克`）或专有名词拆分跨行；行尾不留孤立介连词（在/对/和/以及），行首不掉孤字助词（了/的/个）。
   - 每批写入 `<temp_dir>\batch.json` 并调用内置追加脚本（先将定稿原语 SRT 复制到 `<temp_dir>\work_src.srt` 以免在源视频目录产生半成品）：

```powershell
Copy-Item -LiteralPath "<定稿原语SRT绝对路径>" -Destination "<temp_dir>\work_src.srt" -Force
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
  - 调用本 Skill 内置 `merge_bilingual.py`（英文规范化压单行在上、清理重复英文的中文在下、编号与时间轴强校验、UTF-8、不覆盖已有文件）：

```powershell
& $py "$vtSkill\scripts\merge_bilingual.py" "<定稿英文原语SRT>" "<源视频目录>\<视频主名>_zh_final.srt" "<源视频目录>\<视频主名>_双语.srt"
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

同时确认 `<源视频目录>` 内**没有任何临时切片 `.mp4`、临时 `.json` 或 `.txt`**，只保留原始视频、中间 SRT（`_raw.srt`、`_raw_corrected.srt`、英文时的 `_zh_final.srt`；多说话人模式另含 `_raw_speakers.srt`）和最终交付 SRT。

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
- **模型采样读取情况**：首轮通看请求 `1 FPS`；局部高帧率复看 `<无 / 共 K 次，区间与请求 FPS 列表>`；<工具支持 VideoOptions 实际生效 / 若不支持则写探针实测或 `不确定`>
- **音频读取状态**：完整连续原声（用于口播听写与时间轴定位）
- **无损分段策略**：<免切分 / 按 180s（3 分钟）+ 5s 双向重叠无损切分，共 N 段>
- **多说话人模式**：<未开启 / 已开启（共识别 K 位说话人）>

#### 2. 原语转录与双零纠错统计
- **识别语种**：<英语 / 日语 / 韩语 / ...>（总计 N 条字幕）
- **双零纠错**：共执行 X 轮检查，发现 Y 处错误（第 1 轮 a 处，第 2 轮 b 处，……，连续两轮 0 新增），用户采纳 Z 处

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
  - 原始转录 SRT：[...]（多说话人模式另附带标签原语 `_raw_speakers.srt`）
  - 纠错后原语 SRT：[...]（如有）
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
├── scripts/                             # 全部自包含脚本（仅依赖 Python 标准库 + ffmpeg/ffprobe）
│   ├── prepare_video_segments.py        # 视频定位、双模式(dynamic≤24FPS/static≤2FPS)有理数全局相位并行压制+动态GOP+音频整轨挂回+强化时间轴硬校验、3分钟无损分段、FPS探针与清理
│   ├── merge_transcript_segments.py     # 分段JSON换算全局绝对时间轴、边界去重、多说话人映射
│   ├── extract_verify_clip.py           # 靶向纠错复核切片（前后各扩2s + 纯音频MP3 + 50ms音量dB波形 + 可选抽图）
│   ├── idle_reminder.py                 # 2分钟超时看门狗置顶弹窗循环提醒 + 完工单次播报（纯标准库 winsound+tkinter）
│   ├── apply_corrections.py             # 应用用户勾选的原语纠错项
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
    └── test_dynamic_sampling.py         # 代理帧率保留、探针生成与无降帧校验
```

> **零外部依赖声明**：本 Skill 完全独立自包含；如用户同时安装了 `subtitle-translator`，阶段 5 会自动兼容只读合并同级 `../subtitle-translator/presets/` 中的个人预设。
