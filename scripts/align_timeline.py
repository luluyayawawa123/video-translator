#!/usr/bin/env python3
"""
align_timeline.py - 基于本地 faster-whisper-xxl 的原语 SRT 词级时间轴打磨工具

核心定位：
- 不替代 AI 听写、不修改任何文字、不改变序号、条数或断句，只精准校准每条字幕的 start / end。
- 执行流程：
  1. 缓存复用校验：相同原片/语种/模型/source_hash 直接复用已有有效对齐结果（含已修正轴与 reviewed_ids）；
     仅纠错稿变更时复用已校验的 16k WAV 与 Whisper 词级 JSON 秒级重映射；原片/语种/模型变更自动失效。
  2. Whisper 稳定推理：仅为 Whisper 子进程注入 CT2_CUDA_ALLOCATOR=cub_caching 与
     CT2_CUDA_CACHING_ALLOCATOR_CONFIG=2,6,27,1073741824，保持 large-v2/CUDA/原精度；
     启动 60 秒内临时故障自动重试一次，显存不足时末项降至 536870912 重试，连续 120 秒无进展即终止并回退原轴。
  3. 英文按词、日/韩/中按字符（支持多字 token 线性细分与混合文本）执行带时间窗约束的两阶段单调序列对齐，
     叠加保护轻声尾音的轻量声学收边（裁明显纯静音、能量谷底消解重叠、保最小时长）。
  4. 防背景音乐干扰全量异常检测（即使 100% 匹配率也逐条执行），取消 30 条截断，完整返回待复听编号与详情。
  5. 主代理复听兜底：--patch / --mark-reviewed 记录 reviewed_ids（支持微调、keep_original 回退原轴、keep_aligned 确认），
     同步更新统计报告；--verify-reviewed 进入下游前强制拦截遗漏。

仅依赖 Python 标准库 + 系统 ffmpeg + 可选本地 faster-whisper-xxl。
"""

from __future__ import annotations

import argparse
import array
from difflib import SequenceMatcher
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import wave

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

sys.dont_write_bytecode = True

def _resolve_default_whisper_exe() -> Path:
    env_val = os.environ.get("FASTER_WHISPER_XXL_EXE", "").strip()
    if env_val:
        return Path(env_val).expanduser()
    for cand in ("faster-whisper-xxl", "faster-whisper-xxl.exe"):
        found = shutil.which(cand)
        if found:
            return Path(found)
    return Path("faster-whisper-xxl.exe" if os.name == "nt" else "faster-whisper-xxl")


DEFAULT_WHISPER_EXE = _resolve_default_whisper_exe()
DEFAULT_MODEL = "large-v2"

CT2_CUDA_ALLOCATOR = "cub_caching"
CT2_ALLOCATOR_CONFIG_DEFAULT = "2,6,27,1073741824"
CT2_ALLOCATOR_CONFIG_LOW_VRAM = "2,6,27,536870912"
STARTUP_RETRY_WINDOW_SEC = 60.0
STALL_TIMEOUT_SEC = 120.0

TIME_LINE_RE = re.compile(
    r"^(\d{2}):([0-5]\d):([0-5]\d),(\d{3})\s*-->\s*(\d{2}):([0-5]\d):([0-5]\d),(\d{3})$"
)
# 英文/数字词作为一个对齐单元；每个 CJK 汉字/日文假名/韩文音节作为单个字符单元
TOKEN_RE = re.compile(
    r"[A-Za-z0-9]+(?:['’][A-Za-z0-9]+)*|[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]"
)
CJK_CHAR_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")

WHISPER_LANGS = {
    "af", "am", "ar", "as", "az", "ba", "be", "bg", "bn", "bo", "br", "bs", "ca", "cs", "cy",
    "da", "de", "el", "en", "es", "et", "eu", "fa", "fi", "fo", "fr", "gl", "gu", "ha", "haw",
    "he", "hi", "hr", "ht", "hu", "hy", "id", "is", "it", "ja", "jw", "ka", "kk", "km", "kn",
    "ko", "la", "lb", "ln", "lo", "lt", "lv", "mg", "mi", "mk", "ml", "mn", "mr", "ms", "mt",
    "my", "ne", "nl", "nn", "no", "oc", "pa", "pl", "ps", "pt", "ro", "ru", "sa", "sd", "si",
    "sk", "sl", "sn", "so", "sq", "sr", "su", "sv", "sw", "ta", "te", "tg", "th", "tk", "tl",
    "tr", "tt", "uk", "ur", "uz", "vi", "yi", "yo", "yue", "zh",
}

NUMBER_WORD_MAP = {
    "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
    "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10", "eleven": "11",
    "twelve": "12", "thirteen": "13", "fourteen": "14", "fifteen": "15", "sixteen": "16",
    "seventeen": "17", "eighteen": "18", "nineteen": "19", "twenty": "20", "thirty": "30",
    "forty": "40", "fifty": "50", "sixty": "60", "seventy": "70", "eighty": "80",
    "ninety": "90", "hundred": "100", "thousand": "1000", "first": "1st", "second": "2nd",
    "third": "3rd", "fourth": "4th", "fifth": "5th",
}

OOM_HINTS = (
    "out of memory",
    "cuda failed",
    "cublas",
    "cudnn",
    "alloc",
    "not enough memory",
    "cuda error",
)


def sec_to_srt_time(sec: float) -> str:
    ms_total = max(0, int(round(sec * 1000.0)))
    h = ms_total // 3600000
    m = (ms_total % 3600000) // 60000
    s = (ms_total % 60000) // 1000
    ms = ms_total % 1000
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def parse_srt_time(val: str | float | int) -> float:
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip().replace(".", ",")
    m = re.fullmatch(r"(\d{1,2}):([0-5]\d):([0-5]\d),(\d{1,3})", s)
    if m:
        h, mi, se, ms = m.groups()
        return int(h) * 3600 + int(mi) * 60 + int(se) + int(ms.ljust(3, "0")) / 1000.0
    m2 = re.fullmatch(r"(\d{1,2}):([0-5]\d),(\d{1,3})", s)
    if m2:
        mi, se, ms = m2.groups()
        return int(mi) * 60 + int(se) + int(ms.ljust(3, "0")) / 1000.0
    return float(str(val).strip())


def parse_srt(path: Path) -> list[dict]:
    content = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not content:
        raise ValueError(f"输入 SRT 为空：{path}")
    entries: list[dict] = []
    seen: set[int] = set()
    for block_idx, block in enumerate(re.split(r"\n(?:[ \t]*\n)+", content), 1):
        lines = block.splitlines()
        if len(lines) < 3 or not re.fullmatch(r"\d+", lines[0].strip()):
            raise ValueError(f"SRT 第 {block_idx} 块格式不完整")
        cue_id = int(lines[0].strip())
        if cue_id in seen:
            raise ValueError(f"SRT 存在重复序号：{cue_id}")
        seen.add(cue_id)
        m = TIME_LINE_RE.fullmatch(lines[1].strip())
        if not m:
            raise ValueError(f"SRT 第 {cue_id} 条时间轴格式错误：{lines[1]}")
        h1, m1, s1, ms1, h2, m2, s2, ms2 = map(int, m.groups())
        start = h1 * 3600 + m1 * 60 + s1 + ms1 / 1000.0
        end = h2 * 3600 + m2 * 60 + s2 + ms2 / 1000.0
        if end <= start:
            raise ValueError(f"SRT 第 {cue_id} 条起止时间无效：{lines[1]}")
        text = "\n".join(lines[2:]).strip()
        if not text:
            raise ValueError(f"SRT 第 {cue_id} 条正文为空")
        entries.append({
            "id": cue_id,
            "start": round(start, 3),
            "end": round(end, 3),
            "text": text,
        })
    return entries


def render_srt(entries: list[dict]) -> str:
    blocks = []
    for e in entries:
        t_line = f"{sec_to_srt_time(e['start'])} --> {sec_to_srt_time(e['end'])}"
        blocks.append(f"{e['id']}\n{t_line}\n{e['text']}")
    return "\n\n".join(blocks) + "\n"


def compute_srt_canonical_hash(entries: list[dict]) -> str:
    """对 SRT 规范化后的序号、原时间轴与正文做 SHA-256，消除换行符/BOM 差异并精准防错贴。"""
    canonical = render_srt(entries).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def normalize_lang(lang: str | None) -> str | None:
    if not lang:
        return None
    base = re.split(r"[-_]", lang.strip().lower())[0]
    if base in ("jp", "jpn"):
        base = "ja"
    elif base in ("kr", "kor"):
        base = "ko"
    elif base in ("eng",):
        base = "en"
    elif base in ("cn", "zho", "chi"):
        base = "zh"
    return base if base in WHISPER_LANGS else None


def normalize_token(tok: str) -> str:
    """将全角/片假名/大小写与撇号统一，用于鲁棒匹配（绝不修改原字幕文字）。"""
    t = unicodedata.normalize("NFKC", tok).replace("’", "'").lower()
    out_chars = []
    for ch in t:
        cp = ord(ch)
        if 0x30A1 <= cp <= 0x30F6:
            out_chars.append(chr(cp - 0x60))
        else:
            out_chars.append(ch)
    norm = "".join(out_chars)
    return NUMBER_WORD_MAP.get(norm, norm)


def tokenize_text(text: str) -> list[str]:
    clean = unicodedata.normalize("NFKC", text)
    return [normalize_token(m.group(0)) for m in TOKEN_RE.finditer(clean)]


def token_similarity(a: str, b: str) -> float:
    if a == b:
        return 1.0
    if not a or not b:
        return 0.0
    a_plain = a.replace("'", "")
    b_plain = b.replace("'", "")
    if a_plain == b_plain and a_plain:
        return 0.95
    if len(a) == 1 or len(b) == 1:
        return 0.0
    if min(len(a_plain), len(b_plain)) >= 3:
        if a_plain.startswith(b_plain) or b_plain.startswith(a_plain):
            if abs(len(a_plain) - len(b_plain)) <= 2:
                return 0.85
    if min(len(a_plain), len(b_plain)) >= 4:
        ratio = SequenceMatcher(None, a_plain, b_plain).ratio()
        if ratio >= 0.72:
            return ratio
    return 0.0


def extract_wav_16k(media_path: Path, wav_path: Path) -> float:
    wav_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_wav = wav_path.with_suffix(".part.wav")
    cmd = [
        "ffmpeg", "-nostdin", "-y", "-v", "error",
        "-i", str(media_path),
        "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
        str(tmp_wav),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
    if res.returncode != 0 or not tmp_wav.is_file() or tmp_wav.stat().st_size == 0:
        tmp_wav.unlink(missing_ok=True)
        raise RuntimeError(f"FFmpeg 导出 16k WAV 失败：{res.stderr.strip()[-400:]}")
    tmp_wav.replace(wav_path)
    return wav_duration(wav_path)


def wav_duration(wav_path: Path) -> float:
    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
        n = wf.getnframes()
        return n / float(sr) if sr > 0 else 0.0


def is_valid_wav_16k(wav_path: Path) -> tuple[bool, float]:
    if not wav_path.is_file() or wav_path.stat().st_size <= 44:
        return False, 0.0
    try:
        with wave.open(str(wav_path), "rb") as wf:
            if wf.getnchannels() != 1 or wf.getsampwidth() != 2 or wf.getframerate() != 16000:
                return False, 0.0
            dur = wf.getnframes() / 16000.0
            return dur > 0.0, dur
    except (OSError, wave.Error):
        return False, 0.0


def probe_media_duration(media_path: Path) -> float:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=nw=1:nk=1",
        str(media_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    if res.returncode == 0 and res.stdout.strip():
        try:
            return float(res.stdout.strip())
        except ValueError:
            pass
    return 0.0


def find_local_model(model_dir: Path, model_name: str) -> Path | None:
    candidates = [
        model_dir / f"faster-whisper-{model_name}",
        model_dir / model_name,
    ]
    for cand in candidates:
        if cand.is_dir() and (cand / "model.bin").is_file():
            return cand
    return None


def build_cache_fingerprints(
    media_path: Path,
    language: str | None,
    model: str,
    model_dir: Path,
) -> tuple[str, str]:
    """返回 (media_key, whisper_cache_key)。原片、语种或模型任一变化均自动失效。"""
    mst = media_path.stat()
    media_sig = {"path": str(media_path), "size": mst.st_size, "mtime_ns": mst.st_mtime_ns}
    media_key = hashlib.sha256(json.dumps(media_sig, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()

    model_path = find_local_model(model_dir, model)
    model_sig: dict[str, object] = {"model": model, "model_dir": str(model_dir)}
    if model_path is not None:
        mb = (model_path / "model.bin").stat()
        model_sig.update(model_bin_size=mb.st_size, model_bin_mtime_ns=mb.st_mtime_ns)
    whisper_sig = {"media": media_sig, "language": language or "", "model": model_sig}
    whisper_key = hashlib.sha256(
        json.dumps(whisper_sig, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    return media_key, whisper_key


def _build_whisper_env(allocator_config: str) -> dict[str, str]:
    """仅为 Whisper 子进程注入 CT2 CUDA 缓存分配器环境变量，不修改父进程环境。"""
    env = dict(os.environ)
    env["CT2_CUDA_ALLOCATOR"] = CT2_CUDA_ALLOCATOR
    env["CT2_CUDA_CACHING_ALLOCATOR_CONFIG"] = allocator_config
    return env


def _run_whisper_once(
    cmd: list[str],
    cwd: Path,
    env: dict[str, str],
    watch_file: Path,
    *,
    stall_timeout_sec: float = STALL_TIMEOUT_SEC,
) -> tuple[int, float, bool, str]:
    """
    流式监控运行单次 Whisper 子进程：
    - 合并 stderr 到 stdout 后台流式读取，有任意新输出或预期 JSON 文件变化即刷新进展时间戳；
    - 连续 stall_timeout_sec（默认 120s）无进展时立即终止进程并返回 stalled=True。
    """
    t0 = time.monotonic()
    last_activity = [t0]
    chunks: list[bytes] = []
    buf_len = [0]
    lock = threading.Lock()

    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )

    def _reader():
        assert proc.stdout is not None
        fd = proc.stdout.fileno()
        while True:
            try:
                data = os.read(fd, 4096)
            except OSError:
                break
            if not data:
                break
            now = time.monotonic()
            with lock:
                last_activity[0] = now
                chunks.append(data)
                buf_len[0] += len(data)
                # 只保留尾部最多 32KB 用于错误诊断，避免长片日志占内存
                while buf_len[0] > 32768 and len(chunks) > 1:
                    dropped = chunks.pop(0)
                    buf_len[0] -= len(dropped)

    reader_thread = threading.Thread(target=_reader, daemon=True)
    reader_thread.start()

    stalled = False
    last_file_sig: tuple[int, int] | None = None
    try:
        while proc.poll() is None:
            if watch_file.is_file():
                try:
                    st = watch_file.stat()
                    sig = (st.st_size, st.st_mtime_ns)
                    if sig != last_file_sig:
                        last_file_sig = sig
                        with lock:
                            last_activity[0] = time.monotonic()
                except OSError:
                    pass
            with lock:
                idle_sec = time.monotonic() - last_activity[0]
            if idle_sec >= stall_timeout_sec:
                stalled = True
                try:
                    proc.terminate()
                    proc.wait(timeout=3.0)
                except (OSError, subprocess.TimeoutExpired):
                    try:
                        proc.kill()
                        proc.wait(timeout=3.0)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
                break
            time.sleep(0.25)
    finally:
        if proc.stdout is not None:
            try:
                proc.stdout.close()
            except OSError:
                pass
        reader_thread.join(timeout=2.0)

    elapsed = time.monotonic() - t0
    rc = proc.returncode if proc.returncode is not None else -1
    with lock:
        raw_out = b"".join(chunks)
    text_out = raw_out.decode("utf-8", errors="replace").strip()
    return rc, elapsed, stalled, text_out[-1200:]


def run_faster_whisper(
    wav_path: Path,
    out_dir: Path,
    *,
    whisper_exe: Path,
    model: str,
    model_dir: Path,
    language: str | None,
    device: str,
    compute_type: str,
    startup_retry_window_sec: float = STARTUP_RETRY_WINDOW_SEC,
    stall_timeout_sec: float = STALL_TIMEOUT_SEC,
) -> tuple[dict, str, str, str, list[str]]:
    """
    运行 faster-whisper-xxl.exe（保持 large-v2、CUDA 与原有精度）：
    - 仅子进程注入 CT2_CUDA_ALLOCATOR=cub_caching 和 CT2_CUDA_CACHING_ALLOCATOR_CONFIG=2,6,27,1073741824；
    - 启动 60 秒内临时故障自动重试一次；
    - 显存不足时将配置末项降至 536870912 重试；
    - 连续 120 秒无进展即终止。
    返回 (json_data, actual_device, actual_compute_type, used_alloc_config, retry_notes)。
    """
    if not whisper_exe.is_file():
        raise FileNotFoundError(
            f"未找到 faster-whisper-xxl 可执行文件：{whisper_exe}"
            "（可通过 --whisper-exe、环境变量 FASTER_WHISPER_XXL_EXE 或系统 PATH 配置）"
        )
    if not find_local_model(model_dir, model):
        raise FileNotFoundError(f"未找到本地离线模型 {model}（目录：{model_dir}），拒绝触发联网下载")

    out_dir.mkdir(parents=True, exist_ok=True)
    expected_json = out_dir / f"{wav_path.stem}.json"

    alloc_cfg = CT2_ALLOCATOR_CONFIG_DEFAULT
    temp_retried = False
    oom_retried = False
    retry_notes: list[str] = []
    last_err = ""

    while True:
        if expected_json.exists():
            expected_json.unlink(missing_ok=True)
        cmd = [
            str(whisper_exe),
            str(wav_path),
            "--model", model,
            "--model_dir", str(model_dir),
            "--device", device,
            "--compute_type", compute_type,
            "--word_timestamps", "True",
            "--output_format", "json",
            "--output_dir", str(out_dir),
            "--beep_off",
            "--vad_filter", "True",
            "--vad_min_silence_duration_ms", "1500",
        ]
        if language:
            cmd.extend(["--language", language])

        child_env = _build_whisper_env(alloc_cfg)
        rc, elapsed, stalled, output_tail = _run_whisper_once(
            cmd,
            out_dir,
            child_env,
            expected_json,
            stall_timeout_sec=stall_timeout_sec,
        )

        if not stalled and rc == 0 and expected_json.is_file() and expected_json.stat().st_size > 0:
            try:
                data = json.loads(expected_json.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict) and isinstance(data.get("segments"), list):
                    return data, device, compute_type, alloc_cfg, retry_notes
                last_err = "Whisper JSON 缺少有效的 segments 结构"
            except (OSError, ValueError) as exc:
                last_err = f"Whisper JSON 解析失败：{exc}"
        elif stalled:
            last_err = f"连续 {int(stall_timeout_sec)} 秒无进展，已终止识别进程"
            retry_notes.append(last_err)
            break
        else:
            last_err = output_tail[-600:] if output_tail else f"退出码 {rc}"

        low = (output_tail + "\n" + last_err).lower()
        is_oom = any(h in low for h in OOM_HINTS)

        if is_oom and not oom_retried and alloc_cfg != CT2_ALLOCATOR_CONFIG_LOW_VRAM:
            oom_retried = True
            alloc_cfg = CT2_ALLOCATOR_CONFIG_LOW_VRAM
            retry_notes.append(f"显存不足，将 CT2 缓存配置降至 {alloc_cfg} 重试")
            time.sleep(0.5)
            continue

        if not is_oom and elapsed <= startup_retry_window_sec and not temp_retried:
            temp_retried = True
            retry_notes.append(f"启动后 {elapsed:.1f}s 发生临时故障，自动重试一次")
            time.sleep(0.5)
            continue

        break

    raise RuntimeError(f"faster-whisper-xxl 推理失败：{last_err}")


def extract_whisper_tokens(whisper_data: dict) -> list[dict]:
    """将 faster-whisper-xxl JSON 展开为统一粒度的带时间戳 token 列表。"""
    tokens: list[dict] = []
    segments = whisper_data.get("segments") or []
    last_end = 0.0

    for seg in segments:
        words = seg.get("words") or []
        if not words:
            seg_text = str(seg.get("text") or "")
            seg_toks = tokenize_text(seg_text)
            if not seg_toks:
                continue
            s0 = max(last_end, float(seg.get("start") or 0.0))
            e0 = max(s0 + 0.02, float(seg.get("end") or s0 + 0.02))
            total_w = sum(max(1, len(t)) for t in seg_toks)
            cur = s0
            for t in seg_toks:
                dur = (e0 - s0) * (max(1, len(t)) / total_w)
                tokens.append({"tok": t, "start": cur, "end": cur + dur, "prob": 0.5})
                cur += dur
            last_end = e0
            continue

        for w in words:
            w_text = str(w.get("word") or "")
            sub_toks = tokenize_text(w_text)
            if not sub_toks:
                continue
            ws = float(w.get("start") if w.get("start") is not None else last_end)
            we = float(w.get("end") if w.get("end") is not None else ws + 0.04)
            if ws < last_end - 0.05:
                ws = last_end
            if we <= ws:
                we = ws + 0.02
            prob = float(w.get("probability") if w.get("probability") is not None else 0.7)
            if len(sub_toks) == 1:
                tokens.append({"tok": sub_toks[0], "start": ws, "end": we, "prob": prob})
            else:
                total_chars = sum(max(1, len(t)) for t in sub_toks)
                cur = ws
                for idx, t in enumerate(sub_toks):
                    nxt = we if idx == len(sub_toks) - 1 else cur + (we - ws) * (max(1, len(t)) / total_chars)
                    tokens.append({"tok": t, "start": cur, "end": max(cur + 0.01, nxt), "prob": prob})
                    cur = nxt
            last_end = max(last_end, we)

    return tokens


def build_ai_tokens(entries: list[dict]) -> tuple[list[dict], list[tuple[int, int]]]:
    """将全部 AI 字幕展开为 token 列表，并记录每条字幕对应的 [start_idx, end_idx)。"""
    ai_tokens: list[dict] = []
    cue_ranges: list[tuple[int, int]] = []
    for cue_idx, e in enumerate(entries):
        toks = tokenize_text(e["text"])
        lo = len(ai_tokens)
        n = len(toks)
        dur = max(0.01, e["end"] - e["start"])
        for k, t in enumerate(toks):
            approx_t = e["start"] + dur * ((k + 0.5) / max(1, n))
            ai_tokens.append({
                "tok": t,
                "cue_idx": cue_idx,
                "approx_t": approx_t,
            })
        cue_ranges.append((lo, len(ai_tokens)))
    return ai_tokens, cue_ranges


def _is_cjk_dominant(ai_tokens: list[dict]) -> bool:
    if not ai_tokens:
        return False
    cjk_cnt = sum(1 for t in ai_tokens if CJK_CHAR_RE.search(t["tok"]))
    return cjk_cnt / len(ai_tokens) >= 0.4


def extract_monotonic_anchors(
    ai_tokens: list[dict],
    wh_tokens: list[dict],
    *,
    max_drift_sec: float = 45.0,
) -> list[tuple[int, int, int]]:
    ai_strs = [t["tok"] for t in ai_tokens]
    wh_strs = [t["tok"] for t in wh_tokens]
    cjk_mode = _is_cjk_dominant(ai_tokens)
    min_block = 4 if cjk_mode else 3

    sm = SequenceMatcher(None, ai_strs, wh_strs, autojunk=False)
    candidates: list[tuple[int, int, int, float]] = []
    for block in sm.get_matching_blocks():
        ai_i, wh_j, size = block.a, block.b, block.size
        if size <= 0:
            continue
        qualifies = size >= min_block
        if not qualifies and not cjk_mode and size == 2:
            if any(len(ai_strs[ai_i + k]) >= 5 for k in range(size)):
                qualifies = True
        if not qualifies:
            continue
        mid = size // 2
        drift = wh_tokens[wh_j + mid]["start"] - ai_tokens[ai_i + mid]["approx_t"]
        if abs(drift) > max_drift_sec:
            continue
        candidates.append((ai_i, wh_j, size, drift))

    if not candidates:
        return []

    candidates.sort(key=lambda x: (x[0], x[1]))
    n = len(candidates)
    dp = [c[2] for c in candidates]
    prev = [-1] * n
    for i in range(n):
        ai_i, wh_i, sz_i, dr_i = candidates[i]
        for j in range(i):
            ai_j, wh_j, sz_j, dr_j = candidates[j]
            if ai_j + sz_j <= ai_i and wh_j + sz_j <= wh_i:
                if abs(dr_i - dr_j) <= 25.0:
                    score = dp[j] + sz_i
                    if score > dp[i]:
                        dp[i] = score
                        prev[i] = j

    best_end = max(range(n), key=lambda k: dp[k])
    chosen: list[tuple[int, int, int]] = []
    cur = best_end
    while cur != -1:
        ai_i, wh_j, size, _ = candidates[cur]
        chosen.append((ai_i, wh_j, size))
        cur = prev[cur]
    chosen.reverse()
    return chosen


def align_window_dp(
    ai_tokens: list[dict],
    wh_tokens: list[dict],
    ai_lo: int,
    ai_hi: int,
    wh_lo: int,
    wh_hi: int,
    mapping: list[int | None],
    max_local_drift_sec: float = 20.0,
) -> None:
    m = ai_hi - ai_lo
    n = wh_hi - wh_lo
    if m <= 0 or n <= 0:
        return

    if m * n > 250000:
        t_min = ai_tokens[ai_lo]["approx_t"] - max_local_drift_sec
        t_max = ai_tokens[ai_hi - 1]["approx_t"] + max_local_drift_sec
        new_lo = wh_lo
        while new_lo < wh_hi and wh_tokens[new_lo]["end"] < t_min:
            new_lo += 1
        new_hi = wh_hi
        while new_hi > new_lo and wh_tokens[new_hi - 1]["start"] > t_max:
            new_hi -= 1
        wh_lo, wh_hi = new_lo, new_hi
        n = wh_hi - wh_lo
        if n <= 0:
            return

    if m * n > 250000:
        mid_ai = ai_lo + m // 2
        mid_t = ai_tokens[mid_ai]["approx_t"]
        mid_wh = wh_lo
        while mid_wh < wh_hi and wh_tokens[mid_wh]["start"] < mid_t:
            mid_wh += 1
        align_window_dp(ai_tokens, wh_tokens, ai_lo, mid_ai, wh_lo, min(wh_hi, mid_wh + 30), mapping, max_local_drift_sec)
        align_window_dp(ai_tokens, wh_tokens, mid_ai, ai_hi, max(wh_lo, mid_wh - 30), wh_hi, mapping, max_local_drift_sec)
        return

    gap_ai = -0.65
    gap_wh = -0.55
    mismatch = -1.2

    dp = [[0.0] * (n + 1) for _ in range(m + 1)]
    bt = [bytearray(n + 1) for _ in range(m + 1)]
    for i in range(1, m + 1):
        dp[i][0] = i * gap_ai
        bt[i][0] = 1
    for j in range(1, n + 1):
        dp[0][j] = j * gap_wh
        bt[0][j] = 2

    ai_slice = [ai_tokens[ai_lo + i]["tok"] for i in range(m)]
    wh_slice = [wh_tokens[wh_lo + j]["tok"] for j in range(n)]

    for i in range(1, m + 1):
        a_tok = ai_slice[i - 1]
        dp_i = dp[i]
        dp_prev = dp[i - 1]
        bt_i = bt[i]
        for j in range(1, n + 1):
            sim = token_similarity(a_tok, wh_slice[j - 1])
            if sim >= 0.999:
                sub = 2.0
            elif sim > 0.0:
                sub = 1.25 * sim
            else:
                sub = mismatch

            s_diag = dp_prev[j - 1] + sub
            s_up = dp_prev[j] + gap_ai
            s_left = dp_i[j - 1] + gap_wh

            if s_diag >= s_up and s_diag >= s_left:
                dp_i[j] = s_diag
                bt_i[j] = 0
            elif s_up >= s_left:
                dp_i[j] = s_up
                bt_i[j] = 1
            else:
                dp_i[j] = s_left
                bt_i[j] = 2

    i, j = m, n
    while i > 0 and j > 0:
        move = bt[i][j]
        if move == 0:
            sim = token_similarity(ai_slice[i - 1], wh_slice[j - 1])
            if sim > 0.0:
                mapping[ai_lo + i - 1] = wh_lo + j - 1
            i -= 1
            j -= 1
        elif move == 1:
            i -= 1
        else:
            j -= 1


def align_token_sequences(ai_tokens: list[dict], wh_tokens: list[dict]) -> list[int | None]:
    m = len(ai_tokens)
    n = len(wh_tokens)
    mapping: list[int | None] = [None] * m
    if m == 0 or n == 0:
        return mapping

    anchors = extract_monotonic_anchors(ai_tokens, wh_tokens)
    prev_ai = 0
    prev_wh = 0
    for ai_i, wh_j, size in anchors:
        for k in range(size):
            mapping[ai_i + k] = wh_j + k
        if ai_i > prev_ai and wh_j > prev_wh:
            align_window_dp(ai_tokens, wh_tokens, prev_ai, ai_i, prev_wh, wh_j, mapping)
        prev_ai = ai_i + size
        prev_wh = wh_j + size

    if prev_ai < m and prev_wh < n:
        align_window_dp(ai_tokens, wh_tokens, prev_ai, m, prev_wh, n, mapping)

    return mapping


def _cluster_matches(matched: list[tuple[int, int]], wh_tokens: list[dict]) -> list[tuple[int, int]]:
    if len(matched) <= 2:
        return matched
    clusters: list[list[tuple[int, int]]] = [[matched[0]]]
    for item in matched[1:]:
        prev_wh = wh_tokens[clusters[-1][-1][1]]
        cur_wh = wh_tokens[item[1]]
        if cur_wh["start"] - prev_wh["end"] <= 3.5:
            clusters[-1].append(item)
        else:
            clusters.append([item])
    if len(clusters) == 1:
        return matched
    best = max(clusters, key=lambda c: (len(c), -(wh_tokens[c[-1][1]]["end"] - wh_tokens[c[0][1]]["start"])))
    if len(best) >= max(2, len(matched) - 2):
        return best
    return matched


def reconstruct_cue_timings(
    entries: list[dict],
    cue_ranges: list[tuple[int, int]],
    wh_tokens: list[dict],
    mapping: list[int | None],
    audio_duration: float,
) -> list[dict]:
    """将 token 映射重建为每条字幕的新起止时间，并记录单 token 持续与句内间隙供防 BGM 异常检测。"""
    n_cues = len(entries)
    results: list[dict] = []

    for idx, (e, (lo, hi)) in enumerate(zip(entries, cue_ranges)):
        total_toks = hi - lo
        raw_matched = [(k - lo, mapping[k]) for k in range(lo, hi) if mapping[k] is not None]
        cleaned = _cluster_matches(raw_matched, wh_tokens)
        trimmed_outlier = len(cleaned) < len(raw_matched)
        is_cjk_cue = bool(CJK_CHAR_RE.search(e["text"])) and (
            sum(1 for ch in e["text"] if CJK_CHAR_RE.match(ch)) >= max(1, total_toks * 0.4)
        )

        # 计算句内匹配词的最大单 token 持续时长与相邻匹配词最大间隙（防背景音乐拖长/吸附）
        max_en_word_dur = 0.0
        max_cjk_char_dur = 0.0
        max_internal_gap = 0.0
        for _, wh_idx in cleaned:
            wt = wh_tokens[wh_idx]
            dur = max(0.0, wt["end"] - wt["start"])
            if CJK_CHAR_RE.search(wt["tok"]):
                max_cjk_char_dur = max(max_cjk_char_dur, dur)
            else:
                max_en_word_dur = max(max_en_word_dur, dur)
        for (_, w_prev), (_, w_next) in zip(cleaned, cleaned[1:]):
            gap = max(0.0, wh_tokens[w_next]["start"] - wh_tokens[w_prev]["end"])
            max_internal_gap = max(max_internal_gap, gap)

        if cleaned:
            first_local, first_wh = cleaned[0]
            last_local, last_wh = cleaned[-1]
            new_start = wh_tokens[first_wh]["start"]
            new_end = wh_tokens[last_wh]["end"]

            lead_miss = first_local
            if lead_miss > 0:
                prev_bound_wh = -1
                if idx > 0:
                    prev_lo, prev_hi = cue_ranges[idx - 1]
                    for pk in range(prev_hi - 1, prev_lo - 1, -1):
                        if mapping[pk] is not None:
                            prev_bound_wh = mapping[pk]
                            break
                cand_wh = max(prev_bound_wh + 1, first_wh - lead_miss)
                if cand_wh < first_wh and (new_start - wh_tokens[cand_wh]["start"]) <= min(1.5, lead_miss * 0.45):
                    new_start = wh_tokens[cand_wh]["start"]
                else:
                    ext = min(0.8, lead_miss * 0.22)
                    new_start = max(0.0, new_start - ext)

            tail_miss = max(0, (total_toks - 1) - last_local)
            if tail_miss > 0:
                next_bound_wh = len(wh_tokens)
                if idx + 1 < n_cues:
                    next_lo, next_hi = cue_ranges[idx + 1]
                    for nk in range(next_lo, next_hi):
                        if mapping[nk] is not None:
                            next_bound_wh = mapping[nk]
                            break
                cand_wh = min(next_bound_wh - 1, last_wh + tail_miss)
                if cand_wh > last_wh and (wh_tokens[cand_wh]["end"] - new_end) <= min(1.5, tail_miss * 0.45):
                    new_end = wh_tokens[cand_wh]["end"]
                else:
                    ext = min(0.8, tail_miss * 0.22)
                    new_end = min(audio_duration, new_end + ext) if audio_duration > 0 else new_end + ext

            orig_dur = e["end"] - e["start"]
            max_reasonable_dur = max(orig_dur * 2.5 + 2.5, total_toks * 0.85 + 2.5, 4.0)
            abnormal_span = False
            if (new_end - new_start) > max_reasonable_dur:
                abnormal_span = True
                new_start = wh_tokens[first_wh]["start"]
                new_end = min(wh_tokens[last_wh]["end"], new_start + max_reasonable_dur)

            match_ratio = len(cleaned) / max(1, total_toks)
            status = "aligned"
            if abnormal_span or trimmed_outlier:
                status = "aligned_trimmed"
            elif match_ratio < 0.5:
                status = "low_match"

            results.append({
                "id": e["id"],
                "text": e["text"],
                "orig_start": e["start"],
                "orig_end": e["end"],
                "start": round(max(0.0, new_start), 3),
                "end": round(max(new_start + 0.05, new_end), 3),
                "matched_tokens": len(cleaned),
                "total_tokens": total_toks,
                "match_ratio": round(match_ratio, 3),
                "max_en_word_dur": round(max_en_word_dur, 3),
                "max_cjk_char_dur": round(max_cjk_char_dur, 3),
                "max_internal_gap": round(max_internal_gap, 3),
                "is_cjk_cue": is_cjk_cue,
                "status": status,
            })
        else:
            results.append({
                "id": e["id"],
                "text": e["text"],
                "orig_start": e["start"],
                "orig_end": e["end"],
                "start": None,
                "end": None,
                "matched_tokens": 0,
                "total_tokens": total_toks,
                "match_ratio": 0.0,
                "max_en_word_dur": 0.0,
                "max_cjk_char_dur": 0.0,
                "max_internal_gap": 0.0,
                "is_cjk_cue": is_cjk_cue,
                "status": "unmatched",
            })

    for idx, row in enumerate(results):
        if row["start"] is not None:
            continue
        prev_idx = next((k for k in range(idx - 1, -1, -1) if results[k]["start"] is not None), None)
        next_idx = next((k for k in range(idx + 1, n_cues) if results[k]["start"] is not None), None)

        orig_s, orig_e = row["orig_start"], row["orig_end"]
        orig_dur = max(0.25, orig_e - orig_s)
        if prev_idx is not None and next_idx is not None:
            p_row, n_row = results[prev_idx], results[next_idx]
            p_shift = p_row["end"] - p_row["orig_end"]
            n_shift = n_row["start"] - n_row["orig_start"]
            span_orig = max(0.001, n_row["orig_start"] - p_row["orig_end"])
            ratio = min(1.0, max(0.0, (orig_s - p_row["orig_end"]) / span_orig))
            shift = p_shift * (1.0 - ratio) + n_shift * ratio
            est_s = orig_s + shift
            est_e = orig_e + shift
            lo_bound = p_row["end"]
            hi_bound = n_row["start"]
            if hi_bound > lo_bound + 0.1:
                est_s = min(max(est_s, lo_bound), max(lo_bound, hi_bound - 0.1))
                est_e = min(max(est_e, est_s + 0.1), hi_bound)
            else:
                est_s, est_e = orig_s, orig_e
        elif prev_idx is not None:
            p_row = results[prev_idx]
            shift = p_row["end"] - p_row["orig_end"]
            est_s = max(p_row["end"], orig_s + shift)
            est_e = est_s + orig_dur
        elif next_idx is not None:
            n_row = results[next_idx]
            shift = n_row["start"] - n_row["orig_start"]
            est_e = min(n_row["start"], orig_e + shift)
            est_s = max(0.0, est_e - orig_dur)
        else:
            est_s, est_e = orig_s, orig_e

        if audio_duration > 0:
            est_s = min(max(0.0, est_s), max(0.0, audio_duration - 0.05))
            est_e = min(max(est_s + 0.05, est_e), audio_duration)
        row["start"] = round(est_s, 3)
        row["end"] = round(est_e, 3)

    return results


def compute_rms_envelope(wav_path: Path, frame_sec: float = 0.02) -> tuple[list[float], float]:
    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
        n_frames = wf.getnframes()
        raw = wf.readframes(n_frames)
    samples = array.array("h")
    samples.frombytes(raw)
    if sys.byteorder != "little":
        samples.byteswap()
    step = max(1, int(round(sr * frame_sec)))
    envelope: list[float] = []
    inv_max = 1.0 / 32768.0
    total = len(samples)
    for pos in range(0, total, step):
        chunk = samples[pos:pos + step]
        if not chunk:
            break
        sq_sum = 0
        for v in chunk:
            sq_sum += v * v
        rms = math.sqrt(sq_sum / len(chunk)) * inv_max
        db = 20.0 * math.log10(rms + 1e-9)
        envelope.append(db)
    return envelope, frame_sec


def apply_acoustic_polish(
    rows: list[dict],
    wav_path: Path | None,
    audio_duration: float,
) -> tuple[int, int]:
    envelope: list[float] = []
    frame_sec = 0.02
    speech_thresh = -44.0
    tail_thresh = -46.0

    if wav_path and wav_path.is_file():
        envelope, frame_sec = compute_rms_envelope(wav_path, frame_sec)
        if envelope:
            sorted_db = sorted(envelope)
            noise_floor = sorted_db[int(len(sorted_db) * 0.15)]
            noise_floor = min(-35.0, max(-62.0, noise_floor))
            speech_thresh = min(-34.0, max(-48.0, noise_floor + 8.0))
            tail_thresh = speech_thresh - 2.0

    def time_to_idx(t: float) -> int:
        if not envelope:
            return 0
        return min(len(envelope) - 1, max(0, int(t / frame_sec)))

    trimmed_cues = 0
    if envelope:
        for row in rows:
            s, e = row["start"], row["end"]
            if e - s < 0.35:
                continue
            i0 = time_to_idx(s)
            i1 = time_to_idx(e)
            if i1 <= i0 + 4:
                continue

            changed = False
            first_active = None
            for k in range(i0, i1 + 1):
                if envelope[k] >= speech_thresh:
                    first_active = k
                    break
            if first_active is not None and (first_active - i0) * frame_sec > 0.12:
                cand_s = max(s, first_active * frame_sec - 0.05)
                if e - cand_s >= 0.30 and cand_s > s + 0.03:
                    s = cand_s
                    changed = True

            last_active = None
            for k in range(i1, i0 - 1, -1):
                if envelope[k] >= tail_thresh:
                    last_active = k
                    break
            if last_active is not None and (i1 - last_active) * frame_sec > 0.20:
                cand_e = min(e, (last_active + 1) * frame_sec + 0.10)
                if cand_e - s >= 0.30 and cand_e < e - 0.03:
                    e = cand_e
                    changed = True

            if changed:
                row["start"] = round(s, 3)
                row["end"] = round(e, 3)
                trimmed_cues += 1

    overlap_resolved = 0
    dur_limit = audio_duration if audio_duration > 0 else max((r["end"] for r in rows), default=0.0) + 1.0

    for i in range(len(rows)):
        rows[i]["start"] = round(min(max(0.0, rows[i]["start"]), max(0.0, dur_limit - 0.05)), 3)
        rows[i]["end"] = round(min(max(rows[i]["start"] + 0.05, rows[i]["end"]), dur_limit), 3)

    for i in range(len(rows) - 1):
        a = rows[i]
        b = rows[i + 1]
        if a["end"] > b["start"]:
            overlap_resolved += 1
            search_lo = max(a["start"] + 0.12, min(b["start"], a["end"]) - 0.10)
            search_hi = min(b["end"] - 0.12, max(a["end"], b["start"]) + 0.10)
            if search_hi > search_lo + 0.02 and envelope:
                k0 = time_to_idx(search_lo)
                k1 = time_to_idx(search_hi)
                best_k = min(range(k0, k1 + 1), key=lambda k: envelope[k])
                split_t = min(search_hi, max(search_lo, (best_k + 0.5) * frame_sec))
            elif search_hi > search_lo:
                split_t = 0.5 * (search_lo + search_hi)
            else:
                split_t = 0.5 * (a["start"] + b["end"])
            split_t = round(split_t, 3)
            a["end"] = max(round(a["start"] + 0.05, 3), split_t)
            b["start"] = a["end"]
            if b["end"] <= b["start"]:
                b["end"] = round(min(dur_limit, b["start"] + 0.15), 3)

    for i, row in enumerate(rows):
        min_dur = min(0.35, max(0.15, row["orig_end"] - row["orig_start"]))
        cur_dur = row["end"] - row["start"]
        if cur_dur < min_dur:
            need = min_dur - cur_dur
            next_start = rows[i + 1]["start"] if i + 1 < len(rows) else dur_limit
            grow_right = min(need, max(0.0, next_start - row["end"]))
            row["end"] = round(row["end"] + grow_right, 3)
            need -= grow_right
            if need > 0.005:
                prev_end = rows[i - 1]["end"] if i > 0 else 0.0
                grow_left = min(need, max(0.0, row["start"] - prev_end))
                row["start"] = round(row["start"] - grow_left, 3)

    last_end_ms = 0
    for row in rows:
        s_ms = int(round(row["start"] * 1000))
        e_ms = int(round(row["end"] * 1000))
        if s_ms < last_end_ms:
            s_ms = last_end_ms
        if e_ms <= s_ms:
            e_ms = s_ms + 50
        row["start"] = round(s_ms / 1000.0, 3)
        row["end"] = round(e_ms / 1000.0, 3)
        last_end_ms = e_ms

    return trimmed_cues, overlap_resolved


def detect_anomaly_reasons(row: dict) -> list[str]:
    """
    以主代理听写原轴为参照，执行全套异常检测（即使 100% 匹配率也强制执行）：
    - 保留原有异常：unmatched / low_match / aligned_trimmed
    - 新增防背景音乐干扰 6 项：
      1. 提前出现 >= 0.5s
      2. 延迟消失 >= 0.5s
      3. 任一端绝对偏移 >= 1.0s
      4. 英文单词持续 >= 1.6s，日/韩等单字符持续 >= 0.9s
      5. 句内相邻匹配词间隔 >= 1.5s
      6. 短句异常拉长或整条字幕持续 >= 8.0s
    """
    reasons: list[str] = []
    status = row.get("status", "")
    match_ratio = float(row.get("match_ratio", 0.0))
    if status == "unmatched":
        reasons.append("未匹配上（已插值兜底）")
    elif status == "low_match":
        reasons.append(f"低匹配({match_ratio:.0%})")
    elif status == "aligned_trimmed":
        reasons.append("跨度收缩复核")

    orig_s = float(row["orig_start"])
    orig_e = float(row["orig_end"])
    cur_s = float(row["start"])
    cur_e = float(row["end"])
    ds = round(cur_s - orig_s, 3)
    de = round(cur_e - orig_e, 3)
    orig_dur = max(0.05, orig_e - orig_s)
    new_dur = max(0.0, cur_e - cur_s)

    if orig_s - cur_s >= 0.5 - 1e-6:
        reasons.append(f"提前出现({ds:+.2f}s)")
    if cur_e - orig_e >= 0.5 - 1e-6:
        reasons.append(f"延迟消失({de:+.2f}s)")
    if abs(ds) >= 1.0 - 1e-6 or abs(de) >= 1.0 - 1e-6:
        reasons.append(f"任一端偏移≥1s({ds:+.2f}s/{de:+.2f}s)")

    max_en = float(row.get("max_en_word_dur", 0.0))
    max_cjk = float(row.get("max_cjk_char_dur", 0.0))
    max_gap = float(row.get("max_internal_gap", 0.0))
    if max_en >= 1.6 - 1e-6:
        reasons.append(f"英文单词持续≥1.6s({max_en:.2f}s)")
    if max_cjk >= 0.9 - 1e-6:
        reasons.append(f"日韩单字持续≥0.9s({max_cjk:.2f}s)")
    if max_gap >= 1.5 - 1e-6:
        reasons.append(f"句内词间隔≥1.5s({max_gap:.2f}s)")

    if new_dur >= 8.0 - 1e-6:
        reasons.append(f"整条字幕持续≥8s({new_dur:.2f}s)")
    else:
        total_toks = int(row.get("total_tokens", 0))
        is_cjk = bool(row.get("is_cjk_cue", False))
        is_short_cue = orig_dur <= 2.5 or (total_toks <= (8 if is_cjk else 4))
        if is_short_cue and new_dur >= max(orig_dur * 2.0, orig_dur + 1.5) - 1e-6:
            reasons.append(f"短句异常拉长({orig_dur:.2f}s→{new_dur:.2f}s)")

    return reasons


def summarize_and_flag(
    rows: list[dict],
    *,
    status: str,
    engine_info: dict,
    trimmed_cues: int,
    overlap_resolved: int,
    warning: str | None = None,
    reviewed_ids: list[int] | None = None,
    fixed_review_candidates: list[dict] | None = None,
) -> dict:
    total_cues = len(rows)
    total_tokens = sum(int(r.get("total_tokens", 0)) for r in rows)
    matched_tokens = sum(int(r.get("matched_tokens", 0)) for r in rows)
    unmatched_cues = sum(1 for r in rows if r.get("status") == "unmatched")
    matched_cues = total_cues - unmatched_cues

    shifts = []
    ge_05 = 0
    ge_10 = 0
    manual_patched = 0
    reverted_orig = 0
    kept_aligned_reviewed = 0
    detected_candidates: list[dict] = []

    for r in rows:
        ds = round(float(r["start"]) - float(r["orig_start"]), 3)
        de = round(float(r["end"]) - float(r["orig_end"]), 3)
        r["shift_start"] = ds
        r["shift_end"] = de
        max_abs = max(abs(ds), abs(de))
        shifts.append(max_abs)
        if max_abs >= 0.5 - 1e-6:
            ge_05 += 1
        if max_abs >= 1.0 - 1e-6:
            ge_10 += 1

        st = r.get("status")
        if st == "manual_patched":
            manual_patched += 1
        elif st == "reverted_to_original":
            reverted_orig += 1
        elif st == "reviewed_keep_aligned":
            kept_aligned_reviewed += 1

        if status == "aligned" and fixed_review_candidates is None:
            reasons = detect_anomaly_reasons(r)
            if reasons:
                detected_candidates.append({
                    "id": int(r["id"]),
                    "orig": f"{sec_to_srt_time(r['orig_start'])} --> {sec_to_srt_time(r['orig_end'])}",
                    "aligned": f"{sec_to_srt_time(r['start'])} --> {sec_to_srt_time(r['end'])}",
                    "shift_start": ds,
                    "shift_end": de,
                    "match_ratio": float(r.get("match_ratio", 0.0)),
                    "reason": "；".join(reasons),
                    "text": str(r.get("text", "")).replace("\n", " ")[:120],
                })

    # 取消前 30 条截断限制，完整保留全部异常候选
    review_candidates = fixed_review_candidates if fixed_review_candidates is not None else detected_candidates
    review_candidate_ids = [int(c["id"]) for c in review_candidates]
    reviewed_sorted = sorted({int(i) for i in (reviewed_ids or [])})
    reviewed_set = set(reviewed_sorted)
    pending_review_ids = [i for i in review_candidate_ids if i not in reviewed_set]

    sorted_shifts = sorted(shifts)
    med_shift = sorted_shifts[len(sorted_shifts) // 2] if sorted_shifts else 0.0
    p90_shift = sorted_shifts[min(len(sorted_shifts) - 1, int(len(sorted_shifts) * 0.9))] if sorted_shifts else 0.0
    max_shift = sorted_shifts[-1] if sorted_shifts else 0.0

    report = {
        "status": status,
        "fallback": status != "aligned",
        **engine_info,
        "total_cues": total_cues,
        "matched_cues": matched_cues,
        "unmatched_cues": unmatched_cues,
        "cue_match_rate": round(matched_cues / max(1, total_cues), 4),
        "token_match_rate": round(matched_tokens / max(1, total_tokens), 4) if total_tokens else 0.0,
        "median_shift_sec": round(med_shift, 3),
        "p90_shift_sec": round(p90_shift, 3),
        "max_shift_sec": round(max_shift, 3),
        "shifted_ge_0_5s": ge_05,
        "shifted_ge_1_0s": ge_10,
        "acoustic_trimmed_cues": trimmed_cues,
        "overlap_resolved_count": overlap_resolved,
        "review_candidates_total": len(review_candidates),
        "review_candidate_ids": review_candidate_ids,
        "reviewed_ids": reviewed_sorted,
        "reviewed_count": len(reviewed_sorted),
        "pending_review_ids": pending_review_ids,
        "pending_review_count": len(pending_review_ids),
        "manual_patched_cues": manual_patched,
        "reverted_to_original_cues": reverted_orig,
        "kept_aligned_reviewed_cues": kept_aligned_reviewed,
        "review_candidates": review_candidates,
    }
    if warning:
        report["warning"] = warning
    return report


def write_file_atomic(target: Path, content: str, *, overwrite: bool) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    if not overwrite and (target.exists() or target.is_symlink()):
        candidate = target
        n = 2
        while candidate.exists() or candidate.is_symlink():
            candidate = target.with_name(f"{target.stem}_{n}{target.suffix}")
            n += 1
        target = candidate
    tmp = target.parent / f".{target.name}.{os.getpid()}.{time.time_ns()}.tmp"
    try:
        tmp.write_text(content, encoding="utf-8", newline="\n")
        tmp.replace(target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return target


def _try_load_cached_full_result(
    output_json: Path | None,
    output_srt: Path | None,
    *,
    whisper_cache_key: str,
    source_hash: str,
    entries: list[dict],
    overwrite: bool,
) -> dict | None:
    """若相同输入已有有效对齐结果，直接复用（保留已修正时间轴与 reviewed_ids，绝不重复推理覆盖）。"""
    if output_json is None or not output_json.is_file():
        return None
    try:
        data = json.loads(output_json.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("whisper_cache_key") != whisper_cache_key or data.get("source_hash") != source_hash:
        return None
    report = data.get("report")
    timings = data.get("timings")
    if not isinstance(report, dict) or report.get("status") != "aligned":
        return None
    if not isinstance(timings, list) or len(timings) != len(entries):
        return None

    reused_report = dict(report, reused=True, cache_level="full_result", output_json=str(output_json))
    if output_srt is not None:
        target_srt = output_srt.expanduser().resolve()
        expected_entries = [
            {"id": int(t["id"]), "start": float(t["start"]), "end": float(t["end"]), "text": e["text"]}
            for t, e in zip(timings, entries)
        ]
        rendered = render_srt(expected_entries)
        if target_srt.is_file() and target_srt.read_text(encoding="utf-8-sig") == rendered:
            reused_report["output_srt"] = str(target_srt)
        else:
            written = write_file_atomic(target_srt, rendered, overwrite=overwrite)
            reused_report["output_srt"] = str(written)
    return reused_report


def _load_whisper_cache(work_dir: Path, media_key: str, whisper_cache_key: str) -> tuple[Path | None, float, dict | None]:
    """
    校验临时目录缓存：
    - 原片/语种/模型全匹配且 WAV + Whisper JSON 校验通过 -> 两者同时复用；
    - 仅原片匹配（如语种/模型变了）且 WAV 有效 -> 仅复用 WAV，作废旧 JSON；
    - 原片变化 -> 全部失效。
    """
    meta_path = work_dir / "cache_meta.json"
    if not meta_path.is_file():
        return None, 0.0, None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None, 0.0, None
    if not isinstance(meta, dict):
        return None, 0.0, None

    cached_wav = work_dir / "audio_16k.wav"
    wav_ok, wav_dur = is_valid_wav_16k(cached_wav)
    if meta.get("media_key") != media_key or not wav_ok:
        return None, 0.0, None
    if meta.get("wav_size") != cached_wav.stat().st_size:
        return None, 0.0, None

    if meta.get("whisper_cache_key") != whisper_cache_key:
        return cached_wav, wav_dur, None

    cached_json = work_dir / "whisper_out" / f"{cached_wav.stem}.json"
    if not cached_json.is_file() or cached_json.stat().st_size == 0:
        return cached_wav, wav_dur, None
    if meta.get("whisper_json_size") and meta.get("whisper_json_size") != cached_json.stat().st_size:
        return cached_wav, wav_dur, None
    try:
        wdata = json.loads(cached_json.read_text(encoding="utf-8-sig"))
        if isinstance(wdata, dict) and isinstance(wdata.get("segments"), list):
            return cached_wav, wav_dur, wdata
    except (OSError, ValueError):
        pass
    return cached_wav, wav_dur, None


def _save_whisper_cache_meta(
    work_dir: Path,
    *,
    media_key: str,
    whisper_cache_key: str,
    wav_path: Path,
    whisper_json_path: Path,
) -> None:
    meta = {
        "media_key": media_key,
        "whisper_cache_key": whisper_cache_key,
        "wav_size": wav_path.stat().st_size if wav_path.is_file() else 0,
        "whisper_json_size": whisper_json_path.stat().st_size if whisper_json_path.is_file() else 0,
    }
    write_file_atomic(
        work_dir / "cache_meta.json",
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
        overwrite=True,
    )


def align_srt(
    media_path: Path,
    input_srt: Path,
    *,
    output_srt: Path | None = None,
    output_json: Path | None = None,
    temp_dir: Path | None = None,
    language: str | None = None,
    whisper_exe: Path | None = None,
    model: str = DEFAULT_MODEL,
    model_dir: Path | None = None,
    device: str = "cuda",
    compute_type: str = "auto",
    whisper_json: Path | None = None,
    wav_path: Path | None = None,
    overwrite: bool = False,
    force: bool = False,
) -> dict:
    t0 = time.perf_counter()
    media_path = media_path.expanduser().resolve(strict=True)
    input_srt = input_srt.expanduser().resolve(strict=True)
    entries = parse_srt(input_srt)
    source_hash = compute_srt_canonical_hash(entries)
    norm_lang = normalize_lang(language)
    actual_whisper_exe = whisper_exe.expanduser() if whisper_exe is not None else _resolve_default_whisper_exe()
    actual_model_dir = (model_dir.expanduser().resolve() if model_dir else actual_whisper_exe.parent / "_models")
    media_key, whisper_cache_key = build_cache_fingerprints(media_path, norm_lang, model, actual_model_dir)

    # 第 1 级缓存：相同输入直接复用有效对齐结果（不重复推理，不覆盖已修正的时间轴与 reviewed_ids）
    if not force and whisper_json is None:
        cached_full = _try_load_cached_full_result(
            output_json.expanduser().resolve() if output_json is not None else None,
            output_srt,
            whisper_cache_key=whisper_cache_key,
            source_hash=source_hash,
            entries=entries,
            overwrite=overwrite,
        )
        if cached_full is not None:
            return cached_full

    own_temp = False
    if temp_dir is not None:
        work_root = temp_dir.expanduser().resolve()
        work_root.mkdir(parents=True, exist_ok=True)
        work_dir = work_root / "timeline_align"
        work_dir.mkdir(parents=True, exist_ok=True)
    else:
        work_dir = Path(tempfile.mkdtemp(prefix="timeline_align_"))
        own_temp = True

    def make_fallback_rows() -> list[dict]:
        out = []
        for e in entries:
            toks = tokenize_text(e["text"])
            out.append({
                "id": e["id"],
                "text": e["text"],
                "orig_start": e["start"],
                "orig_end": e["end"],
                "start": e["start"],
                "end": e["end"],
                "matched_tokens": 0,
                "total_tokens": len(toks),
                "match_ratio": 0.0,
                "max_en_word_dur": 0.0,
                "max_cjk_char_dur": 0.0,
                "max_internal_gap": 0.0,
                "is_cjk_cue": bool(CJK_CHAR_RE.search(e["text"])),
                "status": "kept_original",
            })
        return out

    try:
        used_wav: Path | None = None
        audio_dur = 0.0
        warning_msg: str | None = None
        actual_dev = device
        actual_ctype = compute_type
        used_alloc_cfg = CT2_ALLOCATOR_CONFIG_DEFAULT
        retry_notes: list[str] = []
        cache_level = "none"
        whisper_data: dict | None = None

        if whisper_json is not None:
            wj = whisper_json.expanduser().resolve(strict=True)
            whisper_data = json.loads(wj.read_text(encoding="utf-8-sig"))
            if wav_path is not None and wav_path.expanduser().is_file():
                used_wav = wav_path.expanduser().resolve()
                audio_dur = wav_duration(used_wav)
            else:
                audio_dur = probe_media_duration(media_path)
            actual_dev = "precomputed"
            actual_ctype = "json"
            cache_level = "external_json"
        else:
            try:
                cached_wav: Path | None = None
                cached_dur = 0.0
                cached_wdata: dict | None = None
                if not force:
                    cached_wav, cached_dur, cached_wdata = _load_whisper_cache(work_dir, media_key, whisper_cache_key)

                if cached_wav is not None and cached_wdata is not None:
                    # 第 2 级缓存命中：仅纠错稿变更时复用 WAV 与 Whisper 词级 JSON 秒级重映射
                    used_wav = cached_wav
                    audio_dur = cached_dur
                    whisper_data = cached_wdata
                    cache_level = "wav_and_whisper_json"
                else:
                    if wav_path is not None and wav_path.expanduser().is_file():
                        used_wav = wav_path.expanduser().resolve()
                        audio_dur = wav_duration(used_wav)
                        cache_level = "external_wav"
                    elif cached_wav is not None:
                        used_wav = cached_wav
                        audio_dur = cached_dur
                        cache_level = "wav_only"
                    else:
                        used_wav = work_dir / "audio_16k.wav"
                        audio_dur = extract_wav_16k(media_path, used_wav)

                    whisper_out_dir = work_dir / "whisper_out"
                    whisper_data, actual_dev, actual_ctype, used_alloc_cfg, retry_notes = run_faster_whisper(
                        used_wav,
                        whisper_out_dir,
                        whisper_exe=actual_whisper_exe,
                        model=model,
                        model_dir=actual_model_dir,
                        language=norm_lang,
                        device=device,
                        compute_type=compute_type,
                    )
                    if used_wav == work_dir / "audio_16k.wav":
                        _save_whisper_cache_meta(
                            work_dir,
                            media_key=media_key,
                            whisper_cache_key=whisper_cache_key,
                            wav_path=used_wav,
                            whisper_json_path=whisper_out_dir / f"{used_wav.stem}.json",
                        )
            except (FileNotFoundError, RuntimeError, OSError, subprocess.TimeoutExpired, ValueError) as exc:
                warning_msg = f"时间轴打磨降级，已保留原时间轴：{exc}"

        if whisper_data is not None:
            wh_tokens = extract_whisper_tokens(whisper_data)
            if not wh_tokens:
                warning_msg = "faster-whisper-xxl 未产出有效词级时间戳，已保留原时间轴。"
                rows = make_fallback_rows()
                trimmed_cues, overlap_resolved = 0, 0
                status = "fallback_kept_original"
            else:
                ai_tokens, cue_ranges = build_ai_tokens(entries)
                if audio_dur <= 0:
                    audio_dur = max(
                        max((w["end"] for w in wh_tokens), default=0.0),
                        max((e["end"] for e in entries), default=0.0),
                    )
                mapping = align_token_sequences(ai_tokens, wh_tokens)
                rows = reconstruct_cue_timings(entries, cue_ranges, wh_tokens, mapping, audio_dur)
                trimmed_cues, overlap_resolved = apply_acoustic_polish(rows, used_wav, audio_dur)
                status = "aligned"
        else:
            rows = make_fallback_rows()
            trimmed_cues, overlap_resolved = 0, 0
            status = "fallback_kept_original"

        elapsed = round(time.perf_counter() - t0, 2)
        engine_info = {
            "engine": "faster-whisper-xxl",
            "model": model,
            "device": actual_dev,
            "compute_type": actual_ctype,
            "ct2_allocator": CT2_CUDA_ALLOCATOR,
            "ct2_allocator_config": used_alloc_cfg,
            "language": norm_lang or (whisper_data.get("language") if isinstance(whisper_data, dict) else None),
            "elapsed_sec": elapsed,
            "reused": False,
            "cache_level": cache_level,
        }
        if retry_notes:
            engine_info["retry_notes"] = retry_notes

        report = summarize_and_flag(
            rows,
            status=status,
            engine_info=engine_info,
            trimmed_cues=trimmed_cues,
            overlap_resolved=overlap_resolved,
            warning=warning_msg,
            reviewed_ids=[],
        )

        written_srt: Path | None = None
        if output_srt is not None or output_json is None:
            target_srt = (
                output_srt.expanduser().resolve()
                if output_srt is not None
                else input_srt.with_name(f"{input_srt.stem}_aligned.srt")
            )
            srt_entries = [{"id": r["id"], "start": r["start"], "end": r["end"], "text": r["text"]} for r in rows]
            written_srt = write_file_atomic(target_srt, render_srt(srt_entries), overwrite=overwrite)
            report["output_srt"] = str(written_srt)

        written_json: Path | None = None
        if output_json is not None:
            target_json = output_json.expanduser().resolve()
            payload = {
                "version": 2,
                "source_srt": str(input_srt),
                "source_hash": source_hash,
                "media": str(media_path),
                "media_key": media_key,
                "whisper_cache_key": whisper_cache_key,
                "engine_info": engine_info,
                "acoustic_trimmed_cues": trimmed_cues,
                "overlap_resolved_count": overlap_resolved,
                "warning": warning_msg,
                "initial_review_candidates": report["review_candidates"],
                "reviewed_ids": [],
                "report": report,
                "timings": [
                    {
                        "id": r["id"],
                        "text": r["text"],
                        "start": r["start"],
                        "end": r["end"],
                        "time": f"{sec_to_srt_time(r['start'])} --> {sec_to_srt_time(r['end'])}",
                        "orig_start": r["orig_start"],
                        "orig_end": r["orig_end"],
                        "shift_start": r["shift_start"],
                        "shift_end": r["shift_end"],
                        "matched_tokens": r["matched_tokens"],
                        "total_tokens": r["total_tokens"],
                        "match_ratio": r["match_ratio"],
                        "max_en_word_dur": r["max_en_word_dur"],
                        "max_cjk_char_dur": r["max_cjk_char_dur"],
                        "max_internal_gap": r["max_internal_gap"],
                        "is_cjk_cue": r["is_cjk_cue"],
                        "status": r["status"],
                    }
                    for r in rows
                ],
            }
            written_json = write_file_atomic(
                target_json,
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                overwrite=True,
            )
            report["output_json"] = str(written_json)

        return report
    finally:
        if own_temp and work_dir.exists():
            shutil.rmtree(work_dir, ignore_errors=True)


def _refresh_json_report(data: dict) -> dict:
    """在 --patch 或 --mark-reviewed 后同步重算统计报告，保持与当前 timings / reviewed_ids 100% 一致。"""
    timings = data.get("timings") or []
    old_report = data.get("report") or {}
    engine_info = data.get("engine_info") or {
        k: old_report[k]
        for k in ("engine", "model", "device", "compute_type", "ct2_allocator",
                  "ct2_allocator_config", "language", "elapsed_sec", "reused", "cache_level", "retry_notes")
        if k in old_report
    }
    initial_candidates = data.get("initial_review_candidates")
    if initial_candidates is None:
        initial_candidates = old_report.get("review_candidates") or []
    reviewed_ids = sorted({int(i) for i in (data.get("reviewed_ids") or [])})
    data["reviewed_ids"] = reviewed_ids

    new_report = summarize_and_flag(
        timings,
        status=str(old_report.get("status") or "aligned"),
        engine_info=engine_info,
        trimmed_cues=int(data.get("acoustic_trimmed_cues", old_report.get("acoustic_trimmed_cues", 0))),
        overlap_resolved=int(data.get("overlap_resolved_count", old_report.get("overlap_resolved_count", 0))),
        warning=data.get("warning", old_report.get("warning")),
        reviewed_ids=reviewed_ids,
        fixed_review_candidates=initial_candidates,
    )
    for k in ("output_srt", "output_json"):
        if k in old_report:
            new_report[k] = old_report[k]
    data["report"] = new_report
    return new_report


def apply_manual_patch(
    patch_file: Path | None,
    *,
    mark_reviewed_ids: list[int] | None = None,
    target_json: Path | None = None,
    target_srt: Path | None = None,
) -> dict:
    """
    主代理复听后的安全修补与复听记录：
    patch_file 为 JSON 数组，每项支持三种操作：
    1. 修改时间轴：{"id": 12, "start": 45.12, "end": 47.80, "reason": "人声开口45.12"}
    2. 保留主代理原轴：{"id": 15, "keep_original": true, "reason": "BGM干扰，保留原轴"}
       （也接受 "action": "keep_original"）
    3. 复听确认候选轴无误：{"id": 18, "keep_aligned": true, "reason": "复听确认准确"}
       （也接受 "action": "keep_aligned"）
    所有处理过的编号自动记入 reviewed_ids，同步更新统计报告，并强校验单调不重叠。
    """
    patches = []
    if patch_file is not None:
        patches = json.loads(patch_file.expanduser().resolve(strict=True).read_text(encoding="utf-8-sig"))
        if not isinstance(patches, list):
            raise ValueError("patch 文件必须是 JSON 数组")

    ops: dict[int, dict] = {}
    for item in patches:
        if not isinstance(item, dict) or "id" not in item:
            raise ValueError("patch 数组每项必须包含 id")
        cid = int(item["id"])
        action = str(item.get("action") or "").strip().lower()
        if item.get("keep_original") is True or action == "keep_original":
            ops[cid] = {"mode": "keep_original", "reason": str(item.get("reason") or "")}
        elif item.get("keep_aligned") is True or action == "keep_aligned":
            ops[cid] = {"mode": "keep_aligned", "reason": str(item.get("reason") or "")}
        else:
            if "start" not in item or "end" not in item:
                raise ValueError(f"修补项 #{cid} 必须提供 start/end，或标明 keep_original/keep_aligned")
            s = round(parse_srt_time(item["start"]), 3)
            e = round(parse_srt_time(item["end"]), 3)
            if e <= s:
                raise ValueError(f"修补项 #{cid} 的结束时间必须大于开始时间")
            ops[cid] = {"mode": "manual_patched", "start": s, "end": e, "reason": str(item.get("reason") or "")}

    extra_reviewed = {int(i) for i in (mark_reviewed_ids or [])}
    if not ops and not extra_reviewed:
        raise ValueError("未提供任何修补项或 --mark-reviewed 编号")

    updated_files: dict[str, str] = {}
    resolved_times: dict[int, tuple[float, float]] = {}
    new_report: dict | None = None

    if target_json is not None:
        jp = target_json.expanduser().resolve(strict=True)
        data = json.loads(jp.read_text(encoding="utf-8-sig"))
        timings = data.get("timings") or []
        by_row = {int(t["id"]): t for t in timings}
        for cid in sorted(set(ops) | extra_reviewed):
            if cid not in by_row:
                raise ValueError(f"aligned_timeline.json 中不存在序号 #{cid}")
        for cid, op in ops.items():
            row = by_row[cid]
            if op["mode"] == "keep_original":
                s = round(float(row["orig_start"]), 3)
                e = round(float(row["orig_end"]), 3)
                row["start"] = s
                row["end"] = e
                row["time"] = f"{sec_to_srt_time(s)} --> {sec_to_srt_time(e)}"
                row["status"] = "reverted_to_original"
                resolved_times[cid] = (s, e)
            elif op["mode"] == "keep_aligned":
                row["status"] = "reviewed_keep_aligned"
                resolved_times[cid] = (float(row["start"]), float(row["end"]))
            else:
                s, e = op["start"], op["end"]
                row["start"] = s
                row["end"] = e
                row["time"] = f"{sec_to_srt_time(s)} --> {sec_to_srt_time(e)}"
                row["status"] = "manual_patched"
                resolved_times[cid] = (s, e)
            if op.get("reason"):
                row["review_reason"] = op["reason"]

        for cid in extra_reviewed:
            if cid not in ops and by_row[cid].get("status") not in ("manual_patched", "reverted_to_original"):
                by_row[cid]["status"] = "reviewed_keep_aligned"

        last_e = 0.0
        for t in timings:
            if float(t["start"]) < last_e - 1e-6 or float(t["end"]) <= float(t["start"]):
                raise ValueError(f"修补后第 #{t['id']} 条存在时间倒序或重叠，请调整相邻时间")
            last_e = float(t["end"])

        reviewed = set(int(i) for i in (data.get("reviewed_ids") or []))
        reviewed.update(ops.keys())
        reviewed.update(extra_reviewed)
        data["reviewed_ids"] = sorted(reviewed)
        new_report = _refresh_json_report(data)
        write_file_atomic(jp, json.dumps(data, ensure_ascii=False, indent=2) + "\n", overwrite=True)
        updated_files["json"] = str(jp)

    if target_srt is not None:
        sp = target_srt.expanduser().resolve(strict=True)
        entries = parse_srt(sp)
        by_ent = {e["id"]: e for e in entries}
        for cid, op in ops.items():
            if cid not in by_ent:
                raise ValueError(f"SRT 中不存在序号 #{cid}")
            if cid in resolved_times:
                s, e = resolved_times[cid]
                by_ent[cid]["start"] = s
                by_ent[cid]["end"] = e
            elif op["mode"] == "manual_patched":
                by_ent[cid]["start"] = op["start"]
                by_ent[cid]["end"] = op["end"]
            elif op["mode"] == "keep_original":
                raise ValueError("使用 keep_original 时必须同时传入 --output-json 以读取原始时间轴")
        last_e = 0.0
        for ent in entries:
            if ent["start"] < last_e - 1e-6 or ent["end"] <= ent["start"]:
                raise ValueError(f"修补后第 #{ent['id']} 条存在时间倒序或重叠，请调整相邻时间")
            last_e = ent["end"]
        write_file_atomic(sp, render_srt(entries), overwrite=True)
        updated_files["srt"] = str(sp)

    if not updated_files:
        raise ValueError("使用 --patch 或 --mark-reviewed 时必须指定 --output-json 和/或 --output-srt")

    result = {
        "status": "patched",
        "patched_ids": sorted(ops.keys()),
        "marked_reviewed_ids": sorted(set(ops.keys()) | extra_reviewed),
        "updated": updated_files,
    }
    if new_report is not None:
        result["reviewed_ids"] = new_report["reviewed_ids"]
        result["pending_review_ids"] = new_report["pending_review_ids"]
        result["pending_review_count"] = new_report["pending_review_count"]
        result["report"] = new_report
    return result


def verify_reviewed(
    target_json: Path,
    *,
    expected_input_srt: Path | None = None,
) -> tuple[bool, dict]:
    """进入下游流程前硬校验：检查 source_hash 一致性以及是否存在遗漏未复听的异常编号。"""
    jp = target_json.expanduser().resolve(strict=True)
    data = json.loads(jp.read_text(encoding="utf-8-sig"))
    report = data.get("report") or {}
    if expected_input_srt is not None:
        cur_entries = parse_srt(expected_input_srt.expanduser().resolve(strict=True))
        cur_hash = compute_srt_canonical_hash(cur_entries)
        if data.get("source_hash") != cur_hash:
            return False, {
                "status": "source_hash_mismatch",
                "message": "当前原语字幕与 aligned_timeline.json 的 source_hash 不一致，请重跑 align（将自动复用 WAV 与 Whisper 缓存）。",
                "expected_hash": cur_hash,
                "actual_hash": data.get("source_hash"),
            }
    if report.get("status") != "aligned":
        return True, {
            "status": "verified_fallback",
            "fallback": True,
            "pending_review_ids": [],
            "reviewed_ids": report.get("reviewed_ids", []),
        }
    pending = [int(i) for i in (report.get("pending_review_ids") or [])]
    reviewed = [int(i) for i in (report.get("reviewed_ids") or [])]
    if pending:
        return False, {
            "status": "review_incomplete",
            "message": f"仍有 {len(pending)} 条异常字幕尚未复听并记录 reviewed_ids，禁止进入下游流程，请补听后用 --patch 或 --mark-reviewed 记录。",
            "pending_review_ids": pending,
            "reviewed_ids": reviewed,
            "review_candidates_total": int(report.get("review_candidates_total", len(pending) + len(reviewed))),
        }
    return True, {
        "status": "verified",
        "pending_review_ids": [],
        "reviewed_ids": reviewed,
        "reviewed_count": len(reviewed),
        "review_candidates_total": int(report.get("review_candidates_total", len(reviewed))),
    }


def _parse_id_list(spec: str | None) -> list[int]:
    if not spec:
        return []
    out: list[int] = []
    for part in re.split(r"[\s,，]+", spec.strip()):
        if not part:
            continue
        if "-" in part:
            lo_s, hi_s = part.split("-", 1)
            lo, hi = int(lo_s), int(hi_s)
            if hi < lo:
                raise ValueError(f"无效编号范围：{part}")
            out.extend(range(lo, hi + 1))
        else:
            out.append(int(part))
    return sorted(set(out))


def main() -> int:
    parser = argparse.ArgumentParser(description="基于 faster-whisper-xxl 的原语 SRT 词级时间轴打磨工具")
    parser.add_argument("media", nargs="?", type=Path, help="源视频或原声音频路径")
    parser.add_argument("input_srt", nargs="?", type=Path, help="已断句、已纠错的原语 SRT 路径")
    parser.add_argument("--output-srt", type=Path, help="输出打磨后的原语 SRT 路径")
    parser.add_argument("--output-json", type=Path, help="输出结构化 aligned_timeline.json 路径")
    parser.add_argument("--temp-dir", type=Path, help="本次任务临时目录（存放临时 16k WAV 与 Whisper JSON 缓存）")
    parser.add_argument("--lang", help="原语代码（如 en、ja、ko；未提供时自动检测）")
    parser.add_argument(
        "--whisper-exe",
        type=Path,
        default=None,
        help="faster-whisper-xxl 可执行文件路径（默认读取环境变量 FASTER_WHISPER_XXL_EXE 或自动探测系统 PATH）",
    )
    parser.add_argument("--model", default=DEFAULT_MODEL, help="本地 Whisper 模型名（默认 large-v2）")
    parser.add_argument("--model-dir", type=Path, help="本地 Whisper 模型目录（默认 exe 同级 _models）")
    parser.add_argument("--device", default="cuda", help="推理设备（默认 cuda）")
    parser.add_argument("--compute-type", default="auto", help="量化精度（默认 auto，保持原有精度）")
    parser.add_argument("--whisper-json", type=Path, help="可选：复用已有 Whisper 词级 JSON（跳过 GPU 推理）")
    parser.add_argument("--wav-path", type=Path, help="可选：复用已有 16k WAV（跳过 FFmpeg 抽取）")
    parser.add_argument("--overwrite", action="store_true", help="显式允许覆盖已存在的 --output-srt")
    parser.add_argument("--force", action="store_true", help="强制忽略缓存重新抽取音频并重跑 Whisper 推理")
    parser.add_argument("--patch", type=Path, help="复听后按 JSON 补丁安全修补时间轴或回退原轴并记录 reviewed_ids")
    parser.add_argument("--mark-reviewed", help="逗号分隔的已复听确认无误的编号（如 3,7,12-15）")
    parser.add_argument("--verify-reviewed", action="store_true", help="进入下游前校验所有异常条目均已复听且 source_hash 一致")
    parser.add_argument("--verify-srt", type=Path, help="配合 --verify-reviewed 校验当前原语 SRT 的 source_hash")
    args = parser.parse_args()

    try:
        if args.verify_reviewed:
            if args.output_json is None:
                parser.error("使用 --verify-reviewed 时必须指定 --output-json")
            expected_srt = args.verify_srt or args.input_srt or args.media
            ok, res = verify_reviewed(args.output_json, expected_input_srt=expected_srt)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if ok else 2

        if args.patch is not None or args.mark_reviewed:
            res = apply_manual_patch(
                args.patch,
                mark_reviewed_ids=_parse_id_list(args.mark_reviewed),
                target_json=args.output_json,
                target_srt=args.output_srt,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

        if args.media is None or args.input_srt is None:
            parser.error("需要提供 media 和 input_srt，或使用 --patch / --mark-reviewed / --verify-reviewed")

        report = align_srt(
            args.media,
            args.input_srt,
            output_srt=args.output_srt,
            output_json=args.output_json,
            temp_dir=args.temp_dir,
            language=args.lang,
            whisper_exe=args.whisper_exe,
            model=args.model,
            model_dir=args.model_dir,
            device=args.device,
            compute_type=args.compute_type,
            whisper_json=args.whisper_json,
            wav_path=args.wav_path,
            overwrite=args.overwrite,
            force=args.force,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
