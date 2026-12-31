#!/usr/bin/env python3
"""
llm-speedtest: Standardized, privacy-first speed test for local LLMs.
Zero external dependencies (Python 3.9+ stdlib only).

Measures prefill (pp) and token generation (tg) speed against an already-running
local OpenAI-compatible inference server (llama.cpp, Strata, vLLM, SGLang,
Ollama, LM Studio, MLX, Project Maya, etc.), prints the full desensitized JSON
payload, and optionally uploads it to https://itbanana.com/api/llm-speedtest/submit.
"""

from __future__ import annotations

import argparse
import getpass
import importlib.util
import concurrent.futures
import contextlib
import csv
import datetime
import gzip
import hashlib
import json
import os
import platform
import re
import socket
import statistics
import struct
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

# 版本号规则（2026-12 起）：修问题、改文字、适配新引擎加最后一位；新功能或测法变化（会影响成绩）加中间一位、最后一位归零；
# 功能和测法稳定后升 1.0.0。同一天的小改动尽量攒成一版。ui.py 的 UI_VERSION 要一起改。
CLIENT_VERSION = "0.4.11"
USER_AGENT = f"llm-speedtest/{CLIENT_VERSION} (+https://github.com/oktothemoon/llm-speedtest)"
SCHEMA_VERSION = 1
SHOW_LAUNCH_MENU = False  # 「终端 / WebUI」启动选单；暂时关闭
SHOW_COMMUNITY_COUNTS = False  # 测速次数、贡献者人数、名次后面的总人数；数据还少，暂时不展示（终端和网页版共用）
DEFAULT_SUBMIT_URL = "https://itbanana.com/api/llm-speedtest/submit"
DEFAULT_STATS_URL = "https://itbanana.com/api/llm-speedtest/stats"

KNOWN_CTX_TIERS = [1024, 32768, 65536, 131072, 262144]
# 默认只测到 128k：64k 夹在 32k 和 128k 之间，256k 一档就占全套约一半时间，都由用户在菜单里选「完整测速」才测
DEFAULT_CTX_STR = "1k,32k,128k"
FULL_CTX_STR = "1k,32k,64k,128k,256k"
# 测试方式菜单选中的长档位，内部估算超过这么久就先问用户要不要继续；估算值不准，不显示给用户
STANDARD_CONFIRM_S = 180.0
EXTENDED_CONFIRM_S = 600.0
CLIENT_ID_RE = re.compile(r"^[0-9a-fA-F-]{16,64}$")
# 与 itbanana.com 后端 LADDER_MIN_GEN_TOKENS 保持一致：生成 token 数低于此值的成绩不计入天梯
LADDER_MIN_GEN_TOKENS = 64
# 单路请求在本地硬件上不可能达到的速度：超过即视为计时无效（服务端缓冲后一次性返回、返回缓存/假数据等）
MAX_PLAUSIBLE_TG_TPS = 3000.0
MAX_PLAUSIBLE_PP_TPS = 500000.0
# 客户端计时下，首个与最后一个 token 的间隔短于该值即视为「所有 token 同时到达」，测不出生成速度
BURST_DECODE_S = 0.002
# 记录不接受 ignore_eos 参数的本机服务（首次 400/422 后自动去掉该参数重试，后续请求不再携带）
_NO_IGNORE_EOS_ENDPOINTS: set = set()
# 不认关闭思考参数（chat_template_kwargs / Ollama think）且因此报错的服务
_NO_CHUNK_TIMINGS_ENDPOINTS: set = set()  # 不接受 timings_per_token 参数的本机服务
_NO_THINK_PARAM_ENDPOINTS: set = set()
# endpoint -> Ollama 原生 API 根地址（None 表示不是 Ollama 或原生接口不可用）
_OLLAMA_NATIVE_ROOTS: Dict[str, Optional[str]] = {}


# ---------------------------------------------------------------------------
# 界面语言：所有面向用户的文案都写成 T("中文", "English")。
# 语言按顺序决定：--lang → 环境变量 LLM_SPEEDTEST_LANG → 上次保存的选择 → 交互询问（默认系统语言）→ 系统语言。
# 只影响终端 / 网页上的提示文字；上传的 JSON 字段与取值不随语言变化。
# ---------------------------------------------------------------------------
LANG = "zh"
LANG_ENV = "LLM_SPEEDTEST_LANG"


def T(zh: str, en: str) -> str:
    """Pick the Chinese or English text for the current UI language."""
    return en if LANG == "en" else zh


def _sep() -> str:
    """List separator for the current language."""
    return T("、", ", ")


def normalize_lang(val: Any) -> Optional[str]:
    s = str(val or "").strip().lower().replace("_", "-")
    if not s:
        return None
    if s.startswith("zh") or s in ("cn", "chinese", "中文", "简体中文"):
        return "zh"
    if s.startswith("en") or s == "english":
        return "en"
    return None


def set_lang(val: Any) -> str:
    global LANG
    LANG = normalize_lang(val) or "zh"
    return LANG


def detect_system_lang() -> str:
    """'zh' when the terminal locale or the OS display language is Chinese, otherwise 'en'."""
    for var in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
        if (os.environ.get(var) or "").lower().startswith("zh"):
            return "zh"
    system = platform.system().lower()
    try:
        if system == "darwin":
            # 终端的 LANG 常是 en_US，即使系统界面是中文；AppleLanguages 才是用户真正选的语言
            out = run_cmd(["defaults", "read", "-g", "AppleLanguages"], timeout=2.0)
            m = re.search(r'\(\s*"?([A-Za-z][A-Za-z-]*)', out or "")
            if m and m.group(1).lower().startswith("zh"):
                return "zh"
        elif system.startswith("win"):
            import ctypes

            lang_id = ctypes.windll.kernel32.GetUserDefaultUILanguage()  # type: ignore[attr-defined]
            if lang_id & 0x3FF == 0x04:  # LANG_CHINESE
                return "zh"
    except Exception:
        pass
    return "en"


def get_lang_path() -> str:
    """The saved language choice lives next to the anonymous client_id."""
    return os.path.join(os.path.dirname(get_client_id_path()), "lang")


def load_saved_lang() -> Optional[str]:
    try:
        with open(get_lang_path(), "r", encoding="utf-8") as f:
            return normalize_lang(f.read())
    except OSError:
        return None


def save_lang(lang: str) -> None:
    path = get_lang_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(lang + "\n")
    except OSError:
        pass


def get_nickname_path() -> str:
    """The last leaderboard name typed on this machine, shared by the terminal and the web UI."""
    return os.path.join(os.path.dirname(get_client_id_path()), "nickname")


def load_saved_nickname() -> Optional[str]:
    try:
        with open(get_nickname_path(), "r", encoding="utf-8") as f:
            return clean_public_text(f.read(), 20)
    except (OSError, UnicodeDecodeError):
        return None


def save_nickname(name: Optional[str]) -> None:
    """Remember the name for next time; an empty name forgets it."""
    path = get_nickname_path()
    name = clean_public_text(name, 20)
    try:
        if not name:
            if os.path.exists(path):
                os.remove(path)
            return
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(name + "\n")
    except OSError:
        pass


def _argv_lang(argv: List[str]) -> Optional[str]:
    for i, a in enumerate(argv):
        if a == "--lang" and i + 1 < len(argv):
            return normalize_lang(argv[i + 1])
        if a.startswith("--lang="):
            return normalize_lang(a.split("=", 1)[1])
    return None


def preferred_lang(argv: List[str]) -> Tuple[str, bool]:
    """(language, chosen). chosen=False means nobody picked one yet and it is only the system default."""
    for val in (_argv_lang(argv), normalize_lang(os.environ.get(LANG_ENV)), load_saved_lang()):
        if val:
            return val, True
    return detect_system_lang(), False


def prompt_lang(default: str) -> str:
    """Ask once which language to use; Enter keeps the detected system language."""
    default_num, default_name = ("2", "English") if default == "en" else ("1", "简体中文")
    print("", file=sys.stderr)
    print("请选择语言 / Select language:", file=sys.stderr)
    print("  1) 简体中文", file=sys.stderr)
    print("  2) English", file=sys.stderr)
    for _ in range(3):
        try:
            ans = input(f"直接回车 = {default_name} / Press Enter for {default_name} [{default_num}]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("", file=sys.stderr)
            return default
        if not ans:
            return default
        if ans == "1":
            return "zh"
        if ans == "2":
            return "en"
        picked = normalize_lang(ans)
        if picked:
            return picked
        print("请输入 1 或 2 / Please enter 1 or 2.", file=sys.stderr)
    return default


def clean_client_id(val: Optional[str]) -> Optional[str]:
    """Validate an anonymous random client_id string (hex/UUID-like, no personal info)."""
    if not val:
        return None
    s = str(val).strip().lower()
    return s if CLIENT_ID_RE.fullmatch(s) else None


def get_client_id_path() -> str:
    """Return local file path for persisting the random anonymous client_id."""
    override = os.environ.get("LLM_SPEEDTEST_CLIENT_ID_FILE")
    if override:
        return os.path.expanduser(override)
    if platform.system().lower().startswith("win"):
        base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), ".config")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "llm-speedtest", "client_id")


def get_or_create_client_id() -> str:
    """Load or create a purely random local anonymous UUIDv4 for hardware-upgrade continuity."""
    path = get_client_id_path()
    try:
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as f:
                existing = clean_client_id(f.read())
            if existing:
                return existing
    except OSError:
        pass

    new_id = str(uuid.uuid4())
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(new_id + "\n")
        if os.name == "posix":
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
    except OSError:
        pass
    return new_id


def parse_ctx_list(ctx_str: Optional[str]) -> List[int]:
    """Parse comma-separated context sizes supporting '1k', '32k', '64k', '128k', '256k', or raw ints.

    Only an omitted value means "all default tiers". Anything that cannot be parsed raises ValueError: falling back
    to the defaults (or dropping the bad part) would silently run a different, possibly very long, benchmark."""
    raw = (ctx_str or "").strip()
    if not raw:
        raw = DEFAULT_CTX_STR
    out: List[int] = []
    bad: List[str] = []
    for part in re.split(r"[,，\s]+", raw):
        s = part.strip().lower()
        if not s:
            continue
        m = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)(k?)", s)
        if not m or (not m.group(2) and "." in s) or float(m.group(1)) <= 0:
            bad.append(part)
            continue
        val = max(64, int(round(float(m.group(1)) * 1024)) if m.group(2) else int(s))
        if val not in out:
            out.append(val)
    if bad or not out:
        shown = _sep().join(f"\"{b}\"" for b in bad) or f"\"{raw}\""
        raise ValueError(T(
            f"上下文档位无法识别：{shown}。请用逗号分隔的数字，可带 k，例如 --ctx 1k,32k 或 --ctx 8192；"
            f"不填则测默认档位（{DEFAULT_CTX_STR}）。",
            f"Unrecognized context size: {shown}. Use comma-separated numbers with an optional k suffix, e.g. "
            f"--ctx 1k,32k or --ctx 8192; omit it to test the default tiers ({DEFAULT_CTX_STR}).",
        ))
    return out


def format_ctx_label(tokens: int) -> str:
    # 实际输入会因分词差异、贴近服务上限时的缩减而偏离档位 5% 以上；相邻档位相差一倍，放宽到 10% 不会混档
    for tier in KNOWN_CTX_TIERS:
        if abs(tokens - tier) / float(tier) <= 0.10:
            return f"{tier // 1024}k"
    if tokens >= 1024 and tokens % 1024 == 0:
        return f"{tokens // 1024}k"
    if tokens >= 1000:
        k = tokens / 1024.0
        if abs(k - round(k)) < 0.08 and round(k) >= 1:
            return f"{int(round(k))}k"
    return str(tokens)


def effective_runs_for_ctx(ctx_prompt: int, base_runs: int, pro: bool = False) -> int:
    """Repeat short contexts only: at long contexts nearly all the time goes into re-reading the prompt."""
    base = max(1, int(base_runs or 1))
    if ctx_prompt >= 65536:
        return 1
    if ctx_prompt >= 16384:
        return min(base, 3) if pro else 1
    return base


def timeout_for_ctx(ctx_prompt: int) -> float:
    if ctx_prompt >= 131072:
        return 900.0
    if ctx_prompt >= 65536:
        return 600.0
    if ctx_prompt >= 16384:
        return 420.0
    return 300.0


def normalize_kv_cache(val: Optional[str]) -> Optional[str]:
    """Normalize KV cache quantization label (e.g. f16, bf16, fp8, int8, q8_0, q4_0, int4)."""
    if not val:
        return None
    s = re.sub(r"\s+", "", str(val).strip().lower())
    if not s:
        return None
    aliases = {
        "fp16": "f16",
        "float16": "f16",
        "f16": "f16",
        "bf16": "bf16",
        "bfloat16": "bf16",
        "fp8": "fp8",
        "f8": "fp8",
        "fp8_e4m3": "fp8",
        "fp8_e5m2": "fp8",
        "int8": "int8",
        "q8": "q8_0",
        "q8_0": "q8_0",
        "q80": "q8_0",
        "q4": "q4_0",
        "q4_0": "q4_0",
        "q40": "q4_0",
        "q4_1": "q4_1",
        "int4": "int4",
        "q5_0": "q5_0",
        "q5_1": "q5_1",
        "f32": "f32",
    }
    if s in aliases:
        return aliases[s]
    # Support asymmetric K/V notation like q8_0/q4_0
    if "/" in s:
        parts = [aliases.get(p, p) for p in s.split("/", 1)]
        return "/".join(parts)[:24]
    return s[:24]

_ANSI_ENABLED: Optional[bool] = None


def configure_console() -> None:
    """Ensure UTF-8 output, readline line-editing on POSIX, and ANSI color support."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    if os.name != "nt":
        try:
            import readline  # noqa: F401 - enables arrow/delete keys in input() on Linux/macOS
        except Exception:
            pass


def _supports_color() -> bool:
    global _ANSI_ENABLED
    if _ANSI_ENABLED is not None:
        return _ANSI_ENABLED
    if os.environ.get("NO_COLOR") is not None or os.environ.get("TERM") == "dumb":
        _ANSI_ENABLED = False
        return False
    if not sys.stderr.isatty():
        _ANSI_ENABLED = False
        return False
    if os.name == "nt":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetStdHandle(-12)  # STD_ERROR_HANDLE
            mode = ctypes.c_uint32()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                # ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
                if kernel32.SetConsoleMode(handle, mode.value | 0x0004):
                    _ANSI_ENABLED = True
                    return True
        except Exception:
            pass
        _ANSI_ENABLED = bool(os.environ.get("WT_SESSION") or os.environ.get("ANSICON"))
        return _ANSI_ENABLED
    _ANSI_ENABLED = True
    return True


_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z~]")


def strip_ansi(text: str) -> str:
    """Remove terminal color codes (for log lines shown in the WebUI)."""
    return _ANSI_RE.sub("", str(text))


def _c(text: str, code: str) -> str:
    if not _supports_color():
        return text
    return f"\033[{code}m{text}\033[0m"


class _Spinner:
    """命令行“正在测速”动画：后台线程在 stderr 同一行刷新转圈和已等待秒数，结束时擦掉这一行。

    仅在 stderr 是终端时生效（重定向到文件或被 WebUI 调用时什么也不做），不影响任何测速计时。
    """

    FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
    FRAMES_ASCII = "|/-\\"

    def __init__(self, text: str, enabled: bool = True) -> None:
        self.text = text
        self.enabled = bool(enabled) and _spinner_supported()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._width = 0

    def _line(self, frame: str, tick: int, elapsed: str) -> str:
        return f"   {frame} {self.text} · {T('已等待', 'waited')} {elapsed}"

    def _run(self) -> None:
        frames = self.FRAMES if (os.name != "nt" or os.environ.get("WT_SESSION")) else self.FRAMES_ASCII
        t0 = time.monotonic()
        i = 0
        while not self._stop.is_set():
            secs = int(time.monotonic() - t0)
            elapsed = f"{secs // 60}:{secs % 60:02d}" if secs >= 60 else f"{secs}s"
            line = self._line(_c(frames[i % len(frames)], "36"), i, elapsed)
            pad = max(0, self._width - _display_width(line))
            self._width = _display_width(line)
            try:
                sys.stderr.write("\r" + line + " " * pad)
                sys.stderr.flush()
            except Exception:
                return
            i += 1
            self._stop.wait(0.1)

    def __enter__(self) -> "_Spinner":
        if self.enabled:
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        if not self._thread:
            return
        self._stop.set()
        self._thread.join()
        try:
            sys.stderr.write("\r" + " " * self._width + "\r")
            sys.stderr.flush()
        except Exception:
            pass


def progress_bar(frac: float, width: int = 20, tick: Optional[int] = None) -> str:
    """Fixed-width bar. tick animates a block over the empty part, for phases whose progress is unknown."""
    full, empty, moving = ("█", "░", "▒") if (os.name != "nt" or os.environ.get("WT_SESSION")) else ("#", "-", "=")
    filled = int(width * max(0.0, min(1.0, frac)))
    cells = [full] * filled + [empty] * (width - filled)
    if tick is not None and filled < width:
        for k in range(min(3, width - filled)):
            cells[filled + (tick + k) % (width - filled)] = moving
    return "".join(cells)


def new_progress(plan: Optional[List[str]] = None) -> Dict[str, Any]:
    """Live state of a benchmark, read by the terminal bar and the web page.

    Plan labels are for display only. Current and completed items use zero-based row IDs."""
    return {"plan": list(plan or []), "done": [], "failed": [], "current": 0 if plan else None,
            "label": None, "phase": None, "run": 0, "runs": 0, "frac": 0.0, "live_tps": None,
            # 实测 token 数 ÷ 流式估算数，文字题和代码题分开记；用来校准下一轮的实时速度
            "token_scale": {"prose": 1.0, "code": 1.0}}


def start_progress_item(state: Dict[str, Any], row: int, runs: int) -> None:
    state.update(current=row, label=state["plan"][row], phase="read", live_tps=None, run=1, runs=runs, frac=0.0)


def progress_item(state: Dict[str, Any]) -> str:
    row = state["current"]
    if row is None:
        return ""
    n, total = row + 1, len(state["plan"])
    return T(f"第 {n}/{total} 项 ", f"Test {n}/{total} ")


class _TierBar(_Spinner):
    """Live bar of one test. Reading the prompt reports no progress, so the empty part is only animated;
    the bar fills with finished runs and with the text generated in the current run."""

    def __init__(self, state: Dict[str, Any], enabled: bool = True) -> None:
        super().__init__("", enabled)
        self.state = state
        self.bar_width = max(6, min(20, _terminal_columns(80) - 56))

    def _line(self, frame: str, tick: int, elapsed: str) -> str:
        s = self.state
        reading = s["phase"] == "read"
        phase = T("读题中", "reading") if reading else T("生成中", "generating")
        bar = _c(progress_bar(s["frac"], self.bar_width, tick if reading else None), "36")
        runs = T(f"第 {s['run']}/{s['runs']} 轮", f"run {s['run']}/{s['runs']}")
        return f"   {frame} {progress_item(s)}[{s['label']}] {bar} {runs} · {phase} {elapsed}"


def _spinner_supported() -> bool:
    try:
        return sys.stderr.isatty() and os.environ.get("TERM") != "dumb"
    except Exception:
        return False


def _terminal_columns(default: int = 120) -> int:
    """Width of the terminal the card is printed to (stderr first, since stdout may be redirected)."""
    for stream in (sys.stderr, sys.stdout):
        try:
            return max(40, os.get_terminal_size(stream.fileno()).columns)
        except (OSError, ValueError, AttributeError):
            continue
    try:
        return max(40, int(os.environ.get("COLUMNS", default)))
    except ValueError:
        return default


_BREAK_AFTER = set(" ·，、|；：）)")


def _wrap_display(line: str, width: int, indent: str = "     ") -> List[str]:
    """Wrap a line (may contain ANSI colors, CJK) so each piece fits in `width` display columns.

    Prefers breaking after a space / "·" / "，" in the second half of the line; continuation
    lines are prefixed with `indent`.
    """
    if width <= 10 or _display_width(line) <= width:
        return [line]
    tokens = re.findall(r"\x1b\[[0-9;?]*[A-Za-z~]|.", line, flags=re.S)
    out: List[str] = []
    cur: List[str] = []
    cur_w = 0
    last_break = -1  # index in cur after which we may break
    prefix = ""
    prefix_w = 0
    for tok in tokens:
        if tok.startswith("\x1b"):
            cur.append(tok)
            continue
        w = 0 if unicodedata.combining(tok) else (2 if unicodedata.east_asian_width(tok) in ("W", "F") else 1)
        if cur_w + w > width - prefix_w and cur:
            if last_break >= 0 and _display_width("".join(cur[: last_break + 1])) >= (width - prefix_w) // 2:
                head, rest = cur[: last_break + 1], cur[last_break + 1 :]
            else:
                head, rest = cur, []
            out.append(prefix + "".join(head).rstrip())
            prefix, prefix_w = indent, _display_width(indent)
            # 续行开头不留空格
            while rest and rest[0] == " ":
                rest.pop(0)
            cur, cur_w, last_break = rest, _display_width("".join(rest)), -1
            for i, t in enumerate(cur):
                if t in _BREAK_AFTER:
                    last_break = i
        cur.append(tok)
        cur_w += w
        if tok in _BREAK_AFTER:
            last_break = len(cur) - 1
    if cur:
        out.append(prefix + "".join(cur).rstrip())
    return out


def _display_width(text: str) -> int:
    """Return terminal display column width (ANSI-stripped, East Asian Wide/Fullwidth = 2)."""
    plain = _ANSI_RE.sub("", text)
    width = 0
    for ch in plain:
        if unicodedata.combining(ch):
            continue
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def clean_public_text(val: Optional[str], max_chars: int) -> Optional[str]:
    if not val:
        return None
    s = re.sub(r"\x1b\[[0-9;?]*[A-Za-z~]", "", str(val))
    s = re.sub(r"[\x00-\x1f\x7f]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if not s:
        return None
    return s[:max_chars]

UNIFIED_IDS = {
    "m5ultra", "m5ultra64", "m5max40", "m5max32", "m5pro", "m6", "m5",
    "m3ultra", "m4max", "m4max32", "m4pro", "m4", "m3max40", "m3max30", "m3pro", "m3",
    "m2ultra", "m2max", "m2pro", "m2", "m1ultra", "m1max", "m1pro", "m1", "aimax395", "aimax388", "radeon780m", "dgxspark",
}

HW_ID_LABELS = {
    "rtx5090": "RTX 5090", "rtx5090d-v2": "RTX 5090 D v2", "rtx5090-laptop": "RTX 5090 Laptop", "rtx5080": "RTX 5080", "rtx5070ti": "RTX 5070 Ti", "rtx5070": "RTX 5070",
    "rtx5060ti16": "RTX 5060 Ti 16GB", "rtx5060ti8": "RTX 5060 Ti 8GB", "rtx5060": "RTX 5060",
    "rtx4090": "RTX 4090", "rtx4090-48": "RTX 4090 48GB",
    "rtx4080s": "RTX 4080 Super", "rtx4080s-32": "RTX 4080 Super 32GB",
    "rtx4070tis": "RTX 4070 Ti Super", "rtx4070ti": "RTX 4070 Ti", "rtx4070s": "RTX 4070 Super", "rtx4070": "RTX 4070",
    "rtx4060ti16": "RTX 4060 Ti 16GB",
    "rtx3090": "RTX 3090", "rtx3080-20": "RTX 3080 20GB", "rtx3080ti": "RTX 3080 Ti", "rtx3060": "RTX 3060 12GB",
    "rtx2080ti-22": "RTX 2080 Ti 22GB",
    "rtxpro6000": "RTX PRO 6000 Blackwell", "rtxpro6000d": "RTX PRO 6000D", "rtxpro5500": "RTX PRO 5500 Blackwell", "rtxpro5000-72": "RTX PRO 5000 Blackwell 72GB",
    "rtxpro5000": "RTX PRO 5000 Blackwell 48GB", "rtxpro4500": "RTX PRO 4500 Blackwell", "rtxpro4000": "RTX PRO 4000 Blackwell",
    "v100-16": "Tesla V100 16GB", "v100-32": "Tesla V100 32GB", "t10": "Tesla T10 16GB",
    "rx7900xtx": "RX 7900 XTX", "rx7900xt": "RX 7900 XT", "r9700": "Radeon AI PRO R9700",
    "rx9070xt": "RX 9070 XT", "rx9070": "RX 9070", "rx9060xt16": "RX 9060 XT 16GB",
    "w7900": "Radeon PRO W7900", "w7800-48": "Radeon PRO W7800 48GB", "mi50": "Instinct MI50 16GB",
    "arcprob70": "Arc Pro B70", "arcprob65": "Arc Pro B65", "arcprob60": "Arc Pro B60", "arcb580": "Arc B580", "arca770": "Arc A770 16GB",
    "m5ultra": "Apple M5 Ultra (80-core GPU)", "m5ultra64": "Apple M5 Ultra (64-core GPU)",
    "m5max40": "Apple M5 Max (40-core GPU)", "m5max32": "Apple M5 Max (32-core GPU)",
    "m5pro": "Apple M5 Pro", "m6": "Apple M6", "m5": "Apple M5",
    "m3ultra": "Apple M3 Ultra", "m4max": "Apple M4 Max (40-core GPU)", "m4max32": "Apple M4 Max (32-core GPU)",
    "m4pro": "Apple M4 Pro", "m4": "Apple M4",
    "m3max40": "Apple M3 Max (40-core GPU)", "m3max30": "Apple M3 Max (30-core GPU)", "m3pro": "Apple M3 Pro", "m3": "Apple M3",
    "m2ultra": "Apple M2 Ultra", "m2max": "Apple M2 Max", "m2pro": "Apple M2 Pro", "m2": "Apple M2",
    "m1ultra": "Apple M1 Ultra", "m1max": "Apple M1 Max", "m1pro": "Apple M1 Pro", "m1": "Apple M1",
    "aimax395": "AMD Ryzen AI Max+ 395", "aimax388": "AMD Ryzen AI Max+ 388", "radeon780m": "AMD Radeon 780M", "dgxspark": "NVIDIA DGX Spark",
    # 与站点硬件库 catalog/gpus.json 同步补齐
    "rtx4080": "RTX 4080",
    "rtx4060ti8": "RTX 4060 Ti 8GB",
    "rtx4060": "RTX 4060",
    "rtx3090ti": "RTX 3090 Ti",
    "rtx3080-12": "RTX 3080 12GB",
    "rtx3080": "RTX 3080 10GB",
    "rtx3070ti": "RTX 3070 Ti",
    "rtx3070": "RTX 3070",
    "rtx3060ti": "RTX 3060 Ti",
    "rtx2080ti": "RTX 2080 Ti",
    "titanrtx": "TITAN RTX",
    "rtx6000ada": "RTX 6000 Ada",
    "rtx5000ada": "RTX 5000 Ada",
    "rtx4500ada": "RTX 4500 Ada",
    "rtx4000ada": "RTX 4000 Ada",
    "rtxa6000": "RTX A6000",
    "rtxa5000": "RTX A5000",
    "rtxa4000": "RTX A4000",
    "h200": "H200",
    "h100": "H100 SXM",
    "h100-pcie": "H100 PCIe",
    "h20": "H20",
    "a100-80": "A100 80GB",
    "a100-40": "A100 40GB",
    "a800-80": "A800 80GB",
    "l40s": "L40S",
    "l40": "L40",
    "l20": "L20",
    "a40": "A40",
    "a30": "A30",
    "a10": "A10",
    "l4": "L4",
    "t4": "Tesla T4",
    "p100-16": "Tesla P100 16GB",
    "p40": "Tesla P40",
    "rx7900gre": "RX 7900 GRE",
    "rx7800xt": "RX 7800 XT",
    "rx7600xt": "RX 7600 XT 16GB",
    "rx6900xt": "RX 6900 XT",
    "rx6800xt": "RX 6800 XT",
    "rx6800": "RX 6800",
    "w7800": "Radeon PRO W7800",
    "mi100": "Instinct MI100",
}

HW_DEFAULT_VRAM = {
    "rtx5090": 32, "rtx5090d-v2": 24, "rtx5090-laptop": 24, "rtx5080": 16, "rtx5070ti": 16, "rtx5070": 12, "rtx5060ti16": 16, "rtx5060ti8": 8, "rtx5060": 8,
    "rtx4090": 24, "rtx4090-48": 48, "rtx4080s": 16, "rtx4080s-32": 32,
    "rtx4070tis": 16, "rtx4070ti": 12, "rtx4070s": 12, "rtx4070": 12, "rtx4060ti16": 16,
    "rtx3090": 24, "rtx3080-20": 20, "rtx3080ti": 12, "rtx3060": 12, "rtx2080ti-22": 22,
    "rtxpro6000": 96, "rtxpro6000d": 84, "rtxpro5500": 84, "rtxpro5000-72": 72, "rtxpro5000": 48, "rtxpro4500": 32, "rtxpro4000": 24,
    "v100-16": 16, "v100-32": 32, "t10": 16,
    "rx7900xtx": 24, "rx7900xt": 20, "r9700": 32, "rx9070xt": 16, "rx9070": 16, "rx9060xt16": 16,
    "w7900": 48, "w7800-48": 48, "mi50": 16,
    "arcprob70": 32, "arcprob65": 32, "arcprob60": 24, "arcb580": 12, "arca770": 16,
    # 与站点硬件库 catalog/gpus.json 同步补齐
    "rtx4080": 16,
    "rtx4060ti8": 8,
    "rtx4060": 8,
    "rtx3090ti": 24,
    "rtx3080-12": 12,
    "rtx3080": 10,
    "rtx3070ti": 8,
    "rtx3070": 8,
    "rtx3060ti": 8,
    "rtx2080ti": 11,
    "titanrtx": 24,
    "rtx6000ada": 48,
    "rtx5000ada": 32,
    "rtx4500ada": 24,
    "rtx4000ada": 20,
    "rtxa6000": 48,
    "rtxa5000": 24,
    "rtxa4000": 16,
    "h200": 141,
    "h100": 80,
    "h100-pcie": 80,
    "h20": 96,
    "a100-80": 80,
    "a100-40": 40,
    "a800-80": 80,
    "l40s": 48,
    "l40": 48,
    "l20": 48,
    "a40": 48,
    "a30": 24,
    "a10": 24,
    "l4": 24,
    "t4": 16,
    "p100-16": 16,
    "p40": 24,
    "rx7900gre": 16,
    "rx7800xt": 16,
    "rx7600xt": 16,
    "rx6900xt": 16,
    "rx6800xt": 16,
    "rx6800": 16,
    "w7800": 32,
    "mi100": 32,
}


# 识别不到量化时给用户选的常见量化（按引擎分组，见下面 ENGINES 表的 quants）
_GGUF_QUANT_CHOICES = ("Q4_K_M", "UD-Q4_K_XL", "IQ4_XS", "Q5_K_M", "Q6_K", "Q8_0", "UD-IQ3_XXS", "UD-Q2_K_XL", "F16")
_GSQ_QUANT_CHOICES = ("GSQ-RCO IQ3_S", "GSQ-RCO IQ3_XXS", "GSQ-RCO IQ2_XS", "GSQ-RCO Q2_0", "GSQ-RCO Q3_K_XXS",
                      "GSQ-RCO Q3_K", "GSQ-RCO Q3_K_XL", "GSQ-RCO Q4_K_S")
_SAFETENSORS_QUANT_CHOICES = ("FP8", "NVFP4", "MXFP4", "AWQ", "GPTQ", "NF4", "INT8", "BF16")
_MLX_QUANT_CHOICES = ("4bit", "5bit", "6bit", "8bit", "BF16")

# 支持的推理引擎，一行一个；顺序就是网页下拉和 --engine 帮助里的顺序。
#   id      上传到天梯图的 engine 取值（服务端认这些值，新增前先确认服务端已支持）
#   zh / en 网页下拉里的显示名
#   mtp     默认开启或常用投机解码（MTP / DFlash2 等）、开关对成绩影响极大：必须记下开没开，天梯图才能分开排
#   quants  识别不到量化时给用户选的常见量化；没有就用通用列表
# 加新引擎：在这里加一行；再在 infer_engine_from_text 里加识别正则（注意顺序），
# 在 BUILTIN_PROBE_RULES / probe-rules.json 里加它自报身份、版本、量化的接口。
ENGINES: Tuple[Dict[str, Any], ...] = (
    {"id": "strata", "zh": "Strata", "en": "Strata", "mtp": True, "quants": _GSQ_QUANT_CHOICES},
    {"id": "basalt", "zh": "Basalt（Strata 的 50 系分叉）", "en": "Basalt (Strata fork for RTX 50)", "mtp": True,
     "quants": _GSQ_QUANT_CHOICES},
    {"id": "llamacpp", "zh": "llama.cpp / Ollama / LM Studio", "en": "llama.cpp / Ollama / LM Studio",
     "quants": _GGUF_QUANT_CHOICES},
    {"id": "vllm", "zh": "vLLM", "en": "vLLM", "quants": _SAFETENSORS_QUANT_CHOICES},
    {"id": "sglang", "zh": "SGLang", "en": "SGLang", "quants": _SAFETENSORS_QUANT_CHOICES},
    {"id": "mlx", "zh": "MLX / oMLX / mlx-serve / Ollama（MLX）", "en": "MLX / oMLX / mlx-serve / Ollama (MLX)",
     "quants": _MLX_QUANT_CHOICES},
    {"id": "splash", "zh": "Splash（Apple 芯片）", "en": "Splash (Apple silicon)"},
    {"id": "radiance", "zh": "Radiance（AMD 显卡）", "en": "Radiance (AMD GPUs)",
     "quants": ("IQ4R-V4", "IQ4R-S-V4", "IQ6R-L", "IQ8R", "W4NL64-I8", "EXL3-V3")},
    {"id": "maya", "zh": "Project Maya", "en": "Project Maya", "mtp": True,
     "quants": ("Maya-XS", "Maya-S24", "Maya-M", "Maya-L")},
    {"id": "avalon", "zh": "Avalon（llama.cpp 分叉，MoE 专家放内存）", "en": "Avalon (llama.cpp fork, MoE experts in RAM)",
     "mtp": True, "quants": ("IQ3_KS", "IQ4_K")},
    {"id": "ninfer", "zh": "NInfer（NVIDIA 显卡）", "en": "NInfer (NVIDIA GPUs)", "mtp": True},
    {"id": "seppia", "zh": "Seppia（NVIDIA 显卡）", "en": "Seppia (NVIDIA GPUs)", "mtp": True},
    {"id": "halocline", "zh": "Halocline（RTX 40 系）", "en": "Halocline (RTX 40 series)", "mtp": True},
    {"id": "xolotl", "zh": "Xolotl（Strata 分叉）", "en": "Xolotl (Strata fork)", "mtp": True, "quants": _GSQ_QUANT_CHOICES},
    {"id": "qwen4_fast", "zh": "qwen4_fast（Qwen4-35B-A3B 专用）", "en": "qwen4_fast (Qwen4-35B-A3B only)", "mtp": True,
     "quants": ("IQ3_XXS", "UD-IQ4_XS", "NVFP4")},
    {"id": "gufo", "zh": "Gufo（AMD Strix Halo）", "en": "Gufo (AMD Strix Halo)", "mtp": True, "quants": _GGUF_QUANT_CHOICES},
    {"id": "halogen", "zh": "Halogen（AMD Strix Halo）", "en": "Halogen (AMD Strix Halo)", "mtp": True},
    {"id": "loom", "zh": "Loom（AMD 官方）", "en": "Loom (by AMD)", "mtp": True, "quants": _GGUF_QUANT_CHOICES},
    {"id": "crimson", "zh": "Crimson（AMD 显卡，原 AMD-Engine）", "en": "Crimson (AMD GPUs, formerly AMD-Engine)", "mtp": True,
     "quants": ("UD-IQ4_XS", "IQ4_XS")},
    {"id": "saber", "zh": "Saber（AMD R9700）", "en": "Saber (AMD R9700)", "mtp": True, "quants": ("FITQ", "EXL3-V2")},
    {"id": "bline", "zh": "B-Line（Intel Arc 显卡）", "en": "B-Line (Intel Arc GPUs)", "mtp": True,
     "quants": ("INT4", "INT8", "MXFP4")},
    {"id": "ds4", "zh": "ds4（DwarfStar）", "en": "ds4 (DwarfStar)", "mtp": True,
     "quants": ("Q4_K", "IQ2_XXS", "Q2_K", "MXFP4", "BF16")},
    {"id": "freetoken", "zh": "FreeToken（NVIDIA 显卡，MoE 专家放内存）", "en": "FreeToken (NVIDIA GPUs, MoE experts in RAM)",
     "mtp": True, "quants": _SAFETENSORS_QUANT_CHOICES},
    {"id": "colibri", "zh": "colibri（MoE 专家放内存 / 硬盘）", "en": "colibri (MoE experts in RAM / on disk)", "mtp": True,
     "quants": ("UD-Q4_K_XL", "UD-IQ3_XXS", "UD-IQ2_XXS", "UD-IQ2_XS", "INT4", "INT8")},
    {"id": "mtplx", "zh": "MTPLX（Apple 芯片）", "en": "MTPLX (Apple silicon)", "mtp": True, "quants": _MLX_QUANT_CHOICES},
)


def engine_options() -> List[Dict[str, Any]]:
    """The engine list for the web page's dropdown: id, labels in both languages and whether drafting matters."""
    return [{"id": e["id"], "zh": e["zh"], "en": e["en"], "mtp": bool(e.get("mtp"))} for e in ENGINES]


def infer_engine_from_text(text: str) -> Optional[str]:
    low = (text or "").lower()
    # Xolotl 和 Halocline 都带着 Strata 系的代码和接口，名字里可能同时出现 strata，必须先判断
    if re.search(r"\bxolotl\b", low):
        return "xolotl"
    # Halocline 的服务自称 "halo" / "halo 0.3.1"；只在整段文字就是它时才算，免得把 "Strix Halo" 硬件当成引擎
    if re.search(r"\bhalocline\b|^\s*halo(?:\s+v?\d\S*)?\s*$", low):
        return "halocline"
    if re.search(r"\bninfer\b", low):
        return "ninfer"
    if re.search(r"\bseppia\b", low):
        return "seppia"
    # qwen4_fast 的可执行文件叫 qwen4_fast / qwen4_fast_iq / qwen4_fast_metal
    if re.search(r"(?<![a-z0-9])qwen4[_-]fast(?:_(?:iq|metal))?(?![a-z0-9])", low):
        return "qwen4_fast"
    # Basalt 是 Strata 的 Blackwell 专用分叉，名字/日志里可能同时出现 strata，必须先判断
    if re.search(r"\bbasalt\b", low):
        return "basalt"
    if re.search(r"\bstrata\b", low):
        return "strata"
    # 以下几个也模仿 llama-server 或 vLLM 的接口，名字要在 llama.cpp / vLLM 之前判断
    if re.search(r"\bgufo\b", low):
        return "gufo"
    if re.search(r"\bhalogen\b", low):
        return "halogen"
    if re.search(r"\bloom(?:-serve)?\b", low):
        return "loom"
    if re.search(r"\bcrimson\b|\bamd[-_]engine\b", low):
        return "crimson"
    if re.search(r"\bsaber\b", low):
        return "saber"
    # B-Line 的服务自称 xenithium
    if re.search(r"\bxenithium\b|\bb-?line\b", low):
        return "bline"
    # ds4 也常是 DeepSeek V4 的简称（如 ds4-flash），只认 ds4.c / ds4-server，或整段文字就是 ds4
    if re.search(r"\bds4(?:\.c|-server)(?![a-z0-9])|\bdwarfstar\b|^\s*ds4\s*$", low):
        return "ds4"
    if re.search(r"\bfreetoken\b", low):
        return "freetoken"
    if re.search(r"\bcolibri\b", low):
        return "colibri"
    if re.search(r"\bmtplx\b", low):
        return "mtplx"
    # Radiance（AMD 专用引擎）也提供 llama-server 兼容接口，必须排在 llama.cpp 之前
    if re.search(r"\bradiance\b", low):
        return "radiance"
    # Avalon（freriadoc/Avalon）是 llama.cpp 的分叉，进程名仍是 llama-server，必须排在 llama.cpp 之前
    if re.search(r"\bavalon\b", low):
        return "avalon"
    # Jan 和它的分叉 Atomic Chat 内置 llama.cpp
    if re.search(r"\b(?:llama\.?cpp|llamacpp|llama[-_]?server|ik[-_]?llama|ollama|lm\s*studio|koboldcpp|atomic[\s_-]*chat)\b", low):
        return "llamacpp"
    if re.search(r"\bvllm\b", low):
        return "vllm"
    if re.search(r"\bsglang\b", low):
        return "sglang"
    if re.search(r"\b(?:mlx|omlx|mlx-serve)\b", low):
        return "mlx"
    # Unsloth Studio / Desktop 跑 GGUF 用的是自带的 llama.cpp（MLX 已在上一条认出）；只写 unsloth 指的是 UD 量化，不算引擎
    if re.search(r"\bunsloth[\s_-]*(?:studio|desktop|ui\s+backend)\b", low):
        return "llamacpp"
    if re.search(r"\bsplash\b", low):
        return "splash"
    if re.search(r"\bmaya\b", low):
        return "maya"
    return None


def _detect_local_process_engine(port: Optional[int]) -> Optional[str]:
    """Best-effort engine detection from local listening process name ONLY (no paths/args)."""
    os_name = normalize_os()
    if port:
        if os_name == "linux":
            ss_out = run_cmd(["ss", "-tlnp"], timeout=2.0)
            for line in ss_out.splitlines():
                if f":{port} " in line or f":{port}\t" in line:
                    names = re.findall(r'\(\("([^"]+)"', line)
                    for nm in names:
                        eng = infer_engine_from_text(nm)
                        if eng:
                            return eng
        elif os_name == "macos":
            lsof_out = run_cmd(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN"], timeout=2.0)
            for line in lsof_out.splitlines()[1:]:
                parts = line.split()
                if parts:
                    eng = infer_engine_from_text(parts[0])
                    if eng:
                        return eng
        elif os_name == "windows":
            ps = run_cmd([
                "powershell", "-NoProfile", "-Command",
                f"(Get-NetTCPConnection -LocalPort {int(port)} -State Listen -ErrorAction SilentlyContinue | "
                f"Select-Object -First 1 -ExpandProperty OwningProcess) | "
                f"ForEach-Object {{ (Get-Process -Id $_ -ErrorAction SilentlyContinue).ProcessName }}",
            ], timeout=3.0)
            eng = infer_engine_from_text(ps)
            if eng:
                return eng
    return None


# Avalon 跑普通 GGUF、又没开 --metrics 时，接口和 llama.cpp 一模一样，只剩程序所在的源码目录（默认 ~/Avalon）能区分。
# 只看紧挨着 build/bin 的那一层目录：用户名或模型目录里有 avalon 不算
_AVALON_BINARY_RE = re.compile(
    r"(?:^|[\\/])avalon(?![a-z0-9])[^\\/]*[\\/](?:build[^\\/]*[\\/])?(?:bin[\\/])?(?:release[\\/])?llama-server(?:\.exe)?(?: \(deleted\))?$",
    re.IGNORECASE)


def _listening_executables(port: Optional[int]) -> List[str]:
    """Full paths of the programs listening on this port. Looked at in memory only, never kept or uploaded."""
    if not port:
        return []
    os_name = normalize_os()
    if os_name == "windows":
        out = run_cmd([
            "powershell", "-NoProfile", "-Command",
            "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
            f"Get-NetTCPConnection -LocalPort {int(port)} -State Listen -ErrorAction SilentlyContinue | "
            "Select-Object -ExpandProperty OwningProcess -Unique | "
            "ForEach-Object { (Get-Process -Id $_ -ErrorAction SilentlyContinue).Path }",
        ], timeout=3.0)
        return [ln.strip() for ln in out.splitlines() if ln.strip()]
    if os_name == "linux":
        paths = []
        for line in run_cmd(["ss", "-tlnp"], timeout=2.0).splitlines():
            if re.search(rf":{int(port)}\s", line):
                for pid in re.findall(r"pid=(\d+)", line):
                    try:
                        paths.append(os.readlink(f"/proc/{pid}/exe"))
                    except OSError:
                        pass
        return paths
    pids = run_cmd(["lsof", "-nP", "-t", f"-iTCP:{int(port)}", "-sTCP:LISTEN"], timeout=2.0).split()
    if not pids:
        return []
    return [ln.strip() for ln in run_cmd(["ps", "-o", "comm=", "-p", ",".join(pids)], timeout=2.0).splitlines() if ln.strip()]


def _detect_http_engine(endpoint: str, api_key: Optional[str] = None, shape_guess: bool = True) -> Optional[str]:
    """Inspect local server HTTP Server header or /props build_info for engine name."""
    if not endpoint or not is_local_endpoint(endpoint):
        return None
    ep = endpoint.rstrip("/")
    root = re.sub(r"/v1$", "", ep, flags=re.IGNORECASE)
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    for url in (f"{root}/props", f"{ep}/models"):
        try:
            req = urllib.request.Request(url, headers=headers, method="GET")
            with _urlopen(req, timeout=1.5) as resp:
                srv = resp.headers.get("Server") or resp.headers.get("X-Powered-By") or ""
                eng = infer_engine_from_text(srv)
                if eng:
                    return eng
                if url.endswith("/props"):
                    raw = resp.read().decode("utf-8", errors="ignore")
                    obj = json.loads(raw)
                    if isinstance(obj, dict):
                        for k in ("build_info", "server", "engine", "version"):
                            v = obj.get(k)
                            if isinstance(v, str):
                                eng = infer_engine_from_text(v)
                                if eng:
                                    return eng
                        model_strs = [obj.get(k) for k in ("model_path", "model_alias", "model")]
                        model_strs = [v for v in model_strs if isinstance(v, str)]
                        # Basalt 的权重是单个 .basalt 文件；GSQ-RCO 量化 Strata 和 Basalt 都支持，不能直接判成 Strata
                        if any(re.search(r"\.basalt\b", v, re.IGNORECASE) for v in model_strs):
                            return "basalt"
                        # Avalon 官方模型文件名都带 -Avalon-（自家 IQ3_KS / IQ4_K 量化，主线 llama.cpp 加载不了）
                        if any(_AVALON_MODEL_RE.search(v) for v in model_strs):
                            return "avalon"
                        if any(re.search(r"gsq[\s_-]*rco|ista[\s_-]*daslab", v, re.IGNORECASE) for v in model_strs):
                            return "strata"
                        # 只凭 /props 的结构猜 llama.cpp 是弱信号（Strata/Basalt 也提供同结构的 /props）
                        if shape_guess and any(k in obj for k in ("default_generation_settings", "total_slots")):
                            return "llamacpp"
        except Exception:
            continue
    return None


_AVALON_MODEL_RE = re.compile(r"(?<![a-z0-9])avalon(?![a-z0-9])", re.IGNORECASE)


# /v1/models 的 owned_by 里不代表引擎名的常见值（llama.cpp、代理和各种服务的占位写法）
_GENERIC_OWNERS = {"llamacpp", "llama.cpp", "llama-swap", "litellm", "library", "local", "user", "me", "system", "openai",
                   "organization", "organization_owner", "organization-owner", "unknown", "none", "null", "custom", "default"}


def unlisted_engine_name(endpoint: str, api_key: Optional[str] = None) -> Optional[str]:
    """The name a local server gives itself when it is something we do not know (e.g. MBufo), else None.

    Many engines copy llama-server's /props, so its shape alone must not turn them into llama.cpp."""
    if not endpoint or not is_local_endpoint(endpoint):
        return None
    root = re.sub(r"/v1$", "", endpoint.rstrip("/"), flags=re.IGNORECASE)
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    def _get(path: str) -> Dict[str, Any]:
        try:
            with _urlopen(urllib.request.Request(root + path, headers=headers), timeout=1.5) as resp:
                obj = json.loads(resp.read(2 * 1024 * 1024).decode("utf-8", errors="ignore"))
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}

    owner = _dig(_get("/v1/models"), "data.0.owned_by")
    if isinstance(owner, str) and owner.strip() and owner.strip().lower() not in _GENERIC_OWNERS:
        if infer_engine_from_text(owner) != "llamacpp":
            return owner.strip()
    # llama.cpp 的 build_info 是 b1234-abc1234；写成「名字 + 版本号」的是别的引擎
    build = _get("/props").get("build_info")
    m = re.match(r"\s*([A-Za-z][A-Za-z_.-]{2,}?)[\s/_-]*v?\d+\.\d+", build) if isinstance(build, str) else None
    if m and m.group(1).lower() not in ("build", "version") and infer_engine_from_text(m.group(1)) != "llamacpp":
        return m.group(1)
    return None


def clean_engine_name(text: Any) -> Optional[str]:
    """An engine name fit to show and upload: the known id when we have one, else the short plain name itself."""
    name = text.strip() if isinstance(text, str) else ""
    if not re.fullmatch(r"[^\W_][\w .+-]{0,39}", name) or name.lower() in _GENERIC_OWNERS or not re.search(r"[^\W\d_]", name):
        return None
    return infer_engine_from_text(name) or name


def suggest_engine_name(endpoint: str, model_name: str, api_key: Optional[str] = None) -> Optional[str]:
    """A name to offer the user when the engine was not recognized. Never used without the user seeing it:
    owned_by can also hold a person or the model's publisher."""
    name = clean_engine_name(unlisted_engine_name(endpoint, api_key=api_key))
    publisher = (model_name or "").split("/")[0] if "/" in (model_name or "") else ""
    return None if not name or name.lower() in (publisher.lower(), (model_name or "").lower()) else name


def infer_engine_auto(endpoint: str, model_name: str, api_key: Optional[str] = None) -> Optional[str]:
    """Best-effort engine detection from model name, local process name, HTTP headers, or port."""
    low_model = (model_name or "").lower()
    if re.search(r"\.basalt\b|\bbasalt\b", low_model):
        return "basalt"
    if _AVALON_MODEL_RE.search(low_model):
        return "avalon"
    try:
        port = urllib.parse.urlparse(endpoint).port
    except Exception:
        port = None
    if endpoint and is_local_endpoint(endpoint):
        # 服务自报的身份最可靠（/health 的 service、/v1/status 等），先看它
        rep = probe_server(endpoint, model_name, api_key=api_key)
        self_eng = rep.get("engine")
        # Avalon 的 owned_by 也照抄 llamacpp，所以自报 llama.cpp 时还要看程序目录（Ollama、LM Studio 等有自己的 runtime，不用看）
        if (not self_eng or rep.get("runtime") == "llamacpp") and any(
                _AVALON_BINARY_RE.search(p) for p in _listening_executables(port)):
            return "avalon"
        if self_eng:
            return self_eng
        proc_eng = _detect_local_process_engine(port)
        if proc_eng == "llamacpp":
            # 进程名 llama-server 也可能是 llama.cpp 的分叉（如 Avalon）：/props 里有更具体的线索就以它为准
            http_eng = _detect_http_engine(endpoint, api_key=api_key, shape_guess=False)
            if http_eng:
                return http_eng
        if proc_eng:
            return proc_eng
        http_eng = _detect_http_engine(endpoint, api_key=api_key, shape_guess=False)
        if http_eng:
            return http_eng
    # .ninfer / .halo 是 NInfer 和 Halocline 自家的权重格式，别的引擎加载不了
    m = re.search(r"\.(ninfer|halo)$", low_model)
    if m:
        return "ninfer" if m.group(1) == "ninfer" else "halocline"
    # 模型名带 GSQ-RCO、又没有进程名 / 服务头 / .basalt 文件等明确线索时，按 Strata 兜底（Basalt 也支持该量化）
    if "gsq-rco" in low_model:
        return "strata"
    if unlisted_engine_name(endpoint, api_key=api_key):
        return None   # 自报了一个不认识的名字：不猜，留给用户选
    if endpoint and is_local_endpoint(endpoint):
        shape_eng = _detect_http_engine(endpoint, api_key=api_key, shape_guess=True)
        if shape_eng:
            return shape_eng
    if port in (11434, 1234, 1337):
        return "llamacpp"
    return None


def parse_human_note(text: str) -> Dict[str, Any]:
    """Parse optional natural-language notes: RAM, DDR, channels, OS, engine, quant, MTP."""
    raw = (text or "").strip()
    if not raw:
        return {}
    low = raw.lower()
    out: Dict[str, Any] = {}

    eng = infer_engine_from_text(raw)
    if eng:
        out["engine"] = eng

    # Extract KV cache precision first (e.g. "kv int8", "kv cache q8_0", "fp8 kv", "kv=f16"), and look for the
    # model quant only in what is left: "kv q8_0" is the cache type, not the weights' quant.
    kv_pat = r"(?:f16|fp16|bf16|fp8|f8|int8|q8_0|q8|q4_0|q4|int4|q5_0)(?:/(?:f16|fp16|bf16|fp8|int8|q8_0|q8|q4_0|q4|int4))?"
    kv_res = (
        re.compile(rf"(?:kv[\s_-]*(?:cache)?|cache[\s_-]*type(?:[\s_-]*[kv])?)\s*[:=：\s]\s*({kv_pat})\b", re.IGNORECASE),
        re.compile(rf"\b({kv_pat})\s*kv(?:[\s_-]*cache)?\b", re.IGNORECASE),
    )
    m_kv = kv_res[0].search(raw) or kv_res[1].search(raw)
    if m_kv:
        out["kv_cache"] = normalize_kv_cache(m_kv.group(1).lower())
    rest = raw
    for kv_re in kv_res:
        rest = kv_re.sub(" ", rest)

    q = infer_quant(rest)
    # 备注里单独一个 f16 / int8 多半说的是 KV 精度，不当成权重量化
    if q and not re.fullmatch(r"FP?16|INT[48]", q):
        out["quant"] = q
    elif re.search(r"\b(?:gsq[\s_-]*rco|gsq|ista[\s_-]*daslab)\b", low):
        out["quant_prefix"] = "GSQ-RCO"
    elif re.search(r"\b(?:unsloth|ud)\b", low):
        out["quant_prefix"] = "UD"

    if re.search(r"(?:不开|关闭|关|no\s*|without\s*)mtp|mtp\s*=\s*(?:false|0|off)", low) or \
            re.search(r"(?:不开|没开|未开|关)[启闭]?\s*(?:投机|推测)解码", low):
        out["mtp"] = "false"
    elif re.search(r"(?:开|开启)?\bmtp\b|开\s*mtp|mtp\s*=\s*(?:true|1|on)|开启?\s*(?:投机|推测)解码", low):
        out["mtp"] = "true"

    m_ddr = re.search(r"\b(ddr[345]|lpddr5x?)\b", low)
    if m_ddr:
        out["ram_type"] = m_ddr.group(1).upper()
    elif "x99" in low:
        out["ram_type"] = "DDR4"

    if re.search(r"十二通道|12\s*(?:通道|ch)", low):
        out["ram_channels"] = 12
    elif re.search(r"八通道|8\s*(?:通道|ch)", low):
        out["ram_channels"] = 8
    elif re.search(r"四通道|4\s*(?:通道|ch)|\bx99\b|\bx299\b|quad", low):
        out["ram_channels"] = 4
    elif re.search(r"双通道|2\s*(?:通道|ch)|dual", low):
        out["ram_channels"] = 2

    if re.search(r"\b(?:linux|ubuntu|debian|arch|fedora|centos)\b", low):
        out["os"] = "linux"
    elif re.search(r"\b(?:win|windows|win11|win10)\b", low):
        out["os"] = "windows"
    elif re.search(r"\b(?:mac|macos|osx)\b", low):
        out["os"] = "macos"

    # Extract RAM GB when tied to DDR / RAM / 内存 / '+'
    m_ram = (
        re.search(r"(?:ddr[345]|lpddr5x?|内存|ram)\s*[:：]?\s*(\d{2,4})\s*g(?:b)?\b", low)
        or re.search(r"(\d{2,4})\s*g(?:b)?\s*(?:ddr[345]|lpddr5x?|内存|ram)", low)
        or re.search(r"[+＋]\s*(?:(?:ddr[345]|x99|x299|双通道|四通道|八通道)\s*)*(\d{2,4})\s*g(?:b)?\b", low)
    )
    if m_ram:
        out["ram_gb"] = int(m_ram.group(1))
    return out


def parse_linux_non_nvidia_gpus(
    rocm_lines: List[str],
    rocm_mem_lines: List[str],
    amd_smi_lines: List[str],
    pci_lines: List[str],
    vram_bytes_list: List[int],
) -> List[Tuple[str, Optional[int]]]:
    """Extract (gpu_name, vram_gb) pairs for AMD/Intel GPUs on Linux (local or SSH)."""
    vrams: List[int] = []
    for b in vram_bytes_list:
        if b and b > 0:
            gb = max(1, round(b / (1024 ** 3)))
            vrams.append(gb)
    if not vrams:
        for line in rocm_mem_lines:
            low = line.lower()
            if not line.strip() or low.startswith("device") or "total" in low and not re.search(r"\d{6,}", line):
                continue
            nums = [int(x) for x in re.findall(r"\b(\d{8,})\b", line)]
            if nums:
                vrams.append(max(1, round(nums[0] / (1024 ** 3))))
    # Drop tiny iGPU carveouts (<=2GB) when discrete GPUs (>=6GB) are also present
    if any(v >= 6 for v in vrams):
        vrams = [v for v in vrams if v >= 4]

    def pick_best_name(candidates: List[str], vram: Optional[int]) -> Optional[str]:
        cleaned = []
        for c in candidates:
            s = re.sub(r"\s+", " ", (c or "").strip().strip('"'))
            if not s or s.lower() in ("n/a", "none", "unknown", "card0", "card1", "card2", "card3"):
                continue
            if re.fullmatch(r"0x[0-9a-f]+|\d+", s, re.IGNORECASE):
                continue
            cleaned.append(s)
        for s in cleaned:
            if map_gpu_id(s, vram):
                return s
        for s in cleaned:
            if any(k in s.lower() for k in ("radeon", "instinct", "arc ", "intel arc")):
                return s
        return cleaned[0] if cleaned else None

    gpus: List[Tuple[str, Optional[int]]] = []

    # 1. amd-smi static CSV
    amd_rows = [l for l in amd_smi_lines if l.strip() and not l.lower().startswith(("gpu,", "device"))]
    for idx, line in enumerate(amd_rows):
        cols = [c.strip() for c in line.split(",")]
        vram = vrams[idx] if idx < len(vrams) else None
        if vram is None:
            m_mb = re.search(r"\b(\d{4,6})\s*mb\b", line, re.IGNORECASE)
            if m_mb:
                vram = max(1, round(int(m_mb.group(1)) / 1024))
        name = pick_best_name(cols[1:] if len(cols) > 1 else cols, vram)
        if name:
            gpus.append((name, vram))
    if gpus:
        return gpus

    # 2. rocm-smi --showproductname --csv
    rocm_rows = [l for l in rocm_lines if l.strip() and not l.lower().startswith("device")]
    for idx, line in enumerate(rocm_rows):
        cols = [c.strip() for c in line.split(",")]
        vram = vrams[idx] if idx < len(vrams) else None
        name = pick_best_name(cols[1:] if len(cols) > 1 else cols, vram)
        if name:
            gpus.append((name, vram))

    # 3. lspci fallback (or enrich generic ROCm name when lspci gives a mappable model)
    pci_gpus: List[Tuple[str, Optional[int]]] = []
    skip_pci = ("aspeed", "matrox", "vmware", "qxl", "virtio", "bochs", "raphael", "granite ridge", "phoenix", "rembrandt", "cezanne")
    for line in pci_lines:
        low = line.lower()
        if any(sk in low for sk in skip_pci):
            continue
        if not any(k in low for k in ("amd", "ati", "radeon", "instinct", "navi", "intel", "arc ")):
            continue
        # Strip leading PCI bus + device class prefix
        desc = re.sub(r"^[0-9a-f:.]+\s+[^:]+:\s*", "", line.strip(), flags=re.IGNORECASE)
        desc = re.sub(r"\s*\(rev [^)]+\)\s*$", "", desc).strip()
        # Prefer bracketed product name if present (e.g. "[Radeon AI PRO R9700]")
        brackets = re.findall(r"\[([^\]]+)\]", desc)
        vram = vrams[len(pci_gpus)] if len(pci_gpus) < len(vrams) else None
        cand = pick_best_name(brackets + [desc], vram) or desc
        if cand:
            pci_gpus.append((cand, vram))

    if gpus:
        # If ROCm didn't map cleanly to a known hw_id but lspci + VRAM did, prefer lspci name
        enriched: List[Tuple[str, Optional[int]]] = []
        for idx, (name, vram) in enumerate(gpus):
            if not map_gpu_id(name, vram) and idx < len(pci_gpus):
                p_name, p_vram = pci_gpus[idx]
                use_vram = vram or p_vram
                if map_gpu_id(p_name, use_vram):
                    enriched.append((p_name, use_vram))
                    continue
            enriched.append((name, vram))
        return enriched

    return pci_gpus


def _is_own_interface_ip(host: str) -> bool:
    """Return True if host is an IP address assigned to a local network interface on this machine."""
    for family in (socket.AF_INET, socket.AF_INET6):
        try:
            socket.inet_pton(family, host)
        except OSError:
            continue
        s = socket.socket(family, socket.SOCK_DGRAM)
        try:
            s.bind((host, 0))
            return True
        except OSError:
            return False
        finally:
            s.close()
    return False


def is_local_endpoint(endpoint: str) -> bool:
    """Return True if endpoint points to the local machine (loopback or this host's own interface IP)."""
    try:
        host = (urllib.parse.urlparse(endpoint).hostname or "").lower().strip("[]")
    except Exception:
        return False
    if host in ("localhost", "localhost.localdomain", "::1", "0.0.0.0"):
        return True
    if host.startswith("127."):
        return True
    if host and _is_own_interface_ip(host):
        return True
    return False

COMMON_ENDPOINTS = [
    "http://127.0.0.1:8080/v1",   # llama-server / Strata / mlx-serve
    "http://127.0.0.1:17880/v1",  # Strata desktop / launcher alternate port
    "http://127.0.0.1:9931/v1",   # llama-server newer default
    "http://127.0.0.1:11434/v1",  # Ollama
    "http://127.0.0.1:1234/v1",   # LM Studio
    "http://127.0.0.1:8000/v1",   # vLLM / SGLang / Splash / Radiance
    "http://127.0.0.1:8888/v1",   # Unsloth Studio / Desktop
    "http://127.0.0.1:1337/v1",   # Jan / Atomic Chat（都跑 llama.cpp）
    "http://127.0.0.1:30000/v1",  # SGLang default
    "http://127.0.0.1:8731/v1",   # Halogen
    "http://127.0.0.1:8090/v1",   # Crimson
    "http://127.0.0.1:1919/v1",   # FreeToken
    "http://127.0.0.1:8081/v1",   # alternate local port
    "http://127.0.0.1:8082/v1",   # alternate local port
    "http://127.0.0.1:18080/v1",  # alternate Strata / llama-server port
    "http://127.0.0.1:8001/v1",   # alternate vLLM / OpenAI port
    "http://127.0.0.1:9000/v1",   # custom local port
    "http://127.0.0.1:5000/v1",   # alternate local port
]

# 文字档题目的语料：《福尔摩斯冒险史》+《回忆录》正文（公版，取自 Project Gutenberg，已去页眉页脚），
# 做法同 llama-benchy。真实且不重复的文本，推测解码的接受率不会被反复拼接的填充段抬高。
# 内容固定、按 sha256 校验，保证每个人的题目一致；换语料时必须同时改 PROMPT_ID。
PROMPT_ID = "holmes-v1"
CORPUS_FILE = "prompt-corpus.txt"
CORPUS_SHA256 = "752c3083203a47d65c1ceb204728c153f6ce0c51b1f423167cb74d70470e0ebe"
CORPUS_MIRRORS = (
    "https://raw.githubusercontent.com/oktothemoon/llm-speedtest/main",
    "https://cdn.jsdelivr.net/gh/oktothemoon/llm-speedtest@main",
    "https://fastly.jsdelivr.net/gh/oktothemoon/llm-speedtest@main",
    "https://gcore.jsdelivr.net/gh/oktothemoon/llm-speedtest@main",
)
# 这份语料大约每 token 4 个字符；测速前先发一次小请求，按服务端返回的 token 数校准（见 calibrate_chars_per_token）
DEFAULT_CHARS_PER_TOKEN = 4.0
_CORPUS_CACHE: Optional[str] = None


# 代码档：固定的一道编程题（约 1k token 的需求说明，不含任何现成代码，避免靠照抄上下文的草稿器被抬高），
# 关闭思考、温度 0、每轮最多 CODE_GEN_TOKENS。开了推测解码时代码好预测、更快，所以单独成榜，不和文字档混排。
CODE_GEN_TOKENS = 512
CODE_SPEC = """\
Specification: module `jobq` -- a small in-process job queue with retries, rate limiting and a result cache.

1. Priority. An IntEnum named Priority with members LOW = 0, NORMAL = 1, HIGH = 2 and CRITICAL = 3. Higher values
run first. Jobs with the same priority run in the order they were submitted (FIFO), which the queue must guarantee
by keeping a monotonically increasing sequence number next to each entry.

2. Job. A frozen dataclass named Job with the fields: job_id (str), name (str), payload (dict[str, object]),
priority (Priority, default NORMAL), max_attempts (int, default 3), timeout_s (float, default 30.0) and
created_at (float, set by the queue from a monotonic clock when the job is submitted). Validate in __post_init__
that max_attempts is between 1 and 10 and that timeout_s is positive; raise ValueError with a clear message otherwise.

3. JobResult. A dataclass named JobResult with the fields: job_id (str), ok (bool), value (object | None),
error (str | None), attempts (int) and duration_s (float). Add a classmethod success(job_id, value, attempts,
duration_s) and a classmethod failure(job_id, error, attempts, duration_s) that build the two kinds of result.

4. RetryPolicy. A dataclass with base_delay_s (float, default 0.5), factor (float, default 2.0), max_delay_s
(float, default 30.0) and jitter (float between 0 and 1, default 0.1). Method delay_for(attempt: int,
rng: random.Random) -> float returns min(max_delay_s, base_delay_s * factor ** (attempt - 1)) multiplied by a
random value in [1 - jitter, 1 + jitter]. Attempt numbers start at 1; raise ValueError for attempt < 1.

5. TokenBucket. A rate limiter with a capacity (int) and a refill rate in tokens per second (float). It takes a
clock callable (default time.monotonic) so tests can control time. Method try_acquire(n: int = 1) -> bool removes
n tokens if they are available and returns True, otherwise returns False and removes nothing. Method
wait_time(n: int = 1) -> float returns how many seconds until n tokens will be available (0.0 if they already are).
Refilling happens lazily inside both methods, based on the time elapsed since the last refill, and never exceeds
the capacity.

6. LRUCache. A generic least-recently-used cache, LRUCache[K, V], built on collections.OrderedDict, with a maximum
size and an optional time-to-live in seconds. Methods: get(key) -> V | None (moves the key to the most recent
position; expired entries count as missing and are removed), put(key, value), __len__, and a stats() method that
returns a dict with the keys hits, misses, evictions and expirations.

7. JobQueue. The main class. Its constructor takes handlers: dict[str, Callable[[dict[str, object]], object]],
a RetryPolicy, a TokenBucket, an LRUCache[str, JobResult] and an optional random seed. Methods:
- submit(name, payload, priority=Priority.NORMAL, max_attempts=3) -> str creates a Job with a new uuid4 hex id,
  pushes it onto a heapq keyed by (-priority, sequence) and returns the id. Unknown handler names raise KeyError.
- run_next() -> JobResult | None pops the highest-priority job, waits for the rate limiter, calls the handler and
  retries failures according to the RetryPolicy, sleeping through an injectable sleep function. The result is
  stored in the cache under the job id and also returned. An empty queue returns None.
- run_all() -> list[JobResult] keeps calling run_next() until the queue is empty.
- result(job_id) -> JobResult | None reads from the cache.
- pending() -> int returns the number of queued jobs.
Use the logging module (logger = logging.getLogger(__name__)) for one info line per finished job and one warning
line per retry. Never swallow KeyboardInterrupt.

8. Tests. After the module, write pytest tests that cover: FIFO order within a priority, priority order across
priorities, the retry delays (with a seeded random.Random), a handler that fails twice and then succeeds, a handler
that always fails, the token bucket with a fake clock, LRU eviction order, TTL expiry with a fake clock, and the
validation errors in Job.

Write clean, idiomatic Python 3.11 with full type hints and short docstrings.
"""


def run_cmd(cmd: List[str], timeout: float = 5.0) -> str:
    try:
        out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=timeout)
        return out.decode("utf-8", errors="ignore").strip()
    except Exception:
        return ""


def normalize_os() -> str:
    sys_name = platform.system().lower()
    if sys_name == "darwin":
        return "macos"
    if sys_name.startswith("win"):
        return "windows"
    return "linux"


def map_gpu_id(name: str, vram_gb: Optional[int]) -> Optional[str]:
    """Map raw GPU name + VRAM (GB) to canonical hw_id (supports modded VRAM cards)."""
    s = re.sub(r"\s+", " ", (name or "").lower()).strip()
    v = vram_gb or 0
    compact = s.replace(" ", "")

    # 笔记本显卡和同名桌面卡的显存、带宽不一样，必须最先判断。库里目前只有笔记本 RTX 5090，
    # 其余一律按「暂未收录」处理。专业卡的 Max-Q 是桌面版（如 RTX PRO 6000 Max-Q），不算笔记本
    if re.search(r"laptop|mobile", s) or ("max-q" in s and "pro" not in s and "workstation" not in s):
        return "rtx5090-laptop" if "5090" in s else None

    # NVIDIA 数据中心 / 工作站卡：型号号码会和消费卡撞（如 RTX 4000 Ada 含 4000），先判断
    # AMD APU 名字里也有 A10 / A8 之类，带 amd / radeon / intel 的名字不走这一段
    if not any(k in s for k in ("amd", "radeon", "intel")):
        if "h200" in s:
            return "h200"
        if re.search(r"\bh100\b", s):
            if "nvl" in s:
                return None  # H100 NVL 是 94GB / 3.9TB/s，库里还没有
            return "h100-pcie" if "pcie" in s else "h100"
        if re.search(r"\bh20\b", s):
            return "h20" if v < 120 else None  # 另有 141GB 版，库里还没有
        if re.search(r"\ba100\b", s):
            if v >= 60 or "80gb" in compact:
                return "a100-80"
            return "a100-40" if (0 < v < 60 or "40gb" in compact) else None
        if re.search(r"\ba800\b", s):
            return "a800-80" if (v >= 60 or "80gb" in compact) else None
        if re.search(r"\bl40s\b", s):
            return "l40s"
        if re.search(r"\bl40\b", s):
            return "l40"
        if re.search(r"\bl20\b", s):
            return "l20"
        if re.search(r"\bl4\b", s):
            return "l4"
        if re.search(r"\ba40\b", s):
            return "a40"
        if re.search(r"\ba30\b", s):
            return "a30"
        if re.search(r"\ba10g?\b", s):  # AWS 的 A10G 同为 24GB / 600GB/s
            return "a10"
        if re.search(r"\bt4\b", s):
            return "t4"
        if re.search(r"\bp40\b", s):
            return "p40"
        if re.search(r"\bp100\b", s):
            return "p100-16" if (v >= 14 or "16gb" in compact) else None
        m_ada = re.search(r"rtx (6000|5000|4500|4000) ada", s)
        if m_ada:
            return f"rtx{m_ada.group(1)}ada"
        m_amp = re.search(r"rtx a(6000|5000|4000)\b", s)
        if m_amp:
            return f"rtxa{m_amp.group(1)}"
        if "titan rtx" in s:
            return "titanrtx"

    # NVIDIA Blackwell PRO / GeForce
    # 中国特供 RTX PRO 6000D 是 84GB（满血 6000 是 96GB）：名字带 6000D，或名字只写 6000 但显存明显不到 96GB
    if re.search(r"rtx pro 6000 ?d\b", s) or ("rtx pro 6000" in s and 0 < v < 90):
        return "rtxpro6000d"
    if "rtx pro 6000" in s:
        return "rtxpro6000"
    if "rtx pro 5500" in s:
        return "rtxpro5500"
    if "rtx pro 5000" in s:
        return "rtxpro5000-72" if v >= 60 else "rtxpro5000"
    if "rtx pro 4500" in s:
        return "rtxpro4500"
    if "rtx pro 4000" in s:
        return "rtxpro4000"
    if "5090" in s:
        # 国行 5090 D v2 是 24GB / 1344GB/s；初代 5090 D 与 5090 同为 32GB / 1792GB/s
        if re.search(r"5090 ?d\b", s) and ("v2" in s or 0 < v < 28):
            return "rtx5090d-v2"
        return "rtx5090"
    if "5080" in s:
        return "rtx5080"
    if "5070 ti" in s:
        return "rtx5070ti"
    if "5070" in s:
        return "rtx5070"
    if "5060 ti" in s and v >= 14:
        return "rtx5060ti16"
    if "5060 ti" in s and 0 < v < 12:
        return "rtx5060ti8"
    if "5060" in s and "ti" not in s:
        return "rtx5060"

    # NVIDIA 40/30/20 series (including modded VRAM variants)
    if "4090" in s:
        return "rtx4090-48" if v >= 40 else "rtx4090"
    if "4080 super" in s:
        return "rtx4080s-32" if v >= 28 else "rtx4080s"
    if "4080" in s:
        return "rtx4080"
    if "4070 ti super" in s:
        return "rtx4070tis"
    if "4070 ti" in s:
        return "rtx4070ti"
    if "4070 super" in s:
        return "rtx4070s"
    if "4070" in s:
        return "rtx4070"
    if "4060 ti" in s and v >= 14:
        return "rtx4060ti16"
    if "4060 ti" in s:
        return "rtx4060ti8"
    if "4060" in s and "ti" not in s:
        return "rtx4060"
    if "3090 ti" in s:
        return "rtx3090ti"
    if "3090" in s:
        return "rtx3090"
    if "3080 ti" in s:
        return "rtx3080ti"
    if "3080" in s and v >= 18:
        return "rtx3080-20"
    if "3080" in s:
        return "rtx3080-12" if v >= 11 else "rtx3080"
    if "3070 ti" in s:
        return "rtx3070ti"
    if "3070" in s:
        return "rtx3070"
    if "3060 ti" in s:
        return "rtx3060ti"
    if "3060" in s and "ti" not in s and v >= 10:
        return "rtx3060"
    if "2080 ti" in s and v >= 20:
        return "rtx2080ti-22"
    if "2080 ti" in s:
        return "rtx2080ti"
    if "v100" in s:
        return "v100-32" if v >= 28 else ("v100-16" if v >= 14 else None)
    # Tesla T10：GeForce NOW 服务器拆机卡（TU102 阉割，16GB GDDR6），nvidia-smi 名为 "Tesla T10"
    # 另有少见的 24GB 版本，硬件库里还没有，显存 ≥20GB 时先不归到 16GB 这一档
    if re.search(r"\bt10\b", s) and ("tesla" in s or "nvidia" in s or v >= 14) and v < 20:
        return "t10"

    # AMD
    if "7900 xtx" in s:
        return "rx7900xtx"
    if "7900 gre" in s:
        return "rx7900gre"
    if "7900 xt" in s:
        return "rx7900xt"
    if "r9700" in s:
        return "r9700"
    if ("9070" in s or "navi 48" in s) and v >= 28:
        return "r9700"
    if "9070 xt" in s:
        return "rx9070xt"
    if "9070" in s:
        return "rx9070"
    if "9060 xt" in s and v >= 14:
        return "rx9060xt16"
    if "7800 xt" in s:
        return "rx7800xt"
    if "7600 xt" in s and v >= 14:
        return "rx7600xt"
    if "6900 xt" in s:
        return "rx6900xt"
    if "6800 xt" in s:
        return "rx6800xt"
    if re.search(r"\b6800\b", s) and "m" not in s.split("6800", 1)[1][:2]:
        return "rx6800"
    if "w7900" in s:
        return "w7900"
    if "w7800" in s and v >= 40:
        return "w7800-48"
    if "w7800" in s:
        return "w7800"
    if "mi50" in s:
        return "mi50"
    if "mi100" in s:
        return "mi100"

    # Intel
    if "arc pro b70" in s or "b70" in s and "arc" in s:
        return "arcprob70"
    if "arc pro b65" in s or "b65" in s and "arc" in s:
        return "arcprob65"
    if "arc pro b60" in s or "b60" in s and "arc" in s:
        return "arcprob60"
    if "arc b580" in s or "b580" in s and "arc" in s:
        return "arcb580"
    if "a770" in s and v >= 14:
        return "arca770"

    return None


# 带 Radeon 780M 核显的 CPU（Ryzen 7040 / 8040 系列、8700G、Ryzen 7 255）。Linux 的 lspci 只写代号 Phoenix，认不出型号，要靠 CPU 名
_CPU_780M_RE = re.compile(
    r"ryzen\s+[79]\s+(?:pro\s+)?(?:7840(?:hs|h|u|s)|7940(?:hs|h)|8745(?:hs|h)|8840(?:hs|u)|8845(?:hs|h)|8945(?:hs|h)|8700g|255)\b"
)
# 核显自己的名字：Windows / amd-smi 写 Radeon 780M，驱动不全时只有代号或「Radeon Graphics」
_IGPU_780M_NAME_RE = re.compile(r"780m|phoenix|hawk ?point|radeon(?:\(tm\))? graphics$")


# Ryzen AI Max+ 395 / 388 的核显 Radeon 8060S：Linux 上可能只写代号 Strix Halo 或「Radeon Graphics」
_IGPU_AIMAX_NAME_RE = re.compile(r"8060s|strix ?halo|radeon(?:\(tm\))? graphics$")


def map_aimax_id(cpu_raw: Optional[str]) -> Optional[str]:
    m = re.search(r"\bai max\+? (?:pro )?(395|388)\b", (cpu_raw or "").lower())
    return f"aimax{m.group(1)}" if m else None


def is_radeon_780m(cpu_raw: Optional[str], gpu_names: List[str]) -> bool:
    """True if the only GPU is the Radeon 780M iGPU. Any other (discrete) non-NVIDIA GPU rules it out."""
    names = [n.lower().strip() for n in gpu_names]
    if any(not _IGPU_780M_NAME_RE.search(n) for n in names):
        return False
    return any("780m" in n for n in names) or bool(_CPU_780M_RE.search((cpu_raw or "").lower()))


def map_apple_id(chip: str, gpu_cores: Optional[int]) -> Optional[str]:
    s = (chip or "").lower()
    c = gpu_cores or 0
    if "m5 ultra" in s:
        return "m5ultra64" if (0 < c <= 68) else "m5ultra"
    if "m5 max" in s:
        return "m5max32" if (0 < c <= 34) else "m5max40"
    if "m5 pro" in s:
        return "m5pro"
    if re.search(r"\bm6\b", s):
        return "m6"
    if re.search(r"\bm5\b", s):
        return "m5"
    if "m4 max" in s:
        return "m4max32" if (0 < c <= 34) else "m4max"
    if "m4 pro" in s:
        return "m4pro"
    if re.search(r"\bm4\b", s):
        return "m4"
    if "m3 ultra" in s:
        return "m3ultra"
    if "m3 max" in s:
        return "m3max30" if (0 < c <= 34) else "m3max40"
    if "m3 pro" in s:
        return "m3pro"
    if re.search(r"\bm3\b", s):
        return "m3"
    if "m2 ultra" in s:
        return "m2ultra"
    if "m2 max" in s:
        return "m2max"
    if "m2 pro" in s:
        return "m2pro"
    if re.search(r"\bm2\b", s):
        return "m2"
    if "m1 ultra" in s:
        return "m1ultra"
    if "m1 max" in s:
        return "m1max"
    if "m1 pro" in s:
        return "m1pro"
    if re.search(r"\bm1\b", s):
        return "m1"
    return None


KNOWN_LEADERBOARD_MODELS: List[Tuple[str, str]] = [
    ("qwen38-flash-next", "Qwen3.8-Flash-Next"),
    ("qwen38-27b", "Qwen3.8-27B"),
    ("qwen4-35b-a3b", "Qwen4-35B-A3B"),
    ("qwen36-35b-a3b", "Qwen3.6-35B-A3B"),
    ("qwen36-27b", "Qwen3.6-27B"),
    ("qwen35-9b", "Qwen3.5-9B"),
    ("qwen35-4b", "Qwen3.5-4B"),
    ("ds-v41-flash", "DeepSeek-V4.1-Flash"),
    ("glm-53-flash", "GLM-5.3-Flash"),
    ("kimi-k3", "Kimi-K3"),
    ("gpt-oss-120b", "gpt-oss-120b"),
    ("gpt-oss-20b", "gpt-oss-20b"),
    ("gemma4-31b", "Gemma-4-31B"),
    ("gemma4-26b-a4b", "Gemma-4-26B-A4B"),
    ("gemma4-12b", "Gemma-4-12B"),
    ("mistral-5-flash", "Mistral-5-Flash"),
    ("mistral-5-nano", "Mistral-5-Nano"),
    ("muse-glimmer-15-30b", "Muse-Glimmer-1.5-30B"),
    ("inkling-2-mini", "Inkling-2-Mini"),
    ("hy41-flash", "Hy4.1-Flash"),
]

# 天梯图网页目前真正有榜单展示的模型。服务端会收下所有模型的成绩，但这里之外的模型在网页上暂时看不到；
# 网站开放新模型的榜单后在这里加上它的 id。服务端回了排名（ranking）也视为已有榜单。
LIVE_BOARD_MODEL_IDS = ("qwen38-flash-next", "qwen38-27b", "qwen4-35b-a3b", "ds-v41-flash",
                        "mistral-5-nano", "muse-glimmer-15-30b", "inkling-2-mini", "mistral-5-flash",
                        "hy41-flash")


def board_notice(model_id: Optional[str], ranking: Any = None) -> Optional[str]:
    """None when the result shows on the website's leaderboard; otherwise one honest line saying it is saved
    but not on a board yet, so the upload card doesn't claim "上榜" for a model the site doesn't display."""
    if ranking or (model_id and model_id in LIVE_BOARD_MODEL_IDS):
        return None
    labels = dict(KNOWN_LEADERBOARD_MODELS)
    live = _sep().join(labels.get(m, m) for m in LIVE_BOARD_MODEL_IDS)
    if not model_id:
        return T(
            f"成绩已保存。这次没匹配到天梯图的榜单模型，所以暂时没放进榜单（天梯图目前展示 {live}）。",
            f"Result saved. It did not match a leaderboard model, so it is not on a board yet "
            f"(the leaderboard currently shows {live}).",
        )
    name = labels.get(model_id, model_id)
    return T(
        f"成绩已保存。天梯图目前只展示 {live}，{name} 的榜单开放后就能在天梯图上看到这条成绩。",
        f"Result saved. The leaderboard currently shows only {live}; this result will appear "
        f"once a {name} board opens.",
    )


def unranked_notice(payload: Dict[str, Any], resp: Any) -> Optional[str]:
    """The model has a board but the server sent no ranking: say why when we can tell, and never claim "上榜".
    None when there is a ranking, the model has no board (board_notice covers it) or results are flagged."""
    resp = resp if isinstance(resp, dict) else {}
    if isinstance(resp.get("ranking"), dict) or (payload.get("model") or {}).get("model_id") not in LIVE_BOARD_MODEL_IDS:
        return None
    saved = [r for r in resp.get("results") or [] if isinstance(r, dict)]
    if any(r.get("status") == "flagged" for r in saved):
        return None

    def gen_lengths(rows: Any) -> List[float]:
        return [r["gen_tokens"] for r in rows or []
                if isinstance(r, dict) and isinstance(r.get("gen_tokens"), (int, float))]

    # 服务端没带生成长度时，用本地这次测的
    gens = gen_lengths(saved) or gen_lengths(payload.get("results"))
    if gens and max(gens) < LADDER_MIN_GEN_TOKENS:
        return T(
            f"成绩已保存，但每轮生成不足 {LADDER_MIN_GEN_TOKENS} 个 token，太短测不准，不计入天梯。",
            f"Result saved, but each run generated fewer than {LADDER_MIN_GEN_TOKENS} tokens, too short to be accurate, "
            f"so it does not count on the leaderboard.",
        )
    if (payload.get("hardware") or {}).get("gpu_mix"):
        return T(
            "成绩已保存。多卡混搭不和单卡一起排名，按速度列在天梯图的「多卡混搭」分区。",
            "Result saved. Mixed multi-GPU setups are not ranked with single-card setups; "
            "they are listed by speed in the \"Mixed multi-GPU\" section.",
        )
    return T(
        "成绩已保存，但这次没拿到排名结果，可以稍后打开链接查看。",
        "Result saved, but no ranking came back this time. Open the link later to check.",
    )


# 1-bit 级别的极限量化（IQ1_S/IQ1_M、UD-IQ1_*、TQ1_0、Q1_0、1.58bit、MLX 1bit）：天梯图把它们单独放进
# 「1-bit 极限量化」分区，不计入主榜；2-bit 及以上照常进主榜。与网站 quant-tier.js 的正则保持一致。
ONE_BIT_QUANT_RE = re.compile(r"(?:^|[^a-z0-9])(?:[it]?q1(?=[._\s-]|$)|1(?:\.58)?[-_\s]?bits?(?![a-z0-9]))", re.I)


def is_one_bit_quant(quant: Any) -> bool:
    return bool(quant) and bool(ONE_BIT_QUANT_RE.search(str(quant)))


def low_quant_notice(model: Optional[Dict[str, Any]]) -> Optional[str]:
    """One line telling the user a 1-bit result goes to its own section instead of the main board."""
    m = model or {}
    q = m.get("quant")
    if not (is_one_bit_quant(q) if q else is_one_bit_quant(m.get("model_raw"))):
        return None
    label = T(f"（{q}）", f" ({q})") if q else ""
    return T(
        f"这是 1-bit 极限量化{label}的成绩：上传后进天梯图的「1-bit 极限量化」分区单独排名，"
        "不计入主榜、硬件排名和同配置排名（2-bit 及以上才进主榜）。",
        f"This is an extreme 1-bit quant{label}: after upload it is ranked separately in the "
        "\"1-bit extreme quant\" section, not on the main board, hardware or same-setup rankings "
        "(2-bit and above go on the main board).",
    )


# Family name followed by its version. The minor digit may come with or without a dot, so "qwen3.8" and the
# leaderboard id "qwen38" both read as 3.8, while "qwen3-27b" stays 3 and "qwen4-35b" stays 4.
_MODEL_FAMILY_RES: List[Tuple[str, "re.Pattern[str]"]] = [
    ("qwen", re.compile(r"qwen[\s_-]*(\d)(?:\.?(\d))?(?![\d.])")),
    ("gemma", re.compile(r"gemma[\s_-]*(\d)(?:\.?(\d))?(?![\d.])")),
    ("deepseek", re.compile(r"(?:deepseek|\bds)[\s_-]*v(\d)(?:\.?(\d))?(?![\d.])")),
    ("glm", re.compile(r"glm[\s_-]*(\d)(?:\.?(\d))?(?![\d.])")),
    ("kimi", re.compile(r"kimi[\s_-]*k(\d)(?:\.?(\d))?(?![\d.])")),
    ("gpt-oss", re.compile(r"gpt[\s_-]*oss()()")),
    ("mistral", re.compile(r"mistral[\s_-]*(\d)(?:\.?(\d))?(?![\d.])")),
    # Mistral 5 的官方仓库名是 NemoChonk-Flash-422B-A24B / NemoChonk-Nano-95B-A7B，不带版本号，靠参数量区分
    ("nemochonk", re.compile(r"nemochonk()()")),
    ("muse-glimmer", re.compile(r"muse[\s_-]*glimmer[\s_-]*(\d)(?:\.?(\d))?(?![\d.])")),
    ("inkling", re.compile(r"inkling[\s_-]*(\d)(?:\.?(\d))?(?![\d.])")),
    # 腾讯混元：官方仓库名是 tencent/Hy4.1-flash；Hy4-flash 是上一代，不进 Hy4.1 的榜单
    ("hy", re.compile(r"(?<![a-z\d])(?:hy|hunyuan)[\s_-]*v?(\d)(?:\.?(\d))?(?![\d.])")),
    # 蚂蚁 Agent-Venus 是 Qwen 的微调版，结构和底座一致，名字里没有 Qwen，靠参数量归到底座的榜单
    ("agent-venus", re.compile(r"agent[\s_-]*venus()()")),
]
# Total parameter count like "27b" / "35b"; the active count of an MoE ("a3b") and "4bit" are not sizes
_MODEL_SIZE_RE = re.compile(r"(?<![a-z\d.])(\d+(?:\.\d+)?)b(?![a-z\d])")
# Active parameter count of an MoE, like "a3b"
_MODEL_ACTIVE_RE = re.compile(r"(?<![a-z\d.])a(\d+(?:\.\d+)?)b(?![a-z\d])")
# MoE ids whose active size must match when the name states one (a name without it still matches)
_MODEL_ACTIVE_SIZE: Dict[str, str] = {"qwen4-35b-a3b": "3", "qwen36-35b-a3b": "3", "gemma4-26b-a4b": "4"}

# leaderboard id -> (family, version, total size in B or None, extra words that must all appear)
_MODEL_ID_RULES: List[Tuple[str, str, str, Optional[str], Tuple[str, ...]]] = [
    ("qwen38-flash-next", "qwen", "3.8", None, ("flash", "next")),
    ("qwen38-27b", "qwen", "3.8", "27", ()),
    ("qwen4-35b-a3b", "qwen", "4", "35", ()),
    ("qwen36-35b-a3b", "qwen", "3.6", "35", ()),
    ("qwen36-27b", "qwen", "3.6", "27", ()),
    ("qwen35-9b", "qwen", "3.5", "9", ()),
    ("qwen35-4b", "qwen", "3.5", "4", ()),
    ("ds-v41-flash", "deepseek", "4.1", None, ("flash",)),
    ("glm-53-flash", "glm", "5.3", None, ("flash",)),
    ("kimi-k3", "kimi", "3", None, ()),
    ("gpt-oss-120b", "gpt-oss", "", "120", ()),
    ("gpt-oss-20b", "gpt-oss", "", "20", ()),
    ("gemma4-31b", "gemma", "4", "31", ()),
    ("gemma4-26b-a4b", "gemma", "4", "26", ()),
    ("gemma4-12b", "gemma", "4", "12", ()),
    ("mistral-5-flash", "mistral", "5", None, ("flash",)),
    ("mistral-5-flash", "nemochonk", "", "422", ("flash",)),
    ("mistral-5-nano", "mistral", "5", None, ("nano",)),
    ("mistral-5-nano", "nemochonk", "", "95", ("nano",)),
    ("muse-glimmer-15-30b", "muse-glimmer", "1.5", "30", ()),
    ("inkling-2-mini", "inkling", "2", None, ("mini",)),
    ("hy41-flash", "hy", "4.1", None, ("flash",)),
    ("qwen38-flash-next", "agent-venus", "", "125", ()),
    ("qwen4-35b-a3b", "agent-venus", "", "35", ()),
]


def parse_model_name(raw: str) -> Optional[Tuple[str, str, Optional[str], str]]:
    """(family, version, total size in B, lowercased text after the family) or None for an unknown family."""
    s = (raw or "").lower().replace("\\", "/")
    # Radiance 的配方名把 MoE 和参数量连着写（qwen4moe35b），拆开才能读出 35b
    s = re.sub(r"moe(?=\d)", "moe-", s)
    # 总参数量和激活参数量连着写的（35BA3B），拆成 35b-a3b
    s = re.sub(r"(?<![a-z\d.])(\d+(?:\.\d+)?b)(?=a\d+(?:\.\d+)?b(?![a-z\d]))", r"\1-", s)
    best = None
    for family, rx in _MODEL_FAMILY_RES:
        m = rx.search(s)
        if m and (best is None or m.start() < best[1].start()):
            best = (family, m)
    if not best:
        return None
    family, m = best
    version = m.group(1) + (f".{m.group(2)}" if m.group(2) else "")
    tail = s[m.end():]
    size_m = _MODEL_SIZE_RE.search(tail)
    size = size_m.group(1) if size_m else None
    return family, version, size, tail


def map_model_id(raw: str) -> Optional[str]:
    """Map a model name to a leaderboard model id by exact family, version and size; None when unsure.

    Versions and sizes are compared whole: Gemma-3 with a Q4 quant is not Gemma-4, and
    Qwen4-35B-A4B is neither Qwen3.5 nor a 4B model, nor Qwen4-35B-A3B (its active size differs)."""
    parsed = parse_model_name(raw)
    if not parsed:
        return None
    family, version, size, tail = parsed
    words = set(re.findall(r"[a-z]+", tail))
    active_m = _MODEL_ACTIVE_RE.search(tail)
    active = active_m.group(1) if active_m else None
    for mid, r_family, r_version, r_size, r_words in _MODEL_ID_RULES:
        if family != r_family or version != r_version:
            continue
        if r_size is not None and size != r_size:
            continue
        if any(w not in words for w in r_words):
            continue
        if active is not None and mid in _MODEL_ACTIVE_SIZE and active != _MODEL_ACTIVE_SIZE[mid]:
            continue
        return mid
    return None


# 名字和榜单完全不同、但按 _MODEL_ID_RULES 归到底座榜单的微调版；网站 quant-tier.js 的 DERIVED_MODEL_RE 要一起改
_DERIVED_MODEL_RE = re.compile(
    r"agent[\s_-]*venus(?:[\s_-]*\d+(?:\.\d+)?b(?:[\s_-]*a\d+(?:\.\d+)?b)?)?", re.I)
# 每个榜里还收哪些微调版：选模型时写明；网站 quant-tier.js 的 DERIVED_MODELS 要一起改
DERIVED_MODELS: Dict[str, Tuple[str, ...]] = {
    "qwen4-35b-a3b": ("Agent-Venus-35BA3B",),
    "qwen38-flash-next": ("Agent-Venus-125BA6B",),
}
# 微调版的成绩和底座一起排名，「同模型」改说「同榜单」；终端和本地网页共用
BOARD_WORDING: List[Tuple[str, str]] = [
    ("同模型", "同榜单"), ("该配置+模型", "该配置+榜单"),
    ("this setup and model", "this setup on this board"), ("this setup + model", "this setup on this board"),
    ("Rank for this model", "Rank on this board"),
    ("Same hardware and model", "Same hardware, this board"), ("Same model", "This board"),
]


def derived_model_name(raw: Any) -> str:
    """The name of a fine-tune that is listed on its base model's board, without quant parts; "" otherwise."""
    m = _DERIVED_MODEL_RE.search(str(raw or ""))
    return m.group(0) if m else ""


def derived_board_label(model: Optional[Dict[str, Any]]) -> str:
    """The board a fine-tune's result is listed on; "" for ordinary models."""
    m = model or {}
    mid = m.get("model_id")
    return dict(KNOWN_LEADERBOARD_MODELS).get(mid, "") if derived_model_name(m.get("model_raw")) else ""


def derived_choice_notes() -> Dict[str, str]:
    """Board id -> note naming the fine-tunes listed on it, shown next to the model where the user picks one."""
    return {mid: T(f"（含微调版 {_sep().join(names)}）", f" (includes the fine-tune {_sep().join(names)})")
            for mid, names in DERIVED_MODELS.items()}


def derived_model_notice(model_raw: Any, model_id: Optional[str]) -> str:
    """One line before the test saying which model a fine-tune is based on; "" for ordinary models."""
    name, board = derived_model_name(model_raw), derived_board_label({"model_raw": model_raw, "model_id": model_id})
    return T(f"{name} 是 {board} 的微调版，成绩归入 {board} 榜。",
             f"{name} is a fine-tune of {board}; the result goes on the {board} board.") if board else ""


def other_best_model(model: Optional[Dict[str, Any]], ranking: Any) -> str:
    """The model behind the personal best when it differs from this run's; "" when the same or not reported."""
    best_raw = ranking.get("personal_best_model_raw") if isinstance(ranking, dict) else None
    if not best_raw or ranking.get("is_personal_best") is not False:
        return ""
    m = model or {}
    mine, theirs = derived_model_name(m.get("model_raw")), derived_model_name(best_raw)
    if mine.lower() == theirs.lower():
        return ""
    return theirs or dict(KNOWN_LEADERBOARD_MODELS).get(m.get("model_id"), "")


def board_model_note(model: Optional[Dict[str, Any]], ranking: Any) -> str:
    """For the web UI: which board a fine-tune went to, and which model the personal best was measured with."""
    board, best = derived_board_label(model), other_best_model(model, ranking)
    name = derived_model_name((model or {}).get("model_raw"))
    parts = []
    if board:
        parts.append(T(f"归入榜单：{board}（{name} 是它的微调版），和榜上其他模型一起排名。",
                       f"Listed on the {board} board ({name} is a fine-tune of it), ranked together with the other models there."))
    if best:
        parts.append(T(f"你的个人最佳跑的是 {best}。", f"Your personal best was measured with {best}."))
    return T("", " ").join(parts)


# 模型名里的量化、打包格式部分；去掉后剩下的才是模型本身的名字
_QUANT_TOKEN_RE = re.compile(
    r"(?<![a-z0-9])(?:gsq[\s_-]*rco|ista[\s_-]*daslab|modelopt"
    r"|(?:ud-)?(?:iq|tq|q)[1-8](?:r(?:-[sml])?(?:-(?:v\d|rtn))?|ks|k)?(?:_(?:k|xxs|xs|xl|s|m|l|nl|ks|[01]))*"
    r"|iqr-v\d|fitq|w[48]nl\d*(?:a8h?|-i8(?:lm)?)?|exl3(?:-v\d)?"
    r"|(?:mx|nv)?fp4(?:[-_]dq\d+)?|w\d+a\d+|b?fp?16|fp8|int[48]|awq|gptq|bnb|bitsandbytes|nf4"
    r"|\d(?:\.\d+)?-?bits?|gguf|mlx)(?![a-z0-9])", re.I)


def strip_quant_tokens(name: str) -> str:
    """The model name without its quant / packaging parts; "" when nothing else was in it."""
    s = _QUANT_TOKEN_RE.sub(" ", (name or "").replace("\\", "/"))
    s = re.sub(r"\s+", " ", re.sub(r"[\s+_.-]*\s[\s+_.-]*", " ", s)).strip(" +_.-/")
    words = [w for w in re.findall(r"[^\W\d_]{3,}", s) if w.lower() not in ("model", "models", "default", "unknown")]
    return s if words else ""


def unknown_model_reason(model_name: str) -> str:
    """Why the leaderboard model could not be told from what the server reported."""
    if infer_quant(model_name) and not strip_quant_tokens(model_name):
        return T(
            f"服务只报了「{model_name}」，这里面只有量化档位、没有模型名字，看不出是哪个模型",
            f"The server only reported \"{model_name}\", which is just a quant level with no model name",
        )
    return T(
        f"服务报的模型名是「{model_name}」，匹配不到天梯图的榜单模型",
        f"The server reported the model as \"{model_name}\", which does not match any leaderboard model",
    )


def normalize_typed_model_id(text: str) -> Optional[str]:
    """Turn a model name the user typed ("Qwen4 27B", "qwen4.5-27b") into an id shaped like the
    leaderboard's ("qwen4-27b", "qwen45-27b"); None when nothing usable is left."""
    s = strip_local_model_path(text or "").lower().replace(".", "")
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:48].strip("-")
    return s or None


QUANT_PLACEHOLDERS = {"unknown", "none", "null", "n/a", "na", "auto", "default", "-", "?"}


def infer_quant(raw: str) -> Optional[str]:
    s = raw or ""
    # vLLM / SGLang 把 NVFP4 报成 modelopt_fp4 / modelopt_nvfp4
    s = re.sub(r"modelopt[\s_-]*(?:nv)?fp4", "NVFP4", s, flags=re.IGNORECASE)
    has_gsq = bool(re.search(r"gsq[\s_-]*rco|ista[\s_-]*daslab", s, re.IGNORECASE))
    # Avalon 的文件名把 IQ3_KS / IQ4_K 写成连在一起的 IQ3KS / IQ4K，ds4 把 IQ2_XXS 写成 IQ2XXS
    s = re.sub(r"(?<![A-Za-z0-9])IQ([1-4])(KS|K|XXS|XS)(?![A-Za-z0-9])", r"IQ\1_\2", s, flags=re.IGNORECASE)
    m = re.search(
        # Radiance 自家格式：IQ4R-V4 / IQ4R-S-V4 / IQ8R-RTN / IQ6R-L、IQR-V4、W4NL64-I8 / W4NL64A8H、EXL3-V3
        # （配方后缀如 -hc8m、-dflash 不算量化名）
        r"(?<![A-Za-z0-9])(IQ[1-8]R(?:-[SML])?(?:-(?:V\d|RTN))?|IQR-V\d|FITQ"
        r"|W[4-8]NL\d*(?:A8H?|-I8(?:LM)?)?|EXL3(?:-V\d)?)(?![A-Za-z0-9])"
        r"|(UD-(?:IQ[1-4]_[A-Z]+|Q[2-8]_K_[A-Z]+)"
        r"|IQ[1-4]_(?:XXS|XS|S|M|NL|KS|K)"
        r"|Q[2-8]_K(?:_(?:XXS|XL|S|M|L))?"
        r"|T?Q[1-8]_[01]"
        r"|(?:MXFP4|NVFP4)(?:[-_]DQ\d+)?|W4A16|W4A8|W8A8|FP8|BF16|AWQ|GPTQ"
        # 1.58bit 不能只认出后面的「8bit」
        r"|(?<![A-Za-z0-9.])1(?:\.58)?-?bit|(?<!\d)(?<!\d\.)[2-8]-?bit"
        # bitsandbytes 的 4 bit 格式：BNB-NF4 / bnb-4bit-nf4 / NF4，统一记成 NF4
        r"|(?:(?:BNB|bitsandbytes)[\s_-]*)?(?:4-?bit[\s_-]*)?(?<![A-Za-z0-9])NF4(?![A-Za-z0-9]))",
        s,
        re.IGNORECASE,
    )
    if not m:
        # 只写了 Q6 / UD-Q6 这类短名：原样记下，不猜成 Q6_K 等具体档位；必须是独立的词
        m = re.search(r"(?<![A-Za-z0-9])((?:UD-)?Q[2-8])(?![A-Za-z0-9]|[._-](?:\d|K(?![A-Za-z])))", s, re.IGNORECASE)
    if not m:
        # 未量化 / 整数格式容易和附属信息混在一起，别的都没认出时才看，且必须是独立的词
        m = re.search(r"(?<![A-Za-z0-9])(FP?16|INT[48])(?![A-Za-z0-9])", s, re.IGNORECASE)
    if not m:
        return None
    val = next(g for g in m.groups() if g).strip()
    norm = val.lower() if val.lower().endswith("bit") else val.upper()
    if re.search(r"(?<![A-Za-z0-9])NF4(?![A-Za-z0-9])", s, re.IGNORECASE) and (norm.endswith("NF4") or norm == "4bit"):
        norm = "NF4"
    # NVFP4-DQ8 / MXFP4_DQ8 等变体统一写成连字符，和纯 FP4 区分开
    norm = re.sub(r"^((?:MX|NV)FP4)_(DQ\d+)$", r"\1-\2", norm)
    if has_gsq and not norm.startswith("GSQ-RCO"):
        base = norm[3:] if norm.startswith("UD-") else norm
        return f"GSQ-RCO {base}"
    return norm


STANDARD_RAM_GB = (4, 6, 8, 12, 16, 24, 32, 48, 64, 96, 128, 192, 256, 384, 512, 768, 1024, 1536, 2048)


def snap_ram_gb(raw_gb: int) -> int:
    """Snap OS-reported usable RAM (e.g. 61GB due to kernel/iGPU carveout) to physical installed RAM (64GB)."""
    if raw_gb <= 0:
        return raw_gb
    for std in STANDARD_RAM_GB:
        if std * 0.90 <= raw_gb <= std:
            return std
    return raw_gb


def _os_ram_gb() -> Optional[float]:
    """RAM the OS can use, in GB (excludes whatever the BIOS reserved for an iGPU)."""
    sys_name = normalize_os()
    if sys_name == "macos":
        out = run_cmd(["sysctl", "-n", "hw.memsize"])
        if out.isdigit():
            return int(out) / (1024 ** 3)
    elif sys_name == "linux":
        try:
            with open("/proc/meminfo", "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("MemTotal:"):
                        return int(line.split()[1]) / (1024 ** 2)
        except Exception:
            pass
    elif sys_name == "windows":
        out = run_cmd([
            "powershell", "-NoProfile", "-Command",
            "(Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory",
        ])
        if out.isdigit():
            return int(out) / (1024 ** 3)
    return None


def detect_ram_gb() -> Optional[int]:
    raw = _os_ram_gb()
    return snap_ram_gb(max(1, round(raw))) if raw else None


def detect_igpu_ram_gb(os_name: str, ram_gb: Optional[int]) -> Optional[int]:
    """Installed RAM on an AMD iGPU machine: adds back the part the BIOS reserved as VRAM.

    Falls back to ram_gb (what the OS can use) when the reserved size cannot be read."""
    if os_name == "windows":
        # 内存条标称容量之和，不受核显划走多少影响
        out = run_cmd([
            "powershell", "-NoProfile", "-Command",
            "(Get-CimInstance Win32_PhysicalMemory -ErrorAction SilentlyContinue | Measure-Object -Property Capacity -Sum).Sum",
        ])
        installed = round(int(out) / (1024 ** 3)) if out.isdigit() else 0
        return installed if installed >= (ram_gb or 1) else ram_gb
    if os_name == "linux":
        reserved = amdgpu_vram_bytes()
        raw = _os_ram_gb()
        # 不止一张 AMD 卡时分不清哪份显存是从内存里划的，不加
        if raw and len(reserved) == 1:
            return snap_ram_gb(max(1, round(raw + reserved[0] / (1024 ** 3))))
    return ram_gb


def clean_cpu_name(raw: Optional[str]) -> Optional[str]:
    """Normalize verbose OS CPU brand strings into clean, readable model names."""
    if not raw:
        return None
    s = re.sub(r"\((?:R|TM|C)\)", "", str(raw), flags=re.IGNORECASE)
    s = re.sub(r"^\d+(?:st|nd|rd|th)\s+Gen\s+", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+w(?:ith|/)?\s+Radeon(?:\(TM\))?\s+[\w\s-]*Graphics\b", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+\d+-Core\s+Processor\b", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+(?:Dual|Quad|Six|Eight|Twelve|Sixteen)-Core\s+Processor\b", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+CPU\s*@\s*[\d.]+\s*[GM]Hz\b", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s*@\s*[\d.]+\s*[GM]Hz\b", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+Processor\b", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+", " ", s).strip(" -")
    return s[:80] if s else None


def detect_cpu_raw(os_name: Optional[str] = None) -> Optional[str]:
    """Detect local CPU model name without requiring elevated privileges."""
    sys_name = os_name or normalize_os()
    raw = ""
    if sys_name == "macos":
        raw = run_cmd(["sysctl", "-n", "machdep.cpu.brand_string"])
    elif sys_name == "linux":
        try:
            with open("/proc/cpuinfo", "r", encoding="utf-8") as f:
                for line in f:
                    if line.lower().startswith("model name"):
                        raw = line.split(":", 1)[1].strip()
                        break
        except Exception:
            pass
        if not raw:
            lscpu = run_cmd(["lscpu"])
            for line in lscpu.splitlines():
                if line.lower().startswith("model name:"):
                    raw = line.split(":", 1)[1].strip()
                    break
    elif sys_name == "windows":
        raw = run_cmd([
            "powershell", "-NoProfile", "-Command",
            "(Get-CimInstance Win32_Processor | Select-Object -First 1).Name",
        ])
    return clean_cpu_name(raw)


def parse_smbios_memory_type(
    smbios_code: Optional[int],
    mem_type: Optional[int] = None,
    speed_mhz: Optional[int] = None,
) -> Optional[str]:
    """Map DMTF SMBIOS MemoryType code (with conservative speed fallback) to DDR generation."""
    code_map = {
        24: "DDR3",
        26: "DDR4",
        27: "LPDDR3",
        28: "LPDDR3",
        29: "LPDDR3",
        30: "LPDDR4",
        34: "DDR5",
        35: "LPDDR5",
        36: "LPDDR5X",
    }
    if smbios_code in code_map:
        return code_map[smbios_code]
    if mem_type == 24:
        return "DDR3"
    if speed_mhz and speed_mhz > 0:
        if speed_mhz >= 4800:
            return "DDR5"
        if 2133 <= speed_mhz <= 3600:
            return "DDR4"
        if 800 <= speed_mhz <= 1866:
            return "DDR3"
    return None


def infer_ram_type_from_cpu(cpu_raw: Optional[str]) -> Optional[str]:
    """High-confidence DDR4/DDR5 inference from CPU platform (leaves dual-support CPUs as None)."""
    if not cpu_raw:
        return None
    s = cpu_raw.lower()

    # Explicitly leave dual-support platforms (Intel 12th/13th/14th Gen) as None
    if re.search(r"\bi[3579]-1[234]\d{3}[a-z0-9]*\b", s):
        return None

    # DDR5-only platforms
    if (
        re.search(r"ryzen\s+[3579]\s+[789]\d{3}[a-z0-9]*\b", s)
        or re.search(r"ryzen\s+ai\s+", s)
        or re.search(r"threadripper.*\b[79]\d{3}[a-z0-9]*\b", s)
        or re.search(r"epyc\s+[89]\d{2}[45][a-z0-9]*\b", s)
        or re.search(r"core\s+ultra\b", s)
        or re.search(r"xeon.*?\b(?:84|64|54|44|34|85|65|55|45|67|69)\d{2}[a-z0-9]*\b", s)
    ):
        return "DDR5"

    # DDR4-only platforms
    if (
        re.search(r"ryzen\s+[3579]\s+[12345]\d{3}[a-z0-9]*\b", s)
        or re.search(r"threadripper.*\b[1235]\d{3}[a-z0-9]*\b", s)
        or re.search(r"epyc\s+7\d{2}[123][a-z0-9]*\b", s)
        or re.search(r"\bi[3579]-(?:[6789]\d{3}|10\d{3}|11\d{3})[a-z0-9]*\b", s)
        or re.search(r"e5-\d{4}\s*v[34]\b", s)
        or re.search(r"xeon.*?\b(?:81|61|51|41|31|82|62|52|42|32|83|63|53|43)\d{2}[a-z0-9]*\b", s)
    ):
        return "DDR4"

    return None


def _parse_dmidecode_ram_type(text: str) -> Optional[str]:
    """Extract DDR generation from `dmidecode -t memory` output."""
    for line in text.splitlines():
        m = re.match(r"^\s*Type:\s*(LPDDR5X|LPDDR5|LPDDR4X|LPDDR4|DDR5|DDR4|DDR3)\b", line, re.IGNORECASE)
        if m:
            val = m.group(1).upper()
            return "LPDDR4" if val == "LPDDR4X" else val
    return None


def detect_ram_type(os_name: Optional[str] = None, cpu_raw: Optional[str] = None) -> Optional[str]:
    """Detect system RAM generation (DDR4/DDR5/LPDDR5/DDR3) on Windows/Linux with CPU fallback."""
    sys_name = os_name or normalize_os()
    if sys_name == "windows":
        ps = run_cmd([
            "powershell", "-NoProfile", "-Command",
            (
                "Get-CimInstance Win32_PhysicalMemory -ErrorAction SilentlyContinue | "
                "ForEach-Object { \"$($_.SMBIOSMemoryType)|$($_.MemoryType)|$($_.ConfiguredClockSpeed)|$($_.Speed)\" }"
            ),
        ])
        for line in ps.splitlines():
            parts = [p.strip() for p in line.split("|")]
            if len(parts) < 4:
                continue
            smbios = int(parts[0]) if parts[0].isdigit() else None
            mtype = int(parts[1]) if parts[1].isdigit() else None
            spd = int(parts[2]) if parts[2].isdigit() and int(parts[2]) > 0 else (
                int(parts[3]) if parts[3].isdigit() and int(parts[3]) > 0 else None
            )
            parsed = parse_smbios_memory_type(smbios, mtype, spd)
            if parsed:
                return parsed
    elif sys_name == "linux":
        # 1. EDAC sysfs (often readable by non-root users on AMD/Intel Linux)
        try:
            edac_root = "/sys/devices/system/edac/mc"
            if os.path.isdir(edac_root):
                for mc in sorted(os.listdir(edac_root)):
                    mc_dir = os.path.join(edac_root, mc)
                    if not os.path.isdir(mc_dir):
                        continue
                    for entry in sorted(os.listdir(mc_dir)):
                        p = os.path.join(mc_dir, entry, "mem_type")
                        if os.path.isfile(p):
                            with open(p, "r", encoding="utf-8", errors="ignore") as f:
                                txt = f.read().strip().upper()
                            m = re.search(r"(LPDDR5X|LPDDR5|LPDDR4|DDR5|DDR4|DDR3)", txt)
                            if m:
                                return m.group(1)
        except Exception:
            pass
        # 2. dmidecode (works when root or CAP_SYS_RAWIO)
        dmi_out = run_cmd(["dmidecode", "-t", "memory"], timeout=3.0)
        if dmi_out:
            parsed = _parse_dmidecode_ram_type(dmi_out)
            if parsed:
                return parsed

    return infer_ram_type_from_cpu(cpu_raw)


def detect_hardware() -> Dict[str, Any]:
    """Collect hardware specs ONLY (no hostname, username, UUID, serial, or paths)."""
    LAST_DETECT_NOTES.clear()
    os_name = normalize_os()
    ram_gb = detect_ram_gb()
    cpu_raw = detect_cpu_raw(os_name)

    # 1. Apple Silicon (unified memory)
    if os_name == "macos" and platform.machine() == "arm64":
        chip = cpu_raw or "Apple Silicon"
        disp = run_cmd(["system_profiler", "SPDisplaysDataType"])
        cores_match = re.search(r"Total Number of Cores:\s*(\d+)", disp)
        gpu_cores = int(cores_match.group(1)) if cores_match else None
        hw_raw = f"{chip} ({gpu_cores}-core GPU)" if gpu_cores else chip
        return {
            "kind": "unified",
            "hw_id": map_apple_id(chip, gpu_cores),
            "hw_raw": hw_raw,
            "cpu_raw": chip,
            "gpu_count": 1,
            "vram_gb": None,
            "ram_gb": ram_gb,
            "ram_type": "Unified",
            "ram_channels": None,
            "os": os_name,
        }

    # 2. 收集各厂商显卡。NVIDIA 额外读取已用显存，用来判断模型实际加载在哪些卡上
    nv = parse_nvidia_smi(run_cmd([
        "nvidia-smi",
        "--query-gpu=name,memory.total,memory.used",
        "--format=csv,noheader,nounits",
    ]))
    if nv and "gb10" in nv[0]["name"].lower():
        # DGX Spark (GB10 unified memory)
        return {
            "kind": "unified",
            "hw_id": "dgxspark",
            "hw_raw": nv[0]["name"],
            "cpu_raw": cpu_raw,
            "gpu_count": len(nv),
            "vram_gb": None,
            "ram_gb": ram_gb or 128,
            "ram_type": "Unified",
            "ram_channels": None,
            "os": os_name,
        }

    def _gpu_spec(name: str, vram: Optional[int], count: int) -> Dict[str, Any]:
        return {
            "kind": "gpu",
            "hw_id": map_gpu_id(name, vram),
            "hw_raw": name,
            "cpu_raw": cpu_raw,
            "gpu_count": count,
            "vram_gb": vram or None,
            "ram_gb": ram_gb,
            "ram_type": detect_ram_type(os_name, cpu_raw),
            "ram_channels": None,
            "os": os_name,
        }

    other = detect_non_nvidia_gpus(os_name)
    aimax_id = map_aimax_id(cpu_raw)
    # 核显在 BIOS 里划了 8GB 以上显存时也不能当独立显卡
    other_dgpu = [
        g for g in other
        if "780m" not in g[0].lower()
        and not (aimax_id and _IGPU_AIMAX_NAME_RE.search(g[0].lower().strip()))
        and (map_gpu_id(g[0], g[1]) or (g[1] or 0) >= 8)
    ]

    nv_active = [g for g in nv if g["used_mb"] is not None and g["used_mb"] >= NV_ACTIVE_USED_MB]
    nv_known_idle = bool(nv) and all(g["used_mb"] is not None and g["used_mb"] < NV_ACTIVE_USED_MB for g in nv)

    if nv and not (nv_known_idle and other_dgpu):
        pool = nv_active or nv
        name, vram, count, others = choose_gpu_group([(g["name"], g["vram_gb"]) for g in pool])
        if nv_active and len(nv_active) < len(nv):
            _note(T(
                f"检测到 {len(nv)} 张 NVIDIA 显卡，其中 {len(nv_active)} 张已加载模型（显存占用 ≥{NV_ACTIVE_USED_MB // 1024}GB），按这 {len(nv_active)} 张中的同型号卡统计。",
                f"Found {len(nv)} NVIDIA GPUs, {len(nv_active)} of them with a model loaded (≥{NV_ACTIVE_USED_MB // 1024}GB VRAM used); counting the matching cards among those {len(nv_active)}.",
            ))
        mix = gpu_mix_from(pool) if (nv_active and others) else None
        if mix:
            _note(T(
                f"检测到多卡混搭且都已加载模型（{format_gpu_mix(mix)}），成绩会标记为混搭配置，不按单卡 {name} 排名。",
                f"Found a mixed multi-GPU setup with models loaded on all of them ({format_gpu_mix(mix)}); the result is marked as mixed and not ranked as {name}.",
            ))
        elif others:
            _note(T(
                f"检测到不同型号的显卡（{'、'.join(others)}），按 {name} ×{count} 统计；如不对请用 --hw-id / --gpu-count 手动指定。",
                f"Found other GPU models ({', '.join(others)}); counting as {name} ×{count}. If that is wrong, set --hw-id / --gpu-count.",
            ))
        if other_dgpu:
            _note(T(
                f"同时检测到非 NVIDIA 显卡（{'、'.join(g[0] for g in other_dgpu)}），按 NVIDIA 显卡统计；如模型实际跑在其它卡上请用 --hw-id 指定。",
                f"Also found non-NVIDIA GPUs ({', '.join(g[0] for g in other_dgpu)}); counting the NVIDIA GPUs. If the model runs on another card, set --hw-id.",
            ))
        spec = _gpu_spec(name, vram, count)
        if mix:
            spec["gpu_mix"] = mix
        return spec

    if nv and other_dgpu:
        _note(T(
            f"NVIDIA 显卡（{nv[0]['name']}）上未发现已加载的模型，按 {other_dgpu[0][0]} 统计；如不对请用 --hw-id 手动指定。",
            f"No model is loaded on the NVIDIA GPU ({nv[0]['name']}); counting {other_dgpu[0][0]} instead. If that is wrong, set --hw-id.",
        ))

    # 3. AMD Ryzen AI Max+ 395 / 388 (unified) on Linux/Windows
    if aimax_id and not other_dgpu:
        return {
            "kind": "unified",
            "hw_id": aimax_id,
            "hw_raw": cpu_raw,
            "cpu_raw": cpu_raw,
            "gpu_count": 1,
            "vram_gb": None,
            "ram_gb": detect_igpu_ram_gb(os_name, ram_gb),
            "ram_type": "Unified",
            "ram_channels": None,
            "os": os_name,
        }

    # 4. Radeon 780M 核显，和 CPU 共用内存
    if not other_dgpu and is_radeon_780m(cpu_raw, [g[0] for g in other]):
        return {
            "kind": "unified",
            "hw_id": "radeon780m",
            "hw_raw": cpu_raw or other[0][0],
            "cpu_raw": cpu_raw,
            "gpu_count": 1,
            "vram_gb": None,
            "ram_gb": detect_igpu_ram_gb(os_name, ram_gb),
            "ram_type": "Unified",
            "ram_channels": None,
            "os": os_name,
        }

    # 5. AMD / Intel GPU
    if other:
        name, vram, count, others = choose_gpu_group(other_dgpu or other)
        if others:
            _note(T(
                f"检测到不同型号的显卡（{'、'.join(others)}），按 {name} ×{count} 统计；如不对请用 --hw-id / --gpu-count 手动指定。",
                f"Found other GPU models ({', '.join(others)}); counting as {name} ×{count}. If that is wrong, set --hw-id / --gpu-count.",
            ))
        return _gpu_spec(name, vram, count)

    return {
        "kind": "gpu",
        "hw_id": None,
        "hw_raw": cpu_raw or "Unknown Hardware",
        "cpu_raw": cpu_raw,
        "gpu_count": 1,
        "vram_gb": None,
        "ram_gb": ram_gb,
        "ram_type": detect_ram_type(os_name, cpu_raw),
        "ram_channels": None,
        "os": os_name,
    }


# 显存占用达到该值的 NVIDIA 卡视为「已加载模型」（桌面/浏览器通常只占几百 MB）
NV_ACTIVE_USED_MB = 2048
# 最近一次硬件识别的提示（不会上传；CLI 打印、WebUI 写入日志）
LAST_DETECT_NOTES: List[str] = []


def _note(msg: str) -> None:
    if msg not in LAST_DETECT_NOTES:
        LAST_DETECT_NOTES.append(msg)


def parse_nvidia_smi(out: str) -> List[Dict[str, Any]]:
    """Parse `nvidia-smi --query-gpu=name,memory.total,memory.used --format=csv,noheader,nounits`."""
    gpus: List[Dict[str, Any]] = []
    for line in (out or "").splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 2 or not parts[0]:
            continue
        try:
            vram = max(1, round(float(parts[1]) / 1024))
        except ValueError:
            vram = 0
        used: Optional[int] = None
        if len(parts) >= 3:
            try:
                used = int(float(parts[2]))
            except ValueError:
                used = None  # e.g. "[N/A]"
        gpus.append({"name": parts[0], "vram_gb": vram, "used_mb": used})
    return gpus


def gpu_mix_from(gpus: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Group GPUs holding the model by model name: [{"name", "vram_gb", "count"}], largest first."""
    mix: List[Dict[str, Any]] = []
    for g in gpus:
        for m in mix:
            if m["name"] == g["name"]:
                m["count"] += 1
                break
        else:
            mix.append({"name": g["name"], "vram_gb": g.get("vram_gb"), "count": 1})
    for m in mix:
        # 服务端按各卡 hw_id 查带宽，核验混搭配置的物理速度上限
        m["hw_id"] = map_gpu_id(m["name"], m["vram_gb"])
    mix.sort(key=lambda m: (1 if m["hw_id"] else 0, m["vram_gb"] or 0), reverse=True)
    return mix


def format_gpu_mix(mix: List[Dict[str, Any]]) -> str:
    short = lambda n: re.sub(r"^(?:NVIDIA\s+)?(?:GeForce\s+)?", "", n).strip()
    return " + ".join(f"{short(m['name'])}" + (f" ×{m['count']}" if m["count"] > 1 else "") for m in mix)


def choose_gpu_group(cands: List[Tuple[str, Optional[int]]]) -> Tuple[str, Optional[int], int, List[str]]:
    """Pick the primary GPU model and count only cards of that same model.

    Mixed setups (e.g. 4090 + 3060) must not be reported as "4090 ×2". Prefers a card that maps
    to a known hw_id, then the largest VRAM. Returns (name, vram_gb, count, other_model_names).
    """
    order = sorted(
        range(len(cands)),
        key=lambda i: (1 if map_gpu_id(cands[i][0], cands[i][1]) else 0, cands[i][1] or 0, -i),
        reverse=True,
    )
    name, vram = cands[order[0]]
    count = sum(1 for c in cands if c[0] == name)
    others: List[str] = []
    for c in cands:
        if c[0] != name and c[0] not in others:
            others.append(c[0])
    return name, vram, count, others


# Windows：以当前「在位」的显示适配器（Win32_VideoController）为准，注册表只用来查 64 位显存大小。
# 直接枚举注册表会带出已拔掉/旧驱动残留的显卡记录，导致张数或型号识别错误。
_WIN_GPU_PS = (
    "$reg = Get-ItemProperty 'HKLM:\\SYSTEM\\ControlSet001\\Control\\Class\\{4d36e968-e325-11ce-bfc1-08002be10318}\\0*' "
    "-ErrorAction SilentlyContinue | Where-Object { $_.DriverDesc }; "
    "Get-CimInstance Win32_VideoController | Where-Object { $_.Name } | ForEach-Object { "
    "$v = $_; $n = $v.Name; "
    "$m = $reg | Where-Object { $_.DriverDesc -eq $n } | ForEach-Object { $_.'HardwareInformation.qwMemorySize' } "
    "| Where-Object { $_ } | Sort-Object -Descending | Select-Object -First 1; "
    "if (-not $m) { $m = $v.AdapterRAM }; \"$n|$m\" }"
)
_WIN_SKIP = ("microsoft basic", "microsoft remote", "virtual", "parsec", "citrix", "vmware", "nvidia")


def parse_windows_gpu_lines(text: str) -> List[Tuple[str, Optional[int]]]:
    """Parse 'name|bytes' lines from _WIN_GPU_PS into non-NVIDIA (name, vram_gb) pairs."""
    cands: List[Tuple[str, Optional[int]]] = []
    for line in (text or "").splitlines():
        if "|" not in line:
            continue
        name, ram_b = line.split("|", 1)
        name = name.strip()
        ram_b = ram_b.strip()
        if not name or any(sk in name.lower() for sk in _WIN_SKIP):
            continue
        vram = max(1, round(int(ram_b) / (1024 ** 3))) if ram_b.isdigit() and int(ram_b) > 0 else None
        cands.append((name, vram))
    return cands


def amdgpu_vram_bytes() -> List[int]:
    """VRAM size of each AMD GPU on Linux, from the amdgpu driver (for an iGPU: the RAM reserved for it)."""
    vram_bytes: List[int] = []
    try:
        drm_dir = "/sys/class/drm"
        if os.path.isdir(drm_dir):
            for entry in sorted(os.listdir(drm_dir)):
                if not re.fullmatch(r"card\d+", entry):
                    continue
                vp = os.path.join(drm_dir, entry, "device", "mem_info_vram_total")
                if os.path.isfile(vp):
                    with open(vp, "r", encoding="utf-8") as f:
                        raw_b = f.read().strip()
                        if raw_b.isdigit():
                            vram_bytes.append(int(raw_b))
    except Exception:
        pass
    return vram_bytes


def detect_non_nvidia_gpus(os_name: str) -> List[Tuple[str, Optional[int]]]:
    """AMD / Intel GPUs on Windows or Linux as (name, vram_gb) pairs."""
    if os_name == "windows":
        return parse_windows_gpu_lines(run_cmd(["powershell", "-NoProfile", "-Command", _WIN_GPU_PS]))
    if os_name == "linux":
        amd_smi = run_cmd(["amd-smi", "static", "--asic", "--vram", "--csv"]).splitlines()
        rocm = run_cmd(["rocm-smi", "--showproductname", "--csv"]).splitlines()
        rocm_mem = run_cmd(["rocm-smi", "--showmeminfo", "vram", "--csv"]).splitlines()
        pci = [
            l for l in run_cmd(["lspci"]).splitlines()
            if re.search(r"VGA|3D|Display", l, re.IGNORECASE) and "nvidia" not in l.lower()
        ]
        return parse_linux_non_nvidia_gpus(rocm, rocm_mem, amd_smi, pci, amdgpu_vram_bytes())
    return []


class BenchmarkStopped(KeyboardInterrupt):
    """The web page asked to stop. Handled like Ctrl+C, so nothing along the way swallows it."""


class StopSignal:
    """Stops a benchmark from another thread.

    While the server reads a long prompt the benchmark thread is blocked on the socket, so stop() also shuts that
    socket down: the thread wakes up at once and the server sees the client leave and can drop the request."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sock: Optional[socket.socket] = None
        self._stop = False
        self.raised = False   # 真的打断了测速；刚好测完才点停止时为 False

    def stop(self) -> None:
        with self._lock:
            self._stop = True
            self._shutdown()

    def watch(self, sock: Optional[socket.socket]) -> None:
        with self._lock:
            self._sock = sock
            if self._stop:
                self._shutdown()

    def _shutdown(self) -> None:
        try:
            if self._sock is not None:
                self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass   # 连接已经关了

    def check(self) -> None:
        if self._stop:
            self.raised = True
            raise BenchmarkStopped()


_STOP = threading.local()   # 只管当前测速线程发出的请求


@contextlib.contextmanager
def stoppable(signal: StopSignal) -> Any:
    signal.check()
    _STOP.signal = signal
    try:
        yield
    finally:
        _STOP.signal = None


def _check_stop() -> None:
    signal = getattr(_STOP, "signal", None)
    if signal:
        signal.check()


class _WatchedConnections:
    """urllib handler mixin: lets the current StopSignal see each socket as soon as it is connected."""

    def do_open(self, http_class: Any, req: Any, **kwargs: Any) -> Any:
        signal = getattr(_STOP, "signal", None)

        def connection(host: str, **kw: Any) -> Any:
            conn = http_class(host, **kw)
            connect = conn.connect

            def watched() -> None:
                connect()
                signal.watch(conn.sock)
            conn.connect = watched
            return conn
        return super().do_open(connection if signal else http_class, req, **kwargs)  # type: ignore[misc]


class _WatchedHTTPHandler(_WatchedConnections, urllib.request.HTTPHandler):
    pass


class _WatchedHTTPSHandler(_WatchedConnections, urllib.request.HTTPSHandler):
    pass


_NO_PROXY_OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}), _WatchedHTTPHandler(), _WatchedHTTPSHandler())


def _urlopen(req: urllib.request.Request, timeout: float = 15.0) -> Any:
    """Bypass system HTTP/SOCKS proxies for local endpoints while keeping proxy for external uploads."""
    if is_local_endpoint(req.full_url):
        return _NO_PROXY_OPENER.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def _extract_model_ids(data: Any) -> List[str]:
    if not isinstance(data, dict):
        return []
    raw_list = data.get("data") if isinstance(data.get("data"), list) else (
        data.get("models") if isinstance(data.get("models"), list) else []
    )
    out: List[str] = []
    for m in raw_list:
        if isinstance(m, dict):
            mid = m.get("id") or m.get("model") or m.get("name")
            if mid and str(mid) not in out:
                out.append(str(mid))
    return out


def http_json(url: str, payload: Optional[Dict[str, Any]] = None, headers: Optional[Dict[str, str]] = None, timeout: float = 15.0) -> Any:
    hdrs = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if headers:
        hdrs.update(headers)
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method="POST" if data is not None else "GET")
    with _urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


COMMON_PORTS = [8080, 17880, 9931, 11434, 1234, 1337, 8000, 30000, 8731, 8090, 8081, 8082, 18080, 8001, 9000, 5000]


def endpoint_candidates(raw: str) -> List[str]:
    """Generate ordered candidate local base URLs from flexible user input.

    Accepts:
      - '8080' or ':8080'                      (expands to http://127.0.0.1:8080/v1 & root)
      - '127.0.0.1:11434' / 'localhost:8080'   (auto-adds http:// and tries /v1 & root)
      - 'http://127.0.0.1:8080/v1'             (uses as-is)
      - 'http://127.0.0.1:8080/v1/chat/completions' (strips /chat/completions)
    """
    s = (raw or "").strip()
    if not s:
        return []
    m_port = re.fullmatch(r":?(\d{2,5})", s)
    if m_port:
        s = f"http://127.0.0.1:{m_port.group(1)}"
    elif not re.match(r"^https?://", s, re.IGNORECASE):
        s = "http://" + s
    s = s.rstrip("/")
    for suffix in ("/chat/completions", "/completions", "/models"):
        if s.lower().endswith(suffix):
            s = s[: -len(suffix)].rstrip("/")
            break

    parsed = urllib.parse.urlparse(s)
    scheme = parsed.scheme or "http"
    host = parsed.hostname or ""
    if not host:
        return [s]
    host_fmt = f"[{host}]" if ":" in host else host
    port = parsed.port
    path = (parsed.path or "").rstrip("/")

    cands: List[str] = []

    def add(url: str) -> None:
        u = url.rstrip("/")
        if u not in cands:
            cands.append(u)

    if port is not None:
        base = f"{scheme}://{host_fmt}:{port}"
        if path:
            add(f"{base}{path}")
            if not path.lower().endswith("/v1"):
                add(f"{base}{path}/v1")
        else:
            add(f"{base}/v1")
            add(base)
    else:
        base = f"{scheme}://{host_fmt}"
        if path:
            add(f"{base}{path}")
            if not path.lower().endswith("/v1"):
                add(f"{base}{path}/v1")
        else:
            add(f"{base}/v1")
            add(base)
            for p in COMMON_PORTS:
                add(f"{scheme}://{host_fmt}:{p}/v1")
                add(f"{scheme}://{host_fmt}:{p}")
    return cands


def local_only_err() -> str:
    return T(
        "为保证硬件规格真实可信，本工具仅支持在运行大模型的本机进行测速（仅允许 127.0.0.1 / localhost）。\n"
        "如推理服务运行在另一台电脑或服务器上，请直接到那台机器上（或通过 SSH 登录后）运行本脚本。",
        "To keep hardware specs trustworthy, this tool only benchmarks on the machine running the model "
        "(127.0.0.1 / localhost only).\n"
        "If the inference server runs on another computer or server, run this script there (e.g. over SSH).",
    )


class AuthRequiredError(RuntimeError):
    """Raised when a local inference server is found but requires an API key (HTTP 401/403)."""
    def __init__(self, endpoint: str, status_code: int = 401) -> None:
        self.endpoint = endpoint
        self.status_code = status_code
        super().__init__(
            T(f"已发现本机服务 {endpoint}，但该服务开启了 API Key 验证（HTTP {status_code}）。请传入 --api-key <密钥>。",
              f"Found a local server at {endpoint}, but it requires an API key (HTTP {status_code}). Pass --api-key <key>.")
        )


def resolve_endpoint(raw: str, api_key: Optional[str] = None, explicit_model: Optional[str] = None) -> Tuple[str, List[str]]:
    """Normalize and probe a user-supplied local endpoint (rejects non-local hosts)."""
    cands = endpoint_candidates(raw)
    if not cands:
        raise RuntimeError(T("接口地址不能为空。", "The endpoint address cannot be empty."))
    if not is_local_endpoint(cands[0]):
        raise ValueError(local_only_err())
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    last_err: Optional[Exception] = None
    auth_cand: Optional[Tuple[str, int]] = None
    empty_cand: Optional[str] = None
    for cand in cands:
        try:
            data = http_json(f"{cand}/models", headers=headers, timeout=2.5)
            models = _extract_model_ids(data)
            if models:
                return cand, [explicit_model] if explicit_model else models
            if explicit_model:
                return cand, [explicit_model]
            if empty_cand is None:
                empty_cand = cand
        except urllib.error.HTTPError as e:
            if e.code in (401, 403) and auth_cand is None:
                auth_cand = (cand, e.code)
            last_err = e
            continue
        except Exception as e:
            last_err = e
            continue
    if auth_cand:
        raise AuthRequiredError(auth_cand[0], auth_cand[1])
    if explicit_model:
        return cands[0], [explicit_model]
    if empty_cand:
        raise RuntimeError(
            T(f"已连接本机服务 {empty_cand}，但当前未加载任何模型（/models 返回空列表），请先在客户端中加载并启动模型。",
              f"Connected to the local server {empty_cand}, but no model is loaded (/models is empty). Load and start a model first.")
        )
    err_hint = T(f"（{last_err}）", f" ({last_err})") if last_err else ""
    raise RuntimeError(T(
        f"连不上本机接口 {raw}（已尝试 {', '.join(cands[:3])}{' 等' if len(cands) > 3 else ''}）。"
        f"请确认服务已启动并加载模型{err_hint}。",
        f"Cannot reach the local endpoint {raw} (tried {', '.join(cands[:3])}{' etc.' if len(cands) > 3 else ''}). "
        f"Make sure the server is running with a model loaded{err_hint}.",
    ))


_LLM_PROC_TIER1 = (
    "strata", "basalt", "llama", "ollama", "lmstudio", "lm-studio", "lms",
    "vllm", "sglang", "mlx", "maya", "radiance", "avalon", "kobold", "tabby", "jan",
    "ninfer", "seppia", "halocline", "xolotl", "qwen4_fast", "atomic",
    "gufo", "halogen", "loom-serve", "crimson", "amd-engine", "saber", "xenithium", "bline",
    "ds4-server", "freetoken", "colibri", "mtplx",
    "gpt4all", "localai", "exllama", "ik_llama", "llamafile",
)
_LLM_PROC_TIER2 = (
    "python", "python3", "pythonw", "uvicorn", "gunicorn",
    "node", "bun", "deno", "electron",
)
_SKIP_LISTEN_PROCS = (
    "svchost", "system", "lsass", "services", "wininit", "spoolsv",
    "searchhost", "msmpeng", "dashost", "winlogon", "csrss", "smss",
    "chrome", "msedge", "firefox", "safari", "brave", "opera",
    "clash", "v2ray", "mihomo", "sing-box", "shadowsocks", "xray",
    "wechat", "qq", "discord", "slack", "spotify", "steam", "epicgameslauncher",
    "mysqld", "postgres", "redis-server", "mongod", "nginx", "httpd", "sshd",
    "cupsd", "controlcenter", "rapportd", "airplayxpchelper", "mDNSResponder".lower(),
)


def _rank_listening_process(proc_name: str, is_loopback_only: bool = False) -> int:
    """Return priority rank (1=known LLM, 2=runtime, 3=other loopback, 4=other local, 0=skip)."""
    low = (proc_name or "").strip().lower()
    if low.endswith(".exe"):
        low = low[:-4]
    if low:
        if any(k in low for k in _LLM_PROC_TIER1):
            return 1
        if any(low == k or low.startswith(k) for k in _LLM_PROC_TIER2):
            return 2
        if any(low == k or low.startswith(k) for k in _SKIP_LISTEN_PROCS):
            return 0
        return 3 if is_loopback_only else 4
    return 3 if is_loopback_only else 0


def _is_loopback_bind(addr: str) -> bool:
    a = (addr or "").strip().strip("[]").split("%")[0].lower()
    return a == "::1" or a.startswith("127.")


def _normalize_listen_hosts(addr: str) -> List[str]:
    """Map a listening bind address to loopback probe host(s)."""
    a = (addr or "").strip().strip("[]").split("%")[0].lower()
    if a in ("", "0.0.0.0", "*"):
        return ["127.0.0.1"]
    if a.startswith("127."):
        return [a]
    if a == "::":
        return ["127.0.0.1", "[::1]"]
    if a == "::1":
        return ["[::1]", "127.0.0.1"]
    if _is_own_interface_ip(a):
        return [f"[{a}]" if ":" in a else a]
    return []


def _parse_windows_tasklist(csv_output: str) -> Dict[str, str]:
    """Parse 'tasklist /FO CSV /NH' into {pid_str: process_name}."""
    pid_map: Dict[str, str] = {}
    for row in csv.reader((csv_output or "").splitlines()):
        if len(row) >= 2:
            name = row[0].strip()
            pid = row[1].strip()
            if pid.isdigit() and name:
                pid_map[pid] = name
    return pid_map


def _parse_windows_netstat(netstat_output: str, pid_map: Optional[Dict[str, str]] = None) -> List[Tuple[int, str, int]]:
    """Parse 'netstat -ano' TCP LISTENING rows into (rank, host, port)."""
    pm = pid_map or {}
    found: List[Tuple[int, str, int]] = []
    for line in (netstat_output or "").splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP":
            continue
        if parts[3].upper() != "LISTENING":
            continue
        m = re.match(r"^(.+):(\d+)$", parts[1])
        if not m:
            continue
        addr, port = m.group(1), int(m.group(2))
        if port < 1024 or port > 65535:
            continue
        pid = parts[4].strip()
        proc = pm.get(pid, "")
        rank = _rank_listening_process(proc, is_loopback_only=_is_loopback_bind(addr))
        if not rank:
            continue
        for h in _normalize_listen_hosts(addr):
            found.append((rank, h, port))
    return found


def _parse_windows_listening(ps_output: str) -> List[Tuple[int, str, int]]:
    """Parse 'LocalAddress|LocalPort|ProcessName' lines from PowerShell."""
    found: List[Tuple[int, str, int]] = []
    for line in (ps_output or "").splitlines():
        parts = line.strip().split("|")
        if len(parts) < 3:
            continue
        addr, port_s, proc = parts[0].strip(), parts[1].strip(), parts[2].strip()
        if not port_s.isdigit():
            continue
        port = int(port_s)
        if port < 1024 or port > 65535:
            continue
        rank = _rank_listening_process(proc, is_loopback_only=_is_loopback_bind(addr))
        if not rank:
            continue
        for h in _normalize_listen_hosts(addr):
            found.append((rank, h, port))
    return found


def _parse_macos_listening(lsof_output: str) -> List[Tuple[int, str, int]]:
    """Parse 'lsof -nP -iTCP -sTCP:LISTEN' output."""
    found: List[Tuple[int, str, int]] = []
    for line in (lsof_output or "").splitlines()[1:]:
        parts = line.split()
        if len(parts) < 2:
            continue
        proc = parts[0]
        addr_port = parts[-2] if parts[-1] == "(LISTEN)" else parts[-1]
        m = re.match(r"^(.+):(\d+)$", addr_port)
        if not m:
            continue
        addr, port = m.group(1), int(m.group(2))
        if port < 1024 or port > 65535:
            continue
        rank = _rank_listening_process(proc, is_loopback_only=_is_loopback_bind(addr))
        if not rank:
            continue
        for h in _normalize_listen_hosts(addr):
            found.append((rank, h, port))
    return found


def _parse_linux_listening(ss_output: str) -> List[Tuple[int, str, int]]:
    """Parse 'ss -tlnp' output."""
    found: List[Tuple[int, str, int]] = []
    for line in (ss_output or "").splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        m = re.match(r"^(.+):(\d+)$", parts[3])
        if not m:
            continue
        addr, port = m.group(1), int(m.group(2))
        if port < 1024 or port > 65535:
            continue
        is_lb = _is_loopback_bind(addr)
        names = re.findall(r'\(\("([^"]+)"', line)
        best_rank = 0
        if names:
            for nm in names:
                r = _rank_listening_process(nm, is_loopback_only=is_lb)
                if r and (best_rank == 0 or r < best_rank):
                    best_rank = r
        else:
            best_rank = _rank_listening_process("", is_loopback_only=is_lb)
        if not best_rank:
            continue
        for h in _normalize_listen_hosts(addr):
            found.append((best_rank, h, port))
    return found


_LISTEN_RANKS: Dict[int, int] = {}   # 上次扫描时每个端口的进程级别，见 _rank_listening_process


def _discover_listening_endpoints(exclude_urls: Optional[set] = None, max_endpoints: int = 40) -> List[str]:
    """Best-effort discovery of local listening ports (process name only, fast native tools)."""
    os_name = normalize_os()
    entries: List[Tuple[int, str, int]] = []
    if os_name == "windows":
        ns_out = run_cmd(["netstat", "-ano"], timeout=3.0)
        tl_out = run_cmd(["tasklist", "/FO", "CSV", "/NH"], timeout=3.0)
        entries = _parse_windows_netstat(ns_out, _parse_windows_tasklist(tl_out))
    elif os_name == "macos":
        lsof_out = run_cmd(["lsof", "-nP", "-iTCP", "-sTCP:LISTEN"], timeout=2.5)
        entries = _parse_macos_listening(lsof_out)
    elif os_name == "linux":
        ss_out = run_cmd(["ss", "-tlnp"], timeout=2.5)
        entries = _parse_linux_listening(ss_out)

    entries.sort(key=lambda x: (x[0], x[2]))
    _LISTEN_RANKS.clear()
    for rank, _host, port in entries:
        _LISTEN_RANKS.setdefault(port, rank)
    seen = set(exclude_urls or ())
    out: List[str] = []
    for _rank, host, port in entries:
        url = f"http://{host}:{port}/v1"
        if url in seen:
            continue
        seen.add(url)
        out.append(url)
        if len(out) >= max_endpoints:
            break
    return out


def _is_empty_models_payload(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    if isinstance(data.get("data"), list) and len(data["data"]) == 0:
        return True
    if isinstance(data.get("models"), list) and len(data["models"]) == 0:
        return True
    return False


# 最近一次自动扫描发现的全部本机推理服务：hits=[(endpoint, models)]，auth=[endpoint]（需要 API Key）
LAST_DISCOVERY: Dict[str, Any] = {"hits": [], "auth": [], "aliases": {}, "unknown_auth": [], "identity": {}}


def _port_of(url: str) -> Optional[int]:
    try:
        return urllib.parse.urlparse(url).port
    except Exception:
        return None


def discover_endpoint(
    api_key: Optional[str] = None,
    chooser: Optional[Callable[[List[Tuple[str, List[str]]], List[str]], Optional[str]]] = None,
) -> Tuple[str, List[str]]:
    """Scan common ports and local listening processes for OpenAI-compatible servers.

    Every server found is kept in LAST_DISCOVERY (several engines may run at once and compete for VRAM/RAM).
    With more than one and a chooser, the chooser picks; otherwise the first one (common ports first) is used.
    A chooser may return an endpoint that needs an API key; AuthRequiredError is then raised for it."""
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    auth_cands: List[Tuple[str, int]] = []
    empty_cand: Optional[str] = None

    def _probe_one(ep: str, timeout: float) -> Tuple[Optional[Tuple[str, List[str]]], Optional[Tuple[str, int]], Optional[str]]:
        ep_clean = ep.rstrip("/")
        root_clean = ep_clean.removesuffix("/v1") if hasattr(str, "removesuffix") else re.sub(r"/v1$", "", ep_clean)
        local_auth: Optional[Tuple[str, int]] = None
        local_empty: Optional[str] = None
        for cand in (ep_clean, root_clean):
            try:
                data = http_json(f"{cand}/models", headers=headers, timeout=timeout)
                models = _extract_model_ids(data)
                if models:
                    return (cand, models), None, local_empty
                if local_empty is None and _is_empty_models_payload(data):
                    local_empty = cand
            except urllib.error.HTTPError as e:
                # macOS 的隔空播放接收器占着 5000 / 7000 端口，任何请求都回 403，不是要 Key 的推理服务
                airplay = str((e.headers or {}).get("Server") or "").startswith("AirTunes")
                if e.code in (401, 403) and local_auth is None and not airplay:
                    local_auth = (cand, e.code)
                continue
            except Exception:
                continue   # 连不上、超时，或返回的不是 JSON（如桌面应用的网页前端）：都不是推理接口
        return None, local_auth, local_empty

    def _probe_list(endpoints: List[str], timeout: float) -> List[Tuple[str, List[str]]]:
        nonlocal empty_cand
        found: List[Tuple[str, List[str]]] = []
        if not endpoints:
            return found
        workers = min(16, len(endpoints))
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
            futures = [ex.submit(_probe_one, ep, timeout) for ep in endpoints]
            for fut in futures:
                hit, l_auth, l_empty = fut.result()
                if hit:
                    found.append(hit)
                elif l_auth:
                    auth_cands.append(l_auth)
                if empty_cand is None and l_empty:
                    empty_cand = l_empty
        return found

    hits = _probe_list(COMMON_ENDPOINTS, timeout=1.2)
    dynamic_eps = _discover_listening_endpoints(exclude_urls={e.rstrip("/") for e in COMMON_ENDPOINTS})
    if dynamic_eps:
        hits += _probe_list(dynamic_eps, timeout=1.0)

    # 同一端口只保留一条（同一服务可能同时在 /v1 和根路径上应答，或同时监听多个地址）
    seen_ports: set = set()
    uniq_hits: List[Tuple[str, List[str]]] = []
    for ep, models in hits:
        port = _port_of(ep)
        if port in seen_ports:
            continue
        seen_ports.add(port)
        uniq_hits.append((ep, models))
    uniq_auth: List[str] = []
    for ep, _code in auth_cands:
        port = _port_of(ep)
        if port in seen_ports:
            continue
        seen_ports.add(port)
        uniq_auth.append(ep)
    uniq_hits, uniq_auth, aliases = group_service_ports(uniq_hits, uniq_auth, api_key=api_key)
    LAST_DISCOVERY["hits"], LAST_DISCOVERY["auth"], LAST_DISCOVERY["aliases"] = uniq_hits, uniq_auth, aliases

    if uniq_hits and chooser and len(uniq_hits) + len(uniq_auth) > 1:  # (several DIFFERENT servers)
        picked = chooser(uniq_hits, uniq_auth)
        for ep, models in uniq_hits:
            if ep == picked:
                return ep, models
        if picked in uniq_auth:
            raise AuthRequiredError(picked, 401)
    if uniq_hits:
        return uniq_hits[0]

    # 编辑器等软件的内部端口也会回 401 / 403：不在常用端口上、进程名也看不出是推理服务的，只提一句，不当成要 Key 的模型服务
    common_ports = {_port_of(e) for e in COMMON_ENDPOINTS}
    unknown = LAST_DISCOVERY.get("unknown_auth") or []
    doubtful = [e for e in unknown if _port_of(e) not in common_ports and _LISTEN_RANKS.get(_port_of(e) or 0, 0) >= 3]
    doubtful_ports = _sep().join(str(_port_of(e)) for e in doubtful[:3])
    keyed = uniq_auth or [e for e in unknown if e not in doubtful]
    if keyed:
        raise AuthRequiredError(keyed[0], 401)
    if empty_cand:
        raise RuntimeError(
            T(f"已发现本机服务 {empty_cand}，但当前未加载任何模型（/models 返回空列表），请先在客户端中加载并启动模型。",
              f"Found the local server {empty_cand}, but no model is loaded (/models is empty). Load and start a model first.")
        )
    raise RuntimeError(T(
        "未在本机常见端口及本地推理进程中发现已启动的 OpenAI 兼容服务。\n"
        "  · 如果你使用的是 Strata / LM Studio 等桌面客户端，请确认已加载模型并开启本地 API 服务；\n"
        "  · 如果使用了自定义端口，可在下方直接输入端口号（如 8080 或 17880）。",
        "No running OpenAI-compatible server found on common local ports or among local inference processes.\n"
        "  · If you use a desktop app such as Strata / LM Studio, load a model and enable its local API server;\n"
        "  · If you use a custom port, type the port number below (e.g. 8080 or 17880).",
    ) + (T(f"\n  · 端口 {doubtful_ports} 需要 API Key，但看不出是不是模型服务；如果是，请输入端口号。",
           f"\n  · Port {doubtful_ports} needs an API key but does not look like a model server; if it is one, type its number.")
         if doubtful_ports else ""))


def _health_identity(endpoint: str) -> Tuple[Optional[str], Optional[str]]:
    """(engine, model) from a server's /health without any API key (Strata / Basalt answer it even when
    the rest of the API needs a key). (None, None) when it does not say."""
    root = re.sub(r"/v1$", "", endpoint.rstrip("/"), flags=re.IGNORECASE)
    try:
        data = http_json(f"{root}/health", timeout=1.5)
    except Exception:
        data = None
    if not isinstance(data, dict):
        # Unsloth Studio / Desktop 的 /api/health 不要 Key 也会回 service 和 studio_root_id（不报模型）
        try:
            data = http_json(f"{root}/api/health", timeout=1.5)
        except Exception:
            return None, None
        if isinstance(data, dict) and "studio_root_id" in data and "unsloth" in str(data.get("service") or "").lower():
            return "unsloth", None
        return None, None
    eng = infer_engine_from_text(str(data.get("service") or "")) if data.get("service") else None
    model = data.get("model") if isinstance(data.get("model"), str) else None
    return eng, model


def _same_model(a: Optional[str], b: Optional[str]) -> bool:
    """Model names of one server seen through two ports: equal, or one is the tail of the other
    ('iq3_s' from a desktop app's proxy vs 'qwen3.8-flash-next-iq3_s' from the engine itself)."""
    if not a or not b:
        return False
    x, y = a.strip().lower(), b.strip().lower()
    return x == y or x.endswith(y) or y.endswith(x)


def group_service_ports(
    hits: List[Tuple[str, List[str]]], auth: List[str], api_key: Optional[str] = None,
) -> Tuple[List[Tuple[str, List[str]]], List[str], Dict[str, str]]:
    """Fold several ports of ONE inference server into one entry.

    A desktop app may forward /v1/* from its own port (keyless) to the engine's port (keyed): the same engine and
    model on both is one server, reached through the keyless port. A keyed port that does not say what it is (every
    path 401) is not counted as an inference server; it is kept in LAST_DISCOVERY["unknown_auth"] only as a last
    resort. Returns (hits, auth, aliases) where aliases maps a folded port's endpoint to the one kept."""
    ident: Dict[str, Tuple[Optional[str], Optional[str]]] = {}
    for ep, models in hits:
        eng = probe_server(ep, models[0] if models else "", api_key=api_key).get("engine")
        h_eng, h_model = _health_identity(ep)
        ident[ep] = (eng or h_eng, models[0] if models else h_model)
    for ep in auth:
        ident[ep] = _health_identity(ep)

    groups: List[List[str]] = []
    for ep in [e for e, _m in hits] + list(auth):
        eng, model = ident[ep]
        for g in groups:
            g_eng, g_model = ident[g[0]]
            if eng and eng == g_eng and _same_model(model, g_model):
                g.append(ep)
                break
        else:
            groups.append([ep])

    models_of = dict(hits)
    out_hits: List[Tuple[str, List[str]]] = []
    out_auth: List[str] = []
    unknown_auth: List[str] = []
    aliases: Dict[str, str] = {}
    for g in groups:
        keep = next((e for e in g if e in models_of), g[0])   # a keyless port first
        for e in g:
            if e != keep:
                aliases[e] = keep
        if keep in models_of:
            out_hits.append((keep, models_of[keep]))
        elif ident[keep][0]:
            out_auth.append(keep)
        else:
            unknown_auth.append(keep)
    LAST_DISCOVERY["unknown_auth"] = unknown_auth
    LAST_DISCOVERY["identity"] = ident
    return out_hits, out_auth, aliases


def other_running_services(chosen_endpoint: str) -> List[str]:
    """Other local inference servers found by the last scan (they compete for VRAM / RAM and lower the scores)."""
    chosen_port = _port_of(chosen_endpoint)
    out: List[str] = []
    for ep, _models in LAST_DISCOVERY.get("hits") or []:
        if _port_of(ep) != chosen_port:
            out.append(ep)
    for ep in LAST_DISCOVERY.get("auth") or []:
        if _port_of(ep) != chosen_port:
            out.append(ep)
    return out


def describe_service(endpoint: str, models: List[str], api_key: Optional[str] = None) -> str:
    rep = probe_server(endpoint, models[0] if models else "", api_key=api_key)
    eng = rep.get("runtime") or rep.get("engine") or T("未知引擎", "unknown engine")
    port = _port_of(endpoint)
    first = models[0] if models else "?"
    more = T(f" 等 {len(models)} 个模型", f" ({len(models)} models)") if len(models) > 1 else ""
    return f"{T('端口', 'port')} {port} · {eng} · {first}{more}"


def choose_service_interactive(hits: List[Tuple[str, List[str]]], auth: List[str]) -> Optional[str]:
    """Let the person pick which of several running inference servers to test."""
    rows: List[Tuple[str, str]] = [(ep, describe_service(ep, models)) for ep, models in hits]
    ident = LAST_DISCOVERY.get("identity") or {}
    for ep in auth:
        eng, model = ident.get(ep, (None, None))
        what = " · ".join(x for x in (eng, model) if x)
        rows.append((ep, f"{T('端口', 'port')} {_port_of(ep)}{' · ' + what if what else ''} · {T('需要 API Key', 'API key required')}"))
    print(T("\n◆ 本机发现多个推理服务，请选择要测速的那个：", "\n◆ Found several local inference servers. Which one should be tested?"), file=sys.stderr)
    for idx, (_ep, label) in enumerate(rows, 1):
        print(f"   {idx}) {label}", file=sys.stderr)
    pick = _ask_int(T("请输入编号", "Enter a number"), 1) or 1
    return rows[min(max(1, pick), len(rows)) - 1][0]


# ---------------------------------------------------------------------------
# 推理服务「自报信息」探测：按一张声明式规则表，从引擎自己的接口读取引擎 / 版本 / 量化 / KV / 草稿器。
# 规则只描述「去哪个本机地址、读哪个字段」，不写死任何引擎分支；引擎改了字段名，只需改规则表。
# 规则表内置一份（与仓库里的 probe-rules.json 相同），启动时会尝试从天梯图服务端拉取最新版，拉不到就用内置的。
# 远程规则只能发 GET 请求读本机接口（POST 仅限白名单里的只读查询接口），读到的值只在内存里解析，路径等原文从不上传。
# ---------------------------------------------------------------------------
DEFAULT_PROBE_RULES_URL = "https://itbanana.com/api/llm-speedtest/probe-rules"
PROBE_RULES_VERSION = 1
# 每次改规则加 1（同时更新 probe-rules.json 和网站的副本）；服务端的规则比脚本自带的旧时不采用
PROBE_RULES_REVISION = 2
# 远程规则允许的 POST 接口（只读查询；绝不允许 /models/load、/api/pull 这类会改变服务状态的接口）
_PROBE_POST_ALLOWED = ("/api/show",)
_PROBE_FIELDS = ("runtime", "engine_version", "kv", "quant", "drafter", "model_hint")
_PROBE_MAPS = ("str", "engine_text", "version_text", "drafter", "after_dot", "lmstudio")

# 字段说明：
#   field  要识别的项；runtime（具体服务，如 ollama / lmstudio / maya）最先确定，其余规则可用 only 限定在某些 runtime 上；
#          带 only 的 runtime 规则在认出服务后才看，用来细分（如 ollama -> ollama-mlx）
#   get / text / post  读取的本机路径（相对服务根地址，不带 /v1）；text 表示按纯文本读取（如 vLLM 的 Prometheus /metrics）
#   key    JSON 字段路径，用点分隔；数字是数组下标，@model 表示数组里 id/name 等于当前模型的那一项
#   has    要求这些字段都存在（用于凭特有字段认出某个服务）
#   value  条件满足时直接取这个值；null  字段存在但为 null 时取这个值（如 SGLang 未开投机解码时 speculative_algorithm 为 null）
#   equals 要求 key 取到的值恰好等于它（如 Unsloth 的 is_gguf 为 true）才算命中
#   contains / regex  text 规则：包含某段文字 / 用正则取第一个分组
#   map    取值后的转换：engine_text / version_text / drafter / after_dot / lmstudio
# 同一 field 按顺序取第一个有结果的规则，所以「更权威」的规则要放前面。
BUILTIN_PROBE_RULES: Dict[str, Any] = {
    "version": PROBE_RULES_VERSION,
    "revision": PROBE_RULES_REVISION,
    "rules": [
        # ---- runtime：具体是哪个服务（先认「自报身份」最明确的；Maya 的 /props 会自称 Strata，必须排在 /props 之前）
        # Xolotl 的 service 仍写 "strata"，真名在 service_name 和 /props 的 build_info 里，所以要排在 service 之前
        {"field": "runtime", "get": "/health", "key": "service_name", "map": "engine_text"},
        {"field": "runtime", "get": "/v1/status", "key": "service_name", "map": "engine_text"},
        {"field": "runtime", "text": "/props", "regex": "\"build_info\"\\s*:\\s*\"(Xolotl)\\b", "map": "engine_text"},
        {"field": "runtime", "get": "/health", "key": "service", "map": "engine_text"},
        {"field": "runtime", "get": "/v1/status", "key": "service", "map": "engine_text"},
        {"field": "runtime", "get": "/health", "has": ["model_label", "mcp_tools"], "value": "maya"},
        {"field": "runtime", "get": "/get_server_info", "has": ["speculative_algorithm"], "value": "sglang"},
        {"field": "runtime", "get": "/server_info", "has": ["speculative_algorithm"], "value": "sglang"},
        # Unsloth Studio / Desktop：带 Key 时 /api/inference/status 说清跑的是 GGUF（llama.cpp）还是 MLX；
        # 它的 /props 会把 build_info 改写成 unsloth-studio/<版本>，所以必须排在 /props 之前
        {"field": "runtime", "get": "/api/inference/status", "key": "is_gguf", "equals": True, "value": "unsloth"},
        {"field": "runtime", "get": "/api/inference/status", "key": "is_mlx", "equals": True, "value": "unsloth-mlx"},
        {"field": "runtime", "get": "/api/health", "has": ["studio_root_id", "service"], "value": "unsloth"},
        # Radiance：/version 自报 engine，且它的 /props 模仿 llama-server，所以要排在 /props 之前
        {"field": "runtime", "get": "/version", "key": "engine", "map": "engine_text"},
        # Gufo、Saber、B-Line、ds4、FreeToken、colibri、MTPLX 的 owned_by 就是引擎名（B-Line 自称 xenithium）；B-Line 的 /metrics 带 vllm: 指标，
        # Gufo 和 Halogen 的 /props、/metrics 模仿 llama.cpp，所以都要排在那几条之前
        {"field": "runtime", "text": "/v1/models", "regex": "\"owned_by\"\\s*:\\s*\"(gufo|saber|xenithium|ds4\\.c|FreeToken|colibri|mtplx)\"",
         "map": "engine_text"},
        {"field": "runtime", "text": "/metrics", "contains": "halogen:", "value": "halogen"},
        {"field": "runtime", "text": "/metrics", "contains": "loom_serve_", "value": "loom"},
        {"field": "runtime", "text": "/metrics", "contains": "amd_engine_", "value": "crimson"},
        {"field": "runtime", "get": "/props", "key": "build_info", "map": "engine_text"},
        # Avalon（llama.cpp 的分叉）的 build_info 和上游一样，只能靠 /metrics 的 avalon: 指标（要开 --metrics）
        # 或 /props 里官方模型文件名带的 -Avalon- 认出来
        {"field": "runtime", "text": "/metrics", "contains": "avalon:", "value": "avalon"},
        {"field": "runtime", "text": "/props", "regex": "(?i)\"model_path\"\\s*:\\s*\"[^\"]*?(?<![a-z0-9])(avalon)(?![a-z0-9])",
         "map": "engine_text"},
        {"field": "runtime", "get": "/api/v0/models", "key": "data.0.compatibility_type", "map": "lmstudio"},
        {"field": "runtime", "get": "/api/version", "has": ["version"], "value": "ollama"},
        {"field": "runtime", "text": "/metrics", "contains": "vllm:", "value": "vllm"},
        # 桌面应用的转发端口（如 Strata 应用的 47831）只转发 /v1/*，靠 /v1/models 的 owned_by 认出背后的引擎
        {"field": "runtime", "get": "/v1/models", "key": "data.0.owned_by", "map": "engine_text"},
        # 带 only 的 runtime 规则在认出服务之后才看，用来细分。Ollama 在 Mac 上用 MLX 跑 safetensors 模型（GGUF 仍走
        # llama.cpp）：新版 /api/ps 和 /api/show 直接报 runner；旧版（0.19 起）只能看 details.format，
        # Ollama 内部也是凭 format 为 safetensors 判定走 MLX 的
        {"field": "runtime", "only": ["ollama"], "get": "/api/ps", "key": "models.@model.runner", "equals": "mlx",
         "value": "ollama-mlx"},
        {"field": "runtime", "only": ["ollama"], "post": "/api/show", "body": {"model": "{model}"},
         "key": "details.runner", "equals": "mlx", "value": "ollama-mlx"},
        {"field": "runtime", "only": ["ollama"], "post": "/api/show", "body": {"model": "{model}"},
         "key": "details.format", "equals": "safetensors", "value": "ollama-mlx"},
        # ---- engine_version
        {"field": "engine_version", "only": ["maya", "freetoken"], "get": "/health", "key": "version"},
        {"field": "engine_version", "get": "/metrics", "key": "engine.version"},
        {"field": "engine_version", "only": ["sglang"], "get": "/get_server_info", "key": "version"},
        {"field": "engine_version", "only": ["sglang"], "get": "/server_info", "key": "version"},
        {"field": "engine_version", "only": ["vllm", "radiance"], "get": "/version", "key": "version"},
        {"field": "engine_version", "only": ["ollama", "ollama-mlx"], "get": "/api/version", "key": "version"},
        {"field": "engine_version", "only": ["unsloth"], "get": "/api/inference/status", "key": "llama_cpp_installed_tag",
         "map": "version_text"},
        {"field": "engine_version", "only": ["saber"], "get": "/v1/stats", "key": "system_fingerprint", "map": "version_text"},
        # B-Line 的 /version 是写死的服务端版本，和发布版本号对不上；只认 /v1/models 里的 build
        {"field": "engine_version", "only": ["bline"], "get": "/v1/models", "key": "data.0.build", "map": "version_text"},
        {"field": "engine_version", "get": "/props", "key": "build_info", "map": "version_text"},
        # ---- kv：KV cache 精度
        {"field": "kv", "get": "/metrics", "key": "engine.kv"},
        {"field": "kv", "only": ["sglang"], "get": "/get_server_info", "key": "kv_cache_dtype"},
        {"field": "kv", "only": ["sglang"], "get": "/server_info", "key": "kv_cache_dtype"},
        {"field": "kv", "only": ["splash"], "get": "/status", "key": "identity.kv.format"},
        {"field": "kv", "only": ["seppia"], "get": "/v1/stats", "key": "kv.format"},
        # qwen4_fast 把 KV 写在 backend 描述里，如 "iq3_xxs (kv=int8, max_seq=65536, ...)"；用 --engine-cmd 启动时只有 "custom (...)"
        {"field": "kv", "only": ["qwen4_fast"], "text": "/health", "regex": "\"backend\"\\s*:\\s*\"[^\"]*\\bkv=(\\w+)"},
        {"field": "kv", "only": ["unsloth-mlx"], "get": "/api/inference/status", "key": "mlx_kv_quant"},
        {"field": "kv", "only": ["vllm"], "text": "/metrics", "regex": "cache_dtype=\"([^\"]+)\""},
        # ---- quant：引擎自己报的量化（文件名里的 GSQ-RCO / UD- 前缀会在后面合并回来）
        {"field": "quant", "get": "/metrics", "key": "engine.quant"},
        {"field": "quant", "only": ["maya"], "get": "/health", "key": "model_label", "map": "after_dot"},
        {"field": "quant", "only": ["sglang"], "get": "/get_server_info", "key": "quantization"},
        {"field": "quant", "only": ["sglang"], "get": "/server_info", "key": "quantization"},
        {"field": "quant", "only": ["radiance"], "get": "/server_info", "key": "engine.quant"},
        {"field": "quant", "only": ["lmstudio", "lmstudio-mlx"], "get": "/api/v0/models", "key": "data.@model.quantization"},
        {"field": "quant", "only": ["ollama", "ollama-mlx"], "post": "/api/show", "body": {"model": "{model}"},
         "key": "details.quantization_level"},
        {"field": "quant", "only": ["unsloth", "unsloth-mlx"], "get": "/api/inference/status", "key": "gguf_variant"},
        # qwen4_fast 的 track 是权重档位；metal 档固定加载 iq3_xxs 权重。接口不说权重是不是 GSQ-RCO，所以不补前缀
        {"field": "quant", "only": ["qwen4_fast"], "get": "/health", "key": "track", "equals": "iq3_xxs", "value": "IQ3_XXS"},
        {"field": "quant", "only": ["qwen4_fast"], "get": "/health", "key": "track", "equals": "ud_iq4_xs", "value": "UD-IQ4_XS"},
        {"field": "quant", "only": ["qwen4_fast"], "get": "/health", "key": "track", "equals": "nvfp4", "value": "NVFP4"},
        {"field": "quant", "only": ["qwen4_fast"], "get": "/health", "key": "track", "equals": "metal", "value": "IQ3_XXS"},
        # ---- drafter：实际在跑的草稿器（MTP / DFlash2 / DSpark / EAGLE ...），off 表示没开
        {"field": "drafter", "get": "/metrics", "key": "engine.drafting", "map": "drafter"},
        {"field": "drafter", "get": "/metrics", "key": "engine.speculation", "map": "drafter"},
        {"field": "drafter", "only": ["sglang"], "get": "/get_server_info", "key": "speculative_algorithm",
         "map": "drafter", "null": "off"},
        {"field": "drafter", "only": ["sglang"], "get": "/server_info", "key": "speculative_algorithm",
         "map": "drafter", "null": "off"},
        {"field": "drafter", "only": ["radiance"], "get": "/server_info", "key": "engine.speculation.drafter",
         "map": "drafter"},
        {"field": "drafter", "only": ["radiance"], "get": "/server_info", "key": "engine.speculation.enabled",
         "map": "drafter"},
        # Seppia 的 timings 没有 draft_n（只有接受数），草稿器以 /v1/stats 为准
        {"field": "drafter", "only": ["seppia"], "get": "/v1/stats", "key": "drafter.kind", "map": "drafter"},
        # NInfer 的 /props 只说有没有开投机解码，不说是哪种草稿器：没开时记为 off，开了就看 timings 的草稿统计
        {"field": "drafter", "only": ["ninfer"], "get": "/props", "key": "default_generation_settings.speculative",
         "equals": False, "value": "off"},
        # qwen4_fast 的 mode：hybrid（默认）/ dflash2 / nospec（不开投机解码）
        {"field": "drafter", "only": ["qwen4_fast"], "get": "/health", "key": "mode", "map": "drafter"},
        # B-Line 的 drafter 是一段自由文字，只取认识的草稿器名
        {"field": "drafter", "only": ["bline"], "text": "/v1/models",
         "regex": "(?i)\"drafter\"\\s*:\\s*\"[^\"]*?(dflash2?|mtp|dspark|eagle3?)", "map": "drafter"},
        # MTPLX 的 generation_mode：mtp / ar（不开投机解码）/ block-drafter（另一种草稿器，不猜名字，看 timings 的草稿统计）
        {"field": "drafter", "only": ["mtplx"], "get": "/health", "key": "generation_mode", "equals": "mtp", "value": "mtp"},
        {"field": "drafter", "only": ["mtplx"], "get": "/health", "key": "generation_mode", "equals": "ar", "value": "off"},
        {"field": "drafter", "only": ["ollama", "ollama-mlx"], "value": "off"},
        # ---- model_hint：帮助匹配天梯图模型的名字（只在内存里用）
        {"field": "model_hint", "only": ["maya"], "get": "/health", "key": "model_label"},
        {"field": "model_hint", "only": ["sglang"], "get": "/get_server_info", "key": "model_path"},
        {"field": "model_hint", "only": ["sglang"], "get": "/server_info", "key": "model_path"},
        # ds4 跑 DeepSeek V4 Pro 时，模型列表第一个仍是 deepseek-v4-flash，真实型号只在 name 里
        {"field": "model_hint", "only": ["ds4"], "get": "/v1/models", "key": "data.0.name"},
        {"field": "model_hint", "only": ["unsloth", "unsloth-mlx"], "get": "/api/inference/status", "key": "active_model"},
    ],
}

# runtime -> 上传到天梯图的 engine 取值（Ollama / LM Studio / Unsloth 沿用一直以来归入 llamacpp 的约定）
_RUNTIME_TO_ENGINE = {"ollama": "llamacpp", "ollama-mlx": "mlx", "lmstudio": "llamacpp", "lmstudio-mlx": "mlx",
                      "unsloth": "llamacpp", "unsloth-mlx": "mlx"}
_KNOWN_ENGINES = tuple(e["id"] for e in ENGINES)

_PROBE_RULES_CACHE: Optional[Dict[str, Any]] = None
_PROBE_RULES_SOURCE = "builtin"
_PROBE_RESULT_CACHE: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
_MISSING = object()


def _valid_probe_path(p: Any) -> bool:
    return isinstance(p, str) and p.startswith("/") and "://" not in p and ".." not in p and len(p) <= 64


def sanitize_probe_rules(data: Any, allow_any_post: bool = False) -> Optional[Dict[str, Any]]:
    """Validate a (possibly remote) rule table. Unknown or unsafe rules are dropped; None when unusable."""
    if not isinstance(data, dict) or not isinstance(data.get("rules"), list):
        return None
    try:
        if int(data.get("version") or 0) != PROBE_RULES_VERSION:
            return None
    except (TypeError, ValueError):
        return None
    rules: List[Dict[str, Any]] = []
    for r in data["rules"][:200]:
        if not isinstance(r, dict) or r.get("field") not in _PROBE_FIELDS:
            continue
        if r.get("map") is not None and r.get("map") not in _PROBE_MAPS:
            continue
        srcs = [k for k in ("get", "text", "post") if k in r]
        if len(srcs) > 1:
            continue
        if srcs:
            path = r[srcs[0]]
            if not _valid_probe_path(path):
                continue
            if srcs[0] == "post" and not allow_any_post and path not in _PROBE_POST_ALLOWED:
                continue
        elif "value" not in r:
            continue
        if "only" in r and not (isinstance(r["only"], list) and all(isinstance(x, str) for x in r["only"])):
            continue
        if "equals" in r and not (r["equals"] is None or isinstance(r["equals"], (bool, int, float, str))):
            continue
        rules.append(r)
    if not rules:
        return None
    out: Dict[str, Any] = {"version": PROBE_RULES_VERSION, "rules": rules}
    if isinstance(data.get("revision"), int) and not isinstance(data["revision"], bool):
        out["revision"] = data["revision"]
    return out


def load_probe_rules() -> Dict[str, Any]:
    """Built-in rules, replaced by the leaderboard server's copy when it can be fetched and is not older
    (once per process).

    LLM_SPEEDTEST_PROBE_RULES=builtin keeps the built-in table; =<url> fetches from another address."""
    global _PROBE_RULES_CACHE, _PROBE_RULES_SOURCE
    if _PROBE_RULES_CACHE is not None:
        return _PROBE_RULES_CACHE
    rules = BUILTIN_PROBE_RULES
    source = "builtin"
    custom = os.environ.get("LLM_SPEEDTEST_PROBE_RULES", "").strip()
    url = custom or DEFAULT_PROBE_RULES_URL
    if url.lower() != "builtin" and url.lower().startswith(("http://", "https://")):
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": USER_AGENT})
            with _urlopen(req, timeout=2.0) as resp:
                remote = sanitize_probe_rules(json.loads(resp.read(512 * 1024).decode("utf-8")))
            # 服务端的副本可能还没跟上新版脚本：比自带的旧就不用，免得丢掉新引擎的规则（自己指定的地址除外）
            if remote and (custom or remote.get("revision", 0) >= PROBE_RULES_REVISION):
                rules, source = remote, "remote"
        except Exception:
            pass
    _PROBE_RULES_CACHE, _PROBE_RULES_SOURCE = rules, source
    return rules


def _dig(obj: Any, path: str, model: str = "") -> Any:
    cur = obj
    for part in path.split("."):
        if isinstance(cur, dict):
            if part not in cur:
                return _MISSING
            cur = cur[part]
        elif isinstance(cur, list):
            if part == "@model":
                hit = _MISSING
                for item in cur:
                    if isinstance(item, dict) and model and any(
                        str(item.get(k) or "") == model for k in ("id", "name", "model", "path")
                    ):
                        hit = item
                        break
                if hit is _MISSING:
                    return _MISSING
                cur = hit
            elif part.isdigit() and int(part) < len(cur):
                cur = cur[int(part)]
            else:
                return _MISSING
        else:
            return _MISSING
    return cur


def normalize_drafter(val: Any) -> Optional[str]:
    """Normalize a drafter / speculative-decoding report to mtp / dflash2 / dspark / eagle / lookup / draft / off."""
    if val is None:
        return None
    if isinstance(val, bool):
        return None if val else "off"
    if isinstance(val, (list, tuple)):
        names = [n for n in (normalize_drafter(x) for x in val) if n and n != "off"]
        seen: List[str] = []
        for n in names:
            for p in n.split("+"):
                if p not in seen:
                    seen.append(p)
        return "+".join(seen) if seen else "off"
    s = str(val).strip().lower()
    if s in ("", "off", "none", "no", "false", "0", "disabled", "null", "nospec"):
        return "off"
    aliases = {
        "mtp": "mtp", "nextn": "mtp", "deepseek_mtp": "mtp",
        "dflash": "dflash2", "dflash2": "dflash2", "dspark": "dspark", "dfly2": "dfly2",
        "dfly": "dfly2", "dfly2.1": "dfly2",   # Hy4.1-flash 自带的 DFly2.1，vLLM / SGLang 里叫 dfly
        "lookup": "lookup", "ngram": "lookup", "prompt_lookup": "lookup", "suffix": "lookup",
        "eagle": "eagle", "eagle3": "eagle", "medusa": "medusa",
        "draft": "draft", "draft_model": "draft", "standalone": "draft",
    }
    if s in aliases:
        return aliases[s]
    if "+" in s:
        return normalize_drafter(s.split("+"))
    cleaned = re.sub(r"[^a-z0-9_-]", "", s)[:24]
    return cleaned or None


def _apply_probe_map(name: Optional[str], v: Any) -> Any:
    if name == "drafter":
        return normalize_drafter(v)
    if isinstance(v, (dict, list)):
        return None
    s = str(v).strip()
    if not s:
        return None
    if name == "engine_text":
        return infer_engine_from_text(s)
    if name == "version_text":
        if s.lower().startswith("unsloth-studio"):
            return None   # Unsloth 改写过的 /props build_info 是应用自己的版本，不是 llama.cpp 的
        # 浅克隆后自己编译的 llama.cpp 构建号只有 b1 之类，没有意义，要连提交号一起留（b1-abc1234）；b0-unknown 等于没报
        m = (re.search(r"\bv?(\d+\.\d+(?:\.\d+)*)\b", s) or re.search(r"\b(b\d{3,})\b", s)
             or re.search(r"\b(b\d{1,2}-[0-9a-f]{7,40})\b", s))
        return m.group(1) if m else None
    if name == "after_dot":
        tail = re.split(r"\s*[·•|]\s*", s)[-1].strip()
        return tail if tail and tail != s else None
    if name == "lmstudio":
        return "lmstudio-mlx" if "mlx" in s.lower() else "lmstudio"
    return s[:64]


def probe_server(endpoint: str, model_name: str = "", api_key: Optional[str] = None,
                 refresh: bool = False) -> Dict[str, Any]:
    """Read what a LOCAL inference server says about itself, following the probe rule table.

    Returns {"runtime", "engine", "engine_version", "kv", "quant", "drafter", "model_hint", "sources"} with only
    the fields that were found. Values are parsed in memory; nothing here is ever uploaded as raw text."""
    if not endpoint or not is_local_endpoint(endpoint):
        return {}
    ep = endpoint.rstrip("/")
    key = (ep, model_name or "", api_key or "")
    if not refresh and key in _PROBE_RESULT_CACHE:
        return _PROBE_RESULT_CACHE[key]
    root = re.sub(r"/v1$", "", ep, flags=re.IGNORECASE)
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    bodies: Dict[Tuple[str, str], Optional[str]] = {}

    def _req_key(rule: Dict[str, Any]) -> Optional[Tuple[str, str]]:
        for kind in ("get", "text", "post"):
            if kind in rule:
                return ("POST" if kind == "post" else "GET", rule[kind])
        return None

    def _fetch(rk: Tuple[str, str], rule: Dict[str, Any]) -> Optional[str]:
        method, path = rk
        data = None
        hdrs = dict(headers)
        if method == "POST":
            body = json.loads(json.dumps(rule.get("body") or {}).replace("{model}", model_name or ""))
            data = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        for attempt in range(2):
            try:
                req = urllib.request.Request(f"{root}{path}", data=data, headers=hdrs, method=method)
                with _urlopen(req, timeout=1.5) as resp:
                    if getattr(resp, "status", 200) != 200:
                        return None
                    return resp.read(2 * 1024 * 1024).decode("utf-8", errors="ignore")
            except urllib.error.HTTPError:
                return None          # 404 / 401 等：这个服务没有该接口
            except Exception:
                # 连接被拒或重置（小型服务的连接队列很短，并发探测时偶尔挤不进去）：稍等再试一次
                if attempt == 0:
                    time.sleep(0.15)
        return None

    def _prefetch(rules: List[Dict[str, Any]]) -> None:
        todo: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for r in rules:
            rk = _req_key(r)
            if rk and rk not in bodies and rk not in todo:
                todo[rk] = r
        if not todo:
            return
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(todo))) as ex:
            futs = {rk: ex.submit(_fetch, rk, r) for rk, r in todo.items()}
            for rk, fut in futs.items():
                bodies[rk] = fut.result()

    def _eval(rule: Dict[str, Any]) -> Any:
        rk = _req_key(rule)
        if rk is None:
            return rule.get("value")
        raw = bodies.get(rk)
        if raw is None:
            return None
        if "text" in rule:
            if "contains" in rule:
                return rule.get("value") if str(rule["contains"]) in raw else None
            if "regex" in rule:
                try:
                    m = re.search(str(rule["regex"]), raw)
                except re.error:
                    return None
                return _apply_probe_map(rule.get("map"), m.group(1)) if m and m.groups() else None
            return None
        try:
            obj = json.loads(raw)
        except Exception:
            return None   # HTML 页面（如桌面应用的前端）或其它非 JSON：说明这不是要找的接口
        if not isinstance(obj, (dict, list)):
            return None
        if rule.get("has"):
            if not isinstance(obj, dict) or not all(k in obj for k in rule["has"]):
                return None
            if "key" not in rule:
                return rule.get("value")
        if "key" in rule:
            v = _dig(obj, str(rule["key"]), model_name or "")
            if v is _MISSING:
                return None
            if "equals" in rule and (v != rule["equals"] or type(v) is not type(rule["equals"])):
                return None
            if v is None:
                return rule.get("null")
            if "value" in rule:
                return rule["value"]
            return _apply_probe_map(rule.get("map"), v)
        return rule.get("value")

    rules = load_probe_rules().get("rules") or []
    out: Dict[str, Any] = {}
    sources: Dict[str, str] = {}

    def _src(rule: Dict[str, Any]) -> str:
        rk = _req_key(rule)
        if not rk:
            return "rule"
        return f"{rk[1]}" + (f" {rule['key']}" if rule.get("key") else "")

    # runtime 分两轮：先用不带 only 的规则认出是哪个服务，再用 only 限定在它身上的规则细分
    # （如 Ollama 跑的是 MLX 还是 llama.cpp），这样细分用的接口（含 POST /api/show）不会发给别的服务
    rt_rules = [r for r in rules if r.get("field") == "runtime" and not r.get("only")]
    _prefetch(rt_rules)
    for r in rt_rules:
        v = _eval(r)
        if v:
            out["runtime"] = str(v)
            sources["engine"] = _src(r)
            break
    if out.get("runtime"):
        refine = [r for r in rules if r.get("field") == "runtime" and out["runtime"] in (r.get("only") or [])]
        _prefetch(refine)
        for r in refine:
            v = _eval(r)
            if v:
                out["runtime"] = str(v)
                sources["engine"] = _src(r)
                break
    runtime = out.get("runtime")
    other = [r for r in rules if r.get("field") != "runtime" and (not r.get("only") or (runtime in r["only"]))]
    _prefetch(other)
    for r in other:
        f = r["field"]
        if f in out:
            continue
        v = _eval(r)
        if v is None or v == "":
            continue
        if f == "kv":
            v = normalize_kv_cache(str(v)) if str(v).strip().lower() not in ("auto", "none", "default") else None
            if not v:
                continue
        if f == "quant" and str(v).strip().lower() in QUANT_PLACEHOLDERS:
            continue   # 引擎报 unknown / none 之类等于没报：留给文件名识别，认不出再问用户
        out[f] = v
        sources[f] = _src(r)
    if runtime:
        eng = _RUNTIME_TO_ENGINE.get(runtime, runtime)
        if eng in _KNOWN_ENGINES:
            out["engine"] = eng
    if sources:
        out["sources"] = sources
    _PROBE_RESULT_CACHE[key] = out
    return out


def quick_draft_check(endpoint: str, model_name: str, api_key: Optional[str] = None) -> Optional[bool]:
    """One short request to see whether the server reports speculative drafts (llama.cpp-style timings.draft_n).

    True: drafts were reported (MTP / speculative decoding is on). None: not reported (unknown - some engines only
    report drafts when they are on, others never do)."""
    try:
        r = run_single_completion(endpoint, model_name, "Count from 1 to 80, separated by spaces.", 64,
                                  api_key=api_key, timeout=60.0)
    except Exception:
        return None
    return True if r.get("draft_n") else None


def fetch_models(endpoint: str, api_key: Optional[str] = None) -> List[str]:
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    data = http_json(f"{endpoint.rstrip('/')}/models", headers=headers, timeout=5.0)
    return [m["id"] for m in data.get("data", []) if isinstance(m, dict) and m.get("id")]


def _model_path_candidates(value: str) -> List[str]:
    """File name first, then up to 3 parent folder names (e.g. 'Qwen3.8-Flash-Next-GGUF/iq3_s.gguf').
    Used in memory ONLY for model matching; the path is never stored or uploaded."""
    parts = [p for p in (value or "").replace("\\", "/").split("/") if p and not p.endswith(":")]
    return list(reversed(parts[-4:]))


def read_basalt_pack_model_id(path: str) -> Optional[str]:
    """Leaderboard model id from the shape recorded inside a .basalt file (header + "meta" section only).

    Basalt's converter names any qwen4exp pack "Qwen3.8-Flash-Next" unless told otherwise, Qwen4-35B-A3B
    included, so the served name cannot tell the two apart; the hidden size can (2560 vs 2048)."""
    header, entry = struct.Struct("<8sIIQBB6s32s"), struct.Struct("<64sQQ32sB15s")
    try:
        if not path.lower().endswith(".basalt") or not os.path.isfile(path):
            return None
        with open(path, "rb") as f:
            magic, version, count = header.unpack(f.read(header.size))[:3]
            if magic != b"BASALTMF" or version not in (2, 3) or count > 511:
                return None
            table = f.read(entry.size * count)
            for i in range(count):
                name, offset, size, _sha, part, _pad = entry.unpack_from(table, i * entry.size)
                if name.rstrip(b"\0") == b"meta" and part == 0 and size <= 32 * 1024 * 1024:
                    f.seek(offset)
                    kv = json.loads(f.read(size))["gguf_kv"]
                    break
            else:
                return None
        if kv.get("general.architecture") != "qwen4exp":
            return None
        width = kv.get("qwen4exp.embedding_length")
        if width == 2560:
            return "qwen38-flash-next"
        if width == 2048 and kv.get("qwen4exp.block_count") in (40, 41):
            return "qwen4-35b-a3b"
    except (OSError, ValueError, KeyError, TypeError, AttributeError, struct.error):
        pass
    return None


def detect_basalt_pack_model_id(endpoint: str, model_name: str, api_key: Optional[str] = None) -> Optional[str]:
    """read_basalt_pack_model_id() of the pack a LOCAL Basalt says it loaded (/props model_path, never uploaded)."""
    if not endpoint or not is_local_endpoint(endpoint):
        return None
    root = re.sub(r"/v1$", "", endpoint.rstrip("/"), flags=re.IGNORECASE)
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    # 挂了多个模型时要带上 ?model=，否则拿到的可能是另一个模型的文件
    for query in (f"?model={urllib.parse.quote(model_name or '', safe='')}", ""):
        try:
            props = http_json(f"{root}/props{query}", headers=headers, timeout=1.5)
        except Exception:
            continue
        path = props.get("model_path") if isinstance(props, dict) else None
        return read_basalt_pack_model_id(path) if isinstance(path, str) else None
    return None


def basalt_name_notice(endpoint: str, model_name: str, api_key: Optional[str] = None) -> Optional[str]:
    """One line when the served name points to another model than the pack's own shape does."""
    mid = detect_basalt_pack_model_id(endpoint, model_name, api_key=api_key)
    if not mid or map_model_id(model_name) in (None, mid):
        return None
    label = dict(KNOWN_LEADERBOARD_MODELS)[mid]
    return T(f"! Basalt 报的模型名是「{model_name}」，但模型包里的结构参数是 {label}，按 {label} 记录。",
             f"! Basalt reports the model as \"{model_name}\", but the pack's own shape is {label}; recording it as {label}.")


def basalt_name_unverified(endpoint: str, model_name: str, engine: Optional[str], api_key: Optional[str] = None) -> bool:
    """True when Basalt reports its converter's default name and the pack cannot be read to confirm it."""
    return ((engine or "").lower() == "basalt" and map_model_id(model_name) == "qwen38-flash-next"
            and not re.search(r"agent[\s_-]*venus", model_name, re.I)   # 写明是 Venus 的不是默认名
            and not detect_basalt_pack_model_id(endpoint, model_name, api_key=api_key))


def detect_server_model_id(endpoint: str, model_name: str, api_key: Optional[str] = None) -> Optional[str]:
    """Best-effort leaderboard model_id detection: checks model_name first, then local /props or /models metadata in memory ONLY."""
    # Basalt 模型包里的结构参数比服务报的名字可靠
    mid = detect_basalt_pack_model_id(endpoint, model_name, api_key=api_key) or map_model_id(model_name)
    if mid:
        return mid
    if endpoint and is_local_endpoint(endpoint):
        hint = probe_server(endpoint, model_name, api_key=api_key).get("model_hint")
        if isinstance(hint, str) and hint:
            for cand in [hint.split("·")[0].strip()] + _model_path_candidates(hint):
                mid = map_model_id(cand)
                if mid:
                    return mid
        ep = endpoint.rstrip("/")
        root = re.sub(r"/v1$", "", ep, flags=re.IGNORECASE)
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        try:
            props = http_json(f"{root}/props", headers=headers, timeout=1.5)
            if isinstance(props, dict):
                for key in ("model_path", "model_alias", "model"):
                    v = props.get(key)
                    if isinstance(v, str) and v:
                        for cand in _model_path_candidates(v):
                            mid = map_model_id(cand)
                            if mid:
                                return mid
        except Exception:
            pass
        try:
            data = http_json(f"{ep}/models", headers=headers, timeout=1.5)
            items = data.get("data") if isinstance(data, dict) else None
            if isinstance(items, list):
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    for key in ("name", "root", "owned_by", "model"):
                        v = item.get(key)
                        if isinstance(v, str) and v:
                            for cand in _model_path_candidates(v):
                                mid = map_model_id(cand)
                                if mid:
                                    return mid
        except Exception:
            pass
    return None


def _strip_model_file_ext(name: str) -> str:
    return re.sub(r"\.(?:gguf|bin|safetensors|mlx)$", "", name.strip(), flags=re.IGNORECASE)


_MODEL_FILE_EXT_RE = re.compile(r"\.(?:gguf|bin|safetensors|mlx)$", re.IGNORECASE)


def strip_local_model_path(name: str) -> str:
    """Drop local directories from a model name the server reports as a file path.

    llama.cpp reports '-m /home/<user>/models/X.gguf' verbatim as the model name; only 'X' may leave the
    machine. Hub-style names like 'Qwen/Qwen3.8-27B' and ollama tags like 'qwen3.8:27b' stay as they are."""
    s = (name or "").strip()
    if not s:
        return s
    norm = s.replace("\\", "/")
    looks_like_path = (
        norm.startswith(("/", "~", "./", "../"))
        or re.match(r"^[A-Za-z]:/", norm) is not None
        or norm.count("/") >= 2
        or ("/" in norm and _MODEL_FILE_EXT_RE.search(norm) is not None)
    )
    if not looks_like_path:
        return s
    base = os.path.basename(norm.rstrip("/"))
    return _strip_model_file_ext(base) or base


def resolve_model_raw(
    endpoint: str,
    model_name: str,
    model_id: Optional[str] = None,
    api_key: Optional[str] = None,
) -> str:
    """Resolve a human-readable model_raw without ever exposing local directory paths.

    If API already returned a recognizable model name, keep it as-is.
    When API only returned a short alias (e.g. 'iq3_s'), prefer the pure filename stem
    from local /props or /models metadata; otherwise fall back to '<Label> (<alias>)'.
    """
    raw = strip_local_model_path(model_name)
    pack_mid = detect_basalt_pack_model_id(endpoint, model_name, api_key=api_key)
    # 用户手动指定了别的 model_id 时以用户为准，显示名不能和 model_id 打架
    if pack_mid and model_id in (None, pack_mid) and map_model_id(raw) != pack_mid:
        label = dict(KNOWN_LEADERBOARD_MODELS)[pack_mid]
        # 名字指向别的模型就整个换掉；只是认不出来的名字留在括号里
        return label if map_model_id(raw) or not raw else f"{label} ({raw})"
    if model_id == "qwen4-35b-a3b" and map_model_id(raw) == "qwen38-flash-next":
        return dict(KNOWN_LEADERBOARD_MODELS)[model_id]
    if not raw or map_model_id(raw):
        return raw

    if endpoint and is_local_endpoint(endpoint):
        rep = probe_server(endpoint, model_name, api_key=api_key)
        hint = rep.get("model_hint")
        if isinstance(hint, str) and hint:
            if rep.get("runtime") == "ds4":
                return hint
            head = hint.split("·")[0].strip()          # Maya: "GLM-5.3-Flash · Maya-S24" -> 模型名部分
            if head and map_model_id(head) and "/" not in head and "\\" not in head:
                return head
        ep = endpoint.rstrip("/")
        root = re.sub(r"/v1$", "", ep, flags=re.IGNORECASE)
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        try:
            props = http_json(f"{root}/props", headers=headers, timeout=1.5)
            if isinstance(props, dict):
                for key in ("model_path", "model_alias", "model"):
                    v = props.get(key)
                    if isinstance(v, str) and v:
                        stem = _strip_model_file_ext(os.path.basename(v.replace("\\", "/")))
                        if stem and map_model_id(stem):
                            return stem
        except Exception:
            pass
        try:
            data = http_json(f"{ep}/models", headers=headers, timeout=1.5)
            items = data.get("data") if isinstance(data, dict) else None
            if isinstance(items, list):
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    for key in ("name", "root", "model"):
                        v = item.get(key)
                        if isinstance(v, str) and v:
                            stem = _strip_model_file_ext(os.path.basename(v.replace("\\", "/")))
                            if stem and map_model_id(stem):
                                return stem
        except Exception:
            pass

    if model_id:
        label = dict(KNOWN_LEADERBOARD_MODELS).get(model_id, model_id)
        if label and label.lower() != raw.lower():
            return f"{label} ({raw})"
    return raw


# Strata 官方模型库提供的是 ISTA-DASLab 的 GSQ-RCO 量化（Q2_0 到 IQ3_S）。服务只报短名（如 iq3_s、
# qwen3.8-flash-next-iq3_xxs）且读不到权重文件名时，按官方版本补上 GSQ-RCO 前缀，避免同一文件被标成两种量化
# Q3_K_XXS / Q3_K_XL 只有 GSQ-RCO 用（Unsloth 的写作 UD-Q3_K_XL）；Q3_K / Q4_K_S 普通 GGUF 也有，不补前缀
STRATA_GSQ_QUANTS = {"IQ3_S", "IQ3_XXS", "IQ2_XS", "Q2_0", "Q3_K_XXS", "Q3_K_XL"}


def strata_gsq_default(quant: Optional[str], engine: Optional[str]) -> Optional[str]:
    if not quant or (engine or "").strip().lower() != "strata":
        return quant
    if quant.upper() in STRATA_GSQ_QUANTS:
        return f"GSQ-RCO {quant.upper()}"
    return quant


def merge_quant(name_q: Optional[str], self_q: Optional[str]) -> Optional[str]:
    """Combine the quant parsed from the model/file name with the one the engine reports.

    The engine's own report wins, except that the file name may carry a prefix the engine leaves out
    (Basalt reports "IQ3_XXS" for a "...GSQ-RCO-IQ3_XXS.gguf" file -> "GSQ-RCO IQ3_XXS")."""
    if not self_q or str(self_q).strip().lower() in QUANT_PLACEHOLDERS:
        return name_q
    sq = infer_quant(self_q) or str(self_q).strip()[:32]
    if name_q and name_q != sq and name_q.upper().replace("-", " ").endswith(sq.upper().replace("-", " ")):
        return name_q
    return sq or name_q


def detect_server_quant(
    endpoint: str, model_name: str, api_key: Optional[str] = None, engine: Optional[str] = None,
) -> Optional[str]:
    """Best-effort quant detection: the engine's own report merged with the model / file name (local /props
    filename read in memory ONLY; the path is never stored or uploaded). Without a filename to go on,
    Strata's official short names default to the GSQ-RCO build."""
    rep = probe_server(endpoint, model_name, api_key=api_key) if endpoint else {}
    name_q = _detect_quant_from_names(endpoint, model_name, api_key=api_key, engine=engine or rep.get("engine"))
    found = merge_quant(name_q, rep.get("quant"))
    if not found and endpoint and is_local_endpoint(endpoint):
        # 接口和模型名都没说：看占用这个端口的进程是用哪个权重文件启动的
        found = detect_process_quant(_port_of(endpoint), model_name)
    return found


# 权重文件的扩展名；q4iq / q4b 是 qwen4_fast 自家格式
_WEIGHT_EXT_RE = re.compile(r"\.(?:gguf|ggml|safetensors|basalt|ninfer|halo|q4iq|q4b|exl[23]|awq|gptq)$", re.IGNORECASE)
# 指定主模型的启动参数；草稿模型、视觉投影、LoRA 等附属文件的量化不是主模型的量化
_MAIN_MODEL_FLAGS = ("-m", "--model", "--model-path", "--model_path", "--model-name-or-path", "--weights", "--gguf")
_AUX_FLAG_RE = re.compile(r"draft|dflash|mmproj|mtp|eagle|medusa|spec|lora|adapter|embed|rerank|vision|whisper|tts|vae|tokenizer",
                          re.IGNORECASE)
_AUX_FILE_RE = re.compile(r"(?<![a-z0-9])(?:draft(?:er)?|dflash\d?|dspark|mmproj|mtp|eagle\d?|medusa|lora|embed(?:ding)?s?|bge"
                          r"|rerank(?:er)?|whisper|vae|tokenizer|imatrix)(?![a-z])", re.IGNORECASE)


def _quant_from_weight_path(path: str, model_name: str = "", is_main: bool = False) -> Optional[str]:
    """Quant from a weight file / model directory / repo id. Only the file name and the folder right above it are
    looked at (for a Hugging Face cache path: the repo name). None for drafters and for another model's weights.
    is_main: the path was given as the main model, so "MTP" etc. in its name does not make it a drafter."""
    parts = [p for p in str(path or "").replace("\\", "/").split("/") if p and p != "."]
    if not parts:
        return None
    hub = [p[len("models--"):].split("--")[-1] for p in parts if p.startswith("models--")]
    names = [parts[-1]] + (hub[-1:] if hub else parts[-2:-1])
    if not is_main and _AUX_FILE_RE.search(parts[-1]):
        return None
    served = map_model_id(model_name or "")
    for nm in names:
        other = map_model_id(nm)
        if served and other and other != served:
            return None   # 同一个服务里加载的另一个模型
    for nm in names:
        q = infer_quant(nm)
        if q:
            return q
    return None


def quant_from_process(cmdlines: List[List[str]], open_files: List[str], model_name: str = "") -> Optional[str]:
    """Main model's quant from the server's command line(s) and the weight files it has open.

    Sources are tried from most to least specific; as soon as one of them has an answer it is used, but only if
    it is unambiguous: two different quants (say, a second model in the same server) give None, never a guess."""
    by_flag: List[str] = []
    by_quant_flag: List[str] = []
    by_file: List[str] = []
    for argv in cmdlines:
        prev, serve = "", False
        for tok in argv:
            flag, eq, val = tok.partition("=") if tok.startswith("-") else ("", "", tok)
            if tok.startswith("-") and not eq:
                prev = tok
                continue
            owner = flag or prev
            prev = ""
            after_serve, serve = serve, not owner and val == "serve"   # vllm serve <模型>
            if owner and _AUX_FLAG_RE.search(owner):
                continue
            if owner in ("--quantization", "--quant"):
                by_quant_flag.append(infer_quant(val) or "")
            elif owner in _MAIN_MODEL_FLAGS or (not owner and after_serve):
                by_flag.append(_quant_from_weight_path(val, model_name, is_main=True) or "")
            elif _WEIGHT_EXT_RE.search(val):
                by_file.append(_quant_from_weight_path(val, model_name) or "")
    opened = [_quant_from_weight_path(p, model_name) or "" for p in open_files if _WEIGHT_EXT_RE.search(p)]
    for found in (by_flag, by_quant_flag, by_file, opened):
        uniq = {q for q in found if q}
        if uniq:
            return uniq.pop() if len(uniq) == 1 else None
    return None


def _split_cmdline(text: str) -> List[str]:
    return [a if a else b for a, b in re.findall(r'"([^"]*)"|(\S+)', text or "")]


def _process_tree(root_pids: List[int], rows: List[Tuple[int, int, str]]) -> List[Tuple[int, str]]:
    """(pid, command line) of the given processes and all their descendants. rows: (pid, parent pid, command line)."""
    wanted = set(root_pids)
    grew = True
    while grew:
        more = {pid for pid, ppid, _ in rows if ppid in wanted and pid not in wanted}
        wanted |= more
        grew = bool(more)
    return [(pid, cmd) for pid, _, cmd in rows if pid in wanted]


def detect_process_quant(port: Optional[int], model_name: str = "") -> Optional[str]:
    """Quant of the model loaded by the local process listening on this port (worker processes it started included).

    Command lines and file paths are looked at in memory only: nothing but the resulting quant name (e.g. "IQ3_XXS")
    is kept or uploaded. None when the process cannot be read (other user, Docker) or the answer is ambiguous."""
    if not port:
        return None
    try:
        os_name = normalize_os()
        cmdlines: List[List[str]] = []
        files: List[str] = []
        if os_name == "windows":
            raw = run_cmd([
                "powershell", "-NoProfile", "-Command",
                "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
                f"$o=@(Get-NetTCPConnection -LocalPort {int(port)} -State Listen -ErrorAction SilentlyContinue | "
                "Select-Object -ExpandProperty OwningProcess -Unique); "
                "$p=@(Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,CommandLine); "
                "ConvertTo-Json -Compress -Depth 3 @{o=$o;p=$p}",
            ], timeout=8.0)
            data = json.loads(raw) if raw else {}
            rows = [(int(p["ProcessId"]), int(p.get("ParentProcessId") or 0), p.get("CommandLine") or "")
                    for p in data.get("p") or []]
            cmdlines = [_split_cmdline(cmd) for _, cmd in _process_tree([int(x) for x in data.get("o") or []], rows)]
            return quant_from_process(cmdlines, [], model_name)

        if os_name == "linux":
            pids = [int(x) for line in run_cmd(["ss", "-tlnp"], timeout=2.0).splitlines()
                    if re.search(rf":{int(port)}\s", line) for x in re.findall(r"pid=(\d+)", line)]
        else:
            pids = [int(x) for x in run_cmd(["lsof", "-nP", "-t", f"-iTCP:{int(port)}", "-sTCP:LISTEN"],
                                            timeout=2.0).split()]
        if not pids:
            return None
        rows = []
        for line in run_cmd(["ps", "-ww", "-axo", "pid=,ppid=,args="], timeout=3.0).splitlines():
            m = re.match(r"\s*(\d+)\s+(\d+)\s+(.*)", line)
            if m:
                rows.append((int(m.group(1)), int(m.group(2)), m.group(3)))
        tree = _process_tree(pids, rows)
        for pid, cmd in tree:
            argv = _split_cmdline(cmd)
            if os_name == "linux":
                try:
                    with open(f"/proc/{pid}/cmdline", "rb") as f:   # 参数以 NUL 分隔，路径带空格也不会断开
                        argv = [a for a in f.read().decode("utf-8", errors="ignore").split("\0") if a] or argv
                except OSError:
                    pass
            cmdlines.append(argv)
        found = quant_from_process(cmdlines, [], model_name)
        if found:
            return found
        if os_name == "linux":
            for pid, _ in tree:
                try:
                    for fd in os.listdir(f"/proc/{pid}/fd"):
                        try:
                            files.append(os.readlink(f"/proc/{pid}/fd/{fd}"))
                        except OSError:
                            pass
                    with open(f"/proc/{pid}/maps", "r", encoding="utf-8", errors="ignore") as f:
                        files.extend({ln.split(None, 5)[5].strip() for ln in f if "/" in ln and len(ln.split(None, 5)) == 6})
                except OSError:
                    pass
        elif tree:
            out = run_cmd(["lsof", "-nP", "-p", ",".join(str(pid) for pid, _ in tree), "-Fn"], timeout=4.0)
            files = [ln[1:] for ln in out.splitlines() if ln.startswith("n/")]
        return quant_from_process(cmdlines, files, model_name)
    except Exception:
        return None


def _clean_version(val: Any) -> Optional[str]:
    """A release version or tag such as 1.8.1 / v0.3.0 / 261214-f35ab9b-e2; None for anything else."""
    s = val.strip() if isinstance(val, str) else ""
    return s if re.fullmatch(r"v?\d[0-9A-Za-z._-]{0,38}", s) else None


def _read_json_file(path: str) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.loads(f.read(256 * 1024))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def splash_version_from_files(open_files: List[str]) -> Optional[str]:
    """Splash's version from the release.json of the install that the running server's files belong to
    (Homebrew, install.sh and Splash.app all ship it; "splash --version" reads the same file)."""
    roots: List[str] = []
    for path in open_files:
        for m in re.finditer(r"/(?:python|engine)/", path):
            root = path[:m.start()]
            if root and root not in roots:
                roots.append(root)
    found = {_clean_version(_read_json_file(os.path.join(r, "release.json")).get("version"))
             for r in roots if os.path.isfile(os.path.join(r, "install", "launcher.py"))}
    found.discard(None)
    return found.pop() if len(found) == 1 else None


def detect_installed_version(endpoint: str, engine: Optional[str]) -> Tuple[Optional[str], str]:
    """(version, source) for engines whose HTTP API has no version field but whose install records one on this machine.

    Read in memory only; nothing but the version string is kept. Splash: the install the listening process runs from.
    qwen4_fast: the release tag its installer wrote; it stops the server before updating, but the record is still about
    the install and not the process, hence "guess". A custom --engine-cmd may run any binary, so it is left unknown."""
    if not endpoint or not is_local_endpoint(endpoint):
        return None, ""
    try:
        if engine == "splash" and normalize_os() == "macos":
            port = _port_of(endpoint)
            pids = [int(x) for x in run_cmd(["lsof", "-nP", "-t", f"-iTCP:{int(port)}", "-sTCP:LISTEN"],
                                            timeout=2.0).split()]
            if not pids:
                return None, ""
            out = run_cmd(["lsof", "-nP", "-p", ",".join(map(str, pids)), "-Fn"], timeout=4.0)
            return splash_version_from_files([ln[1:] for ln in out.splitlines() if ln.startswith("n/")]), "server:release.json"
        if engine == "qwen4_fast":
            root = re.sub(r"/v1$", "", endpoint.rstrip("/"), flags=re.IGNORECASE)
            health = http_json(f"{root}/health", timeout=1.5)
            if health.get("service") != "qwen4_fast" or str(health.get("backend") or "custom").startswith("custom"):
                return None, ""
            state = _read_json_file(os.path.join(os.path.expanduser("~"), ".qwen4_fast", "state.json"))
            return _clean_version(state.get("binary_release_tag")), "guess:state.json"
    except Exception:
        pass
    return None, ""


def _detect_quant_from_names(
    endpoint: str, model_name: str, api_key: Optional[str] = None, engine: Optional[str] = None,
) -> Optional[str]:
    q_from_name = infer_quant(model_name)
    if q_from_name and (q_from_name.startswith("GSQ-RCO") or q_from_name.startswith("UD-")):
        return q_from_name
    saw_filename = False
    if endpoint and is_local_endpoint(endpoint):
        ep = endpoint.rstrip("/")
        root = re.sub(r"/v1$", "", ep, flags=re.IGNORECASE)
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        try:
            props = http_json(f"{root}/props", headers=headers, timeout=1.5)
            if isinstance(props, dict):
                # Inspect basename only in memory to detect GSQ-RCO / ISTA-DASLab / UD- prefix; never persist path
                for key in ("model_path", "model_alias"):
                    v = props.get(key)
                    if isinstance(v, str) and v:
                        base = os.path.basename(v.replace("\\", "/"))
                        q_prop = infer_quant(base)
                        if q_prop:
                            saw_filename = True
                        if q_prop and (not q_from_name or len(q_prop) > len(q_from_name)):
                            return q_prop
        except Exception:
            pass
    # 读到了权重文件名就以文件名为准（例如在 Strata 里加载了非官方的普通 IQ3_S）；读不到时才按 Strata 官方版补前缀
    if not saw_filename:
        return strata_gsq_default(q_from_name, engine)
    return q_from_name


def detect_server_ctx_limit(endpoint: str, api_key: Optional[str] = None) -> Optional[int]:
    """Best-effort detection of the running server's configured context limit (n_ctx / max_model_len)."""
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    ep = endpoint.rstrip("/")
    root = re.sub(r"/v1$", "", ep, flags=re.IGNORECASE)

    # 1. llama.cpp / Strata /props endpoint (read numeric n_ctx ONLY)
    try:
        props = http_json(f"{root}/props", headers=headers, timeout=2.0)
        if isinstance(props, dict):
            dgs = props.get("default_generation_settings")
            if isinstance(dgs, dict) and isinstance(dgs.get("n_ctx"), int) and dgs["n_ctx"] > 0:
                return int(dgs["n_ctx"])
            if isinstance(props.get("n_ctx"), int) and props["n_ctx"] > 0:
                return int(props["n_ctx"])
    except Exception:
        pass

    # 2. Ollama：/api/ps 返回当前已加载模型实际分配的 context_length（OpenAI 接口超长会被静默截断）
    o_root = ollama_native_root(endpoint, api_key=api_key)
    if o_root:
        try:
            ps = http_json(f"{o_root}/api/ps", headers=headers, timeout=2.0)
            models = ps.get("models") if isinstance(ps, dict) else None
            if isinstance(models, list):
                lens = [int(m["context_length"]) for m in models
                        if isinstance(m, dict) and isinstance(m.get("context_length"), int) and m["context_length"] > 0]
                if lens:
                    return max(lens)
        except Exception:
            pass

    # 3. vLLM / SGLang / llama.cpp /v1/models metadata
    try:
        data = http_json(f"{ep}/models", headers=headers, timeout=2.0)
        items = data.get("data") if isinstance(data, dict) else None
        if isinstance(items, list) and items and isinstance(items[0], dict):
            m0 = items[0]
            for key in ("max_model_len", "context_length", "n_ctx"):
                v = m0.get(key)
                if isinstance(v, int) and v > 0:
                    return int(v)
            meta = m0.get("meta")
            if isinstance(meta, dict):
                for key in ("n_ctx", "n_ctx_train"):
                    v = meta.get(key)
                    if isinstance(v, int) and v > 0:
                        return int(v)
    except Exception:
        pass

    # 4. qwen4_fast：没有 /props，上限在 /health 的 max_seq
    try:
        health = http_json(f"{root}/health", headers=headers, timeout=2.0)
        if isinstance(health, dict) and health.get("service") == "qwen4_fast":
            v = health.get("max_seq")
            if isinstance(v, int) and v > 0:
                return int(v)
    except Exception:
        pass
    return None


def effective_ctx_target(tier_ctx: int, gen_tokens: int, ctx_limit: Optional[int]) -> Optional[int]:
    """Return actual prompt token target for a context tier, fitting within ctx_limit when tier == ctx_limit."""
    if not ctx_limit or ctx_limit <= 0:
        return tier_ctx
    margin = gen_tokens + 128
    if tier_ctx + margin <= ctx_limit:
        return tier_ctx
    if tier_ctx <= ctx_limit and ctx_limit > margin + 256:
        # e.g. server n_ctx=262144 and tier=256k -> trim slightly to fit gen_tokens + chat template
        return ctx_limit - margin
    return None


def build_warmup_prompt(ctx_limit: Optional[int] = None) -> str:
    """Build a short (~256-token) warmup prompt so prefill kernels and KV buffers warm up before 1k."""
    target = 256
    if ctx_limit and ctx_limit > 0:
        target = min(target, max(32, ctx_limit - 128))
    return build_prompt(target, "warmup")


def _decode_corpus(data: bytes) -> Optional[str]:
    """The corpus text if the bytes are the expected file (Windows CRLF checkouts allowed), else None."""
    data = data.replace(b"\r\n", b"\n")
    if hashlib.sha256(data).hexdigest() != CORPUS_SHA256:
        return None
    return data.decode("utf-8")


def _corpus_path() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), CORPUS_FILE)


def _fetch_corpus(url: str, deadline_s: float = 90.0) -> bytes:
    """Download one mirror's copy with gzip transfer and an overall deadline (socket timeouts alone allow a slow trickle)."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"})
    start = time.monotonic()
    chunks: List[bytes] = []
    # 10 秒：连接/握手被静默丢包（国内连 GitHub raw 常见）时尽快换下一个源
    with urllib.request.urlopen(req, timeout=10) as resp:
        gz = (resp.headers.get("Content-Encoding") or "").lower() == "gzip"
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            chunks.append(chunk)
            if time.monotonic() - start > deadline_s:
                raise TimeoutError(f"download took longer than {deadline_s:.0f}s")
    data = b"".join(chunks)
    return gzip.decompress(data) if gz else data


def load_corpus(log: Optional[LogFn] = None) -> str:
    """Read prompt-corpus.txt next to this script, downloading it when missing or outdated."""
    global _CORPUS_CACHE
    if _CORPUS_CACHE is not None:
        return _CORPUS_CACHE
    path = _corpus_path()
    text: Optional[str] = None
    try:
        with open(path, "rb") as f:
            text = _decode_corpus(f.read())
    except OSError:
        pass
    if text is None:
        (log or _stderr_log)(T(
            f"▸ 正在下载测速题目 {CORPUS_FILE}（约 1 MB，只需下载一次）...",
            f"▸ Downloading the benchmark text {CORPUS_FILE} (about 1 MB, one time only)...",
        ))
        for base in CORPUS_MIRRORS:
            try:
                data = _fetch_corpus(f"{base}/{CORPUS_FILE}")
            except Exception:
                continue
            text = _decode_corpus(data)
            if text is None:
                continue
            tmp = f"{path}.tmp.{os.getpid()}"
            try:
                with open(tmp, "wb") as f:
                    f.write(data)
                os.replace(tmp, path)
            except OSError:
                try:
                    os.remove(tmp)
                except OSError:
                    pass  # 目录不可写：本次直接用内存里的内容
            break
    if text is None:
        raise RuntimeError(T(
            f"缺少测速题目文件 {CORPUS_FILE} 且自动下载失败。请从 https://github.com/oktothemoon/llm-speedtest "
            f"下载它，放到 speedtest.py 同一目录。",
            f"The benchmark text {CORPUS_FILE} is missing and could not be downloaded. Get it from "
            f"https://github.com/oktothemoon/llm-speedtest and put it next to speedtest.py.",
        ))
    _CORPUS_CACHE = text
    return text


def _prompt_notice_path() -> str:
    # 和 client_id 放在同一个配置目录；文件里只有题目版本号
    return os.path.join(os.path.dirname(get_client_id_path()), "prompt_notice_seen")


def show_prompt_change_notice(emit: Callable[..., None]) -> None:
    """Explain the new text prompt once per machine (per PROMPT_ID), so a lower speculative-decoding speed is not a surprise."""
    path = _prompt_notice_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            if f.read().strip() == PROMPT_ID:
                return
    except OSError:
        pass
    emit(T(
        "▸ 测法更新：从 v0.3.59 起，文字档题目改用真实的小说文本（以前是同一段话反复拼接），更贴近日常使用。"
        "开启投机解码（MTP / 草稿模型）时，生成速度会比旧版测得的低一截，这是测法更接近真实使用了，不是机器变慢；"
        "不开投机解码时基本不受影响。",
        "▸ Method update: since v0.3.59 the text tiers use real novel text (it used to be one paragraph repeated), "
        "which is closer to everyday use. With speculative decoding (MTP / draft model) on, generation will be "
        "noticeably slower than older versions measured: the test is more realistic now, your machine did not get slower. "
        "Without speculative decoding the numbers barely change.",
    ), "36")
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(PROMPT_ID + "\n")
    except OSError:
        pass  # 写不了就下次再提示一遍，不影响测速


def measured_chars_per_token(prompt: str, result: Dict[str, Any]) -> Optional[float]:
    """Chars per token of a text-tier prompt, from the input token count the server reported; None if unusable."""
    n = int(result.get("prompt_tokens_reported") or 0)
    if n < 200:
        return None
    cpt = len(prompt) / float(n)
    return cpt if 3.0 <= cpt <= 8.0 else None


CALIBRATION_TOKENS = 2048
# 校准样本从语料中段取：开头几千字是书名、目录和短行，每 token 的字符数明显偏高（Qwen 分词器实测前 2k token
# 约 4.11，8k 以后各档都在 4.00 上下、整本 4.01），拿开头校准会让长档位多截 3–4%，贴着上下文上限的档位会撑爆
CALIBRATION_OFFSET = 262144
# 2k token 的样本本身就有 ±2–3% 的随机偏差（换位置取、分段取都一样），按它截出的长档位可能比目标长几个百分点。
# 平常无妨（上传的是实测 token 数），但被上下文上限截短的档位只留了生成长度 +128 的余量，长一点就超上限，
# 所以这种档位按校准比例再少截 4%
NEAR_LIMIT_SAFETY = 0.96


def calibrate_chars_per_token(
    endpoint: str,
    model_name: str,
    api_key: Optional[str] = None,
    ctx_limit: Optional[int] = None,
) -> Optional[float]:
    """Measure this model's chars per token on the corpus before the first tier, with one short request.

    Every text tier is then cut with this one ratio, so a tier's input length depends only on the model's
    tokenizer: not on which run it is, nor on which tiers ran before it."""
    target = CALIBRATION_TOKENS
    if ctx_limit and ctx_limit > 0:
        target = min(target, ctx_limit - 256)
    if target < 256:
        return None
    prompt = build_prompt(target, "calibrate", corpus_offset=CALIBRATION_OFFSET)
    try:
        r = run_single_completion(endpoint, model_name, prompt, 8, api_key=api_key, timeout=timeout_for_ctx(target))
    except KeyboardInterrupt:
        raise
    except Exception:
        return None
    return measured_chars_per_token(prompt, r)


def build_prompt(target_tokens: int, nonce: str, chars_per_token: float = DEFAULT_CHARS_PER_TOKEN,
                 corpus_offset: int = 0) -> str:
    # Unique nonce at the beginning prevents KV prefix-cache reuse between runs.
    header = f"[Bench run {nonce}] Read the excerpt below and then answer the question after it.\n\n"
    question = (
        "\n\nQuestion: In your own words, without quoting the excerpt, write a detailed analysis of the people "
        "in it, what they want and how they reason."
    )
    cpt = max(3.0, min(8.0, float(chars_per_token or DEFAULT_CHARS_PER_TOKEN)))
    target_chars = max(0, int(round(target_tokens * cpt)) - len(header) - len(question))
    if target_chars <= 0:
        return header + question.lstrip()
    corpus = load_corpus()
    if corpus_offset:
        off = corpus_offset % len(corpus)
        corpus = corpus[off:] + corpus[:off]
    # 超过语料长度（超长档位或分词器的 token 偏长）时从头接着用
    body = (corpus * (target_chars // len(corpus) + 1))[:target_chars]
    return header + body + question


# 抄题检测：连续 ECHO_NGRAM_WORDS 个词与节选原文一致才算照抄；照抄的词占输出 ECHO_MAX_SHARE 以上，这一轮无效
ECHO_NGRAM_WORDS = 8
ECHO_MAX_SHARE = 0.3
_WORD_RE = re.compile(r"[^\W_]+")


def copied_share(prompt: str, output: str) -> float:
    """Share of the output's words copied verbatim from the excerpt in a text-tier prompt (0.0 to 1.0).

    Copied text is trivial for a drafter to guess, so the speed measured on it says nothing about real writing.
    Only the excerpt counts: restating the instructions or the question is normal. Case, line breaks and
    punctuation are ignored."""
    excerpt = prompt.partition("\n\n")[2].rpartition("\n\nQuestion: ")[0]
    source = _WORD_RE.findall(excerpt.lower())
    words = _WORD_RE.findall((output or "").lower())
    n = ECHO_NGRAM_WORDS
    if len(source) < n or len(words) < n:
        return 0.0
    # 只留输出里出现过的片段，超长档位也不占多少内存
    wanted = {tuple(words[i:i + n]) for i in range(len(words) - n + 1)}
    found = {g for g in zip(*(source[k:] for k in range(n))) if g in wanted}
    copied = [False] * len(words)
    for i in range(len(words) - n + 1):
        if tuple(words[i:i + n]) in found:
            copied[i:i + n] = [True] * n
    return sum(copied) / len(words)


# 跳过抄题：开头的照抄段里允许夹这么多个对不上的词（换行、改标点、漏词）；这个长度以上的题目不等它抄完
ECHO_GAP_WORDS = 40
ECHO_SKIP_MAX_CTX = 16384
ECHO_SKIP_MAX_RUN_S = 120.0


def copy_end(prompt: str, output: str) -> int:
    """Character offset in the output where the opening copy of the prompt ends (0 = it does not open with one)."""
    n = ECHO_NGRAM_WORDS
    source = _WORD_RE.findall(prompt.lower())
    words = [(m.group().lower(), m.end()) for m in _WORD_RE.finditer(output or "")]
    grams = set(zip(*(source[k:] for k in range(n))))
    last = -1  # 照抄段最后一个词的下标
    for i in range(len(words) - n + 1):
        if i - last > ECHO_GAP_WORDS:
            break
        if tuple(w for w, _ in words[i:i + n]) in grams:
            last = i + n - 1
    return words[last][1] if last >= 0 else 0


def sample_after_copy(prompt: str, r: Dict[str, Any], trace: List[Dict[str, Any]], gen_tokens: int) -> Optional[Dict[str, Any]]:
    """The same run timed only over the gen_tokens written after the copied prompt, or None when too few are left.

    Uses the engine's running timings when it reports them, else the arrival times of the chunks."""
    text = r.get("output_text") or ""
    end = copy_end(prompt, text)
    first = next((i for i, c in enumerate(trace) if c["chars"] >= end), None)
    if first is None or first >= len(trace) - 1:
        return None
    a = trace[first]

    def native(c: Dict[str, Any]) -> bool:
        t = c.get("timings")
        return isinstance(t, dict) and bool(t.get("predicted_n")) and bool(t.get("predicted_ms"))

    out = dict(r)
    if all(native(c) for c in trace[first:]):
        count = [int((c.get("timings") or {}).get("predicted_n") or 0) for c in trace]
        exact = True
    elif abs(len(trace) - r["gen_tokens"]) <= max(2, r["gen_tokens"] * 0.02):
        count = list(range(1, len(trace) + 1))  # 一段正好一个 token
        exact = True
    else:
        # 一段里有多个 token 又没有逐段计数：照抄段就是题目原文，按题目的分词比例扣掉，剩下的平摊
        copied = min(r["gen_tokens"], a["chars"] * r["prompt_tokens"] / max(1, len(prompt)))
        rest = max(1, trace[-1]["chars"] - a["chars"])
        count = [int(round(copied + (r["gen_tokens"] - copied) * (c["chars"] - a["chars"]) / rest)) for c in trace]
        exact = False
    last = next((i for i in range(first + 1, len(trace)) if count[i] - count[first] >= gen_tokens), len(trace) - 1)
    b = trace[last]
    n = count[last] - count[first]
    if n < min(gen_tokens, 256) // 2:
        return None
    sse_s = b["t"] - a["t"]
    if native(a) and native(b):
        ms = float(b["timings"]["predicted_ms"]) - float(a["timings"]["predicted_ms"])
        source = "timings"
    else:
        ms, source = sse_s * 1000.0, "sse"
    if ms <= 0 or sse_s <= 0:
        return None
    for key in ("draft_n", "draft_accepted", "draft_gen"):
        out.pop(key, None)
    if source == "timings":
        ta, tb = a["timings"], b["timings"]
        out.update(_draft_stats({k: int(tb.get(k) or 0) - int(ta.get(k) or 0)
                                 for k in ("draft_n", "draft_n_accepted", "predicted_n")}))
    out.update(gen_tokens=n, tg_tps=round(n / (ms / 1000.0), 2), sse_tg_tps=round(n / sse_s, 2), source=source,
               output_text=text[a["chars"]:b["chars"]], skipped_tokens=count[first],
               tokens_estimated=bool(r.get("tokens_estimated")) or not exact,
               burst=source == "sse" and sse_s < BURST_DECODE_S)
    return out


def build_code_prompt(nonce: str) -> str:
    """The fixed code-tier task. The nonce up front defeats prefix caching between runs, as for the text tiers."""
    return (
        f"[Bench run {nonce}] Implement the Python module described in the specification below. "
        f"Reply with code only: one Python code block containing the complete module, followed by a second "
        f"code block with the pytest tests. Do not explain anything before or after the code.\n\n"
        + CODE_SPEC
    )


_CODE_MARK_RE = re.compile(r"^\s*(?:def |class |import |from \w+ import |@dataclass|```python)", re.MULTILINE)


def looks_like_code(text: str) -> bool:
    """True when a reply is mostly Python code (several def / class / import lines), not prose."""
    return len(_CODE_MARK_RE.findall(text or "")) >= 3


def ollama_native_root(endpoint: str, api_key: Optional[str] = None) -> Optional[str]:
    """Return the Ollama native API root (e.g. http://127.0.0.1:11434) when the endpoint is Ollama, else None.

    Ollama's OpenAI-compatible /v1 stream carries no server-side timings, but its native /api/chat
    reports prompt_eval_duration / eval_duration measured inside the engine, so we prefer that.
    """
    ep = (endpoint or "").rstrip("/")
    if ep in _OLLAMA_NATIVE_ROOTS:
        return _OLLAMA_NATIVE_ROOTS[ep]
    root: Optional[str] = None
    if ep and is_local_endpoint(ep):
        cand = re.sub(r"/v1$", "", ep, flags=re.IGNORECASE)
        headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        try:
            data = http_json(f"{cand}/api/version", headers=headers, timeout=1.5)
            if isinstance(data, dict) and isinstance(data.get("version"), str) and data["version"]:
                root = cand
        except Exception:
            root = None
    _OLLAMA_NATIVE_ROOTS[ep] = root
    return root


def _run_ollama_native_completion(
    root: str,
    model_name: str,
    prompt: str,
    gen_tokens: int,
    api_key: Optional[str] = None,
    timeout: float = 300.0,
    no_think: bool = False,
    on_tokens: Optional[Callable[[int], None]] = None,
    trace: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Stream one request through Ollama's native /api/chat and convert its engine timings."""
    body: Dict[str, Any] = {
        "model": model_name,
        "messages": [{"role": "user", "content": prompt}],
        "stream": True,
        "options": {"temperature": 0, "num_predict": gen_tokens},
    }
    if no_think and root not in _NO_THINK_PARAM_ENDPOINTS:
        body["think"] = False
    headers = {"Content-Type": "application/json", "Accept": "application/x-ndjson", "User-Agent": USER_AGENT}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(f"{root}/api/chat", data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    t_start = time.perf_counter()
    t_first: Optional[float] = None
    t_end: Optional[float] = None
    final: Dict[str, Any] = {}
    content_parts: List[str] = []
    output_parts: List[str] = []
    think_chars = 0
    chunks = out_chars = 0
    try:
        resp_cm = _urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        # 不支持思考开关的模型（Ollama 报 "does not support thinking"）：去掉 think 再试
        if "think" in body and e.code in (400, 422, 500):
            _NO_THINK_PARAM_ENDPOINTS.add(root)
            return _run_ollama_native_completion(root, model_name, prompt, gen_tokens, api_key=api_key,
                                                 timeout=timeout, no_think=no_think, on_tokens=on_tokens, trace=trace)
        raise
    with resp_cm as resp:
        for raw_line in resp:
            line = raw_line.decode("utf-8", errors="ignore").strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            if obj.get("error"):
                raise RuntimeError(f"Ollama error: {obj.get('error')}")
            msg = obj.get("message") or {}
            piece = (msg.get("content") or "") + (msg.get("thinking") or "") if isinstance(msg, dict) else ""
            if isinstance(msg, dict):
                think_chars += len(msg.get("thinking") or "")
                if msg.get("content") and sum(len(x) for x in content_parts) < 8000:
                    content_parts.append(msg["content"])
            if piece:
                now = time.perf_counter()
                if t_first is None:
                    t_first = now
                t_end = now
                output_parts.append(piece)
                chunks += 1
                out_chars += len(piece)
                if trace is not None:
                    trace.append({"chars": out_chars, "t": now})
                if on_tokens:
                    on_tokens(max(chunks, out_chars // 4))
            if obj.get("done"):
                final = obj
                break
    if t_end is None:
        t_end = time.perf_counter()
    if t_first is None:
        raise RuntimeError("Server returned no generated tokens.")

    ttft_s = max(0.001, t_first - t_start)
    raw_decode_s = t_end - t_first
    decode_s = max(0.001, raw_decode_s)
    eval_n = int(final.get("eval_count") or 0)
    eval_ns = float(final.get("eval_duration") or 0)
    prompt_n = int(final.get("prompt_eval_count") or 0)
    prompt_ns = float(final.get("prompt_eval_duration") or 0)
    completion_tokens = max(1, eval_n)
    prompt_tokens = prompt_n or max(1, round(len(prompt) / 4))
    sse_tg_tps = max(0.1, (max(1, completion_tokens - 1)) / decode_s) if completion_tokens > 1 else max(0.1, 1.0 / ttft_s)

    if eval_n > 0 and eval_ns > 0:
        tg_tps = eval_n / (eval_ns / 1e9)
        pp_tps = prompt_n / (prompt_ns / 1e9) if (prompt_n > 0 and prompt_ns > 0) else max(0.1, prompt_tokens / ttft_s)
        source = "timings"
    else:
        tg_tps = sse_tg_tps
        pp_tps = max(0.1, prompt_tokens / ttft_s)
        source = "sse"
    return {
        "prompt_tokens": prompt_tokens,
        "gen_tokens": completion_tokens,
        "tg_tps": round(tg_tps, 2),
        "pp_tps": round(pp_tps, 2),
        "sse_tg_tps": round(sse_tg_tps, 2),
        "ttft_ms": round(ttft_s * 1000.0, 1),
        "source": source,
        "tokens_estimated": eval_n <= 0,
        "pp_native": source == "timings" and prompt_n > 0 and prompt_ns > 0,
        # 服务端报的输入 token 数；没报（上面是按 4 字符估的）时为 None，不能拿来校准分词比例
        "prompt_tokens_reported": prompt_n or None,
        "burst": source == "sse" and completion_tokens > 1 and raw_decode_s < BURST_DECODE_S,
        "think_chars": think_chars,
        "content_head": "".join(content_parts)[:8000],
        "output_text": "".join(output_parts),
    }


# 每个地址最近一次流式回复里的 system_fingerprint；llama.cpp 在这里写的就是 build_info（如 b6123-abcdef0）
_SYSTEM_FINGERPRINTS: Dict[str, str] = {}


def run_single_completion(
    endpoint: str,
    model_name: str,
    prompt: str,
    gen_tokens: int,
    api_key: Optional[str] = None,
    timeout: float = 300.0,
    ttft_overhead_s: float = 0.0,
    no_think: bool = False,
    on_tokens: Optional[Callable[[int], None]] = None,
    trace: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Stream one request and time it. on_tokens(n) gets the rough token count so far; it must return at once.

    trace, when given, is filled with one entry per streamed chunk (characters so far, arrival time, and the
    engine's own running timings where it reports them), so a part of the output can be timed on its own."""
    _check_stop()
    try:
        return _stream_completion(endpoint, model_name, prompt, gen_tokens, api_key=api_key, timeout=timeout,
                                  ttft_overhead_s=ttft_overhead_s, no_think=no_think, on_tokens=on_tokens, trace=trace)
    finally:
        _check_stop()   # 停止时连接是被切断的：读到一半的结果和随之而来的报错都不算数


def _stream_completion(
    endpoint: str,
    model_name: str,
    prompt: str,
    gen_tokens: int,
    api_key: Optional[str] = None,
    timeout: float = 300.0,
    ttft_overhead_s: float = 0.0,
    no_think: bool = False,
    on_tokens: Optional[Callable[[int], None]] = None,
    trace: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    ollama_root = ollama_native_root(endpoint, api_key=api_key)
    if ollama_root:
        try:
            return _run_ollama_native_completion(
                ollama_root, model_name, prompt, gen_tokens, api_key=api_key, timeout=timeout, no_think=no_think,
                on_tokens=on_tokens, trace=trace,
            )
        except urllib.error.HTTPError as e:
            if e.code not in (404, 405, 501):
                raise
            # 原生接口不可用（反代只暴露了 /v1 等）：退回 OpenAI 兼容接口
            _OLLAMA_NATIVE_ROOTS[endpoint.rstrip("/")] = None

    url = f"{endpoint.rstrip('/')}/chat/completions"
    ep_key = endpoint.rstrip("/")
    body: Dict[str, Any] = {
        "model": model_name,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": gen_tokens,
        "temperature": 0,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    # 让模型跑满 max_tokens，避免提前结束导致生成数过少（< 64 不计入天梯）。
    # llama.cpp / vLLM / SGLang 支持该参数；不支持且报 400/422 的服务会自动去掉重试。
    use_ignore_eos = ep_key not in _NO_IGNORE_EOS_ENDPOINTS
    if use_ignore_eos:
        body["ignore_eos"] = True
    # 代码档关闭思考：vLLM / SGLang / llama.cpp / Radiance 等认 chat_template_kwargs.enable_thinking；不认且报错的服务去掉重试
    # Qwen4 模板不读 enable_thinking / reasoning_effort，实测 thinking_budget: 0 才生效（Radiance 2.13.0，2026-12-24）
    use_no_think = no_think and ep_key not in _NO_THINK_PARAM_ENDPOINTS
    if use_no_think:
        body["chat_template_kwargs"] = {"enable_thinking": False}
        body["thinking_budget"] = 0
        # 混元 Hy4 / Hy4.1 的模板只认 reasoning_effort，关思考的取值是 no_think（官方模型卡）；别的模型不认这个值，不能都带上
        if (parse_model_name(model_name) or ("", ""))[0] == "hy":
            body["chat_template_kwargs"]["reasoning_effort"] = "no_think"
    # 让引擎在每段输出里带上累计计时（llama.cpp / Radiance 支持），才能单独算出其中一段的速度
    use_trace = trace is not None and ep_key not in _NO_CHUNK_TIMINGS_ENDPOINTS
    if use_trace:
        body["timings_per_token"] = True
    headers = {"Content-Type": "application/json", "Accept": "text/event-stream", "User-Agent": USER_AGENT}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    t_start = time.perf_counter()
    t_first: Optional[float] = None
    t_end: Optional[float] = None
    chunk_tokens = 0
    out_chars = 0
    think_chars = 0
    content_parts: List[str] = []
    output_parts: List[str] = []
    usage: Dict[str, Any] = {}
    timings: Dict[str, Any] = {}

    try:
        resp_cm = _urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        if use_trace and e.code in (400, 422):
            _NO_CHUNK_TIMINGS_ENDPOINTS.add(ep_key)
            return run_single_completion(
                endpoint, model_name, prompt, gen_tokens, api_key=api_key, timeout=timeout,
                ttft_overhead_s=ttft_overhead_s, no_think=no_think, on_tokens=on_tokens, trace=trace,
            )
        if use_no_think and e.code in (400, 422):
            _NO_THINK_PARAM_ENDPOINTS.add(ep_key)
            return run_single_completion(
                endpoint, model_name, prompt, gen_tokens, api_key=api_key, timeout=timeout,
                ttft_overhead_s=ttft_overhead_s, no_think=no_think, on_tokens=on_tokens, trace=trace,
            )
        if use_ignore_eos and e.code in (400, 422):
            _NO_IGNORE_EOS_ENDPOINTS.add(ep_key)
            return run_single_completion(
                endpoint, model_name, prompt, gen_tokens, api_key=api_key, timeout=timeout,
                ttft_overhead_s=ttft_overhead_s, no_think=no_think, on_tokens=on_tokens, trace=trace,
            )
        raise

    _SYSTEM_FINGERPRINTS.pop(ep_key, None)   # 网页版开着时服务可能已换了版本，不留上一次的值
    with resp_cm as resp:
        for raw_line in resp:
            line = raw_line.decode("utf-8", errors="ignore").strip()
            if not line or not line.startswith("data:"):
                continue
            data_str = line[5:].strip()
            if data_str == "[DONE]":
                break
            try:
                obj = json.loads(data_str)
            except json.JSONDecodeError:
                continue

            if isinstance(obj.get("timings"), dict):
                timings = obj["timings"]
            if isinstance(obj.get("usage"), dict) and obj["usage"]:
                usage = obj["usage"]
            if isinstance(obj.get("system_fingerprint"), str):
                _SYSTEM_FINGERPRINTS[ep_key] = obj["system_fingerprint"]

            choices = obj.get("choices") or []
            if choices and isinstance(choices[0], dict):
                delta = choices[0].get("delta") or {}
                piece = delta.get("content") or delta.get("reasoning_content") or delta.get("reasoning")
                think_piece = delta.get("reasoning_content") or delta.get("reasoning")
                if think_piece and not delta.get("content"):
                    think_chars += len(think_piece)
                elif delta.get("content") and sum(len(x) for x in content_parts) < 8000:
                    content_parts.append(delta["content"])
                if piece:
                    now = time.perf_counter()
                    if t_first is None:
                        t_first = now
                    t_end = now
                    chunk_tokens += 1
                    out_chars += len(piece)
                    output_parts.append(piece)
                    if trace is not None:
                        trace.append({"chars": out_chars, "t": now, "timings": obj.get("timings")})
                    if on_tokens:
                        on_tokens(max(chunk_tokens, out_chars // 4))

    if t_end is None:
        t_end = time.perf_counter()
    if t_first is None:
        raise RuntimeError("Server returned no generated tokens.")

    ttft_s = max(0.001, t_first - t_start)
    raw_decode_s = t_end - t_first
    decode_s = max(0.001, raw_decode_s)

    prompt_tokens = int(
        timings.get("prompt_n")
        or usage.get("prompt_tokens")
        or max(1, round(len(prompt) / 4))
    )
    server_completion = timings.get("predicted_n") or usage.get("completion_tokens")
    tokens_estimated = not server_completion
    if server_completion:
        completion_tokens = int(server_completion)
    else:
        # 服务端未返回 token 数：只按数据包计数会在「一包多 token」（MTP/推测解码/批量推送）时严重低估速度，
        # 因此同时按输出字符数粗估（英文约 4 字符/token），取两者较大值。
        completion_tokens = max(1, chunk_tokens, int(round(out_chars / 4.0)))

    # SSE decode speed: tokens after the first token divided by decode interval.
    sse_tg_tps = max(0.1, (max(1, completion_tokens - 1)) / decode_s) if completion_tokens > 1 else max(0.1, 1.0 / ttft_s)
    # 无服务端计时时只能用首字时间估算读题速度。首字时间里混有网络、排队、套模板与首 token 生成等固定开销，
    # 短上下文时占比很大（1k 档可低估 40% 以上）。若已测得固定开销，先扣除再估算；
    # 扣除后剩余时间过短（开销测量不稳或读题极快）时退回原算法，避免算出离谱的大数。
    prefill_s = ttft_s
    if ttft_overhead_s > 0:
        adjusted = ttft_s - ttft_overhead_s
        if adjusted >= 0.2 * ttft_s:
            prefill_s = adjusted
    sse_pp_tps = max(0.1, prompt_tokens / prefill_s)

    if timings.get("predicted_per_second"):
        tg_tps = float(timings["predicted_per_second"])
        pp_tps = float(timings["prompt_per_second"]) if timings.get("prompt_per_second") else sse_pp_tps
        source = "timings"
    else:
        tg_tps = sse_tg_tps
        pp_tps = sse_pp_tps
        source = "sse"

    return {
        "prompt_tokens": prompt_tokens,
        "gen_tokens": completion_tokens,
        "tg_tps": round(tg_tps, 2),
        "pp_tps": round(pp_tps, 2),
        "sse_tg_tps": round(sse_tg_tps, 2),
        "ttft_ms": round(ttft_s * 1000.0, 1),
        "source": source,
        "tokens_estimated": tokens_estimated,
        "pp_native": source == "timings" and bool(timings.get("prompt_per_second")),
        # 服务端报的输入 token 总数，校准分词比例用。优先 usage：llama.cpp 的 timings.prompt_n 不含命中缓存的那几个 token
        "prompt_tokens_reported": int(usage.get("prompt_tokens") or timings.get("prompt_n") or 0) or None,
        "burst": source == "sse" and completion_tokens > 1 and raw_decode_s < BURST_DECODE_S,
        "think_chars": think_chars,
        "content_head": "".join(content_parts)[:8000],
        "output_text": "".join(output_parts),
        **_draft_stats(timings),
    }


def _draft_stats(timings: Dict[str, Any]) -> Dict[str, Any]:
    """llama.cpp-style servers report draft_n / draft_n_accepted when MTP or speculative decoding is on."""
    try:
        n = int(timings.get("draft_n") or 0)
        acc = int(timings.get("draft_n_accepted") or 0)
        gen = int(timings.get("predicted_n") or 0)
    except (TypeError, ValueError):
        return {}
    if n <= 0:
        return {}
    out = {"draft_n": n, "draft_accepted": max(0, min(acc, n))}
    if gen > 0:
        out["draft_gen"] = gen
    return out


def draft_step_tokens(gen: int, accepted: int) -> Optional[float]:
    """Tokens produced per decode step with speculative decoding: each step emits one verified token plus the
    drafts it accepted, so steps = generated - accepted. Unlike the acceptance rate, this does not depend on how
    many tokens a drafter guesses per step (DFlash2 guesses ~7, MTP usually 1-4), so it compares across drafters."""
    steps = gen - accepted
    if gen <= 0 or accepted < 0 or steps <= 0:
        return None
    return round(gen / steps, 2)


def drafter_display(drafter: Optional[str]) -> str:
    """Name to show for the drafter in front of 'acceptance'; generic when unknown."""
    d = normalize_drafter(drafter)
    if not d or d == "off":
        return T("投机解码", "Draft")
    return " + ".join(DRAFTER_NAMES.get(p, p) for p in d.split("+"))


# 默认开启或常用 MTP 等投机解码、且开关对成绩影响极大的引擎：必须记录 MTP 状态，天梯图才能分开排
MTP_SENSITIVE_ENGINES = tuple(e["id"] for e in ENGINES if e.get("mtp"))


def _detected_from(args: Any) -> Dict[str, str]:
    d = getattr(args, "detected_from", None)
    if not isinstance(d, dict):
        d = {}
        try:
            setattr(args, "detected_from", d)
        except Exception:
            pass
    return d


_LMSTUDIO_RUNTIME_CACHE: Dict[Tuple[str, str], Tuple[Optional[str], Optional[str]]] = {}


def lmstudio_runtime(endpoint: str, model_name: str, api_key: Optional[str] = None) -> Tuple[Optional[str], Optional[str]]:
    """(engine, version) of the runtime LM Studio actually loaded this model with.

    LM Studio's model list only says gguf / mlx, but the same model may run on llama.cpp, MLX or (on a Mac) Splash,
    chosen per model in its settings. Only its native v0 chat reply names the runtime pack, e.g.
    "llama.cpp-mac-arm64-apple-metal-advsimd" / "mlx-llm-mac-arm64-apple-metal-advsimd"; one 1-token request.
    The version is kept for Splash only: for llama.cpp and MLX it is LM Studio's pack number, not the engine's."""
    ep = (endpoint or "").rstrip("/")
    key = (ep, model_name or "")
    if key in _LMSTUDIO_RUNTIME_CACHE:
        return _LMSTUDIO_RUNTIME_CACHE[key]
    out: Tuple[Optional[str], Optional[str]] = (None, None)
    if ep and model_name and is_local_endpoint(ep):
        root = re.sub(r"/v1$", "", ep, flags=re.IGNORECASE)
        headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        payload = {"model": model_name, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 1,
                   "temperature": 0, "stream": False}
        try:
            # 模型没加载时 LM Studio 会先加载它（测速本来也要加载），所以给足时间
            rt = (http_json(f"{root}/api/v0/chat/completions", payload, headers=headers, timeout=180.0) or {}).get("runtime")
            name = rt.get("name") if isinstance(rt, dict) else None
            eng = infer_engine_from_text(name) if isinstance(name, str) else None
            if eng in ("llamacpp", "mlx", "splash"):
                out = (eng, _clean_version(rt.get("version")) if eng == "splash" else None)
        except Exception:
            pass
    _LMSTUDIO_RUNTIME_CACHE[key] = out
    return out


def apply_self_report(args: Any, endpoint: str, model_name: str) -> Dict[str, Any]:
    """Fill engine / engine_version / kv_cache / quant / drafter / mtp from the server's own report.

    Anything the user gave on the command line (or in a note) is kept and marked as "user"; only empty
    fields are filled. Records where each value came from in args.detected_from."""
    api_key = getattr(args, "api_key", None)
    rep = probe_server(endpoint, model_name, api_key=api_key) if endpoint else {}
    src = rep.get("sources") or {}
    det = _detected_from(args)
    for attr, field in (("engine", "engine"), ("engine_version", "engine_version"), ("kv_cache", "kv"),
                        ("quant", "quant")):
        if getattr(args, attr, None):
            det.setdefault(field, "user")
        elif field == "engine":
            eng = infer_engine_auto(endpoint, model_name, api_key=api_key)
            if eng:
                args.engine = eng
                det["engine"] = f"server:{src['engine']}" if rep.get("engine") == eng and src.get("engine") else "guess"
        elif field == "quant":
            q = detect_server_quant(endpoint, model_name, api_key=api_key, engine=args.engine)
            if q:
                args.quant = q
                det["quant"] = f"server:{src['quant']}" if rep.get("quant") else "name"
        elif rep.get(field):
            setattr(args, attr, rep[field])
            det[field] = f"server:{src.get(field, '?')}"
        elif field == "engine_version":
            ver, where = detect_installed_version(endpoint, getattr(args, "engine", None))
            if ver:
                args.engine_version = ver
                det[field] = where
    if rep.get("runtime") in ("lmstudio", "lmstudio-mlx") and det.get("engine") != "user":
        eng, ver = lmstudio_runtime(endpoint, model_name, api_key=api_key)
        if eng:
            args.engine = eng
            det["engine"] = "server:/api/v0/chat/completions runtime.name"
            if ver and not getattr(args, "engine_version", None):
                args.engine_version = ver
                det["engine_version"] = "server:/api/v0/chat/completions runtime.version"
    drafter = normalize_drafter(getattr(args, "drafter", None))
    if drafter:
        args.drafter = drafter
        det["drafter"] = "user"
    elif rep.get("drafter") and (getattr(args, "mtp", None) is None
                                 or (args.mtp == "true" and rep["drafter"] != "off")):
        # 用户只说「开启」（--mtp true，或网页上预填的「开启」）时，具体是哪种草稿器仍以服务端自报为准
        args.drafter = rep["drafter"]
        det["drafter"] = f"server:{src.get('drafter', '?')}"
    if getattr(args, "mtp", None) is not None:
        det.setdefault("mtp", "user")
    elif getattr(args, "drafter", None):
        args.mtp = "false" if args.drafter == "off" else "true"
        det["mtp"] = det.get("drafter", "server")
    return rep


def fill_version_from_fingerprint(args: Any, endpoint: str) -> None:
    """After testing: take llama.cpp's version from the replies when /props was not readable (e.g. behind a proxy).

    Only for llama.cpp and Avalon (its fork), and only when the text looks like llama.cpp's "b<number>-<commit>":
    other engines put unrelated things in system_fingerprint."""
    if getattr(args, "engine_version", None) or (getattr(args, "engine", None) or "").lower() not in ("llamacpp", "avalon"):
        return
    fp = _SYSTEM_FINGERPRINTS.get((endpoint or "").rstrip("/"), "").strip()
    ver = _apply_probe_map("version_text", fp) if re.fullmatch(r"b\d+-[0-9a-f]{7,40}", fp) else None
    if ver:
        args.engine_version = ver
        _detected_from(args)["engine_version"] = "server:system_fingerprint"


def build_detected_from(args: Any) -> Optional[Dict[str, str]]:
    """Where each software field came from, for the leaderboard to tell confirmed values from guesses:
    server (the engine's own report) / timings (draft stats seen while testing) / name (model or file name) /
    guess (weak signals such as the port) / user (typed by the person)."""
    det = _detected_from(args)
    out: Dict[str, str] = {}
    for field in ("engine", "engine_version", "quant", "kv", "mtp"):
        v = det.get(field)
        if field == "mtp" and not v:
            v = det.get("drafter")
        if not v:
            continue
        kind = str(v).split(":", 1)[0]
        out[field] = kind if kind in ("server", "timings", "name", "guess", "user") else "guess"
    return out or None


DRAFTER_NAMES = {"mtp": "MTP", "dflash2": "DFlash2", "dspark": "DSpark", "dfly2": "DFly2", "eagle": "EAGLE",
                 "lookup": "Lookup", "draft": "Draft model", "medusa": "Medusa", "lilicorr": "LiliCorr",
                 "hybrid": "Hybrid"}


def describe_mtp(args: Any) -> str:
    """Human-readable speculative-decoding state for the summary lines (args.mtp means "any drafter is on")."""
    names = dict(DRAFTER_NAMES, draft=T("草稿模型", "draft model"))
    if (getattr(args, "engine", None) or "").lower() == "qwen4_fast":
        # qwen4_fast 的 hybrid 是 DFlash2 的扩展（历史里有匹配就用 Prompt Lookup，没有才用 DFlash2），不是 MTP
        names["hybrid"] = "Hybrid = DFlash2 + Prompt Lookup"
    d = getattr(args, "drafter", None)
    if getattr(args, "mtp", None) == "false" or d == "off":
        return T("关闭", "off")
    if d:
        return T("开启（", "on (") + " + ".join(names.get(p, p) for p in d.split("+")) + T("）", ")")
    if getattr(args, "mtp", None) == "true":
        return T("开启", "on")
    return T("未知", "unknown")


def infer_mtp_from_results(results: List[Dict[str, Any]]) -> Optional[bool]:
    """True when the server reported draft tokens (MTP / speculative decoding active); otherwise unknown."""
    return True if any((r or {}).get("draft_accept_rate") is not None for r in results) else None


def llamacpp_mtp_hint(runtime: Optional[str], model_id: Optional[str], saw_drafts: Optional[bool],
                      mtp: Optional[str]) -> Optional[str]:
    """A hint when plain llama.cpp ran a model that ships MTP layers without using them.

    llama-server's --spec-type defaults to none, so the MTP layers inside a Qwen4 GGUF are ignored unless asked for.
    Not for Ollama / LM Studio (no such switch there), nor when drafts were seen or the user said it is off."""
    if runtime != "llamacpp" or saw_drafts or mtp == "false" or not (model_id or "").startswith("qwen4"):
        return None
    return T("▸ 这个模型自带 MTP 层，但本次没有草稿统计：llama.cpp 默认不开投机解码，要在启动参数里加 "
             "--spec-type draft-mtp 才会用上，写代码等场景通常明显更快。有意关闭的话可以忽略。",
             "▸ This model ships MTP layers, but no draft stats came back: llama.cpp leaves speculative decoding off "
             "unless started with --spec-type draft-mtp, which is usually much faster on code. Ignore this if it is off on purpose.")


def measure_ttft_overhead(
    endpoint: str, model_name: str, api_key: Optional[str] = None, probes: int = 3
) -> Optional[float]:
    """Median first-token latency of a near-empty prompt = fixed per-request overhead (seconds).

    Only meaningful for engines without server-side timings. Returns None when the server does
    report timings (no correction needed) or the probe fails.
    """
    vals: List[float] = []
    for i in range(max(1, probes)):
        try:
            r = run_single_completion(endpoint, model_name, f"Hi {i}", 4, api_key=api_key, timeout=60.0)
        except Exception:
            return None
        if r.get("source") == "timings":
            return None
        vals.append(float(r["ttft_ms"]) / 1000.0)
    return statistics.median(vals) if vals else None


def sample_timing_problem(s: Dict[str, Any]) -> Optional[str]:
    """Why one run's timing can't be trusted, or None. Keys: burst / implausible_tg / implausible_pp / echo."""
    if s.get("burst"):
        return "burst"
    if float(s.get("tg_tps") or 0) > MAX_PLAUSIBLE_TG_TPS:
        return "implausible_tg"
    if float(s.get("pp_tps") or 0) > MAX_PLAUSIBLE_PP_TPS:
        return "implausible_pp"
    if float(s.get("copied_share") or 0) >= ECHO_MAX_SHARE:
        return "echo"
    return None


TIMING_PROBLEM_TEXT = {
    "burst": ("生成的 token 是同时一次性到达的（服务端没有逐个流式输出），测不出生成速度",
              "the generated tokens arrived all at once (the server did not stream them one by one), "
              "so generation speed cannot be measured"),
    "implausible_tg": (f"生成速度超过 {int(MAX_PLAUSIBLE_TG_TPS)} tok/s，单路请求在本地硬件上不可能达到",
                       f"generation speed above {int(MAX_PLAUSIBLE_TG_TPS)} tok/s is impossible for a single "
                       "request on local hardware"),
    "implausible_pp": (f"读题速度超过 {int(MAX_PLAUSIBLE_PP_TPS)} tok/s，本地硬件不可能达到",
                       f"prompt processing above {int(MAX_PLAUSIBLE_PP_TPS)} tok/s is impossible on local hardware"),
    "echo": ("模型在大段照抄题目原文，没有自己写；照抄的内容投机解码几乎全能猜中，速度会虚高",
             "the model copied long passages of the prompt instead of writing its own text; speculative decoding "
             "guesses copied text almost perfectly, which inflates the speed"),
}


def timing_problem_text(prob: str) -> str:
    return T(*TIMING_PROBLEM_TEXT[prob])


def tier_timing_problem(samples: List[Dict[str, Any]]) -> Optional[str]:
    """A tier is invalid when at least half of its runs have untrustworthy timing."""
    probs = [p for p in (sample_timing_problem(s) for s in samples) if p]
    if not samples or len(probs) * 2 < len(samples):
        return None
    return max(sorted(set(probs)), key=probs.count)


def tier_quality_warnings(samples: List[Dict[str, Any]], gen_tokens_cap: int) -> List[str]:
    """Human-readable warnings for a finished context tier (shared by CLI and WebUI)."""
    warns: List[str] = []
    if not samples:
        return warns
    prob = tier_timing_problem(samples)
    if prob == "echo":
        fake = statistics.median(float(s.get("tg_tps") or 0) for s in samples if sample_timing_problem(s) == "echo")
        warns.append(T(f"成绩无效：{timing_problem_text(prob)}。{fake:.0f} tok/s 只是抄原文的速度，平时聊天、写作达不到，"
                       f"不会保存或上传。",
                       f"Invalid result: {timing_problem_text(prob)}. {fake:.0f} tok/s is only the speed of copying; normal "
                       f"chat and writing will not reach it. It will not be saved or uploaded."))
        return warns
    if prob:
        warns.append(T(
            f"计时无效：{timing_problem_text(prob)}。推理服务可能返回了缓存或模拟数据、没有真正在 GPU 上推理，"
            f"或中间有代理缓冲了响应。本档成绩不会保存或上传。",
            f"Invalid timing: {timing_problem_text(prob)}. The server may have returned cached or fake data, "
            f"not really run on the GPU, or a proxy buffered the response. This tier will not be saved or uploaded.",
        ))
        return warns
    samples = [s for s in samples if not sample_timing_problem(s)]
    med_gen = int(round(statistics.median(s["gen_tokens"] for s in samples)))
    if med_gen < LADDER_MIN_GEN_TOKENS:
        warns.append(T(
            f"模型每轮只生成了约 {med_gen} 个 token 就提前结束（天梯要求 ≥{LADDER_MIN_GEN_TOKENS}），"
            f"本档成绩可以上传但不会计入速度天梯。可换用不会过早停止的模型/对话模板，或确认服务端支持 ignore_eos。",
            f"The model stopped after only about {med_gen} tokens per run (the leaderboard needs ≥{LADDER_MIN_GEN_TOKENS}). "
            f"This tier can be uploaded but will not count on the leaderboard. Use a model / chat template that does not "
            f"stop early, or make sure the server supports ignore_eos.",
        ))
    elif med_gen < min(gen_tokens_cap, 256) * 0.5:
        warns.append(T(
            f"模型每轮只生成了约 {med_gen} 个 token（上限 {gen_tokens_cap}），样本偏短，成绩波动可能较大。",
            f"The model generated only about {med_gen} tokens per run (limit {gen_tokens_cap}); short samples may make results noisy.",
        ))
    missing = [s for s in samples if s.get("tokens_estimated")]
    if missing:
        if all(s.get("source") == "timings" for s in missing):
            warns.append(T("推理服务未返回生成 token 数，数量为估算值。生成速度仍采用服务端原生计时。",
                           "Generated token counts are estimated. Generation speed uses native server timings."))
        else:
            warns.append(T("推理服务未返回生成 token 数，相关轮次的客户端生成速度使用估算数量，可能有偏差。",
                           "Generated token counts are unavailable. Client speeds based on estimated counts may be inaccurate."))
    return warns


LogFn = Callable[..., None]


def _stderr_log(msg: str, color: Optional[str] = None) -> None:
    print(_c(msg, color) if color else msg, file=sys.stderr)


def _runs_en(n: Any) -> str:
    return f"{n} run" if str(n) == "1" else f"{n} runs"


def source_label(source: Optional[str]) -> str:
    return T("服务端精确计时", "server timings") if source == "timings" else T("客户端流式计时", "client stream timing")


def measurement_quality(samples: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Sample CV in percent over the same rounds used for the medians."""
    total = len(samples)
    excluded = [{"run": i, "reason": reason} for i, s in enumerate(samples, 1)
                if (reason := sample_timing_problem(s))]
    samples = [s for s in samples if not sample_timing_problem(s)]
    cv = {}
    for key in ("tg_tps", "pp_tps", "ttft_ms"):
        values = [s[key] for s in samples]
        mean = statistics.mean(values) if values else 0
        cv[key] = 100 * statistics.stdev(values) / mean if len(values) > 1 and mean > 0 else None
    estimated = any(s.get("tokens_estimated", True) or not s.get("prompt_tokens_reported") for s in samples)
    native = all(s.get("source") == "timings" and s.get("pp_native") for s in samples)
    if len(excluded) * 2 >= total:
        grade = "N/A"
    elif estimated:
        grade = "C"
    elif not native:
        grade = "B"
    elif (not excluded and total >= 3
          and all(cv[k] is not None and cv[k] <= 5 for k in ("tg_tps", "pp_tps"))
          and cv["ttft_ms"] is not None
          and (cv["ttft_ms"] <= 10 or statistics.stdev(s["ttft_ms"] for s in samples) <= 10)):
        grade = "S"
    else:
        grade = "A"
    return {"confidence": grade, "cv_pct": {k: round(v, 2) if v is not None else None for k, v in cv.items()},
            "sample_count": len(samples), "sample_total": total, "excluded_runs": excluded}


def quality_text(result: Dict[str, Any]) -> str:
    cv = result["cv_pct"]
    def fmt(key: str) -> str:
        return "—" if cv[key] is None else f"{cv[key]:.2f}%"
    title = T("可信度", "Confidence")
    label = T("波动率", "CV")
    valid = T("有效", "valid")
    count = f"{result['sample_count']}/{result['sample_total']}"
    return (f"{title} {result['confidence']} | {valid} {count} | {label} "
            f"TG {fmt('tg_tps')} · PP {fmt('pp_tps')} · TTFT {fmt('ttft_ms')}")


def _invalid_run_text(s: Dict[str, Any]) -> str:
    prob = sample_timing_problem(s)
    if prob == "echo":
        return T(f" | 照抄题目 {s['copied_share']:.0%}，无效", f" | {s['copied_share']:.0%} copied from the prompt, invalid")
    return T(" | 计时无效", " | invalid timing") if prob else ""


def benchmark_context(
    endpoint: str,
    model_name: str,
    ctx_prompt: int,
    gen_tokens: int,
    runs: int,
    api_key: Optional[str] = None,
    chars_per_token: float = DEFAULT_CHARS_PER_TOKEN,
    tier_label: Optional[str] = None,
    log: Optional[LogFn] = None,
    timeout: Optional[float] = None,
    ttft_overhead_s: float = 0.0,
    drafter: Optional[str] = None,
    workload: str = "prose",
    pro: bool = False,
    progress: Optional[Dict[str, Any]] = None,
    no_think: bool = False,
    skip_copy: bool = False,
) -> Tuple[Dict[str, Any], float]:
    """Run one context tier (median of N runs). Shared by the CLI and the local WebUI.

    workload="code" runs the fixed coding task instead (thinking off, ctx_prompt ignored) and marks the result.
    skip_copy=True keeps thinking on, lets the model finish copying the prompt and times what it writes next
    (marked echo_skipped). no_think=True turns thinking off instead (marked thinking_off when that really worked)."""
    emit = log or _stderr_log
    is_code = workload == "code"
    samples: List[Dict[str, Any]] = []
    # The runner sets the count using the nominal tier before prompt trimming.
    tier_runs = max(1, runs)
    req_timeout = timeout or timeout_for_ctx(ctx_prompt)
    ctx_lbl = tier_label or (T("代码", "code") if is_code else format_ctx_label(ctx_prompt))
    # 同一档的几轮用同一个分词比例，输入长度完全一样；测完这一档再按实测更新，交给下一档
    cpt = chars_per_token
    measured_cpts: List[float] = []
    if is_code:
        emit(T(
            f"\n>> 开始测速 [代码]（固定编程题，关闭思考，每轮生成上限 {gen_tokens} tok，共 {tier_runs} 轮；"
            f"单独成榜，不和文字档比）：",
            f"\n>> Benchmarking [code] (fixed coding task, thinking off, up to {gen_tokens} tok per run, "
            f"{_runs_en(tier_runs)}; ranked separately from the text tiers):",
        ), "1;36")
    else:
        emit(T(
            f"\n>> 开始测速 [{ctx_lbl} 上下文]（{'关闭思考，' if no_think else '等抄完题目再计速，' if skip_copy else ''}输入 ≈{ctx_prompt} tok，每轮生成上限 {gen_tokens} tok，共 {tier_runs} 轮）：",
            f"\n>> Benchmarking [{ctx_lbl} context] ({'thinking off, ' if no_think else 'timed after the copied prompt, ' if skip_copy else ''}input ≈{ctx_prompt} tok, up to {gen_tokens} tok generated per run, {_runs_en(tier_runs)}):",
        ), "1;36")
    state = progress if progress is not None else new_progress()
    # 跳过抄题时多留出整道题的长度，让模型抄完后还能写满要计速的部分
    max_gen = echo_skip_tokens(ctx_prompt, gen_tokens) if skip_copy else gen_tokens
    for i in range(tier_runs):
        # 定长 nonce：各轮题目只差这几个数字，字符数不变
        nonce = f"{ctx_prompt}-{i}-{int(time.time() * 1000) % 100000:05d}"
        prompt = build_code_prompt(nonce) if is_code else build_prompt(ctx_prompt, nonce, chars_per_token=cpt)
        slow_hint = T("（长上下文读题较慢，请耐心等待）", " (long contexts take a while to read, please wait)") if ctx_prompt >= 16384 else ""
        state.update(label=ctx_lbl, phase="read", live_tps=None, run=i + 1, runs=tier_runs, frac=i / tier_runs)

        first_chunk = None
        streamed = 0

        def on_tokens(n: int, base: int = i) -> None:
            # Exclude prompt processing and the first batch from the live estimate.
            nonlocal first_chunk, streamed
            streamed = n
            now = time.monotonic()
            if first_chunk is None:
                first_chunk = (now, n)
            elapsed = now - first_chunk[0]
            if elapsed >= 0.25 and n > first_chunk[1]:
                state["live_tps"] = round((n - first_chunk[1]) / elapsed * state["token_scale"][workload], 1)
            # 封顶 99%：真正结束以服务端返回为准
            state["frac"] = (base + min(0.99, n / max(1, max_gen))) / tier_runs
            state["phase"] = "generate"

        spin = _TierBar(state, enabled=log is None)
        if slow_hint and not spin.enabled:
            emit(T(f"   第 {i + 1}/{tier_runs} 轮进行中{slow_hint}...", f"   Run {i + 1}/{tier_runs} in progress{slow_hint}..."))
        with spin:
            trace: List[Dict[str, Any]] = []
            r = run_single_completion(
                endpoint, model_name, prompt, max_gen, api_key=api_key, timeout=req_timeout,
                ttft_overhead_s=ttft_overhead_s, no_think=is_code or no_think, on_tokens=on_tokens,
                **({"trace": trace} if skip_copy else {}),
            )
        state["frac"] = (i + 1) / tier_runs
        if not is_code:
            r["copied_share"] = copied_share(prompt, r.get("output_text") or "")
        if streamed and r.get("gen_tokens") and not r.get("tokens_estimated"):
            state["token_scale"][workload] = r["gen_tokens"] / streamed
        if skip_copy:
            tail = sample_after_copy(prompt, r, trace, gen_tokens)
            if tail:
                r = dict(tail, copied_share=copied_share(prompt, tail["output_text"]))
            else:
                r["copied_share"] = 1.0  # 抄完后剩的太少，没有可计速的内容
        samples.append(r)
        if not is_code and sample_timing_problem(r) in (None, "echo"):
            measured = measured_chars_per_token(prompt, r)
            if measured:
                measured_cpts.append(measured)
        src_lbl = source_label(r["source"])
        tg_txt = _c(str(r['tg_tps']), '1;33') if log is None else r['tg_tps']
        emit(
            T(
                f"   第 {i + 1}/{tier_runs} 轮：生成 {tg_txt} tok/s | "
                f"读题 {r['pp_tps']} tok/s | 首字 {r['ttft_ms']} ms（输入 {r['prompt_tokens']} / 生成 {r['gen_tokens']} tok，{src_lbl}）",
                f"   Run {i + 1}/{tier_runs}: generation {tg_txt} tok/s | "
                f"prompt {r['pp_tps']} tok/s | TTFT {r['ttft_ms']} ms (input {r['prompt_tokens']} / generated {r['gen_tokens']} tok, {src_lbl})",
            )
            + (draft_text(r, drafter) if r.get("draft_n") else "")
            + (T(f" | 已跳过抄题的 {r['skipped_tokens']} tok", f" | skipped {r['skipped_tokens']} copied tok") if r.get("skipped_tokens") else "")
            + _invalid_run_text(r)
        )
        # 抄题的轮次已占到一半，这一档注定作废，剩下的轮次不用再跑
        if sum(sample_timing_problem(x) == "echo" for x in samples) * 2 >= tier_runs:
            break

    quality = measurement_quality(samples)
    prob = tier_timing_problem(samples)
    # 整档因抄题作废时，每轮后面已标明「无效」，原因只在下面说一次
    for item in quality["excluded_runs"] if prob != "echo" else []:
        reason = timing_problem_text(item["reason"])
        emit(T(f"   ! 已排除第 {item['run']} 轮，{reason}", f"   ! Excluded run {item['run']} — {reason}"), "33")
    for w in tier_quality_warnings(samples, gen_tokens):
        emit(f"   ! {w}", "33")
    if prob:
        bad = dict(quality, timing_invalid=prob, runs=tier_runs, ctx_prompt=ctx_prompt)
        if prob == "echo":
            # 计时本身可信，只是内容不对：留着读题速度，供后面的长档位估算耗时和超时
            if measured_cpts:
                cpt = statistics.median(measured_cpts)
            for key in ("tg_tps", "pp_tps"):
                bad[key] = round(statistics.median(s[key] for s in samples), 2)
        return bad, cpt
    samples = [s for s in samples if not sample_timing_problem(s)]
    if measured_cpts:
        cpt = statistics.median(measured_cpts)

    res = {
        "ctx_prompt": int(round(statistics.median(s["prompt_tokens"] for s in samples))),
        "gen_tokens": int(round(statistics.median(s["gen_tokens"] for s in samples))),
        "tg_tps": round(statistics.median(s["tg_tps"] for s in samples), 2),
        "pp_tps": round(statistics.median(s["pp_tps"] for s in samples), 2),
        "sse_tg_tps": round(statistics.median(s["sse_tg_tps"] for s in samples), 2),
        "ttft_ms": round(statistics.median(s["ttft_ms"] for s in samples), 1),
        "runs": tier_runs,
        "source": "timings" if all(s["source"] == "timings" for s in samples) else "sse",
    }
    draft_n = sum(int(s.get("draft_n") or 0) for s in samples)
    if is_code:
        res["workload"] = "code"
        problem = code_sample_problem(samples)
        if problem:
            res["code_invalid"] = problem
    else:
        res["prompt_id"] = PROMPT_ID  # 题目版本：换过题目的文字档成绩不能直接比
        if skip_copy:
            res["echo_skipped"] = True
        if no_think and not any(still_thinking(x) for x in samples):
            res["thinking_off"] = True
    if draft_n > 0:
        res["draft_accept_rate"] = round(sum(int(s.get("draft_accepted") or 0) for s in samples) / draft_n, 3)
        with_gen = [s for s in samples if s.get("draft_n") and s.get("draft_gen")]
        if with_gen:
            spt = draft_step_tokens(sum(int(s["draft_gen"]) for s in with_gen),
                                    sum(int(s.get("draft_accepted") or 0) for s in with_gen))
            if spt:
                res["draft_step_tokens"] = spt
    res.update(quality)
    res["mode"] = "pro" if pro else "standard"
    if log is None and not res.get("code_invalid"):
        emit(f"   ✓ {progress_item(state)}[{ctx_lbl}] {progress_bar(1.0)} {T('完成', 'done')}", "32")
    if pro and not res.get("code_invalid"):
        emit("   " + quality_text(res))
    return res, cpt


def result_label(r: Dict[str, Any]) -> str:
    """Tier label of an uploaded result: 1k / 32k ... or 代码 / code."""
    if r.get("workload") == "code":
        return T("代码", "code")
    return format_ctx_label(int(r.get("ctx_prompt") or 0))


def still_thinking(smp: Dict[str, Any]) -> bool:
    """The model wrote reasoning although it was asked not to (the engine ignored the switch)."""
    think = int(smp.get("think_chars") or 0)
    return think > 200 and think > len(str(smp.get("content_head") or "")) * 0.2


def echo_tag(r: Dict[str, Any]) -> str:
    """How a tier whose first attempt was copied from the prompt was measured in the end."""
    if r.get("echo_skipped"):
        return T(" · 已跳过抄题", " · copied part skipped")
    return T(" · 已关思考", " · thinking off") if r.get("thinking_off") else ""


def echo_notes(results: List[Dict[str, Any]]) -> List[str]:
    """Lines for the result cards, explaining the tiers that were re-run because the model copied the prompt."""
    notes = []
    for key, zh, en in (
        ("echo_skipped", "这个速度可以放心参考。测速时模型开着思考，它先把题目原样抄了一遍。照抄特别快，算进去成绩会虚高，所以抄的那段不计，只算它自己写内容的速度",
         "You can rely on this speed. Thinking was on, and the model first copied the question word for word. "
         "Copying is unusually fast and would inflate the result, so that part is left out: "
         "this is only the speed of its own writing"),
        ("thinking_off", "这条成绩是关掉模型的“思考”后测的。很多模型回答前会先思考一段。这次开着思考测时，模型一直在照抄题目，速度虚高、不能用，测速工具就自动关掉思考重测了一次。你平时开着思考用，速度可能和这里略有不同",
         "This result was measured with the model’s “thinking” turned off. Many models think before they answer. "
         "With thinking on, this one kept copying the question, which made the speed look too high to use, "
         "so the tool turned thinking off and tested again. "
         "If you normally use it with thinking on, your speed may differ slightly"),
    ):
        lbls = [result_label(r) for r in results if r.get(key)]
        if lbls:
            notes.append(f"[{_sep().join(lbls)}] {T(zh, en)}")
    return notes


def code_sample_problem(samples: List[Dict[str, Any]]) -> Optional[str]:
    """Why a code-tier run cannot go on the code board, or None.

    thinking: the model still wrote reasoning (the engine ignored the switch), so the speed is of prose, not code.
    not_code: the reply does not look like Python code."""
    for smp in samples:
        if still_thinking(smp):
            return "thinking"
        if not looks_like_code(str(smp.get("content_head") or "")):
            return "not_code"
    return None


def draft_text(r: Dict[str, Any], drafter: Optional[str] = None) -> str:
    """' | DFlash2 接受率 37%（每步 3.6 tok）' for one run's draft stats."""
    name = drafter_display(drafter)
    rate = r["draft_accepted"] / r["draft_n"]
    spt = draft_step_tokens(int(r.get("draft_gen") or 0), int(r.get("draft_accepted") or 0))
    return T(
        f" | {name}{' ' if name[-1:].isascii() else ''}接受率 {rate:.0%}" + (f"（每步 {spt:.1f} tok）" if spt else ""),
        f" | {name} acceptance {rate:.0%}" + (f" ({spt:.1f} tok/step)" if spt else ""),
    )


# 单个请求的超时上限：再慢的机器也不让一轮等超过 2 小时
MAX_REQUEST_TIMEOUT = 7200.0


def estimate_tier_timeout(target_ctx: int, prev: Optional[Dict[str, Any]]) -> float:
    """Socket timeout only. Allow for a 50% prefill slowdown at long contexts."""
    base = timeout_for_ctx(target_ctx)
    pp = float((prev or {}).get("pp_tps") or 0)
    if pp <= 0 or not prev or not prev.get("ctx_prompt"):
        return base
    slow_prefill = target_ctx / (pp * 0.5)
    return min(MAX_REQUEST_TIMEOUT, max(base, slow_prefill * 1.5 + 120.0))


def estimate_run_seconds(target_ctx: int, gen_tokens: int, prev: Optional[Dict[str, Any]]) -> Optional[float]:
    """Rough estimate, only used to decide whether to ask before a long tier; never shown. Add 15% to prefill, then budget the full output."""
    if not prev or prev.get("timing_invalid") not in (None, "echo"):
        return None
    pp = float(prev.get("pp_tps") or 0)
    tg = float(prev.get("tg_tps") or 0)
    if pp <= 0 or tg <= 0:
        return None
    return target_ctx / pp * 1.15 + gen_tokens / tg


def plan_tiers(ctx_list: List[int], gen_tokens: int, ctx_limit: Optional[int],
               adaptive: bool = False, code: bool = True) -> Tuple[List[int], List[str]]:
    """Text tiers that fit the server, and the progress rows to show (the code tier is the second row)."""
    planned = [c for c in ctx_list if effective_ctx_target(c, gen_tokens, ctx_limit) is not None]
    if adaptive and 131072 in ctx_list and 131072 not in planned and 65536 not in ctx_list \
            and effective_ctx_target(65536, gen_tokens, ctx_limit) is not None:
        planned.append(65536)
    names = [format_ctx_label(c) for c in planned]
    labels = [str(c) if names.count(name) > 1 else name for c, name in zip(planned, names)]
    if code and planned:
        labels.insert(1, T("代码", "code"))
    return planned, labels


def run_benchmark_tiers(
    endpoint: str,
    model_name: str,
    ctx_list: List[int],
    gen_tokens: int,
    runs: int,
    api_key: Optional[str] = None,
    ctx_limit: Optional[int] = None,
    warmup: bool = True,
    log: Optional[LogFn] = None,
    drafter: Optional[str] = None,
    code: bool = True,
    pro: bool = False,
    adaptive: bool = False,
    confirm: Optional[Callable[[str, List[Dict[str, Any]]], bool]] = None,
    keep_partial: bool = False,
    quick: bool = False,
    progress: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Warm up, then benchmark each context tier in order. Shared by the CLI and the local WebUI.

    With code=True a fixed coding task (thinking off) runs right after the first valid tier, so it is there even
    when a long tier is skipped. It is returned as the last result with workload="code" and has its own board.

    adaptive=True (tiers come from a preset, not typed by the user): fall back to 64k when 128k does not fit, and
    call confirm(label, results) when the estimated tier duration exceeds the preset threshold.
    progress: a new_progress() dict to fill in while running (the web page polls it).
    keep_partial=True: Ctrl+C (or a StopSignal) returns the finished tiers instead of raising.

    A failing tier after at least one success keeps the finished tiers and stops (usually the
    server's context/VRAM limit); a failure on the very first tier is raised to the caller.
    """
    emit = log or _stderr_log
    if pro:
        runs = max(5, min(10, runs))
        emit(T(f"专业模式 · 1k 和代码 {runs} 轮，32k 3 轮，更长的档位 1 轮，取中位数，不重测取优。",
               f"Pro mode · {runs} runs for 1k and code, 3 for 32k, 1 for longer tiers; median, no best-of retries."))
    # 先备好文字档题目：缺文件时在这里下载并提示，失败也在开测前报错，而不是混在预热里看起来像模型加载慢
    load_corpus(log=emit)
    show_prompt_change_notice(emit)
    if not drafter:
        # 显示「DFlash2 接受率」而不是笼统的「MTP 接受率」：一次猜 7 个和猜 2 个的接受率不能直接比
        try:
            drafter = probe_server(endpoint, model_name, api_key=api_key).get("drafter")
        except Exception:
            drafter = None
    if server_busy(endpoint, api_key=api_key):
        emit(T(
            "! 推理服务当前正在处理其他请求（例如有人正在聊天或有后台任务），测出的速度会偏低；"
            "建议先停止其它请求后再测。",
            "! The server is busy with other requests (someone chatting or a background job), so results will be low. "
            "Stop other requests before benchmarking.",
        ), "33")
    warm_source: Optional[str] = None
    if warmup:
        emit(T("\n▸ 正在发送预热请求（避免冷启动影响成绩）...", "\n▸ Sending a warm-up request (so a cold start does not skew results)..."))
        with _Spinner(T("预热中（首次加载模型可能较慢）", "Warming up (the first model load can be slow)"), enabled=log is None):
            warm_source = run_single_completion(
                endpoint, model_name, build_warmup_prompt(ctx_limit), 24, api_key=api_key
            ).get("source")

    overhead = 0.0
    if warm_source != "timings":
        with _Spinner(T("正在测量单次请求固定开销", "Measuring fixed per-request overhead"), enabled=log is None):
            measured = measure_ttft_overhead(endpoint, model_name, api_key=api_key)
        if measured:
            overhead = measured
            emit(T(
                f"▸ 该推理服务未提供服务端计时：已测得单次请求固定开销约 {overhead * 1000:.0f} ms，"
                f"估算读题速度时将扣除这部分开销。",
                f"▸ This server reports no server-side timings: measured a fixed per-request overhead of about "
                f"{overhead * 1000:.0f} ms, which is subtracted when estimating prompt speed.",
            ))

    results: List[Dict[str, Any]] = []
    done: List[Tuple[str, int, float, float]] = []  # (档位标签, 实际输入目标, 超时, 分词比例)，与 results 一一对应，供异常重测使用
    with _Spinner(T("正在校准分词比例", "Calibrating the tokenizer ratio"), enabled=log is None):
        cpt = calibrate_chars_per_token(endpoint, model_name, api_key=api_key, ctx_limit=ctx_limit)
    calibrated = cpt is not None
    if cpt:
        emit(T(f"▸ 分词比例：每 token 约 {cpt:.2f} 个字符，各档输入按此截取。",
               f"▸ Tokenizer ratio: about {cpt:.2f} chars per token; tier inputs are cut to match."))
    else:
        cpt = DEFAULT_CHARS_PER_TOKEN
        emit(T("▸ 服务端没有报输入 token 数，分词比例按每 token 4 个字符估算。",
               "▸ The server reports no input token count; assuming 4 chars per token."), "33")
    queue = list(ctx_list)
    confirm_after = EXTENDED_CONFIRM_S if pro or ctx_list == KNOWN_CTX_TIERS else STANDARD_CONFIRM_S
    stopped = False
    code_res: Optional[Dict[str, Any]] = None
    code_tried = False

    def can_fall_back(failed_ctx: int) -> bool:
        return adaptive and failed_ctx == 131072 and 65536 not in ctx_list

    state = progress if progress is not None else new_progress()
    planned, state["plan"] = plan_tiers(ctx_list, gen_tokens, ctx_limit, adaptive=adaptive, code=code)

    measured_targets: List[int] = []
    rows = {c: i + int(code and i > 0) for i, c in enumerate(planned)}
    try:
        while queue:
            c = queue.pop(0)
            lbl = format_ctx_label(c)
            target = effective_ctx_target(c, gen_tokens, ctx_limit)
            if target is None:
                emit(T(f"▸ 跳过 [{lbl}]（当前服务上下文上限 {ctx_limit} tokens）", f"▸ Skipping [{lbl}] (server context limit is {ctx_limit} tokens)"))
                if can_fall_back(c):
                    queue.insert(0, 65536)
                continue
            row = rows[c]
            lbl = state["plan"][row]
            previous = results[-1] if results else None
            req_timeout = estimate_tier_timeout(target, previous)
            per_run = estimate_run_seconds(target, gen_tokens, previous)
            tier_runs = effective_runs_for_ctx(c, runs, pro)
            if (adaptive and confirm and c >= 32768 and per_run is not None
                    and per_run * tier_runs > confirm_after
                    and not confirm(lbl, results + ([code_res] if code_res else []))):
                stopped = True
                emit(T(f"▸ 已跳过 [{lbl}] 及更长的档位。", f"▸ Skipped [{lbl}] and longer tiers."))
                break
            tier_cpt = cpt * NEAR_LIMIT_SAFETY if calibrated and target < c else cpt
            try:
                start_progress_item(state, row, tier_runs)
                res, measured_cpt = benchmark_context(
                    endpoint,
                    model_name,
                    target,
                    gen_tokens,
                    tier_runs,
                    api_key=api_key,
                    chars_per_token=tier_cpt,
                    tier_label=lbl,
                    log=log,
                    timeout=req_timeout,
                    ttft_overhead_s=overhead,
                    drafter=drafter, pro=pro, progress=state,
                )
                if res.get("timing_invalid") == "echo":
                    try:
                        res = retry_echoed_tier(
                            res, endpoint, model_name, target, gen_tokens, tier_runs, api_key=api_key,
                            chars_per_token=tier_cpt, tier_label=lbl, log=log, timeout=req_timeout,
                            ttft_overhead_s=overhead, drafter=drafter, pro=pro, progress=state, ctx_limit=ctx_limit)
                    except KeyboardInterrupt:
                        # 重测中途停止：抄题的那次不能当成绩，之前测完的档位照常保留
                        state["failed"].append(row)
                        raise
                if not calibrated:
                    cpt = measured_cpt  # 没能事先校准：退回逐档校准，用这一档的实测比例截下一档
                results.append(res)
                measured_targets.append(c)
                done.append((lbl, target, req_timeout, tier_cpt))
                state["failed" if res.get("timing_invalid") else "done"].append(row)
                if code and not code_tried and res.get("timing_invalid") in (None, "echo"):
                    code_tried = True
                    code_res = run_code_tier(endpoint, model_name, [res], api_key=api_key, log=log,
                                             ttft_overhead_s=overhead, drafter=drafter, pro_runs=runs if pro else None, quick=quick,
                                             progress=state)
                    state["done" if code_res else "failed"].append(1)
            except KeyboardInterrupt:
                raise
            except Exception as e:
                if results and can_fall_back(c) and not isinstance(getattr(e, "reason", e), (TimeoutError, socket.timeout)):
                    emit(T(f"! [{lbl}] 测速失败（{e}），改测 64k。", f"! [{lbl}] failed ({e}); trying 64k instead."), "33")
                    rows[65536] = row
                    state["plan"][row] = "64k"
                    queue.insert(0, 65536)
                    continue
                state["failed"].append(row)
                if results:
                    emit(T(
                        f"! [{lbl}] 测速失败（可能超出当前上下文上限、显存不足或等待超时：{e}），已保留已完成档位成绩并停止更高档位。",
                        f"! [{lbl}] failed (context limit exceeded, out of memory or timed out: {e}); keeping finished tiers and skipping larger ones.",
                    ), "33")
                    break
                raise

        # 异常重测：上下文越长生成越慢是常态；若某档比任何一个更长的档位还慢 3% 以上，多半是那一轮碰上了偶发波动
        # （后台任务、降频等）。全部测完后只重测这一档一次，取较好的一次。256k 等最长档只作参照、不重测。
        for i in range(0 if pro or stopped else len(results) - 1):
            cur = results[i]
            lbl, target, req_timeout, tier_cpt = done[i]
            if target >= REMEASURE_MAX_CTX or not cur.get("tg_tps") or cur.get("timing_invalid"):
                continue
            longer = [(done[j][0], results[j]["tg_tps"]) for j in range(i + 1, len(results))
                      if results[j].get("tg_tps") and not results[j].get("timing_invalid")
                      # 一个因抄题换了测法、一个没换，写的内容不同，快慢不能说明有波动
                      and echo_tag(results[j]) == echo_tag(cur)]
            if not longer:
                continue
            ref_lbl, ref_tg = max(longer, key=lambda x: x[1])
            if cur["tg_tps"] >= ref_tg * (1 - REMEASURE_TOLERANCE):
                continue
            emit(T(
                f"\n▸ [{lbl}] 生成速度（{cur['tg_tps']} tok/s）低于更长的 [{ref_lbl}]（{ref_tg} tok/s），"
                f"可能受偶发波动影响，正在重测该档一次...",
                f"\n▸ [{lbl}] generation ({cur['tg_tps']} tok/s) is slower than the longer [{ref_lbl}] ({ref_tg} tok/s), "
                f"probably a one-off fluctuation; re-running this tier once...",
            ))
            retry_label = T(f"复测 {lbl}", f"Retry {lbl}")
            retry_row = len(state["plan"])
            state["plan"].append(retry_label)
            start_progress_item(state, retry_row, 1)
            try:
                again, _ = benchmark_context(
                    endpoint, model_name, target, gen_tokens, 1,
                    api_key=api_key, chars_per_token=tier_cpt, tier_label=retry_label, log=log, progress=state,
                    timeout=req_timeout, ttft_overhead_s=overhead, drafter=drafter,
                    no_think=bool(cur.get("thinking_off")), skip_copy=bool(cur.get("echo_skipped")),
                )
            except KeyboardInterrupt:
                raise
            except Exception as e:
                state["failed"].append(retry_row)
                emit(T(f"! [{lbl}] 重测未完成（{e}），保留原成绩。", f"! [{lbl}] re-run did not finish ({e}); keeping the original result."), "33")
                continue
            state["failed" if again.get("timing_invalid") else "done"].append(retry_row)
            if again.get("timing_invalid"):
                emit(T(f"   [{lbl}] 重测成绩无效，保留原成绩。", f"   [{lbl}] Invalid retry, keeping original."))
                continue
            if again["tg_tps"] > cur["tg_tps"]:
                again["runs"] = int(cur.get("runs") or 1) + 1
                results[i] = again
                emit(T(f"   [{lbl}] 采用重测成绩 {again['tg_tps']} tok/s（原 {cur['tg_tps']} tok/s）",
                       f"   [{lbl}] using the re-run result {again['tg_tps']} tok/s (was {cur['tg_tps']} tok/s)"))
            else:
                emit(T(f"   [{lbl}] 重测结果 {again['tg_tps']} tok/s，保留原成绩 {cur['tg_tps']} tok/s",
                       f"   [{lbl}] re-run gave {again['tg_tps']} tok/s; keeping the original {cur['tg_tps']} tok/s"))
    except KeyboardInterrupt:
        if not keep_partial or not any(not r.get("timing_invalid") for r in results):
            raise
        emit(T("\n▸ 已停止测速，保留已测完的成绩。", "\n▸ Stopped. Finished results are kept."), "33")
    good = drop_invalid_tiers(results, [d[0] for d in done], emit)
    # Keep requested tiers aligned with valid text results, outside the upload payload.
    state["result_targets"] = [c for c, r in zip(measured_targets, results) if not r.get("timing_invalid")]
    if code_res:
        good.append(code_res)
    if quick:
        for result in good:
            result["mode"] = "quick"
    return good


def echo_skip_tokens(ctx_prompt: int, gen_tokens: int) -> int:
    """Output budget for a run that first copies the prompt: the whole prompt, some slack, then the timed part."""
    return int(ctx_prompt * 1.15) + 128 + gen_tokens


def retry_echoed_tier(echoed: Dict[str, Any], endpoint: str, model_name: str, target: int, gen_tokens: int,
                      runs: int, log: Optional[LogFn] = None, **kw: Any) -> Dict[str, Any]:
    """Re-run a tier whose output was copied from the prompt.

    Some models start their reasoning by retyping the whole prompt. First choice, as in normal use: keep thinking on,
    let the model finish copying and time what it writes next. Long prompts, very slow machines and models that never
    stop copying get thinking turned off instead. Returns the echoed (still invalid) result when nothing helped."""
    emit = log or _stderr_log
    lbl = kw.get("tier_label") or format_ctx_label(target)
    # 留在上下文上限以内；抄题阶段的速度就是上一次测到的速度，按它估每轮要多久
    ctx_limit = kw.pop("ctx_limit", None)
    budget = echo_skip_tokens(target, gen_tokens)
    fits = not ctx_limit or target + budget + 64 <= ctx_limit
    run_s = budget / max(0.1, float(echoed.get("tg_tps") or 0))
    attempts = []
    if target < ECHO_SKIP_MAX_CTX and fits and run_s <= ECHO_SKIP_MAX_RUN_S:
        attempts.append(("skip_copy", T(
            f"▸ 有些模型一开始思考就先把题目抄一遍。正在自动重测 [{lbl}]：思考照常开着，等它抄完再计速...",
            f"▸ Some models begin their thinking by retyping the prompt. Re-running [{lbl}] with thinking still on, "
            f"timing only what comes after the copy...")))
    attempts.append(("no_think", T(
        f"▸ 正在关闭思考，自动重测 [{lbl}]（{'抄完题目后没有足够的内容可计速' if attempts else '题目太长或速度较慢，等它抄完要很久'}）...",
        f"▸ Re-running [{lbl}] with thinking off "
        f"({'too little was written after the copy' if attempts else 'waiting for the copy to finish would take too long'})...")))
    for mode, text in attempts:
        emit(text, "1;36")
        try:
            again, _ = benchmark_context(endpoint, model_name, target, gen_tokens, runs, log=log, **{mode: True}, **kw)
        except Exception as e:
            emit(T(f"! [{lbl}] 重测未完成（{e}），这一档没有成绩。",
                   f"! [{lbl}] The re-run did not finish ({e}); this tier has no result."), "33")
            return echoed
        if again.get("timing_invalid"):
            continue
        how = T("跳过抄题后", "after skipping the copy") if mode == "skip_copy" else T("关闭思考后", "with thinking off")
        emit(T(f"   ✓ [{lbl}] 已采用{how}的成绩：{again['tg_tps']} tok/s（照抄时的 {echoed['tg_tps']} tok/s 已作废）。",
               f"   ✓ [{lbl}] Using the result {how}: {again['tg_tps']} tok/s "
               f"(the {echoed['tg_tps']} tok/s from copying was discarded)."), "32")
        return again
    emit(T(f"! [{lbl}] 重测后仍然无效，这一档没有成绩。可在引擎设置里关闭思考，或换一个对话模板再测。",
           f"! [{lbl}] Still invalid after the re-run; this tier has no result. Turn thinking off in the engine's "
           f"settings or try another chat template."), "33")
    return echoed


def run_code_tier(
    endpoint: str,
    model_name: str,
    prose_results: List[Dict[str, Any]],
    api_key: Optional[str] = None,
    log: Optional[LogFn] = None,
    ttft_overhead_s: float = 0.0,
    drafter: Optional[str] = None,
    pro_runs: Optional[int] = None,
    quick: bool = False,
    progress: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """The code tier, after the first text tier. Never fails the run: problems only skip this tier."""
    emit = log or _stderr_log
    first = prose_results[0] if prose_results else {}
    # 慢机器（1k 档不到 20 tok/s）只跑 1 轮，免得多等几分钟
    runs = pro_runs or (1 if quick or float(first.get("tg_tps") or 0) < 20 else 2)
    if progress is not None:
        start_progress_item(progress, 1, runs)
    try:
        res, _ = benchmark_context(
            endpoint, model_name, 1024, CODE_GEN_TOKENS, runs, api_key=api_key, log=log,
            timeout=timeout_for_ctx(4096), ttft_overhead_s=ttft_overhead_s, drafter=drafter, workload="code", pro=pro_runs is not None,
            progress=progress,
        )
    except KeyboardInterrupt:
        raise
    except Exception as e:
        emit(T(f"! [代码] 测速未完成（{e}），不影响上面的文字档成绩。",
               f"! [code] did not finish ({e}); the text tiers above are unaffected."), "33")
        return None
    if res.get("timing_invalid"):
        emit(T(f"! [代码] 计时无效（{timing_problem_text(res['timing_invalid'])}），这一项不上传。",
               f"! [code] invalid timing ({timing_problem_text(res['timing_invalid'])}); not uploaded."), "33")
        return None
    problem = res.pop("code_invalid", None)
    if problem == "thinking":
        emit(T("! [代码] 推理服务没有关闭思考，生成的仍是思考文字，测到的不是写代码的速度，这一项不上传。"
               "可在引擎设置里关闭思考（reasoning / thinking）后重测。",
               "! [code] The server kept thinking, so this measured reasoning text, not code; not uploaded. "
               "Turn thinking off in the engine's settings and run again."), "33")
        return None
    if problem == "not_code":
        emit(T("! [代码] 模型的回复看起来不是 Python 代码，这一项不上传。",
               "! [code] The reply does not look like Python code; not uploaded."), "33")
        return None
    return res


class TimingInvalidError(RuntimeError):
    """Every tier's timing was untrustworthy; nothing may be saved or uploaded."""


def drop_invalid_tiers(results: List[Dict[str, Any]], labels: List[str], emit: LogFn) -> List[Dict[str, Any]]:
    """Remove tiers whose timing is invalid; raise when nothing trustworthy is left."""
    bad = [(lbl, r["timing_invalid"]) for lbl, r in zip(labels, results) if r.get("timing_invalid")]
    if not bad:
        return results
    reasons = T("；", "; ").join(dict.fromkeys(timing_problem_text(p) for _, p in bad))
    tiers = _sep().join(lbl for lbl, _ in bad)
    good = [r for r in results if not r.get("timing_invalid")]
    only_echo = all(p == "echo" for _, p in bad)
    if not good and only_echo:
        raise TimingInvalidError(T(
            f"所有文字档成绩均无效（{reasons}）。可换一个模型或对话模板，或在引擎设置里关闭思考后重测；本次成绩不会上传。",
            f"Every text tier was invalid ({reasons}). Try another model or chat template, or turn thinking off in the "
            f"engine's settings and run again. Nothing will be uploaded.",
        ))
    if not good:
        raise TimingInvalidError(T(
            f"所有档位计时均无效（{reasons}）。请确认推理服务确实在本机 GPU 上推理、支持逐 token 流式输出，"
            f"且没有返回缓存结果；本次成绩不会上传。",
            f"Timing was invalid for every tier ({reasons}). Make sure the server really runs on this machine's GPU, "
            f"streams tokens one by one and does not return cached results. Nothing will be uploaded.",
        ))
    emit(T(f"! [{tiers}] {'成绩' if only_echo else '计时'}无效（{reasons}），已从成绩中剔除，不会上传。",
           f"! [{tiers}] invalid {'result' if only_echo else 'timing'} ({reasons}); removed from the results and will not be uploaded."), "1;31")
    return good


# 异常重测参数：比任一更长档位慢超过该比例才重测；输入 ≥192k（即 256k 档）不重测，避免多等一两分钟以上
REMEASURE_TOLERANCE = 0.03
REMEASURE_MAX_CTX = 196608


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=T("llm-speedtest：本机大模型标准化测速工具（https://itbanana.com/llm-speed）。", "llm-speedtest: standardized local LLM speed benchmark (https://itbanana.com/en/llm-speed).")
    )
    p.add_argument("--endpoint", help=T("本机 OpenAI 兼容接口地址，例如 http://127.0.0.1:8080/v1 或端口号 8080（不填则自动扫描）", "Local OpenAI-compatible endpoint, e.g. http://127.0.0.1:8080/v1 or just the port 8080 (auto-scan if omitted)"))
    p.add_argument("--api-key", help=T("本机推理服务 API Key（选填，绝不上传）", "API key of the local inference server (optional, never uploaded)"))
    p.add_argument("--model", help=T("指定要测试的模型名（默认取 /v1/models 返回的第一个模型）", "Model name to test (default: the first model from /v1/models)"))
    p.add_argument("--model-id", help=T("标准模型 ID（例如 qwen38-flash-next、qwen38-27b）", "Leaderboard model ID (e.g. qwen38-flash-next, qwen38-27b)"))
    p.add_argument("--quant", help=T("量化版本（例如 'GSQ-RCO IQ3_S'、'Q4_K_M'、'FP8'）", "Quantization (e.g. 'GSQ-RCO IQ3_S', 'Q4_K_M', 'FP8')"))
    engines = " / ".join(_KNOWN_ENGINES)
    p.add_argument("--engine", help=T(f"推理引擎（{engines}）", f"Inference engine ({engines})"))
    p.add_argument("--engine-version", help=T("推理引擎版本号（例如 0.2.15）", "Engine version (e.g. 0.2.15)"))
    p.add_argument("--backend", help=T("计算后端（cuda / rocm / vulkan / metal）", "Compute backend (cuda / rocm / vulkan / metal)"))
    p.add_argument("--kv-cache", help=T("KV Cache 精度（f16 / bf16 / fp8 / int8 / q8_0 / q4_0 / int4）", "KV cache precision (f16 / bf16 / fp8 / int8 / q8_0 / q4_0 / int4)"))
    p.add_argument("--mtp", choices=["true", "false"], help=T("是否开启投机解码，MTP / DFlash2 / Hybrid 等都算（不填则自动识别）", "Whether speculative decoding is on, whichever drafter runs: MTP, DFlash2, Hybrid, etc. (auto-detected if omitted)"))
    p.add_argument("--drafter", help=T("实际使用的草稿器（mtp / dflash2 / hybrid / dspark / eagle / lookup / off；不填则自动识别）", "Drafter in use (mtp / dflash2 / hybrid / dspark / eagle / lookup / off; auto-detected if omitted)"))
    p.add_argument("--ctx-limit", type=int, help=T("服务端配置的最大上下文长度（例如 131072；不填则自动探测）", "Server's max context length (e.g. 131072; auto-detected if omitted)"))
    p.add_argument("--fit", choices=["gpu", "hybrid"], help=T("模型加载方式：gpu（全显存）或 hybrid（显存+内存）", "How the model is loaded: gpu (all in VRAM) or hybrid (VRAM + system RAM)"))

    # Optional local hardware overrides (auto-detected by default)
    p.add_argument("--hw-kind", choices=["gpu", "unified"], help=T("覆盖硬件类型（gpu 或 unified）", "Override hardware kind (gpu or unified)"))
    p.add_argument("--hw-id", help=T("覆盖标准硬件 ID（例如 rtx4090-48）", "Override leaderboard hardware ID (e.g. rtx4090-48)"))
    p.add_argument("--hw-raw", help=T("覆盖硬件型号名称", "Override hardware model name"))
    p.add_argument("--gpu-count", type=int, help=T("覆盖显卡张数", "Override GPU count"))
    p.add_argument("--vram-gb", type=int, help=T("覆盖单卡显存 (GB)", "Override VRAM per GPU (GB)"))
    p.add_argument("--ram-gb", type=int, help=T("覆盖系统/统一内存 (GB)", "Override system / unified memory (GB)"))
    p.add_argument("--ram-type", help=T("内存代数（DDR4 / DDR5 / DDR3 / Unified）", "Memory type (DDR4 / DDR5 / DDR3 / Unified)"))
    p.add_argument("--ram-channels", type=int, help=T("内存通道数（2 / 4 / 8 / 12）", "Memory channels (2 / 4 / 8 / 12)"))
    p.add_argument("--os", dest="target_os", choices=["linux", "windows", "macos"], help=T("覆盖操作系统", "Override operating system"))

    # Benchmark parameters
    p.add_argument("--ctx", default=None, help=T(f"测试上下文档位，逗号分隔，支持 k 缩写（默认 {DEFAULT_CTX_STR}）", f"Context tiers to test, comma-separated, k suffix allowed (default {DEFAULT_CTX_STR})"))
    p.add_argument("--gen-tokens", type=int, default=256, help=T("每轮生成 token 上限（默认 256，各上下文档位统一）", "Max tokens generated per run (default 256, same for every context tier)"))
    p.add_argument("--quick", action="store_true", help=T("快速测速：仅测 1k 和 1 轮代码题", "Quick test: 1k and one code run only"))
    p.add_argument("--pro", action="store_true", help=T("专业模式：1k 和代码 5–10 轮，32k 3 轮，更长的档位 1 轮，显示波动率，不重测取优", "Pro mode: 5–10 runs for 1k and code, 3 for 32k, 1 for longer tiers; shows variation, no best-of retries"))
    p.add_argument("--runs", type=int, default=3, help=T("16k 以下短上下文的测速轮数，取中位数（默认 3，--pro 为 5–10）；32k 及以上自动减少", "Runs for contexts under 16k, median taken (default 3; 5–10 with --pro); fewer at 32k and above"))
    p.add_argument("--no-warmup", action="store_true", help=T("跳过预热请求", "Skip the warm-up request"))
    p.add_argument("--no-code", action="store_true", help=T(
        "跳过代码档（文字档测完后默认加测一道固定编程题，关闭思考，单独成榜）",
        "Skip the code tier (by default a fixed coding task runs after the text tiers, thinking off, ranked separately)"))

    # Optional leaderboard identity & tuning note (voluntary public fields; anonymous if omitted)
    p.add_argument("--name", "--nickname", dest="nickname", help=T("选填：天梯图公开署名（≤20字，不含网址，留空匿名）", "Optional: public display name on the leaderboard (≤20 chars, no URLs; empty = anonymous)"))
    p.add_argument("--note", help=T("选填：一句话调优备注（≤120字，如 'Strata 0.2.15 + fa=on'）", "Optional: one-line tuning note (≤120 chars, e.g. 'Strata 0.2.15 + fa=on')"))
    p.add_argument("--anonymous", action="store_true", help=T("不附带本地随机匿名 client_id（完全匿名，不关联后续升级设备记录）", "Do not send the random anonymous client_id (fully anonymous, not linked to later hardware upgrades)"))
    p.add_argument("--client-id", help=T("选填：手动指定本地匿名 client_id（换新机时可用于沿用旧记录）", "Optional: set the anonymous client_id manually (to keep your history on a new machine)"))

    # Mode / upload / interaction controls
    # WebUI 入口暂时隐藏（减少自由填写导致的脏数据），代码保留，仍可用 --ui 手动启动
    p.add_argument("--ui", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--cli", action="store_true", help=T("直接进入终端命令行交互模式（默认即为此模式）", "Use the interactive terminal mode (the default)"))
    p.add_argument("--ui-port", type=int, default=0, help=argparse.SUPPRESS)
    p.add_argument("--detect-only", action="store_true", help=T("仅输出本机自动识别的硬件 JSON 并退出", "Print the detected hardware JSON and exit"))
    p.add_argument("--dry-run", action="store_true", help=T("仅本地测速并打印明文 JSON，不上传", "Benchmark locally and print the plain JSON without uploading"))
    p.add_argument("--interactive", "-i", action="store_true", help=T("强制开启终端命令行交互模式", "Force interactive terminal prompts"))
    p.add_argument("--non-interactive", action="store_true", help=T("关闭所有交互提示（适合脚本与 AI Agent 调用）", "Disable all prompts (for scripts and AI agents)"))
    p.add_argument("--yes", "-y", action="store_true", help=T("测速完成后跳过确认直接上传（命令行模式）", "Upload without asking for confirmation after the benchmark"))
    p.add_argument(
        "--resubmit",
        nargs="?",
        const="latest",
        metavar=T("JSON文件", "JSON_FILE"),
        help=T("重新上传之前保存的成绩（上传失败时使用；不填文件则取最近一次未上传成功的成绩）", "Re-upload a saved result (after a failed upload; without a file, the latest unsent result)"),
    )
    p.add_argument("--submit-url", default=DEFAULT_SUBMIT_URL, help=T(f"上传接口地址（默认 {DEFAULT_SUBMIT_URL}）", f"Upload URL (default {DEFAULT_SUBMIT_URL})"))
    p.add_argument(
        "--lang",
        type=lambda v: normalize_lang(v) or v,
        choices=["zh", "en"],
        help=T("界面语言：zh（简体中文）或 en（English）；会记住本次选择", "UI language: zh (Simplified Chinese) or en (English); the choice is remembered"),
    )
    p.add_argument("--stats-url", default=DEFAULT_STATS_URL, help=T(f"社区统计接口地址（默认 {DEFAULT_STATS_URL}）", f"Community stats URL (default {DEFAULT_STATS_URL})"))
    args = p.parse_args(argv)
    if args.quick:
        if args.pro or args.ctx is not None:
            p.error(T("--quick 不能与 --pro 或 --ctx 同用", "--quick cannot be combined with --pro or --ctx"))
        args.ctx = "1k"
    return args


def resolve_hardware(args: argparse.Namespace) -> Dict[str, Any]:
    """Build local hardware spec from auto-detection with optional explicit overrides."""
    hw = detect_hardware()
    hw["detected_by"] = "manual" if (args.hw_id or args.hw_raw) else "local"

    if args.hw_kind:
        hw["kind"] = args.hw_kind
    if args.hw_id:
        hw["hw_id"] = args.hw_id.lower()
        if not args.hw_kind:
            hw["kind"] = "unified" if hw["hw_id"] in UNIFIED_IDS else "gpu"
        if not args.hw_raw and not hw.get("hw_raw"):
            hw["hw_raw"] = HW_ID_LABELS.get(hw["hw_id"], hw["hw_id"])
    if hw.get("kind") == "gpu" and hw.get("ram_type") == "Unified" and not args.ram_type:
        hw["ram_type"] = None
    if args.hw_raw:
        hw["hw_raw"] = args.hw_raw
    if args.gpu_count:
        hw["gpu_count"] = args.gpu_count
    if args.vram_gb:
        hw["vram_gb"] = args.vram_gb
        if not args.hw_kind and not hw.get("kind"):
            hw["kind"] = "gpu"
    if args.ram_gb:
        hw["ram_gb"] = args.ram_gb
    if args.ram_type:
        hw["ram_type"] = args.ram_type
    if args.ram_channels:
        hw["ram_channels"] = args.ram_channels
    if args.target_os:
        hw["os"] = args.target_os
    return hw


HARDWARE_PICKER_URL = "https://itbanana.com/llm-hardware"


def site_url(url: str) -> str:
    """英文界面时把网站链接换成英文版页面（itbanana.com/en/...）。

    服务端返回的 ladder_url 也走这里，所以只改本地显示，不用改服务端。
    """
    if LANG == "en":
        return re.sub(r"^https://itbanana\.com/(llm-speed|llm-hardware)\b", r"https://itbanana.com/en/\1", url)
    return url


def print_estimate_hint(interactive: bool) -> None:
    """测不了实测速度时（没有服务 / 没有加载模型），引导用户去配置选择器看预估速度。

    只打印链接，不发任何网络请求。交互模式且非 SSH 会话时，可按回车用浏览器打开。
    """
    lines = [
        "",
        T("没有检测到运行中的模型，暂时测不了实测速度。", "No running model found, so there is nothing to benchmark yet."),
        T("想先看看这台电脑大概能跑多快，可以打开：", "To see roughly how fast this computer could run, open:"),
        f"  {_c(site_url(HARDWARE_PICKER_URL), '1;36')}",
        T("选好你的显卡和内存，就能看到预估速度和同款硬件的实测成绩。",
          "Pick your GPU and memory to see estimated speeds and real results from the same hardware."),
        T("装好模型后再运行这条命令，就能实测上榜。", "Once a model is running, run this command again to benchmark and join the leaderboard."),
    ]
    for line in lines:
        print(line, file=sys.stderr)
    if not interactive or os.environ.get("SSH_CONNECTION"):
        return
    try:
        ans = input(T("按回车在浏览器打开（输入 n 跳过）：", "Press Enter to open it in the browser (n to skip): ")).strip().lower()
    except (EOFError, KeyboardInterrupt):
        print("", file=sys.stderr)
        return
    if ans in ("", "y", "yes"):
        try:
            import webbrowser
            webbrowser.open(site_url(HARDWARE_PICKER_URL))
        except Exception:
            pass


def flush_pending_input() -> int:
    """丢弃测速期间误按、积压在终端输入缓冲里的按键（常见：等太久按了几下回车）。

    否则这些回车会被测完后的「署名 / 备注」提问直接读走，看起来像没问就跳过了。返回丢弃的按键数（POSIX 上无法计数，返回 0）。
    """
    try:
        if not sys.stdin.isatty():
            return 0
    except Exception:
        return 0
    dropped = 0
    try:
        if platform.system().lower().startswith("win"):
            import msvcrt  # type: ignore

            while msvcrt.kbhit():
                msvcrt.getwch()
                dropped += 1
        else:
            import termios

            termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
    except Exception:
        pass
    return dropped


def _ask(prompt_text: str, default: str = "") -> str:
    suffix = T(f"（默认 {default}）", f" (default {default})") if default else ""
    try:
        ans = input(f"{prompt_text}{suffix}{T('：', ': ')}").strip()
    except (EOFError, KeyboardInterrupt):
        return default
    return ans if ans else default


SCAN_INTERVAL_S = 5.0   # 等待模型启动时，每隔几秒重新扫描一次


def _line_within(seconds: float) -> Optional[str]:
    """One typed line, or None if nothing was entered in time. The caller has already printed the prompt."""
    if platform.system().lower().startswith("win"):
        import msvcrt  # type: ignore

        deadline = time.monotonic() + seconds
        while not msvcrt.kbhit():
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.1)
    else:
        import select

        if not select.select([sys.stdin], [], [], seconds)[0]:
            return None
    try:
        return input().strip()
    except EOFError:
        return "q"


def wait_for_service(
    args: argparse.Namespace, first_error: str,
) -> Optional[Tuple[str, List[str], Optional[str]]]:
    """No server yet: keep scanning until one is up, while still accepting a typed port. None = the user quit."""
    prompt = T("请输入本机服务端口（如 8080，或完整本机地址；输入 q 退出）",
               "Enter the local server port (e.g. 8080, or a full local address; q to quit)")
    watching = sys.stdin.isatty()   # 输入来自管道时没法边等边读，只问端口
    chooser = choose_service_interactive if not args.model else None
    last_error = first_error

    def show_prompt() -> None:
        if watching:
            print(f"{prompt}{T('：', ': ')}", end="", file=sys.stderr, flush=True)

    print(f"\n! {first_error}", file=sys.stderr)
    if watching:
        print(_c(T("▸ 正在等待模型启动，检测到后会自动继续，不用重新运行。",
                   "▸ Waiting for a model to start. The test continues automatically once one is found."), "36"), file=sys.stderr)
    show_prompt()
    try:
        while True:
            entered = _line_within(SCAN_INTERVAL_S) if watching else (_ask(prompt) or "q")
            if entered and entered.lower() in ("q", "quit", "exit"):
                break
            try:
                if entered:
                    endpoint, models = resolve_endpoint(entered, api_key=args.api_key, explicit_model=args.model)
                else:
                    endpoint, models = discover_endpoint(api_key=args.api_key, chooser=chooser)
                    flush_pending_input()   # 输到一半的端口号不能留给后面的提问
                    print("", file=sys.stderr)
                return endpoint, models, args.api_key
            except AuthRequiredError as e_auth:
                return _prompt_api_key_for_endpoint(e_auth.endpoint, explicit_model=args.model)
            except (ValueError, RuntimeError) as e:
                if entered:
                    print(_c(f"✗ {e}", "1;31"), file=sys.stderr)
                elif str(e) != last_error:   # 如服务已启动、但还没加载模型
                    last_error = str(e)
                    print(f"\n! {e}", file=sys.stderr)
                elif entered is None:
                    continue
                show_prompt()
    except KeyboardInterrupt:
        print("", file=sys.stderr)
    print(T("已退出测速。", "Benchmark cancelled."), file=sys.stderr)
    print_estimate_hint(interactive=True)
    return None


# 识别不到量化时给用户选的常见量化见 ENGINES 表的 quants；终端编号列表和网页下拉共用。不在表里的仍可手动输入
_QUANT_CHOICES = {e["id"]: e["quants"] for e in ENGINES if e.get("quants")}
# 引擎未知，或没有把握它用哪些量化
_COMMON_QUANT_CHOICES = ("Q4_K_M", "UD-Q4_K_XL", "Q6_K", "Q8_0", "GSQ-RCO IQ3_S", "GSQ-RCO IQ3_XXS", "4bit", "8bit", "FP8",
                         "NVFP4", "AWQ", "BF16")


def quant_choices(engine: Optional[str]) -> List[str]:
    """Common quants to offer for this engine when none was detected."""
    eng = (engine or "").strip().lower()
    return list(_QUANT_CHOICES.get(_RUNTIME_TO_ENGINE.get(eng, eng), _COMMON_QUANT_CHOICES))


def quant_choices_by_engine() -> Dict[str, List[str]]:
    """quant_choices for every engine; "" is the list for an unknown engine (used by the web page)."""
    return {eng: quant_choices(eng) for eng in ("",) + _KNOWN_ENGINES}


def ask_quant(engine: Optional[str]) -> Optional[str]:
    """Let the user pick the quant by number or type its name. Enter skips: there is deliberately no default,
    since a wrong quant on the leaderboard is worse than none."""
    choices = quant_choices(engine)
    print(_c(T("\n! 没认出量化版本。本次用的是哪一种？", "\n! Could not detect the quantization. Which one is it?"), "1;33"), file=sys.stderr)
    width = max(len(c) for c in choices) + 3
    for start in range(0, len(choices), 3):
        row = "".join(f"  {i + 1:>2}) {choices[i]:<{width}}" for i in range(start, min(start + 3, len(choices))))
        print(f" {row.rstrip()}", file=sys.stderr)
    print(T("  不在列表里就直接输入名称；不确定就直接回车跳过。",
            "  Not listed? Type its name. Not sure? Just press Enter to skip."), file=sys.stderr)
    for _ in range(3):
        ans = _ask(T("量化编号或名称（直接回车 = 跳过）", "Quant number or name (Enter = skip)"))
        if not ans:
            return None
        if ans.isdecimal():
            q = choices[int(ans) - 1] if 1 <= int(ans) <= len(choices) else None
        else:
            q = next((c for c in choices if c.lower() == ans.lower()), None) or infer_quant(ans)
        if q:
            print(f"  {_c('✓', '1;32')} {T('量化：', 'Quant: ')}{_c(q, '1')}", file=sys.stderr)
            return q
        print(_c(T(f"  没认出「{ans}」。请输入 1–{len(choices)} 的编号，或完整的量化名（例如 Q4_K_M）。",
                   f"  Did not recognize \"{ans}\". Enter a number 1–{len(choices)} or a full quant name (e.g. Q4_K_M)."), "33"),
              file=sys.stderr)
    print(_c(T("  这项先留空。", "  Leaving it empty."), "33"), file=sys.stderr)
    return None


def ask_engine_name(suggested: str) -> Optional[str]:
    """Confirm the name an unrecognized server gives itself: Enter accepts, "-" leaves it empty, or type another."""
    print(_c(T(f"\n! 没认出推理引擎，服务自称「{suggested}」。", f"\n! Unrecognized engine; the server calls itself \"{suggested}\"."), "1;33"),
          file=sys.stderr)
    for _ in range(3):
        ans = _ask(T("引擎名称（直接回车 = 用这个名字，输入 - = 留空，或输入别的名字）",
                     "Engine name (Enter = use this name, - = leave empty, or type another)"), suggested)
        if ans == "-":
            return None
        name = clean_engine_name(ans)
        if name:
            print(f"  {_c('✓', '1;32')} {T('引擎：', 'Engine: ')}{_c(name, '1')}", file=sys.stderr)
            return name
        print(_c(T("  名称只能用文字、数字、空格和 . + - _，最多 40 个字。",
                   "  Use letters, digits, spaces and . + - _ only, up to 40 characters."), "33"), file=sys.stderr)
    return None


def _ask_int(prompt_text: str, default: Optional[int] = None) -> Optional[int]:
    ans = _ask(prompt_text, str(default) if default is not None else "")
    if not ans:
        return default
    try:
        return int(ans)
    except ValueError:
        return default


def _apply_parsed(args: argparse.Namespace, hw: Optional[Dict[str, Any]], parsed: Dict[str, Any]) -> None:
    if parsed.get("hw_id") and not args.hw_id:
        args.hw_id = parsed["hw_id"]
    if parsed.get("hw_raw") and not args.hw_raw:
        args.hw_raw = parsed["hw_raw"]
    if parsed.get("kind") and not args.hw_kind:
        args.hw_kind = parsed["kind"]
    if parsed.get("gpu_count") and not args.gpu_count:
        args.gpu_count = parsed["gpu_count"]
    if parsed.get("vram_gb") and not args.vram_gb:
        args.vram_gb = parsed["vram_gb"]
    if parsed.get("ram_gb") and not args.ram_gb:
        args.ram_gb = parsed["ram_gb"]
        if hw is not None and not hw.get("ram_gb"):
            hw["ram_gb"] = parsed["ram_gb"]
    if parsed.get("ram_type") and not args.ram_type:
        args.ram_type = parsed["ram_type"]
        if hw is not None and not hw.get("ram_type"):
            hw["ram_type"] = parsed["ram_type"]
    if parsed.get("ram_channels") and not args.ram_channels:
        args.ram_channels = parsed["ram_channels"]
        if hw is not None and not hw.get("ram_channels"):
            hw["ram_channels"] = parsed["ram_channels"]
    if parsed.get("os") and not args.target_os:
        args.target_os = parsed["os"]
        if hw is not None and not hw.get("os"):
            hw["os"] = parsed["os"]
    if parsed.get("engine") and not args.engine:
        args.engine = parsed["engine"]
    if parsed.get("quant"):
        args.quant = parsed["quant"]
    elif parsed.get("quant_prefix") and args.quant:
        base_q = re.sub(r"^(?:GSQ-RCO\s+|UD-)", "", args.quant, flags=re.IGNORECASE)
        if parsed["quant_prefix"] == "GSQ-RCO":
            args.quant = f"GSQ-RCO {base_q}"
        elif parsed["quant_prefix"] == "UD":
            args.quant = f"UD-{base_q}"
    if parsed.get("kv_cache") and not args.kv_cache:
        args.kv_cache = parsed["kv_cache"]
        _detected_from(args)["kv"] = "user"
    if parsed.get("mtp") is not None and args.mtp is None:
        args.mtp = parsed["mtp"]
        _detected_from(args)["mtp"] = "user"
        if parsed["mtp"] == "false":
            args.drafter = "off"
    if parsed.get("engine") and args.engine == parsed["engine"]:
        _detected_from(args)["engine"] = "user"
    if parsed.get("quant") or parsed.get("quant_prefix"):
        _detected_from(args)["quant"] = "user"


def print_welcome_banner() -> None:
    # Crisp pixel-block LLM-SPEEDTEST logo + ITBANANA.COM brand subtitle (fits <= 80 cols)
    logo_llm = [
        "█     █     █▄ ▄█ ",
        "█     █     █ █ █ ",
        "█     █     █   █ ",
        "▀▀▀▀▀ ▀▀▀▀▀ ▀   ▀ ",
    ]
    logo_dash = [
        "    ",
        "▄▄▄ ",
        "    ",
        "    ",
    ]
    logo_speedtest = [
        "▄▀▀▀▀ █▀▀▀▄ █▀▀▀▀ █▀▀▀▀ █▀▀▀▄ ▀▀█▀▀ █▀▀▀▀ ▄▀▀▀▀ ▀▀█▀▀",
        "▀▄▄▄  █▄▄▄▀ █▄▄▄  █▄▄▄  █   █   █   █▄▄▄  ▀▄▄▄    █  ",
        "    █ █     █     █     █   █   █   █         █   █  ",
        "▀▀▀▀  ▀     ▀▀▀▀▀ ▀▀▀▀▀ ▀▀▀▀    ▀   ▀▀▀▀▀ ▀▀▀▀    ▀  ",
    ]
    logo_rows = [
        f" {_c(l, '1;36')}{_c(d, '90')}{_c(s, '1;33')}"
        for l, d, s in zip(logo_llm, logo_dash, logo_speedtest)
    ]
    meta_row = (
        f" {_c('v' + CLIENT_VERSION, '1;36')}  {_c('·', '90')}  "
        f"{_c('by', '90')} {_c('ITBANANA.COM', '1;33')}  {_c('·', '90')}  "
        f"{_c(T('本地大模型速度天梯图官方实测工具', 'Official benchmark for the Local LLM Speed Leaderboard'), '1')}"
    )
    footer_rows = [
        f" {_c('●', '32')} " + T("100% 开源 · 零依赖 · 仅采硬件、速度与随机匿名 client_id（--anonymous）",
                                 "100% open source · zero deps · only hardware, speed and a random anonymous ID (--anonymous)"),
        f" {_c('●', '32')} " + T("绝不收集用户名/主机名/路径/原始 IP/API Key，上传前明文可见",
                                 "Never collects user/host names, paths, IPs or API keys; plain JSON shown before upload"),
        f" {_c('▸', '36')} {T('速度天梯图：', 'Leaderboard: ')}{_c(site_url('https://itbanana.com/llm-speed'), '4;36')}",
    ]

    inner_width = max(77, max(_display_width(r) for r in logo_rows + [meta_row] + footer_rows) + 1)
    divider = " " + _c("─" * (inner_width - 2), "90")
    rows = logo_rows + ["", meta_row, divider] + footer_rows

    print("", file=sys.stderr)
    print(_c(f"╭{'─' * inner_width}╮", "36"), file=sys.stderr)
    print(_c("│", "36") + " " * inner_width + _c("│", "36"), file=sys.stderr)
    for row in rows:
        pad = inner_width - _display_width(row)
        print(_c("│", "36") + row + " " * pad + _c("│", "36"), file=sys.stderr)
    print(_c("│", "36") + " " * inner_width + _c("│", "36"), file=sys.stderr)
    print(_c(f"╰{'─' * inner_width}╯", "36"), file=sys.stderr)


def _read_nav_key(fd: Optional[int] = None) -> str:
    """Read a single navigation keypress from a TTY already in cbreak/raw mode (stdlib only)."""
    if platform.system().lower().startswith("win"):
        import msvcrt  # type: ignore

        ch = msvcrt.getwch()
        if ch in ("\x00", "\xe0"):
            code = msvcrt.getwch()
            if code == "H":
                return "UP"
            if code == "P":
                return "DOWN"
            return ""
        if ch == "\x03":
            return "CTRL_C"
        if ch in ("\r", "\n"):
            return "ENTER"
        if ch == "\x1b":
            return "ESC"
        if ch == "\t":
            return "TAB"
        return ch

    import select

    assert fd is not None
    raw = os.read(fd, 1)
    if not raw:
        return "CTRL_C"
    ch = raw.decode("utf-8", errors="ignore")
    if ch == "\x03":
        return "CTRL_C"
    if ch in ("\r", "\n"):
        return "ENTER"
    if ch == "\t":
        return "TAB"
    if ch == "\x1b":
        if select.select([fd], [], [], 0.05)[0]:
            seq = os.read(fd, 1)
            if seq == b"[" and select.select([fd], [], [], 0.05)[0]:
                code = os.read(fd, 1)
                if code == b"A":
                    return "UP"
                if code == b"B":
                    return "DOWN"
        return "ESC"
    return ch


def prompt_launch_mode() -> str:
    """Let interactive terminal users choose CLI or local WebUI (with arrow-key support on TTY)."""
    options = [
        ("cli", "1", T("终端直接测速", "Benchmark in the terminal"), T("推荐", "recommended"),
         T("适合本机或 SSH 终端，1–2 次按键即刻开测", "Works locally or over SSH; starts in 1–2 keypresses")),
        ("ui", "2", T("本地 WebUI 页面", "Local web UI"), "",
         T("自动打开浏览器可视化面板，点选配置更直观", "Opens a browser panel where you pick settings visually")),
    ]

    def _render_menu(selected: int) -> List[str]:
        out: List[str] = []
        for idx, (_key, num, label, badge, desc) in enumerate(options):
            badge_str = f"  {_c('(' + badge + ')', '32')}" if badge else ""
            if idx == selected:
                out.append(f"  {_c('❯', '1;36')} {_c('[' + num + '] ' + label, '1;36')}{badge_str}")
                out.append(f"        {desc}")
            else:
                out.append(f"    {_c('[' + num + '] ' + label, '90')}{_c('  (' + badge + ')', '90') if badge else ''}")
                out.append(f"        {_c(desc, '90')}")
        return out

    # Interactive arrow-key selector when attached to a real terminal
    is_win = platform.system().lower().startswith("win")
    can_redraw = sys.stdin.isatty() and sys.stderr.isatty() and (is_win or os.environ.get("TERM", "xterm") != "dumb")
    if can_redraw:
        selected = 0
        print(
            f"\n  {_c(T('请选择启动方式', 'Choose how to start'), '1')}  {_c(T('（↑/↓ 切换 · Enter 确认 · 或直接按 1/2）', '(↑/↓ to move · Enter to confirm · or press 1/2)'), '90')}\n",
            file=sys.stderr,
        )
        lines = _render_menu(selected)
        rendered_height = len(lines)
        fd: Optional[int] = None
        old_settings = None
        try:
            if not is_win:
                import termios
                import tty

                fd = sys.stdin.fileno()
                old_settings = termios.tcgetattr(fd)
                tty.setcbreak(fd)
                # Disable ISIG so Ctrl+C arrives as \x03 cleanly
                raw_attrs = termios.tcgetattr(fd)
                raw_attrs[3] &= ~(termios.ISIG | termios.ECHO)
                termios.tcsetattr(fd, termios.TCSANOW, raw_attrs)

            sys.stderr.write("\033[?25l")
            sys.stderr.write("\n".join(lines) + "\n")
            sys.stderr.flush()

            while True:
                key = _read_nav_key(fd)
                if key in ("UP", "k", "K"):
                    selected = (selected - 1) % len(options)
                elif key in ("DOWN", "j", "J", "TAB"):
                    selected = (selected + 1) % len(options)
                elif key == "1":
                    selected = 0
                    break
                elif key == "2":
                    selected = 1
                    break
                elif key == "ENTER":
                    break
                elif key in ("CTRL_C", "ESC", "q", "Q"):
                    sys.stderr.write(f"\033[{rendered_height}A\033[J")
                    print(f"  {_c(T('已取消启动。', 'Cancelled.'), '90')}", file=sys.stderr)
                    return "quit"
                else:
                    continue

                sys.stderr.write(f"\033[{rendered_height}A\033[J")
                lines = _render_menu(selected)
                sys.stderr.write("\n".join(lines) + "\n")
                sys.stderr.flush()

            sys.stderr.write(f"\033[{rendered_height}A\033[J")
            lines = _render_menu(selected)
            sys.stderr.write("\n".join(lines) + "\n")
            chosen_key, _num, chosen_label, _b, _d = options[selected]
            print(f"\n  {_c('✓', '1;32')} {T('已选择：', 'Selected: ')}{_c(chosen_label, '1')}", file=sys.stderr)
            return chosen_key
        except Exception:
            # Fall back to standard text prompt if raw TTY fails
            pass
        finally:
            if not is_win and fd is not None and old_settings is not None:
                import termios

                termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
            sys.stderr.write("\033[?25h")
            sys.stderr.flush()

    # Fallback for non-TTY / piped input / unit tests
    print(f"\n  {_c(T('请选择启动方式：', 'Choose how to start:'), '1')}", file=sys.stderr)
    for line in _render_menu(0):
        print(line, file=sys.stderr)
    choice = _ask(T("\n  请输入 1 或 2，直接回车默认 1", "\n  Enter 1 or 2 (Enter = 1)"), "1").lower()
    if choice in ("2", "ui", "web", "webui", "w"):
        return "ui"
    if choice in ("q", "quit", "exit"):
        return "quit"
    return "cli"


def _prompt_api_key_for_endpoint(
    auth_ep: str, explicit_model: Optional[str] = None
) -> Optional[Tuple[str, List[str], str]]:
    """Interactively ask for API key when a local server returns HTTP 401/403."""
    print(T(f"\n! 已找到本机服务 {_c(auth_ep, '36')}，但你的推理服务开启了 API Key 验证。",
            f"\n! Found a local server at {_c(auth_ep, '36')}, but it requires an API key."), file=sys.stderr)
    if (LAST_DISCOVERY.get("identity") or {}).get(auth_ep, (None, None))[0] == "unsloth" \
            or _health_identity(auth_ep)[0] == "unsloth":
        print(T("  这是 Unsloth：Key 以 sk-unsloth- 开头，在 Unsloth 的 Settings → API 里创建；"
                "用 unsloth run 启动时终端也会打印一个。",
                "  This is Unsloth: the key starts with sk-unsloth- and is created under Settings → API in Unsloth; "
                "`unsloth run` also prints one in its terminal."), file=sys.stderr)
    while True:
        entered = _ask(T("请输入本机服务的 API Key（仅本地验证，绝不上传；输入 q 退出）",
                         "Enter the local server's API key (checked locally only, never uploaded; q to quit)"))
        if not entered or entered.lower() in ("q", "quit", "exit"):
            print(T("已退出测速。", "Benchmark cancelled."), file=sys.stderr)
            return None
        # Be forgiving if user pasted "--api-key sk-xxx"
        key = re.sub(r"^(?:--api-key|api-key=)\s*", "", entered, flags=re.IGNORECASE).strip()
        try:
            ep, models = resolve_endpoint(auth_ep, api_key=key, explicit_model=explicit_model)
            return ep, models, key
        except AuthRequiredError:
            print(_c(T("✗ API Key 不正确，请重新输入（输入 q 退出）。", "✗ Wrong API key, please try again (q to quit)."), "1;31"), file=sys.stderr)
        except RuntimeError as e:
            print(_c(T(f"✗ 连接失败：{e}", f"✗ Connection failed: {e}"), "1;31"), file=sys.stderr)
            return None


def typed_model_id(text: str) -> Optional[str]:
    """Leaderboard id for what the user typed; None when it is not a model name ("n", "99", "iq3_s")."""
    s = (text or "").strip()
    if s.isdigit():
        idx = int(s)
        return KNOWN_LEADERBOARD_MODELS[idx - 1][0] if 1 <= idx <= len(KNOWN_LEADERBOARD_MODELS) else None
    mid = map_model_id(s)
    if mid:
        return mid
    # 照抄服务报的名字时常带量化后缀，去掉再归一，免得同一个模型按量化拆成好几个
    norm = normalize_typed_model_id(strip_quant_tokens(s))
    # 榜单之外的新模型名至少要同时有字母和版本号 / 大小数字；只有量化档位的名字不算模型名
    if not norm or len(norm) < 4 or not re.search(r"[a-z]", norm) or not re.search(r"\d", norm):
        return None
    return norm


def ask_leaderboard_model() -> Optional[str]:
    """Ask which model was tested. Enter twice skips; a typo is asked again instead of silently dropped."""
    prompt = T("模型编号或名称（直接回车 = 不归入榜单）", "Model number or name (Enter = no leaderboard model)")
    confirmed_skip = False
    for _ in range(3):
        pick_raw = _ask(prompt).strip()
        if not pick_raw:
            if confirmed_skip:
                return None
            confirmed_skip = True
            # 一路回车很容易错过这一步，不归榜之前再确认一次
            print(_c(T("  还没选模型。选一下就能进天梯图和大家比一比；不选也没关系，成绩照样保存。",
                       "  No model picked yet. Pick one to compare with others on the leaderboard; if you skip, the result is still saved."), "33"), file=sys.stderr)
            prompt = T("输入模型编号或名称（再按一次回车 = 先不选）", "Enter a model number or name (Enter again = skip)")
            continue
        mid = typed_model_id(pick_raw)
        if mid:
            return mid
        print(_c(T(f"  没认出「{pick_raw}」。请输入 1–{len(KNOWN_LEADERBOARD_MODELS)} 的编号，或完整的模型名（例如 Qwen4 27B）。",
                   f"  Did not recognize \"{pick_raw}\". Enter a number 1–{len(KNOWN_LEADERBOARD_MODELS)} or a full model name (e.g. Qwen4 27B)."), "33"),
              file=sys.stderr)
        prompt = T("模型编号或名称（直接回车 = 先不选）", "Model number or name (Enter = skip)")
        confirmed_skip = True
    return None


OPEN_WEB_UI = "ui"  # choose_test_mode / run_interactive_wizard 返回它表示改用网页版


def in_ssh_session() -> bool:
    return bool(os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"))


def ssh_forward_command(port: int) -> str:
    """Command for the user's own computer that makes this machine's web page reachable there.

    Both ports must match: the page rejects requests whose Host port differs from its own."""
    conn = os.environ.get("SSH_CONNECTION", "").split()  # 客户端 IP、客户端端口、本机 IP、本机端口
    host, ssh_port = (conn[2], conn[3]) if len(conn) == 4 else (T("这台机器的地址", "THIS_MACHINE"), "22")
    try:
        user = getpass.getuser()
    except Exception:  # 容器里可能查不到用户名
        user = T("用户名", "USER")
    ready = T("SSH 已连接，请保持窗口打开并访问", "SSH connected. Keep this window open and visit")
    return (f'ssh -N -o ConnectTimeout=10 -o ExitOnForwardFailure=yes -o PermitLocalCommand=yes '
            f'-o "LocalCommand=echo {ready} http://127.0.0.1:{port}" '
            f"-L 127.0.0.1:{port}:127.0.0.1:{port} {'' if ssh_port == '22' else f'-p {ssh_port} '}{user}@{host}")


def can_open_web_ui() -> bool:
    """False on Linux with neither a desktop nor SSH, or when the optional ui.py is missing."""
    if sys.platform.startswith("linux") and not (
            in_ssh_session() or os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    return importlib.util.find_spec("ui") is not None


def choose_test_mode(args: argparse.Namespace) -> str:
    """Pick the preset by number (Enter = standard). Sets args.pro and returns the context tiers, or OPEN_WEB_UI."""
    web = can_open_web_ui()
    print(T("\n◆ 选择测试方式：", "\n◆ Choose a test:"), file=sys.stderr)
    for line in (
        T("   1) 标准测速（推荐）  1k、代码、32k、128k", "   1) Standard (recommended)  1k, code, 32k, 128k"),
        T("   2) 快速测速          仅测 1k 和 1 轮代码题", "   2) Quick                   1k and one code run only"),
        T("   3) 完整测速          再加 64k 和 256k，时间约为标准的 3 倍", "   3) Full                    adds 64k and 256k, about 3x the time"),
        T("   4) 专业测速          档位同标准，多测几轮并显示波动率，时间约为标准的 1.5–2 倍",
          "   4) Pro                     same tiers as standard, more runs, shows variation, about 1.5–2x the time"),
    ):
        print(line, file=sys.stderr)
    if web:
        print(T("   5) 打开网页版        在浏览器里点选设置、看进度和成绩",
                "   5) Web page                pick settings and see progress and results in the browser")
              + (T("（SSH 需多运行一条命令，选后会给出）", " (over SSH: one extra command, shown next)") if in_ssh_session() else ""),
              file=sys.stderr)
    pick = _ask_int(T("请输入编号", "Enter a number"), 1)
    if web and pick == 5:
        return OPEN_WEB_UI
    args.quick = pick == 2
    args.pro = pick == 4
    return {2: "1k", 3: FULL_CTX_STR}.get(pick, DEFAULT_CTX_STR)


def confirm_slow_tier(label: str, results: List[Dict[str, Any]]) -> bool:
    """Ask before a long tier that would keep the user waiting; Enter = stop here and show the results."""
    speeds = " · ".join(f"{result_label(r)} {r['tg_tps']} tok/s" for r in results if not r.get("timing_invalid"))
    print(T(f"\n◆ 已测完：{speeds}", f"\n◆ Done so far: {speeds}"), file=sys.stderr)
    flush_pending_input()
    ans = _ask(T(f"[{label}] 这一档读题比较久，继续测吗？[y=继续 / 回车=不测了，看成绩]",
                 f"[{label}] This tier takes a while. Continue? [y=continue / Enter=stop and see results]"))
    return ans.lower() in ("y", "yes", "是", "继续")


def run_interactive_wizard(
    args: argparse.Namespace,
    hw: Dict[str, Any],
    models: List[str],
    endpoint: str,
    detected_ctx_limit: Optional[int] = None,
) -> Tuple[str, str]:
    """Friendly Chinese CLI wizard: 1-2 keypresses to start benchmarking."""
    if args.model:
        model_name = args.model
    elif len(models) > 1:
        print(T("\n◆ 检测到本机已加载多个模型，请选择要测速的模型：", "\n◆ Several models are loaded. Which one should be tested?"), file=sys.stderr)
        for idx, m in enumerate(models, 1):
            print(f"   {idx}) {m}", file=sys.stderr)
        pick = _ask_int(T("请输入模型编号", "Enter the model number"), 1) or 1
        model_name = models[min(max(1, pick), len(models)) - 1]
    else:
        model_name = models[0]

    apply_self_report(args, endpoint, model_name)
    if not args.model_id:
        args.model_id = detect_server_model_id(endpoint, model_name, api_key=args.api_key)
        notice = basalt_name_notice(endpoint, model_name, api_key=args.api_key)
        if notice:
            print(_c("\n" + notice, "1;33"), file=sys.stderr)
        elif basalt_name_unverified(endpoint, model_name, args.engine, api_key=args.api_key):
            print(_c(T(f"\n! Basalt 转换的模型包默认都叫 Qwen3.8-Flash-Next（Qwen4 也一样），这次读不到模型包来核对。",
                       "\n! Basalt names converted packs Qwen3.8-Flash-Next by default (Qwen4 too), and the pack "
                       "could not be read to check."), "1;33"), file=sys.stderr)
            if _ask(T("  实际测的是 Qwen4-35B-A3B 吗？[y=是 / 回车=不是，就是 Flash-Next]",
                      "  Is it actually Qwen4-35B-A3B? [y=yes / Enter=no, it is Flash-Next]")).lower() in ("y", "yes", "是"):
                args.model_id = "qwen4-35b-a3b"
    if not args.model_id:
        print(
            _c(T(f"\n! {unknown_model_reason(model_name)}。麻烦选一下，成绩就能进天梯图了。",
                 f"\n! {unknown_model_reason(model_name)}. Please pick the model so the result can go on the leaderboard."), "1;33"),
            file=sys.stderr,
        )
        # 回车不默认归到某个榜单模型：新模型（如刚发布的 Qwen4）的成绩被记到别的模型下比不上榜更糟
        print(T("  如果实际测的是下面某个模型，输入编号；也可以输入模型名；直接回车 = 不归入任何榜单，只上传原始模型名：",
                "  If you are testing one of these models, enter its number or type a model name; "
                "Enter = no leaderboard model, only the raw model name is uploaded:"),
              file=sys.stderr)
        notes = derived_choice_notes()
        for idx, (mid, label) in enumerate(KNOWN_LEADERBOARD_MODELS, 1):
            print(f"   {idx:>2}) {label}{notes.get(mid, '')}", file=sys.stderr)
        args.model_id = ask_leaderboard_model()
    derived_notice = derived_model_notice(model_name, args.model_id)
    if derived_notice:
        print(f"\nℹ {derived_notice}", file=sys.stderr)
    guessed_q = args.quant
    ctx_str = args.ctx or DEFAULT_CTX_STR
    if not args.ctx and not getattr(args, "pro", False):
        ctx_str = choose_test_mode(args)
        if ctx_str == OPEN_WEB_UI:
            return model_name, ctx_str

    vram_part = f" {hw['vram_gb']}GB" if hw.get("vram_gb") and str(hw["vram_gb"]) not in str(hw.get("hw_raw", "")) else ""
    ram_part = T(f" + 内存 {hw['ram_gb']}GB", f" + {hw['ram_gb']}GB RAM") if hw.get("ram_gb") else ""
    ddr_part = f" {hw['ram_type']}" if hw.get("ram_type") else ""
    ver = getattr(args, "engine_version", None)
    eng_part = f" | {T('引擎', 'Engine')}: {args.engine}{' ' + str(ver) if ver else ''}" if args.engine else ""
    q_part = f" | {T('量化', 'Quant')}: {guessed_q}" if guessed_q else ""
    kv_part = f" | KV: {normalize_kv_cache(args.kv_cache)}" if args.kv_cache else ""
    sensitive = (args.engine or "").lower() in MTP_SENSITIVE_ENGINES
    # MTP 对成绩影响大的引擎：服务端没报草稿器时，先发一个很短的请求看它会不会回传草稿统计，仍不确定才问用户
    if args.mtp is None and sensitive:
        print(T("▸ 正在确认投机解码是否开启（发送一个很短的请求）...", "▸ Checking whether speculative decoding is on (one very short request)..."), file=sys.stderr)
        if quick_draft_check(endpoint, model_name, api_key=args.api_key):
            args.mtp = "true"
            _detected_from(args)["mtp"] = "timings"
    mtp_part = f" | {T('投机解码', 'Speculative decoding')}: {describe_mtp(args)}" if args.mtp is not None or getattr(args, "drafter", None) else ""
    lim_part = T(f"（服务上限 ≈{format_ctx_label(detected_ctx_limit)}，超限档位自动跳过）",
                 f" (server limit ≈{format_ctx_label(detected_ctx_limit)}; larger tiers are skipped)") if detected_ctx_limit else ""
    hw_label = f"{format_gpu_mix(hw['gpu_mix'])}{T('（混搭）', ' (mixed)')}" if hw.get("gpu_mix") else f"{hw['hw_raw'] + vram_part} ×{hw['gpu_count']}"
    print(
        f"\n◆ {T('即将测速：', 'About to test: ')}{_c(hw_label, '1')}{ram_part}{ddr_part}"
        f" | {T('模型', 'Model')}: {_c(model_name, '1')}{q_part}{eng_part}{kv_part}{mtp_part}",
        file=sys.stderr,
    )
    auto = [k for k, v in _detected_from(args).items() if str(v).startswith(("server:", "timings"))]
    if auto:
        labels = {"engine": T("引擎", "engine"), "engine_version": T("版本", "version"), "kv": "KV",
                  "quant": T("量化", "quant"), "drafter": T("投机解码", "speculative decoding"),
                  "mtp": T("投机解码", "speculative decoding")}
        shown = []
        for k in auto:
            if labels.get(k) and labels[k] not in shown:
                shown.append(labels[k])
        print(T(f"  （{'、'.join(shown)} 由推理服务自报，自动识别）", f"  ({', '.join(shown)} reported by the server itself)"), file=sys.stderr)
    print(f"▸ {T('测速上下文档位：', 'Context tiers: ')}{ctx_str}{lim_part}", file=sys.stderr)
    if not getattr(args, "yes", False):
        print(T("  测速中按 Ctrl+C 可提前结束，已测完的成绩会保留。",
                "  Press Ctrl+C during the test to stop early; finished results are kept."), file=sys.stderr)

    if not args.engine and not getattr(args, "yes", False):
        suggested = suggest_engine_name(endpoint, model_name, api_key=args.api_key)
        name = ask_engine_name(suggested) if suggested else None
        if name:
            args.engine = name
            _detected_from(args)["engine"] = "user"

    if not args.quant:
        q = ask_quant(args.engine)
        if q:
            args.quant = q
            _detected_from(args)["quant"] = "user"

    missing = []
    if not args.engine:
        missing.append(T("引擎如 Strata/llama.cpp", "engine like Strata/llama.cpp"))
    if not args.kv_cache:
        missing.append(T("KV 如 kv f16 / kv q8_0 / kv int8", "KV like kv f16 / kv q8_0 / kv int8"))
    if hw.get("kind") == "gpu" and not hw.get("ram_type"):
        missing.append(T("内存如 DDR4/DDR5 双通道", "memory like DDR5 dual channel"))
    if args.mtp is None and sensitive:
        ans = _ask(T(f"{args.engine} 没有报告投机解码状态，开关对生成速度影响很大。本次是否开启了投机解码（MTP / DFlash2 等）？[y=开启 / n=关闭 / 回车=不确定]",
                     f"{args.engine} did not report whether speculative decoding is on, which strongly affects generation speed. Is it on (MTP, DFlash2, etc.)? [y=on / n=off / Enter=not sure]")).lower()
        if ans in ("y", "yes", "1", "开", "开启", "是"):
            args.mtp = "true"
            _detected_from(args)["mtp"] = "user"
        elif ans in ("n", "no", "0", "关", "关闭", "否"):
            args.mtp = "false"
            args.drafter = "off"
            _detected_from(args)["mtp"] = "user"
    if args.mtp is None:
        missing.append(T("开投机解码/不开投机解码", "mtp on/off"))
    if missing:
        extra = _ask(T(f"可选一句话补充（如 {'、'.join(missing)}；直接回车立即开始测速）",
                       f"Optional one-line details ({'; '.join(missing)}; Enter to start now)"))
        if extra:
            _apply_parsed(args, hw, parse_human_note(extra))

    return model_name, ctx_str


def print_summary(payload: Dict[str, Any]) -> None:
    hw = payload["hardware"]
    sw = payload["software"]
    mdl = payload["model"]
    ram_str = f"{hw.get('ram_gb') or '?'}GB" + (f" {hw['ram_type']}" if hw.get("ram_type") else "")
    vram_str = T(f" ({hw['vram_gb']}GB 显存)", f" ({hw['vram_gb']}GB VRAM)") if hw.get("vram_gb") else ""
    cpu_str = (
        f" · CPU {hw['cpu_raw']}"
        if hw.get("cpu_raw") and hw.get("kind") != "unified" and hw["cpu_raw"] != hw.get("hw_raw")
        else ""
    )
    kv_str = f" | KV Cache{T('：', ': ')}{sw['kv_cache']}" if sw.get("kv_cache") else ""
    ver_str = f" {sw['engine_version']}" if sw.get("engine_version") else ""
    mtp_desc = describe_mtp(argparse.Namespace(mtp=("true" if sw.get("mtp") else "false") if sw.get("mtp") is not None else None,
                                               drafter=sw.get("drafter"), engine=sw.get("engine")))
    mtp_str = f" | {T('投机解码：', 'Speculative decoding: ')}{mtp_desc}" if mtp_desc != T("未知", "unknown") else ""
    unset = T("未填", "not set")
    lines = [
        T(f"  ◆ 本机硬件：{hw['hw_raw']}{vram_str} ×{hw['gpu_count']}{cpu_str} · 内存 {ram_str} · {hw.get('os') or ''}",
          f"  ◆ Hardware: {hw['hw_raw']}{vram_str} ×{hw['gpu_count']}{cpu_str} · RAM {ram_str} · {hw.get('os') or ''}"),
        T(f"  ◆ 测试模型：{mdl['model_raw']} | 量化：{mdl.get('quant') or unset} | 引擎：{sw.get('engine') or unset}{ver_str}{kv_str}{mtp_str}",
          f"  ◆ Model: {mdl['model_raw']} | Quant: {mdl.get('quant') or unset} | Engine: {sw.get('engine') or unset}{ver_str}{kv_str}{mtp_str}"),
    ]
    if payload.get("nickname") or payload.get("note"):
        meta_parts = []
        if payload.get("nickname"):
            meta_parts.append(f"{T('署名：', 'Name: ')}{payload['nickname']}")
        if payload.get("note"):
            meta_parts.append(f"{T('备注：', 'Note: ')}{payload['note']}")
        lines.append(f"  ◆ {' | '.join(meta_parts)}")
    for r in payload["results"]:
        src_lbl = source_label(r["source"])
        lbl = result_label(r)
        tg_txt = _c(str(r['tg_tps']) + ' tok/s', '1;33')
        lines.append(T(
            f"  ▸ [{lbl:>4}] ctx≈{r['ctx_prompt']} → 生成 {tg_txt} | "
            f"读题 {r.get('pp_tps') or '-'} tok/s | 首字 {r.get('ttft_ms') or '-'} ms（{r['runs']}轮，{src_lbl}）{echo_tag(r)}",
            f"  ▸ [{lbl:>4}] ctx≈{r['ctx_prompt']} → generation {tg_txt} | "
            f"prompt {r.get('pp_tps') or '-'} tok/s | TTFT {r.get('ttft_ms') or '-'} ms ({_runs_en(r['runs'])}, {src_lbl}){echo_tag(r)}",
        ))
        if r.get("mode") == "pro":
            lines.append("      " + quality_text(r))
    # 说明较长，按终端宽度换行，免得把边框撑到屏幕外
    note_w = min(100, _terminal_columns()) - 2
    for note in echo_notes(payload["results"]):
        lines.extend(_wrap_display(f"  ! {note}", note_w, "    "))
    if any(r.get("mode") == "pro" for r in payload["results"]):
        lines.extend([
            T("  S 原生且稳定 · A 原生 · B 含客户端计时 · C 含估算 token",
              "  S stable native · A native · B client timing · C estimated tokens"),
            T("  S 要求至少 3 轮且无异常，TG 和 PP 波动率 ≤5%，TTFT 波动率 ≤10% 或标准差 ≤10ms。",
              "  S requires ≥3 clean runs, TG/PP CV ≤5%, TTFT CV ≤10% or SD ≤10ms."),
            T("  波动率 = 样本标准差 / 均值，越低越稳定。— 表示无法计算。",
              "  CV = sample SD / mean. Lower is steadier. — unavailable.")])
    header_label = T(" 测速成绩单 ", " Results ")
    if any(r.get("mode") == "pro" for r in payload["results"]):
        header_label = T(" 专业测速成绩单 ", " Pro results ")
    elif any(r.get("mode") == "quick" for r in payload["results"]):
        header_label = T(" 快速测速成绩单 ", " Quick results ")
    label_w = _display_width(header_label)
    inner_width = max(58, max((_display_width(line) for line in lines), default=0) + 1, label_w + 4)
    dash_total = inner_width - label_w
    dash_left = dash_total // 2
    dash_right = dash_total - dash_left
    print(_c(f"\n╭{'─' * dash_left}{header_label}{'─' * dash_right}╮", "36"), file=sys.stderr)
    for line in lines:
        print(line, file=sys.stderr)
    print(_c(f"╰{'─' * inner_width}╯", "36"), file=sys.stderr)


REVIEW_REASON_TEXT = {
    "outlier_vs_median": ("明显高于同配置其他用户的成绩", "it is far above other users with the same setup"),
    "too_many_client_ids": ("同一网络短时间内出现了多个匿名 ID", "several anonymous IDs came from one network in a short time"),
    "outlier_vs_best": ("明显高于同配置目前的最高成绩", "it is far above the current best for the same setup"),
    "unknown_hw_id": ("你的硬件型号还没有收录进硬件库", "your hardware is not in the hardware database yet"),
    "over_bandwidth_cap": ("超过了该硬件的理论显存带宽上限", "it exceeds the theoretical memory bandwidth limit of this hardware"),
    "sse_timings_mismatch": ("服务端计时与客户端计时差距过大", "server and client timings differ too much"),
    "manual_hardware": ("硬件信息是手动指定的", "the hardware was specified manually"),
}


# 服务端报错与提示的英文文案，按服务端返回的稳定错误码 code 查（itbanana.com 的 Worker 2026-12 起返回 code）。
# 中文界面直接显示服务端的中文原文 error；英文界面查这张表，认不出的码或旧服务端没有 code 时也退回原文。
SERVER_TEXT_EN: Dict[str, str] = {
    "method_not_allowed": "Method not allowed",
    "bad_content_type": "Content-Type must be application/json",
    "body_too_large": "Request body too large (limit {max_kb} KB)",
    "invalid_json": "Invalid JSON",
    "invalid_body": "The request body must be a JSON object",
    "rate_limited": "Too many uploads from your network; please try again in an hour",
    "server_error": "The service is temporarily unavailable; please try again later",
    "not_found": "Not found",
    "model_not_on_ladder": "This model does not have a leaderboard yet",
    "invalid_param": "Invalid parameter: {param}",
    "unsupported_schema_version": "Unsupported schema_version; please update llm-speedtest",
    "missing_field": "Missing field: {field}",
    "invalid_field": "Invalid field: {field}",
    "out_of_range": "Value out of range: {field}",
    "text_too_long": "{field} must be at most {max} characters",
    "text_has_url": "{field} must not contain URLs or domain names",
    "no_valid_tiers": "No valid context tiers in the results",
    "tier_invalid": "results[{index}] must be an object",
    "tier_out_of_range": "results[{index}] has invalid or out-of-range numbers",
    "tier_bad_source": "results[{index}].source must be timings or sse",
    "tier_bad_workload": "results[{index}].workload must be prose or code",
    "tier_code_too_long": "results[{index}]: the code tier prompt must be under 16k",
    "nickname_reserved": "The nickname \"{nickname}\" contains a reserved word (such as official, admin or ITBANANA), so the result is shown anonymously",
    "gpu_mix": "Mixed GPUs detected ({label}): the result is not ranked with single-card setups and appears in the \"Mixed multi-GPU\" section of the leaderboard",
}
_SERVER_FIELD_EN = {"nickname": "Nickname", "note": "Note"}


def server_text(code: Any, params: Any, fallback: Any) -> str:
    """Localized text for a server error / notice; falls back to the server's own (Chinese) text."""
    original = str(fallback or "").strip()
    if LANG != "en" or not isinstance(code, str) or code not in SERVER_TEXT_EN:
        return original or (str(code) if code else "")
    p = {k: v for k, v in (params if isinstance(params, dict) else {}).items()}
    if "field" in p:
        p["field"] = _SERVER_FIELD_EN.get(str(p["field"]), p["field"])
    try:
        return SERVER_TEXT_EN[code].format(**p)
    except (KeyError, IndexError, ValueError):
        return original or SERVER_TEXT_EN[code]


def server_error_text(body: Any) -> str:
    """Error text from a server JSON error body ({code, error, params}) or raw text."""
    if isinstance(body, (bytes, bytearray)):
        body = body.decode("utf-8", errors="ignore")
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except ValueError:
            return body
    if isinstance(body, dict):
        return server_text(body.get("code"), body.get("params"), body.get("error")) or json.dumps(body, ensure_ascii=False)
    return str(body)


def review_notice(resp: Dict[str, Any]) -> List[str]:
    """Explain flagged (shown but unranked until checked) tiers and tiers the server dropped as invalid."""
    lines: List[str] = []
    res = resp.get("results") if isinstance(resp.get("results"), list) else []
    flagged = [r for r in res if isinstance(r, dict) and r.get("status") == "flagged"]
    if flagged:
        reasons: List[str] = []
        for r in flagged:
            key = str(r.get("flag_reason") or "").split(":", 1)[0]
            txt = T(*REVIEW_REASON_TEXT.get(key, ("触发了自动质检规则", "it triggered an automatic quality check")))
            if txt not in reasons:
                reasons.append(txt)
        tiers = _sep().join(str(r.get("ctx_tier") or format_ctx_label(int(r.get("ctx_prompt") or 0))) for r in flagged)
        lines.append(T(
            f"成绩已收到，但 [{tiers}] 档因{'；'.join(reasons)}，先放在天梯图的「存疑成绩」里展示，暂不参与排名；站长核对没问题后会移到主榜，不用重测。",
            f"Result received. The [{tiers}] tier(s) are shown under \"Questioned runs\" on the leaderboard and not ranked for now "
            f"because {'; '.join(reasons)}. Once checked and cleared, they move to the main board, no re-run needed.",
        ))
    notices = resp.get("notices") if isinstance(resp.get("notices"), list) else []
    items = resp.get("notice_items") if isinstance(resp.get("notice_items"), list) else []
    for i, n in enumerate(notices):
        item = items[i] if i < len(items) and isinstance(items[i], dict) else {}
        txt = server_text(item.get("code"), item.get("params"), n if isinstance(n, str) else "")
        if txt.strip():
            lines.append(txt.strip())
    dropped = resp.get("dropped") if isinstance(resp.get("dropped"), list) else []
    if dropped:
        lines.append(T(f"有 {len(dropped)} 档数据未通过服务端格式校验，未被收录：",
                       f"{len(dropped)} tier(s) failed server-side validation and were not recorded: ") + T("；", "; ").join(server_text(d.get("code"), {"index": d.get("index"), **(d.get("params") or {})}, d.get("error"))
                                for d in dropped if isinstance(d, dict)))
    return lines


def get_results_dir() -> str:
    """Local folder for saved benchmark payloads (allows re-uploading after a network failure)."""
    return os.path.join(os.path.dirname(get_client_id_path()), "results")


def save_pending_payload(payload: Dict[str, Any]) -> Optional[str]:
    """Save the payload before uploading so a failed upload can be retried with --resubmit."""
    try:
        d = get_results_dir()
        os.makedirs(d, exist_ok=True)
        # 精确到微秒；系统时钟精度不够（如 Windows）仍撞名时再加递增序号，文件名顺序始终等于保存顺序
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        for n in range(1000):
            stem = os.path.join(d, stamp + (f"-{n:03d}" if n else ""))
            if os.path.exists(stem + ".uploaded.json"):
                continue
            try:
                with open(stem + ".json", "x", encoding="utf-8") as f:
                    json.dump(payload, f, ensure_ascii=False, indent=2)
                return stem + ".json"
            except FileExistsError:
                continue
        return None
    except OSError:
        return None


def command_name() -> str:
    """How to start this tool again: the short command if the install script set one up."""
    return os.environ.get("LLM_SPEEDTEST_COMMAND") or ("python speedtest.py" if os.name == "nt" else "python3 speedtest.py")


# 用户确认过上传、却因为网络或服务端故障没传上去的成绩，旁边放一个 .retry 文件，下次启动时提醒补传。
# 用户自己选择不上传的、--dry-run 的都没有这个文件，不会被提醒。
def mark_retry(path: Optional[str], submit_url: str, anonymous: bool) -> None:
    if not path:
        return
    try:
        with open(path + ".retry", "w", encoding="utf-8") as f:
            json.dump({"submit_url": submit_url, "anonymous": anonymous}, f)
    except OSError:
        pass


def clear_retry(path: Optional[str]) -> None:
    if not path:
        return
    try:
        os.remove(path + ".retry")
    except OSError:
        pass


def find_retries(submit_url: str) -> List[Tuple[str, Dict[str, Any], bool]]:
    """(path, payload, anonymous) of confirmed uploads to this address that failed, oldest first."""
    d = get_results_dir()
    out: List[Tuple[str, Dict[str, Any], bool]] = []
    try:
        names = sorted(n for n in os.listdir(d) if n.endswith(".json.retry"))
    except OSError:
        return out
    for n in names:
        path = os.path.join(d, n[: -len(".retry")])
        info, payload = _read_json_file(path + ".retry"), _read_json_file(path)
        if info.get("submit_url") == submit_url and isinstance(payload.get("results"), list) and payload["results"]:
            out.append((path, payload, info.get("anonymous") is True))
    return out


def offer_retries(submit_url: str, stats_url: Optional[str], anonymous: bool = False) -> None:
    """Ask once at startup whether to upload the results that failed last time."""
    todo = find_retries(submit_url)
    if not todo:
        return
    print(T(f"\n◆ 之前有 {len(todo)} 份成绩没有上传成功：", f"\n◆ {len(todo)} earlier result(s) failed to upload:"), file=sys.stderr)
    for path, payload, _anon in todo:
        r = payload["results"][0]
        when = os.path.basename(path)[:13]
        when = f"{when[4:6]}-{when[6:8]} {when[9:11]}:{when[11:13]}"
        model = (payload.get("model") or {}).get("model_raw") or "?"
        print(f"   {when}  {model}  {result_label(r)} {r.get('tg_tps')} tok/s", file=sys.stderr)
    try:
        ans = input(T("现在补传吗？[Y/n，直接回车补传，n 不再提醒]：", "Upload now? [Y/n, Enter = upload, n = do not remind me again]: ")).strip().lower()
    except (EOFError, KeyboardInterrupt):
        print("", file=sys.stderr)
        return
    if ans in ("n", "no", "否", "不"):
        for path, _payload, _anon in todo:
            clear_retry(path)
        print(T(f"好的，不再提醒。文件还在，想上传时运行：{command_name()} --resubmit",
                f"OK. The files are kept; to upload one later, run: {command_name()} --resubmit"), file=sys.stderr)
        return
    if ans not in ("", "y", "yes", "是"):
        return
    for path, _payload, anon in todo:
        if resubmit(path, submit_url, stats_url, anonymous=anon or anonymous) != 0 and os.path.exists(path + ".retry"):
            break   # 网络还没恢复，剩下的也传不上去，下次再问


def mark_uploaded(path: Optional[str]) -> None:
    if not path:
        return
    clear_retry(path)
    try:
        os.replace(path, path[: -len(".json")] + ".uploaded.json")
    except OSError:
        pass


def find_latest_pending() -> Optional[str]:
    d = get_results_dir()
    try:
        # 去掉扩展名再比较：旧版文件名只到秒，直接比较时 "." 会排在 "-" 后面
        files = sorted(
            (f for f in os.listdir(d) if f.endswith(".json") and not f.endswith(".uploaded.json")),
            key=lambda f: f[: -len(".json")],
        )
    except OSError:
        return None
    return os.path.join(d, files[-1]) if files else None


def server_busy(endpoint: str, api_key: Optional[str] = None) -> Optional[bool]:
    """llama.cpp-style /slots: True if any slot is processing another request, None if unknown."""
    root = re.sub(r"/v1/?$", "", endpoint.rstrip("/"))
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else None
    try:
        data = http_json(f"{root}/slots", headers=headers, timeout=3.0)
    except Exception:
        return None
    if not isinstance(data, list) or not data:
        return None
    busy = False
    for slot in data:
        if not isinstance(slot, dict):
            continue
        if slot.get("is_processing") is True or slot.get("state") == 1:
            busy = True
    return busy


def rank_total(total: Any, zh: bool) -> str:
    """名次后面的总人数：「第 3 / 8 名」「#3 of 8」；不展示人数时为空。"""
    if not SHOW_COMMUNITY_COUNTS:
        return ""
    return f" / {total}" if zh else f" of {total}"


def community_text(resp: Dict[str, Any]) -> str:
    """'全站已汇聚 N 次真实测速（M 位贡献者），你是第 K 位加入的贡献者，感谢！' (falls back for older backends)."""
    total_c = resp.get("total_contributors")
    runs = resp.get("total_runs")
    no = resp.get("contributor_no")
    if runs and no:
        return T(f"全站已汇聚 {runs} 次真实测速（{total_c} 位贡献者），你是第 {no} 位加入的贡献者，感谢！",
                 f"{runs} real benchmark runs from {total_c} contributors so far. You are contributor #{no}. Thank you!")
    if runs:
        return T(f"全站已汇聚 {runs} 次真实测速，来自 {total_c} 位贡献者，感谢参与！",
                 f"{runs} real benchmark runs from {total_c} contributors so far. Thanks for taking part!")
    total = resp.get('total_samples') or 1
    return T(f"全站已汇聚 {total} 条测速记录，来自 {total_c} 位贡献者，感谢参与！",
             f"{total} benchmark records from {total_c} contributors so far. Thanks for taking part!")


def personal_best_info(ranking: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Normalise "is this upload a personal best?" across backend versions.

    New backend (>= 2026-11-27) ranks by each contributor's personal best and sends
    is_personal_best / vs_personal_best / personal_best(_tg) / personal_best_record_id.
    Older backends only sent gap_to_first, which at rank 1 meant "this run vs my best".
    """
    out: Dict[str, Any] = {
        "new_api": False, "is_pb": True, "below": 0.0, "best": None, "best_id": None,
        "has_prev_api": False, "prev": None, "gain": None, "was_top": False,
    }
    if not ranking:
        return out

    def _num(v: Any) -> Optional[float]:
        try:
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None

    if "is_personal_best" in ranking:
        out["new_api"] = True
        out["is_pb"] = bool(ranking.get("is_personal_best"))
        out["best"] = _num(ranking.get("personal_best_tg", ranking.get("personal_best")))
        vs_pb = _num(ranking.get("vs_personal_best"))
        if vs_pb is None and out["best"] is not None and _num(ranking.get("submitted_tg")) is not None:
            vs_pb = _num(ranking.get("submitted_tg")) - out["best"]
        out["below"] = round(max(0.0, -(vs_pb or 0.0)), 1) if not out["is_pb"] else 0.0
        out["best_id"] = ranking.get("personal_best_record_id")
        if "prev_personal_best" in ranking:
            # 提交前的个人最佳 / 是否原本就是同卡第一：区分首位开荒、刷新个人纪录、卫冕、新王登基
            out["has_prev_api"] = True
            out["prev"] = _num(ranking.get("prev_personal_best"))
            out["gain"] = _num(ranking.get("vs_prev_best"))
            out["was_top"] = bool(ranking.get("was_top"))
    else:
        gap = _num(ranking.get("gap_to_first")) or 0.0
        if ranking.get("same_hw_rank") == 1 and gap > 0.05:
            out["is_pb"] = False
            out["below"] = gap
    return out


def has_local_old_prompt_upload(payload: Dict[str, Any]) -> bool:
    """True if this machine's saved uploads include a text-tier result of the same hardware and model
    measured with another prompt (before v0.3.59 results carried no prompt_id)."""
    hw = ((payload or {}).get("hardware") or {}).get("hw_id")
    model = ((payload or {}).get("model") or {}).get("model_id")
    try:
        names = [f for f in os.listdir(get_results_dir()) if f.endswith(".uploaded.json")]
    except OSError:
        return False
    for name in names:
        try:
            with open(os.path.join(get_results_dir(), name), "r", encoding="utf-8") as f:
                old = json.load(f)
        except (OSError, ValueError):
            continue
        if not isinstance(old, dict):
            continue
        old_hw = (old.get("hardware") or {}).get("hw_id") if isinstance(old.get("hardware"), dict) else None
        old_model = (old.get("model") or {}).get("model_id") if isinstance(old.get("model"), dict) else None
        # 旧文件缺字段时按同配置算：宁可多提示一次，也不漏掉
        if (hw and old_hw and old_hw != hw) or (model and old_model and old_model != model):
            continue
        for r in old.get("results") or []:
            if isinstance(r, dict) and r.get("workload") != "code" and r.get("prompt_id") != PROMPT_ID:
                return True
    return False


def prompt_change_note(payload: Dict[str, Any], ranking: Any) -> Optional[str]:
    """When this run is below a personal best that may come from the old text prompt, say why.

    Backends that send personal_best_prompt_id get a definite answer. Without it, the note is shown only when
    this machine's saved uploads show the same hardware and model was measured with the old prompt.
    Nothing is said when speculative decoding is known to be off: the prompt change barely moves those numbers.
    """
    if not isinstance(ranking, dict):
        return None
    pb = personal_best_info(ranking)
    if pb["is_pb"] or pb["below"] <= 0.05:
        return None
    if ((payload or {}).get("software") or {}).get("mtp") is False:
        return None
    why_zh = ("从 v0.3.59 起文字档题目改用真实小说文本，更贴近日常使用；开启投机解码（MTP / 草稿模型）时生成速度会比旧题目低一截。"
              "这是测法变了，不是机器变慢，新旧题目的成绩不宜直接比较。")
    why_en = ("Since v0.3.59 the text tiers use real novel text, closer to everyday use; with speculative decoding "
              "(MTP / draft model) on, generation is noticeably slower than with the old prompt. The test changed, "
              "your machine did not get slower; results from the two prompts are not directly comparable.")
    if "personal_best_prompt_id" in ranking:
        if ranking.get("personal_best_prompt_id") == PROMPT_ID:
            return None
        return T("你的个人最佳是用旧题目测的：" + why_zh, "Your personal best was measured with the old prompt. " + why_en)
    if not has_local_old_prompt_upload(payload):
        return None  # 本机没有用旧题目测过这个配置：个人最佳就是新题目测的，不用解释
    return T("你在本机用 v0.3.58 及更早版本测过这个模型，个人最佳可能来自旧题目：" + why_zh,
             "You measured this model on this machine with v0.3.58 or earlier, so your personal best may come "
             "from the old prompt. " + why_en)


def code_tier_note(payload: Dict[str, Any]) -> Optional[str]:
    """One sentence on the code tier next to the text tiers: how much faster it is, and that ranks are by text."""
    results = [r for r in (payload or {}).get("results") or [] if isinstance(r, dict)]
    code = next((r for r in results if r.get("workload") == "code"), None)
    text = next((r for r in results if r.get("workload") != "code"), None)
    if not code or not text:
        return None
    try:
        c_tg, t_tg = float(code.get("tg_tps") or 0), float(text.get("tg_tps") or 0)
    except (TypeError, ValueError):
        return None
    if c_tg <= 0 or t_tg <= 0:
        return None
    t_lbl = result_label(text)
    ratio = c_tg / t_tg
    if ratio >= 1.1:
        return T(
            f"写代码时 {c_tg:g} tok/s，是文字 {t_lbl} 的 {ratio:.1f} 倍（投机解码猜代码更准）。"
            "排名按文字档计；用 agent 干活文字代码都有，体感介于两者之间。",
            f"Writing code ran at {c_tg:g} tok/s, {ratio:.1f}x text {t_lbl} (speculative decoding guesses code better). "
            "Ranks are by the text tiers; agent work mixes both, so it feels somewhere in between.",
        )
    return T(
        f"写代码时 {c_tg:g} tok/s，和文字 {t_lbl} 差不多（不开投机解码时写什么都差不多快）。排名按文字档计。",
        f"Writing code ran at {c_tg:g} tok/s, about the same as text {t_lbl} (without speculative decoding, "
        "content barely matters). Ranks are by the text tiers.",
    )


def print_upload_ceremony(
    payload: Dict[str, Any],
    resp: Dict[str, Any],
    stats: Optional[Dict[str, Any]] = None,
) -> None:
    """Render a celebratory trophy card in the terminal after a successful upload."""
    hw = payload.get("hardware") or {}
    sw = payload.get("software") or {}
    mdl = payload.get("model") or {}
    results = payload.get("results") or [{}]
    r0 = results[0]
    ranking = resp.get("ranking") if isinstance(resp.get("ranking"), dict) else None
    first_res = (resp.get("results") or [{}])[0] if isinstance(resp.get("results"), list) else {}
    rec_id = resp.get("record_id") or (first_res.get("id") if isinstance(first_res, dict) else None)

    same_hw_rank = ranking.get("same_hw_rank") if ranking else None
    same_hw_total = ranking.get("same_hw_total") if ranking else None
    gap = float(ranking.get("gap_to_first") or 0) if ranking else 0.0
    is_sole_hw = bool(ranking and same_hw_total is not None and same_hw_total <= 1)
    pb = personal_best_info(ranking)
    best_model = other_best_model(mdl, ranking)
    returning = pb["has_prev_api"] and pb["prev"] is not None  # 此前在该配置上已有成绩
    is_king = bool(ranking and same_hw_rank == 1 and not is_sole_hw and pb["is_pb"] and not (returning and pb["was_top"]))
    is_pioneer = bool(ranking and same_hw_rank == 1 and is_sole_hw and pb["is_pb"] and not returning)
    is_defend = bool(ranking and same_hw_rank == 1 and not is_sole_hw and pb["is_pb"] and returning and pb["was_top"])
    is_new_pb = bool(ranking and pb["is_pb"] and returning and (pb["gain"] or 0) > 0.05)
    gain_txt = f"+{pb['gain']:g} tok/s" if (pb["gain"] or 0) > 0.05 else ""

    review = review_notice(resp)
    has_flagged = any(
        isinstance(r, dict) and r.get("status") == "flagged" for r in (resp.get("results") or [])
    ) if isinstance(resp.get("results"), list) else False
    not_on_board = board_notice(mdl.get("model_id"), ranking) or unranked_notice(payload, resp)
    is_low = bool(ranking and ranking.get("low_quant"))
    # 显卡还没收录进网站硬件库：成绩已先列在天梯的「暂未收录的显卡」分区，不参与同配置排名
    is_unlisted = bool(ranking and ranking.get("unlisted_hw"))
    if is_low or is_unlisted:
        # 1-bit 极限量化 / 未收录显卡的成绩：不算主榜 / 同配置排名，下面的榜首类称号都不适用
        is_king = is_pioneer = is_defend = is_new_pb = False
    if has_flagged and not ranking:
        title = T("★ 成绩已提交，可以在天梯页看到，暂不参与排名 ★", "★ Submitted! It is on the leaderboard page, not ranked for now ★")
    elif not_on_board:
        title = T("★ 实测已提交，成绩收到啦！ ★", "★ Submitted, result received! ★")
    elif is_unlisted:
        title = T("★ 成绩已上天梯！你的显卡暂未收录，先列在「暂未收录的显卡」分区 ★", "★ On the leaderboard! Your GPU is not in the database yet, so it is listed under \"Unlisted GPUs\" ★")
    elif is_low:
        title = T("★ 已收录！1-bit 极限量化成绩单独排名，不计入主榜 ★", "★ Recorded! 1-bit quants are ranked separately, not on the main board ★")
    elif is_king:
        title = T("★ 新王登基！你的本机实测已登顶同配置同模型榜首！ ★", "★ New champion! You are now #1 for this setup and model! ★")
    elif is_pioneer:
        title = T("★ 首位开荒！你为该配置+模型立下了首条实测基准！ ★", "★ Pioneer! You set the first benchmark for this setup + model! ★")
    elif is_defend:
        title = T(f"★ 卫冕榜首！你再次刷新了同配置同模型最高纪录（{gain_txt}） ★",
                  f"★ Title defended! You beat the record for this setup and model again ({gain_txt}) ★") if gain_txt else T("★ 卫冕榜首！你仍是同配置同模型第一 ★", "★ Title defended! You are still #1 for this setup and model ★")
    elif is_new_pb:
        title = T(f"★ 刷新个人纪录！{gain_txt}，成绩已载入速度天梯图 ★", f"★ New personal best! {gain_txt}, now on the leaderboard ★")
    elif ranking:
        title = T("★ 恭喜上榜！实测成绩已载入速度天梯图 ★", "★ Congrats! Your result is on the speed leaderboard ★")
    else:
        title = T("★ 实测已提交，成绩收到啦！ ★", "★ Submitted, result received! ★")

    verified = T("[本机实采认证]", "[verified local run]")
    badge = f"{T('实测编号', 'Record')} #{rec_id} · {verified}" if rec_id else verified
    cnt = f" ×{hw['gpu_count']}" if (hw.get("gpu_count") or 1) > 1 else ""
    cpu_part = (
        f" · {hw['cpu_raw']}"
        if hw.get("cpu_raw") and hw.get("kind") != "unified" and hw["cpu_raw"] != hw.get("hw_raw")
        else ""
    )
    ram_t = f" {hw['ram_type']}" if hw.get("ram_type") and hw.get("ram_type") != "Unified" else ""
    ram = f" · {hw['ram_gb']}GB{ram_t}" if hw.get("ram_gb") else (f" ·{ram_t}" if ram_t else "")
    model_raw = str(mdl.get("model_raw") or "-")
    quant_raw = str(mdl.get("quant") or "")
    quant = f" · {quant_raw}" if quant_raw and quant_raw.lower() != model_raw.strip().lower() else ""
    kv = f" · KV {sw['kv_cache']}" if sw.get("kv_cache") else ""
    author = payload.get("nickname") or T("匿名贡献者", "anonymous")

    info_lines: List[str] = [
        f"  ★ {_c(badge, '1;36')}",
        f"  ◆ {T('硬件：', 'Hardware: ')}{hw.get('hw_raw', 'Unknown')}{cnt}{cpu_part}{ram}",
        f"  ◆ {T('模型：', 'Model: ')}{model_raw}{quant}{kv}",
    ]
    board_label = derived_board_label(mdl) if ranking else ""
    if board_label:
        info_lines.append(T(f"  ◆ 归入榜单：{board_label}（{derived_model_name(model_raw)} 是它的微调版，和榜上其他模型一起排名）",
                            f"  ◆ Board: {board_label} ({derived_model_name(model_raw)} is a fine-tune of it, "
                            "ranked together with the other models there)"))
    if len(results) == 1:
        tg0 = _c(str(r0.get('tg_tps', '-')) + ' tok/s', '1;32')
        info_lines.append(T(
            f"  ▸ 成绩：生成 {tg0}  |  读题 {r0.get('pp_tps') or '-'} tok/s  |  署名：{author}",
            f"  ▸ Result: generation {tg0}  |  prompt {r0.get('pp_tps') or '-'} tok/s  |  name: {author}",
        ))
    else:
        info_lines.append(T(f"  ▸ 多档实测成绩（共 {len(results)} 档） · 署名：{author}",
                            f"  ▸ Results for {len(results)} context tiers · name: {author}"))
        for r in results:
            lbl = result_label(r)
            tg = _c(str(r.get('tg_tps', '-')) + ' tok/s', '1;32')
            info_lines.append(T(
                f"     [{lbl:>5}] 生成 {tg}  |  读题 {r.get('pp_tps') or '-'} tok/s  |  首字 {r.get('ttft_ms') or '-'} ms",
                f"     [{lbl:>5}] generation {tg}  |  prompt {r.get('pp_tps') or '-'} tok/s  |  TTFT {r.get('ttft_ms') or '-'} ms",
            ))
    for note in (*echo_notes(results), code_tier_note(payload)):
        if note:
            info_lines.append(f"  ◆ {note}")
    if payload.get("note"):
        info_lines.append(f"  ◆ {T('备注：', 'Note: ')}{payload['note']}")

    ranking_lines: List[str] = []
    if is_unlisted:
        u_name = ranking.get("hw_raw") or hw.get("hw_raw") or T("这张显卡", "this GPU")
        u_rank, u_total = ranking.get("unlisted_rank"), ranking.get("unlisted_total")
        rank_txt = T(f"（该分区第 {_c(str(u_rank), '1;33')}{rank_total(u_total, True)} 名）",
                     f" (#{_c(str(u_rank), '1;33')}{rank_total(u_total, False)} in that section)") if (u_rank and u_total) else ""
        ranking_lines.append(T(f"  ★ 显卡「{u_name}」暂未收录进天梯硬件库，成绩已先列在「暂未收录的显卡」分区{rank_txt}",
                               f"  ★ The GPU \"{u_name}\" is not in the hardware database yet; the result is listed under \"Unlisted GPUs\"{rank_txt}"))
        ranking_lines.append(T("  ★ 我们会尽快收录这张卡，收录后成绩自动并入主榜参与排名，不用重测",
                               "  ★ We will add this card soon; your result then joins the main board automatically, no re-run needed"))
    elif is_low:
        low_rank, low_total = ranking.get("low_rank"), ranking.get("low_total")
        if low_rank is not None and low_total is not None:
            ranking_lines.append(T(
                f"  ★ 1-bit 极限量化分区排名：第 {_c(str(low_rank), '1;33')}{rank_total(low_total, True)} 名"
                "（2-bit 及以上才计入主榜和同配置排名）",
                f"  ★ 1-bit extreme quant section: #{_c(str(low_rank), '1;33')}{rank_total(low_total, False)}"
                " (only 2-bit and above count for the main board and same-setup ranking)",
            ))
        else:
            ranking_lines.append(T("  ★ 已收录到「1-bit 极限量化」分区（2-bit 及以上才计入主榜和同配置排名）",
                                   "  ★ Recorded in the \"1-bit extreme quant\" section (only 2-bit and above count for the main board and same-setup ranking)"))
    elif ranking:
        vs_med = ranking.get("vs_median_pct")
        med_val = ranking.get("same_hw_median")
        # 新版后端的排名/中位对比按「个人最佳」计；未刷新纪录时需明确说明，避免误读为本次成绩
        med_subject = T("个人最佳较", "personal best vs ") if (pb["new_api"] and not pb["is_pb"]) else T("较", "vs ")
        med_txt = (
            T(f"（{med_subject}同配置中位 {med_val} tok/s {'+' if vs_med >= 0 else ''}{vs_med}%）",
              f" ({med_subject}same-setup median {med_val} tok/s: {'+' if vs_med >= 0 else ''}{vs_med}%)")
            if (not is_sole_hw and vs_med is not None and med_val is not None)
            else ""
        )
        pb_tail = ""
        if not pb["is_pb"] and pb["below"] > 0.05:
            by_zh, by_en = (f"，跑的是 {best_model}", f" with {best_model}") if best_model else ("", "")
            best_txt = T(f"（最佳 {pb['best']:g} tok/s{by_zh}）", f" (best {pb['best']:g} tok/s{by_en})") if pb["best"] is not None else ""
            pb_tail = T(f" · 本次较个人历史最佳低 {pb['below']:g} tok/s{best_txt}，未刷新纪录",
                        f" · {pb['below']:g} tok/s below your personal best{best_txt}, no new record")
        new_pb_tail = T(f" · ★ 刷新个人纪录 {gain_txt}", f" · ★ new personal best {gain_txt}") if (pb["is_pb"] and returning and gain_txt) else ""
        if same_hw_rank == 1:
            if not pb["is_pb"]:
                hw_tail = pb_tail
            elif is_sole_hw:
                only_you = T("（该配置目前仅你一人实测）", " (you are the only one with this setup so far)") if SHOW_COMMUNITY_COUNTS else ""
                hw_tail = (new_pb_tail + only_you) if returning \
                    else T(" · ★ 同配置首个基准！", " · ★ first benchmark for this setup!")
            elif returning and pb["was_top"]:
                hw_tail = T(" · ★ 卫冕同配置榜首", " · ★ still #1 for this setup") + (T(f"，刷新个人纪录 {gain_txt}", f", new personal best {gain_txt}") if gain_txt else "")
            else:
                hw_tail = T(" · ★ 当前同配置榜首！", " · ★ currently #1 for this setup!")
        else:
            # 旧后端：非第 1 名时 gap 即本次与第一名之差；新后端：个人最佳与第一名之差
            hw_tail = T(f" · 距同配置第一仅差 {gap:g} tok/s，调优后再冲一次！", f" · only {gap:g} tok/s behind #1 for this setup, tune and try again!") if gap > 0.05 else ""
            hw_tail += pb_tail + new_pb_tail

        if same_hw_rank is not None and same_hw_total is not None:
            ranking_lines.append(T(
                f"  ★ 同配置同模型速度排名：第 {_c(str(same_hw_rank), '1;33')}{rank_total(same_hw_total, True)} 名{med_txt}{hw_tail}",
                f"  ★ Rank for this setup and model: #{_c(str(same_hw_rank), '1;33')}{rank_total(same_hw_total, False)}{med_txt}{hw_tail}",
            ))
        same_model_rank = ranking.get("same_model_rank") or ranking.get("overall_rank")
        same_model_total = ranking.get("same_model_total") or ranking.get("overall_total")
        if same_model_rank is not None and same_model_total is not None:
            ranking_lines.append(T(
                f"  ★ 同模型速度排名：第 {_c(str(same_model_rank), '1;36')}{rank_total(same_model_total, True)} 名",
                f"  ★ Rank for this model: #{_c(str(same_model_rank), '1;36')}{rank_total(same_model_total, False)}",
            ))

    prompt_note = prompt_change_note(payload, ranking)
    if prompt_note:
        ranking_lines.append(f"  ◆ {prompt_note}")

    community_lines: List[str] = [f"  ! {line}" for line in review]
    if not_on_board:
        community_lines.append(f"  ◆ {not_on_board}")
    if SHOW_COMMUNITY_COUNTS and resp.get("total_contributors"):
        community_lines.append(f"  ◆ {community_text(resp)}")
    if stats and isinstance(stats.get("group"), dict) and stats["group"].get("contributors"):
        g = stats["group"]
        testers = g["contributors"]
        testers_zh = f"共 {testers} 位实测用户" if SHOW_COMMUNITY_COUNTS else ""
        testers_en = f"{testers} tester{'s' if testers != 1 else ''}" if SHOW_COMMUNITY_COUNTS else ""
        if g.get("contributors") == 1 and g.get("tg_min") == g.get("tg_max"):
            community_lines.append(T(
                f"  ◆ 同配置同模型参考基准：{g['tg_median']} tok/s" + (f"（{testers_zh}）" if testers_zh else ""),
                f"  ◆ Reference for this setup and model: {g['tg_median']} tok/s" + (f" ({testers_en})" if testers_en else ""),
            ))
        else:
            community_lines.append(T(
                f"  ◆ 同配置同模型参考区间：{g['tg_min']}–{g['tg_max']} tok/s（中位 {g['tg_median']} tok/s{'，' + testers_zh if testers_zh else ''}）",
                f"  ◆ Range for this setup and model: {g['tg_min']}–{g['tg_max']} tok/s (median {g['tg_median']} tok/s{', ' + testers_en if testers_en else ''})",
            ))

    ladder_url = (ranking or {}).get("ladder_url") or (
        f"https://itbanana.com/llm-speed?highlight={rec_id}" if rec_id else "https://itbanana.com/llm-speed"
    )
    footer_label = (
        T(f"直达天梯图查看本次成绩 #{rec_id}（天梯展示你的个人最佳 #{pb['best_id']}）",
          f"See this result #{rec_id} on the leaderboard (it shows your personal best #{pb['best_id']})")
        if (not pb["is_pb"] and pb["best_id"] and rec_id and pb["best_id"] != rec_id)
        else (T("直达天梯图查看我的成绩", "See my result on the leaderboard") if is_unlisted
              else T("直达天梯图高亮我的成绩", "See my result highlighted on the leaderboard"))
    )
    if not_on_board:
        # 不上榜的成绩网页用高亮链接单独展示给本人
        ladder_url = f"https://itbanana.com/llm-speed?highlight={rec_id}" if rec_id else "https://itbanana.com/llm-speed"
        footer_label = T("查看我的成绩", "See my result") if rec_id else T("看看天梯图", "See the leaderboard")
    if any(isinstance(r, dict) and r.get("id") == rec_id and r.get("status") == "flagged" for r in resp.get("results") or []):
        # 存疑成绩照常展示并写明原因，只是不参与排名
        footer_label = T("查看我的成绩", "See my result")

    if board_label:
        def _board_words(text: str) -> str:
            for old, new in BOARD_WORDING:
                text = text.replace(old, new)
            return text
        title = _board_words(title)
        ranking_lines = [_board_words(ln) for ln in ranking_lines]
        community_lines = [_board_words(ln) for ln in community_lines]

    title_w = _display_width(title)
    # 卡片宽度不超过终端宽度：过宽时终端会把每条边框折行，整张卡片就散了
    max_inner = max(title_w + 4, _terminal_columns() - 2)
    ladder_url = site_url(ladder_url)
    footer_line = f"  → {footer_label}{T('：', ': ')}{_c(ladder_url, '1;4;36')}"
    footer_lines = [footer_line]
    if _display_width(footer_line) > max_inner:
        # 链接单独成行且不拆开，保证终端里可以直接点击
        footer_lines = _wrap_display(f"  → {footer_label}{T('：', ':')}", max_inner) + [f"     {_c(ladder_url, '1;4;36')}"]

    def _fit(lines: List[str]) -> List[str]:
        out: List[str] = []
        for ln in lines:
            out.extend(_wrap_display(ln, max_inner))
        return out

    info_lines = _fit(info_lines)
    ranking_lines = _fit(ranking_lines)
    community_lines = _fit(community_lines)

    all_body_lines = info_lines + ranking_lines + community_lines + footer_lines
    max_body_w = max((_display_width(line) for line in all_body_lines), default=0)
    inner_width = min(max(62, max_body_w + 1, title_w + 4), max(max_inner, title_w + 4))
    pad_total = inner_width - title_w
    pad_left = pad_total // 2
    pad_right = pad_total - pad_left

    print("", file=sys.stderr)
    print(_c(f"╔{'═' * inner_width}╗", "1;33"), file=sys.stderr)
    print(_c(f"║{' ' * pad_left}{title}{' ' * pad_right}║", "1;33"), file=sys.stderr)
    print(_c(f"╠{'═' * inner_width}╣", "33"), file=sys.stderr)
    for line in info_lines:
        print(line, file=sys.stderr)
    if ranking_lines:
        print(_c(f"╟{'─' * inner_width}╢", "33"), file=sys.stderr)
        for line in ranking_lines:
            print(line, file=sys.stderr)
    for line in community_lines:
        print(line, file=sys.stderr)
    print(_c(f"╟{'─' * inner_width}╢", "33"), file=sys.stderr)
    for line in footer_lines:
        print(line, file=sys.stderr)
    print(_c(f"╚{'═' * inner_width}╝", "1;33"), file=sys.stderr)


def _import_ui_module():
    """网页界面 ui.py 是可选文件（一键脚本下载失败时会跳过），缺失时给出中文提示而不是报错堆栈。"""
    try:
        import ui as ui_mod
    except ImportError:
        print(T("未找到网页界面文件 ui.py（一键脚本下载它失败时会跳过）。",
                "The web UI file ui.py is missing (the installer skips it if its download fails)."), file=sys.stderr)
        print(T("请直接运行命令行测速（去掉 --ui），或重新运行安装命令后再试。",
                "Run the terminal benchmark instead (without --ui), or re-run the install command."), file=sys.stderr)
        return None
    if getattr(ui_mod, "UI_VERSION", None) != CLIENT_VERSION:
        print(T("网页界面文件 ui.py 与 speedtest.py 版本不一致，网页版暂时打不开。请重新运行安装命令；终端测速不受影响。",
                "ui.py and speedtest.py are different versions, so the web UI cannot open. Re-run the install command; "
                "the terminal benchmark still works."), file=sys.stderr)
        return None
    return ui_mod


def main(argv: Optional[List[str]] = None) -> int:
    configure_console()
    raw_argv = sys.argv[1:] if argv is None else argv
    lang, lang_chosen = preferred_lang(raw_argv)
    set_lang(lang)
    args = parse_args(raw_argv)
    if _argv_lang(raw_argv):
        save_lang(LANG)
    elif not lang_chosen and sys.stdin.isatty() and not (args.non_interactive or args.yes or args.detect_only):
        set_lang(prompt_lang(lang))
        save_lang(LANG)
        # 提示用"另一种语言"写，选错的人才看得懂
        py = "python" if os.name == "nt" else "python3"
        if LANG == "en":
            print("✓ Selected: English (remembered)", file=sys.stderr)
            print(f"  选错了？想换成简体中文，请运行：{py} speedtest.py --lang zh", file=sys.stderr)
        else:
            print("✓ 已选择：简体中文（已记住）", file=sys.stderr)
            print(f"  Wrong language? To switch to English, run: {py} speedtest.py --lang en", file=sys.stderr)
        print("", file=sys.stderr)

    if args.resubmit:
        return resubmit(args.resubmit, args.submit_url, args.stats_url, dry_run=args.dry_run, anonymous=args.anonymous)

    if args.detect_only:
        hw = resolve_hardware(args)
        print(json.dumps(hw, indent=2, ensure_ascii=False))
        return 0

    # 开测前就检查档位写法，避免连上服务、答完问题才报错
    if args.ctx is not None:
        try:
            if not args.ctx.strip():
                raise ValueError(T("--ctx 的值是空的。请填写档位（例如 --ctx 1k,32k），或去掉 --ctx 测默认档位。",
                                   "--ctx is empty. Give the tiers to test (e.g. --ctx 1k,32k), or omit --ctx for the default tiers."))
            parse_ctx_list(args.ctx)
        except ValueError as e:
            print(_c(f"✗ {e}", "1;31"), file=sys.stderr)
            return 2

    # Explicit --ui opens the local WebUI immediately
    if args.ui:
        ui_mod = _import_ui_module()
        if ui_mod is None:
            return 1
        return ui_mod.serve_ui(
            sys.modules[__name__],
            submit_url=args.submit_url,
            stats_url=args.stats_url,
            port=args.ui_port,
            options=ui_mod.options_from_args(sys.modules[__name__], args),
        )

    interactive = args.interactive or (sys.stdin.isatty() and not args.yes and not args.non_interactive)

    print_welcome_banner()

    # 启动方式选单暂时隐藏：无参数运行直接进入终端测速（WebUI 只能用 --ui 手动打开）。
    # 恢复时把 SHOW_LAUNCH_MENU 改回 True 即可。
    if (
        SHOW_LAUNCH_MENU
        and len(raw_argv) == 0
        and sys.stdin.isatty()
        and not args.cli
        and not args.non_interactive
        and not args.yes
        and not args.dry_run
        and not args.interactive
    ):
        mode = prompt_launch_mode()
        if mode == "quit":
            return 0
        if mode == "ui":
            ui_mod = _import_ui_module()
            if ui_mod is None:
                return 1
            return ui_mod.serve_ui(
                sys.modules[__name__],
                submit_url=args.submit_url,
                stats_url=args.stats_url,
                port=args.ui_port,
                options=ui_mod.options_from_args(sys.modules[__name__], args),
            )

    if interactive and not args.yes and not args.dry_run:
        offer_retries(args.submit_url, args.stats_url, anonymous=args.anonymous)

    # 1. Detect local hardware first
    hw = resolve_hardware(args)
    vram_hint = T(f" ({hw['vram_gb']}GB 显存)", f" ({hw['vram_gb']}GB VRAM)") if hw.get("vram_gb") else ""
    cpu_hint = (
        f" · CPU {hw['cpu_raw']}"
        if hw.get("cpu_raw") and hw.get("kind") != "unified" and hw["cpu_raw"] != hw.get("hw_raw")
        else ""
    )
    ram_type_hint = f" {hw['ram_type']}" if hw.get("ram_type") and hw.get("ram_type") != "Unified" else ""
    ram_hint = f" · {T('内存', 'RAM')} {hw['ram_gb']}GB{ram_type_hint}" if hw.get("ram_gb") else ""
    print(
        f"\n◆ {T('本机硬件：', 'Hardware: ')}{_c(hw['hw_raw'] + vram_hint, '1')} ×{hw['gpu_count']}{cpu_hint}{ram_hint} · {T('系统', 'OS')} {hw.get('os') or ''}",
        file=sys.stderr,
    )
    if hw.get("detected_by") != "manual":
        for note in LAST_DETECT_NOTES:
            print(_c(f"  ! {note}", "33"), file=sys.stderr)

    # 与 WebUI 保持一致的参数范围
    args.runs = max(1, min(10, int(args.runs or 3)))
    args.gen_tokens = max(16, min(4096, int(args.gen_tokens or 256)))

    # 2. Discover or resolve local-only endpoint
    LAST_DISCOVERY.update(hits=[], auth=[], aliases={}, unknown_auth=[], identity={})
    if args.endpoint:
        try:
            endpoint, models = resolve_endpoint(args.endpoint, api_key=args.api_key, explicit_model=args.model)
        except AuthRequiredError as e_auth:
            if not interactive:
                print(_c(f"\n✗ {e_auth}", "1;31"), file=sys.stderr)
                return 1
            res = _prompt_api_key_for_endpoint(e_auth.endpoint, explicit_model=args.model)
            if not res:
                return 1
            endpoint, models, args.api_key = res
        except ValueError as e:
            print(_c(f"\n✗ {e}", "1;31"), file=sys.stderr)
            return 2
        except RuntimeError as e:
            print(_c(f"\n✗ {e}", "1;31"), file=sys.stderr)
            print_estimate_hint(interactive=interactive)
            return 1
    else:
        print(T("▸ 正在扫描本机推理服务...", "▸ Scanning for local inference servers..."), file=sys.stderr)
        try:
            endpoint, models = discover_endpoint(
                api_key=args.api_key, chooser=choose_service_interactive if interactive and not args.model else None
            )
        except AuthRequiredError as e_auth:
            if not interactive:
                print(_c(f"\n✗ {e_auth}", "1;31"), file=sys.stderr)
                return 1
            res = _prompt_api_key_for_endpoint(e_auth.endpoint, explicit_model=args.model)
            if not res:
                return 1
            endpoint, models, args.api_key = res
        except RuntimeError as e:
            if not interactive:
                print(_c(f"\n✗ {e}", "1;31"), file=sys.stderr)
                print_estimate_hint(interactive=False)
                return 1
            found = wait_for_service(args, str(e))
            if not found:
                return 1
            endpoint, models, args.api_key = found

    if not is_local_endpoint(endpoint):
        print(_c(f"\n✗ {local_only_err()}", "1;31"), file=sys.stderr)
        return 2

    others = other_running_services(endpoint) if not args.endpoint else []   # 只有本次自动扫描过才知道其它服务
    if others:
        ports = _sep().join(str(_port_of(e)) for e in others)
        print(
            _c(T(f"! 本机还有其它推理服务在运行（端口 {ports}），它们会占用显存 / 内存，测出的速度可能偏低；"
                 f"想要成绩准确，建议先关掉它们再测。",
                 f"! Other inference servers are running here (ports {ports}). They use VRAM / RAM and may lower "
                 f"your results; stop them first for accurate numbers."), "33"),
            file=sys.stderr,
        )

    detected_ctx_limit = detect_server_ctx_limit(endpoint, api_key=args.api_key)
    effective_ctx_limit = args.ctx_limit or detected_ctx_limit
    ctx_lim_hint = f" · {T('上下文上限', 'context limit')} {effective_ctx_limit}" if effective_ctx_limit else ""
    print(T(f"✓ 已连接本机服务：{_c(endpoint, '36')}（{len(models)} 个已加载模型{ctx_lim_hint}）",
            f"✓ Connected to local server: {_c(endpoint, '36')} ({len(models)} model(s) loaded{ctx_lim_hint})"), file=sys.stderr)

    if not models and not args.model:
        print(_c(T("❌ 未检测到已加载模型，请先加载模型或通过 --model <模型名> 指定。",
                   "❌ No loaded model found. Load a model first or pass --model <name>."), "1;31"), file=sys.stderr)
        print_estimate_hint(interactive=interactive)
        return 1

    if interactive:
        typed_args = argparse.Namespace(**vars(args))
        model_name, ctx_str = run_interactive_wizard(args, hw, models, endpoint, detected_ctx_limit=effective_ctx_limit)
        if ctx_str == OPEN_WEB_UI:
            ui_mod = _import_ui_module()
            if ui_mod is None:
                return 1
            # 只带上已连上的服务和选好的模型；引擎、量化等由网页自己识别，换模型时才不会沿用旧值
            typed_args.endpoint, typed_args.model, typed_args.model_id = endpoint, model_name, args.model_id
            return ui_mod.serve_ui(
                sys.modules[__name__],
                submit_url=args.submit_url,
                stats_url=args.stats_url,
                port=args.ui_port,
                options=ui_mod.options_from_args(sys.modules[__name__], typed_args),
            )
    else:
        model_name = args.model or models[0]
        ctx_str = args.ctx or DEFAULT_CTX_STR
        print(f"▸ {T('测试模型：', 'Model: ')}{_c(model_name, '1')}", file=sys.stderr)
        if not args.model and len(models) > 1:
            others = _sep().join(models[1:6]) + ("…" if len(models) > 6 else "")
            print(
                _c(T(f"  ! 服务上加载了 {len(models)} 个模型，默认测第一个；如需测其它模型（{others}）请加 --model <模型名>",
                     f"  ! {len(models)} models are loaded; testing the first one. To test another ({others}), add --model <name>"), "33"),
                file=sys.stderr,
            )
        apply_self_report(args, endpoint, model_name)
        if not args.model_id:
            args.model_id = detect_server_model_id(endpoint, model_name, api_key=args.api_key)
            notice = basalt_name_notice(endpoint, model_name, api_key=args.api_key)
            if not notice and basalt_name_unverified(endpoint, model_name, args.engine, api_key=args.api_key):
                notice = T("! Basalt 转换的模型包默认都叫 Qwen3.8-Flash-Next（Qwen4 也一样），这次读不到模型包来核对；"
                           "如果实际是 Qwen4-35B-A3B，请加 --model-id qwen4-35b-a3b。",
                           "! Basalt names converted packs Qwen3.8-Flash-Next by default (Qwen4 too), and the pack could "
                           "not be read to check. If this is Qwen4-35B-A3B, add --model-id qwen4-35b-a3b.")
            if notice:
                print(_c("  " + notice, "33"), file=sys.stderr)
        if not args.model_id:
            print(
                _c(T(f"  ! {unknown_model_reason(model_name)}。想进天梯图的话，可以加 --model-id <模型ID>"
                     "（例如 qwen38-flash-next）。",
                     f"  ! {unknown_model_reason(model_name)}. To get on the leaderboard, add --model-id <id>"
                     " (e.g. qwen38-flash-next)."), "33"),
                file=sys.stderr,
            )
        unknown = T("未知", "unknown")
        print(
            f"▸ {T('识别结果：引擎', 'Detected: engine')} {args.engine or unknown}"
            + (f" {args.engine_version}" if getattr(args, "engine_version", None) else "")
            + f" | {T('量化', 'quant')} {args.quant or unknown} | KV {normalize_kv_cache(args.kv_cache) or unknown}"
            + f" | {T('投机解码', 'speculative decoding')} {describe_mtp(args)}",
            file=sys.stderr,
        )
        suggested = None if args.engine else suggest_engine_name(endpoint, model_name, api_key=args.api_key)
        if suggested:
            print(_c(T(f"  ! 没认出推理引擎，服务自称「{suggested}」。确认无误的话，下次可加 --engine \"{suggested}\"。",
                       f"  ! Unrecognized engine; the server calls itself \"{suggested}\". If that is right, add --engine \"{suggested}\" next time."), "33"),
                  file=sys.stderr)

    results = run_benchmark_tiers(
        endpoint,
        model_name,
        parse_ctx_list(ctx_str),
        args.gen_tokens,
        args.runs,
        api_key=args.api_key,
        ctx_limit=effective_ctx_limit,
        warmup=not args.no_warmup,
        drafter=getattr(args, "drafter", None) if getattr(args, "mtp", None) != "false" else None,
        code=not getattr(args, "no_code", False), pro=args.pro,
        adaptive=not args.ctx,
        confirm=confirm_slow_tier if interactive else None,
        keep_partial=interactive and not args.yes, quick=args.quick,
    )

    if not results:
        print(_c(T("✗ 所有上下文档位均未能完成测速，请检查服务端上下文上限设置。",
                   "✗ No context tier finished. Check the server's context limit settings."), "1;31"), file=sys.stderr)
        return 1

    fill_version_from_fingerprint(args, endpoint)
    saw_drafts = infer_mtp_from_results(results)
    if saw_drafts and getattr(args, "drafter", None) == "off" and _detected_from(args).get("drafter", "").startswith("server:"):
        # 服务端说没开草稿器，实测却有草稿统计：以实测为准
        args.drafter = None
        args.mtp = "true"
        _detected_from(args)["mtp"] = "timings"
        _detected_from(args).pop("drafter", None)
        print(_c(T("! 推理服务报告未开启草稿器，但实测返回了草稿统计，已按实测记为「开启投机解码」。",
                   "! The server said no drafter is on, but the runs returned draft stats, so speculative decoding is recorded as on."), "33"), file=sys.stderr)
    elif args.mtp is None and saw_drafts:
        args.mtp = "true"
        _detected_from(args)["mtp"] = "timings"
        print(T("▸ 推理服务返回了草稿统计，已自动记为「开启投机解码」。",
                "▸ The server returned draft stats, so speculative decoding is recorded as on."), file=sys.stderr)
    mtp_hint = llamacpp_mtp_hint(probe_server(endpoint, model_name, api_key=args.api_key).get("runtime"),
                                 args.model_id or map_model_id(model_name), saw_drafts, args.mtp)
    if mtp_hint:
        print(_c(mtp_hint, "36"), file=sys.stderr)
    if args.mtp is None and (args.engine or "").lower() in MTP_SENSITIVE_ENGINES:
        print(
            _c(T(f"! {args.engine} 的投机解码开关对成绩影响很大，但本次未能确认是否开启；"
                 f"建议加 --mtp true/false 重新上传，否则天梯图无法与同配置成绩对比。",
                 f"! Speculative decoding strongly affects {args.engine} results, but it could not be confirmed this time. "
                 f"Re-run with --mtp true/false, otherwise the result cannot be compared with the same setup."), "33"),
            file=sys.stderr,
        )

    resolved_model_id = args.model_id or map_model_id(model_name)
    resolved_model_raw = resolve_model_raw(endpoint, model_name, model_id=resolved_model_id, api_key=args.api_key)
    client_id = None if args.anonymous else (clean_client_id(args.client_id) or get_or_create_client_id())
    payload: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "client_version": CLIENT_VERSION,
        **({"client_id": client_id} if client_id else {}),
        "hardware": hw,
        "software": {
            "engine": args.engine,
            "engine_version": args.engine_version,
            "backend": args.backend,
            "kv_cache": normalize_kv_cache(args.kv_cache),
            "mtp": True if args.mtp == "true" else (False if args.mtp == "false" else None),
            "drafter": normalize_drafter(getattr(args, "drafter", None)),
            "ctx_limit": effective_ctx_limit,
            "detected_from": build_detected_from(args),
        },
        "model": {
            "model_id": resolved_model_id,
            "model_raw": resolved_model_raw,
            "quant": args.quant or infer_quant(model_name),
            "fit": args.fit,
        },
        "results": results,
    }
    nickname = clean_public_text(args.nickname, 20)
    note = clean_public_text(args.note, 120)
    if nickname:
        payload["nickname"] = nickname
    if note:
        payload["note"] = note

    print_summary(payload)
    low_note = low_quant_notice(payload.get("model"))
    if low_note:
        print(_c(f"\n  ! {low_note}", "33"), file=sys.stderr)

    # In interactive mode (not dry-run / not --yes), allow optional nickname & tuning note before final JSON review
    if interactive and not args.dry_run and not args.yes and not nickname and not note:
        flush_pending_input()
        saved_nick = None if args.anonymous else load_saved_nickname()
        if saved_nick:
            typed = _ask(T(f"天梯图公开署名（直接回车沿用「{saved_nick}」，输入新名字更换，输入 - 改为匿名）",
                           f"Public name on the leaderboard (Enter = keep \"{saved_nick}\", or type a new one, - = anonymous)"))
            in_nick = saved_nick if not typed else None if typed == "-" else clean_public_text(typed, 20)
        else:
            in_nick = clean_public_text(_ask(T("天梯图公开署名（选填，≤20字，直接回车保持匿名）",
                                               "Public name on the leaderboard (optional, ≤20 chars, Enter = anonymous)")), 20)
        if in_nick != saved_nick and not args.anonymous:
            save_nickname(in_nick)
        if in_nick:
            payload["nickname"] = in_nick
        in_note = clean_public_text(_ask(T("一句话调优备注（选填，≤120字，方便同卡抄作业，直接回车跳过）",
                                           "One-line tuning note (optional, ≤120 chars, helps others with the same card; Enter to skip)")), 120)
        if in_note:
            payload["note"] = in_note

    def show_json() -> None:
        print(T("\n--- 即将上传的完整明文 JSON（零个人隐私，请核对） ---", "\n--- Full plain JSON to be uploaded (no personal data, please review) ---"))
        print(json.dumps(payload, indent=2, ensure_ascii=False))

    # 会停下来问的时候不直接打印，免得把成绩单顶出屏幕；按 v 随时能看。其它情况（脚本、AI 调用）照旧完整输出
    asking = interactive and not args.yes and not args.dry_run
    if not asking:
        show_json()

    saved_path = save_pending_payload(payload)

    if args.dry_run:
        print(_c(T("\n✓ 试运行完成（--dry-run 模式，未上传数据）。", "\n✓ Dry run finished (--dry-run, nothing uploaded)."), "32"), file=sys.stderr)
        if saved_path:
            print(T(f"  成绩已保存到 {saved_path}，之后可用 --resubmit \"{saved_path}\" 上传。",
                    f"  Result saved to {saved_path}; upload it later with --resubmit \"{saved_path}\"."), file=sys.stderr)
        return 0

    if not args.yes:
        if not interactive:
            print(T("未传入 --yes，跳过上传（如需自动上传请加 --yes）。", "No --yes given, skipping upload (add --yes to upload automatically)."), file=sys.stderr)
            if saved_path:
                print(T(f"成绩已保存到 {saved_path}，之后可用 --resubmit 上传。", f"Result saved to {saved_path}; upload it later with --resubmit."), file=sys.stderr)
            return 0
        flush_pending_input()
        print(T("\n将公开硬件型号、模型和引擎信息、测速成绩，以及你填的署名和备注。",
                "\nThis publishes your hardware model, model and engine details, results, and the name / note you typed."), file=sys.stderr)
        try:
            while True:
                ans = input(T("确认上传至 itbanana.com 速度天梯图？[Y/n，直接回车立即上榜，v 查看完整 JSON]：",
                              "Upload to the itbanana.com speed leaderboard? [Y/n, Enter = upload, v = view the full JSON]: ")).strip().lower()
                if ans != "v":
                    break
                show_json()
                print("", flush=True)
        except (EOFError, KeyboardInterrupt):
            print(T("\n已取消上传，本次测速成绩仅保留在本地。", "\nUpload cancelled; the result stays on this machine."), file=sys.stderr)
            return 0
        if ans and ans not in ("y", "yes"):
            print(T("已取消上传，本次测速成绩仅保留在本地。", "Upload cancelled; the result stays on this machine."), file=sys.stderr)
            if saved_path:
                print(T(f"  （已保存到 {saved_path}，改主意了可运行 {command_name()} --resubmit 上传）",
                        f"  (saved to {saved_path}; to upload it later, run {command_name()} --resubmit)"), file=sys.stderr)
            return 0

    code = upload_payload(payload, args.submit_url, args.stats_url, saved_path)
    if code == 0 and interactive and os.environ.get("LLM_SPEEDTEST_COMMAND"):
        print(T(f"\n💡 想再测一次，直接输入：{command_name()}", f"\n💡 To benchmark again, just type: {command_name()}"), file=sys.stderr)
    return code


def upload_payload(
    payload: Dict[str, Any],
    submit_url: str,
    stats_url: Optional[str],
    saved_path: Optional[str] = None,
    retry_flags: str = "",
) -> int:
    """Upload a finished payload, then show the ranking card. Shared by normal runs and --resubmit."""
    print(T("\n▸ 正在将实测成绩刻入 itbanana.com 速度天梯图...", "\n▸ Uploading the result to the itbanana.com speed leaderboard..."), file=sys.stderr)
    retry_hint = (
        T(f"\n  成绩已保存在 {saved_path}，下次运行时会提醒你补传，也可以运行：{command_name()} --resubmit{retry_flags}",
          f"\n  The result is saved in {saved_path}; you will be reminded next time, or run: {command_name()} --resubmit{retry_flags}")
        if saved_path else ""
    )
    try:
        resp = http_json(submit_url, payload=payload, timeout=30.0)
    except urllib.error.HTTPError as e:
        detail = server_error_text(e.read())
        if e.code in (429, 500, 502, 503, 504):
            mark_retry(saved_path, submit_url, bool(retry_flags))
        else:
            clear_retry(saved_path)   # 服务端明确拒收，再传也一样
        print(_c(T(f"\n✗ 上传失败（HTTP {e.code}）：{detail}", f"\n✗ Upload failed (HTTP {e.code}): {detail}"), "1;31") + (retry_hint if e.code in (429, 500, 502, 503, 504) else ""), file=sys.stderr)
        return 1
    except Exception as e:
        mark_retry(saved_path, submit_url, bool(retry_flags))
        print(_c(T(f"\n✗ 上传失败：{e}", f"\n✗ Upload failed: {e}"), "1;31") + retry_hint, file=sys.stderr)
        return 1

    mark_uploaded(saved_path)

    stats: Optional[Dict[str, Any]] = None
    hw = payload.get("hardware") or {}
    hw_id = hw.get("hw_id")
    model_id = (payload.get("model") or {}).get("model_id")
    if hw_id and model_id and stats_url:
        try:
            q = urllib.parse.urlencode({"hw_id": hw_id, "model_id": model_id, "gpu_count": hw.get("gpu_count") or 1})
            stats = http_json(f"{stats_url}?{q}", timeout=5.0)
        except Exception:
            pass

    print_upload_ceremony(payload, resp, stats=stats)
    return 0


def resubmit(
    target: str,
    submit_url: str,
    stats_url: Optional[str],
    dry_run: bool = False,
    anonymous: bool = False,
) -> int:
    """Re-upload a saved result. The file's content is never changed; dry_run only prints what would be sent."""
    path = find_latest_pending() if target == "latest" else os.path.expanduser(target)
    if not path or not os.path.isfile(path):
        print(_c(T("✗ 没有找到待上传的成绩文件。", "✗ No saved result waiting for upload."), "1;31")
              + T(f"（保存目录：{get_results_dir()}）", f" (results folder: {get_results_dir()})"), file=sys.stderr)
        return 1
    try:
        with open(path, "r", encoding="utf-8") as f:
            payload = json.load(f)
    except (OSError, ValueError) as e:
        print(_c(T(f"✗ 读取成绩文件失败：{e}", f"✗ Could not read the result file: {e}"), "1;31"), file=sys.stderr)
        return 1
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        print(_c(T("✗ 这不是 llm-speedtest 保存的成绩文件。", "✗ This is not a result file saved by llm-speedtest."), "1;31"), file=sys.stderr)
        return 1
    if anonymous:
        payload.pop("client_id", None)
    if dry_run:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        print(_c(T(f"✓ 试运行：以上是 {path} 将要上传的内容，未上传任何数据（去掉 --dry-run 才会上传）。",
                   f"✓ Dry run: the JSON above is what {path} would upload. Nothing was uploaded (remove --dry-run to upload)."), "32"),
              file=sys.stderr)
        return 0
    print(f"▸ {T('重新上传', 'Re-uploading')} {path}", file=sys.stderr)
    return upload_payload(payload, submit_url, stats_url, saved_path=path,
                          retry_flags=" --anonymous" if anonymous else "")


def cli(argv: Optional[List[str]] = None) -> int:
    """Entry point: run main() and turn unexpected errors into short Chinese hints instead of tracebacks."""
    debug = os.environ.get("LLM_SPEEDTEST_DEBUG", "").strip() not in ("", "0", "false")
    try:
        return main(argv)
    except KeyboardInterrupt:
        print(_c(T("\n已中断测速（Ctrl+C），本次未上传任何数据。", "\nBenchmark interrupted (Ctrl+C); nothing was uploaded."), "33"), file=sys.stderr)
        return 130
    except TimingInvalidError as e:
        print(_c(f"\n✗ {e}", "1;31"), file=sys.stderr)
        return 1
    except urllib.error.HTTPError as e:
        if debug:
            raise
        try:
            detail = e.read().decode("utf-8", errors="ignore").strip()
        except Exception:
            detail = ""
        detail = re.sub(r"\s+", " ", detail)[:300]
        print(
            _c(T(f"\n✗ 推理服务返回错误 HTTP {e.code}{('：' + detail) if detail else ''}",
                 f"\n✗ The inference server returned HTTP {e.code}{(': ' + detail) if detail else ''}"), "1;31")
            + T("\n  请确认模型已正确加载、上下文上限足够，或查看推理服务自身的日志。",
                "\n  Make sure the model is loaded and the context limit is large enough, or check the server's own logs."),
            file=sys.stderr,
        )
        return 1
    except (urllib.error.URLError, ConnectionError, TimeoutError, socket.timeout) as e:
        if debug:
            raise
        reason = getattr(e, "reason", None) or e
        print(
            _c(T(f"\n✗ 连接推理服务失败或请求超时：{reason}", f"\n✗ Could not reach the inference server or the request timed out: {reason}"), "1;31")
            + T("\n  请确认推理服务仍在运行；长上下文档位耗时较久，显存/内存不足时服务也可能中途退出。",
                "\n  Make sure the server is still running; long-context tiers take a while, and the server may exit when VRAM / RAM runs out."),
            file=sys.stderr,
        )
        return 1
    except Exception as e:
        if debug:
            raise
        print(
            _c(T(f"\n✗ 出现意外错误：{type(e).__name__}: {e}", f"\n✗ Unexpected error: {type(e).__name__}: {e}"), "1;31")
            + T("\n  如需反馈，请设置环境变量 LLM_SPEEDTEST_DEBUG=1 重新运行以获取完整报错信息。",
                "\n  To report it, re-run with the environment variable LLM_SPEEDTEST_DEBUG=1 for the full traceback."),
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(cli())
