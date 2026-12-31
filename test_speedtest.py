#!/usr/bin/env python3
"""Unit & end-to-end mock server tests for llm-speedtest."""

import argparse
import contextlib
import http.server
import io
import json
import os
import re
import shutil
import struct
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from typing import Any, Dict, List, Tuple
from unittest import mock

# 测试不访问天梯图服务器，只用内置的识别规则
os.environ["LLM_SPEEDTEST_PROBE_RULES"] = "builtin"
# 测试默认按中文界面断言文案；英文界面另有专门的测试
os.environ["LLM_SPEEDTEST_LANG"] = "zh"
# 测试不写真实的配置目录（client_id、测法更新提示的已读标记都放在这里）
import tempfile as _tempfile
_TEST_CONFIG_DIR = _tempfile.mkdtemp(prefix="llm-speedtest-test-")
os.environ.setdefault("LLM_SPEEDTEST_CLIENT_ID_FILE", os.path.join(_TEST_CONFIG_DIR, "client_id"))

import speedtest


class MappingTests(unittest.TestCase):
    def test_map_gpu_id_modded_and_standard(self):
        self.assertEqual(speedtest.map_gpu_id("NVIDIA GeForce RTX 4090", 48), "rtx4090-48")
        self.assertEqual(speedtest.map_gpu_id("NVIDIA GeForce RTX 4090", 24), "rtx4090")
        self.assertEqual(speedtest.map_gpu_id("NVIDIA GeForce RTX 4080 SUPER", 32), "rtx4080s-32")
        self.assertEqual(speedtest.map_gpu_id("NVIDIA GeForce RTX 4080 SUPER", 16), "rtx4080s")
        self.assertEqual(speedtest.map_gpu_id("NVIDIA GeForce RTX 3080", 20), "rtx3080-20")
        self.assertEqual(speedtest.map_gpu_id("NVIDIA GeForce RTX 2080 Ti", 22), "rtx2080ti-22")
        self.assertEqual(speedtest.map_gpu_id("Tesla V100-SXM2-32GB", 32), "v100-32")
        self.assertEqual(speedtest.map_gpu_id("Tesla V100-PCIE-16GB", 16), "v100-16")
        self.assertEqual(speedtest.map_gpu_id("Tesla T10", 16), "t10")
        self.assertEqual(speedtest.map_gpu_id("NVIDIA Tesla T10", None), "t10")
        self.assertIsNone(speedtest.map_gpu_id("NVIDIA T1000 8GB", 8))
        self.assertIsNone(speedtest.map_gpu_id("Tesla T10", 24))
        self.assertEqual(speedtest.map_gpu_id("AMD Radeon RX 7900 XTX", 24), "rx7900xtx")
        self.assertEqual(speedtest.map_gpu_id("AMD Radeon AI PRO R9700", 32), "r9700")
        self.assertEqual(speedtest.map_gpu_id("Intel Arc Pro B70 Graphics", 32), "arcprob70")
        self.assertEqual(speedtest.map_gpu_id("Intel(R) Arc(TM) Pro B65 Graphics", 32), "arcprob65")
        self.assertEqual(speedtest.map_gpu_id("Intel Arc Pro B60 Graphics", 24), "arcprob60")
        self.assertEqual(speedtest.map_gpu_id("NVIDIA RTX PRO 5000 Blackwell", 72), "rtxpro5000-72")
        self.assertEqual(speedtest.map_gpu_id("NVIDIA RTX PRO 5000 Blackwell", 48), "rtxpro5000")
        self.assertEqual(speedtest.map_gpu_id("NVIDIA RTX PRO 6000 Blackwell Workstation Edition", 95), "rtxpro6000")
        self.assertEqual(speedtest.map_gpu_id("NVIDIA RTX PRO 6000D", 84), "rtxpro6000d")
        self.assertEqual(speedtest.map_gpu_id("NVIDIA RTX PRO 5500 Blackwell", 84), "rtxpro5500")
        self.assertEqual(speedtest.map_gpu_id("NVIDIA RTX PRO 5500 Blackwell", None), "rtxpro5500")
        self.assertEqual(speedtest.map_gpu_id("NVIDIA RTX PRO 6000D", None), "rtxpro6000d")
        self.assertEqual(speedtest.map_gpu_id("NVIDIA RTX PRO 6000 Blackwell", 82), "rtxpro6000d")
        self.assertEqual(speedtest.map_gpu_id("NVIDIA GeForce RTX 5060 Ti", 16), "rtx5060ti16")
        self.assertEqual(speedtest.map_gpu_id("NVIDIA GeForce RTX 5060 Ti", 8), "rtx5060ti8")
        self.assertEqual(speedtest.map_gpu_id("NVIDIA GeForce RTX 5060", 8), "rtx5060")

    def test_map_apple_id(self):
        self.assertEqual(speedtest.map_apple_id("Apple M5 Ultra", 80), "m5ultra")
        self.assertEqual(speedtest.map_apple_id("Apple M5 Ultra", 64), "m5ultra64")
        self.assertEqual(speedtest.map_apple_id("Apple M5 Max", 40), "m5max40")
        self.assertEqual(speedtest.map_apple_id("Apple M5 Max", 32), "m5max32")
        self.assertEqual(speedtest.map_apple_id("Apple M3 Ultra", 60), "m3ultra")

    def test_model_and_quant_inference(self):
        self.assertEqual(speedtest.map_model_id("Qwen3.8-Flash-Next-GSQ-RCO-IQ3_S"), "qwen38-flash-next")
        self.assertEqual(speedtest.infer_quant("Qwen3.8-Flash-Next-GSQ-RCO-IQ3_S"), "GSQ-RCO IQ3_S")
        self.assertEqual(speedtest.infer_quant("ISTA-DASLab-Qwen3.8-Flash-Next-IQ3_XXS.gguf"), "GSQ-RCO IQ3_XXS")
        self.assertEqual(speedtest.infer_quant("Qwen3.8-Flash-Next-UD-IQ3_XXS.gguf"), "UD-IQ3_XXS")
        self.assertEqual(speedtest.map_model_id("Qwen3.8-27B-Q4_K_M.gguf"), "qwen38-27b")
        self.assertEqual(speedtest.infer_quant("Qwen3.8-27B-Q4_K_M.gguf"), "Q4_K_M")
        self.assertEqual(speedtest.map_model_id("DeepSeek-V4.1-Flash-UD-IQ4_XS"), "ds-v41-flash")
        self.assertEqual(speedtest.infer_quant("DeepSeek-V4.1-Flash-UD-IQ4_XS"), "UD-IQ4_XS")
        self.assertEqual(speedtest.infer_quant("Qwen3.8-Flash-Next-NVFP4-DQ8"), "NVFP4-DQ8")
        self.assertEqual(speedtest.infer_quant("qwen3.8-flash-next-mxfp4_dq8"), "MXFP4-DQ8")
        self.assertEqual(speedtest.infer_quant("Qwen3.8-Flash-Next-NVFP4"), "NVFP4")
        self.assertEqual(speedtest.infer_quant("modelopt_fp4"), "NVFP4")
        self.assertIsNone(speedtest.infer_quant("unknown"))
        # 引擎报 unknown 等于没报：不能顶掉文件名识别，也不能跳过询问
        self.assertIsNone(speedtest.merge_quant(None, "unknown"))
        self.assertEqual(speedtest.merge_quant("NVFP4", "unknown"), "NVFP4")

    def test_strata_short_name_defaults_to_gsq_rco(self):
        # 读不到 /props 文件名（远程或服务不提供）时：Strata 官方短名补 GSQ-RCO；其它引擎、非官方量化保持原样
        with mock.patch.object(speedtest, "http_json", side_effect=Exception("no props")):
            q = speedtest.detect_server_quant
            self.assertEqual(q("http://127.0.0.1:8080/v1", "qwen3.8-flash-next-iq3_s", engine="strata"), "GSQ-RCO IQ3_S")
            self.assertEqual(q("http://127.0.0.1:8080/v1", "qwen3.8-flash-next-iq3_xxs", engine="Strata"), "GSQ-RCO IQ3_XXS")
            self.assertEqual(q("http://127.0.0.1:8080/v1", "iq2_xs", engine="strata"), "GSQ-RCO IQ2_XS")
            self.assertEqual(q("http://127.0.0.1:8080/v1", "qwen3.8-flash-next-iq3_s", engine="llamacpp"), "IQ3_S")
            self.assertEqual(q("http://127.0.0.1:8080/v1", "qwen3.8-flash-next-q4_k_m", engine="strata"), "Q4_K_M")
            self.assertEqual(q("http://127.0.0.1:8080/v1", "Qwen3.8-Flash-Next-UD-IQ3_XXS", engine="strata"), "UD-IQ3_XXS")
        # 读到了权重文件名：以文件名为准，Strata 里加载的非官方普通 IQ3_S 不补前缀
        with mock.patch.object(speedtest, "http_json", return_value={"model_path": "/m/Qwen3.8-Flash-Next-IQ3_S.gguf"}):
            self.assertEqual(speedtest.detect_server_quant("http://127.0.0.1:8080/v1", "iq3_s", engine="strata"), "IQ3_S")
        with mock.patch.object(speedtest, "http_json", return_value={"model_path": "/m/Qwen3.8-Flash-Next-GSQ-RCO-IQ3_S.gguf"}):
            self.assertEqual(speedtest.detect_server_quant("http://127.0.0.1:8080/v1", "iq3_s", engine="strata"), "GSQ-RCO IQ3_S")

    def test_local_only_endpoint_guard(self):
        self.assertTrue(speedtest.is_local_endpoint("http://127.0.0.1:8080/v1"))
        self.assertTrue(speedtest.is_local_endpoint("http://localhost:11434/v1"))
        self.assertTrue(speedtest.is_local_endpoint("http://[::1]:8080/v1"))
        self.assertFalse(speedtest.is_local_endpoint("http://192.168.1.50:8080/v1"))
        self.assertFalse(speedtest.is_local_endpoint("http://10.0.0.8:8000/v1"))
        self.assertFalse(speedtest.is_local_endpoint("http://gpu-box.local:8080/v1"))

        # Any LAN / remote endpoint MUST be rejected with exit code 2
        rc = speedtest.main(["--endpoint", "http://192.168.1.50:8080/v1", "--non-interactive", "--dry-run"])
        self.assertEqual(rc, 2)

        with self.assertRaises(ValueError):
            speedtest.resolve_endpoint("192.168.1.50:8080")

    def test_parse_human_note(self):
        n1 = speedtest.parse_human_note("DDR4 双通道 Strata 开MTP kv int8")
        self.assertEqual(n1["ram_type"], "DDR4")
        self.assertEqual(n1["ram_channels"], 2)
        self.assertEqual(n1["engine"], "strata")
        self.assertEqual(n1["mtp"], "true")
        self.assertEqual(n1["kv_cache"], "int8")

        n2 = speedtest.parse_human_note("DDR5 四通道 不开MTP llama.cpp Q4_K_M fp8 kv")
        self.assertEqual(n2["ram_type"], "DDR5")
        self.assertEqual(n2["ram_channels"], 4)
        self.assertEqual(n2["engine"], "llamacpp")
        self.assertEqual(n2["quant"], "Q4_K_M")
        self.assertEqual(n2["mtp"], "false")
        self.assertEqual(n2["kv_cache"], "fp8")

    def test_parse_human_note_kv_type_is_not_model_quant(self):
        # "kv q8_0" names the cache type; it must not overwrite the model's UD-Q4_K_M
        for note, kv in (("kv q8_0", "q8_0"), ("kv fp8", "fp8"), ("KV Cache: Q8_0", "q8_0"), ("fp8 kv", "fp8")):
            n = speedtest.parse_human_note(note)
            self.assertEqual(n.get("kv_cache"), kv, note)
            self.assertNotIn("quant", n, note)
        n = speedtest.parse_human_note("kv q8_0 量化 q4_k_m")
        self.assertEqual(n["kv_cache"], "q8_0")
        self.assertEqual(n["quant"], "Q4_K_M")
        self.assertEqual(speedtest.parse_human_note("q8_0").get("quant"), "Q8_0")

        args = argparse.Namespace(quant="UD-Q4_K_M", kv_cache=None)
        for attr in ("hw_id", "hw_raw", "hw_kind", "gpu_count", "vram_gb", "ram_gb", "ram_type",
                     "ram_channels", "target_os", "engine"):
            setattr(args, attr, None)
        speedtest._apply_parsed(args, {}, speedtest.parse_human_note("kv q8_0"))
        self.assertEqual(args.quant, "UD-Q4_K_M")
        self.assertEqual(args.kv_cache, "q8_0")

    def test_ctx_tiers_and_kv_cache_helpers(self):
        self.assertEqual(
            speedtest.parse_ctx_list("1k,32k,64k,128k,256k"),
            [1024, 32768, 65536, 131072, 262144],
        )
        self.assertEqual(speedtest.parse_ctx_list(None), [1024, 32768, 131072])
        self.assertEqual(speedtest.format_ctx_label(1024), "1k")
        self.assertEqual(speedtest.format_ctx_label(65536), "64k")
        self.assertEqual(speedtest.format_ctx_label(262144), "256k")
        # 贴近服务上限、分词偏差时实际输入偏离档位 4% 以上，仍应归入原档位（不显示成 [31399]）
        self.assertEqual(speedtest.format_ctx_label(31399), "32k")
        self.assertEqual(speedtest.format_ctx_label(30420), "32k")
        self.assertEqual(speedtest.format_ctx_label(48000), "48000")  # 不在任何档位 ±10% 内，不强行归档
        self.assertEqual(speedtest.effective_runs_for_ctx(1024, 3), 3)
        self.assertEqual(speedtest.effective_runs_for_ctx(32768, 3), 1)
        self.assertEqual([speedtest.effective_runs_for_ctx(c, 7, True) for c in (1024, 32768, 65536, 131072)], [7, 3, 1, 1])
        self.assertEqual(speedtest.effective_runs_for_ctx(65536, 3), 1)
        self.assertEqual(speedtest.effective_runs_for_ctx(262144, 3), 1)
        self.assertEqual(speedtest.normalize_kv_cache("FP16"), "f16")
        self.assertEqual(speedtest.normalize_kv_cache("int8"), "int8")
        self.assertEqual(speedtest.normalize_kv_cache("q8"), "q8_0")
        self.assertEqual(speedtest.normalize_kv_cache("q8_0/q4_0"), "q8_0/q4_0")
        # RAM snapping (e.g. 61GB usable Linux MemTotal -> 64GB physical)
        self.assertEqual(speedtest.snap_ram_gb(61), 64)
        self.assertEqual(speedtest.snap_ram_gb(31), 32)
        self.assertEqual(speedtest.snap_ram_gb(125), 128)
        self.assertEqual(speedtest.snap_ram_gb(48), 48)
        # 256k tier on a 256k (262144) server trims slightly instead of skipping
        self.assertEqual(speedtest.effective_ctx_target(262144, 256, 262144), 262144 - 384)
        self.assertIsNone(speedtest.effective_ctx_target(262144, 256, 131072))
        # ANSI escape sequences from arrow/delete keys are stripped from public notes
        self.assertEqual(speedtest.clean_public_text("测试 \x1b[D\x1b[3~ beta", 120), "测试 beta")

    def test_parse_linux_non_nvidia_gpus(self):
        rocm = [
            "device,Card Series,Card Model,Card Vendor,Card SKU",
            "card0,AMD Radeon AI PRO R9700,0x7550,Advanced Micro Devices,D70201",
        ]
        gpus = speedtest.parse_linux_non_nvidia_gpus(rocm, [], [], [], [34342961152])
        self.assertEqual(len(gpus), 1)
        self.assertEqual(gpus[0][0], "AMD Radeon AI PRO R9700")
        self.assertEqual(gpus[0][1], 32)
        self.assertEqual(speedtest.map_gpu_id(*gpus[0]), "r9700")

        pci = [
            "03:00.0 VGA compatible controller: Advanced Micro Devices, Inc. [AMD/ATI] Navi 48 [Radeon RX 9070/9070 XT] (rev c0)"
        ]
        gpus_pci = speedtest.parse_linux_non_nvidia_gpus([], [], [], pci, [34359738368])
        self.assertEqual(len(gpus_pci), 1)
        self.assertEqual(speedtest.map_gpu_id(*gpus_pci[0]), "r9700")

    def test_endpoint_candidates_local_inputs(self):
        # Bare port number -> 127.0.0.1:<port>
        self.assertEqual(speedtest.endpoint_candidates("8080"), ["http://127.0.0.1:8080/v1", "http://127.0.0.1:8080"])
        self.assertEqual(speedtest.endpoint_candidates(":11434"), ["http://127.0.0.1:11434/v1", "http://127.0.0.1:11434"])

        # localhost:port without scheme or /v1
        c2 = speedtest.endpoint_candidates("localhost:11434")
        self.assertEqual(c2, ["http://localhost:11434/v1", "http://localhost:11434"])

        # Full chat/completions URL pasted from another app
        c3 = speedtest.endpoint_candidates("http://127.0.0.1:9000/v1/chat/completions")
        self.assertEqual(c3, ["http://127.0.0.1:9000/v1"])

    def test_prompt_launch_mode(self):
        with mock.patch("builtins.input", return_value=""):
            self.assertEqual(speedtest.prompt_launch_mode(), "cli")
        with mock.patch("builtins.input", return_value="1"):
            self.assertEqual(speedtest.prompt_launch_mode(), "cli")
        with mock.patch("builtins.input", return_value="2"):
            self.assertEqual(speedtest.prompt_launch_mode(), "ui")
        with mock.patch("builtins.input", return_value="ui"):
            self.assertEqual(speedtest.prompt_launch_mode(), "ui")
        with mock.patch("builtins.input", return_value="q"):
            self.assertEqual(speedtest.prompt_launch_mode(), "quit")

    def test_webui_entry_hidden(self):
        # 启动选单暂时关闭，--ui 仍可手动使用但不出现在帮助里
        self.assertFalse(speedtest.SHOW_LAUNCH_MENU)
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf), self.assertRaises(SystemExit):
            speedtest.parse_args(["--help"])
        self.assertIn("--cli", buf.getvalue())
        self.assertNotIn("--ui", buf.getvalue())
        self.assertTrue(speedtest.parse_args(["--ui"]).ui)

    def test_welcome_banner_box_alignment(self):
        buf = io.StringIO()
        with mock.patch("sys.stderr", buf):
            speedtest.print_welcome_banner()
        lines = [ln for ln in buf.getvalue().splitlines() if ln.strip()]
        self.assertGreaterEqual(len(lines), 8)
        widths = [speedtest._display_width(ln) for ln in lines]
        self.assertEqual(len(set(widths)), 1)
        self.assertLessEqual(widths[0], 80)
        self.assertIn("ITBANANA.COM", buf.getvalue())
        self.assertIn("https://itbanana.com/llm-speed", buf.getvalue())

    def test_persistent_anonymous_client_id(self):
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            cid_path = os.path.join(td, "nested", "client_id")
            with mock.patch.dict(os.environ, {"LLM_SPEEDTEST_CLIENT_ID_FILE": cid_path}):
                cid1 = speedtest.get_or_create_client_id()
                self.assertIsNotNone(speedtest.clean_client_id(cid1))
                self.assertTrue(os.path.isfile(cid_path))
                cid2 = speedtest.get_or_create_client_id()
                self.assertEqual(cid1, cid2)

                # Corrupted file should regenerate cleanly
                with open(cid_path, "w", encoding="utf-8") as f:
                    f.write("not valid!!\n")
                cid3 = speedtest.get_or_create_client_id()
                self.assertIsNotNone(speedtest.clean_client_id(cid3))
                self.assertNotEqual(cid3, "not valid!!")

    def test_terminal_cards_never_overflow_border(self):
        payload = {
            "hardware": {
                "hw_raw": "AMD Radeon AI PRO R9700",
                "gpu_count": 1,
                "ram_gb": 64,
                "vram_gb": 32,
                "os": "linux",
            },
            "software": {"engine": "llama.cpp", "kv_cache": ""},
            "model": {"model_raw": "qwen3.8-flash-next-iq3_s", "quant": "IQ3_S"},
            "nickname": "一凡",
            "results": [
                {"ctx_prompt": 1024, "tg_tps": 118.7, "pp_tps": 915.0, "ttft_ms": 851.7, "runs": 3, "source": "timings"},
                {"ctx_prompt": 262144, "tg_tps": 88.1, "pp_tps": 2955.2, "ttft_ms": 88587.2, "runs": 3, "source": "timings"},
            ],
        }
        resp = {
            "record_id": 11,
            "total_samples": 15,
            "total_contributors": 3,
            "ranking": {
                "same_hw_rank": 1,
                "same_hw_total": 3,
                "same_hw_median": 114.6,
                "vs_median_pct": 4,
                "same_model_rank": 1,
                "same_model_total": 3,
                "gap_to_first": 0.0,
            },
        }
        stats = {"group": {"tg_min": 93.5, "tg_max": 114.6, "tg_median": 94.9, "contributors": 3}}

        buf = io.StringIO()
        with mock.patch("sys.stderr", buf):
            speedtest.print_upload_ceremony(payload, resp, stats)
        lines = [ln for ln in buf.getvalue().splitlines() if ln.strip()]
        border_widths = [
            speedtest._display_width(ln)
            for ln in lines
            if ln.startswith(("╔", "║", "╠", "╟", "╚"))
        ]
        self.assertTrue(border_widths)
        self.assertEqual(len(set(border_widths)), 1)
        box_w = border_widths[0]
        for ln in lines:
            self.assertLessEqual(speedtest._display_width(ln), box_w)

        buf2 = io.StringIO()
        with mock.patch("sys.stderr", buf2):
            speedtest.print_summary(payload)
        sum_lines = [ln for ln in buf2.getvalue().splitlines() if ln.strip()]
        top_w = speedtest._display_width(sum_lines[0])
        bot_w = speedtest._display_width(sum_lines[-1])
        self.assertEqual(top_w, bot_w)
        for ln in sum_lines[1:-1]:
            self.assertLess(speedtest._display_width(ln), top_w)

    def test_ceremony_ranking_edge_cases(self):
        base_payload = {
            "hardware": {"hw_raw": "NVIDIA GeForce RTX 5070 Ti", "gpu_count": 1, "ram_gb": 64, "ram_type": "DDR4"},
            "software": {"kv_cache": None},
            "model": {"model_raw": "iq3_s", "quant": "IQ3_S"},
            "results": [{"ctx_prompt": 1024, "tg_tps": 65.6, "pp_tps": 658.0, "ttft_ms": 1584.9, "runs": 3}],
        }

        def _render(ranking, stats=None):
            buf = io.StringIO()
            resp = {"record_id": 56, "total_samples": 59, "total_contributors": 5, "ranking": ranking}
            with mock.patch("sys.stderr", buf):
                speedtest.print_upload_ceremony(base_payload, resp, stats)
            return buf.getvalue()

        # 1. Rank 1/1 with gap > 0 (own historical record is faster): must NOT claim king or "距同配置第一"
        out_not_pb = _render(
            {
                "same_hw_rank": 1,
                "same_hw_total": 1,
                "same_hw_median": 71.6,
                "vs_median_pct": -8,
                "same_model_rank": 5,
                "same_model_total": 5,
                "gap_to_first": 6.0,
            },
            stats={"group": {"tg_min": 71.6, "tg_max": 71.6, "tg_median": 71.6, "contributors": 1}},
        )
        self.assertNotIn("新王登基", out_not_pb)
        self.assertNotIn("距同配置第一", out_not_pb)
        self.assertNotIn("较同配置中位", out_not_pb)
        self.assertIn("本次较个人历史最佳低 6 tok/s", out_not_pb)
        self.assertIn("参考基准：71.6 tok/s", out_not_pb)
        self.assertNotIn("71.6–71.6", out_not_pb)
        # Duplicate model_raw / quant should not render as "iq3_s · IQ3_S"
        self.assertNotIn("iq3_s · IQ3_S", out_not_pb)

        # 2. Sole pioneer (1/1, gap == 0): pioneer banner, not king
        out_pioneer = _render({
            "same_hw_rank": 1,
            "same_hw_total": 1,
            "same_hw_median": 65.6,
            "vs_median_pct": 0,
            "same_model_rank": 3,
            "same_model_total": 5,
            "gap_to_first": 0.0,
        })
        self.assertIn("首位开荒", out_pioneer)
        self.assertNotIn("新王登基", out_pioneer)
        self.assertIn("同配置首个基准", out_pioneer)

        # 3. True king (1/3, gap == 0)
        out_king = _render({
            "same_hw_rank": 1,
            "same_hw_total": 3,
            "same_hw_median": 60.0,
            "vs_median_pct": 9,
            "same_model_rank": 2,
            "same_model_total": 5,
            "gap_to_first": 0.0,
        })
        self.assertIn("新王登基", out_king)
        self.assertIn("较同配置中位 60.0 tok/s +9%", out_king)
        self.assertIn("当前同配置榜首", out_king)

        # 4. Non-first rank (2/4, gap > 0): gap must appear on same-hw line, NOT same-model line
        out_runner = _render({
            "same_hw_rank": 2,
            "same_hw_total": 4,
            "same_hw_median": 68.0,
            "vs_median_pct": -4,
            "same_model_rank": 4,
            "same_model_total": 10,
            "gap_to_first": 4.5,
        })
        self.assertNotIn("新王登基", out_runner)
        same_hw_line = next(ln for ln in out_runner.splitlines() if "★ 同配置同模型速度排名" in ln)
        same_model_line = next(ln for ln in out_runner.splitlines() if "★ 同模型速度排名" in ln)
        self.assertIn("距同配置第一仅差 4.5 tok/s", same_hw_line)
        self.assertNotIn("距同配置第一", same_model_line)

    def test_ceremony_personal_best_api(self):
        """New backend: ranks by personal best and sends is_personal_best / vs_personal_best."""
        base_payload = {
            "hardware": {"hw_raw": "NVIDIA GeForce RTX 5070 Ti", "gpu_count": 1, "ram_gb": 64, "ram_type": "DDR4"},
            "software": {"kv_cache": None},
            "model": {"model_raw": "iq3_s", "quant": "IQ3_S"},
            "results": [{"ctx_prompt": 1024, "tg_tps": 65.6, "pp_tps": 658.0, "ttft_ms": 1584.9, "runs": 3}],
        }

        def _render(ranking, record_id=56):
            buf = io.StringIO()
            resp = {"record_id": record_id, "total_samples": 59, "total_contributors": 5, "ranking": ranking}
            with mock.patch("sys.stderr", buf):
                speedtest.print_upload_ceremony(base_payload, resp, None)
            return buf.getvalue()

        common = {"same_model_rank": 1, "same_model_total": 3, "gap_to_first": 0}

        # 1. Sole config, slower than own best (the reported 71.6 → 65.6 case): no pioneer banner
        out = _render({**common, "same_hw_rank": 1, "same_hw_total": 1, "same_hw_best": 71.6,
                       "same_hw_median": 71.6, "vs_median_pct": 0, "submitted_tg": 65.6,
                       "personal_best": 71.6, "personal_best_tg": 71.6, "is_personal_best": False,
                       "vs_personal_best": -6, "personal_best_record_id": 40,
                       "ladder_url": "https://itbanana.com/llm-speed?highlight=40"})
        self.assertNotIn("首位开荒", out)
        self.assertNotIn("同配置首个基准", out)
        self.assertNotIn("新王登基", out)
        self.assertIn("本次较个人历史最佳低 6 tok/s（最佳 71.6 tok/s），未刷新纪录", out)
        self.assertIn("查看本次成绩 #56（天梯展示你的个人最佳 #40）", out)

        # 2. Already #1 of several, slower run: no king banner, median phrased as personal best
        out = _render({**common, "same_hw_rank": 1, "same_hw_total": 2, "same_hw_best": 80,
                       "same_hw_median": 77.5, "vs_median_pct": 3, "submitted_tg": 78,
                       "personal_best": 80, "is_personal_best": False, "vs_personal_best": -2,
                       "personal_best_record_id": 3})
        self.assertNotIn("新王登基", out)
        self.assertNotIn("当前同配置榜首", out)
        self.assertIn("个人最佳较同配置中位 77.5 tok/s +3%", out)
        self.assertIn("本次较个人历史最佳低 2 tok/s", out)

        # 3. Runner-up, slower than own best: shows both the gap to first and the personal-best gap
        out = _render({**common, "same_hw_rank": 2, "same_hw_total": 2, "same_hw_best": 80,
                       "same_hw_median": 77.5, "vs_median_pct": -3, "gap_to_first": 5,
                       "submitted_tg": 70, "personal_best": 75, "is_personal_best": False,
                       "vs_personal_best": -5, "personal_best_record_id": 4})
        lines = out.splitlines()
        i = next(k for k, ln in enumerate(lines) if "★ 同配置同模型速度排名" in ln)
        block = lines[i]
        for ln in lines[i + 1:]:  # 过长时在卡片内折行，续行以 5 个空格缩进
            if not ln.startswith("     "):
                break
            block += ln.strip()
        self.assertIn("距同配置第一仅差 5 tok/s", block)
        self.assertIn("本次较个人历史最佳低 5 tok/s（最佳 75 tok/s）", block)

        # 4. New personal best that is #1 among several: king banner, no "未刷新"
        out = _render({**common, "same_hw_rank": 1, "same_hw_total": 2, "same_hw_best": 80,
                       "same_hw_median": 75.8, "vs_median_pct": 6, "submitted_tg": 80,
                       "personal_best": 80, "is_personal_best": True, "vs_personal_best": 0,
                       "personal_best_record_id": 56})
        self.assertIn("新王登基", out)
        self.assertIn("较同配置中位 75.8 tok/s +6%", out)
        self.assertNotIn("个人最佳较", out)
        self.assertNotIn("未刷新纪录", out)
        self.assertIn("高亮我的成绩：", out)

        # 5. First-ever upload on a config: pioneer banner
        out = _render({**common, "same_hw_rank": 1, "same_hw_total": 1, "same_hw_best": 65.6,
                       "same_hw_median": 65.6, "vs_median_pct": 0, "submitted_tg": 65.6,
                       "personal_best": 65.6, "is_personal_best": True, "vs_personal_best": 0,
                       "personal_best_record_id": 56})
        self.assertIn("首位开荒", out)
        self.assertIn("同配置首个基准", out)

        # 6. Box borders stay aligned with the longer not-PB line
        widths = {speedtest._display_width(ln) for ln in _render({**common, "same_hw_rank": 2, "same_hw_total": 9,
                  "same_hw_median": 77.5, "vs_median_pct": -3, "gap_to_first": 5, "submitted_tg": 70,
                  "personal_best": 75, "is_personal_best": False, "vs_personal_best": -5,
                  "personal_best_record_id": 4}).splitlines() if ln.startswith(("╔", "║", "╠", "╟", "╚"))}
        self.assertEqual(len(widths), 1)

    def test_ui_celebration_handles_personal_best_fields(self):
        import ui
        html = ui._render_html("tok", "https://example.com/submit")
        self.assertIn("is_personal_best", html)
        self.assertIn("vs_personal_best", html)
        self.assertIn("personal_best_record_id", html)
        self.assertIn("与个人最佳 #", html)

    def test_ui_run_button_locked_while_detecting(self):
        import ui
        html = ui._render_html("tok", "https://example.com/submit")
        # 首屏即为加载态，/api/init 返回前不可点击
        self.assertRegex(html, r'<button id="btn-run"[^>]*\bdisabled\b[^>]*aria-busy="true"')
        self.assertIn("正在识别本机硬件与推理服务", html)
        self.assertIn("function setDetecting(", html)
        self.assertIn("if (detecting || running) return;", html)

    def test_ui_dial_is_always_visible_and_missing_fields_are_listed_inline(self):
        import ui
        for lang in ("zh", "en"):
            html = ui.render_page("tok", "https://example.com/submit", lang, {}, [])
            self.assertIn('<div id="dial">', html)
            self.assertLess(html.index('id="dial"'), html.index('id="settings"'))
            self.assertNotIn("alert(", html)
            # 只剩「耗时较长的档位要不要继续」还用系统弹窗
            self.assertEqual(html.count("confirm("), 1)
            # datalist 会按已填的值过滤，点开看不到别的量化
            self.assertNotIn("<datalist", html)
            for field in ("local-endpoint", "mtp-chips", "quant-input", "lb-model-select"):
                self.assertIn(f"id: '{field}'", html)
                self.assertIn(f'id="{field}"', html)

    def test_cpu_name_cleanup_and_ram_type_detection(self):
        self.assertEqual(
            speedtest.clean_cpu_name("AMD Ryzen 9 9950X 16-Core Processor"),
            "AMD Ryzen 9 9950X",
        )
        self.assertEqual(
            speedtest.clean_cpu_name("13th Gen Intel(R) Core(TM) i9-13900K"),
            "Intel Core i9-13900K",
        )
        self.assertEqual(
            speedtest.clean_cpu_name("Intel(R) Xeon(R) Gold 6430 CPU @ 2.10GHz"),
            "Intel Xeon Gold 6430",
        )
        self.assertEqual(
            speedtest.clean_cpu_name("AMD Ryzen 7 7840HS w/ Radeon 780M Graphics"),
            "AMD Ryzen 7 7840HS",
        )
        self.assertEqual(speedtest.clean_cpu_name("Apple M4 Max"), "Apple M4 Max")

        # SMBIOS memory type codes
        self.assertEqual(speedtest.parse_smbios_memory_type(26), "DDR4")
        self.assertEqual(speedtest.parse_smbios_memory_type(34), "DDR5")
        self.assertEqual(speedtest.parse_smbios_memory_type(35), "LPDDR5")
        self.assertEqual(speedtest.parse_smbios_memory_type(36), "LPDDR5X")
        self.assertEqual(speedtest.parse_smbios_memory_type(0, 0, 6000), "DDR5")
        self.assertEqual(speedtest.parse_smbios_memory_type(0, 0, 3200), "DDR4")

        # High-confidence CPU -> DDR inference
        self.assertEqual(speedtest.infer_ram_type_from_cpu("AMD Ryzen 9 9950X"), "DDR5")
        self.assertEqual(speedtest.infer_ram_type_from_cpu("AMD EPYC 9654"), "DDR5")
        self.assertEqual(speedtest.infer_ram_type_from_cpu("Intel Core Ultra 9 285K"), "DDR5")
        self.assertEqual(speedtest.infer_ram_type_from_cpu("AMD Ryzen 9 5950X"), "DDR4")
        self.assertEqual(speedtest.infer_ram_type_from_cpu("AMD EPYC 7763"), "DDR4")
        self.assertEqual(speedtest.infer_ram_type_from_cpu("Intel Core i9-10900K"), "DDR4")
        # Intel 12/13/14th Gen supports both DDR4 & DDR5 -> must stay None
        self.assertIsNone(speedtest.infer_ram_type_from_cpu("Intel Core i9-13900K"))
        self.assertIsNone(speedtest.infer_ram_type_from_cpu("Intel Core i7-14700K"))

        # dmidecode parsing
        dmi = "Memory Device\n\tSize: 32 GB\n\tType: DDR5\n\tSpeed: 6000 MT/s\n"
        self.assertEqual(speedtest._parse_dmidecode_ram_type(dmi), "DDR5")

        # Windows SMBIOS mock
        with mock.patch.object(speedtest, "run_cmd", return_value="34|0|6000|6000\n34|0|6000|6000"):
            self.assertEqual(speedtest.detect_ram_type("windows", "Intel Core i9-13900K"), "DDR5")
        # Linux non-root fallback to CPU platform
        with mock.patch.object(speedtest, "run_cmd", return_value=""):
            self.assertEqual(speedtest.detect_ram_type("linux", "AMD Ryzen 9 9950X"), "DDR5")
            self.assertIsNone(speedtest.detect_ram_type("linux", "Intel Core i9-13900K"))


class EndToEndMockTests(unittest.TestCase):
    def setUp(self):
        import os
        import tempfile

        self._tmp_dir = tempfile.TemporaryDirectory()
        self._cid_env = mock.patch.dict(
            os.environ,
            {"LLM_SPEEDTEST_CLIENT_ID_FILE": os.path.join(self._tmp_dir.name, "client_id")},
        )
        self._cid_env.start()
        self.uploaded: List[Dict[str, Any]] = []
        self.user_agents: List[str] = []
        uploaded_ref = self.uploaded
        ua_ref = self.user_agents

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                if self.path == "/props":
                    self._send_json(200, {"default_generation_settings": {"n_ctx": 270000}})
                elif self.path == "/v1/models":
                    self._send_json(200, {"data": [
                        {"id": "Qwen3.8-27B-Q4_K_M"},
                        {"id": "Qwen3.8-Flash-Next-GSQ-RCO-IQ3_S"},
                    ]})
                elif self.path.startswith("/api/llm-speedtest/stats"):
                    self._send_json(200, {
                        "ok": True,
                        "total_samples": 1,
                        "total_contributors": 1,
                        "group": {"contributors": 1, "tg_min": 170, "tg_median": 170, "tg_max": 170},
                    })
                else:
                    self._send_json(404, {"error": "not found"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                if self.path == "/v1/chat/completions":
                    prompt_len = max(1, round(len(body["messages"][0]["content"]) / speedtest.DEFAULT_CHARS_PER_TOKEN))
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    for i in range(20):
                        chunk = {"choices": [{"delta": {"content": f"tok{i} "}}]}
                        self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode("utf-8"))
                        self.wfile.flush()
                        time.sleep(0.002)
                    final = {
                        "choices": [],
                        "usage": {"prompt_tokens": prompt_len, "completion_tokens": 20},
                        "timings": {
                            "prompt_n": prompt_len,
                            "predicted_n": 20,
                            "prompt_per_second": 3800.0,
                            "predicted_per_second": 170.5,
                        },
                    }
                    self.wfile.write(f"data: {json.dumps(final)}\n\n".encode("utf-8"))
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                elif self.path == "/api/llm-speedtest/submit":
                    ua_ref.append(self.headers.get("User-Agent") or "")
                    uploaded_ref.append(body)
                    rec_id = len(uploaded_ref)
                    self._send_json(200, {
                        "ok": True,
                        "batch_id": "test-batch",
                        "record_id": rec_id,
                        "accepted": len(body["results"]),
                        "total_samples": rec_id,
                        "total_contributors": rec_id,
                        "results": [{"id": rec_id, "status": "approved"}],
                        "ranking": {
                            "model_id": body["model"].get("model_id"),
                            "record_id": rec_id,
                            "same_hw_rank": 1,
                            "same_hw_total": 1,
                            "overall_rank": 1,
                            "overall_total": 1,
                            "same_hw_median": 170.5,
                            "same_hw_best": 170.5,
                            "gap_to_first": 0,
                            "vs_median_pct": 0,
                            "ladder_url": f"https://itbanana.com/llm-speed?highlight={rec_id}",
                        },
                    })
                else:
                    self._send_json(404, {"error": "not found"})

            def _send_json(self, status, data):
                raw = json.dumps(data).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self._cid_env.stop()
        self._tmp_dir.cleanup()

    def test_local_requests_bypass_http_proxy(self):
        base = f"http://127.0.0.1:{self.port}"
        with mock.patch.dict("os.environ", {"http_proxy": "http://127.0.0.1:1", "ALL_PROXY": "http://127.0.0.1:1"}):
            ep, models = speedtest.resolve_endpoint(str(self.port))
            self.assertEqual(ep, f"{base}/v1")
            self.assertIn("Qwen3.8-Flash-Next-GSQ-RCO-IQ3_S", models)

    def test_interactive_api_key_prompt_on_401(self):
        # Mock discover_endpoint raising AuthRequiredError, then user enters API key directly
        with mock.patch.object(speedtest, "discover_endpoint", side_effect=speedtest.AuthRequiredError(f"http://127.0.0.1:{self.port}/v1", 401)), \
             mock.patch("builtins.input", side_effect=["--api-key sk-test", "1", ""]):
            rc = speedtest.main([
                "--ctx", "1k",
                "--gen-tokens", "20",
                "--runs", "1",
                "--no-warmup",
                "--interactive",
                "--dry-run",
            ])
        self.assertEqual(rc, 0)

    def test_end_to_end_benchmark_and_upload(self):
        base = f"http://127.0.0.1:{self.port}"
        rc = speedtest.main([
            "--endpoint", f"{base}/v1",
            "--model", "Qwen3.8-Flash-Next-GSQ-RCO-IQ3_S",
            "--hw-id", "rtx4090-48",
            "--hw-raw", "NVIDIA GeForce RTX 4090",
            "--gpu-count", "1",
            "--vram-gb", "48",
            "--ram-gb", "64",
            "--ram-type", "DDR4",
            "--ram-channels", "2",
            "--engine", "strata",
            "--kv-cache", "int8",
            "--mtp", "true",
            "--fit", "hybrid",
            "--name", "老曹",
            "--note", "Strata 0.2.15 + fa=on",
            "--ctx", "1k,32k,64k,128k,256k",
            "--gen-tokens", "20",
            "--runs", "1",
            "--no-warmup",
            "--yes",
            "--submit-url", f"{base}/api/llm-speedtest/submit",
            "--stats-url", f"{base}/api/llm-speedtest/stats",
        ])
        self.assertEqual(rc, 0)
        self.assertEqual(len(self.uploaded), 1)
        p = self.uploaded[0]
        self.assertEqual(p["schema_version"], 1)
        self.assertEqual(p["hardware"]["hw_id"], "rtx4090-48")
        self.assertEqual(p["software"]["kv_cache"], "int8")
        self.assertEqual(p["software"]["ctx_limit"], 270000)
        self.assertEqual(p["model"]["model_id"], "qwen38-flash-next")
        self.assertEqual(p["model"]["quant"], "GSQ-RCO IQ3_S")
        self.assertEqual(len(p["results"]), 5)
        self.assertEqual([speedtest.format_ctx_label(r["ctx_prompt"]) for r in p["results"]], ["1k", "32k", "64k", "128k", "256k"])
        self.assertEqual(p["results"][0]["tg_tps"], 170.5)
        self.assertEqual(p["results"][0]["source"], "timings")
        self.assertEqual(p["nickname"], "老曹")
        self.assertEqual(p["note"], "Strata 0.2.15 + fa=on")
        self.assertTrue(self.user_agents and self.user_agents[0].startswith("llm-speedtest/"))

    def test_interactive_wizard_flow_and_ceremony(self):
        base = f"http://127.0.0.1:{self.port}"
        # Pick model #2, skip the Strata MTP question (Enter), one optional note line with kv int8 + 开MTP,
        # nickname, tuning note, press Enter (default Y) to upload
        answers = iter(["2", "", "DDR4 双通道 开MTP kv int8", "老曹", "Strata 0.2.15 + fa=on", ""])
        err_buf = io.StringIO()
        with mock.patch("builtins.input", side_effect=lambda _prompt="": next(answers)), \
             mock.patch("sys.stderr", err_buf):
            rc = speedtest.main([
                "--endpoint", f"{base}/v1",
                "--hw-id", "rtx4090-48",
                "--hw-raw", "NVIDIA GeForce RTX 4090",
                "--vram-gb", "48",
                "--ram-gb", "64",
                "--ctx", "1k,64k",
                "--ctx-limit", "70000",
                "--gen-tokens", "20",
                "--runs", "2",
                "--no-warmup",
                "--interactive",
                "--submit-url", f"{base}/api/llm-speedtest/submit",
                "--stats-url", f"{base}/api/llm-speedtest/stats",
            ])
        self.assertEqual(rc, 0)
        self.assertEqual(len(self.uploaded), 1)
        p = self.uploaded[0]
        self.assertEqual(p["model"]["model_id"], "qwen38-flash-next")
        self.assertEqual(p["model"]["quant"], "GSQ-RCO IQ3_S")
        self.assertEqual(p["software"]["engine"], "strata")
        self.assertEqual(p["software"]["kv_cache"], "int8")
        self.assertEqual(p["software"]["mtp"], True)
        self.assertEqual(p["hardware"]["ram_type"], "DDR4")
        self.assertEqual(p["hardware"]["ram_channels"], 2)
        self.assertEqual(p["nickname"], "老曹")
        self.assertEqual(p["note"], "Strata 0.2.15 + fa=on")
        self.assertIsNotNone(speedtest.clean_client_id(p.get("client_id")))
        self.assertEqual(len(p["results"]), 2)
        err_text = err_buf.getvalue()
        self.assertIn("首位开荒", err_text)
        self.assertIn("同配置同模型速度排名", err_text)
        self.assertIn("同模型速度排名", err_text)
        self.assertNotRegex(err_text, "位实测用户|位贡献者|全站已汇聚|/ \\d+ 名")
        self.assertNotIn("同好", err_text)
        self.assertIn("实测编号 #1", err_text)
        self.assertIn("https://itbanana.com/llm-speed?highlight=1", err_text)

    def test_anonymous_and_custom_client_id_flags(self):
        base = f"http://127.0.0.1:{self.port}"
        rc1 = speedtest.main([
            "--endpoint", f"{base}/v1",
            "--model", "Qwen3.8-27B-Q4_K_M",
            "--hw-id", "rtx4090-48",
            "--hw-raw", "NVIDIA GeForce RTX 4090",
            "--ctx", "1k",
            "--gen-tokens", "20",
            "--runs", "1",
            "--no-warmup",
            "--non-interactive",
            "--yes",
            "--anonymous",
            "--submit-url", f"{base}/api/llm-speedtest/submit",
            "--stats-url", f"{base}/api/llm-speedtest/stats",
        ])
        self.assertEqual(rc1, 0)
        self.assertNotIn("client_id", self.uploaded[-1])

        custom_cid = "11111111-2222-4333-8444-555555555555"
        rc2 = speedtest.main([
            "--endpoint", f"{base}/v1",
            "--model", "Qwen3.8-27B-Q4_K_M",
            "--hw-id", "rtx4090-48",
            "--hw-raw", "NVIDIA GeForce RTX 4090",
            "--ctx", "1k",
            "--gen-tokens", "20",
            "--runs", "1",
            "--no-warmup",
            "--non-interactive",
            "--yes",
            "--client-id", custom_cid,
            "--submit-url", f"{base}/api/llm-speedtest/submit",
            "--stats-url", f"{base}/api/llm-speedtest/stats",
        ])
        self.assertEqual(rc2, 0)
        self.assertEqual(self.uploaded[-1].get("client_id"), custom_cid)

    def test_local_web_ui_end_to_end(self):
        import urllib.error
        import urllib.request
        import ui

        base = f"http://127.0.0.1:{self.port}"
        ui_srv, token = ui.create_ui_server(
            speedtest,
            submit_url=f"{base}/api/llm-speedtest/submit",
            stats_url=f"{base}/api/llm-speedtest/stats",
            port=0,
            gen_tokens_default=20,
            no_warmup=True,
        )
        ui_port = ui_srv.server_address[1]
        ui_base = f"http://127.0.0.1:{ui_port}"
        t = threading.Thread(target=ui_srv.serve_forever, daemon=True)
        t.start()
        try:
            # 1. GET / serves local-only HTML containing session token (no LAN/SSH tabs)
            with urllib.request.urlopen(f"{ui_base}/") as resp:
                html = resp.read().decode("utf-8")
                self.assertIn("llm-speedtest", html)
                self.assertIn(token, html)
                self.assertIn("anonymous-toggle", html)
                self.assertIn("同配置同模型速度排名", html)
                self.assertIn("同模型速度排名", html)
                self.assertNotIn("tab-lan", html)
                self.assertNotIn("api/ssh-detect", html)

            # 2. POST without token is rejected (403)
            bad_req = urllib.request.Request(
                f"{ui_base}/api/probe",
                data=json.dumps({"endpoint": base}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(bad_req)
            self.assertEqual(ctx.exception.code, 403)

            hdrs = {"X-Speedtest-Token": token}

            # 3. Probing a LAN/remote IP is rejected (400)
            with self.assertRaises(urllib.error.HTTPError) as ctx_lan:
                speedtest.http_json(f"{ui_base}/api/probe", payload={"endpoint": "192.168.1.50:8080"}, headers=hdrs)
            self.assertEqual(ctx_lan.exception.code, 400)

            # 4. Probe local mock inference server using bare port number
            probed = speedtest.http_json(f"{ui_base}/api/probe", payload={"endpoint": str(self.port)}, headers=hdrs)
            self.assertEqual(probed["endpoint"], f"{base}/v1")
            self.assertIn("Qwen3.8-Flash-Next-GSQ-RCO-IQ3_S", probed["models"])
            self.assertEqual(probed["leaderboard_models"][0], ["qwen38-flash-next", "Qwen3.8-Flash-Next"])
            self.assertIn("detected_model_id", probed)

            # 5. Start benchmark job -> server MUST lock hardware to local auto-detect
            speedtest.http_json(f"{ui_base}/api/start", payload={
                "endpoint": f"{base}/v1",
                "model": "Qwen3.8-Flash-Next-GSQ-RCO-IQ3_S",
                "quant": "GSQ-RCO IQ3_S",
                "engine": "strata",
                "kv_cache": "int8",
                "mtp": True,
                "ctx": "1k,32k,64k",
                "runs": 1,
                "ram_type": "DDR4",
                "ram_channels": 2,
            }, headers=hdrs)

            st = {}
            for _ in range(50):
                st = speedtest.http_json(f"{ui_base}/api/status")
                if st["state"] in ("done", "error"):
                    break
                time.sleep(0.05)
            self.assertEqual(st["state"], "done")
            self.assertEqual(st["payload"]["hardware"]["detected_by"], "local")
            self.assertIsNotNone(speedtest.clean_client_id(st["payload"].get("client_id")))
            self.assertEqual(st["payload"]["software"]["kv_cache"], "int8")
            self.assertEqual(st["payload"]["software"]["ctx_limit"], 270000)
            self.assertEqual(len(st["payload"]["results"]), 3)
            self.assertEqual(st["payload"]["results"][0]["tg_tps"], 170.5)

            # 6. Upload through UI backend
            up = speedtest.http_json(f"{ui_base}/api/upload", payload={"payload": st["payload"]}, headers=hdrs)
            self.assertTrue(up["ok"])
            self.assertEqual(len(self.uploaded), 1)
            self.assertEqual(self.uploaded[0]["hardware"]["detected_by"], "local")

            # 7. Anonymous mode in UI omits client_id
            speedtest.http_json(f"{ui_base}/api/start", payload={
                "endpoint": f"{base}/v1",
                "model": "Qwen3.8-27B-Q4_K_M",
                "ctx": "1k",
                "runs": 1,
                "anonymous": True,
            }, headers=hdrs)
            st2 = {}
            for _ in range(50):
                st2 = speedtest.http_json(f"{ui_base}/api/status")
                if st2["state"] in ("done", "error"):
                    break
                time.sleep(0.05)
            self.assertEqual(st2["state"], "done")
            self.assertNotIn("client_id", st2["payload"])

            # 8. WebUI 手动选择的天梯模型优先；不在已知列表里的值被忽略
            for picked, expected in (("qwen38-flash-next", "qwen38-flash-next"), ("evil-model", "qwen38-27b")):
                speedtest.http_json(f"{ui_base}/api/start", payload={
                    "endpoint": f"{base}/v1",
                    "model": "Qwen3.8-27B-Q4_K_M",
                    "model_id": picked,
                    "ctx": "1k",
                    "runs": 1,
                }, headers=hdrs)
                st3 = {}
                for _ in range(50):
                    st3 = speedtest.http_json(f"{ui_base}/api/status")
                    if st3["state"] in ("done", "error"):
                        break
                    time.sleep(0.05)
                self.assertEqual(st3["state"], "done")
                self.assertEqual(st3["payload"]["model"]["model_id"], expected)
        finally:
            ui_srv.shutdown()
            ui_srv.server_close()


class TestLocalListeningDiscovery(unittest.TestCase):
    def test_parse_windows_netstat_and_tasklist(self):
        tl_out = "\n".join([
            '"System Idle Process","0","Services","0","8 K"',
            '"svchost.exe","1148","Services","0","24,000 K"',
            '"custom-backend.exe","19284","Console","1","450,000 K"',
            '"strata-server.exe","20001","Console","1","120,000 K"',
            '"chrome.exe","30001","Console","1","200,000 K"',
        ])
        ns_out = "\n".join([
            "  TCP    0.0.0.0:135            0.0.0.0:0              LISTENING       1148",
            "  TCP    0.0.0.0:49664          0.0.0.0:0              LISTENING       1148",
            "  TCP    127.0.0.1:47831        0.0.0.0:0              LISTENING       19284",
            "  TCP    127.0.0.1:17880        0.0.0.0:0              LISTENING       20001",
            "  TCP    127.0.0.1:9222         0.0.0.0:0              LISTENING       30001",
            "  TCP    127.0.0.1:51234        0.0.0.0:0              LISTENING       99999",
        ])
        pm = speedtest._parse_windows_tasklist(tl_out)
        entries = speedtest._parse_windows_netstat(ns_out, pm)
        self.assertIn((1, "127.0.0.1", 17880), entries)
        # Arbitrary process name or unknown PID on 127.0.0.1 is still discovered (Tier 3)
        self.assertIn((3, "127.0.0.1", 47831), entries)
        self.assertIn((3, "127.0.0.1", 51234), entries)
        # svchost and chrome must be skipped
        self.assertFalse(any(p in (135, 49664, 9222) for _, _, p in entries))

    def test_parse_windows_listening(self):
        ps_out = "\n".join([
            "127.0.0.1|17880|strata-server",
            "::1|41234|Strata",
            "0.0.0.0|135|svchost",
            "127.0.0.1|54321|python",
            "0.0.0.0|80|System",
        ])
        entries = speedtest._parse_windows_listening(ps_out)
        self.assertIn((1, "127.0.0.1", 17880), entries)
        self.assertIn((1, "[::1]", 41234), entries)
        self.assertIn((2, "127.0.0.1", 54321), entries)
        # svchost and port 80 must be filtered out
        self.assertFalse(any(p == 135 or p == 80 for _, _, p in entries))

    def test_parse_macos_and_linux_listening(self):
        lsof_out = "\n".join([
            "COMMAND   PID USER   FD   TYPE DEVICE SIZE/OFF NODE NAME",
            "strata  12345 user   10u  IPv4 0x1234      0t0  TCP 127.0.0.1:17881 (LISTEN)",
            "Chrome  12346 user   11u  IPv4 0x1235      0t0  TCP 127.0.0.1:9222 (LISTEN)",
        ])
        mac_entries = speedtest._parse_macos_listening(lsof_out)
        self.assertEqual(mac_entries, [(1, "127.0.0.1", 17881)])

        ss_out = "\n".join([
            "State  Recv-Q Send-Q Local Address:Port Peer Address:Port Process",
            'LISTEN 0 128 127.0.0.1:19999 0.0.0.0:* users:(("llama-server",pid=999,fd=5))',
            'LISTEN 0 128 127.0.0.1:22 0.0.0.0:* users:(("sshd",pid=100,fd=3))',
        ])
        lin_entries = speedtest._parse_linux_listening(ss_out)
        self.assertEqual(lin_entries, [(1, "127.0.0.1", 19999)])

    def test_discover_endpoint_dynamic_fallback_and_empty_models(self):
        with mock.patch.object(speedtest, "COMMON_ENDPOINTS", []), \
             mock.patch.object(speedtest, "_discover_listening_endpoints", return_value=["http://127.0.0.1:41234/v1"]), \
             mock.patch.object(speedtest, "http_json", return_value={"data": [{"id": "Qwen3.5-27B"}]}):
            ep, models = speedtest.discover_endpoint()
            self.assertEqual(ep, "http://127.0.0.1:41234/v1")
            self.assertEqual(models, ["Qwen3.5-27B"])

        with mock.patch.object(speedtest, "COMMON_ENDPOINTS", []), \
             mock.patch.object(speedtest, "_discover_listening_endpoints", return_value=["http://127.0.0.1:17880/v1"]), \
             mock.patch.object(speedtest, "http_json", return_value={"data": []}):
            with self.assertRaises(RuntimeError) as ctx:
                speedtest.discover_endpoint()
            self.assertIn("未加载任何模型", str(ctx.exception))

    def test_detect_server_model_id_from_props(self):
        with mock.patch.object(
            speedtest,
            "http_json",
            return_value={"model_path": r"C:\models\Qwen3.8-Flash-Next-GSQ-RCO-IQ3_S.gguf"},
        ):
            mid = speedtest.detect_server_model_id("http://127.0.0.1:47831/v1", "iq3_s")
            self.assertEqual(mid, "qwen38-flash-next")

    def test_infer_engine_extended_and_props_fallback(self):
        self.assertEqual(speedtest.infer_engine_from_text("ik_llama-server"), "llamacpp")
        self.assertEqual(speedtest.infer_engine_from_text("llama_server.exe"), "llamacpp")
        self.assertEqual(speedtest.infer_engine_from_text("koboldcpp"), "llamacpp")

        class _FakeResp:
            def __init__(self, payload: dict):
                self._raw = json.dumps(payload).encode("utf-8")
                self.headers = {}

            def read(self):
                return self._raw

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        # llama.cpp /props with opaque build_info + default_generation_settings -> llamacpp
        with mock.patch.object(
            speedtest,
            "_urlopen",
            return_value=_FakeResp({"build_info": "b4521-deadbeef", "default_generation_settings": {"n_ctx": 131072}}),
        ):
            self.assertEqual(speedtest._detect_http_engine("http://127.0.0.1:47831/v1"), "llamacpp")

        # /props with GSQ-RCO model_path -> strata
        with mock.patch.object(
            speedtest,
            "_urlopen",
            return_value=_FakeResp({
                "build_info": "b4521-deadbeef",
                "model_path": r"C:\Users\alice\Qwen3.8-Flash-Next-GSQ-RCO-IQ3_S.gguf",
                "default_generation_settings": {"n_ctx": 131072},
            }),
        ):
            self.assertEqual(speedtest._detect_http_engine("http://127.0.0.1:47831/v1"), "strata")

    def test_resolve_model_raw_strips_local_path(self):
        # llama.cpp reports the -m path verbatim; the user name and folders must never be uploaded
        for raw in (
            "/home/alice/DSH/models/Qwen3.8-27B-UD-Q4_K_M.gguf",
            "C:\\Users\\alice\\models\\Qwen3.8-27B-UD-Q4_K_M.gguf",
            "~/models/Qwen3.8-27B-UD-Q4_K_M.gguf",
            "models/Qwen3.8-27B-UD-Q4_K_M.gguf",
        ):
            got = speedtest.resolve_model_raw("http://127.0.0.1:8080/v1", raw)
            self.assertEqual(got, "Qwen3.8-27B-UD-Q4_K_M", raw)
        # Hub org/name and ollama tags are not paths and stay as they are
        self.assertEqual(speedtest.strip_local_model_path("Qwen/Qwen3.8-27B"), "Qwen/Qwen3.8-27B")
        self.assertEqual(speedtest.strip_local_model_path("qwen3.8:27b"), "qwen3.8:27b")

    def test_resolve_model_raw_privacy_and_fallback(self):
        # Recognizable API name stays untouched
        self.assertEqual(
            speedtest.resolve_model_raw("http://127.0.0.1:8080/v1", "Qwen3.8-Flash-Next-IQ3_S"),
            "Qwen3.8-Flash-Next-IQ3_S",
        )
        # Short alias -> pure filename stem from /props (never leaks directory path)
        with mock.patch.object(
            speedtest,
            "http_json",
            return_value={"model_path": r"C:\Users\secret\models\Qwen3.8-Flash-Next-GSQ-RCO-IQ3_S.gguf"},
        ):
            resolved = speedtest.resolve_model_raw("http://127.0.0.1:47831/v1", "iq3_s", model_id="qwen38-flash-next")
            self.assertEqual(resolved, "Qwen3.8-Flash-Next-GSQ-RCO-IQ3_S")
            self.assertNotIn("secret", resolved)
            self.assertNotIn("\\", resolved)
        # /props unavailable -> fall back to '<Label> (<alias>)'
        with mock.patch.object(speedtest, "http_json", side_effect=OSError("no props")):
            resolved = speedtest.resolve_model_raw("http://127.0.0.1:47831/v1", "iq3_s", model_id="qwen38-flash-next")
            self.assertEqual(resolved, "Qwen3.8-Flash-Next (iq3_s)")

    def test_detect_model_id_from_parent_folder(self):
        # Short alias + quant-only file name: the model name lives in the parent folder
        with mock.patch.object(
            speedtest,
            "http_json",
            return_value={"model_path": r"D:\\models\\Qwen3.8-Flash-Next-GGUF\\iq3_s.gguf"},
        ):
            self.assertEqual(
                speedtest.detect_server_model_id("http://127.0.0.1:8080/v1", "iq3_s"),
                "qwen38-flash-next",
            )
            resolved = speedtest.resolve_model_raw("http://127.0.0.1:8080/v1", "iq3_s", model_id="qwen38-flash-next")
            self.assertEqual(resolved, "Qwen3.8-Flash-Next (iq3_s)")
            self.assertNotIn("models", resolved)
        # File name still wins over folder names
        self.assertEqual(
            speedtest._model_path_candidates("/a/Qwen3.8-27B/Qwen3.8-Flash-Next-IQ3_S.gguf")[0],
            "Qwen3.8-Flash-Next-IQ3_S.gguf",
        )
        # Non-local endpoints never get probed
        with mock.patch.object(speedtest, "http_json", side_effect=AssertionError("must not call")):
            self.assertIsNone(speedtest.detect_server_model_id("http://192.168.1.5:8080/v1", "iq3_s"))

    def test_text_prompt_is_real_non_repeating_text(self):
        p = speedtest.build_prompt(262144, "n")
        self.assertTrue(p.startswith("[Bench run n]"))
        self.assertIn("To Sherlock Holmes she is always", p)
        self.assertEqual(p.count("To Sherlock Holmes she is always"), 1)  # 256k 档默认长度内不重复
        self.assertAlmostEqual(len(p), 262144 * speedtest.DEFAULT_CHARS_PER_TOKEN, delta=2)

    def test_corpus_hash_ignores_crlf_and_rejects_other_content(self):
        data = speedtest.load_corpus().encode("utf-8")
        self.assertIsNotNone(speedtest._decode_corpus(data.replace(b"\n", b"\r\n")))
        self.assertIsNone(speedtest._decode_corpus(data[:-10]))

    def test_prompt_change_notice_shows_once_per_prompt_id(self):
        import tempfile

        with tempfile.TemporaryDirectory() as d, \
                mock.patch.dict(os.environ, {"LLM_SPEEDTEST_CLIENT_ID_FILE": os.path.join(d, "client_id")}):
            logs: List[str] = []
            emit = lambda m, c=None: logs.append(m)
            speedtest.show_prompt_change_notice(emit)
            speedtest.show_prompt_change_notice(emit)
            self.assertEqual(len(logs), 1)
            self.assertIn("测法更新", logs[0])
            with open(os.path.join(d, "prompt_notice_seen"), "w", encoding="utf-8") as f:
                f.write("older-prompt\n")  # 以后再换题目时会重新提示
            speedtest.show_prompt_change_notice(emit)
            self.assertEqual(len(logs), 2)

    def test_prompt_change_note_explains_drop_below_old_personal_best(self):
        import tempfile

        with tempfile.TemporaryDirectory() as d, \
                mock.patch.dict(os.environ, {"LLM_SPEEDTEST_CLIENT_ID_FILE": os.path.join(d, "client_id")}):
            self._check_prompt_change_note(d)

    def _check_prompt_change_note(self, d):
        below = {"is_personal_best": False, "vs_personal_best": -35.9, "personal_best_tg": 214.2}
        cfg = {"hardware": {"hw_id": "r9700"}, "model": {"model_id": "qwen4-35b-a3b"}}
        on = dict(cfg, software={"mtp": True})
        unknown = dict(cfg, software={"mtp": None})
        results = os.path.join(d, "results")
        os.makedirs(results)

        def save(name, data):
            with open(os.path.join(results, name), "w", encoding="utf-8") as f:
                json.dump(data, f)

        # 本机没用旧题目测过：个人最佳就是新题目测的，不提示
        self.assertIsNone(speedtest.prompt_change_note(on, below))
        save("a.uploaded.json", dict(cfg, results=[{"ctx_prompt": 1024, "prompt_id": speedtest.PROMPT_ID}]))
        save("b.uploaded.json", {"hardware": {"hw_id": "other"}, "model": cfg["model"],
                                 "results": [{"ctx_prompt": 1024}]})  # 别的显卡的旧成绩不算
        save("c.json", dict(cfg, results=[{"ctx_prompt": 1024}]))  # 没上传成功的不算
        self.assertIsNone(speedtest.prompt_change_note(on, below))
        # 本机用旧题目测过同配置
        save("d.uploaded.json", dict(cfg, results=[{"ctx_prompt": 1024}]))
        self.assertIn("个人最佳可能来自旧题目", speedtest.prompt_change_note(on, below))
        self.assertIsNotNone(speedtest.prompt_change_note(unknown, below))
        # 明确没开投机解码：换题目基本不影响速度，不拿它当理由
        self.assertIsNone(speedtest.prompt_change_note({"software": {"mtp": False}}, below))
        # 刷新了个人最佳、或差距可以忽略：不提示
        self.assertIsNone(speedtest.prompt_change_note(on, dict(below, is_personal_best=True)))
        self.assertIsNone(speedtest.prompt_change_note(on, dict(below, vs_personal_best=-0.01)))
        # 新后端告诉我们个人最佳用的题目
        old_best = dict(below, personal_best_prompt_id=None)
        self.assertIn("你的个人最佳是用旧题目测的", speedtest.prompt_change_note(on, old_best))
        same = dict(below, personal_best_prompt_id=speedtest.PROMPT_ID)
        self.assertIsNone(speedtest.prompt_change_note(on, same))

    def test_code_tier_note_explains_code_vs_text(self):
        text = {"ctx_prompt": 1024, "tg_tps": 184.16}
        code = {"workload": "code", "tg_tps": 430.25, "draft_step_tokens": 4.1}
        note = speedtest.code_tier_note({"software": {"mtp": True}, "results": [text, code]})
        self.assertIn("2.3 倍", note)
        self.assertIn("投机解码", note)
        self.assertIn("排名按文字档计", note)
        # 没开投机解码、两档接近：不说「快得多」，说明原因
        flat = speedtest.code_tier_note({"software": {"mtp": False},
                                         "results": [text, dict(code, tg_tps=186.0)]})
        self.assertIn("差不多", flat)
        # 没测代码档就不说
        self.assertIsNone(speedtest.code_tier_note({"results": [text]}))

    def test_missing_corpus_is_downloaded_gzipped_and_saved(self):
        import gzip
        import tempfile

        good = speedtest.load_corpus().encode("utf-8")
        hits: List[str] = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                hits.append(self.path)
                if self.path.startswith("/bad/"):
                    body, enc = b"stale copy", None
                else:
                    self.server.saw_gzip = "gzip" in (self.headers.get("Accept-Encoding") or "")
                    body, enc = gzip.compress(good), "gzip"
                self.send_response(200)
                if enc:
                    self.send_header("Content-Encoding", enc)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        srv.saw_gzip = False
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        logs: List[str] = []
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, speedtest.CORPUS_FILE)
            with open(path, "wb") as f:
                f.write(b"outdated corpus")
            try:
                with mock.patch.object(speedtest, "_CORPUS_CACHE", None), \
                        mock.patch.object(speedtest, "_corpus_path", return_value=path), \
                        mock.patch.object(speedtest, "CORPUS_MIRRORS", (f"{base}/bad", f"{base}/good")):
                    text = speedtest.load_corpus(log=lambda m, c=None: logs.append(m))
            finally:
                srv.shutdown()
                srv.server_close()
            self.assertEqual(text.encode("utf-8"), good)
            self.assertTrue(srv.saw_gzip)
            self.assertEqual(hits, [f"/bad/{speedtest.CORPUS_FILE}", f"/good/{speedtest.CORPUS_FILE}"])
            with open(path, "rb") as f:
                self.assertEqual(f.read(), good)  # 存的是解压后的原文，下次直接读本地
            self.assertEqual(sorted(os.listdir(d)), [speedtest.CORPUS_FILE])  # 不留临时文件
        self.assertTrue(any("正在下载测速题目" in m for m in logs))

    def test_build_warmup_prompt(self):
        p = speedtest.build_warmup_prompt(131072)
        self.assertGreater(len(p), 800)
        self.assertIn("[Bench run warmup]", p)
        p_small = speedtest.build_warmup_prompt(200)
        self.assertLess(len(p_small), len(p))


class ShortQuantNameTests(unittest.TestCase):
    def test_bare_short_names_are_kept_as_is(self):
        for name, want in (("local/Strata-Q6", "Q6"), ("qwen-q4", "Q4"), ("x:q8", "Q8"), ("m-UD-Q6", "UD-Q6"), ("m_Q6", "Q6"),
                           ("Strata-Q6.gguf", "Q6"), ("m.Q5-GGUF", "Q5"),
                           ("Q6_K", "Q6_K"), ("local/unsloth-Q8_0", "Q8_0")):
            self.assertEqual(speedtest.infer_quant(name), want, name)

    def test_only_whole_words_count(self):
        for name in ("Qwen3.8-27B", "IQ4", "faq6", "q65", "Q4-K-M", "Q6x", "v1.Q4.5"):
            self.assertIsNone(speedtest.infer_quant(name), name)

    def test_one_bit_float_and_int_names(self):
        for name, want in (("TQ1_0", "TQ1_0"), ("m-Q1_0.gguf", "Q1_0"), ("TQ2_0", "TQ2_0"), ("1bit", "1bit"),
                           ("BitNet-1.58bit", "1.58bit"), ("Qwen4-35B-4bit", "4bit"), ("F16", "F16"),
                           ("Qwen3-8B-fp16", "FP16"), ("BF16", "BF16"), ("m-INT8", "INT8"), ("int4", "INT4"),
                           ("Qwen4-INT4-AWQ", "AWQ")):
            self.assertEqual(speedtest.infer_quant(name), want, name)
        for name in ("uint8", "f160", "18bit", "Qwen3.8bit"):
            self.assertIsNone(speedtest.infer_quant(name), name)
        for q in ("TQ1_0", "Q1_0", "1bit", "1.58bit"):
            self.assertTrue(speedtest.is_one_bit_quant(speedtest.infer_quant(q)), q)

    def test_bare_f16_in_a_note_is_not_the_weight_quant(self):
        for note in ("f16", "64g ddr5 int8", "kv f16"):
            self.assertNotIn("quant", speedtest.parse_human_note(note), note)
        self.assertEqual(speedtest.parse_human_note("Q4_K_M kv f16")["quant"], "Q4_K_M")

    def _pick(self, engine, *answers):
        it, err = iter(answers), io.StringIO()
        with mock.patch("builtins.input", lambda *_a: next(it)), mock.patch("sys.stderr", err):
            got = speedtest.ask_quant(engine)
        self.assertEqual(list(it), [], "asked fewer times than expected")
        return got, err.getvalue()

    def test_pick_by_number_or_name(self):
        for eng in ("llamacpp", "strata", "maya", None):
            choices = speedtest.quant_choices(eng)
            for i, want in enumerate(choices, 1):
                got, out = self._pick(eng, str(i))
                self.assertEqual(got, want)
                self.assertIn(f"{i}) {want}", out)
        self.assertEqual(self._pick("strata", "ud-q4_k_xl")[0], "UD-Q4_K_XL")
        self.assertEqual(self._pick("maya", "maya-m")[0], "Maya-M")

    def test_pick_skips_on_enter_and_retries_bad_input(self):
        self.assertIsNone(self._pick("llamacpp", "")[0])
        self.assertEqual(self._pick("llamacpp", "99", "0", "1")[0], "Q4_K_M")
        self.assertIsNone(self._pick("llamacpp", "abc", "")[0])
        self.assertIsNone(self._pick("llamacpp", "a", "b", "c")[0])

    def test_choices_are_names_the_tool_understands(self):
        by_engine = speedtest.quant_choices_by_engine()
        self.assertEqual(set(by_engine), {""} | set(speedtest._KNOWN_ENGINES))
        for eng, choices in by_engine.items():
            self.assertEqual(len(choices), len(set(choices)), eng)
            for c in choices:
                if not c.startswith("Maya-"):
                    self.assertEqual(speedtest.infer_quant(c), c, eng)
        self.assertEqual(speedtest.quant_choices("ollama"), speedtest.quant_choices("llamacpp"))

    def _wizard(self, name, answer):
        import argparse
        args = argparse.Namespace(model=None, engine="splash", quant=None, model_id="qwen38-flash-next", api_key=None,
                                  ctx=None, kv_cache="int8", mtp="true", drafter=None, engine_version=None)
        hw = {"kind": "unified", "hw_raw": "Apple M5 Max", "vram_gb": None, "ram_gb": 128, "ram_type": "Unified",
              "gpu_count": 1}
        asked: List[str] = []
        with mock.patch.object(speedtest, "apply_self_report",
                               side_effect=lambda a, e, m: setattr(a, "quant", speedtest.infer_quant(m))), \
             mock.patch("builtins.input", lambda p="": asked.append(p) or (answer if "量化" in p else "")), \
             mock.patch("sys.stderr", io.StringIO()):
            speedtest.run_interactive_wizard(args, hw, [name], "http://127.0.0.1:9")
        return args, any("量化编号或名称" in a for a in asked)

    def test_wizard_asks_only_when_unknown_and_can_be_skipped(self):
        args, asked = self._wizard("local/mystery", "ud-q6_k_xl")
        self.assertEqual((args.quant, asked), ("UD-Q6_K_XL", True))
        self.assertEqual(speedtest.build_detected_from(args).get("quant"), "user")
        self.assertEqual(self._wizard("local/mystery", "1")[0].quant, speedtest.quant_choices("splash")[0])
        self.assertEqual(self._wizard("local/mystery", "")[0].quant, None)
        self.assertEqual(self._wizard("local/mystery", "不知道")[0].quant, None)
        args, asked = self._wizard("local/Strata-Q6", "x")
        self.assertEqual((args.quant, asked), ("Q6", False))


class WizardModelPickTests(unittest.TestCase):
    def _run(self, answers):
        import argparse
        args = argparse.Namespace(model=None, engine="llamacpp", quant="IQ3_S", model_id=None, api_key=None,
                                  ctx=None, kv_cache="q8_0", mtp="false")
        hw = {"kind": "gpu", "hw_raw": "NVIDIA GeForce RTX 5070 Ti", "vram_gb": 16, "ram_gb": 64,
              "ram_type": "DDR4", "gpu_count": 1}
        it = iter(answers)
        with mock.patch.object(speedtest, "detect_server_model_id", return_value=None), \
             mock.patch("builtins.input", lambda *_a, **_k: next(it, "")), \
             mock.patch("sys.stderr", io.StringIO()):
            try:
                speedtest.run_interactive_wizard(args, hw, ["iq3_s"], "http://127.0.0.1:8080")
            except Exception:
                pass
        return args.model_id

    def test_enter_leaves_unknown_model_off_the_leaderboard(self):
        # A model the leaderboard doesn't list yet (say Qwen4-27B) must not be filed under Qwen3.8-Flash-Next
        self.assertIsNone(self._run([""]))

    def test_second_prompt_catches_an_accidental_enter(self):
        self.assertEqual(self._run(["", "1"]), speedtest.KNOWN_LEADERBOARD_MODELS[0][0])

    def test_unknown_reason_tells_quant_only_names_apart(self):
        self.assertIn("只有量化档位", speedtest.unknown_model_reason("iq3_s"))
        self.assertIn("匹配不到", speedtest.unknown_model_reason("qwen4-27b"))
        # 不认识的系列带着量化档位时，名字还在，不能说成「没有模型名字」
        for name in ("Llama-4-Scout Q4_K_M", "MiniMax-M3 MXFP4 + Q8_0", "Foo-7B-UD-IQ3_XXS.gguf"):
            self.assertIn("匹配不到", speedtest.unknown_model_reason(name), name)
        for name in ("Q4_K_M", "MXFP4 + Q8_0", "UD-IQ2_M.gguf", "model-Q4_K_M.gguf", "IQ4R-S-V4", "W4NL64-I8",
                     "GSQ-RCO IQ3_S", "NVFP4-DQ8", "bnb-4bit-nf4"):
            self.assertIn("只有量化档位", speedtest.unknown_model_reason(name), name)

    def test_junk_input_is_asked_again_not_stored_as_a_model(self):
        for junk in ("n", "y", "q", "0", "99", "iq3_s", "不知道"):
            self.assertIsNone(self._run([junk]), junk)
            self.assertEqual(self._run([junk, "1"]), speedtest.KNOWN_LEADERBOARD_MODELS[0][0], junk)

    def test_explicit_number_still_works(self):
        self.assertEqual(self._run(["2"]), speedtest.KNOWN_LEADERBOARD_MODELS[1][0])

    def test_typed_name_is_mapped_or_normalized(self):
        self.assertEqual(self._run(["Qwen3.8 27B"]), "qwen38-27b")
        self.assertEqual(self._run(["Qwen4 27B"]), "qwen4-27b")
        self.assertEqual(self._run(["Qwen4 27B Q4_K_M"]), "qwen4-27b")
        self.assertEqual(self._run(["Llama-4-Scout Q4_K_M"]), "llama-4-scout")
        self.assertEqual(self._run(["Mistral-5-Flash-Preview MXFP4 + Q8_0"]), "mistral-5-flash")


class BoardNoticeTests(unittest.TestCase):
    def test_live_board_and_ranked_results_get_no_notice(self):
        self.assertIsNone(speedtest.board_notice("qwen38-flash-next"))
        self.assertIsNone(speedtest.board_notice("qwen38-27b"))
        self.assertIsNone(speedtest.board_notice("qwen4-35b-a3b"))
        for mid in ("mistral-5-nano", "muse-glimmer-15-30b", "inkling-2-mini", "mistral-5-flash", "hy41-flash"):
            self.assertIsNone(speedtest.board_notice(mid))

    def test_gemma4_26b_is_off_the_live_board(self):
        n = speedtest.board_notice("gemma4-26b-a4b")
        self.assertIn("Gemma-4-26B-A4B 的榜单开放后", n)
        self.assertIn("Qwen4-35B-A3B", n)
        self.assertIsNone(speedtest.board_notice("qwen4-27b", {"same_hw_rank": 1}))

    def test_model_without_board_is_not_called_on_the_board(self):
        n = speedtest.board_notice("qwen4-27b")
        self.assertIn("qwen4-27b", n)
        self.assertIn("Qwen3.8-Flash-Next", n)
        self.assertIn("没匹配到", speedtest.board_notice(None))

    def _card(self, model_id):
        payload = {"hardware": {"hw_raw": "AMD Radeon AI PRO R9700", "gpu_count": 1}, "software": {},
                   "model": {"model_id": model_id, "model_raw": "m", "quant": "Q4_K_M"},
                   "results": [{"ctx_prompt": 1024, "tg_tps": 49.75, "pp_tps": 876.5}]}
        out = io.StringIO()
        with mock.patch("sys.stderr", out), mock.patch("sys.stdout", out):
            speedtest.print_upload_ceremony(payload, {"record_id": 210})
        return out.getvalue()

    def test_upload_card(self):
        card = self._card("qwen4-27b")
        self.assertIn("成绩收到啦", card)
        self.assertNotIn("成功上榜", card)
        self.assertIn("highlight=210", card)
        card = self._card("qwen38-flash-next")
        self.assertNotIn("上榜", card)  # 服务端没回排名：不声称已上榜
        self.assertIn("没拿到排名结果", card)
        self.assertIn("highlight=210", card)

    def test_unranked_notice_says_why(self):
        def note(gen=256, model="qwen38-flash-next", status="approved", ranking=None, **hw):
            return speedtest.unranked_notice(
                {"model": {"model_id": model}, "hardware": hw},
                {"ranking": ranking, "results": [{"status": status, "gen_tokens": gen}]})

        self.assertIn("不足 64", note(gen=63))
        self.assertIn("没拿到排名结果", note(gen=64))
        self.assertIn("多卡混搭", note(gpu_mix=[{"name": "RTX 5090", "count": 1}, {"name": "RTX 3090", "count": 1}]))
        # 有排名、待审核、模型没有榜单：各有自己的提示
        self.assertIsNone(note(ranking={"same_hw_rank": 1}))
        self.assertIsNone(note(status="flagged"))
        self.assertIsNone(note(model="qwen4-27b"))
        with mock.patch.object(speedtest, "LANG", "en"):
            self.assertIn("fewer than 64", note(gen=63))
        # 服务端的 results 只有 id 和状态、或根本没有 results：改看本地数据
        local = {"model": {"model_id": "qwen38-flash-next"}, "results": [{"gen_tokens": 32}]}
        for resp in ({"results": [{"id": 1, "status": "approved"}]}, {}):
            self.assertIn("不足 64", speedtest.unranked_notice(local, resp))


class OneBitQuantTests(unittest.TestCase):
    def test_one_bit_detection_matches_site_rules(self):
        for q in ("IQ1_S", "IQ1_M", "UD-IQ1_S", "UD-IQ1_M", "TQ1_0", "Q1_0", "GSQ-RCO IQ1_S", "1.58bit", "1.58-bit", "1bit", "1-bit", "mlx 1bit"):
            self.assertTrue(speedtest.is_one_bit_quant(q), q)
        for q in ("Q2_K", "Q2_0", "IQ2_XXS", "UD-IQ2_XXS", "UD-Q2_K_XL", "2bit", "IQ3_S", "Q4_1", "Q5_1", "Q4_K_M", "NVFP4", "Q8_0", "11bit", "", None):
            self.assertFalse(speedtest.is_one_bit_quant(q), str(q))

    def test_notice_before_upload(self):
        self.assertIn("1-bit 极限量化", speedtest.low_quant_notice({"quant": "IQ1_S"}))
        self.assertIn("1-bit", speedtest.low_quant_notice({"quant": None, "model_raw": "DeepSeek-V4.1-Flash-UD-IQ1_M"}))
        self.assertIsNone(speedtest.low_quant_notice({"quant": "IQ2_XXS"}))
        self.assertIsNone(speedtest.low_quant_notice({"quant": "Q4_K_M", "model_raw": "x-IQ1_S"}))

    def test_upload_card_for_low_quant_ranking(self):
        payload = {"hardware": {"hw_raw": "NVIDIA GeForce RTX 5070 Ti", "gpu_count": 1}, "software": {},
                   "model": {"model_id": "qwen38-flash-next", "model_raw": "Qwen3.8-Flash-Next-IQ1_S", "quant": "IQ1_S"},
                   "results": [{"ctx_prompt": 1024, "tg_tps": 230, "pp_tps": 3000}]}
        resp = {"record_id": 77, "ranking": {
            "low_quant": True, "quant": "IQ1_S", "low_rank": 1, "low_total": 3, "record_id": 77,
            "is_personal_best": True, "submitted_tg": 230, "personal_best_tg": 230,
            "ladder_url": "https://itbanana.com/llm-speed?highlight=77"}}
        out = io.StringIO()
        with mock.patch("sys.stderr", out), mock.patch("sys.stdout", out):
            speedtest.print_upload_ceremony(payload, resp)
        card = out.getvalue()
        self.assertIn("不计入主榜", card)
        self.assertIn("1-bit 极限量化分区排名", card)
        self.assertIn("highlight=77", card)
        self.assertNotIn("新王登基", card)
        self.assertNotIn("首位开荒", card)
        self.assertNotIn("同配置同模型速度排名", card)

    def test_ui_celebration_handles_low_quant(self):
        import ui
        html = ui._render_html("tok", "https://example.com/submit")
        self.assertIn("ranking.low_quant", html)
        self.assertIn("1-bit 极限量化分区排名", html)


class StrictModelMatchTests(unittest.TestCase):
    def test_known_names_map(self):
        for name, mid in (
            ("Qwen3.8-27B-UD-Q4_K_M", "qwen38-27b"), ("qwen3.8:27b", "qwen38-27b"), ("Qwen/Qwen3.8-27B", "qwen38-27b"),
            ("qwen3.8-27b-mlx-4bit", "qwen38-27b"), ("qwen38-27b", "qwen38-27b"),
            ("Qwen3.8-Flash-Next-IQ3_S", "qwen38-flash-next"), ("Qwen3.6-35B-A3B-UD-Q4", "qwen36-35b-a3b"),
            ("Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf", "qwen4-35b-a3b"), ("unsloth/Qwen4-35B-A3B-GGUF", "qwen4-35b-a3b"),
            ("qwen4:35b-a3b", "qwen4-35b-a3b"), ("qwen4-35b-a3b-mlx-4bit", "qwen4-35b-a3b"), ("Qwen4-35B", "qwen4-35b-a3b"),
            ("Qwen3.5-9B-Q4", "qwen35-9b"), ("DeepSeek-V4.1-Flash", "ds-v41-flash"), ("GLM-5.3-Flash", "glm-53-flash"),
            ("Kimi-K3", "kimi-k3"), ("gpt-oss-20b-mxfp4", "gpt-oss-20b"), ("gpt-oss-120b", "gpt-oss-120b"),
            ("google_gemma-4-12b-it-Q4_K_M", "gemma4-12b"), ("Gemma-4-26B-A4B", "gemma4-26b-a4b"),
            ("Mistral-5-Flash-Preview MXFP4 + Q8_0", "mistral-5-flash"), ("mistral-5-nano-Q4_K_M.gguf", "mistral-5-nano"),
            ("mistralai/NemoChonk-Flash-422B-A24B-Preview", "mistral-5-flash"),
            ("unsloth/NemoChonk-Nano-95B-A7B-Preview-GGUF", "mistral-5-nano"),
            ("Muse-Glimmer-1.5-30B-UD-Q4_K_XL", "muse-glimmer-15-30b"), ("Inkling-2-Mini-Q4_K_M", "inkling-2-mini"),
            ("tencent/Hy4.1-flash", "hy41-flash"), ("tencent/Hy4.1-flash-INT4", "hy41-flash"), ("hy4.1-flash", "hy41-flash"),
            ("Tencent-Hunyuan/Hy4.1-flash", "hy41-flash"), ("Hy4.1-flash-Q4_K_M.gguf", "hy41-flash"),
        ):
            self.assertEqual(speedtest.map_model_id(name), mid, name)
        # every leaderboard id maps to itself
        for mid, _label in speedtest.KNOWN_LEADERBOARD_MODELS:
            self.assertEqual(speedtest.map_model_id(mid), mid, mid)

    def test_lookalikes_do_not_map(self):
        for name in (
            "gemma-3-12b-it-Q4_K_M",   # the 4 in Q4 is not Gemma 4
            "gemma-3-12b-it-mlx-4bit",
            "Qwen4-35B-A4B",           # not Qwen3.5, not a 4B model, and not the A3B board model
            "Qwen3.6-35B-A4B", "Qwen4.1-35B-A3B",
            "Qwen4-27B-Q4_K_M", "Qwen4-38B", "Qwen3.5-27B", "Qwen3-27B", "Qwen3.8-270B", "Qwen3.8-32B",
            "Kimi-K3.5", "GLM-4.5-Flash", "DeepSeek-V3-Flash",
            "Mistral-7B-Instruct", "Mistral-Large-4-1T-A52B", "Mistral-Nemo-2407-12B", "Muse-Glimmer-1.0-30B", "Inkling-1-Mini",
            "tencent/Hy4-flash", "Hy4-flash-Q4_K_M", "Hy4.1", "Hunyuan-7B-Instruct", "HY320-flash",
        ):
            self.assertIsNone(speedtest.map_model_id(name), name)

    def test_agent_venus_maps_to_its_base_model(self):
        for name, mid in (
            ("inclusionAI/Agent-Venus-125BA6B", "qwen38-flash-next"), ("inclusionAI/Agent-Venus-35BA3B", "qwen4-35b-a3b"),
            ("Agent-Venus-125BA6B-Q4_K_M-00001-of-00004.gguf", "qwen38-flash-next"),
            ("Sakura-Agent-Venus-35BA3B-Q4_K_M.gguf", "qwen4-35b-a3b"), ("agent_venus_35b_a3b", "qwen4-35b-a3b"),
            ("Agent-Venus-35BA3B-NVFP4", "qwen4-35b-a3b"),
        ):
            self.assertEqual(speedtest.map_model_id(name), mid, name)
            # 归到底座的榜单，但上传的原始模型名仍是 Venus
            self.assertIn("venus", speedtest.resolve_model_raw("", name, model_id=mid).lower(), name)
        for name in ("Agent-Venus", "Agent-Venus-Q4_K_M", "Agent-Venus-9B", "Agent-Venus-35BA6B", "Venus-35BA3B"):
            self.assertIsNone(speedtest.map_model_id(name), name)

    def test_agent_venus_result_names_its_board(self):
        payload = {
            "hardware": {"hw_raw": "NVIDIA GeForce RTX 5070 Ti", "gpu_count": 1}, "software": {},
            "model": {"model_raw": "Agent-Venus-35BA3B NVFP4", "model_id": "qwen4-35b-a3b", "quant": "NVFP4"},
            "results": [{"ctx_prompt": 962, "tg_tps": 292.7}],
        }
        ranking = {"same_hw_rank": 1, "same_hw_total": 3, "same_hw_median": 302.9, "vs_median_pct": 1,
                   "same_model_rank": 4, "same_model_total": 9, "submitted_tg": 292.7, "personal_best_tg": 304.7,
                   "is_personal_best": False, "vs_personal_best": -12, "personal_best_record_id": 773,
                   "personal_best_model_raw": "Qwen4-35B-A3B"}
        stats = {"group": {"tg_min": 132.8, "tg_max": 304.7, "tg_median": 302.9, "contributors": 3}}

        def render(r, p=payload, lang="zh"):
            buf = io.StringIO()
            with mock.patch("sys.stderr", buf), mock.patch.object(speedtest, "_terminal_columns", return_value=300), \
                    mock.patch.object(speedtest, "LANG", lang):
                speedtest.print_upload_ceremony(p, {"record_id": 851, "ranking": r}, stats)
            return buf.getvalue()

        out = render(ranking)
        self.assertIn("归入榜单：Qwen4-35B-A3B（Agent-Venus-35BA3B 是它的微调版", out)
        self.assertIn("同配置同榜单速度排名", out)
        self.assertIn("★ 同榜单速度排名", out)
        self.assertIn("最佳 304.7 tok/s，跑的是 Qwen4-35B-A3B", out)
        self.assertNotIn("同模型", out)
        out = render(ranking, lang="en")
        self.assertIn("Board: Qwen4-35B-A3B (Agent-Venus-35BA3B is a fine-tune of it", out)
        self.assertNotIn("this setup and model", out)
        self.assertNotIn("Rank for this model", out)
        # 旧接口不返回个人最佳的模型名：不猜
        self.assertNotIn("跑的是", render({k: v for k, v in ranking.items() if k != "personal_best_model_raw"}))
        # 两次都是 Venus：不重复说明
        self.assertNotIn("跑的是", render({**ranking, "personal_best_model_raw": "agent-venus-35ba3b"}))
        # 原版成绩：文案不变；个人最佳是 Venus 时写明
        plain = {**payload, "model": {**payload["model"], "model_raw": "Qwen4-35B-A3B"}}
        out = render({**ranking, "personal_best_model_raw": "Agent-Venus-35BA3B NVFP4"}, plain)
        self.assertNotIn("归入榜单", out)
        self.assertIn("★ 同模型速度排名", out)
        self.assertIn("跑的是 Agent-Venus-35BA3B）", out)

    def test_fine_tunes_are_named_with_their_base_model(self):
        labels = dict(speedtest.KNOWN_LEADERBOARD_MODELS)
        for mid, names in speedtest.DERIVED_MODELS.items():
            self.assertIn(mid, speedtest.LIVE_BOARD_MODEL_IDS)
            for name in names:
                self.assertEqual(speedtest.map_model_id(name), mid)
                self.assertEqual(speedtest.derived_model_name(name + "-NVFP4"), name)
                with mock.patch.object(speedtest, "LANG", "zh"):
                    self.assertIn(f"含微调版 {name}", speedtest.derived_choice_notes()[mid])
                    self.assertIn(f"{name} 是 {labels[mid]} 的微调版", speedtest.derived_model_notice(name + "-NVFP4", mid))
                with mock.patch.object(speedtest, "LANG", "en"):
                    self.assertIn(f"includes the fine-tune {name}", speedtest.derived_choice_notes()[mid])
                    self.assertIn(f"{name} is a fine-tune of {labels[mid]}", speedtest.derived_model_notice(name, mid))
        self.assertEqual(speedtest.derived_model_notice("Qwen4-35B-A3B", "qwen4-35b-a3b"), "")
        self.assertEqual(speedtest.derived_model_notice("Agent-Venus-9B", None), "")

    def test_agent_venus_is_not_basalts_default_name(self):
        with mock.patch.object(speedtest, "detect_basalt_pack_model_id", return_value=None):
            self.assertFalse(speedtest.basalt_name_unverified("", "Agent-Venus-125BA6B", "Basalt"))
            self.assertTrue(speedtest.basalt_name_unverified("", "Qwen3.8-Flash-Next", "Basalt"))

    def test_total_and_active_size_written_together(self):
        self.assertEqual(speedtest.map_model_id("Qwen4-35BA3B-Q4_K_M"), "qwen4-35b-a3b")
        self.assertEqual(speedtest.map_model_id("Gemma-4-26BA4B"), "gemma4-26b-a4b")
        self.assertIsNone(speedtest.map_model_id("Qwen4-35BA4B"))

    def test_normalize_typed_model_id(self):
        self.assertEqual(speedtest.normalize_typed_model_id("Qwen4 27B"), "qwen4-27b")
        self.assertEqual(speedtest.normalize_typed_model_id("qwen4.5-27b"), "qwen45-27b")
        self.assertIsNone(speedtest.normalize_typed_model_id("  "))


class FlushPendingInputTests(unittest.TestCase):
    def test_windows_drops_buffered_keys(self):
        import sys, types
        keys = ["\r", "\r", "x"]
        fake = types.SimpleNamespace(kbhit=lambda: bool(keys), getwch=lambda: keys.pop(0))
        with mock.patch.dict(sys.modules, {"msvcrt": fake}), \
             mock.patch.object(speedtest.platform, "system", return_value="Windows"), \
             mock.patch.object(speedtest.sys.stdin, "isatty", return_value=True):
            self.assertEqual(speedtest.flush_pending_input(), 3)
        self.assertEqual(keys, [])

    def test_non_tty_is_noop(self):
        with mock.patch.object(speedtest.sys.stdin, "isatty", return_value=False):
            self.assertEqual(speedtest.flush_pending_input(), 0)


class TokenizerCalibrationTests(unittest.TestCase):
    """Chars per token is measured once before the first tier, and every run of a tier gets the same input length."""

    REAL_CPT = 4.4

    def _fake_completion(self, seen: List[str], reported: bool = True):
        def fake(endpoint, model, prompt, gen, **kw):
            seen.append(prompt)
            n = round(len(prompt) / self.REAL_CPT)
            return {"prompt_tokens": n, "prompt_tokens_reported": n if reported else None, "gen_tokens": gen,
                    "tg_tps": 50.0, "pp_tps": 1000.0, "sse_tg_tps": 50.0, "ttft_ms": 100.0, "source": "timings"}
        return fake

    def test_calibration_measures_the_servers_ratio(self):
        seen: List[str] = []
        with mock.patch.object(speedtest, "run_single_completion", side_effect=self._fake_completion(seen)):
            cpt = speedtest.calibrate_chars_per_token("http://127.0.0.1:1/v1", "m")
        self.assertAlmostEqual(cpt, self.REAL_CPT, places=2)
        self.assertEqual(len(seen), 1)

    def test_calibration_gives_up_without_a_reported_count(self):
        with mock.patch.object(speedtest, "run_single_completion", side_effect=self._fake_completion([], reported=False)):
            self.assertIsNone(speedtest.calibrate_chars_per_token("http://127.0.0.1:1/v1", "m"))
        with mock.patch.object(speedtest, "run_single_completion", side_effect=RuntimeError("boom")):
            self.assertIsNone(speedtest.calibrate_chars_per_token("http://127.0.0.1:1/v1", "m"))

    def test_calibration_fits_a_small_context_limit(self):
        seen: List[str] = []
        with mock.patch.object(speedtest, "run_single_completion", side_effect=self._fake_completion(seen)):
            speedtest.calibrate_chars_per_token("http://127.0.0.1:1/v1", "m", ctx_limit=1024)
        self.assertLessEqual(len(seen[0]) / self.REAL_CPT, 1024 - 200)
        with mock.patch.object(speedtest, "run_single_completion") as rsc:
            self.assertIsNone(speedtest.calibrate_chars_per_token("http://127.0.0.1:1/v1", "m", ctx_limit=400))
        rsc.assert_not_called()

    def test_every_run_of_a_tier_has_the_same_input_length(self):
        seen: List[str] = []
        with mock.patch.object(speedtest, "run_single_completion", side_effect=self._fake_completion(seen)):
            res, cpt = speedtest.benchmark_context("http://127.0.0.1:1/v1", "m", 4096, 64, 3,
                                                   chars_per_token=self.REAL_CPT, log=lambda m, c=None: None)
        self.assertEqual(len({len(p) for p in seen}), 1)
        self.assertAlmostEqual(res["ctx_prompt"], 4096, delta=30)
        self.assertAlmostEqual(cpt, self.REAL_CPT, places=2)

    def test_calibration_sample_skips_the_corpus_opening(self):
        seen: List[str] = []
        with mock.patch.object(speedtest, "run_single_completion", side_effect=self._fake_completion(seen)):
            speedtest.calibrate_chars_per_token("http://127.0.0.1:1/v1", "m")
        opening = speedtest.load_corpus()[:200]
        self.assertNotIn(opening, seen[0])

    def _tier_cpts(self, calibration):
        used: List[float] = []

        def fake_bc(endpoint, model, target, gen, runs, **kw):
            used.append(kw["chars_per_token"])
            return {"ctx_prompt": target, "pp_tps": 3000.0, "tg_tps": 50.0, "gen_tokens": gen}, 4.6

        with mock.patch.object(speedtest, "benchmark_context", side_effect=fake_bc), \
                mock.patch.object(speedtest, "calibrate_chars_per_token", return_value=calibration), \
                mock.patch.object(speedtest, "server_busy", return_value=False), \
                mock.patch.object(speedtest, "probe_server", return_value={}):
            speedtest.run_benchmark_tiers("http://127.0.0.1:1/v1", "m", [1024, 16384, 32768], 64, 2, warmup=False,
                                          log=lambda m, c=None: None, code=False)
        return used

    def test_calibrated_ratio_is_used_for_every_tier(self):
        # 上一档的实测比例不再带进下一档：短档位语料开头的比例偏高，会把长档位截长
        self.assertEqual(self._tier_cpts(4.01), [4.01, 4.01, 4.01])

    def test_a_tier_trimmed_to_the_context_limit_gets_a_safety_margin(self):
        used: List[float] = []

        def fake_bc(endpoint, model, target, gen, runs, **kw):
            used.append(kw["chars_per_token"])
            return {"ctx_prompt": target, "pp_tps": 3000.0, "tg_tps": 50.0, "gen_tokens": gen}, 4.6

        with mock.patch.object(speedtest, "benchmark_context", side_effect=fake_bc), \
                mock.patch.object(speedtest, "calibrate_chars_per_token", return_value=4.0), \
                mock.patch.object(speedtest, "server_busy", return_value=False), \
                mock.patch.object(speedtest, "probe_server", return_value={}):
            speedtest.run_benchmark_tiers("http://127.0.0.1:1/v1", "m", [1024, 262144], 64, 2, warmup=False,
                                          ctx_limit=262144, log=lambda m, c=None: None, code=False)
        self.assertEqual(used, [4.0, 4.0 * speedtest.NEAR_LIMIT_SAFETY])

    def test_remeasure_uses_the_same_input_as_the_first_measurement(self):
        # 群友实测：旧版 64k 首测按 32k 档的比例截出 65,364 token，复测按 256k 档的比例截出 65,579，
        # 正好跨过引擎 4096 一块的前缀缓存边界，生成速度虚高 58.9%，又被当成「更好的成绩」采用
        cpts: List[Tuple[int, float]] = []

        def fake_bc(endpoint, model, target, gen, runs, **kw):
            cpts.append((target, kw["chars_per_token"]))
            tg = {1024: 120.0, 65536: 80.0, 131072: 95.0}[target]
            return {"ctx_prompt": target, "pp_tps": 3000.0, "tg_tps": tg, "gen_tokens": gen}, 3.7 + len(cpts) * 0.1

        for calibration in (4.01, None):
            cpts.clear()
            with mock.patch.object(speedtest, "benchmark_context", side_effect=fake_bc), \
                    mock.patch.object(speedtest, "calibrate_chars_per_token", return_value=calibration), \
                    mock.patch.object(speedtest, "server_busy", return_value=False), \
                    mock.patch.object(speedtest, "measure_ttft_overhead", return_value=None), \
                    mock.patch.object(speedtest, "probe_server", return_value={}):
                speedtest.run_benchmark_tiers("http://127.0.0.1:1/v1", "m", [1024, 65536, 131072], 64, 3,
                                              warmup=False, ctx_limit=300000, log=lambda m, c=None: None, code=False)
            at64 = [c for tgt, c in cpts if tgt == 65536]
            self.assertEqual(len(at64), 2)  # 首测 + 复测
            self.assertEqual(at64[0], at64[1])

    def test_without_calibration_tiers_fall_back_to_the_previous_tiers_ratio(self):
        self.assertEqual(self._tier_cpts(None), [speedtest.DEFAULT_CHARS_PER_TOKEN, 4.6, 4.6])

    def test_tier_input_does_not_depend_on_which_tiers_ran_before(self):
        def lengths(ctxs):
            seen: List[str] = []
            with mock.patch.object(speedtest, "run_single_completion", side_effect=self._fake_completion(seen)), \
                    mock.patch.object(speedtest, "server_busy", return_value=False), \
                    mock.patch.object(speedtest, "probe_server", return_value={}):
                res = speedtest.run_benchmark_tiers("http://127.0.0.1:1/v1", "m", ctxs, 64, 2, warmup=False,
                                                    log=lambda m, c=None: None, code=False)
            return [r["ctx_prompt"] for r in res]

        alone = lengths([16384])
        after = lengths([1024, 16384])
        self.assertAlmostEqual(alone[0], 16384, delta=60)
        self.assertAlmostEqual(alone[0], after[1], delta=60)


class BasaltPackShapeTests(unittest.TestCase):
    """Basalt names every converted qwen4exp pack Qwen3.8-Flash-Next; the pack's own shape tells them apart."""
    DEFAULT = "Qwen3.8-Flash-Next"

    def _pack(self, width=2048, blocks=40):
        meta = json.dumps({"gguf_kv": {"general.architecture": "qwen4exp", "qwen4exp.embedding_length": width,
                                       "qwen4exp.block_count": blocks}}).encode()
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        path = os.path.join(d.name, "Qwen4-Uncensored-Q8.basalt")
        offset = 64 << 10
        with open(path, "wb") as f:
            head = struct.pack("<8sIIQBB6s32s", b"BASALTMF", 3, 1, offset + len(meta), 0, 0, b"", b"")
            head += struct.pack("<64sQQ32sB15s", b"meta", offset, len(meta), b"", 0, b"")
            f.write(head.ljust(offset, b"\0") + meta)
        return path

    def _serve(self, path):
        speedtest._PROBE_RESULT_CACHE.clear()
        return _serve_routes(self, {"GET /health": (200, {"service": "basalt"}),
                                    "GET /props": (200, {"model_alias": self.DEFAULT, "model_path": path})},
                             model=self.DEFAULT)

    def test_shape_read_from_pack(self):
        self.assertEqual(speedtest.read_basalt_pack_model_id(self._pack()), "qwen4-35b-a3b")
        self.assertEqual(speedtest.read_basalt_pack_model_id(self._pack(width=2560)), "qwen38-flash-next")
        self.assertIsNone(speedtest.read_basalt_pack_model_id(self._pack(width=4096)))
        self.assertIsNone(speedtest.read_basalt_pack_model_id("/no/such/file.basalt"))
        path = self._pack()
        with open(path, "r+b") as f:
            f.truncate(20)
        self.assertIsNone(speedtest.read_basalt_pack_model_id(path))

    def test_pack_beats_default_name(self):
        ep = self._serve(self._pack())
        self.assertEqual(speedtest.detect_server_model_id(ep, self.DEFAULT), "qwen4-35b-a3b")
        self.assertEqual(speedtest.resolve_model_raw(ep, self.DEFAULT, model_id="qwen4-35b-a3b"), "Qwen4-35B-A3B")
        self.assertIn("Qwen4-35B-A3B", speedtest.basalt_name_notice(ep, self.DEFAULT))
        self.assertFalse(speedtest.basalt_name_unverified(ep, self.DEFAULT, "basalt"))

    def test_user_model_id_beats_pack(self):
        ep = self._serve(self._pack())
        self.assertEqual(speedtest.resolve_model_raw(ep, self.DEFAULT, model_id="qwen38-flash-next"), self.DEFAULT)

    def test_real_flash_next_keeps_its_name(self):
        ep = self._serve(self._pack(width=2560))
        self.assertEqual(speedtest.resolve_model_raw(ep, self.DEFAULT + " Q2_0"), self.DEFAULT + " Q2_0")
        self.assertIsNone(speedtest.basalt_name_notice(ep, self.DEFAULT))
        self.assertFalse(speedtest.basalt_name_unverified(ep, self.DEFAULT, "basalt"))

    def test_unreadable_pack_is_unverified(self):
        ep = self._serve("/no/such/file.basalt")
        self.assertTrue(speedtest.basalt_name_unverified(ep, self.DEFAULT, "basalt"))
        self.assertFalse(speedtest.basalt_name_unverified(ep, self.DEFAULT, "strata"))
        self.assertEqual(speedtest.resolve_model_raw(ep, self.DEFAULT, model_id="qwen4-35b-a3b"), "Qwen4-35B-A3B")


class WaitForServiceTests(unittest.TestCase):
    """没有模型时原地等待，模型启动后自动继续。"""
    EP = "http://127.0.0.1:8080/v1"

    def _wait(self, lines, scans=(), resolve=None, **kw):
        args = argparse.Namespace(api_key=None, model=None, **kw)
        err = io.StringIO()
        with mock.patch.object(speedtest, "_line_within", side_effect=list(lines)), \
                mock.patch.object(speedtest, "discover_endpoint", side_effect=list(scans)) as scan, \
                mock.patch.object(speedtest, "resolve_endpoint", side_effect=resolve), \
                mock.patch.object(speedtest, "flush_pending_input", return_value=0), \
                mock.patch.object(speedtest, "print_estimate_hint") as hint, \
                mock.patch.object(speedtest.sys.stdin, "isatty", return_value=True, create=True), \
                mock.patch("sys.stderr", err):
            got = speedtest.wait_for_service(args, "没找到服务")
        return got, scan, hint, err.getvalue()

    def test_continues_once_a_model_is_up(self):
        nothing, empty = RuntimeError("没找到服务"), RuntimeError("服务里没有加载模型")
        got, scan, hint, text = self._wait([None] * 5, [nothing, nothing, empty, empty, (self.EP, ["m"])])
        self.assertEqual(got, (self.EP, ["m"], None))
        self.assertEqual(scan.call_count, 5)
        hint.assert_not_called()
        self.assertEqual(text.count("没找到服务"), 1)   # 反复扫描不刷屏
        self.assertEqual(text.count("服务里没有加载模型"), 1)

    def test_typed_port_and_quit(self):
        got, scan, _hint, text = self._wait(["9", "8080"], resolve=[RuntimeError("连不上"), (self.EP, ["m"])])
        self.assertEqual(got, (self.EP, ["m"], None))
        self.assertIn("连不上", text)
        scan.assert_not_called()
        got, scan, hint, _text = self._wait(["q"])
        self.assertIsNone(got)
        hint.assert_called_once()

    def test_locked_server_asks_for_the_key(self):
        with mock.patch.object(speedtest, "_prompt_api_key_for_endpoint", return_value=(self.EP, ["m"], "k")) as ask:
            got = self._wait([None], [speedtest.AuthRequiredError(self.EP)])[0]
        self.assertEqual(got, (self.EP, ["m"], "k"))
        ask.assert_called_once()

    def test_macos_airplay_is_not_a_locked_server(self):
        class AirPlay(http.server.BaseHTTPRequestHandler):
            server_version, sys_version = "AirTunes/1015.8.1", ""

            def log_message(self, *a):
                pass

            def do_GET(self):
                self.send_response(403)
                self.send_header("Content-Length", "0")
                self.end_headers()

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), AirPlay)
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        with mock.patch.object(speedtest, "COMMON_ENDPOINTS", [f"http://127.0.0.1:{srv.server_address[1]}/v1"]), \
                mock.patch.object(speedtest, "_discover_listening_endpoints", return_value=[]):
            with self.assertRaises(RuntimeError) as cm:
                speedtest.discover_endpoint()
        self.assertNotIsInstance(cm.exception, speedtest.AuthRequiredError)

    def test_unrecognized_keyed_port_only_gets_a_mention(self):
        ep = _serve_routes(self, {"GET /v1/models": (401, {}), "GET /models": (401, {})})
        port = speedtest._port_of(ep)
        with mock.patch.object(speedtest, "COMMON_ENDPOINTS", []), \
                mock.patch.object(speedtest, "_discover_listening_endpoints", return_value=[ep]):
            with mock.patch.dict(speedtest._LISTEN_RANKS, {port: 3}, clear=True), self.assertRaises(RuntimeError) as cm:
                speedtest.discover_endpoint()   # 编辑器之类的内部端口
            self.assertNotIsInstance(cm.exception, speedtest.AuthRequiredError)
            self.assertIn(str(port), str(cm.exception))
            with mock.patch.dict(speedtest._LISTEN_RANKS, {port: 1}, clear=True), \
                    self.assertRaises(speedtest.AuthRequiredError):
                speedtest.discover_endpoint()   # llama-server 这类推理进程仍然要 Key

    def test_ctrl_c_quits_cleanly(self):
        got, _scan, hint, _text = self._wait([None], [KeyboardInterrupt()])
        self.assertIsNone(got)
        hint.assert_called_once()


class SavedNicknameTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = mock.patch.dict(os.environ, {"LLM_SPEEDTEST_CLIENT_ID_FILE": os.path.join(tmp.name, "client_id")})
        env.start()
        self.addCleanup(env.stop)

    def test_save_load_and_forget(self):
        self.assertIsNone(speedtest.load_saved_nickname())
        speedtest.save_nickname("  老曹 ")
        self.assertEqual(speedtest.load_saved_nickname(), "老曹")
        speedtest.save_nickname("")
        self.assertIsNone(speedtest.load_saved_nickname())
        self.assertFalse(os.path.exists(speedtest.get_nickname_path()))

    def _finish_run(self, answers, *flags):
        """跑到署名提问为止，返回上传的内容和署名提问的文案。"""
        prompts, left = [], iter(answers)

        def fake_input(prompt=""):
            prompts.append(prompt)
            return next(left)

        row = {"ctx_prompt": 1024, "tg_tps": 10.0, "pp_tps": 100.0, "ttft_ms": 5, "runs": 1, "source": "timings"}
        with mock.patch.object(speedtest, "resolve_endpoint", return_value=("http://127.0.0.1:9/v1", ["m"])), \
                mock.patch.object(speedtest, "run_interactive_wizard", return_value=("m", "1k")), \
                mock.patch.object(speedtest, "run_benchmark_tiers", return_value=[row]), \
                mock.patch.object(speedtest, "upload_payload", return_value=0) as up, \
                mock.patch("builtins.input", side_effect=fake_input), \
                mock.patch("sys.stdout", io.StringIO()), mock.patch("sys.stderr", io.StringIO()):
            speedtest.main(["--endpoint", "9", "--interactive", "--hw-raw", "x", *flags])
        return up.call_args[0][0], prompts[0]

    def test_terminal_reuses_changes_and_clears_the_name(self):
        self.assertEqual(self._finish_run(["老曹", "", ""])[0]["nickname"], "老曹")
        payload, prompt = self._finish_run(["", "", ""])
        self.assertEqual(payload["nickname"], "老曹")
        self.assertIn("老曹", prompt)
        self.assertEqual(self._finish_run(["新名字", "", ""])[0]["nickname"], "新名字")
        payload, prompt = self._finish_run(["", "", ""], "--anonymous")
        self.assertNotIn("nickname", payload)
        self.assertNotIn("新名字", prompt)
        self.assertEqual(speedtest.load_saved_nickname(), "新名字")
        self.assertNotIn("nickname", self._finish_run(["-", "", ""])[0])
        self.assertIsNone(speedtest.load_saved_nickname())

    def _web(self, **options):
        import ui
        srv, token = ui.create_ui_server(speedtest, "http://127.0.0.1:9/x", "", options=options)
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        return lambda path, body=None: speedtest.http_json(base + path, payload=body, headers={"X-Speedtest-Token": token})

    def test_web_and_terminal_share_the_name_and_the_page_rescans(self):
        call = self._web()
        call("/api/nickname", {"nickname": "老曹"})
        self.assertEqual(speedtest.load_saved_nickname(), "老曹")
        ep = "http://127.0.0.1:9/v1"
        with mock.patch.object(speedtest, "detect_hardware", return_value={}), \
                mock.patch.object(speedtest, "discover_endpoint",
                                  side_effect=[RuntimeError("没有"), speedtest.AuthRequiredError(ep), (ep, ["m-Q4_K_M"])]):
            init = call("/api/init")
            self.assertEqual((init["saved_nickname"], init["local_endpoint"]), ("老曹", None))
            locked = call("/api/scan", {})
            self.assertEqual((locked["local_endpoint"], locked["auth_endpoint"]), (None, ep))
            self.assertIn("API Key", locked["endpoint_error"])
            found = call("/api/scan", {})
        self.assertEqual((found["local_endpoint"], found["local_models"]), (ep, ["m-Q4_K_M"]))


class RetryAndReviewTests(unittest.TestCase):
    """没传上去的成绩下次启动时提醒补传；终端确认上传时按 v 才打印完整 JSON。"""
    URL = "http://127.0.0.1:9/submit"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = mock.patch.dict(os.environ, {"LLM_SPEEDTEST_CLIENT_ID_FILE": os.path.join(tmp.name, "client_id")})
        env.start()
        self.addCleanup(env.stop)

    def _payload(self, name="m"):
        return {"client_id": "c", "hardware": {}, "model": {"model_raw": name},
                "results": [{"ctx_prompt": 1024, "tg_tps": 50.0}]}

    def _upload(self, effect, flags="", path=None):
        path = path or speedtest.save_pending_payload(self._payload())
        with mock.patch.object(speedtest, "http_json", side_effect=effect), \
                mock.patch.object(speedtest, "print_upload_ceremony"), mock.patch("sys.stderr", io.StringIO()):
            speedtest.upload_payload(self._payload(), self.URL, None, path, retry_flags=flags)
        return path

    def _http_error(self, code):
        return speedtest.urllib.error.HTTPError(self.URL, code, "x", {}, io.BytesIO(b"{}"))

    def _offer(self, answer, effect=None):
        """返回 (提问次数, 发出去的内容)。"""
        sent = []

        def send(_url, payload=None, **_kw):
            sent.append(payload)
            if effect:
                raise effect
            return {"ok": True}

        with mock.patch("builtins.input", side_effect=answer if isinstance(answer, type) else lambda _p="": answer) as ask, \
                mock.patch.object(speedtest, "http_json", side_effect=send), \
                mock.patch.object(speedtest, "print_upload_ceremony"), mock.patch("sys.stderr", io.StringIO()):
            speedtest.offer_retries(self.URL, None)
        return ask.call_count, sent

    def test_only_failures_worth_retrying_are_remembered(self):
        speedtest.save_pending_payload(self._payload())   # 用户自己没上传的
        self.assertEqual(speedtest.find_retries(self.URL), [])
        self._upload(self._http_error(400))
        self.assertEqual(speedtest.find_retries(self.URL), [])
        a, b = self._upload(self._http_error(503)), self._upload(OSError("offline"))
        self.assertEqual([p for p, _d, _a in speedtest.find_retries(self.URL)], [a, b])
        self.assertEqual(speedtest.find_retries("https://other.example/submit"), [])
        self._upload(None, path=a)   # 传上去了就不再提醒
        self.assertEqual([p for p, _d, _a in speedtest.find_retries(self.URL)], [b])

    def test_enter_uploads_everything_and_keeps_anonymity(self):
        self._upload(OSError("offline"))
        self._upload(OSError("offline"), flags=" --anonymous")
        asked, sent = self._offer("")
        self.assertEqual((asked, len(sent)), (1, 2))
        self.assertIn("client_id", sent[0])
        self.assertNotIn("client_id", sent[1])
        self.assertEqual(self._offer("")[0], 0)

    def test_no_stops_reminding_but_keeps_the_file(self):
        path = self._upload(OSError("offline"))
        self.assertEqual(self._offer("n"), (1, []))
        self.assertEqual(self._offer("")[0], 0)
        self.assertTrue(os.path.exists(path))

    def test_ctrl_c_never_uploads_and_asks_again_next_time(self):
        self._upload(OSError("offline"))
        self.assertEqual(self._offer(KeyboardInterrupt), (1, []))
        self.assertEqual(len(speedtest.find_retries(self.URL)), 1)

    def test_still_offline_stops_after_the_first(self):
        self._upload(OSError("offline"))
        self._upload(OSError("offline"))
        self.assertEqual(len(self._offer("y", OSError("offline"))[1]), 1)
        self.assertEqual(len(speedtest.find_retries(self.URL)), 2)

    def _finish(self, answers, *flags):
        left, out = iter(answers), io.StringIO()
        with mock.patch.object(speedtest, "resolve_endpoint", return_value=("http://127.0.0.1:9/v1", ["m"])), \
                mock.patch.object(speedtest, "run_interactive_wizard", return_value=("m", "1k")), \
                mock.patch.object(speedtest, "run_benchmark_tiers", return_value=[
                    {"ctx_prompt": 1024, "tg_tps": 10.0, "pp_tps": 100.0, "ttft_ms": 5, "runs": 1, "source": "timings"}]), \
                mock.patch.object(speedtest, "upload_payload", return_value=0) as up, \
                mock.patch("builtins.input", side_effect=lambda _p="": next(left)), \
                mock.patch("sys.stdout", out), mock.patch("sys.stderr", io.StringIO()):
            speedtest.main(["--endpoint", "9", "--hw-raw", "x", *flags])
        return up.call_count, out.getvalue().count('"schema_version"')

    def test_json_is_shown_on_demand(self):
        self.assertEqual(self._finish(["", "", ""], "--interactive"), (1, 0))
        self.assertEqual(self._finish(["", "", "v", ""], "--interactive"), (1, 1))
        self.assertEqual(self._finish(["", "", "v", "n"], "--interactive"), (0, 1))
        # 没人看着提问时照旧完整打印
        self.assertEqual(self._finish([], "--yes"), (1, 1))
        self.assertEqual(self._finish([], "--interactive", "--dry-run"), (0, 1))


@unittest.skipIf(os.name == "nt" or not shutil.which("bash") or not shutil.which("curl"), "needs bash and curl")
class ShortCommandTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = os.path.realpath(tmp.name)
        self.web, self.inst = os.path.join(self.home, "web"), os.path.join(self.home, "my inst")
        self.bin = os.path.join(self.home, ".local", "bin")
        os.makedirs(self.web)
        self.script = os.path.join(os.path.dirname(os.path.abspath(speedtest.__file__)), "run.sh")
        shutil.copy(self.script, self.web)
        self._write(os.path.join(self.web, "speedtest.py"),
                    'CLIENT_VERSION = "1"\nimport os, sys\nprint("RAN", os.environ.get("LLM_SPEEDTEST_COMMAND"), sys.argv[1:])\n')
        self._write(os.path.join(self.web, "ui.py"), 'UI_VERSION = "1"\n')
        self._write(os.path.join(self.web, "prompt-corpus.txt"), "x")

    def _write(self, path, text):
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def _run(self, *cmd, on_path=True, **extra):
        # PATH 里只放系统目录和临时目录，不会写到真实的 /opt/homebrew/bin 等位置
        dirs = [os.path.dirname(sys.executable), "/usr/bin", "/bin"]
        dirs = [d for d in dirs if d not in ("/opt/homebrew/bin", "/usr/local/bin")]
        os.makedirs(os.path.join(self.home, "py"), exist_ok=True)
        link = os.path.join(self.home, "py", "python3")
        if not os.path.exists(link):
            os.symlink(sys.executable, link)
        path = [os.path.join(self.home, "py")] + ([self.bin] if on_path else []) + dirs
        env = {"HOME": self.home, "PATH": ":".join(path), "SHELL": "/bin/zsh", "LLM_SPEEDTEST_LANG": "zh",
               "LLM_SPEEDTEST_DIR": self.inst, "LLM_SPEEDTEST_BASE_URL": "file://" + self.web, **extra}
        p = subprocess.run(list(cmd) or ["bash", self.script], env=env, stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, encoding="utf-8", timeout=60, start_new_session=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return p.stdout

    def test_command_is_installed_and_starts_the_tool_again(self):
        os.makedirs(self.bin)
        out = self._run()
        self.assertIn("以后再测直接输入：llmspeed", out)
        self.assertIn("RAN llmspeed []", out)
        # 短命令自己记得安装目录（含空格），参数原样传过去
        out = self._run("llmspeed", "--note", "a b", LLM_SPEEDTEST_DIR="")
        self.assertIn("RAN llmspeed ['--note', 'a b']", out)
        self.assertNotIn("已添加短命令", out)

    def test_other_program_with_the_same_name_is_left_alone(self):
        os.makedirs(self.bin)
        other = os.path.join(self.bin, "llmspeed")
        self._write(other, "#!/bin/sh\necho other\n")
        os.chmod(other, 0o755)
        self.assertIn("RAN None", self._run())
        with open(other, encoding="utf-8") as f:
            self.assertIn("echo other", f.read())

    def test_profile_is_never_changed_without_asking(self):
        self.assertIn("RAN None", self._run(on_path=False))   # 没有终端可问
        self.assertFalse(os.path.exists(os.path.join(self.home, ".zshrc")))
        self.assertFalse(os.path.exists(self.bin))

    def test_opt_out(self):
        os.makedirs(self.bin)
        self.assertIn("RAN None", self._run(LLM_SPEEDTEST_NO_COMMAND="1"))
        self.assertEqual(os.listdir(self.bin), [])


if __name__ == "__main__":
    unittest.main()


class BenchmarkRobustnessTests(unittest.TestCase):
    """Mock OpenAI-compatible servers covering early EOS, missing usage, strict params and errors."""

    def _serve(self, mode: str):
        seen: List[Dict[str, Any]] = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                code, data = (200, {"data": [{"id": "Qwen3-8B-Q4_K_M"}]}) if self.path == "/v1/models" else (404, {})
                raw = json.dumps(data).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode("utf-8"))
                seen.append(body)
                if mode == "err500":
                    self.send_response(500)
                    self.end_headers()
                    self.wfile.write(b'{"error":"model not loaded"}')
                    return
                if mode == "strict" and "ignore_eos" in body:
                    self.send_response(400)
                    self.end_headers()
                    self.wfile.write(b'{"error":"unknown field ignore_eos"}')
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                n = body["max_tokens"]
                stop_at = n if body.get("ignore_eos") else min(n, 30)
                per_chunk = 4 if mode == "multi_chunk_no_usage" else 1
                if mode == "burst":  # 服务端缓冲后一次性返回全部 token（或返回缓存/假数据）
                    for _ in range(13):
                        self.wfile.write(f"data: {json.dumps({'choices': [{'delta': {'content': 'tok '}}]})}\n\n".encode("utf-8"))
                    usage = {"choices": [], "usage": {"prompt_tokens": 1000, "completion_tokens": 13}}
                    self.wfile.write(f"data: {json.dumps(usage)}\n\ndata: [DONE]\n\n".encode("utf-8"))
                    return
                time.sleep(0.02)  # 模拟读题耗时：1000 tok 瞬间返回会被判为读题速度不可信
                sent = 0
                while sent < stop_at:
                    k = min(per_chunk, stop_at - sent)
                    chunk = {"choices": [{"delta": {"content": "tok " * k}}]}
                    self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    sent += k
                    time.sleep(0.001 * k)
                if mode != "multi_chunk_no_usage":
                    usage = {"choices": [], "usage": {"prompt_tokens": 1000, "completion_tokens": sent}}
                    self.wfile.write(f"data: {json.dumps(usage)}\n\n".encode("utf-8"))
                self.wfile.write(b"data: [DONE]\n\n")

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        speedtest._NO_IGNORE_EOS_ENDPOINTS.clear()
        return f"http://127.0.0.1:{srv.server_address[1]}/v1", seen

    def test_ignore_eos_is_sent_so_generation_runs_full_length(self):
        ep, seen = self._serve("early_eos")
        r = speedtest.run_single_completion(ep, "m", "hello", 128)
        self.assertTrue(seen[0].get("ignore_eos"))
        self.assertEqual(r["gen_tokens"], 128)
        self.assertFalse(r["tokens_estimated"])

    def test_strict_server_rejecting_ignore_eos_falls_back_once(self):
        ep, seen = self._serve("strict")
        r1 = speedtest.run_single_completion(ep, "m", "hello", 128)
        r2 = speedtest.run_single_completion(ep, "m", "hello", 128)
        self.assertEqual([("ignore_eos" in b) for b in seen], [True, False, False])
        self.assertEqual(r1["gen_tokens"], 30)
        self.assertEqual(r2["gen_tokens"], 30)
        warns = speedtest.tier_quality_warnings([r1, r2], 128)
        self.assertTrue(any("不会计入速度天梯" in w for w in warns))

    def test_multi_token_chunks_without_usage_are_not_undercounted(self):
        ep, _ = self._serve("multi_chunk_no_usage")
        r = speedtest.run_single_completion(ep, "m", "hello", 256)
        # 64 chunks × 4 tokens: counting chunks alone would report 64 tokens (4× too slow)
        self.assertEqual(r["gen_tokens"], 256)
        self.assertTrue(r["tokens_estimated"])
        warns = speedtest.tier_quality_warnings([r], 256)
        self.assertTrue(any("未返回生成 token 数" in w for w in warns))

    def test_no_warnings_for_normal_tier(self):
        ep, _ = self._serve("early_eos")
        r = speedtest.run_single_completion(ep, "m", "hello", 256)
        self.assertEqual(speedtest.tier_quality_warnings([r], 256), [])

    def test_burst_response_is_flagged_as_invalid_timing(self):
        ep, _ = self._serve("burst")
        r = speedtest.run_single_completion(ep, "m", "hello", 256)
        self.assertTrue(r["burst"])
        self.assertEqual(speedtest.sample_timing_problem(r), "burst")
        warns = speedtest.tier_quality_warnings([r], 256)
        self.assertEqual(len(warns), 1)
        self.assertIn("计时无效", warns[0])

    def test_normal_stream_is_not_flagged(self):
        ep, _ = self._serve("early_eos")
        r = speedtest.run_single_completion(ep, "m", "hello", 64)
        self.assertFalse(r["burst"])
        self.assertIsNone(speedtest.sample_timing_problem(r))

    def test_implausible_speeds_are_flagged(self):
        self.assertEqual(speedtest.sample_timing_problem({"tg_tps": 12000.0, "pp_tps": 900.0}), "implausible_tg")
        self.assertEqual(speedtest.sample_timing_problem({"tg_tps": 60.0, "pp_tps": 1585054.77}), "implausible_pp")
        self.assertIsNone(speedtest.sample_timing_problem({"tg_tps": 60.0, "pp_tps": 9000.0}))
        # 半数以上轮次无效才判整档无效
        ok, bad = {"tg_tps": 60.0, "pp_tps": 900.0}, {"tg_tps": 12000.0, "pp_tps": 900.0}
        self.assertIsNone(speedtest.tier_timing_problem([ok, ok, bad]))
        self.assertEqual(speedtest.tier_timing_problem([ok, bad]), "implausible_tg")

    def test_cli_refuses_to_save_or_upload_when_all_timing_invalid(self):
        ep, _ = self._serve("burst")
        buf = io.StringIO()
        with mock.patch("sys.stderr", buf), mock.patch("sys.stdout", io.StringIO()) as out, \
                mock.patch.object(speedtest, "save_pending_payload") as save, \
                mock.patch.object(speedtest, "upload_payload") as up:
            code = speedtest.cli(["--endpoint", ep, "--ctx", "1k", "--runs", "1", "--yes",
                                  "--non-interactive", "--hw-id", "rtx4090", "--no-warmup"])
        self.assertEqual(code, 1)
        self.assertIn("所有档位计时均无效", buf.getvalue())
        self.assertNotIn("Traceback", buf.getvalue())
        save.assert_not_called()
        up.assert_not_called()

    def test_cli_turns_server_error_into_short_message(self):
        ep, _ = self._serve("err500")
        buf = io.StringIO()
        with mock.patch("sys.stderr", buf), mock.patch("sys.stdout", io.StringIO()):
            code = speedtest.cli(["--endpoint", ep, "--ctx", "1k", "--runs", "1", "--dry-run",
                                  "--non-interactive", "--hw-id", "rtx4090"])
        out = buf.getvalue()
        self.assertEqual(code, 1)
        self.assertIn("HTTP 500", out)
        self.assertIn("model not loaded", out)
        self.assertNotIn("Traceback", out)

    def test_cli_ctrl_c_exits_cleanly(self):
        buf = io.StringIO()
        with mock.patch.object(speedtest, "main", side_effect=KeyboardInterrupt), mock.patch("sys.stderr", buf):
            code = speedtest.cli([])
        self.assertEqual(code, 130)
        self.assertIn("已中断测速", buf.getvalue())

    def test_ui_server_rejects_foreign_host_header(self):
        import urllib.error
        import ui

        srv, tok = ui.create_ui_server(speedtest, "http://127.0.0.1:9/x", "")
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        port = srv.server_address[1]
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def _get(host):
            req = urllib.request.Request(f"http://127.0.0.1:{port}/", headers={"Host": host})
            try:
                with opener.open(req, timeout=5) as r:
                    return r.status, r.read().decode("utf-8")
            except urllib.error.HTTPError as e:
                return e.code, ""

        code, body = _get(f"attacker.example:{port}")
        self.assertEqual(code, 403)
        self.assertNotIn(tok, body)
        code, body = _get(f"127.0.0.1:{port}")
        self.assertEqual(code, 200)
        self.assertIn(tok, body)
        self.assertEqual(_get(f"localhost:{port}")[0], 200)


class HardwareSelectionTests(unittest.TestCase):
    """GPU counting for mixed cards, NVIDIA + AMD boxes and stale Windows adapters."""

    def _detect(self, outputs: Dict[str, str], os_name: str = "linux"):
        def fake_run_cmd(cmd, timeout=5.0):
            return outputs.get(cmd[0], "")

        with mock.patch.object(speedtest, "run_cmd", side_effect=fake_run_cmd), \
                mock.patch.object(speedtest, "normalize_os", return_value=os_name), \
                mock.patch.object(speedtest, "detect_ram_gb", return_value=64), \
                mock.patch.object(speedtest, "detect_cpu_raw", return_value="AMD Ryzen 9 9950X"), \
                mock.patch.object(speedtest, "detect_ram_type", return_value="DDR5"), \
                mock.patch("os.path.isdir", return_value=False):
            hw = speedtest.detect_hardware()
        return hw, list(speedtest.LAST_DETECT_NOTES)

    def test_radeon_780m_igpu(self):
        def detect(cpu, gpus, nv="", os_name="linux"):
            with mock.patch.object(speedtest, "run_cmd", side_effect=lambda c, timeout=5.0: nv if c[0] == "nvidia-smi" else ""), \
                    mock.patch.object(speedtest, "normalize_os", return_value=os_name), \
                    mock.patch.object(speedtest, "detect_ram_gb", return_value=27), \
                    mock.patch.object(speedtest, "detect_cpu_raw", return_value=cpu), \
                    mock.patch.object(speedtest, "detect_ram_type", return_value="DDR5"), \
                    mock.patch.object(speedtest, "detect_non_nvidia_gpus", return_value=gpus):
                return speedtest.detect_hardware()

        # Linux：lspci 里的 Phoenix 被跳过，只剩 CPU 名（天梯 #908–#911）
        hw = detect("AMD Ryzen 7 7840H", [])
        self.assertEqual((hw["kind"], hw["hw_id"], hw["hw_raw"]), ("unified", "radeon780m", "AMD Ryzen 7 7840H"))
        self.assertEqual(detect("AMD Ryzen 7 PRO 8840U", [("HawkPoint1", 4)])["hw_id"], "radeon780m")
        # 给核显划了 16GB 显存，也不算独立显卡
        self.assertEqual(detect("AMD Ryzen 7 8845HS", [("AMD Radeon 780M Graphics", 16)], os_name="windows")["hw_id"], "radeon780m")
        # 有独立显卡时按独立显卡算
        self.assertEqual(detect("AMD Ryzen 7 8700G", [("AMD Radeon 780M Graphics", 16), ("AMD Radeon RX 7900 XTX", 24)])["hw_id"], "rx7900xtx")
        self.assertIsNone(detect("AMD Ryzen 7 8700G", [("AMD Radeon RX 6400", 4)])["hw_id"])
        self.assertEqual(detect("AMD Ryzen 7 7840HS", [], nv="NVIDIA GeForce RTX 4090, 24564, 21000")["hw_id"], "rtx4090")
        # 别的核显、没有核显的 CPU 不受影响
        for cpu in ("AMD Ryzen 5 7640HS", "AMD Ryzen 7 7700X", "AMD Ryzen 7 7840HX"):
            self.assertIsNone(detect(cpu, [])["hw_id"], cpu)

    def test_aimax_igpu_is_not_a_discrete_card(self):
        def detect(cpu, gpus):
            with mock.patch.object(speedtest, "run_cmd", return_value=""), \
                    mock.patch.object(speedtest, "normalize_os", return_value="windows"), \
                    mock.patch.object(speedtest, "detect_ram_gb", return_value=16), \
                    mock.patch.object(speedtest, "detect_igpu_ram_gb", return_value=32), \
                    mock.patch.object(speedtest, "detect_cpu_raw", return_value=cpu), \
                    mock.patch.object(speedtest, "detect_ram_type", return_value="LPDDR5"), \
                    mock.patch.object(speedtest, "detect_non_nvidia_gpus", return_value=gpus):
                hw = speedtest.detect_hardware()
            return hw["kind"], hw["hw_id"], hw["ram_gb"]

        c388, c395 = "AMD RYZEN AI MAX+ 388 w/ Radeon 8060S", "AMD RYZEN AI MAX+ 395 w/ Radeon 8060S"
        # 天梯 #94：核显划了 16GB，以前被当成 16GB 独立显卡
        self.assertEqual(detect(c388, [("AMD Radeon(TM) 8060S Graphics", 16)]), ("unified", "aimax388", 32))
        self.assertEqual(detect(c395, [("AMD Radeon(TM) 8060S Graphics", 96)]), ("unified", "aimax395", 32))
        self.assertEqual(detect("AMD RYZEN AI MAX+ PRO 395", [("Strix Halo [Radeon Graphics / Radeon 8050S Graphics / Radeon 8060S Graphics]", 96)])[1], "aimax395")
        self.assertEqual(detect(c395, [("AMD Radeon Graphics", 64)])[1], "aimax395")
        self.assertEqual(detect(c388, [])[1], "aimax388")
        # 外接了独立显卡时按独立显卡算
        self.assertEqual(detect(c395, [("AMD Radeon(TM) 8060S Graphics", 96), ("AMD Radeon RX 7900 XTX", 24)])[:2], ("gpu", "rx7900xtx"))
        # 别的型号不套用
        self.assertIsNone(detect("AMD RYZEN AI MAX 385 w/ Radeon 8050S", [])[1])

    def test_igpu_reports_installed_ram(self):
        gb = 1024 ** 3

        def linux(os_ram, reserved, fallback):
            with mock.patch.object(speedtest, "_os_ram_gb", return_value=os_ram), \
                    mock.patch.object(speedtest, "amdgpu_vram_bytes", return_value=[round(x * gb) for x in reserved]):
                return speedtest.detect_igpu_ram_gb("linux", fallback)

        self.assertEqual(linux(27.2, [4], 27), 32)       # 天梯 #908–#911 这类机器
        self.assertEqual(linux(59.4, [4], 64), 64)       # 已经够接近标准容量时不能加成 68
        self.assertEqual(linux(30.6, [0.5], 32), 32)
        self.assertEqual(linux(31.0, [96], 32), 128)     # AI Max+ 395 划 96GB 给核显
        self.assertEqual(linux(27.2, [], 27), 27)        # 读不到划走多少就按系统可用的报，不猜
        self.assertEqual(linux(27.2, [4, 8], 27), 27)    # 两张 AMD 卡分不清，不加
        self.assertIsNone(linux(None, [4], None))

        with mock.patch.object(speedtest, "run_cmd", return_value=str(32 * gb)):
            self.assertEqual(speedtest.detect_igpu_ram_gb("windows", 16), 32)
        with mock.patch.object(speedtest, "run_cmd", return_value=""):
            self.assertEqual(speedtest.detect_igpu_ram_gb("windows", 27), 27)

        for cpu in ("AMD Ryzen 7 7840H", "AMD Ryzen AI Max+ 395"):
            with mock.patch.object(speedtest, "run_cmd", return_value=""), \
                    mock.patch.object(speedtest, "normalize_os", return_value="linux"), \
                    mock.patch.object(speedtest, "_os_ram_gb", return_value=27.2), \
                    mock.patch.object(speedtest, "amdgpu_vram_bytes", return_value=[4 * gb]), \
                    mock.patch.object(speedtest, "detect_cpu_raw", return_value=cpu):
                hw = speedtest.detect_hardware()
            self.assertEqual((hw["kind"], hw["ram_gb"]), ("unified", 32), cpu)

    def test_parse_nvidia_smi_handles_na_memory_used(self):
        gpus = speedtest.parse_nvidia_smi("NVIDIA GeForce RTX 4090, 24564, 21000\nNVIDIA GeForce RTX 3060, 12288, [N/A]\n")
        self.assertEqual(gpus[0], {"name": "NVIDIA GeForce RTX 4090", "vram_gb": 24, "used_mb": 21000})
        self.assertIsNone(gpus[1]["used_mb"])

    def test_mixed_models_are_not_counted_as_same_card(self):
        name, vram, count, others = speedtest.choose_gpu_group(
            [("NVIDIA GeForce RTX 3060", 12), ("NVIDIA GeForce RTX 4090", 24)]
        )
        self.assertEqual((name, vram, count), ("NVIDIA GeForce RTX 4090", 24, 1))
        self.assertEqual(others, ["NVIDIA GeForce RTX 3060"])

    def test_only_gpus_holding_the_model_are_counted(self):
        hw, notes = self._detect({"nvidia-smi": (
            "NVIDIA GeForce RTX 4090, 24564, 22000\n"
            "NVIDIA GeForce RTX 4090, 24564, 350\n"
        )})
        self.assertEqual(hw["gpu_count"], 1)
        self.assertTrue(any("1 张已加载模型" in n for n in notes))

    def test_two_identical_busy_gpus_count_as_two(self):
        hw, notes = self._detect({"nvidia-smi": (
            "NVIDIA GeForce RTX 4090, 24564, 20000\n"
            "NVIDIA GeForce RTX 4090, 24564, 19000\n"
        )})
        self.assertEqual(hw["gpu_count"], 2)
        self.assertEqual(notes, [])

    def test_idle_nvidia_plus_amd_dgpu_reports_the_amd_card(self):
        hw, notes = self._detect({
            "nvidia-smi": "NVIDIA GeForce RTX 5070 Ti, 16303, 420\n",
            "lspci": "03:00.0 VGA compatible controller: Advanced Micro Devices, Inc. [AMD/ATI] Navi 48 [Radeon AI PRO R9700] (rev c0)\n",
            "rocm-smi": "",
        })
        self.assertIn("R9700", hw["hw_raw"])
        self.assertTrue(any("未发现已加载的模型" in n for n in notes))

    def test_busy_nvidia_plus_amd_dgpu_reports_nvidia_with_note(self):
        hw, notes = self._detect({
            "nvidia-smi": "NVIDIA GeForce RTX 5070 Ti, 16303, 14000\n",
            "lspci": "03:00.0 VGA compatible controller: Advanced Micro Devices, Inc. [AMD/ATI] Navi 48 [Radeon AI PRO R9700] (rev c0)\n",
        })
        self.assertIn("5070 Ti", hw["hw_raw"])
        self.assertTrue(any("非 NVIDIA" in n for n in notes))

    def test_unknown_nvidia_usage_keeps_previous_behaviour(self):
        hw, _ = self._detect({
            "nvidia-smi": "NVIDIA GeForce RTX 5070 Ti, 16303, [N/A]\n",
            "lspci": "03:00.0 VGA compatible controller: Advanced Micro Devices, Inc. [AMD/ATI] Navi 48 [Radeon AI PRO R9700] (rev c0)\n",
        })
        self.assertIn("5070 Ti", hw["hw_raw"])

    def test_windows_lines_skip_nvidia_and_virtual_adapters(self):
        cands = speedtest.parse_windows_gpu_lines(
            "NVIDIA GeForce RTX 4090|25757220864\n"
            "Microsoft Basic Display Adapter|0\n"
            "AMD Radeon RX 7900 XTX|25753026560\n"
            "AMD Radeon RX 7900 XTX|25753026560\n"
        )
        self.assertEqual(cands, [("AMD Radeon RX 7900 XTX", 24), ("AMD Radeon RX 7900 XTX", 24)])

    def test_windows_query_starts_from_present_adapters(self):
        # Stale registry entries for removed cards must not be enumerated on their own
        self.assertIn("Win32_VideoController", speedtest._WIN_GPU_PS)
        self.assertLess(
            speedtest._WIN_GPU_PS.index("Get-CimInstance Win32_VideoController"),
            speedtest._WIN_GPU_PS.index("ForEach-Object"),
        )


class TierRunnerTests(unittest.TestCase):
    def test_long_context_timeout_scales_with_measured_prefill_speed(self):
        self.assertEqual(speedtest.estimate_tier_timeout(262144, None), 900.0)
        prev = {"ctx_prompt": 131072, "pp_tps": 300}
        self.assertAlmostEqual(speedtest.estimate_tier_timeout(262144, prev), 2741.44)
        self.assertEqual(speedtest.estimate_tier_timeout(262144, dict(prev, pp_tps=20000)), 900.0)
        self.assertEqual(speedtest.estimate_tier_timeout(262144, dict(prev, pp_tps=1)),
                         speedtest.MAX_REQUEST_TIMEOUT)

    def test_display_estimate_is_independent_of_socket_timeout(self):
        prev = {"ctx_prompt": 131072, "pp_tps": 300, "tg_tps": 50}
        seconds = speedtest.estimate_run_seconds(262144, 256, prev)
        self.assertAlmostEqual(seconds, 262144 / 300 * 1.15 + 256 / 50)
        for invalid in (None, {}, dict(prev, pp_tps=0), dict(prev, tg_tps=0), dict(prev, timing_invalid="burst")):
            self.assertIsNone(speedtest.estimate_run_seconds(262144, 256, invalid))

    def test_shared_runner_keeps_finished_tiers_and_uses_log_callback(self):
        lines: List[str] = []
        calls: List[Dict[str, Any]] = []

        def fake_bc(endpoint, model, target, gen, runs, **kw):
            calls.append({"target": target, "timeout": kw.get("timeout")})
            if target > 40000:
                raise RuntimeError("out of memory")
            return {"ctx_prompt": target, "pp_tps": 300.0, "tg_tps": 50.0, "gen_tokens": gen}, 5.6

        with mock.patch.object(speedtest, "benchmark_context", side_effect=fake_bc), \
                mock.patch.object(speedtest, "run_single_completion", return_value={"source": "timings"}) as warm:
            res = speedtest.run_benchmark_tiers(
                "http://127.0.0.1:1/v1", "m", [1024, 32768, 65536, 131072], 256, 3,
                warmup=True, log=lambda m, c=None: lines.append(m),
             code=False)
        self.assertEqual(warm.call_count, 2)  # 预热 + 分词比例校准
        self.assertEqual([r["ctx_prompt"] for r in res], [1024, 32768])
        self.assertEqual(len(calls), 3)  # stops after the 64k failure
        self.assertGreater(calls[2]["timeout"], 600.0)  # 64k timeout scaled from the 32k prefill speed
        self.assertTrue(any("停止更高档位" in ln for ln in lines))

    def test_invalid_tiers_are_dropped_and_kept_out_of_remeasure(self):
        lines: List[str] = []

        def fake_bc(endpoint, model, target, gen, runs, **kw):
            if target > 4096:
                return {"ctx_prompt": target, "pp_tps": 1.5e6, "tg_tps": 12000.0, "gen_tokens": 13,
                        "timing_invalid": "burst"}, 5.6
            return {"ctx_prompt": target, "pp_tps": 3000.0, "tg_tps": 50.0, "gen_tokens": gen}, 5.6

        with mock.patch.object(speedtest, "benchmark_context", side_effect=fake_bc) as bc:
            res = speedtest.run_benchmark_tiers("http://127.0.0.1:1/v1", "m", [1024, 32768], 256, 3,
                                                warmup=False, log=lambda m, c=None: lines.append(m), code=False)
        self.assertEqual([r["ctx_prompt"] for r in res], [1024])
        self.assertEqual(bc.call_count, 2)  # 1k 比无效的 32k「慢」也不触发重测
        self.assertTrue(any("[32k] 计时无效" in ln for ln in lines))

    def test_first_tier_failure_is_raised(self):
        with mock.patch.object(speedtest, "benchmark_context", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                speedtest.run_benchmark_tiers("http://127.0.0.1:1/v1", "m", [1024], 256, 3, warmup=False,
                                              log=lambda m, c=None: None, code=False)


class EdgeCaseTests(unittest.TestCase):
    """Pending review notices, saved payloads + --resubmit, busy server detection, multi-model hint."""

    def setUp(self):
        import os
        import tempfile

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        env = mock.patch.dict(os.environ, {"LLM_SPEEDTEST_CLIENT_ID_FILE": os.path.join(self._tmp.name, "client_id")})
        env.start()
        self.addCleanup(env.stop)

    def _server(self, routes):
        """routes: {(method, path): callable(body) -> (status, json_obj)}"""
        calls: List[str] = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def _handle(self, method):
                n = int(self.headers.get("Content-Length", "0") or 0)
                body = json.loads(self.rfile.read(n).decode("utf-8")) if n else None
                path = self.path.split("?")[0]
                calls.append(f"{method} {path}")
                fn = routes.get((method, path))
                status, obj = fn(body) if fn else (404, {"error": "not found"})
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                self._handle("GET")

            def do_POST(self):
                self._handle("POST")

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{srv.server_address[1]}", calls

    def test_review_notice_explains_flagged_and_dropped(self):
        notes = speedtest.review_notice({
            "results": [
                {"ctx_tier": "1k", "status": "flagged", "flag_reason": "outlier_vs_median:5.95x"},
                {"ctx_tier": "32k", "status": "approved"},
            ],
            "dropped": [{"index": 2, "error": "results[2] 数值字段无效或超出范围"}],
        })
        self.assertEqual(len(notes), 2)
        self.assertIn("[1k]", notes[0])
        self.assertIn("明显高于同配置其他用户", notes[0])
        self.assertIn("存疑成绩", notes[0])
        self.assertIn("暂不参与排名", notes[0])
        self.assertIn("1 档数据未通过", notes[1])
        self.assertEqual(speedtest.review_notice({"results": [{"status": "approved"}]}), [])

    def test_server_error_codes_follow_ui_language(self):
        body = {"ok": False, "code": "text_too_long", "error": "nickname 不能超过 20 个字符",
                "params": {"field": "nickname", "max": 20}}
        with mock.patch.object(speedtest, "LANG", "zh"):
            self.assertEqual(speedtest.server_error_text(json.dumps(body).encode()), "nickname 不能超过 20 个字符")
        with mock.patch.object(speedtest, "LANG", "en"):
            self.assertEqual(speedtest.server_error_text(json.dumps(body).encode()), "Nickname must be at most 20 characters")
            # 认不出的码、旧服务端没有 code、不是 JSON：都退回原文
            self.assertEqual(speedtest.server_error_text({"code": "future_code", "error": "新错误"}), "新错误")
            self.assertEqual(speedtest.server_error_text({"error": "提交过于频繁"}), "提交过于频繁")
            self.assertEqual(speedtest.server_error_text(b"Bad Gateway"), "Bad Gateway")
            self.assertEqual(speedtest.server_error_text({"code": "rate_limited", "error": "提交过于频繁，请一小时后再试", "params": {"limit": 10}}),
                             "Too many uploads from your network; please try again in an hour")
            notes = speedtest.review_notice({
                "results": [{"ctx_tier": "1k", "status": "approved"}],
                "notices": ["署名「ITBanana 官方」包含保留字（如官方、管理员、ITBANANA），已改为匿名展示", "旧服务端的中文提示"],
                "notice_items": [{"code": "nickname_reserved", "params": {"nickname": "ITBanana 官方"}}],
                "dropped": [{"index": 2, "code": "tier_out_of_range", "error": "results[2] 数值字段无效或超出范围"}],
            })
            self.assertIn('"ITBanana 官方" contains a reserved word', notes[0])
            self.assertEqual(notes[1], "旧服务端的中文提示")
            self.assertIn("results[2] has invalid or out-of-range numbers", notes[2])
            self.assertNotIn("数值字段", notes[2])

    def test_upload_failure_shows_english_error_from_code(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                data = json.dumps({"ok": False, "code": "rate_limited", "error": "提交过于频繁，请一小时后再试"}).encode()
                self.send_response(429)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        err = io.StringIO()
        with mock.patch.object(speedtest, "LANG", "en"), mock.patch("sys.stderr", err):
            rc = speedtest.upload_payload({"hardware": {}, "model": {}}, f"http://127.0.0.1:{srv.server_address[1]}/submit", None)
        self.assertEqual(rc, 1)
        self.assertIn("Upload failed (HTTP 429): Too many uploads from your network", err.getvalue())

    def test_ceremony_shows_pending_review_instead_of_congrats(self):
        payload = {"hardware": {"hw_raw": "RTX 4090"}, "software": {}, "model": {"model_raw": "m"},
                   "results": [{"ctx_prompt": 1024, "tg_tps": 1000}]}
        resp = {"record_id": 9, "results": [{"ctx_tier": "1k", "status": "flagged", "flag_reason": "unknown_hw_id:rtx9090"}]}
        buf = io.StringIO()
        with mock.patch("sys.stderr", buf):
            speedtest.print_upload_ceremony(payload, resp, None)
        out = buf.getvalue()
        self.assertIn("暂不参与排名", out)
        self.assertIn("查看我的成绩", out)
        self.assertIn("硬件型号还没有收录", out)
        self.assertNotIn("成功上榜", out)

    def test_failed_upload_is_saved_and_resubmit_uploads_it(self):
        state = {"fail": True, "got": []}

        def submit(body):
            if state["fail"]:
                return 503, {"ok": False, "error": "服务暂时不可用"}
            state["got"].append(body)
            return 200, {"ok": True, "record_id": 1, "results": [{"id": 1, "status": "approved", "ctx_tier": "1k"}]}

        base, _ = self._server({("POST", "/submit"): submit})
        payload = {"schema_version": 1, "hardware": {"hw_raw": "x"}, "model": {"model_raw": "m"},
                   "results": [{"ctx_prompt": 1024, "tg_tps": 50}]}
        path = speedtest.save_pending_payload(payload)
        self.assertTrue(path and path.endswith(".json"))

        buf = io.StringIO()
        with mock.patch("sys.stderr", buf):
            code = speedtest.upload_payload(payload, f"{base}/submit", None, saved_path=path)
        self.assertEqual(code, 1)
        self.assertIn("--resubmit", buf.getvalue())
        self.assertEqual(speedtest.find_latest_pending(), path)

        state["fail"] = False
        with mock.patch("sys.stderr", io.StringIO()):
            code = speedtest.cli(["--resubmit", "--submit-url", f"{base}/submit", "--stats-url", ""])
        self.assertEqual(code, 0)
        self.assertEqual(state["got"][0]["results"][0]["tg_tps"], 50)
        self.assertIsNone(speedtest.find_latest_pending())  # marked as uploaded

        with mock.patch("sys.stderr", io.StringIO()) as err:
            self.assertEqual(speedtest.cli(["--resubmit"]), 1)
        self.assertIn("没有找到待上传的成绩", err.getvalue())

    def test_server_busy_reads_llamacpp_slots(self):
        base, _ = self._server({("GET", "/slots"): lambda b: (200, [{"id": 0, "is_processing": True}, {"id": 1, "is_processing": False}])})
        self.assertTrue(speedtest.server_busy(f"{base}/v1"))
        base2, _ = self._server({("GET", "/slots"): lambda b: (200, [{"id": 0, "state": 0}])})
        self.assertFalse(speedtest.server_busy(f"{base2}/v1"))
        base3, _ = self._server({})
        self.assertIsNone(speedtest.server_busy(f"{base3}/v1"))  # /slots disabled or not llama.cpp

    def test_busy_warning_is_emitted_before_benchmark(self):
        lines: List[str] = []
        with mock.patch.object(speedtest, "server_busy", return_value=True), \
                mock.patch.object(speedtest, "benchmark_context", return_value=({"ctx_prompt": 1024, "pp_tps": 1}, 5.6)):
            speedtest.run_benchmark_tiers("http://127.0.0.1:1/v1", "m", [1024], 64, 1, warmup=False,
                                          log=lambda m, c=None: lines.append(m), code=False)
        self.assertTrue(any("正在处理其他请求" in ln for ln in lines))

    def test_non_interactive_run_names_the_model_and_warns_about_others(self):
        def chat(body):
            return 200, {}

        base, _ = self._server({("GET", "/v1/models"): lambda b: (200, {"data": [{"id": "model-a"}, {"id": "model-b"}]})})
        err = io.StringIO()
        with mock.patch("sys.stderr", err), mock.patch("sys.stdout", io.StringIO()), \
                mock.patch.object(speedtest, "run_benchmark_tiers", return_value=[]):
            speedtest.cli(["--endpoint", f"{base}/v1", "--non-interactive", "--dry-run", "--hw-id", "rtx4090"])
        out = err.getvalue()
        self.assertIn("测试模型：", out)
        self.assertIn("model-a", out)
        self.assertIn("--model", out)


class ServerNoticeTests(unittest.TestCase):
    def test_nickname_notice_and_sybil_reason_are_shown(self):
        notes = speedtest.review_notice({
            "results": [{"ctx_tier": "1k", "status": "flagged", "flag_reason": "too_many_client_ids:4"}],
            "notices": ["署名「ITBANANA官方」包含保留字（如官方、管理员、ITBANANA），已改为匿名展示"],
        })
        self.assertTrue(any("多个匿名 ID" in n for n in notes))
        self.assertTrue(any("已改为匿名展示" in n for n in notes))

    def test_notice_only_keeps_congrats_title(self):
        payload = {"hardware": {"hw_raw": "RTX 4090"}, "software": {}, "model": {"model_raw": "m"},
                   "results": [{"ctx_prompt": 1024, "tg_tps": 170}]}
        resp = {"record_id": 3, "results": [{"ctx_tier": "1k", "status": "approved"}],
                "notices": ["署名「官方」包含保留字（如官方、管理员、ITBANANA），已改为匿名展示"]}
        buf = io.StringIO()
        with mock.patch("sys.stderr", buf):
            speedtest.print_upload_ceremony(payload, resp, None)
        out = buf.getvalue()
        self.assertNotIn("暂不参与排名", out)
        self.assertIn("已改为匿名展示", out)


class PrefillEstimateTests(unittest.TestCase):
    """Engines without server timings: subtract the fixed per-request overhead from TTFT."""

    def _serve(self, overhead_s=0.15, prefill_tps=5000.0, with_timings=False):
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode("utf-8"))
                prompt_tokens = max(1, round(len(body["messages"][0]["content"]) / speedtest.DEFAULT_CHARS_PER_TOKEN))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                time.sleep(overhead_s + prompt_tokens / prefill_tps)  # 固定开销 + 真实读题耗时
                n = body["max_tokens"]
                for _ in range(n):
                    self.wfile.write(b'data: {"choices":[{"delta":{"content":"tok "}}]}\n\n')
                    self.wfile.flush()
                    time.sleep(0.001)
                final = {"choices": [], "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": n}}
                if with_timings:
                    final["timings"] = {"prompt_n": prompt_tokens, "predicted_n": n,
                                        "prompt_per_second": prefill_tps, "predicted_per_second": 900.0}
                self.wfile.write(f"data: {json.dumps(final)}\n\n".encode("utf-8"))
                self.wfile.write(b"data: [DONE]\n\n")

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{srv.server_address[1]}/v1"

    def test_overhead_correction_brings_1k_prefill_close_to_truth(self):
        ep = self._serve(overhead_s=0.15, prefill_tps=5000.0)
        overhead = speedtest.measure_ttft_overhead(ep, "m")
        self.assertIsNotNone(overhead)
        self.assertAlmostEqual(overhead, 0.15, delta=0.06)
        prompt = speedtest.build_prompt(1024, "t")
        raw = speedtest.run_single_completion(ep, "m", prompt, 8)
        fixed = speedtest.run_single_completion(ep, "m", prompt, 8, ttft_overhead_s=overhead)
        self.assertLess(raw["pp_tps"], 5000 * 0.7)  # 不扣开销：明显低估
        self.assertGreater(fixed["pp_tps"], 5000 * 0.8)  # 扣除后接近真实 5000
        self.assertLess(fixed["pp_tps"], 5000 * 1.25)
        self.assertEqual(raw["ttft_ms"] // 50, fixed["ttft_ms"] // 50)  # 首字时间本身照实上报，不做修改

    def test_unreliable_overhead_falls_back_to_plain_ttft(self):
        ep = self._serve(overhead_s=0.0, prefill_tps=200000.0)
        r = speedtest.run_single_completion(ep, "m", speedtest.build_prompt(1024, "t"), 8, ttft_overhead_s=10.0)
        self.assertGreater(r["pp_tps"], 0)
        self.assertLess(r["pp_tps"], 200000 * 1.5)

    def test_no_probe_when_server_reports_timings(self):
        ep = self._serve(with_timings=True)
        self.assertIsNone(speedtest.measure_ttft_overhead(ep, "m"))
        r = speedtest.run_single_completion(ep, "m", "hello", 8, ttft_overhead_s=0.15)
        self.assertEqual(r["source"], "timings")
        self.assertEqual(r["pp_tps"], 5000.0)

    def test_runner_measures_overhead_only_for_sse_engines(self):
        lines: List[str] = []
        ep = self._serve(overhead_s=0.1, prefill_tps=8000.0)
        res = speedtest.run_benchmark_tiers(ep, "m", [1024], 16, 1, warmup=True, log=lambda m, c=None: lines.append(m), code=False)
        self.assertTrue(any("固定开销约" in ln for ln in lines))
        self.assertGreater(res[0]["pp_tps"], 8000 * 0.75)

        lines2: List[str] = []
        ep2 = self._serve(with_timings=True)
        speedtest.run_benchmark_tiers(ep2, "m", [1024], 16, 1, warmup=True, log=lambda m, c=None: lines2.append(m), code=False)
        self.assertFalse(any("固定开销约" in ln for ln in lines2))


class CeremonyLayoutTests(unittest.TestCase):
    """The card must never be wider than the terminal (borders would wrap and the box falls apart)."""

    def _render(self, cols):
        payload = {
            "hardware": {"hw_raw": "AMD Radeon AI PRO R9700", "cpu_raw": "AMD Ryzen 7 5700X", "kind": "gpu", "ram_gb": 64, "ram_type": "DDR4"},
            "software": {}, "model": {"model_raw": "qwen3.8-flash-next-iq3_s", "quant": "GSQ-RCO IQ3_S"},
            "results": [{"ctx_prompt": c, "tg_tps": 100.0, "pp_tps": 3000.0, "ttft_ms": 9000.0} for c in (1024, 32768, 65536, 131072, 262144)],
        }
        resp = {"record_id": 65, "total_samples": 60, "total_contributors": 5, "ranking": {
            "same_hw_rank": 1, "same_hw_total": 4, "same_hw_median": 116.9, "vs_median_pct": 4,
            "same_model_rank": 1, "same_model_total": 5, "gap_to_first": 0, "submitted_tg": 120.3,
            "personal_best": 121, "is_personal_best": False, "vs_personal_best": -0.7, "personal_best_record_id": 51,
            "ladder_url": "https://itbanana.com/llm-speed?highlight=65"}}
        stats = {"group": {"tg_min": 114.6, "tg_max": 121, "tg_median": 116.9, "contributors": 4}}
        buf = io.StringIO()
        with mock.patch.object(speedtest, "_terminal_columns", return_value=cols), mock.patch("sys.stderr", buf):
            speedtest.print_upload_ceremony(payload, resp, stats)
        return [ln for ln in buf.getvalue().splitlines() if ln.strip()]

    def test_card_fits_narrow_terminal_and_keeps_url_whole(self):
        for cols in (80, 100, 120):
            lines = self._render(cols)
            widths = {speedtest._display_width(ln) for ln in lines if ln.startswith(("╔", "╠", "╟", "╚"))}
            self.assertEqual(len(widths), 1, cols)
            self.assertLessEqual(max(widths), cols, cols)
            for ln in lines:
                self.assertLessEqual(speedtest._display_width(ln), cols, (cols, ln))
            self.assertTrue(any(ln.strip() == "https://itbanana.com/llm-speed?highlight=65" or ln.strip().endswith("https://itbanana.com/llm-speed?highlight=65") for ln in lines))
            joined = "".join(ln.strip() for ln in lines)
            self.assertIn("未刷新纪录", joined)
            self.assertIn("查看本次成绩 #65", joined)

    def test_wrap_display_handles_cjk_and_ansi(self):
        line = "  ★ " + speedtest._c("同配置同模型速度排名", "1;33") + "：第 1 / 4 名（个人最佳较同配置中位 116.9 tok/s +4%） · 本次较个人历史最佳低 0.7 tok/s（最佳 121 tok/s），未刷新纪录"
        parts = speedtest._wrap_display(line, 60)
        self.assertGreater(len(parts), 1)
        for p in parts:
            self.assertLessEqual(speedtest._display_width(p), 60)
        self.assertEqual(speedtest.strip_ansi("".join(p.strip() for p in parts)).replace(" ", ""),
                         speedtest.strip_ansi(line).replace(" ", ""))


class TitleSemanticsTests(unittest.TestCase):
    """首位开荒 / 刷新个人纪录 / 卫冕 / 新王登基 must reflect what actually happened."""

    payload = {"hardware": {"hw_raw": "GPU"}, "software": {}, "model": {"model_raw": "m"},
               "results": [{"ctx_prompt": 1024, "tg_tps": 1}]}

    def _out(self, ranking, **resp_extra):
        base = {"same_model_rank": 1, "same_model_total": 5, "gap_to_first": 0, "is_personal_best": True,
                "vs_personal_best": 0, "personal_best_record_id": 9}
        resp = {"record_id": 9, "total_samples": 69, "total_contributors": 2, "ranking": {**base, **ranking}, **resp_extra}
        buf = io.StringIO()
        with mock.patch("sys.stderr", buf), mock.patch.object(speedtest, "_terminal_columns", return_value=200):
            speedtest.print_upload_ceremony(self.payload, resp, None)
        return buf.getvalue()

    def test_5070ti_case_sole_returning_user_is_new_pb_not_pioneer(self):
        out = self._out({"same_hw_rank": 1, "same_hw_total": 1, "submitted_tg": 71.8, "personal_best": 71.8,
                         "prev_personal_best": 71.6, "vs_prev_best": 0.2, "was_top": True})
        self.assertNotIn("首位开荒", out)
        self.assertNotIn("首个基准", out)
        self.assertIn("刷新个人纪录", out)
        self.assertIn("+0.2 tok/s", out)
        self.assertNotIn("仅你一人", out)

    def test_r9700_case_already_top_is_defend_not_new_king(self):
        out = self._out({"same_hw_rank": 1, "same_hw_total": 2, "same_hw_median": 121.2, "vs_median_pct": 2,
                         "submitted_tg": 123.6, "personal_best": 123.6,
                         "prev_personal_best": 121.0, "vs_prev_best": 2.6, "was_top": True})
        self.assertNotIn("新王登基", out)
        self.assertIn("卫冕榜首", out)
        self.assertIn("+2.6 tok/s", out)

    def test_overtaking_someone_else_is_new_king(self):
        out = self._out({"same_hw_rank": 1, "same_hw_total": 3, "submitted_tg": 125, "personal_best": 125,
                         "prev_personal_best": 115, "vs_prev_best": 10, "was_top": False})
        self.assertIn("新王登基", out)

    def test_first_ever_on_config_is_pioneer(self):
        out = self._out({"same_hw_rank": 1, "same_hw_total": 1, "submitted_tg": 60, "personal_best": 60,
                         "prev_personal_best": None, "vs_prev_best": None, "was_top": False})
        self.assertIn("首位开荒", out)
        self.assertIn("同配置首个基准", out)

    def test_runner_up_improving_own_record(self):
        out = self._out({"same_hw_rank": 2, "same_hw_total": 3, "gap_to_first": 4, "submitted_tg": 110,
                         "personal_best": 110, "prev_personal_best": 105, "vs_prev_best": 5, "was_top": False})
        self.assertIn("刷新个人纪录", out)
        self.assertIn("距同配置第一仅差 4 tok/s", out)

    def test_community_counts_are_hidden_for_now(self):
        ranking = {"same_hw_rank": 2, "same_hw_total": 8, "same_model_rank": 3, "same_model_total": 60, "gap_to_first": 4}
        group = {"group": {"tg_min": 1, "tg_max": 2, "tg_median": 1.5, "contributors": 8}}
        for lang in ("zh", "en"):
            for shown in (False, True):
                buf = io.StringIO()
                with mock.patch("sys.stderr", buf), mock.patch.object(speedtest, "_terminal_columns", return_value=200), \
                        mock.patch.object(speedtest, "LANG", lang), \
                        mock.patch.object(speedtest, "SHOW_COMMUNITY_COUNTS", shown):
                    speedtest.print_upload_ceremony(self.payload, {
                        "record_id": 9, "total_runs": 159, "total_contributors": 23, "contributor_no": 7, "ranking": ranking}, group)
                out = speedtest.strip_ansi(buf.getvalue())
                self.assertIn({"zh": "第 2", "en": "#2"}[lang], out)
                self.assertIn("1.5 tok/s", out)
                for count in ("159", "23", "/ 8" if lang == "zh" else "of 8", "8 位" if lang == "zh" else "8 testers"):
                    self.assertEqual(count in out, shown, (lang, count, out))

    @mock.patch.object(speedtest, "SHOW_COMMUNITY_COUNTS", True)
    def test_contributor_line_says_which_contributor_you_are(self):
        out = self._out({"same_hw_rank": 1, "same_hw_total": 1, "prev_personal_best": None},
                        total_runs=23, contributor_no=1)
        self.assertIn("全站已汇聚 23 次真实测速（2 位贡献者），你是第 1 位加入的贡献者", out)
        self.assertNotIn("感谢第 2 位贡献者", out)
        old = self._out({"same_hw_rank": 1, "same_hw_total": 1})
        self.assertIn("条测速记录，来自 2 位贡献者", old)


class RemeasureTests(unittest.TestCase):
    """A tier slower than a longer-context tier is re-measured once (256k never), best result kept."""

    def _run(self, tg_by_ctx, rerun_tg):
        calls: List[int] = []
        lines: List[str] = []

        def fake_bc(endpoint, model, target, gen, runs, **kw):
            calls.append(target)
            first = calls.count(target) == 1
            tg = tg_by_ctx[target] if first else rerun_tg.get(target, tg_by_ctx[target])
            return {"ctx_prompt": target, "tg_tps": tg, "pp_tps": 3000.0, "gen_tokens": 256, "runs": 1 if target >= 65536 else 3}, 5.6

        ctxs = list(tg_by_ctx)
        with mock.patch.object(speedtest, "benchmark_context", side_effect=fake_bc), \
                mock.patch.object(speedtest, "server_busy", return_value=False), \
                mock.patch.object(speedtest, "measure_ttft_overhead", return_value=None):
            res = speedtest.run_benchmark_tiers("http://127.0.0.1:1/v1", "m", ctxs, 256, 3, ctx_limit=300000,
                                                warmup=False, log=lambda m, c=None: lines.append(m), code=False)
        return res, calls, lines

    def test_r9700_case_64k_dip_is_remeasured_and_better_result_kept(self):
        # #70 的真实数据：64k 87.5 比 256k 91.3 低 4.2%
        tg = {1024: 123.6, 32768: 107.05, 65536: 87.5, 131072: 89.3, 262144: 91.3}
        res, calls, lines = self._run(tg, {65536: 100.2})
        self.assertEqual(calls.count(65536), 2)
        self.assertEqual(calls.count(262144), 1)  # 256k 不重测
        self.assertEqual(calls.count(131072), 1)  # 128k 比 256k 只低 2.2%，在正常波动范围内
        r64 = next(r for r in res if r["ctx_prompt"] == 65536)
        self.assertEqual(r64["tg_tps"], 100.2)
        self.assertEqual(r64["runs"], 2)
        self.assertTrue(any("正在重测该档一次" in ln for ln in lines))
        self.assertTrue(any("采用重测成绩 100.2" in ln for ln in lines))

    def test_remeasure_keeps_original_when_not_better(self):
        tg = {1024: 120, 65536: 85, 131072: 92}
        res, calls, lines = self._run(tg, {65536: 84})
        self.assertEqual(calls.count(65536), 2)
        self.assertEqual(next(r for r in res if r["ctx_prompt"] == 65536)["tg_tps"], 85)
        self.assertTrue(any("保留原成绩 85" in ln for ln in lines))

    def test_normal_small_wiggle_and_monotonic_curves_are_not_remeasured(self):
        # 5070 Ti 的真实数据：32k 63.65 比 64k 65.3 低 2.6%，属于正常波动
        tg = {1024: 71.8, 32768: 63.65, 65536: 65.3, 131072: 64.3}
        _, calls, lines = self._run(tg, {})
        self.assertEqual(len(calls), 4)
        self.assertFalse(any("重测" in ln for ln in lines))

    def test_no_max_wait_wording_in_logs(self):
        lines: List[str] = []
        with mock.patch.object(speedtest, "benchmark_context",
                               side_effect=lambda e, m, t, g, r, **kw: ({"ctx_prompt": t, "tg_tps": 50.0, "pp_tps": 100.0}, 5.6)), \
                mock.patch.object(speedtest, "server_busy", return_value=False), \
                mock.patch.object(speedtest, "measure_ttft_overhead", return_value=None):
            speedtest.run_benchmark_tiers("http://127.0.0.1:1/v1", "m", [1024, 262144], 256, 1, ctx_limit=300000,
                                          warmup=False, log=lambda m, c=None: lines.append(m), code=False)
        self.assertFalse(any("预计" in ln or "分钟" in ln for ln in lines))
        self.assertFalse(any("最长等待" in ln for ln in lines))


class OllamaNativeTimingTests(unittest.TestCase):
    """Ollama: prefer native /api/chat engine timings over client-side SSE estimates."""

    def _serve(self, native: bool = True):
        seen: List[str] = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def _json(self, code, data):
                raw = json.dumps(data).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if self.path == "/api/version":
                    self._json(200, {"version": "0.12.0"})
                elif self.path == "/api/ps":
                    self._json(200, {"models": [{"name": "qwen3:8b", "context_length": 32768}]})
                elif self.path == "/v1/models":
                    self._json(200, {"data": [{"id": "qwen3:8b"}]})
                else:
                    self._json(404, {})

            def do_POST(self):
                seen.append(self.path)
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode("utf-8"))
                if self.path == "/api/chat" and not native:
                    self._json(404, {"error": "not found"})
                    return
                self.send_response(200)
                self.end_headers()
                if self.path == "/api/chat":
                    n = body["options"]["num_predict"]
                    for i in range(n):
                        self.wfile.write((json.dumps({"message": {"content": "tok "}, "done": False}) + "\n").encode())
                    final = {"message": {"content": ""}, "done": True, "prompt_eval_count": 1000,
                             "prompt_eval_duration": 500_000_000, "eval_count": n, "eval_duration": 1_000_000_000}
                    self.wfile.write((json.dumps(final) + "\n").encode())
                else:
                    for _ in range(body["max_tokens"]):
                        self.wfile.write(f"data: {json.dumps({'choices': [{'delta': {'content': 'tok '}}]})}\n\n".encode())
                    self.wfile.write(b"data: [DONE]\n\n")

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        speedtest._OLLAMA_NATIVE_ROOTS.clear()
        speedtest._NO_IGNORE_EOS_ENDPOINTS.clear()
        return f"http://127.0.0.1:{srv.server_address[1]}/v1", seen

    def test_native_timings_are_used(self):
        ep, seen = self._serve()
        r = speedtest.run_single_completion(ep, "qwen3:8b", "hello", 64)
        self.assertEqual(seen, ["/api/chat"])
        self.assertEqual(r["source"], "timings")
        self.assertEqual(r["tg_tps"], 64.0)
        self.assertEqual(r["pp_tps"], 2000.0)
        self.assertEqual(r["prompt_tokens"], 1000)
        self.assertFalse(r["tokens_estimated"])

    def test_ctx_limit_from_api_ps(self):
        ep, _ = self._serve()
        self.assertEqual(speedtest.detect_server_ctx_limit(ep), 32768)

    def test_falls_back_to_openai_when_native_missing(self):
        ep, seen = self._serve(native=False)
        r = speedtest.run_single_completion(ep, "qwen3:8b", "hello", 64)
        self.assertEqual(seen[0], "/api/chat")
        self.assertEqual(seen[-1], "/v1/chat/completions")
        self.assertEqual(r["source"], "sse")

    def test_non_ollama_server_is_not_detected(self):
        speedtest._OLLAMA_NATIVE_ROOTS.clear()
        self.assertIsNone(speedtest.ollama_native_root("http://127.0.0.1:1/v1"))


class BasaltAndMtpTests(unittest.TestCase):
    """Basalt (Blackwell-only Strata fork) detection, MTP recording and mixed-GPU reporting."""

    def test_basalt_name_wins_over_strata(self):
        self.assertEqual(speedtest.infer_engine_from_text("basalt"), "basalt")
        self.assertEqual(speedtest.infer_engine_from_text("Basalt (a Strata fork)"), "basalt")
        self.assertEqual(speedtest.infer_engine_from_text("strata.exe"), "strata")

    def test_basalt_model_file_is_not_reported_as_strata(self):
        with mock.patch.object(speedtest, "is_local_endpoint", return_value=False):
            self.assertEqual(
                speedtest.infer_engine_auto("http://127.0.0.1:8080/v1", "Qwen3.8-FN-GSQ-RCO-Q2.basalt"), "basalt"
            )
            # 只有模型名带 GSQ-RCO 且没有其它线索时才兜底为 Strata
            self.assertEqual(speedtest.infer_engine_auto("http://127.0.0.1:8080/v1", "Qwen3.8-FN-gsq-rco"), "strata")

    def test_gsq_rco_process_signal_beats_model_name_fallback(self):
        with mock.patch.object(speedtest, "is_local_endpoint", return_value=True), \
                mock.patch.object(speedtest, "_detect_local_process_engine", return_value="basalt"):
            self.assertEqual(speedtest.infer_engine_auto("http://127.0.0.1:8080/v1", "Qwen3.8-FN-gsq-rco"), "basalt")

    def test_draft_stats_and_mtp_inference(self):
        self.assertEqual(speedtest._draft_stats({"draft_n": 100, "draft_n_accepted": 77}),
                         {"draft_n": 100, "draft_accepted": 77})
        self.assertEqual(speedtest._draft_stats({}), {})
        self.assertTrue(speedtest.infer_mtp_from_results([{"tg_tps": 1}, {"draft_accept_rate": 0.7}]))
        self.assertIsNone(speedtest.infer_mtp_from_results([{"tg_tps": 1}]))

    def _detect(self, smi: str):
        def fake_run_cmd(cmd, timeout=5.0):
            return smi if cmd[0] == "nvidia-smi" else ""

        with mock.patch.object(speedtest, "run_cmd", side_effect=fake_run_cmd), \
                mock.patch.object(speedtest, "normalize_os", return_value="linux"), \
                mock.patch.object(speedtest, "detect_ram_gb", return_value=32), \
                mock.patch.object(speedtest, "detect_cpu_raw", return_value="AMD Ryzen 9 9950X"), \
                mock.patch.object(speedtest, "detect_ram_type", return_value="DDR5"), \
                mock.patch("os.path.isdir", return_value=False):
            speedtest.LAST_DETECT_NOTES.clear()
            hw = speedtest.detect_hardware()
        return hw, list(speedtest.LAST_DETECT_NOTES)

    def test_busy_5090_plus_5060ti_is_reported_as_mix(self):
        hw, notes = self._detect("NVIDIA GeForce RTX 5090, 32607, 30000\nNVIDIA GeForce RTX 5060 Ti, 16311, 14000\n")
        self.assertIn("5090", hw["hw_raw"])
        self.assertEqual([m["count"] for m in hw["gpu_mix"]], [1, 1])
        self.assertIn("5060 Ti", hw["gpu_mix"][1]["name"])
        self.assertEqual([m["hw_id"] for m in hw["gpu_mix"]], ["rtx5090", "rtx5060ti16"])
        self.assertEqual(speedtest.format_gpu_mix(hw["gpu_mix"]), "RTX 5090 + RTX 5060 Ti")
        self.assertTrue(any("混搭" in n for n in notes))

    def test_idle_second_card_is_not_a_mix(self):
        hw, _ = self._detect("NVIDIA GeForce RTX 5090, 32607, 30000\nNVIDIA GeForce RTX 5060 Ti, 16311, 300\n")
        self.assertNotIn("gpu_mix", hw)


class EstimateHintTests(unittest.TestCase):
    """测不了速时引导到配置选择器：只打印链接，交互且非 SSH 时才询问打开浏览器。"""

    def _run(self, interactive, env, answer=""):
        err = io.StringIO()
        with mock.patch.dict("os.environ", env, clear=False), \
             mock.patch("sys.stderr", err), \
             mock.patch("builtins.input", return_value=answer) as m_input, \
             mock.patch("webbrowser.open") as m_open:
            speedtest.print_estimate_hint(interactive=interactive)
        return err.getvalue(), m_input, m_open

    def test_non_interactive_only_prints(self):
        out, m_input, m_open = self._run(False, {})
        self.assertIn("https://itbanana.com/llm-hardware", out)
        self.assertIn("暂时测不了实测速度", out)
        m_input.assert_not_called()
        m_open.assert_not_called()

    def test_interactive_enter_opens_browser(self):
        with mock.patch.dict("os.environ", {}, clear=False):
            import os
            os.environ.pop("SSH_CONNECTION", None)
            _, m_input, m_open = self._run(True, {}, answer="")
        m_input.assert_called_once()
        m_open.assert_called_once_with("https://itbanana.com/llm-hardware")

    def test_interactive_n_skips_browser(self):
        import os
        os.environ.pop("SSH_CONNECTION", None)
        _, _, m_open = self._run(True, {}, answer="n")
        m_open.assert_not_called()

    def test_ssh_never_prompts_or_opens(self):
        out, m_input, m_open = self._run(True, {"SSH_CONNECTION": "1.2.3.4 5 6.7.8.9 22"})
        self.assertIn("https://itbanana.com/llm-hardware", out)
        m_input.assert_not_called()
        m_open.assert_not_called()

    def test_empty_endpoint_prints_hint_and_keeps_exit_code(self):
        server = http.server.HTTPServer(("127.0.0.1", 0), _EmptyModelsHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            err = io.StringIO()
            with mock.patch("sys.stderr", err), mock.patch("webbrowser.open") as m_open:
                rc = speedtest.main([
                    "--endpoint", f"http://127.0.0.1:{server.server_port}/v1",
                    "--non-interactive", "--hw-id", "rtx4090",
                ])
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(rc, 1)
        self.assertIn("https://itbanana.com/llm-hardware", err.getvalue())
        m_open.assert_not_called()


class _EmptyModelsHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"object": "list", "data": []}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class ResolveEndpointEmptyModelsTests(unittest.TestCase):
    def test_connected_but_no_models_says_so(self):
        server = http.server.HTTPServer(("127.0.0.1", 0), _EmptyModelsHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with self.assertRaises(RuntimeError) as ctx:
                speedtest.resolve_endpoint(f"http://127.0.0.1:{server.server_port}/v1")
        finally:
            server.shutdown()
            server.server_close()
        msg = str(ctx.exception)
        self.assertIn("未加载任何模型", msg)
        self.assertNotIn("连不上", msg)
        self.assertNotIn("None", msg)


# ---------------------------------------------------------------------------
# 推理服务自报信息（引擎 / 版本 / 量化 / KV / 草稿器）的识别
# ---------------------------------------------------------------------------
def _serve_routes(testcase, routes, model="m", draft=None, uploaded=None):
    """Start a fake local inference server.

    routes: {"GET /path": (status, body)}; body is a dict/list (JSON) or str (sent as-is, text/html if it starts with '<').
    draft: (draft_n, draft_n_accepted) to put into the streamed llama.cpp-style timings, or None."""
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def _send(self, code, body):
            if isinstance(body, (dict, list)):
                raw, ctype = json.dumps(body).encode("utf-8"), "application/json"
            else:
                raw = str(body).encode("utf-8")
                ctype = "text/html" if str(body).lstrip().startswith("<") else "text/plain"
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            key = f"GET {self.path}"
            if key in routes:
                self._send(*routes[key])
            elif self.path in ("/v1/models", "/models") and "*" not in routes:
                self._send(200, {"data": [{"id": model}]})
            elif "*" in routes:
                self._send(*routes["*"])
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0") or 0)) or b"{}")
            key = f"POST {self.path}"
            if self.path.endswith("/submit") and uploaded is not None:
                uploaded.append(body)
                self._send(200, {"ok": True, "id": "x"})
                return
            if key in routes:
                self._send(*routes[key])
                return
            if self.path == "/v1/chat/completions":
                n = int(body.get("max_tokens") or 16)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for _ in range(n):
                    self.wfile.write(f"data: {json.dumps({'choices': [{'delta': {'content': 'tok '}}]})}\n\n".encode())
                timings = {"prompt_n": 100, "prompt_ms": 100.0, "prompt_per_second": 1000.0,
                           "predicted_n": n, "predicted_ms": 1000.0, "predicted_per_second": 50.0}
                if draft:
                    timings.update(draft_n=draft[0], draft_n_accepted=draft[1])
                final = {"choices": [{"delta": {}, "finish_reason": "length"}], "timings": timings}
                self.wfile.write(f"data: {json.dumps(final)}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")
                return
            self._send(404, {"error": "not found"})

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    testcase.addCleanup(srv.server_close)
    testcase.addCleanup(srv.shutdown)
    speedtest._PROBE_RESULT_CACHE.clear()
    return f"http://127.0.0.1:{srv.server_address[1]}/v1"


STRATA_ROUTES = {
    "GET /health": (200, {"status": "ok", "service": "strata", "model": "qwen3.8-flash-next-iq3_s"}),
    "GET /props": (200, {"default_generation_settings": {"n_ctx": 262144}, "total_slots": 1,
                         "model_alias": "qwen3.8-flash-next-iq3_s",
                         "model_path": "/home/u/models/Qwen3.8-Flash-Next-GSQ-RCO-IQ3_S-00001-of-00002.gguf",
                         "build_info": "Strata 0.1.58"}),
    "GET /metrics": (200, {"engine": {"version": "0.1.58", "kv": "int8", "spec": 6, "mtp_max": 4,
                                      "drafting": "mtp", "drafting_note": ""}}),
}


class SelfReportProbeTests(unittest.TestCase):
    def test_strata_reports_engine_version_kv_and_drafter(self):
        ep = _serve_routes(self, STRATA_ROUTES, model="qwen3.8-flash-next-iq3_s")
        rep = speedtest.probe_server(ep, "qwen3.8-flash-next-iq3_s")
        self.assertEqual(rep["engine"], "strata")
        self.assertEqual(rep["engine_version"], "0.1.58")
        self.assertEqual(rep["kv"], "int8")
        self.assertEqual(rep["drafter"], "mtp")
        self.assertEqual(speedtest.detect_server_quant(ep, "qwen3.8-flash-next-iq3_s"), "GSQ-RCO IQ3_S")
        self.assertEqual(speedtest.infer_engine_auto(ep, "qwen3.8-flash-next-iq3_s"), "strata")

    def test_strata_drafting_off(self):
        routes = dict(STRATA_ROUTES)
        routes["GET /metrics"] = (200, {"engine": {"version": "0.1.58", "kv": "int8", "drafting": "off"}})
        ep = _serve_routes(self, routes)
        self.assertEqual(speedtest.probe_server(ep, "m")["drafter"], "off")

    def test_maya_is_not_mistaken_for_strata(self):
        # Maya's /props calls itself "Strata <version>"; /health and /v1/status say who it really is
        routes = {
            "GET /health": (200, {"status": "ok", "model": "glm-5.3-flash", "model_label": "GLM-5.3-Flash · Maya-S24",
                                  "version": "1.1.85", "mcp_tools": False, "api_key": False}),
            "GET /v1/status": (200, {"service": "maya", "model": "glm-5.3-flash", "engine": "0.3.1"}),
            "GET /props": (200, {"model_alias": "glm-5.3-flash", "build_info": "Strata 0.3.1",
                                 "default_generation_settings": {"n_ctx": 131072}}),
            "GET /metrics": (200, {"engine": {"version": "0.3.1", "kv": "int8", "speculation": []}}),
        }
        ep = _serve_routes(self, routes, model="glm-5.3-flash")
        rep = speedtest.probe_server(ep, "glm-5.3-flash")
        self.assertEqual(rep["runtime"], "maya")
        self.assertEqual(rep["engine"], "maya")
        self.assertEqual(rep["engine_version"], "1.1.85")
        self.assertEqual(rep["drafter"], "off")
        self.assertEqual(rep["quant"], "Maya-S24")
        self.assertEqual(speedtest.infer_engine_auto(ep, "glm-5.3-flash"), "maya")
        self.assertEqual(speedtest.detect_server_model_id(ep, "glm-5.3-flash"), "glm-53-flash")
        self.assertEqual(speedtest.detect_server_quant(ep, "glm-5.3-flash"), "Maya-S24")

    def test_maya_speculation_list(self):
        routes = {
            "GET /health": (200, {"model_label": "MiniMax M3.1 · Maya-XS", "version": "1.1.85", "mcp_tools": True}),
            "GET /metrics": (200, {"engine": {"speculation": ["DSpark", "Lookup"]}}),
        }
        ep = _serve_routes(self, routes)
        self.assertEqual(speedtest.probe_server(ep, "m")["drafter"], "dspark+lookup")

    def test_basalt_quant_keeps_file_prefix(self):
        routes = {
            "GET /health": (200, {"status": "ok", "service": "basalt", "model": "qwen3.8-flash-next-iq3-xxs"}),
            "GET /props": (200, {"model_alias": "qwen3.8-flash-next-iq3-xxs",
                                 "model_path": "D:/m/Qwen3.8-Flash-Next-GSQ-RCO-IQ3_XXS.gguf"}),
            "GET /metrics": (200, {"engine": {"version": "0.5.7", "kv": "int8", "quant": "IQ3_XXS",
                                              "spec": 8, "mtp_max": 8}}),
        }
        ep = _serve_routes(self, routes, model="qwen3.8-flash-next-iq3-xxs")
        rep = speedtest.probe_server(ep, "qwen3.8-flash-next-iq3-xxs")
        self.assertEqual(rep["engine"], "basalt")
        self.assertEqual(rep["engine_version"], "0.5.7")
        self.assertNotIn("drafter", rep)   # Basalt does not report its drafter: left to the draft stats
        self.assertEqual(speedtest.detect_server_quant(ep, "qwen3.8-flash-next-iq3-xxs"), "GSQ-RCO IQ3_XXS")

    def test_sglang_server_info(self):
        routes = {"GET /get_server_info": (200, {
            "model_path": "Qwen/Qwen3.6-27B-FP8", "quantization": "fp8", "kv_cache_dtype": "fp8_e5m2",
            "speculative_algorithm": None, "version": "0.6.1"})}
        ep = _serve_routes(self, routes, model="Qwen/Qwen3.6-27B-FP8")
        rep = speedtest.probe_server(ep, "Qwen/Qwen3.6-27B-FP8")
        self.assertEqual((rep["engine"], rep["engine_version"], rep["kv"], rep["quant"], rep["drafter"]),
                         ("sglang", "0.6.1", "fp8", "fp8", "off"))
        self.assertEqual(speedtest.detect_server_quant(ep, "Qwen/Qwen3.6-27B-FP8"), "FP8")

    def test_sglang_nextn_is_mtp(self):
        routes = {"GET /server_info": (200, {"speculative_algorithm": "NEXTN", "kv_cache_dtype": "auto"})}
        ep = _serve_routes(self, routes)
        rep = speedtest.probe_server(ep, "m")
        self.assertEqual(rep["drafter"], "mtp")
        self.assertNotIn("kv", rep)        # "auto" is not a precision

    def test_vllm_prometheus_text(self):
        metrics = ('# HELP vllm:cache_config_info Information of the LLMEngine CacheConfig\n'
                   'vllm:cache_config_info{block_size="16",cache_dtype="fp8",gpu_memory_utilization="0.9"} 1.0\n')
        routes = {"GET /metrics": (200, metrics), "GET /version": (200, {"version": "0.11.2"})}
        ep = _serve_routes(self, routes)
        rep = speedtest.probe_server(ep, "m")
        self.assertEqual((rep["engine"], rep["engine_version"], rep["kv"]), ("vllm", "0.11.2", "fp8"))
        self.assertNotIn("drafter", rep)

    def test_ollama_show_quant_and_no_drafter(self):
        routes = {"GET /api/version": (200, {"version": "0.12.0"}),
                  "POST /api/show": (200, {"details": {"family": "qwen3", "quantization_level": "Q4_K_M"}})}
        ep = _serve_routes(self, routes, model="qwen3:8b")
        rep = speedtest.probe_server(ep, "qwen3:8b")
        self.assertEqual((rep["runtime"], rep["engine"], rep["engine_version"], rep["quant"], rep["drafter"]),
                         ("ollama", "llamacpp", "0.12.0", "Q4_K_M", "off"))

    def test_lmstudio_mlx_backend(self):
        routes = {"GET /api/v0/models": (200, {"data": [
            {"id": "other", "compatibility_type": "mlx", "quantization": "8bit"},
            {"id": "qwen3-8b-mlx", "compatibility_type": "mlx", "quantization": "4bit"}]})}
        ep = _serve_routes(self, routes, model="qwen3-8b-mlx")
        rep = speedtest.probe_server(ep, "qwen3-8b-mlx")
        self.assertEqual((rep["runtime"], rep["engine"], rep["quant"]), ("lmstudio-mlx", "mlx", "4bit"))

    def test_html_frontend_is_ignored(self):
        # A desktop app's web front end answers every path with 200 + HTML: it is not an inference API
        ep = _serve_routes(self, {"*": (200, "<!doctype html><html><body>app</body></html>")})
        self.assertEqual(speedtest.probe_server(ep, "m"), {})
        with self.assertRaises(RuntimeError):
            speedtest.resolve_endpoint(ep)

    def test_plain_llamacpp_reports_nothing_extra(self):
        routes = {"GET /props": (200, {"build_info": "b6123-abcdef0", "default_generation_settings": {"n_ctx": 4096},
                                       "total_slots": 1, "model_path": "/m/x.gguf"}),
                  "GET /health": (200, {"status": "ok"})}
        ep = _serve_routes(self, routes)
        rep = speedtest.probe_server(ep, "m")
        self.assertNotIn("engine", rep)
        self.assertEqual(rep["engine_version"], "b6123")
        self.assertEqual(speedtest.infer_engine_auto(ep, "m"), "llamacpp")   # old shape guess still applies

    def test_remote_endpoints_are_never_probed(self):
        with mock.patch.object(speedtest, "_urlopen", side_effect=AssertionError("must not call")):
            self.assertEqual(speedtest.probe_server("http://192.168.1.5:8080/v1", "m"), {})


class DrafterAndQuantHelpersTests(unittest.TestCase):
    def test_normalize_drafter(self):
        n = speedtest.normalize_drafter
        self.assertEqual(n("mtp"), "mtp")
        self.assertEqual(n("NEXTN"), "mtp")
        self.assertEqual(n("EAGLE3"), "eagle")
        self.assertEqual(n("DFlash2"), "dflash2")
        self.assertEqual(n([]), "off")
        self.assertEqual(n(["MTP", "Lookup"]), "mtp+lookup")
        self.assertEqual(n("off"), "off")
        self.assertEqual(n(None), None)
        self.assertEqual(n(False), "off")
        self.assertEqual(n("mtp+lookup"), "mtp+lookup")

    def test_merge_quant(self):
        m = speedtest.merge_quant
        self.assertEqual(m("GSQ-RCO IQ3_XXS", "IQ3_XXS"), "GSQ-RCO IQ3_XXS")
        self.assertEqual(m("UD-Q4_K_XL", "Q4_K_XL"), "UD-Q4_K_XL")
        self.assertEqual(m("IQ3_S", "Q4_K_M"), "Q4_K_M")     # the engine's own report wins
        self.assertEqual(m(None, "Maya-S24"), "Maya-S24")
        self.assertEqual(m("IQ3_S", None), "IQ3_S")


class ProbeRulesTests(unittest.TestCase):
    def setUp(self):
        self._saved = (speedtest._PROBE_RULES_CACHE, speedtest._PROBE_RULES_SOURCE, os.environ.get("LLM_SPEEDTEST_PROBE_RULES"))

    def tearDown(self):
        speedtest._PROBE_RULES_CACHE, speedtest._PROBE_RULES_SOURCE, env = self._saved
        os.environ["LLM_SPEEDTEST_PROBE_RULES"] = env or "builtin"
        speedtest._PROBE_RESULT_CACHE.clear()

    def test_repo_file_matches_builtin(self):
        path = os.path.join(os.path.dirname(os.path.abspath(speedtest.__file__)), "probe-rules.json")
        with open(path, encoding="utf-8") as f:
            self.assertEqual(json.load(f), speedtest.BUILTIN_PROBE_RULES)
        self.assertEqual(speedtest.sanitize_probe_rules(speedtest.BUILTIN_PROBE_RULES), speedtest.BUILTIN_PROBE_RULES)

    def test_sanitize_drops_unsafe_rules(self):
        data = {"version": 1, "rules": [
            {"field": "drafter", "post": "/models/load", "body": {}, "key": "x"},   # state-changing POST
            {"field": "drafter", "get": "http://evil.example/x", "key": "x"},     # not a local path
            {"field": "drafter", "get": "/../etc", "key": "x"},
            {"field": "nope", "get": "/metrics", "key": "x"},
            {"field": "kv", "get": "/metrics", "key": "engine.kv", "map": "eval"},
            {"field": "kv", "get": "/metrics", "key": "engine.kv_dtype"},
            {"field": "quant", "post": "/api/show", "body": {"model": "{model}"}, "key": "q"},
        ]}
        out = speedtest.sanitize_probe_rules(data)
        self.assertEqual([r.get("get") or r.get("post") for r in out["rules"]], ["/metrics", "/api/show"])
        self.assertIsNone(speedtest.sanitize_probe_rules({"version": 99, "rules": data["rules"]}))
        self.assertIsNone(speedtest.sanitize_probe_rules({"version": 1, "rules": []}))

    def test_remote_rules_replace_builtin_and_bad_ones_fall_back(self):
        remote = {"version": 1, "rules": [{"field": "kv", "get": "/metrics", "key": "engine.kv_dtype"}]}
        rules_ep = _serve_routes(self, {"GET /probe-rules": (200, remote), "GET /bad": (200, "<html></html>")})
        root = rules_ep[:-3]
        os.environ["LLM_SPEEDTEST_PROBE_RULES"] = f"{root}/probe-rules"
        speedtest._PROBE_RULES_CACHE = None
        self.assertEqual(speedtest.load_probe_rules()["rules"], remote["rules"])
        self.assertEqual(speedtest._PROBE_RULES_SOURCE, "remote")
        # the new field name is followed without a new release
        ep = _serve_routes(self, {"GET /metrics": (200, {"engine": {"kv_dtype": "q8_0"}})})
        self.assertEqual(speedtest.probe_server(ep, "m").get("kv"), "q8_0")

        os.environ["LLM_SPEEDTEST_PROBE_RULES"] = f"{root}/bad"
        speedtest._PROBE_RULES_CACHE = None
        self.assertIs(speedtest.load_probe_rules(), speedtest.BUILTIN_PROBE_RULES)
        self.assertEqual(speedtest._PROBE_RULES_SOURCE, "builtin")


    def test_older_server_copy_is_not_used(self):
        # the site's copy may lag behind a new release: it must not take away the new engines' rules
        rule = {"field": "kv", "get": "/metrics", "key": "engine.kv_dtype"}
        now = speedtest.PROBE_RULES_REVISION
        os.environ["LLM_SPEEDTEST_PROBE_RULES"] = ""
        for revision, source in ((None, "builtin"), (now - 1, "builtin"), (now, "remote"), (now + 1, "remote")):
            body = {"version": 1, "rules": [rule]}
            if revision is not None:
                body["revision"] = revision
            ep = _serve_routes(self, {"GET /probe-rules": (200, body)})
            speedtest._PROBE_RULES_CACHE = None
            with mock.patch.object(speedtest, "DEFAULT_PROBE_RULES_URL", ep[:-3] + "/probe-rules"):
                speedtest.load_probe_rules()
            self.assertEqual(speedtest._PROBE_RULES_SOURCE, source, revision)


class ApplySelfReportTests(unittest.TestCase):
    def _args(self, **kw):
        import argparse
        base = dict(api_key=None, engine=None, engine_version=None, kv_cache=None, quant=None, drafter=None, mtp=None)
        base.update(kw)
        return argparse.Namespace(**base)

    def test_fills_blanks_and_records_sources(self):
        ep = _serve_routes(self, STRATA_ROUTES, model="qwen3.8-flash-next-iq3_s")
        args = self._args()
        speedtest.apply_self_report(args, ep, "qwen3.8-flash-next-iq3_s")
        self.assertEqual((args.engine, args.engine_version, args.kv_cache, args.quant, args.drafter, args.mtp),
                         ("strata", "0.1.58", "int8", "GSQ-RCO IQ3_S", "mtp", "true"))
        self.assertEqual(speedtest.build_detected_from(args),
                         {"engine": "server", "engine_version": "server", "quant": "name", "kv": "server",
                          "mtp": "server"})
        self.assertEqual(speedtest.describe_mtp(args), "开启（MTP）")

    def test_user_values_win(self):
        ep = _serve_routes(self, STRATA_ROUTES)
        args = self._args(kv_cache="q8_0", mtp="false")
        speedtest.apply_self_report(args, ep, "m")
        self.assertEqual(args.kv_cache, "q8_0")
        self.assertEqual(args.mtp, "false")
        self.assertIsNone(args.drafter)
        det = speedtest.build_detected_from(args)
        self.assertEqual((det["kv"], det["mtp"]), ("user", "user"))
        self.assertEqual(speedtest.describe_mtp(args), "关闭")


class MultiServiceDiscoveryTests(unittest.TestCase):
    def test_all_services_are_kept_and_chooser_picks(self):
        a = _serve_routes(self, {"GET /health": (200, {"service": "basalt"})}, model="basalt-model")
        b = _serve_routes(self, {"GET /health": (200, {"service": "strata"})}, model="strata-model")
        seen = {}

        def chooser(hits, auth):
            seen["hits"] = [ep for ep, _m in hits]
            return hits[1][0]

        with mock.patch.object(speedtest, "COMMON_ENDPOINTS", [a]), \
             mock.patch.object(speedtest, "_discover_listening_endpoints", return_value=[b]):
            ep, models = speedtest.discover_endpoint(chooser=chooser)
        self.assertEqual((ep, models), (b, ["strata-model"]))
        self.assertEqual(seen["hits"], [a, b])
        self.assertEqual(speedtest.other_running_services(b), [a])
        self.assertIn("strata", speedtest.describe_service(b, ["strata-model"]))

        # without a chooser the common port still comes first
        with mock.patch.object(speedtest, "COMMON_ENDPOINTS", [a]), \
             mock.patch.object(speedtest, "_discover_listening_endpoints", return_value=[b]):
            self.assertEqual(speedtest.discover_endpoint()[0], a)

    def test_choosing_a_keyed_service_asks_for_the_key(self):
        a = _serve_routes(self, {}, model="open-model")
        locked = _serve_routes(self, {"GET /v1/models": (401, {"error": "key"}), "GET /models": (401, {"error": "key"}),
                                      "GET /health": (200, {"service": "basalt", "model": "other-model"})})
        with mock.patch.object(speedtest, "COMMON_ENDPOINTS", [a]), \
             mock.patch.object(speedtest, "_discover_listening_endpoints", return_value=[locked]):
            with self.assertRaises(speedtest.AuthRequiredError) as cm:
                speedtest.discover_endpoint(chooser=lambda hits, auth: auth[0])
        self.assertEqual(speedtest._port_of(cm.exception.endpoint), speedtest._port_of(locked))
        self.assertEqual(speedtest.other_running_services(a), [speedtest.LAST_DISCOVERY["auth"][0]])


class SelfReportEndToEndTests(unittest.TestCase):
    HW = ["--hw-id", "r9700", "--hw-raw", "AMD Radeon AI PRO R9700", "--gpu-count", "1", "--vram-gb", "32",
          "--ram-gb", "64", "--ram-type", "DDR4", "--ram-channels", "2"]

    def _run(self, routes, model, draft=None, extra=()):
        uploaded: List[Dict[str, Any]] = []
        ep = _serve_routes(self, routes, model=model, draft=draft, uploaded=uploaded)
        root = ep[:-3]
        with mock.patch("sys.stderr", io.StringIO()) as err, mock.patch("sys.stdout", io.StringIO()):
            rc = speedtest.main(["--endpoint", ep, *self.HW, "--ctx", "1k", "--gen-tokens", "64", "--runs", "1",
                                 "--no-warmup", "--yes", "--anonymous",
                                 "--submit-url", f"{root}/api/llm-speedtest/submit",
                                 "--stats-url", f"{root}/api/llm-speedtest/stats", *extra])
        self.assertEqual(rc, 0, err.getvalue())
        self.assertEqual(len(uploaded), 1)
        return uploaded[0], err.getvalue()

    def test_strata_payload_is_fully_auto_detected(self):
        p, log = self._run(STRATA_ROUTES, "qwen3.8-flash-next-iq3_s", draft=(74, 66))
        sw = p["software"]
        self.assertEqual((sw["engine"], sw["engine_version"], sw["kv_cache"], sw["mtp"], sw["drafter"]),
                         ("strata", "0.1.58", "int8", True, "mtp"))
        self.assertEqual(sw["detected_from"]["mtp"], "server")
        self.assertEqual(p["model"]["quant"], "GSQ-RCO IQ3_S")
        self.assertEqual(p["model"]["model_id"], "qwen38-flash-next")
        self.assertIn("投机解码 开启（MTP）", log)

    def test_server_says_off_but_drafts_seen(self):
        routes = dict(STRATA_ROUTES)
        routes["GET /metrics"] = (200, {"engine": {"version": "0.1.58", "kv": "int8", "drafting": "off"}})
        p, log = self._run(routes, "qwen3.8-flash-next-iq3_s", draft=(10, 8))
        self.assertTrue(p["software"]["mtp"])
        self.assertIsNone(p["software"]["drafter"])
        self.assertEqual(p["software"]["detected_from"]["mtp"], "timings")
        self.assertIn("已按实测记为", log)
        self.assertNotIn("其它推理服务", log)

    def test_basalt_mtp_from_draft_stats(self):
        routes = {"GET /health": (200, {"service": "basalt"}),
                  "GET /metrics": (200, {"engine": {"version": "0.5.7", "kv": "int8", "quant": "IQ3_XXS"}})}
        p, _log = self._run(routes, "qwen3.8-flash-next-iq3-xxs", draft=(50, 40))
        sw = p["software"]
        self.assertEqual((sw["engine"], sw["mtp"], sw["drafter"], sw["detected_from"]["mtp"]),
                         ("basalt", True, None, "timings"))
        self.assertEqual(p["model"]["quant"], "IQ3_XXS")

    def test_interactive_basalt_quick_check_skips_the_question(self):
        routes = {"GET /health": (200, {"service": "basalt"}),
                  "GET /metrics": (200, {"engine": {"version": "0.5.7", "kv": "int8"}})}
        ep = _serve_routes(self, routes, model="qwen3.8-flash-next-iq3-xxs", draft=(50, 40))
        import argparse
        args = argparse.Namespace(model=None, engine=None, quant=None, model_id=None, api_key=None, ctx=None,
                                  kv_cache=None, mtp=None, drafter=None, engine_version=None)
        hw = {"kind": "gpu", "hw_raw": "NVIDIA GeForce RTX 5090", "vram_gb": 32, "ram_gb": 64,
              "ram_type": "DDR5", "gpu_count": 1}
        asked: List[str] = []
        with mock.patch("builtins.input", lambda prompt="": asked.append(prompt) or ""), \
             mock.patch("sys.stderr", io.StringIO()):
            speedtest.run_interactive_wizard(args, hw, ["qwen3.8-flash-next-iq3-xxs"], ep)
        self.assertEqual(args.mtp, "true")
        self.assertEqual(args.engine, "basalt")
        self.assertEqual(args.kv_cache, "int8")
        self.assertFalse(any("MTP" in a or "投机解码" in a for a in asked), asked)


class SplashEngineTests(unittest.TestCase):
    """Splash (incoai/splash): /health only says ok, /v1/models says owned_by splash."""

    def test_detected_from_owned_by(self):
        name = "incoai/Qwen3.8-27B-Splash"
        ep = _serve_routes(self, {
            "GET /v1/models": (200, {"object": "list", "data": [
                {"id": name, "object": "model", "owned_by": "splash", "max_model_len": 65536}]}),
            "GET /health": (200, {"status": "ok"}),
        })
        rep = speedtest.probe_server(ep, name)
        self.assertEqual((rep.get("runtime"), rep.get("engine")), ("splash", "splash"))
        self.assertEqual(speedtest.infer_engine_auto(ep, name), "splash")
        self.assertEqual(speedtest.map_model_id(name), "qwen38-27b")

    def test_kv_from_status(self):
        for fmt, want in (("int8", "int8"), ("bf16", "bf16")):
            ep = _serve_routes(self, {
                "GET /v1/models": (200, {"data": [{"id": "local/a", "owned_by": "splash"}]}),
                "GET /status": (200, {"identity": {"kv": {"format": fmt}}}),
            }, model="local/a")
            self.assertEqual(speedtest.probe_server(ep, "local/a").get("kv"), want)

    def test_text_does_not_match_splashtop(self):
        self.assertEqual(speedtest.infer_engine_from_text("splash"), "splash")
        self.assertEqual(speedtest.parse_human_note("Splash 引擎").get("engine"), "splash")
        self.assertIsNone(speedtest.infer_engine_from_text("splashtop"))
        self.assertNotEqual(speedtest._rank_listening_process("splashtop", True), 1)


class UnslothRuntimeTests(unittest.TestCase):
    """Unsloth Studio / Desktop (port 8888): every /v1 call needs an sk-unsloth- key, /api/health answers without one,
    /props carries build_info "unsloth-studio/<version>" and /api/inference/status says GGUF vs MLX and the quant."""

    HEALTH = (200, {"status": "healthy", "service": "Unsloth UI Backend", "studio_root_id": "abc", "chat_only": False})
    PROPS = (200, {"default_generation_settings": {"n_ctx": 131072}, "total_slots": 1,
                   "model_path": "unsloth/Qwen4-35B-A3B-GGUF", "build_info": "unsloth-studio/2026.12.1"})

    def _status(self, **kw):
        body = {"active_model": "unsloth/Qwen4-35B-A3B-GGUF", "is_gguf": True, "gguf_variant": "UD-Q4_K_XL",
                "is_mlx": False, "llama_cpp_supports_mtp": True, "llama_cpp_installed_tag": "b7412"}
        body.update(kw)
        return (200, body)

    def test_gguf_load_reports_llamacpp_quant_and_real_llamacpp_version(self):
        name = "unsloth/Qwen4-35B-A3B-GGUF"
        ep = _serve_routes(self, {"GET /api/health": self.HEALTH, "GET /props": self.PROPS,
                                  "GET /api/inference/status": self._status()}, model=name)
        rep = speedtest.probe_server(ep, name, api_key="sk-unsloth-x")
        self.assertEqual((rep.get("runtime"), rep.get("engine")), ("unsloth", "llamacpp"))
        self.assertEqual(rep.get("quant"), "UD-Q4_K_XL")
        self.assertEqual(rep.get("engine_version"), "b7412")   # llama.cpp's tag, not Unsloth's own 2026.12.1
        self.assertEqual(speedtest.map_model_id(name), "qwen4-35b-a3b")

    def test_mlx_load_reports_mlx(self):
        name = "unsloth/Qwen4-35B-A3B-MLX-4bit"
        ep = _serve_routes(self, {"GET /api/health": self.HEALTH, "GET /props": self.PROPS,
                                  "GET /api/inference/status": self._status(
                                      active_model=name, is_gguf=False, gguf_variant=None, is_mlx=True,
                                      mlx_kv_quant="8bit")}, model=name)
        rep = speedtest.probe_server(ep, name, api_key="sk-unsloth-x")
        self.assertEqual((rep.get("runtime"), rep.get("engine")), ("unsloth-mlx", "mlx"))
        self.assertNotIn("engine_version", rep)   # unsloth-studio/2026.12.1 is not an engine version
        self.assertNotIn("quant", rep)

    def test_without_key_still_known_as_unsloth(self):
        ep = _serve_routes(self, {"GET /api/health": self.HEALTH, "*": (401, {"detail": "Not authenticated"})})
        rep = speedtest.probe_server(ep, "")
        self.assertEqual((rep.get("runtime"), rep.get("engine")), ("unsloth", "llamacpp"))
        self.assertEqual(speedtest._health_identity(ep), ("unsloth", None))

    def test_equals_needs_the_exact_value(self):
        ep = _serve_routes(self, {"GET /api/inference/status": self._status(is_gguf=False, is_mlx=False)})
        self.assertIsNone(speedtest.probe_server(ep, "m").get("runtime"))

    def test_text_names(self):
        self.assertEqual(speedtest.infer_engine_from_text("unsloth-studio/2026.12.1"), "llamacpp")
        self.assertEqual(speedtest.infer_engine_from_text("Unsloth Desktop"), "llamacpp")
        self.assertEqual(speedtest.infer_engine_from_text("Unsloth Desktop MLX"), "mlx")
        self.assertIsNone(speedtest.infer_engine_from_text("unsloth/Qwen4-35B-A3B-GGUF"))   # a repo, not the app
        self.assertEqual(speedtest.parse_human_note("unsloth").get("quant_prefix"), "UD")
        self.assertIn("http://127.0.0.1:8888/v1", speedtest.COMMON_ENDPOINTS)


class SameServerPortsTests(unittest.TestCase):
    """Windows + Strata desktop: the app's port forwards /v1/* (keyless, short model name), the engine's own port
    needs a key but answers /health, and an unrelated port answers 401 to everything."""

    def _layout(self):
        html = "<!doctype html><html><head><title>Strata</title></head></html>"
        app = _serve_routes(self, {
            "GET /v1/models": (200, {"object": "list", "data": [{"id": "iq3_s", "object": "model", "owned_by": "strata"}]}),
            "GET /health": (200, html), "GET /metrics": (200, html), "GET /props": (200, html),
        })
        engine = _serve_routes(self, {
            "GET /health": (200, {"status": "ok", "model": "qwen3.8-flash-next-iq3_s", "api_key": True, "service": "strata"}),
            "GET /v1/models": (401, {"error": "key"}), "GET /models": (401, {"error": "key"}),
            "GET /metrics": (401, {"error": "key"}),
        })
        mystery = _serve_routes(self, {"*": (401, {"error": "key"})})
        return app, engine, mystery

    def test_one_strata_behind_three_ports_needs_no_choice(self):
        app, engine, mystery = self._layout()
        chooser = mock.Mock(side_effect=AssertionError("must not ask"))
        with mock.patch.object(speedtest, "COMMON_ENDPOINTS", [mystery]), \
             mock.patch.object(speedtest, "_discover_listening_endpoints", return_value=[app, engine]):
            ep, models = speedtest.discover_endpoint(chooser=chooser)
        self.assertEqual((ep, models), (app, ["iq3_s"]))
        self.assertEqual(speedtest.other_running_services(app), [])
        self.assertEqual(speedtest.LAST_DISCOVERY["aliases"], {engine: app})
        self.assertEqual(speedtest.LAST_DISCOVERY["unknown_auth"], [mystery])
        self.assertEqual(speedtest.probe_server(app, "iq3_s").get("engine"), "strata")
        self.assertEqual(speedtest.infer_engine_auto(app, "iq3_s"), "strata")

    def test_only_unknown_keyed_port_still_asks_for_key(self):
        mystery = _serve_routes(self, {"*": (401, {"error": "key"})})
        with mock.patch.object(speedtest, "COMMON_ENDPOINTS", [mystery]), \
             mock.patch.object(speedtest, "_discover_listening_endpoints", return_value=[]):
            with self.assertRaises(speedtest.AuthRequiredError):
                speedtest.discover_endpoint()

    def test_two_different_servers_are_still_offered(self):
        app, engine, _ = self._layout()
        basalt = _serve_routes(self, {"GET /health": (200, {"service": "basalt", "model": "qwen3.8-flash-next-iq3-xxs"})},
                               model="qwen3.8-flash-next-iq3-xxs")
        seen = {}

        def chooser(hits, auth):
            seen["n"] = len(hits) + len(auth)
            return hits[0][0]

        with mock.patch.object(speedtest, "COMMON_ENDPOINTS", [basalt]), \
             mock.patch.object(speedtest, "_discover_listening_endpoints", return_value=[app, engine]):
            speedtest.discover_endpoint(chooser=chooser)
        self.assertEqual(seen["n"], 2)
        self.assertEqual(speedtest.other_running_services(basalt), [app])

    def test_same_model_tail_match(self):
        self.assertTrue(speedtest._same_model("iq3_s", "qwen3.8-flash-next-iq3_s"))
        self.assertTrue(speedtest._same_model("Qwen3.8-Flash-Next-IQ3_S", "qwen3.8-flash-next-iq3_s"))
        self.assertFalse(speedtest._same_model("iq3_s", "qwen3.8-flash-next-iq3_xxs"))
        self.assertFalse(speedtest._same_model(None, "x"))


class UnlistedGpuTests(unittest.TestCase):
    def test_catalog_cards_map(self):
        cases = [
            ("NVIDIA H100 80GB HBM3", 80, "h100"), ("NVIDIA H100 PCIe", 80, "h100-pcie"), ("NVIDIA H20", 96, "h20"),
            ("NVIDIA A100-SXM4-80GB", 80, "a100-80"), ("NVIDIA A100-PCIE-40GB", 40, "a100-40"),
            ("NVIDIA L40S", 48, "l40s"), ("NVIDIA L20", 48, "l20"), ("NVIDIA A10G", 24, "a10"),
            ("Tesla T4", 16, "t4"), ("Tesla P40", 24, "p40"), ("Tesla P100-PCIE-16GB", 16, "p100-16"),
            ("NVIDIA RTX 6000 Ada Generation", 48, "rtx6000ada"), ("NVIDIA RTX A6000", 48, "rtxa6000"),
            ("NVIDIA GeForce RTX 4080", 16, "rtx4080"), ("NVIDIA GeForce RTX 4060 Ti", 8, "rtx4060ti8"),
            ("NVIDIA GeForce RTX 3090 Ti", 24, "rtx3090ti"), ("NVIDIA GeForce RTX 3080", 10, "rtx3080"),
            ("NVIDIA GeForce RTX 3080", 12, "rtx3080-12"), ("NVIDIA GeForce RTX 3070", 8, "rtx3070"),
            ("NVIDIA GeForce RTX 2080 Ti", 11, "rtx2080ti"), ("AMD Radeon RX 7900 GRE", 16, "rx7900gre"),
            ("AMD Radeon RX 6800", 16, "rx6800"), ("AMD Radeon PRO W7800", 32, "w7800"),
            ("NVIDIA GeForce RTX 5090", 32, "rtx5090"), ("NVIDIA GeForce RTX 5090 D", 32, "rtx5090"),
            ("NVIDIA GeForce RTX 5090 D v2", 24, "rtx5090d-v2"), ("NVIDIA GeForce RTX 5090 D", 24, "rtx5090d-v2"),
            ("NVIDIA GeForce RTX 5090 Laptop GPU", 24, "rtx5090-laptop"),
        ]
        for name, v, want in cases:
            self.assertEqual(speedtest.map_gpu_id(name, v), want, name)
        for name, v in [("AMD A10-7850K Radeon R7 Graphics", 2), ("AMD Radeon RX 6800M", 12),
                        ("NVIDIA GeForce RTX 4060 Laptop GPU", 8), ("NVIDIA H100 NVL", 94),
                        # 笔记本显卡不能认成同名桌面卡
                        ("NVIDIA GeForce RTX 3080 Ti Laptop GPU", 16), ("GeForce RTX 3080 Mobile", 16),
                        ("GeForce RTX 3080 Max-Q", 8), ("GeForce RTX 4090 Mobile", 16),
                        ("NVIDIA RTX A5000 Laptop GPU", 16), ("NVIDIA RTX 5000 Ada Generation Laptop GPU", 16),
                        ("NVIDIA RTX PRO 5000 Blackwell Generation Laptop GPU", 24)]:
            self.assertIsNone(speedtest.map_gpu_id(name, v), name)
        # 每张独立显卡都有显示名和默认显存（统一内存设备没有默认显存）
        self.assertEqual(set(speedtest.HW_ID_LABELS) - speedtest.UNIFIED_IDS, set(speedtest.HW_DEFAULT_VRAM))

    def test_ceremony_unlisted_gpu(self):
        payload = {
            "hardware": {"hw_raw": "Tesla T99", "gpu_count": 4, "ram_gb": 96, "ram_type": "DDR4"},
            "software": {"kv_cache": None},
            "model": {"model_id": "qwen38-flash-next", "model_raw": "q4", "quant": "UD-Q4_K_XL"},
            "results": [{"ctx_prompt": 1024, "tg_tps": 51.2, "pp_tps": 358.2, "ttft_ms": 2893, "runs": 3}],
        }
        resp = {"record_id": 239, "ranking": {
            "unlisted_hw": True, "hw_raw": "Tesla T99", "unlisted_rank": 1, "unlisted_total": 3,
            "record_id": 239, "ladder_url": "https://itbanana.com/llm-speed?highlight=239",
        }}
        buf = io.StringIO()
        with mock.patch("sys.stderr", buf):
            speedtest.print_upload_ceremony(payload, resp, None)
        out = buf.getvalue()
        self.assertIn("暂未收录", out)
        self.assertIn("Tesla T99", out)
        self.assertIn("highlight=239", out)
        self.assertNotIn("同配置同模型速度排名", out)
        self.assertNotIn("新王登基", out)


class LanguageTests(unittest.TestCase):
    """English UI: language choice order, the first-run prompt, and no Chinese left in English output."""

    CJK = __import__("re").compile(r"[一-鿿]")

    def setUp(self):
        import tempfile
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.cid_path = os.path.join(self._td.name, "llm-speedtest", "client_id")
        env = mock.patch.dict(os.environ, {"LLM_SPEEDTEST_CLIENT_ID_FILE": self.cid_path})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(speedtest.set_lang, "zh")

    def assertNoChinese(self, text):
        hits = [ln for ln in text.splitlines() if self.CJK.search(ln)]
        self.assertEqual(hits, [], "Chinese text left in English output")

    def test_normalize_lang(self):
        self.assertEqual(speedtest.normalize_lang("zh_CN.UTF-8"), "zh")
        self.assertEqual(speedtest.normalize_lang("EN-us"), "en")
        self.assertEqual(speedtest.normalize_lang("English"), "en")
        self.assertIsNone(speedtest.normalize_lang("fr"))
        self.assertIsNone(speedtest.normalize_lang(""))

    def test_preferred_lang_order_argv_env_saved_system(self):
        with mock.patch.dict(os.environ, {"LLM_SPEEDTEST_LANG": ""}), \
                mock.patch.object(speedtest, "detect_system_lang", return_value="en"):
            self.assertEqual(speedtest.preferred_lang([]), ("en", False))
            speedtest.save_lang("zh")
            self.assertEqual(speedtest.preferred_lang([]), ("zh", True))
            os.environ["LLM_SPEEDTEST_LANG"] = "en"
            self.assertEqual(speedtest.preferred_lang([]), ("en", True))
            self.assertEqual(speedtest.preferred_lang(["--lang", "zh"]), ("zh", True))
            self.assertEqual(speedtest.preferred_lang(["--lang=zh"]), ("zh", True))

    def test_detect_system_lang_from_locale(self):
        with mock.patch.dict(os.environ, {"LC_ALL": "", "LC_MESSAGES": "", "LANG": "zh_CN.UTF-8", "LANGUAGE": ""}):
            self.assertEqual(speedtest.detect_system_lang(), "zh")
        with mock.patch.dict(os.environ, {"LC_ALL": "", "LC_MESSAGES": "", "LANG": "C.UTF-8", "LANGUAGE": ""}), \
                mock.patch.object(speedtest.platform, "system", return_value="Linux"):
            self.assertEqual(speedtest.detect_system_lang(), "en")
        mac_out = '(\n    "zh-Hans-CN",\n    "en-CN"\n)'
        with mock.patch.dict(os.environ, {"LC_ALL": "", "LC_MESSAGES": "", "LANG": "en_US.UTF-8", "LANGUAGE": ""}), \
                mock.patch.object(speedtest.platform, "system", return_value="Darwin"), \
                mock.patch.object(speedtest, "run_cmd", return_value=mac_out):
            self.assertEqual(speedtest.detect_system_lang(), "zh")

    def test_prompt_lang_enter_keeps_default_and_2_picks_english(self):
        err = io.StringIO()
        with mock.patch("sys.stderr", err):
            with mock.patch("builtins.input", return_value=""):
                self.assertEqual(speedtest.prompt_lang("en"), "en")
                self.assertEqual(speedtest.prompt_lang("zh"), "zh")
            with mock.patch("builtins.input", return_value="2"):
                self.assertEqual(speedtest.prompt_lang("zh"), "en")
            with mock.patch("builtins.input", side_effect=["x", "1"]):
                self.assertEqual(speedtest.prompt_lang("en"), "zh")
        self.assertIn("Select language", err.getvalue())

    def _main_detect(self, argv, tty):
        # --detect-only never asks; use --dry-run against an unreachable endpoint to reach the prompt cheaply
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"LLM_SPEEDTEST_LANG": ""}), \
                mock.patch.object(speedtest, "detect_system_lang", return_value="en"), \
                mock.patch.object(speedtest.sys.stdin, "isatty", return_value=tty), \
                mock.patch.object(speedtest, "resolve_hardware", side_effect=SystemExit(0)), \
                mock.patch("builtins.input", return_value="") as m_input, \
                mock.patch("sys.stderr", out), mock.patch("sys.stdout", io.StringIO()):
            with self.assertRaises(SystemExit):
                speedtest.main(argv)
        return m_input, out.getvalue()

    def test_first_interactive_run_asks_once_and_remembers(self):
        m_input, out = self._main_detect([], tty=True)
        self.assertEqual(m_input.call_count, 1)
        self.assertIn("Press Enter for English", m_input.call_args[0][0])
        self.assertEqual(speedtest.load_saved_lang(), "en")
        self.assertEqual(speedtest.LANG, "en")
        m_input, _ = self._main_detect([], tty=True)
        m_input.assert_not_called()

    def test_after_picking_shows_how_to_switch_back_in_the_other_language(self):
        _, out = self._main_detect([], tty=True)
        self.assertIn("Selected: English", out)
        self.assertIn("--lang zh", out)
        self.assertIn("选错了", out)
        # a wrong pick is fixed with --lang once, and the fix is remembered
        self._main_detect(["--lang", "zh"], tty=True)
        self.assertEqual(speedtest.load_saved_lang(), "zh")
        m_input, out = self._main_detect([], tty=True)
        m_input.assert_not_called()
        self.assertNotIn("Selected", out)

    def test_non_interactive_and_lang_flag_do_not_ask(self):
        m_input, _ = self._main_detect(["--non-interactive"], tty=True)
        m_input.assert_not_called()
        self.assertIsNone(speedtest.load_saved_lang())
        m_input, _ = self._main_detect(["--lang", "en"], tty=True)
        m_input.assert_not_called()
        self.assertEqual(speedtest.load_saved_lang(), "en")

    def test_english_help_has_no_chinese(self):
        speedtest.set_lang("en")
        out = io.StringIO()
        with mock.patch("sys.stdout", out), self.assertRaises(SystemExit):
            speedtest.parse_args(["--help"])
        self.assertIn("--lang", out.getvalue())
        self.assertNoChinese(out.getvalue())

    def test_english_result_cards_have_no_chinese(self):
        speedtest.set_lang("en")
        payload = {
            "hardware": {"hw_raw": "RTX 4090", "gpu_count": 2, "ram_gb": 64, "ram_type": "DDR5", "vram_gb": 24,
                         "os": "linux", "cpu_raw": "Ryzen 9"},
            "software": {"engine": "llamacpp", "kv_cache": "q8_0", "mtp": True, "drafter": "mtp"},
            "model": {"model_raw": "qwen3.8-27b", "quant": "Q4_K_M", "model_id": "qwen38-27b"},
            "nickname": "tester", "note": "fa on",
            "results": [
                {"ctx_prompt": 1024, "tg_tps": 50.0, "pp_tps": 900.0, "ttft_ms": 80.0, "runs": 3, "source": "timings"},
                {"ctx_prompt": 32768, "tg_tps": 45.0, "pp_tps": 800.0, "ttft_ms": 900.0, "runs": 3, "source": "stream"},
            ],
        }
        rankings = [
            {"same_hw_rank": 1, "same_hw_total": 3, "same_hw_median": 40, "vs_median_pct": 20, "same_model_rank": 2,
             "same_model_total": 9, "is_personal_best": True, "prev_personal_best": 40, "vs_prev_best": 10, "was_top": True},
            {"same_hw_rank": 2, "same_hw_total": 3, "gap_to_first": 3.5, "is_personal_best": False, "personal_best_tg": 55,
             "vs_personal_best": -5, "personal_best_record_id": 3},
            {"same_hw_rank": 1, "same_hw_total": 1, "is_personal_best": True},
            {"low_quant": True, "low_rank": 1, "low_total": 2},
            {"unlisted_hw": True, "hw_raw": "RTX 9999", "unlisted_rank": 1, "unlisted_total": 1},
        ]
        out = io.StringIO()
        with mock.patch("sys.stderr", out):
            speedtest.print_summary(payload)
            for rk in rankings:
                resp = {"record_id": 7, "total_runs": 10, "total_contributors": 4, "contributor_no": 4, "ranking": rk}
                speedtest.print_upload_ceremony(payload, resp, {"group": {"tg_min": 1, "tg_max": 2, "tg_median": 1.5, "contributors": 2}})
            flagged = {"record_id": 8, "results": [{"id": 8, "ctx_tier": "1k", "status": "flagged", "flag_reason": "outlier_vs_median:3x"}],
                       "dropped": [{"error": "bad"}]}
            speedtest.print_upload_ceremony(dict(payload, model={"model_raw": "x", "model_id": None}), flagged, None)
            speedtest.print_estimate_hint(interactive=False)
            speedtest.print_welcome_banner()
        text = out.getvalue()
        self.assertIn("Results", text)
        self.assertIn("not ranked for now", text)
        self.assertNoChinese(text)
        self.assertNoChinese("\n".join([
            speedtest.board_notice(None), speedtest.board_notice("qwen4-27b"),
            speedtest.low_quant_notice({"quant": "IQ1_S"}), speedtest.unknown_model_reason("iq3_s"),
            speedtest.local_only_err(), speedtest.describe_mtp(argparse.Namespace(mtp=None, drafter="mtp+eagle")),
        ]))

    def test_english_tier_warnings_have_no_chinese(self):
        speedtest.set_lang("en")
        r = {"gen_tokens": 10, "tokens_estimated": True, "tg_tps": 10, "pp_tps": 10, "decode_s": 1.0}
        self.assertNoChinese("\n".join(speedtest.tier_quality_warnings([r], 256)))
        self.assertIn("API key", str(speedtest.AuthRequiredError("http://127.0.0.1:1/v1")))

    def test_ui_page_switches_language(self):
        import re
        import urllib.request
        import ui

        speedtest.set_lang("en")
        html = ui.render_page("tok", "https://example.invalid/submit", "en")
        self.assertIn('<html lang="en">', html)
        self.assertIn('href="/?lang=zh"', html)
        leftover = [ln for ln in html.splitlines()
                    if self.CJK.search(re.sub(r"<!--.*?-->", "", re.sub(r"(^|\s)//.*$", "", ln)))
                    and "lang-switch" not in ln]
        self.assertEqual(leftover, [])

        srv, _tok = ui.create_ui_server(speedtest, "http://127.0.0.1:9/x", "")
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        with opener.open(f"{base}/?lang=zh", timeout=5) as r:
            self.assertIn('<html lang="zh-CN">', r.read().decode("utf-8"))
        self.assertEqual(speedtest.LANG, "zh")
        self.assertEqual(speedtest.load_saved_lang(), "zh")
        with opener.open(f"{base}/?lang=en", timeout=5) as r:
            self.assertIn("Start benchmark", r.read().decode("utf-8"))


class ForkAndCudaEngineTests(unittest.TestCase):
    """NInfer, Seppia, Halocline and Xolotl, with routes shaped like their server sources (2026-12)."""

    GSQ = "Qwen3.8-Flash-Next-GSQ-RCO-IQ3_S"

    def _check(self, routes, engine, version=None, model=None):
        model = model or self.GSQ
        ep = _serve_routes(self, routes, model=model)
        rep = speedtest.probe_server(ep, model)
        self.assertEqual((rep.get("engine"), rep.get("engine_version")), (engine, version))
        # the GSQ-RCO model name must not turn it into Strata
        self.assertEqual(speedtest.infer_engine_auto(ep, model), engine)
        return rep

    def _props(self, build_info, **gen):
        return (200, {"default_generation_settings": {"n_ctx": 262144, **gen}, "total_slots": 1,
                      "model_path": f"/m/{self.GSQ}.gguf", "build_info": build_info})

    def test_xolotl_is_not_strata(self):
        health = {"status": "ok", "service": "strata", "service_name": "Xolotl"}
        rep = self._check({"GET /health": (200, health), "GET /props": self._props("Xolotl 0.1.44"),
                           "GET /metrics": (200, {"engine": {"version": "0.1.44", "kv": "int8", "drafting": "mtp"}})},
                          "xolotl", "0.1.44")
        self.assertEqual((rep["kv"], rep["drafter"]), ("int8", "mtp"))
        # service_name missing: /props still says who it is
        self._check({"GET /health": (200, {"service": "strata"}), "GET /props": self._props("Xolotl 0.1.44")},
                    "xolotl", "0.1.44")
        # /props needs a key, /health does not
        self._check({"GET /health": (200, health)}, "xolotl")

    def test_halocline(self):
        self._check({"GET /health": (200, {"status": "ok", "service": "halo"}), "GET /props": self._props("halo 0.3.1"),
                     "GET /metrics": (200, {"engine": {"version": "0.3.1", "kv": "int8"}})}, "halocline", "0.3.1")
        self._check({"GET /health": (200, {"status": "ok", "service": "halocline-console"})}, "halocline")

    def test_ninfer(self):
        def routes(spec):
            return {"GET /health": (200, {"status": "ok", "version": "0.9.0+abc1234"}),
                    "GET /props": self._props("ninfer 0.9.0+abc1234 (gcc 14)", speculative=spec)}
        self.assertEqual(self._check(routes(False), "ninfer", "0.9.0")["drafter"], "off")
        # on, but not which drafter: left to the draft stats
        self.assertNotIn("drafter", self._check(routes(True), "ninfer", "0.9.0"))

    def test_seppia(self):
        for kind, want in (("dflash2", "dflash2"), ("none", "off"), ("suffix", "lookup")):
            rep = self._check({
                "GET /health": (200, {"status": "ok", "model": self.GSQ, "waiting": 0, "running": 0}),
                "GET /v1/models": (200, {"data": [{"id": self.GSQ, "owned_by": "seppia"}]}),
                "GET /v1/stats": (200, {"kv": {"format": "fp8"}, "drafter": {"kind": kind}}),
            }, "seppia")
            self.assertEqual((rep["kv"], rep["drafter"]), ("fp8", want))

    def test_text_process_and_file_names(self):
        infer = speedtest.infer_engine_from_text
        for text, want in (("ninfer-serve", "ninfer"), ("seppia.exe", "seppia"), ("halocline", "halocline"),
                           ("halo 0.3.1", "halocline"), ("Xolotl (Strata fork)", "xolotl")):
            self.assertEqual(infer(text), want)
        # Strix Halo is hardware, not an engine
        self.assertIsNone(infer("AMD Strix Halo 128G"))
        self.assertEqual(speedtest.parse_human_note("Strix Halo 128G llama.cpp").get("engine"), "llamacpp")
        with mock.patch.object(speedtest, "probe_server", return_value={}), \
                mock.patch.object(speedtest, "_detect_local_process_engine", return_value=None):
            for name, want in (("Bonsai-GSQ-RCO.ninfer", "ninfer"), ("Qwen3.8-27B-UD-Q4_K_XL-vision.halo", "halocline")):
                self.assertEqual(speedtest.infer_engine_auto("http://127.0.0.1:1/v1", name), want)


class _EngineRoutes:
    """Fake routes shared by the engine tests below."""

    MODEL = "qwen4-35b-a3b"

    def _props(self, build):
        return (200, {"build_info": build, "total_slots": 1, "default_generation_settings": {"n_ctx": 131072}})

    def _models(self, owner, **extra):
        return (200, {"object": "list", "data": [{"id": self.MODEL, "object": "model", "owned_by": owner, **extra}]})

    def _check(self, routes, engine, version=None, drafter=None):
        ep = _serve_routes(self, routes, model=self.MODEL)
        rep = speedtest.probe_server(ep, self.MODEL)
        self.assertEqual((rep.get("engine"), rep.get("engine_version"), rep.get("drafter")), (engine, version, drafter))
        self.assertEqual(speedtest.infer_engine_auto(ep, self.MODEL), engine)


class OwnedByEngineTests(_EngineRoutes, unittest.TestCase):
    """ds4, FreeToken, colibri and MTPLX name themselves in owned_by; routes shaped like their sources (2026-12)."""

    def test_ds4_freetoken_colibri_mtplx(self):
        self._check({"GET /v1/models": self._models("ds4.c", name="Qwen4-35B-A3B")}, "ds4")
        self._check({"GET /v1/models": self._models("FreeToken", root="/m/x"),
                     "GET /health": (200, {"status": "ok", "model": "m", "version": "0.6.2"})}, "freetoken", "0.6.2")
        self._check({"GET /v1/models": self._models("colibri"), "GET /health": (200, {"status": "ok", "arch": "qwen38"}),
                     "GET /metrics": (200, "# TYPE colibri_scheduler_active gauge\ncolibri_scheduler_active 0\n")}, "colibri")
        for mode, want in (("mtp", "mtp"), ("ar", "off"), ("block-drafter", None)):
            self._check({"GET /v1/models": self._models("mtplx"), "GET /metrics": (200, {"latest": None, "recent": []}),
                         "GET /health": (200, {"ok": True, "generation_mode": mode})}, "mtplx", None, want)

    def test_ds4_names_and_quants(self):
        for text, want in (("ds4", "ds4"), ("ds4.c", "ds4"), ("ds4-server", "ds4"), ("ds4-flash", None), ("DS4 Pro Q2", None),
                           ("FreeToken", "freetoken"), ("colibri", "colibri"), ("MTPLX 3.0", "mtplx")):
            self.assertEqual(speedtest.infer_engine_from_text(text), want, text)
        self.assertEqual(speedtest.infer_quant("DeepSeek-V4-Pro-IQ2XXS-w2Q2K-AProjQ8-OutQ8.gguf"), "IQ2_XXS")
        self.assertEqual(speedtest.infer_quant("Qwen4-35B-A3B-Q4_K-Routed-BF16.gguf"), "Q4_K")
        self.assertIn("http://127.0.0.1:1919/v1", speedtest.COMMON_ENDPOINTS)

    def test_ds4_pro_is_not_recorded_as_flash(self):
        ep = _serve_routes(self, {"GET /v1/models": (200, {"object": "list", "data": [
            {"id": i, "owned_by": "ds4.c", "name": "DeepSeek V4 Pro"} for i in ("deepseek-v4-flash", "deepseek-v4-pro")]})},
            model="deepseek-v4-flash")
        self.assertEqual(speedtest.resolve_model_raw(ep, "deepseek-v4-flash"), "DeepSeek V4 Pro")


class UnlistedEngineTests(_EngineRoutes, unittest.TestCase):
    """Servers that name themselves as an engine we do not know."""

    def test_unlisted_engine_is_left_for_the_user(self):
        # MBufo (a Gufo fork) copies llama-server's /props but is not llama.cpp
        for routes in ({"GET /v1/models": self._models("mbufo"), "GET /props": self._props("b1")},
                       {"GET /v1/models": self._models("local"), "GET /props": self._props("NewEngine 1.2.0")}):
            ep = _serve_routes(self, routes, model=self.MODEL)
            self.assertIsNone(speedtest.infer_engine_auto(ep, self.MODEL))

    def test_unlisted_engine_name_is_suggested(self):
        for owner, build, want in (("kinetic", "kinetic 0.3.0", "kinetic"), ("FLYX", "b1", "FLYX"),
                                   ("new.c", "b1", "new.c"), ("local", "NewEngine 1.2.0", "NewEngine"),
                                   ("llamacpp", "b6123-abcdef0", None), ("bad\x1b[31m<b>", "b1", None),
                                   ("x" * 41, "b1", None), ("12345", "b1", None), ("Acme", "b1", None)):
            ep = _serve_routes(self, {"GET /v1/models": self._models(owner), "GET /props": self._props(build)}, model=self.MODEL)
            model = "Acme/some-model" if owner == "Acme" else self.MODEL
            self.assertEqual(speedtest.suggest_engine_name(ep, model), want, owner)
        self.assertIsNone(speedtest.suggest_engine_name("http://example.com/v1", self.MODEL))

    def test_ask_engine_name(self):
        for typed, want in (([""], "kinetic"), (["-"], None), (["Aila"], "Aila"), (["Strata"], "strata"),
                            (["<x>", "Aila"], "Aila"), (["<x>"] * 3, None)):
            answers = iter(typed)
            with mock.patch("builtins.input", lambda prompt="": next(answers)), mock.patch("sys.stderr", io.StringIO()):
                self.assertEqual(speedtest.ask_engine_name("kinetic"), want, typed)

    def test_wizard_asks_before_using_the_name(self):
        ep = _serve_routes(self, {"GET /v1/models": self._models("kinetic")}, model=self.MODEL)
        hw = {"kind": "gpu", "hw_raw": "NVIDIA GeForce RTX 5090", "vram_gb": 32, "ram_gb": 64, "ram_type": "DDR5", "gpu_count": 1}
        for yes, want in ((False, "kinetic"), (True, None)):
            args = argparse.Namespace(model=None, engine=None, quant="Q4_K_M", model_id=None, api_key=None, ctx="1k", yes=yes,
                                      kv_cache="f16", mtp="false", drafter="off", engine_version=None)
            with mock.patch("builtins.input", lambda prompt="": ""), mock.patch("sys.stderr", io.StringIO()):
                speedtest.run_interactive_wizard(args, dict(hw), [self.MODEL], ep)
            self.assertEqual(args.engine, want)
            self.assertEqual(speedtest._detected_from(args).get("engine"), "user" if want else None)


class AmdAndIntelEngineTests(_EngineRoutes, unittest.TestCase):
    """Gufo, Halogen, Loom, Crimson, Saber and B-Line, with routes shaped like their sources and docs (2026-12)."""

    def test_llama_shaped_servers_are_not_llamacpp(self):
        self._check({"GET /v1/models": self._models("gufo"), "GET /props": self._props("0.40.0 (37f2000)"),
                     "GET /metrics": (200, "llamacpp:requests_processing 0\n")}, "gufo", "0.40.0")
        self._check({"GET /v1/models": self._models("x"), "GET /props": self._props("0.24.1"),
                     "GET /metrics": (200, "llamacpp:requests_processing 0\nhalogen:requests_total 3\n")},
                    "halogen", "0.24.1")

    def test_bline_is_not_vllm(self):
        metrics = (200, "vllm:prompt_tokens_total 0\nxenithium:kv_pool_tokens 9\n")
        self._check({"GET /v1/models": self._models("xenithium", build="v1.5.1-3-gabc", drafter="/m/Qwen4-DFlash2 int8"),
                     "GET /metrics": metrics, "GET /version": (200, {"version": "0.2.0"})}, "bline", "1.5.1", "dflash2")
        self._check({"GET /v1/models": self._models("xenithium", drafter="something new"), "GET /metrics": metrics}, "bline")

    def test_saber_loom_crimson(self):
        self._check({"GET /v1/models": self._models("saber"), "GET /metrics": (200, "saber:prompt_tokens_total 1\n"),
                     "GET /v1/stats": (200, {"object": "saber.stats", "system_fingerprint": "saber-0.3.1"})},
                    "saber", "0.3.1")
        self._check({"GET /v1/models": self._models("local"),
                     "GET /metrics": (200, "loom_serve_server_latency_available 1\n")}, "loom")
        self._check({"GET /metrics": (200, "# TYPE amd_engine_model_loaded gauge\namd_engine_model_loaded 1\n")}, "crimson")

    def test_llamacpp_and_wrappers_still_recognized(self):
        for owner, build in (("llamacpp", "b6123-abcdef0"), ("llama-swap", "b1-abc1234"), ("local", "llama.cpp 1.2.3"),
                             ("user", "unknown"), ("organization_owner", "build 0.1.2")):
            ep = _serve_routes(self, {"GET /v1/models": self._models(owner), "GET /props": self._props(build)}, model=self.MODEL)
            self.assertEqual(speedtest.infer_engine_auto(ep, self.MODEL), "llamacpp", (owner, build))

    def test_names_ports_and_quants(self):
        for text, want in (("gufo", "gufo"), ("halogen-flash-server", "halogen"), ("loom-serve", "loom"), ("crimson", "crimson"),
                           ("amd-engine", "crimson"), ("saber", "saber"), ("xenithium-ds41-1214", "bline"),
                           ("B-Line", "bline"), ("mbufo", None), ("bloom-7b", None)):
            self.assertEqual(speedtest.infer_engine_from_text(text), want, text)
        for port in (8731, 8090):
            self.assertIn(port, speedtest.COMMON_PORTS)
            self.assertIn(f"http://127.0.0.1:{port}/v1", speedtest.COMMON_ENDPOINTS)
        self.assertEqual(speedtest.infer_quant("Qwen4-35B-A3B-FITQ"), "FITQ")


class ProcessQuantTests(unittest.TestCase):
    """Quant from the server's command line / open weight files, for engines that do not report it."""

    def test_nf4_names(self):
        for name in ("Qwen4-35B-A3B-BNB-NF4", "model-nf4", "bnb-4bit-nf4", "bitsandbytes_nf4"):
            self.assertEqual(speedtest.infer_quant(name), "NF4", name)
        self.assertEqual(speedtest.infer_quant("Qwen4-NVFP4"), "NVFP4")
        self.assertEqual(speedtest.infer_quant("qwen-bnb-4bit"), "4bit")
        self.assertIsNone(speedtest.infer_quant("conf4"))

    def test_command_lines(self):
        q = speedtest.quant_from_process
        for argv, want in (
            (["srv", "-m", "/m/Qwen4-35B-A3B-UD-IQ3_S.gguf"], "UD-IQ3_S"),
            (["srv", "--model=/m/GSQ-RCO-IQ3_XXS/model.gguf"], "GSQ-RCO IQ3_XXS"),
            (["vllm", "serve", "Qwen/Qwen4-35B-A3B-FP8", "--port", "8000"], "FP8"),
            (["python", "-m", "vllm.api", "--model", "/m/Qwen4", "--quantization", "awq"], "AWQ"),
            (["srv", "--load", "C:\\\\models\\\\Qwen4-Q4_K_M.gguf"], "Q4_K_M"),
            # the main model may have MTP in its name
            (["srv", "-m", "/m/Qwen4-MTP-Q5_K_M.gguf"], "Q5_K_M"),
            # drafter, projector and KV cache types are not the model's quant
            (["srv", "-m", "/m/a-IQ3_S.gguf", "--model-draft", "/m/d-Q8_0.gguf", "-ctk", "q8_0"], "IQ3_S"),
            (["srv", "-m", "/m/a.gguf", "--model-draft", "/m/d-Q8_0.gguf", "--cache-type-k", "q8_0"], None),
            (["srv", "--x", "/m/dflash2_q4.q4iq", "--y", "/m/mmproj-Q8_0.gguf"], None),
            # two possible answers: do not guess
            (["srv", "/m/a-Q4_K_M.gguf", "/m/b-Q8_0.gguf"], None),
            (["srv", "--port", "8080"], None),
        ):
            self.assertEqual(q([argv], []), want, argv)

    def test_open_files_and_other_models(self):
        q = speedtest.quant_from_process
        hub = "/h/hub/models--Qwen--Qwen4-35B-A3B-FP8/snapshots/0a1b/model-00001-of-00009.safetensors"
        self.assertEqual(q([["srv"]], [hub, "/usr/lib/libc.so", "/home/Q8_0/notes.txt"], "Qwen4-35B-A3B"), "FP8")
        files = ["/m/Qwen3.8-27B-Q8_0.gguf", "/m/Qwen4-35B-A3B-IQ3_S.gguf"]
        self.assertEqual(q([["srv"]], files, "Qwen4-35B-A3B"), "IQ3_S")
        self.assertIsNone(q([["srv"]], files, ""))

    def test_process_tree_and_cmdline_split(self):
        rows = [(1, 0, "init"), (10, 1, "srv"), (11, 10, "worker"), (12, 11, "leaf"), (20, 1, "other")]
        self.assertEqual([p for p, _ in speedtest._process_tree([10], rows)], [10, 11, 12])
        self.assertEqual(speedtest._split_cmdline('"C:\\Program Files\\s.exe" -m "D:\\my models\\a-Q4_K_M.gguf"'),
                         ["C:\\Program Files\\s.exe", "-m", "D:\\my models\\a-Q4_K_M.gguf"])

    def test_windows_json(self):
        out = json.dumps({"o": [10], "p": [
            {"ProcessId": 10, "ParentProcessId": 1, "CommandLine": "python serve.py"},
            {"ProcessId": 11, "ParentProcessId": 10, "CommandLine": '"C:\\e.exe" --weights "D:\\my models\\q-NVFP4.q4b"'},
            {"ProcessId": 4, "ParentProcessId": 0, "CommandLine": None}]})
        with mock.patch.object(speedtest, "normalize_os", return_value="windows"), \
             mock.patch.object(speedtest, "run_cmd", return_value=out):
            self.assertEqual(speedtest.detect_process_quant(8000), "NVFP4")
        with mock.patch.object(speedtest, "normalize_os", return_value="windows"), \
             mock.patch.object(speedtest, "run_cmd", return_value="not json"):
            self.assertIsNone(speedtest.detect_process_quant(8000))

    def test_only_a_fallback_and_only_local(self):
        with mock.patch.object(speedtest, "detect_process_quant", return_value="Q8_0") as proc:
            ep = _serve_routes(self, {}, model="Qwen4-35B-A3B")
            self.assertEqual(speedtest.detect_server_quant(ep, "Qwen4-35B-A3B"), "Q8_0")
            self.assertEqual(speedtest.detect_server_quant(ep, "Qwen4-35B-A3B-IQ3_S"), "IQ3_S")
            self.assertEqual(proc.call_count, 1)
            with mock.patch.object(speedtest, "probe_server", return_value={}):
                self.assertIsNone(speedtest.detect_server_quant("http://192.0.2.1:8000/v1", "Qwen4-35B-A3B"))
            self.assertEqual(proc.call_count, 1)

    @unittest.skipIf(os.name == "nt", "uses ps / lsof / ss")
    def test_real_process_with_a_worker(self):
        """A server that names no model, whose child process was started with the weights."""
        import socket
        import subprocess
        import sys
        import tempfile
        if not speedtest.run_cmd(["lsof", "-v"]) and not speedtest.run_cmd(["ss", "-V"]) and speedtest.normalize_os() == "linux":
            self.skipTest("no ss")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        d = tempfile.mkdtemp()
        weights = os.path.join(d, "Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS.gguf")
        with open(weights, "wb") as f:
            f.write(b"x")
        # argv: worker named on the command line; else: weights only held open
        for by_arg in (True, False):
            child = [sys.executable, "-c", "import time; time.sleep(60)"] + (["--model", weights] if by_arg else [])
            code = ("import socket,subprocess,sys,os,time\n"
                    f"f = None if {by_arg} else open(os.environ['W'], 'rb')\n"
                    "s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
                    f"s.bind(('127.0.0.1', {port})); s.listen()\n"
                    "c = subprocess.Popen(eval(os.environ['C']))\n"
                    "print('up', flush=True)\n"
                    "sys.stdin.read(); c.kill(); c.wait()\n")
            p = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 env={**os.environ, "W": weights, "C": repr(child)})
            try:
                p.stdout.readline()
                self.assertEqual(speedtest.detect_process_quant(port, "Qwen4-35B-A3B"), "GSQ-RCO IQ3_XXS", by_arg)
            finally:
                p.stdin.close()
                p.wait(timeout=10)
                p.stdout.close()


class Qwen4FastEngineTests(unittest.TestCase):
    """qwen4_fast (skygunner/qwen4_fast), with routes shaped like its tools/serve.py (2026-12): no /props or /metrics."""

    MODEL = "qwen4-35b-a3b"

    def _serve(self, **health):
        body = {"status": "ok", "service": "qwen4_fast", "model": self.MODEL, "max_seq": 131072, "track": "iq3_xxs",
                "backend": "custom (./qwen4_fast_iq)", "mode": "hybrid", **health}
        return _serve_routes(self, {
            "GET /health": (200, body),
            "GET /v1/models": (200, {"data": [{"id": self.MODEL, "owned_by": "qwen4_fast"},
                                              {"id": "Qwen4-35B-A3B", "owned_by": "qwen4_fast"}]}),
        }, model=self.MODEL)

    def test_custom_engine_cmd(self):
        ep = self._serve()
        rep = speedtest.probe_server(ep, self.MODEL)
        self.assertEqual((rep["engine"], rep["quant"], rep["drafter"]), ("qwen4_fast", "IQ3_XXS", "hybrid"))
        self.assertNotIn("kv", rep)   # not reported in this start mode: ask, do not guess
        self.assertEqual(speedtest.infer_engine_auto(ep, self.MODEL), "qwen4_fast")
        self.assertEqual(speedtest.detect_server_quant(ep, self.MODEL), "IQ3_XXS")
        self.assertEqual(speedtest.detect_server_ctx_limit(ep), 131072)
        args = argparse.Namespace(engine=None, engine_version=None, kv_cache=None, quant=None, drafter=None,
                                  mtp=None, api_key=None)
        speedtest.apply_self_report(args, ep, self.MODEL)
        self.assertEqual((args.engine, args.quant, args.mtp), ("qwen4_fast", "IQ3_XXS", "true"))

    def test_tracks_kv_and_modes(self):
        for track, backend, mode, want in (
            ("ud_iq4_xs", "ud_iq4_xs (kv=int8, max_seq=65536, gpu=RTX 3090)", "dflash2", ("UD-IQ4_XS", "int8", "dflash2")),
            ("nvfp4", "nvfp4 (--fp6, kv=fp8, max_seq=262144, gpu=RTX 5090)", "nospec", ("NVFP4", "fp8", "off")),
            ("metal", "metal iq3_xxs (kv=bf16, max_seq=65536, chip=M4 Max 64 GB)", "hybrid", ("IQ3_XXS", "bf16", "hybrid")),
        ):
            ep = self._serve(track=track, backend=backend, mode=mode)
            rep = speedtest.probe_server(ep, self.MODEL)
            self.assertEqual((speedtest.detect_server_quant(ep, self.MODEL), rep["kv"], rep["drafter"]), want)

    def _args(self, **kw):
        return argparse.Namespace(**{**dict(engine=None, engine_version=None, kv_cache=None, quant=None, drafter=None,
                                            mtp=None, api_key=None), **kw})

    def test_hybrid_is_not_called_mtp(self):
        # hybrid = DFlash2 + prompt lookup; "MTP 开启（Hybrid）" read as if it were a kind of MTP
        args = self._args()
        speedtest.apply_self_report(args, self._serve(), self.MODEL)
        self.assertEqual(speedtest.describe_mtp(args), "开启（Hybrid = DFlash2 + Prompt Lookup）")
        # another engine's "hybrid" may mean something else: no explanation
        self.assertEqual(speedtest.describe_mtp(self._args(engine="other", drafter="hybrid")), "开启（Hybrid）")

        payload = {"hardware": {"hw_raw": "NVIDIA GeForce RTX 3080 Ti", "gpu_count": 1},
                   "software": {"engine": "qwen4_fast", "mtp": True, "drafter": "hybrid"},
                   "model": {"model_raw": self.MODEL, "model_id": "qwen4-35b-a3b", "quant": "IQ3_XXS"}, "results": []}
        with mock.patch("sys.stdout", io.StringIO()) as out, mock.patch("sys.stderr", io.StringIO()) as err:
            speedtest.print_summary(payload)
        text = out.getvalue() + err.getvalue()
        self.assertIn("投机解码：开启（Hybrid = DFlash2 + Prompt Lookup）", text)
        self.assertNotIn("MTP", text)

    def test_mtp_true_still_takes_the_reported_drafter(self):
        # "on" (typed, or pre-filled by the WebUI) says nothing about which drafter runs
        args = self._args(mtp="true")
        speedtest.apply_self_report(args, self._serve(), self.MODEL)
        self.assertEqual((args.mtp, args.drafter), ("true", "hybrid"))
        self.assertEqual(speedtest.build_detected_from(args)["mtp"], "user")
        args = self._args(mtp="true")
        speedtest.apply_self_report(args, self._serve(mode="nospec"), self.MODEL)
        self.assertEqual((args.mtp, args.drafter), ("true", None))
        args = self._args(mtp="true", drafter="dflash2")
        speedtest.apply_self_report(args, self._serve(), self.MODEL)
        self.assertEqual(args.drafter, "dflash2")

    def test_webui_payload_keeps_the_drafter(self):
        import urllib.request
        import ui
        ep = self._serve()
        srv, tok = ui.create_ui_server(speedtest, "http://127.0.0.1:9/x", "", no_warmup=True)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def call(path, body=None):
            req = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json", "X-Speedtest-Token": tok})
            with opener.open(req, timeout=10) as resp:
                return json.loads(resp.read())

        hw = {"kind": "gpu", "hw_raw": "NVIDIA GeForce RTX 3080 Ti", "vram_gb": 12, "ram_gb": 64, "gpu_count": 1}
        with mock.patch.object(speedtest, "detect_hardware", return_value=hw):
            probe = call("/api/probe", {"endpoint": ep})
            self.assertEqual(probe["guessed_mtp"], "true")
            call("/api/start", {"endpoint": ep, "model": self.MODEL, "engine": "qwen4_fast", "kv_cache": "int8",
                                "mtp": True, "ctx": "1k", "runs": 1, "gen_tokens": 64, "anonymous": True})
            deadline = time.time() + 30
            status = call("/api/status")
            while status["state"] == "running" and time.time() < deadline:
                time.sleep(0.05)
                status = call("/api/status")
        self.assertIsNotNone(status["payload"], status)
        sw = status["payload"]["software"]
        self.assertEqual((sw["mtp"], sw["drafter"]), (True, "hybrid"))

    def test_note_understands_speculative_decoding_wording(self):
        n = speedtest.parse_human_note
        for text in ("开投机解码", "DDR5 开启推测解码"):
            self.assertEqual(n(text).get("mtp"), "true", text)
        for text in ("不开投机解码", "不开启推测解码", "关闭投机解码"):
            self.assertEqual(n(text).get("mtp"), "false", text)

    def test_names(self):
        for text in ("qwen4_fast", "qwen4_fast_iq", "qwen4_fast_metal.exe", "qwen4-fast"):
            self.assertEqual(speedtest.infer_engine_from_text(text), "qwen4_fast")
        # model names are not the engine
        for text in ("Qwen4-35B-A3B", "qwen4-flash", "Qwen4-Faster"):
            self.assertIsNone(speedtest.infer_engine_from_text(text))


class AvalonEngineTests(unittest.TestCase):
    """Avalon (freriadoc/Avalon, a llama.cpp fork): the process is still llama-server and build_info is upstream's
    b<n>-<commit>; it shows itself only by avalon: metrics (with --metrics) or the -Avalon- in its model files."""

    MODEL_PATH = "/home/u/models/Qwen3.8-Flash-Next-Avalon-GGUF/Qwen3.8-Flash-Next-Avalon-IQ3KS-00001-of-00033.gguf"

    def _routes(self, model_path, metrics=None):
        routes = {
            "GET /props": (200, {"default_generation_settings": {"n_ctx": 262144}, "total_slots": 1,
                                 "model_path": model_path, "build_info": "b8123-bd30fae"}),
            "GET /health": (200, {"status": "ok"}),
        }
        if metrics is not None:
            routes["GET /metrics"] = (200, metrics)
        else:
            routes["GET /metrics"] = (501, {"error": {"message": "Start it with `--metrics`"}})
        return routes

    def test_model_path_in_props(self):
        ep = _serve_routes(self, self._routes(self.MODEL_PATH), model="local")
        rep = speedtest.probe_server(ep, "local")
        self.assertEqual((rep.get("runtime"), rep.get("engine")), ("avalon", "avalon"))
        self.assertEqual(rep.get("engine_version"), "b8123")
        with mock.patch.object(speedtest, "_detect_local_process_engine", return_value="llamacpp"):
            self.assertEqual(speedtest.infer_engine_auto(ep, "local"), "avalon")

    def test_metrics_prefix(self):
        ep = _serve_routes(self, self._routes("/m/Qwen4-35B-A3B-Q4_K_M.gguf",
                                              metrics="# TYPE avalon:moe_cache_hits counter\navalon:moe_cache_hits 5\n"),
                           model="local")
        self.assertEqual(speedtest.probe_server(ep, "local").get("engine"), "avalon")

    def test_plain_llamacpp_stays_llamacpp(self):
        ep = _serve_routes(self, self._routes("/m/Qwen4-35B-A3B-Q4_K_M.gguf"), model="local")
        self.assertIsNone(speedtest.probe_server(ep, "local").get("engine"))
        with mock.patch.object(speedtest, "_detect_local_process_engine", return_value="llamacpp"):
            self.assertEqual(speedtest.infer_engine_auto(ep, "local"), "llamacpp")

    def test_stock_gguf_told_apart_by_program_folder(self):
        routes = self._routes("/m/Qwen4-35B-A3B-Q4_K_M.gguf")
        routes["GET /v1/models"] = (200, {"data": [{"id": "local", "owned_by": "llamacpp"}]})   # as the real server says
        ep = _serve_routes(self, routes, model="local")
        for path, want in (("/home/u/Avalon/build/bin/llama-server", "avalon"),
                           ("/home/u/Avalon-main/build-hip/bin/llama-server (deleted)", "avalon"),
                           ("C:\\src\\Avalon_windows\\build\\bin\\Release\\llama-server.exe", "avalon"),
                           ("/home/u/llama.cpp/build/bin/llama-server", "llamacpp"),
                           ("/home/avalon/llama.cpp/build/bin/llama-server", "llamacpp"),
                           ("/home/u/avalonia/build/bin/llama-server", "llamacpp")):
            for proc in ("llamacpp", None):   # None: macOS lsof cuts the process name short
                with mock.patch.object(speedtest, "_detect_local_process_engine", return_value=proc), \
                        mock.patch.object(speedtest, "_listening_executables", return_value=[path]):
                    self.assertEqual(speedtest.infer_engine_auto(ep, "local"), want, (path, proc))

    def test_listening_executables_finds_this_process(self):
        ep = _serve_routes(self, self._routes("/m/a.gguf"), model="local")
        port = int(ep.split(":")[2].split("/")[0])
        if speedtest.normalize_os() == "linux" and not speedtest.run_cmd(["ss", "-tlnp"], timeout=2.0):
            self.skipTest("ss not available")
        paths = speedtest._listening_executables(port)
        self.assertTrue(any("python" in p.lower() for p in paths), paths)

    def test_model_name_text_and_note(self):
        with mock.patch.object(speedtest, "probe_server", return_value={}), \
                mock.patch.object(speedtest, "_detect_local_process_engine", return_value="llamacpp"):
            self.assertEqual(speedtest.infer_engine_auto("http://127.0.0.1:1/v1",
                                                         "Qwen4-35B-A3B-Avalon-IQ4K-00001-of-00003.gguf"), "avalon")
        self.assertEqual(speedtest.infer_engine_from_text("avalon llama-server"), "avalon")
        self.assertIsNone(speedtest.infer_engine_from_text("avalonia"))
        self.assertEqual(speedtest.parse_human_note("Avalon 引擎，7900 XT").get("engine"), "avalon")
        self.assertIn("avalon", speedtest.MTP_SENSITIVE_ENGINES)

    def test_glued_quant_names(self):
        self.assertEqual(speedtest.infer_quant("Qwen3.8-Flash-Next-Avalon-IQ3KS-00001-of-00033.gguf"), "IQ3_KS")
        self.assertEqual(speedtest.infer_quant("Qwen4-35B-A3B-Avalon-IQ4K-00001-of-00003.gguf"), "IQ4_K")
        self.assertEqual(speedtest.infer_quant("Qwen4-35B-A3B-IQ4_XS.gguf"), "IQ4_XS")


class RadianceEngineTests(unittest.TestCase):
    """Radiance (StillDeadcode/radiance, AMD GPUs): /version says engine radiance, /v1/models says owned_by radiance,
    /server_info carries engine.quant and engine.speculation, and /props imitates llama-server."""

    def _routes(self, name, speculation, owned_by="radiance"):
        return {
            "GET /v1/models": (200, {"object": "list", "data": [{"id": name, "object": "model", "owned_by": owned_by}]}),
            "GET /health": (200, {"status": "ok", "model": name, "in_flight": 0, "queue_cap": 64}),
            "GET /version": (200, {"version": "2.6.0", "engine": "radiance", "abi_version": 48}),
            "GET /server_info": (200, {
                "server": {"model": name, "version": "2.6.0", "max_model_len": 262144},
                "capabilities": {"chat": True},
                "engine": {"arch": "qwen3_5", "quant": "IQ8R", "tensor_parallel": 2,
                           "kv_groups": [{"name": "attn", "kind": "full"}], "speculation": speculation},
            }),
            # llama-server compatible /props: must not make the shape guess say llama.cpp
            "GET /props": (200, {"default_generation_settings": {"n_ctx": 262144}, "total_slots": 1}),
        }

    def test_detected_with_version_quant_and_drafter(self):
        name = "Qwen3.8-27B-IQ8R"
        ep = _serve_routes(self, self._routes(name, {"enabled": True, "drafter": "MTP", "kind": "serial", "depth": 3}),
                           model=name)
        rep = speedtest.probe_server(ep, name)
        self.assertEqual((rep.get("runtime"), rep.get("engine")), ("radiance", "radiance"))
        self.assertEqual(rep.get("engine_version"), "2.6.0")
        self.assertEqual(rep.get("quant"), "IQ8R")
        self.assertEqual(rep.get("drafter"), "mtp")
        self.assertEqual(speedtest.infer_engine_auto(ep, name), "radiance")

    def test_speculation_disabled_is_off(self):
        ep = _serve_routes(self, self._routes("local/a", {"enabled": False}), model="local/a")
        self.assertEqual(speedtest.probe_server(ep, "local/a").get("drafter"), "off")

    def test_version_endpoint_alone_is_enough(self):
        ep = _serve_routes(self, self._routes("local/a", {"enabled": False}, owned_by="system"), model="local/a")
        self.assertEqual(speedtest.probe_server(ep, "local/a").get("engine"), "radiance")

    def test_text_and_process_name(self):
        self.assertEqual(speedtest.infer_engine_from_text("radiance"), "radiance")
        self.assertEqual(speedtest.infer_engine_from_text("radiance llama-server compat"), "radiance")
        self.assertEqual(speedtest.parse_human_note("Radiance 引擎，两张 R9700").get("engine"), "radiance")
        self.assertIsNone(speedtest.infer_engine_from_text("radiances"))
        self.assertEqual(speedtest._rank_listening_process("radiance", True), 1)

    def test_radiance_quant_names(self):
        cases = {
            "iq4r-v4": "IQ4R-V4", "iq4r-s-v4": "IQ4R-S-V4", "IQ8R": "IQ8R", "iq8r-rtn": "IQ8R-RTN",
            "iq8r-dflash": "IQ8R", "IQ6R-L": "IQ6R-L", "iqr-v4": "IQR-V4", "exl3-v3": "EXL3-V3",
            "w4nl64a8h": "W4NL64A8H", "w4nl64-i8": "W4NL64-I8", "w4nl64-i8-hc8m": "W4NL64-I8", "W4A8": "W4A8",
            "Qwen4-35B-A3B-IQ4R-V4": "IQ4R-V4", "Qwen3.8-27B-IQ8R": "IQ8R",
        }
        for raw, want in cases.items():
            self.assertEqual(speedtest.infer_quant(raw), want, raw)
        for raw in ("iq8rx", "xiq4r", "exl3i"):
            self.assertIsNone(speedtest.infer_quant(raw), raw)
        # 引擎自报的小写名统一成大写，天梯图上不会因大小写分成两组
        self.assertEqual(speedtest.merge_quant(None, "w4nl64-i8"), "W4NL64-I8")
        self.assertEqual(speedtest.merge_quant("IQ4R-V4", "iq4r-v4"), "IQ4R-V4")

    def test_radiance_glued_moe_model_names(self):
        self.assertEqual(speedtest.map_model_id("qwen4moe35b-w4nl64-i8-hc8m"), "qwen4-35b-a3b")
        self.assertEqual(speedtest.map_model_id("qwen4moe35b"), "qwen4-35b-a3b")
        self.assertEqual(speedtest.map_model_id("qwen3.6moe35b-iq4r-v4"), "qwen36-35b-a3b")
        self.assertIsNone(speedtest.map_model_id("qwen4moe35b-a4b"))   # 激活参数量对不上
        self.assertIsNone(speedtest.map_model_id("qwen4exp-w4nl64-i8"))  # 没写参数量，不猜


class DraftDisplayTests(unittest.TestCase):
    """Acceptance is labelled by the drafter actually running, plus tokens per step (comparable across drafters)."""

    def test_step_tokens(self):
        # 256 tokens, 185 accepted -> 71 steps -> 3.61 tokens a step (DFlash2 at depth 7, ~37% acceptance)
        self.assertEqual(speedtest.draft_step_tokens(256, 185), 3.61)
        self.assertIsNone(speedtest.draft_step_tokens(0, 0))
        self.assertIsNone(speedtest.draft_step_tokens(10, 10))

    def test_label_follows_drafter(self):
        with mock.patch.object(speedtest, "LANG", "zh"):
            r = {"draft_n": 500, "draft_accepted": 185, "draft_gen": 256}
            self.assertEqual(speedtest.draft_text(r, "dflash2"), " | DFlash2 接受率 37%（每步 3.6 tok）")
            self.assertEqual(speedtest.draft_text(r, "mtp"), " | MTP 接受率 37%（每步 3.6 tok）")
            self.assertEqual(speedtest.draft_text({"draft_n": 10, "draft_accepted": 5}, None), " | 投机解码接受率 50%")

    def test_radiance_timings_flow_into_result(self):
        stats = speedtest._draft_stats({"draft_n": 500, "draft_n_accepted": 185, "predicted_n": 256})
        self.assertEqual(stats, {"draft_n": 500, "draft_accepted": 185, "draft_gen": 256})


def _serve_chat(testcase, mode="code", reject_kwargs=False, seen=None):
    """Fake chat server for the code tier. mode: code (writes Python) / prose / think (reasoning_content only)."""
    code_lines = ["```python\n", "from dataclasses import dataclass\n", "import heapq\n", "\n",
                  "@dataclass\n", "class Job:\n", "    job_id: str\n", "\n", "def run() -> None:\n", "    pass\n"]

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            raw = json.dumps({"data": [{"id": "m"}]}).encode()
            self.send_response(200 if self.path.endswith("/models") else 404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0") or 0)) or b"{}")
            if seen is not None:
                seen.append(body)
            if reject_kwargs and "chat_template_kwargs" in body:
                raw = b'{"error":"unknown field chat_template_kwargs"}'
                self.send_response(400)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            n = int(body.get("max_tokens") or 16)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for i in range(n):
                if mode == "think":
                    delta = {"reasoning_content": "Let me think about the queue design. "}
                elif mode == "prose":
                    delta = {"content": "Memory bandwidth matters. "}
                else:
                    delta = {"content": code_lines[i % len(code_lines)]}
                self.wfile.write(f"data: {json.dumps({'choices': [{'delta': delta}]})}\n\n".encode())
            timings = {"prompt_n": 1000, "prompt_ms": 100.0, "prompt_per_second": 10000.0, "predicted_n": n,
                       "predicted_ms": 1000.0, "predicted_per_second": 300.0,
                       "draft_n": 700, "draft_n_accepted": 380}
            self.wfile.write(f"data: {json.dumps({'choices': [{'delta': {}, 'finish_reason': 'length'}], 'timings': timings})}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    testcase.addCleanup(srv.server_close)
    testcase.addCleanup(srv.shutdown)
    speedtest._PROBE_RESULT_CACHE.clear()
    return f"http://127.0.0.1:{srv.server_address[1]}/v1"


class PromptEchoTests(unittest.TestCase):
    """A text tier where the model copies the excerpt instead of writing is invalid: drafters guess it all."""

    ESSAY = ("The narrator admires the detective yet keeps a certain distance from him. " * 3
             + "Holmes wants puzzles more than company, and he reasons from small physical traces to habits. " * 3)

    def _fake(self, echo):
        def run(endpoint, model, prompt, gen_tokens, no_think=False, **kw):
            body = prompt.partition("\n\n")[2]
            text = "import os\nimport re\ndef f(): pass" if "Implement the Python module" in prompt else body[:1200] if echo(prompt) else self.ESSAY
            return {"prompt_tokens": len(prompt) // 4, "prompt_tokens_reported": len(prompt) // 4,
                    "gen_tokens": gen_tokens, "tg_tps": 300.0 if echo(prompt) else 70.0, "pp_tps": 2000.0,
                    "sse_tg_tps": 70.0, "ttft_ms": 500.0, "source": "timings", "pp_native": True,
                    "content_head": text, "output_text": text}
        return run

    def _tiers(self, echo, ctx, fake=None, **kw):
        lines: List[str] = []
        with mock.patch.object(speedtest, "run_single_completion", side_effect=fake or self._fake(echo)) as self.calls, \
                mock.patch.object(speedtest, "probe_server", return_value={}), \
                mock.patch.object(speedtest, "server_busy", return_value=False):
            try:
                res = speedtest.run_benchmark_tiers("http://127.0.0.1:1/v1", "m", ctx, 256, 3, warmup=False,
                                                    log=lambda m, c=None: lines.append(m), **kw)
            except speedtest.TimingInvalidError as e:
                res = e
        return res, "\n".join(lines)

    def test_copied_share(self):
        p = speedtest.build_prompt(1024, "n1")
        excerpt = p.partition("\n\n")[2]
        self.assertGreater(speedtest.copied_share(p, p[:1200]), 0.8)
        # 换行、大小写、标点不同也算照抄
        self.assertGreater(speedtest.copied_share(p, " ".join(excerpt[:1200].upper().split()).replace(",", "")), 0.9)
        self.assertEqual(speedtest.copied_share(p, self.ESSAY), 0.0)
        # 复述题目要求、引用一小句都正常
        question = p[p.rindex("Question:"):]
        self.assertEqual(speedtest.copied_share(p, question), 0.0)
        quote = " ".join(excerpt.split()[:12])
        self.assertLess(speedtest.copied_share(p, self.ESSAY + quote), speedtest.ECHO_MAX_SHARE)
        for empty in ("", "one two"):
            self.assertEqual(speedtest.copied_share(p, empty), 0.0)

    def test_output_text_includes_reasoning(self):
        speedtest._NO_THINK_PARAM_ENDPOINTS.clear()
        r = speedtest.run_single_completion(_serve_chat(self, "think"), "m", "hello", 64)
        self.assertIn("Let me think", r["output_text"])

    def _thinking_fake(self, echo, stops_copying=True, off_works=True, on_retry=None, native=True):
        """Opens its reasoning with a copy of the prompt at 300 tok/s, then writes its own text at 50 tok/s.

        One chunk is 10 tokens. With thinking off (when that works) it writes its own text at 60 tok/s."""
        own = " ".join(f"thought{i} moves{i} onward{i}" for i in range(4000))
        def run(endpoint, model, prompt, gen_tokens, no_think=False, trace=None, **kw):
            code = "Implement the Python module" in prompt
            if (no_think or trace is not None) and not code and on_retry:
                on_retry()
            n = len(prompt) // 4
            copies = not code and echo(prompt) and not (no_think and off_works)
            full = (prompt * (1 if stops_copying else 9) + "\n\n" + own if copies else own)[:gen_tokens * 4]
            if code:
                full = "import os\nimport re\ndef f(): pass"
            ms = 0.0
            for k in range(10, gen_tokens + 1, 10):
                ms += 10 * 1000 / (300 if copies and (k * 4 <= len(prompt) or not stops_copying) else 50)
                if trace is not None:
                    trace.append({"chars": min(len(full), k * 4), "t": ms / 1000,
                                  "timings": {"predicted_n": k, "predicted_ms": ms, "draft_n": k * 2, "draft_n_accepted": k // 2} if native else None})
            return {"prompt_tokens": n, "prompt_tokens_reported": n, "gen_tokens": gen_tokens,
                    "tg_tps": 335.0 if copies else 60.0 if no_think else 70.0, "pp_tps": 2000.0,
                    "sse_tg_tps": 70.0, "ttft_ms": 500.0, "source": "timings", "pp_native": True, "tokens_estimated": False,
                    "content_head": "" if copies else full[:8000], "think_chars": len(full) if copies else 0, "output_text": full}
        return run

    @staticmethod
    def _short(p):
        return len(p) < 10000

    def test_copied_opening_is_skipped_with_thinking_still_on(self):
        res, log = self._tiers(None, [1024, 32768], fake=self._thinking_fake(self._short))
        self.assertEqual([(r["tg_tps"], r.get("echo_skipped"), r.get("thinking_off")) for r in res],
                         [(50.0, True, None), (70.0, None, None), (60.0, None, None)])
        self.assertTrue(256 <= res[0]["gen_tokens"] <= 266, res[0]["gen_tokens"])
        self.assertEqual((res[0]["runs"], res[0]["source"]), (3, "timings"))
        self.assertEqual(res[0]["draft_accept_rate"], 0.25)  # 只算抄完之后的草稿
        # 只有代码档关了思考
        self.assertTrue(all("Implement the Python module" in c.args[2] for c in self.calls.call_args_list if c.kwargs.get("no_think")))
        for text in ("思考照常开着，等它抄完再计速", "（等抄完题目再计速，输入", "335 tok/s 只是抄原文的速度",
                     "已跳过抄题的", "已采用跳过抄题后的成绩：50.0 tok/s"):
            self.assertIn(text, log)
        # 两档测法不同，不能互比并触发「偶发波动」重测；两轮抄题已定局，第 3 轮不再跑；原因只说一次
        self.assertNotIn("偶发波动", log)
        self.assertEqual(log.count("无效"), 3)
        self.assertNotIn("已排除第", log)
        self.assertEqual(len(speedtest.echo_notes(res)), 1)
        self.assertIn("[1k]", speedtest.echo_notes(res)[0])

    def test_thinking_is_turned_off_when_the_copy_never_ends(self):
        res, log = self._tiers(None, [1024], fake=self._thinking_fake(lambda p: True, stops_copying=False), code=False)
        self.assertEqual([(r["tg_tps"], r.get("thinking_off"), r.get("echo_skipped")) for r in res], [(60.0, True, None)])
        self.assertIn("抄完题目后没有足够的内容可计速", log)

    def test_long_prompts_and_slow_machines_go_straight_to_thinking_off(self):
        res, log = self._tiers(None, [32768], fake=self._thinking_fake(lambda p: True), code=False)
        self.assertTrue(res[0]["thinking_off"])
        self.assertIn("等它抄完要很久", log)
        with mock.patch.object(speedtest, "benchmark_context", return_value=({"tg_tps": 5.0}, 4.0)) as bc:
            for tg, limit, mode in ((5.0, None, "no_think"), (300.0, None, "skip_copy"), (300.0, 2048, "no_think")):
                speedtest.retry_echoed_tier({"tg_tps": tg, "timing_invalid": "echo"}, "e", "m", 1024, 256, 3,
                                            log=lambda *a: None, ctx_limit=limit)
                self.assertTrue(bc.call_args.kwargs.get(mode), (tg, limit))

    def test_tier_stays_invalid_when_nothing_helps(self):
        res, log = self._tiers(None, [1024], fake=self._thinking_fake(lambda p: True, stops_copying=False, off_works=False), code=False)
        self.assertIsInstance(res, speedtest.TimingInvalidError)
        self.assertIn("重测后仍然无效", log)
        self.assertTrue(speedtest.still_thinking({"think_chars": 900, "content_head": ""}))
        self.assertFalse(speedtest.still_thinking({"think_chars": 0, "content_head": "x"}))

    def test_failed_rerun_keeps_the_other_tiers(self):
        def boom():
            raise RuntimeError("server gone")
        res, log = self._tiers(None, [1024, 32768], fake=self._thinking_fake(self._short, on_retry=boom))
        self.assertEqual([r.get("workload") for r in res], [None, "code"])
        self.assertIn("重测未完成（server gone）", log)

    def test_stopping_the_rerun_keeps_finished_tiers(self):
        def stop():
            raise KeyboardInterrupt
        res, _ = self._tiers(None, [1024, 32768], fake=self._thinking_fake(lambda p: len(p) > 10000, on_retry=stop),
                             keep_partial=True)
        self.assertEqual([r["tg_tps"] for r in res], [70.0, 60.0])
        self.assertFalse(any(r.get("thinking_off") or r.get("echo_skipped") for r in res))

    def test_copy_end(self):
        p = speedtest.build_prompt(1024, "n1")
        self.assertEqual(speedtest.copy_end(p, self.ESSAY), 0)
        self.assertEqual(speedtest.copy_end(p, p + "\n\n" + self.ESSAY), len(p.rstrip(".")))
        # 夹了几个对不上的词仍算同一段；抄完很久以后再引用一句，不算开头的照抄
        words = p.split()
        noisy = " ".join(words[:300] + ["um", "so"] + words[300:])
        self.assertGreater(speedtest.copy_end(p, noisy + " " + self.ESSAY), len(noisy) - 5)
        later = " ".join(words[:60]) + " " + self.ESSAY + " ".join(words[200:240])
        self.assertLess(speedtest.copy_end(p, later), len(" ".join(words[:60])) + 5)

    def test_time_after_the_copy_without_engine_timings(self):
        fake = self._thinking_fake(lambda p: True, native=False)
        p = speedtest.build_prompt(1024, "n1")
        trace = []
        r = fake("e", "m", p, 1600, trace=trace)
        got = speedtest.sample_after_copy(p, r, trace, 256)
        self.assertEqual((got["source"], got["tokens_estimated"]), ("sse", True))
        self.assertAlmostEqual(got["tg_tps"], 50.0, delta=1.5)
        # 刚抄完就到上限，剩下的太少，不计速
        trace = []
        r = fake("e", "m", p, len(p) // 4 + 60, trace=trace)
        self.assertIsNone(speedtest.sample_after_copy(p, r, trace, 256))

    def test_chunk_timings_are_requested_only_for_a_trace_and_dropped_when_refused(self):
        seen = []
        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append("timings_per_token" in body)
                if seen[-1]:
                    self.send_response(400); self.send_header("Content-Length", "0"); self.end_headers(); return
                self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.end_headers()
                for t in ("a", "b", "c"):
                    self.wfile.write(b"data: " + json.dumps({"choices": [{"delta": {"content": t}}]}).encode() + b"\n\n")
                self.wfile.write(b"data: [DONE]\n\n")
            def do_GET(self):
                self.send_response(404); self.send_header("Content-Length", "0"); self.end_headers()
            def log_message(self, *a): pass
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.addCleanup(speedtest._NO_CHUNK_TIMINGS_ENDPOINTS.clear)
        ep = f"http://127.0.0.1:{srv.server_address[1]}/v1"
        speedtest.run_single_completion(ep, "m", "hi", 8)
        trace = []
        speedtest.run_single_completion(ep, "m", "hi", 8, trace=trace)
        self.assertEqual(seen, [False, True, False])
        self.assertEqual([c["chars"] for c in trace], [1, 2, 3])

    def test_result_cards_explain_both_kinds_of_rerun(self):
        a, b = {"ctx_prompt": 1024, "echo_skipped": True}, {"ctx_prompt": 32768, "thinking_off": True}
        self.assertEqual([speedtest.echo_tag(x) for x in (a, b, {})], [" · 已跳过抄题", " · 已关思考", ""])
        self.assertEqual(len(speedtest.echo_notes([a, b, {"ctx_prompt": 1}])), 2)
        self.assertEqual(speedtest.echo_notes([{"ctx_prompt": 1024}]), [])
        with mock.patch.object(speedtest, "LANG", "en"):
            self.assertIn("copied the question", speedtest.echo_notes([a])[0])

    def test_rerun_notes_wrap_inside_the_summary_card(self):
        tier = {"ctx_prompt": 1024, "tg_tps": 53.0, "runs": 3, "source": "timings"}
        payload = {"hardware": {"hw_raw": "RTX 5090", "gpu_count": 1}, "software": {}, "model": {"model_raw": "m"},
                   "results": [{**tier, "echo_skipped": True}, {**tier, "ctx_prompt": 32768, "thinking_off": True}]}
        for lang in ("zh", "en"):
            err = io.StringIO()
            with mock.patch.object(speedtest, "LANG", lang), mock.patch.object(speedtest, "_terminal_columns", return_value=80), \
                    contextlib.redirect_stderr(err):
                speedtest.print_summary(payload)
            lines = err.getvalue().splitlines()
            start = next(i for i, x in enumerate(lines) if x.startswith("  ! [1k]"))
            self.assertGreater(len(lines[start:-1]), 4)  # 两条说明都换了行
            self.assertLessEqual(max(speedtest._display_width(x) for x in lines[start:-1]), 78)

    def test_web_page_shows_the_notes_in_both_languages(self):
        import ui
        engines = []
        for lang, words in (("zh", ("已跳过抄题", "已关思考")), ("en", ("copied part skipped", "thinking off"))):
            page = ui.render_page("tok", "https://example.invalid/submit", lang, None, engines)
            self.assertIn('id="echo-note"', page)
            for w in words:
                self.assertIn(w, page)
        self.assertNotIn("抄题", page)

    def test_echoed_tier_is_dropped_but_other_tiers_and_code_stay(self):
        # 关了思考照样抄：这一档仍然作废
        res, log = self._tiers(lambda p: len(p) < 10000, [1024, 32768])
        self.assertEqual([r.get("workload") for r in res], [None, "code"])
        self.assertGreater(res[0]["ctx_prompt"], 20000)
        self.assertEqual(res[1]["runs"], 2)
        self.assertIn("照抄题目", log)
        self.assertIn("[1k] 成绩无效", log)
        self.assertFalse(any(k in r for r in res for k in ("output_text", "copied_share", "timing_invalid")))

    def test_all_text_tiers_echoed_raises(self):
        res, _ = self._tiers(lambda p: True, [1024], code=False)
        self.assertIsInstance(res, speedtest.TimingInvalidError)
        self.assertIn("照抄", str(res))

    def test_normal_writing_is_kept(self):
        res, log = self._tiers(lambda p: False, [1024], code=False)
        self.assertEqual(res[0]["tg_tps"], 70.0)
        self.assertNotIn("无效", log)

    def test_minority_of_echoed_runs_is_excluded(self):
        ok = {"tg_tps": 70.0, "pp_tps": 2000.0, "ttft_ms": 500.0, "copied_share": 0.05}
        bad = dict(ok, tg_tps=330.0, copied_share=0.9)
        self.assertIsNone(speedtest.tier_timing_problem([ok, ok, bad]))
        self.assertEqual(speedtest.measurement_quality([ok, ok, bad])["excluded_runs"], [{"run": 3, "reason": "echo"}])
        self.assertEqual(speedtest.tier_timing_problem([ok, bad, bad]), "echo")

    def test_estimates_still_work_after_an_echoed_tier(self):
        prev = {"ctx_prompt": 1024, "pp_tps": 100.0, "tg_tps": 300.0, "timing_invalid": "echo"}
        self.assertGreater(speedtest.estimate_run_seconds(32768, 256, prev), 300)


class CodeTierTests(unittest.TestCase):
    """A fixed coding task (thinking off) runs after the text tiers and is uploaded as workload=code."""

    def setUp(self):
        speedtest._NO_THINK_PARAM_ENDPOINTS.clear()
        speedtest._NO_IGNORE_EOS_ENDPOINTS.clear()

    def test_prompt_is_about_1k_tokens_and_has_no_code_to_copy(self):
        p = speedtest.build_code_prompt("n1")
        self.assertTrue(3500 <= len(p) <= 5500, len(p))
        self.assertFalse(speedtest.looks_like_code(p))
        self.assertNotIn("```", p)

    def test_looks_like_code(self):
        self.assertTrue(speedtest.looks_like_code("```python\nimport heapq\n\nclass Q:\n    pass\n\ndef f():\n    pass\n"))
        self.assertFalse(speedtest.looks_like_code("Memory bandwidth matters for decode speed. " * 20))

    def test_code_tier_runs_last_with_thinking_off(self):
        seen: list = []
        ep = _serve_chat(self, "code", seen=seen)
        res = speedtest.run_benchmark_tiers(ep, "m", [1024], 64, 1, warmup=False, log=lambda m, c=None: None)
        self.assertEqual([r.get("workload") for r in res], [None, "code"])
        code = res[-1]
        self.assertEqual(code["gen_tokens"], speedtest.CODE_GEN_TOKENS)
        self.assertEqual(code["draft_accept_rate"], round(380 / 700, 3))
        self.assertNotIn("content_head", code)
        code_reqs = [b for b in seen if b.get("chat_template_kwargs")]
        self.assertTrue(code_reqs and all(b["chat_template_kwargs"] == {"enable_thinking": False} for b in code_reqs))
        self.assertTrue(all(b.get("thinking_budget") == 0 for b in code_reqs))
        self.assertTrue(all("chat_template_kwargs" not in b for b in seen if b.get("max_tokens") == 64))

    def test_hy4_gets_its_own_thinking_switch(self):
        for name in ("hy4.1-flash", "tencent/Hy4-flash"):
            seen: list = []
            ep = _serve_chat(self, "code", seen=seen)
            speedtest.run_benchmark_tiers(ep, name, [1024], 64, 1, warmup=False, log=lambda m, c=None: None)
            code_reqs = [b for b in seen if b.get("chat_template_kwargs")]
            self.assertTrue(code_reqs, name)
            for b in code_reqs:
                self.assertEqual(b["chat_template_kwargs"], {"enable_thinking": False, "reasoning_effort": "no_think"})

    def test_dfly_names_are_one_drafter(self):
        for v in ("dfly", "DFLY", "DFly2.1", "dfly2"):
            self.assertEqual(speedtest.normalize_drafter(v), "dfly2", v)

    def test_server_rejecting_the_switch_is_retried_without_it(self):
        ep = _serve_chat(self, "code", reject_kwargs=True)
        res = speedtest.run_benchmark_tiers(ep, "m", [1024], 64, 1, warmup=False, log=lambda m, c=None: None)
        self.assertEqual(res[-1].get("workload"), "code")

    def test_still_thinking_or_prose_is_not_uploaded(self):
        for mode in ("think", "prose"):
            lines: list = []
            ep = _serve_chat(self, mode)
            res = speedtest.run_benchmark_tiers(ep, "m", [1024], 64, 1, warmup=False, log=lambda m, c=None: lines.append(m))
            self.assertEqual([r.get("workload") for r in res], [None], mode)
            self.assertTrue(any("[代码]" in x or "[code]" in x for x in lines), mode)

    def test_no_code_flag(self):
        ep = _serve_chat(self, "code")
        res = speedtest.run_benchmark_tiers(ep, "m", [1024], 64, 1, warmup=False, log=lambda m, c=None: None, code=False)
        self.assertEqual(len(res), 1)
        self.assertTrue(speedtest.parse_args(["--no-code"]).no_code)

    def test_result_label(self):
        with mock.patch.object(speedtest, "LANG", "zh"):
            self.assertEqual(speedtest.result_label({"workload": "code", "ctx_prompt": 1000}), "代码")
            self.assertEqual(speedtest.result_label({"ctx_prompt": 32768}), "32k")


class EngineVersionTests(unittest.TestCase):
    """llama.cpp / Ollama / vLLM versions, from the server's reply all the way to the uploaded data."""

    def _chat(self, fingerprint=None, n=80):
        extra = {"system_fingerprint": fingerprint} if fingerprint is not None else {}
        lines = [dict(choices=[{"delta": {"content": "tok "}}], **extra)] * n
        lines.append(dict(choices=[{"delta": {}}], timings={
            "prompt_n": 100, "prompt_per_second": 1000.0, "predicted_n": n, "predicted_per_second": 50.0}, **extra))
        return 200, "".join(f"data: {json.dumps(x)}\n\n" for x in lines) + "data: [DONE]\n\n"

    def _payload(self, routes, *argv, model="m"):
        ep = _serve_routes(self, routes, model=model)
        out = io.StringIO()
        with mock.patch.object(speedtest, "detect_hardware", return_value={"kind": "gpu", "hw_raw": "RTX 4090", "gpu_count": 1}), \
                mock.patch.object(speedtest, "_detect_local_process_engine", return_value=None), \
                mock.patch.object(speedtest, "save_pending_payload", return_value=None), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            rc = speedtest.main(["--endpoint", ep, "--model", model, "--ctx", "1k", "--runs", "1", "--no-warmup",
                                 "--no-code", "--anonymous", "--dry-run", *argv])
        self.assertEqual(rc, 0)
        text = out.getvalue()
        return json.loads(text[text.index("{"):text.rindex("}") + 1])

    def _sw(self, *a, **kw):
        sw = self._payload(*a, **kw)["software"]
        return sw["engine"], sw["engine_version"], (sw["detected_from"] or {}).get("engine_version")

    def test_build_info_formats(self):
        for text, want in (("b6123-abcdef0", "b6123"), ("b1-abc1234", "b1-abc1234"), ("b0-unknown", None),
                           ("Strata 0.1.58", "0.1.58"), ("unsloth-studio/2026.12.1", None)):
            self.assertEqual(speedtest._apply_probe_map("version_text", text), want, text)

    def test_llamacpp_props(self):
        props = {"build_info": "b1-abc1234", "default_generation_settings": {"n_ctx": 8192}, "total_slots": 1}
        self.assertEqual(self._sw({"GET /props": (200, props), "POST /v1/chat/completions": self._chat("b9999-fffffff")}),
                         ("llamacpp", "b1-abc1234", "server"))

    def test_llamacpp_behind_a_proxy_uses_the_reply(self):
        routes = {"GET /v1/models": (200, {"data": [{"id": "m", "owned_by": "llamacpp"}]}),
                  "POST /v1/chat/completions": self._chat("b6123-abcdef0")}
        self.assertEqual(self._sw(routes), ("llamacpp", "b6123", "server"))
        self.assertEqual(self._sw(routes, "--engine-version", "mine"), ("llamacpp", "mine", "user"))

    def test_fingerprint_of_other_engines_is_ignored(self):
        for owner, fp in (("llamacpp", "fp_ollama"), ("llamacpp", "b0-unknown"), ("strata", "b6123-abcdef0")):
            routes = {"GET /v1/models": (200, {"data": [{"id": "m", "owned_by": owner}]}),
                      "POST /v1/chat/completions": self._chat(fp)}
            self.assertEqual(self._sw(routes), (owner, None, None))

    def test_fingerprint_follows_the_latest_reply(self):
        routes = {"POST /v1/chat/completions": self._chat("b6123-abcdef0")}
        ep = _serve_routes(self, routes)
        for fp, want in (("b6123-abcdef0", "b6123"), ("b7000-abcdef0", "b7000"), (None, None)):
            routes["POST /v1/chat/completions"] = self._chat(fp)
            speedtest.run_single_completion(ep, "m", "hi", 80)
            args = argparse.Namespace(engine="llamacpp", engine_version=None)
            speedtest.fill_version_from_fingerprint(args, ep)
            self.assertEqual(args.engine_version, want)

    def test_vllm(self):
        routes = {"GET /v1/models": (200, {"data": [{"id": "m", "owned_by": "vllm"}]}),
                  "GET /version": (200, {"version": "0.11.2"}), "POST /v1/chat/completions": self._chat()}
        self.assertEqual(self._sw(routes), ("vllm", "0.11.2", "server"))

    def test_ollama(self):
        reply = "\n".join(json.dumps(x) for x in (
            {"message": {"content": "tok "}, "done": False}, {"message": {"content": "tok "}, "done": False},
            {"message": {"content": ""}, "done": True, "prompt_eval_count": 100, "prompt_eval_duration": 10 ** 8,
             "eval_count": 80, "eval_duration": 10 ** 9}))
        routes = {"GET /api/version": (200, {"version": "0.12.0"}), "POST /api/chat": (200, reply),
                  "POST /v1/chat/completions": self._chat("fp_ollama")}
        self.assertEqual(self._sw(routes), ("llamacpp", "0.12.0", "server"))


class InstalledVersionTests(unittest.TestCase):
    """Splash and qwen4_fast have no version in their HTTP API: it comes from their install records on this machine."""

    def setUp(self):
        tmp = _tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = os.path.realpath(tmp.name)

    def _write(self, *parts, text=""):
        path = os.path.join(self.tmp, *parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def _splash(self, version, *root):
        self._write(*root, "release.json", text=json.dumps({"version": version}))
        self._write(*root, "install", "launcher.py")
        return self._write(*root, "engine", "splash-engine")

    def _report(self, ep, engine=None):
        args = argparse.Namespace(engine=engine, engine_version=None, kv_cache=None, quant="x", drafter=None, mtp=None,
                                  api_key=None)
        speedtest.apply_self_report(args, ep, "m")
        return args.engine, args.engine_version, (speedtest.build_detected_from(args) or {}).get("engine_version")

    def test_clean_version(self):
        for text in ("1.8.1", "v0.3.0", "261214-f35ab9b-e2"):
            self.assertEqual(speedtest._clean_version(text), text)
        for bad in ("local-source", "", None, 3, "1.0 /Users/me", "1" * 60):
            self.assertIsNone(speedtest._clean_version(bad))

    def test_splash_install_layouts(self):
        for root in (("Cellar", "splash", "1.8.1", "libexec"), ("Splash.app", "Contents", "Resources", "splash")):
            engine = self._splash("1.8.1", *root)
            self.assertEqual(speedtest.splash_version_from_files(["/usr/lib/dyld", engine, engine]), "1.8.1")
        other = self._splash("1.7.8", "old")
        self.assertIsNone(speedtest.splash_version_from_files([engine, other]))   # two installs: no guess
        # a source checkout has no release.json, and another program's release.json is not Splash's
        self._write("src", "install", "launcher.py")
        self._write("app", "release.json", text='{"version": "9.9"}')
        self.assertIsNone(speedtest.splash_version_from_files(
            [os.path.join(self.tmp, "src", "engine", "x"), os.path.join(self.tmp, "app", "python", "x")]))

    @unittest.skipUnless(sys.platform == "darwin", "Splash runs on macOS only")
    def test_splash_from_the_listening_process(self):
        # like Homebrew: started through the opt/ symlink, installed in Cellar/<version>
        self._splash("1.8.1", "Cellar", "splash", "1.8.1", "libexec")
        os.makedirs(os.path.join(self.tmp, "opt"))
        os.symlink(os.path.join(self.tmp, "Cellar", "splash", "1.8.1"), os.path.join(self.tmp, "opt", "splash"))
        held = open(os.path.join(self.tmp, "opt", "splash", "libexec", "engine", "splash-engine"), encoding="utf-8")
        self.addCleanup(held.close)
        ep = _serve_routes(self, {"GET /v1/models": (200, {"data": [{"id": "m", "owned_by": "splash"}]})})
        self.assertEqual(self._report(ep), ("splash", "1.8.1", "server"))

    def _qwen(self, tag, backend="iq3_xxs (kv=int8, max_seq=65536, gpu=RTX 4070)", **kw):
        self._write(".qwen4_fast", "state.json", text=json.dumps({"binary_release_tag": tag, "models_dir": "/home/me/m"}))
        ep = _serve_routes(self, {"GET /health": (200, {"status": "ok", "service": "qwen4_fast", "backend": backend})})
        with mock.patch.object(speedtest.os.path, "expanduser", return_value=self.tmp):
            return self._report(ep, **kw)

    def test_qwen4_fast_release_tag(self):
        self.assertEqual(self._qwen("261214-f35ab9b-e2"), ("qwen4_fast", "261214-f35ab9b-e2", "guess"))
        self.assertEqual(self._qwen("local-source"), ("qwen4_fast", None, None))
        self.assertEqual(self._qwen("261214-f35ab9b", backend="custom (./mine)"), ("qwen4_fast", None, None))
        self.assertEqual(self._qwen("261214-f35ab9b", engine="strata")[1], None)

    def test_missing_or_broken_record(self):
        self.assertEqual(speedtest._read_json_file(os.path.join(self.tmp, "none.json")), {})
        self.assertEqual(speedtest._read_json_file(self._write("bad.json", text="{oops")), {})
        self.assertEqual(speedtest._read_json_file(self._write("list.json", text="[1]")), {})


class ReviewFixTests(unittest.TestCase):
    """--resubmit honours --dry-run / --anonymous, strict --ctx, unique result files, CLI options in the web UI."""

    CID = "0123456789abcdef0123456789abcdef"

    def setUp(self):
        tmp = _tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        patcher = mock.patch.object(speedtest, "get_results_dir", return_value=self.dir)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _submit_server(self, status=200):
        got: list = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                raw = json.dumps({"ok": True, "record_id": 1, "results": []}).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{srv.server_address[1]}/submit", got

    def _saved(self):
        path = speedtest.save_pending_payload({
            "schema_version": 1, "client_id": self.CID, "hardware": {"hw_raw": "x"}, "model": {"model_raw": "m"},
            "results": [{"ctx_prompt": 1024, "tg_tps": 50}]})
        with open(path, "rb") as f:
            return path, f.read()

    def _cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            code = speedtest.cli(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_resubmit_dry_run_never_uploads(self):
        url, got = self._submit_server()
        path, before = self._saved()
        for extra, has_id in (([], True), (["--anonymous"], False)):
            code, out, err = self._cli("--resubmit", "--dry-run", "--submit-url", url, "--stats-url", "", *extra)
            self.assertEqual(code, 0)
            self.assertEqual("client_id" in json.loads(out), has_id)
            self.assertIn("未上传", err)
        self.assertEqual(got, [])
        self.assertEqual(speedtest.find_latest_pending(), path)   # still pending
        with open(path, "rb") as f:
            self.assertEqual(f.read(), before)

    def test_resubmit_anonymous_drops_client_id_but_keeps_the_file(self):
        url, got = self._submit_server()
        path, before = self._saved()
        self.assertEqual(self._cli("--resubmit", "--anonymous", "--submit-url", url, "--stats-url", "")[0], 0)
        self.assertEqual(len(got), 1)
        self.assertNotIn("client_id", got[0])
        self.assertEqual(got[0]["results"][0]["tg_tps"], 50)
        with open(path.replace(".json", ".uploaded.json"), "rb") as f:
            self.assertEqual(f.read(), before)

        self._saved()
        self.assertEqual(self._cli("--resubmit", "--submit-url", url, "--stats-url", "")[0], 0)
        self.assertEqual(got[1]["client_id"], self.CID)   # unchanged without the flag

    def test_failed_anonymous_resubmit_hint_keeps_the_flag(self):
        url, _ = self._submit_server(status=503)
        self._saved()
        code, _, err = self._cli("--resubmit", "--anonymous", "--submit-url", url, "--stats-url", "")
        self.assertEqual(code, 1)
        self.assertIn("--resubmit --anonymous", err)

    def test_invalid_ctx_is_rejected(self):
        for text, bad in (("1kb", "1kb"), ("1k,32kb", "32kb"), ("1k;32k", "1k;32k"), ("0", "0"), ("0k", "0k"),
                          ("-1k", "-1k"), ("1.5", "1.5"), ("²", "²"), (",", ",")):
            with self.assertRaises(ValueError, msg=text) as ctx:
                speedtest.parse_ctx_list(text)
            self.assertIn(f'"{bad}"', str(ctx.exception))
        self.assertEqual(speedtest.parse_ctx_list("1K， 32k 8192,1k"), [1024, 32768, 8192])
        self.assertEqual(speedtest.parse_ctx_list("0.5k"), [512])
        for blank in (None, "", "  "):
            self.assertEqual(speedtest.parse_ctx_list(blank), [1024, 32768, 131072])

    def test_invalid_ctx_stops_before_anything_runs(self):
        import ui
        for value in ("1kb", "1k,32kb", ""):
            for extra in ([], ["--ui"]):
                with mock.patch.object(speedtest, "run_benchmark_tiers") as run, \
                        mock.patch.object(speedtest, "discover_endpoint") as scan, \
                        mock.patch.object(ui, "serve_ui") as serve:
                    code, _, err = self._cli("--non-interactive", "--ctx", value, *extra)
                self.assertEqual(code, 2)
                self.assertIn("--ctx", err)
                for m in (run, scan, serve):
                    m.assert_not_called()
        code, _, err = self._cli("--lang", "en", "--non-interactive", "--ctx", "1kb")
        self.addCleanup(speedtest.set_lang, "zh")
        self.addCleanup(speedtest.save_lang, "zh")
        self.assertEqual(code, 2)
        self.assertIn("Unrecognized context size", err)

    def test_results_saved_in_the_same_instant_are_all_kept(self):
        import datetime as real_dt
        fixed = real_dt.datetime(2026, 12, 13, 10, 0, 0, 123456)
        legacy = os.path.join(self.dir, "20261213-100000.json")   # file name of older versions
        with open(legacy, "w", encoding="utf-8") as f:
            f.write("{}")
        self.assertEqual(speedtest.find_latest_pending(), legacy)
        with mock.patch.object(speedtest, "datetime") as dt:
            dt.datetime.now.return_value = fixed
            paths = []
            for i in range(12):
                paths.append(speedtest.save_pending_payload({"i": i}))
                self.assertEqual(speedtest.find_latest_pending(), paths[-1])
            self.assertEqual(len(set(paths)), 12)
            # an already uploaded result keeps its name reserved
            speedtest.mark_uploaded(paths[0])
            self.assertNotIn(speedtest.save_pending_payload({"i": 99}), paths)
        for i, path in enumerate(paths[1:], 1):
            with open(path, encoding="utf-8") as f:
                self.assertEqual(json.load(f), {"i": i})

    # --- web UI -------------------------------------------------------------------------------------

    def _ui(self, *argv, submit_url="http://127.0.0.1:9/x"):
        import ui
        import urllib.error
        import urllib.request
        options = ui.options_from_args(speedtest, speedtest.parse_args(["--ui", *argv]))
        srv, tok = ui.create_ui_server(speedtest, submit_url, "", options=options)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def call(path, body=None):
            req = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}{path}",
                                         data=None if body is None else json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json", "X-Speedtest-Token": tok})
            try:
                with opener.open(req, timeout=10) as resp:
                    raw, status = resp.read().decode("utf-8"), resp.status
            except urllib.error.HTTPError as e:
                with e:
                    raw, status = e.read().decode("utf-8"), e.code
            return status, (raw if path == "/" else json.loads(raw))
        return call

    def _run_job(self, call, body):
        """Start a job with the benchmark itself mocked; returns (run_benchmark_tiers call, payload)."""
        hw = {"kind": "gpu", "hw_raw": "NVIDIA GeForce RTX 4090", "gpu_count": 1}
        with mock.patch.object(speedtest, "run_benchmark_tiers",
                               return_value=[{"ctx_prompt": 1024, "tg_tps": 50}]) as run, \
                mock.patch.object(speedtest, "detect_hardware", return_value=hw), \
                mock.patch.object(speedtest, "detect_server_ctx_limit", return_value=None), \
                mock.patch.object(speedtest, "probe_server", return_value={}):
            self.assertEqual(call("/api/start", dict({"endpoint": "http://127.0.0.1:9/v1", "model": "m"}, **body))[0], 200)
            deadline = time.time() + 20
            status = call("/api/status")[1]
            while status["state"] == "running" and time.time() < deadline:
                time.sleep(0.02)
                status = call("/api/status")[1]
        self.assertEqual(status["state"], "done", status)
        return run.call_args, status["payload"]

    def test_stop_cuts_a_request_the_server_is_still_reading(self):
        client_left, reading = threading.Event(), threading.Event()
        srv = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(srv.close)

        def serve():
            conn, _ = srv.accept()
            with conn:
                conn.settimeout(10)
                while b"\r\n\r\n" not in conn.recv(65536):
                    pass
                reading.set()   # 收到题目后一直不回复，等同于长时间读题
                try:
                    while conn.recv(65536):
                        pass
                    client_left.set()
                except OSError:
                    client_left.set()

        threading.Thread(target=serve, daemon=True).start()
        endpoint = f"http://127.0.0.1:{srv.getsockname()[1]}/v1"
        signal, got = speedtest.StopSignal(), []

        def bench():
            try:
                with speedtest.stoppable(signal), mock.patch.object(speedtest, "ollama_native_root", return_value=None):
                    speedtest.run_single_completion(endpoint, "m", "hi", 8, timeout=60)
            except BaseException as e:
                got.append(e)

        t = threading.Thread(target=bench, daemon=True)
        t.start()
        self.assertTrue(reading.wait(5))
        t0 = time.time()
        signal.stop()
        t.join(5)
        self.assertFalse(t.is_alive())
        self.assertLess(time.time() - t0, 2)
        self.assertIsInstance(got[0], speedtest.BenchmarkStopped)
        self.assertTrue(signal.raised)
        self.assertTrue(client_left.wait(5))

    def test_webui_stop(self):
        for finished in ([], [{"ctx_prompt": 1024, "tg_tps": 50}]):
            call, entered = self._ui(), threading.Event()

            def fake(*_a, **kw):
                self.assertTrue(kw["keep_partial"])
                entered.set()
                try:
                    while True:
                        speedtest._check_stop()
                        time.sleep(0.01)
                except KeyboardInterrupt:
                    if not finished:
                        raise
                return finished

            with mock.patch.object(speedtest, "run_benchmark_tiers", side_effect=fake), \
                    mock.patch.object(speedtest, "detect_hardware", return_value={"kind": "gpu"}), \
                    mock.patch.object(speedtest, "detect_server_ctx_limit", return_value=None), \
                    mock.patch.object(speedtest, "probe_server", return_value={}):
                self.assertEqual(call("/api/stop", {})[0], 200)   # 没在测时点了也没事
                call("/api/start", {"endpoint": "http://127.0.0.1:9/v1", "model": "m"})
                self.assertTrue(entered.wait(10))
                call("/api/stop", {})
                deadline, status = time.time() + 20, {"state": "running"}
                while status["state"] == "running" and time.time() < deadline:
                    time.sleep(0.02)
                    status = call("/api/status")[1]
            self.assertEqual(status["state"], "done" if finished else "stopped", status)
            self.assertTrue(status["stopped"] or not finished)
            self.assertEqual(bool(status["payload"]), bool(finished))

    def test_webui_plan_matches_the_real_run(self):
        call = self._ui()
        with mock.patch.object(speedtest, "detect_server_ctx_limit", return_value=100000) as limit:
            body = {"endpoint": "http://127.0.0.1:9/v1", "ctx": "1k,32k,128k", "runs": 3, "adaptive": True}
            for _ in range(2):
                self.assertEqual(call("/api/plan", body)[1],
                                 {"plan": ["1k", "代码", "32k", "64k"], "runs": ["3", "1–2", "1", "1"]})
            self.assertEqual(limit.call_count, 1)
            self.assertEqual(call("/api/plan", {"ctx": "1k", "quick": True})[1], {"plan": ["1k", "代码"], "runs": ["3", "1"]})
            self.assertEqual(call("/api/plan", {"ctx": "1k,32k", "pro": True, "runs": 3})[1]["runs"], ["5", "5", "3"])
            self.assertEqual(call("/api/plan", {"ctx": "abc"})[0], 400)
        self.assertEqual(self._ui("--no-code")("/api/plan", {"ctx": "1k"})[1]["plan"], ["1k"])

    def test_webui_quick_distinct_from_custom_1k(self):
        call = self._ui("--quick")
        run, _ = self._run_job(call, {})
        self.assertEqual(run.args[2], [1024])
        self.assertTrue(run.kwargs["quick"])
        run, _ = self._run_job(call, {"ctx": "1k", "quick": False})
        self.assertFalse(run.kwargs["quick"])

    def test_webui_pro_mode_and_form_override(self):
        call = self._ui("--pro", "--runs", "7")
        page = call("/")[1]
        self.assertIn('id="pro-input"', page)
        self.assertIn("pro: $('pro-input').checked", page)
        self.assertIn("x.sample_total", page)
        run, _ = self._run_job(call, {})
        self.assertTrue(run.kwargs["pro"])
        self.assertEqual(run.args[4], 7)
        run, _ = self._run_job(call, {"pro": False})
        self.assertFalse(run.kwargs["pro"])
        run, _ = self._run_job(self._ui(), {"pro": True, "runs": 8})
        self.assertTrue(run.kwargs["pro"])
        self.assertEqual(run.args[4], 8)

    def test_webui_uses_command_line_options(self):
        call = self._ui("--ctx", "1k,8k", "--runs", "5", "--gen-tokens", "99", "--no-warmup", "--no-code", "--anonymous",
                        "--api-key", "sk-local", "--engine", "Strata", "--engine-version", "0.2.15", "--backend", "cuda",
                        "--drafter", "dflash2", "--ctx-limit", "9000", "--fit", "gpu", "--kv-cache", "fp16",
                        "--name", "nick", "--note", "hello")
        run, payload = self._run_job(call, {})
        self.assertEqual(run[0][2:5], ([1024, 8192], 99, 5))
        kw = run[1]
        self.assertEqual((kw["warmup"], kw["code"], kw["api_key"], kw["ctx_limit"], kw["drafter"]),
                         (False, False, "sk-local", 9000, "dflash2"))
        self.assertNotIn("client_id", payload)
        sw = payload["software"]
        self.assertEqual((sw["engine"], sw["engine_version"], sw["backend"], sw["kv_cache"], sw["mtp"], sw["drafter"], sw["ctx_limit"]),
                         ("strata", "0.2.15", "cuda", "f16", True, "dflash2", 9000))
        self.assertEqual((payload["model"]["fit"], payload["nickname"], payload["note"]), ("gpu", "nick", "hello"))
        self.assertNotIn("sk-local", json.dumps(payload))

    def test_webui_form_values_win_over_the_command_line(self):
        call = self._ui("--ctx", "1k", "--runs", "5", "--anonymous", "--client-id", self.CID, "--mtp", "true",
                        "--drafter", "dflash2", "--engine", "strata", "--engine-version", "0.2.15")
        run, payload = self._run_job(call, {"ctx": "32k", "runs": 2, "anonymous": False, "mtp": False, "engine": "vllm"})
        self.assertEqual((run[0][2], run[0][4]), ([32768], 2))
        self.assertEqual(payload["client_id"], self.CID)
        sw = payload["software"]
        self.assertEqual((sw["engine"], sw["engine_version"], sw["mtp"], sw["drafter"]), ("vllm", None, False, None))

    def test_webui_without_options_keeps_the_defaults(self):
        run, payload = self._run_job(self._ui(), {})
        self.assertEqual(run[0][2:5], ([1024, 32768, 131072], 256, 3))
        self.assertEqual((run[1]["warmup"], run[1]["code"]), (True, True))
        self.assertIn("client_id", payload)

    def test_webui_page_is_prefilled_without_secrets(self):
        call = self._ui("--ctx", "1k,8k", "--anonymous", "--api-key", "sk-local", "--client-id", self.CID,
                        "--note", "</script><b>")
        page = call("/")[1]
        line = next(ln for ln in page.splitlines() if ln.startswith("const DEFAULTS"))
        self.assertIn('"ctx_tiers": [1024, 8192]', line)
        self.assertIn('"anonymous": true', line)
        self.assertNotIn("</script>", line)
        self.assertNotIn("sk-local", page)
        self.assertNotIn(self.CID, page)

    def test_webui_init_uses_endpoint_model_and_key(self):
        call = self._ui("--endpoint", "8080", "--model", "m2", "--api-key", "sk-local")
        with mock.patch.object(speedtest, "resolve_endpoint", return_value=("http://127.0.0.1:8080/v1", ["m2"])) as res, \
                mock.patch.object(speedtest, "discover_endpoint") as scan, \
                mock.patch.object(speedtest, "probe_server", return_value={}), \
                mock.patch.object(speedtest, "infer_engine_auto", return_value=None), \
                mock.patch.object(speedtest, "detect_server_quant", return_value=None), \
                mock.patch.object(speedtest, "detect_server_model_id", return_value=None), \
                mock.patch.object(speedtest, "detect_hardware", return_value={}):
            data = call("/api/init")[1]
        res.assert_called_once_with("8080", api_key="sk-local", explicit_model="m2")
        scan.assert_not_called()
        self.assertEqual(data["local_models"], ["m2"])

    def test_webui_rejects_invalid_ctx(self):
        call = self._ui()
        with mock.patch.object(speedtest, "run_benchmark_tiers") as run:
            status, data = call("/api/start", {"endpoint": "http://127.0.0.1:9/v1", "model": "m", "ctx": "1k,32kb"})
            self.assertEqual(status, 400)
            self.assertIn("32kb", data["error"])
            self.assertEqual(call("/api/status")[1]["state"], "idle")
            run.assert_not_called()

    def test_webui_dry_run_blocks_upload(self):
        url, got = self._submit_server()
        status, data = self._ui("--dry-run", submit_url=url)("/api/upload", {"payload": {"results": []}})
        self.assertEqual(status, 403)
        self.assertIn("--dry-run", data["error"])
        self.assertEqual(got, [])
        self.assertEqual(self._ui(submit_url=url)("/api/upload", {"payload": {"results": []}})[0], 200)
        self.assertEqual(len(got), 1)

    def test_main_hands_the_options_to_the_webui(self):
        import ui
        with mock.patch.object(ui, "serve_ui", return_value=0) as serve:
            self.assertEqual(self._cli("--ui", "--no-code", "--no-warmup", "--dry-run", "--hw-id", "rtx4090")[0], 0)
        opts = serve.call_args[1]["options"]
        self.assertTrue(opts["no_code"] and opts["no_warmup"] and opts["dry_run"])
        self.assertEqual(opts["ignored_flags"], ["--hw-id"])


# ---------------------------------------------------------------------------
# 引擎升级：Ollama 跑 MLX、LM Studio 跑 Splash、Strata 的 GSQ-RCO K 量化、统一引擎表、llama.cpp 的 MTP 提示
# ---------------------------------------------------------------------------
class EngineUpgradeTests(unittest.TestCase):
    def setUp(self):
        speedtest._LMSTUDIO_RUNTIME_CACHE.clear()

    def _args(self, **kw):
        import argparse
        base = dict(api_key=None, engine=None, engine_version=None, kv_cache=None, quant=None, drafter=None, mtp=None)
        base.update(kw)
        return argparse.Namespace(**base)

    def test_ollama_mlx_runner_from_ps(self):
        # 新版 Ollama：/api/ps 每个已加载模型都报 runner
        routes = {"GET /api/version": (200, {"version": "0.41.0"}),
                  "GET /api/ps": (200, {"models": [{"name": "other:latest", "runner": "llamacpp"},
                                                   {"name": "qwen4:35b-mlx", "model": "qwen4:35b-mlx", "runner": "mlx"}]}),
                  "POST /api/show": (200, {"details": {"format": "safetensors", "quantization_level": "nvfp4"}})}
        ep = _serve_routes(self, routes, model="qwen4:35b-mlx")
        rep = speedtest.probe_server(ep, "qwen4:35b-mlx")
        self.assertEqual((rep["runtime"], rep["engine"], rep["engine_version"], rep["quant"], rep["drafter"]),
                         ("ollama-mlx", "mlx", "0.41.0", "nvfp4", "off"))

    def test_ollama_mlx_from_show_format_on_older_versions(self):
        # 0.19 起的旧版：没有 runner，只能看 details.format；模型还没加载，/api/ps 是空的
        routes = {"GET /api/version": (200, {"version": "0.19.0"}),
                  "GET /api/ps": (200, {"models": []}),
                  "POST /api/show": (200, {"details": {"format": "safetensors", "quantization_level": "int4"}})}
        ep = _serve_routes(self, routes, model="qwen3.5:35b-a3b-coding-nvfp4")
        rep = speedtest.probe_server(ep, "qwen3.5:35b-a3b-coding-nvfp4")
        self.assertEqual((rep["runtime"], rep["engine"]), ("ollama-mlx", "mlx"))

    def test_ollama_gguf_stays_llamacpp(self):
        routes = {"GET /api/version": (200, {"version": "0.41.0"}),
                  "GET /api/ps": (200, {"models": [{"name": "qwen3:8b", "runner": "llamacpp"}]}),
                  "POST /api/show": (200, {"details": {"format": "gguf", "runner": "llamacpp",
                                                       "quantization_level": "Q4_K_M"}})}
        ep = _serve_routes(self, routes, model="qwen3:8b")
        rep = speedtest.probe_server(ep, "qwen3:8b")
        self.assertEqual((rep["runtime"], rep["engine"], rep["quant"]), ("ollama", "llamacpp", "Q4_K_M"))

    def _lmstudio(self, runtime_name, runtime_version="1.7.6", compat="mlx"):
        routes = {"GET /api/v0/models": (200, {"data": [{"id": "qwen3.8-27b", "compatibility_type": compat,
                                                          "quantization": "4bit"}]}),
                  "POST /api/v0/chat/completions": (200, {
                      "choices": [{"message": {"content": "h"}}],
                      "runtime": {"name": runtime_name, "version": runtime_version, "supported_formats": [compat]}})}
        return _serve_routes(self, routes, model="qwen3.8-27b")

    def test_lmstudio_splash_runtime(self):
        ep = self._lmstudio("splash-mac-arm64-apple-metal")
        args = self._args()
        speedtest.apply_self_report(args, ep, "qwen3.8-27b")
        self.assertEqual((args.engine, args.engine_version, args.quant), ("splash", "1.7.6", "4bit"))
        self.assertEqual(speedtest.build_detected_from(args)["engine"], "server")

    def test_lmstudio_llamacpp_runtime_keeps_no_pack_version(self):
        ep = self._lmstudio("llama.cpp-mac-arm64-apple-metal-advsimd", "2.86.0", compat="gguf")
        args = self._args()
        speedtest.apply_self_report(args, ep, "qwen3.8-27b")
        self.assertEqual(args.engine, "llamacpp")
        self.assertIsNone(args.engine_version)   # LM Studio 的运行时包版本不是 llama.cpp 的版本

    def test_lmstudio_mlx_runtime_and_user_engine_wins(self):
        ep = self._lmstudio("mlx-llm-mac-arm64-apple-metal-advsimd", "1.5.0")
        args = self._args()
        speedtest.apply_self_report(args, ep, "qwen3.8-27b")
        self.assertEqual((args.engine, args.engine_version), ("mlx", None))
        args = self._args(engine="llamacpp")
        speedtest.apply_self_report(args, ep, "qwen3.8-27b")
        self.assertEqual(args.engine, "llamacpp")

    def test_lmstudio_unknown_runtime_keeps_list_based_guess(self):
        ep = self._lmstudio("something-new-mac-arm64")
        args = self._args()
        speedtest.apply_self_report(args, ep, "qwen3.8-27b")
        self.assertEqual(args.engine, "mlx")

    def test_strata_gsq_k_quants(self):
        self.assertEqual(speedtest.infer_quant("Qwen4-35B-A3B-GSQ-RCO-Q3_K_XXS.gguf"), "GSQ-RCO Q3_K_XXS")
        self.assertEqual(speedtest.infer_quant("Qwen4-35B-A3B-GSQ-RCO-Q4_K_S-00001-of-00002.gguf"), "GSQ-RCO Q4_K_S")
        self.assertEqual(speedtest.infer_quant("Q3_K_XXS"), "Q3_K_XXS")
        self.assertEqual(speedtest.infer_quant("UD-Q3_K_XL"), "UD-Q3_K_XL")
        self.assertEqual(speedtest.strata_gsq_default("Q3_K_XXS", "strata"), "GSQ-RCO Q3_K_XXS")
        self.assertEqual(speedtest.strata_gsq_default("Q4_K_S", "strata"), "Q4_K_S")   # 普通 GGUF 也有
        self.assertIn("GSQ-RCO Q3_K_XL", speedtest.quant_choices("strata"))

    def test_engine_table_feeds_every_list(self):
        ids = [e["id"] for e in speedtest.ENGINES]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(speedtest._KNOWN_ENGINES, tuple(ids))
        self.assertEqual(set(speedtest.MTP_SENSITIVE_ENGINES),
                         {"strata", "basalt", "maya", "avalon", "ninfer", "seppia", "halocline", "xolotl", "qwen4_fast",
                          "gufo", "halogen", "loom", "crimson", "saber", "bline", "ds4", "freetoken", "colibri", "mtplx"})
        for e in speedtest.ENGINES:
            self.assertTrue(e["zh"] and e["en"], e["id"])
            self.assertFalse(self.CJK.search(e["en"]), e["id"])
        for runtime, eng in speedtest._RUNTIME_TO_ENGINE.items():
            self.assertIn(eng, speedtest._KNOWN_ENGINES, runtime)

    CJK = __import__("re").compile("[\u4e00-\u9fff]")

    def test_web_page_engine_dropdown_comes_from_table(self):
        import ui
        engines = speedtest.engine_options()
        zh = ui.render_page("tok", "https://example.invalid/submit", "zh", None, engines)
        en = ui.render_page("tok", "https://example.invalid/submit", "en", None, engines)
        for e in speedtest.ENGINES:
            self.assertIn(f'<option value="{e["id"]}">', zh)
            self.assertIn(f'<option value="{e["id"]}">', en)
        self.assertIn("Basalt（Strata 的 50 系分叉）", zh)
        self.assertIn("Basalt (Strata fork for RTX 50)", en)
        self.assertIn('const MTP_ENGINES = ["strata", "basalt"', zh)
        self.assertNotIn("__MTP_ENGINES__", zh)
        self.assertNotIn("ENGINE_OPTIONS", en)

    def test_llamacpp_mtp_hint(self):
        hint = speedtest.llamacpp_mtp_hint
        self.assertIn("--spec-type draft-mtp", hint("llamacpp", "qwen4-35b-a3b", None, None))
        self.assertIsNone(hint("llamacpp", "qwen4-35b-a3b", True, None))      # 已经有草稿统计
        self.assertIsNone(hint("llamacpp", "qwen4-35b-a3b", None, "false"))   # 用户说了没开
        self.assertIsNone(hint("ollama", "qwen4-35b-a3b", None, None))        # Ollama 没有这个开关
        self.assertIsNone(hint("llamacpp", "qwen38-27b", None, None))
        self.assertIsNone(hint(None, "qwen4-35b-a3b", None, None))

    def test_jan_and_atomic_chat_port(self):
        self.assertIn("http://127.0.0.1:1337/v1", speedtest.COMMON_ENDPOINTS)
        self.assertIn(1337, speedtest.COMMON_PORTS)
        self.assertEqual(speedtest.infer_engine_from_text("Atomic Chat"), "llamacpp")


class MeasurementQualityTests(unittest.TestCase):
    def sample(self, **override):
        return dict({"tg_tps": 100, "pp_tps": 1000, "ttft_ms": 200, "source": "timings",
                     "tokens_estimated": False, "prompt_tokens_reported": 1024, "pp_native": True,
                     "prompt_tokens": 1024, "gen_tokens": 256, "sse_tg_tps": 100,
                     "content_head": "import os\nimport sys\nimport math"}, **override)

    def test_grades_and_cv(self):
        quality = speedtest.measurement_quality
        one = quality([self.sample()])
        self.assertEqual(one["confidence"], "A")
        self.assertTrue(all(v is None for v in one["cv_pct"].values()))
        stable = quality([self.sample(tg_tps=v) for v in (95, 100, 105)])
        self.assertEqual(stable["confidence"], "S")
        self.assertEqual(stable["cv_pct"]["tg_tps"], 5)
        for grade, override in [("A", dict(ttft_ms=250)), ("B", dict(source="sse")),
                                ("B", dict(pp_native=False)), ("C", dict(tokens_estimated=True)),
                                ("C", dict(prompt_tokens_reported=None)), ("A", dict(burst=True))]:
            with self.subTest(override=override):
                self.assertEqual(quality([self.sample(), self.sample(), self.sample(**override)])["confidence"], grade)

    def test_pro_rounds_without_best_of(self):
        self.assertTrue(speedtest.parse_args(["--pro"]).pro)
        self.assertFalse(speedtest.parse_args([]).pro)
        for requested, n in [(3, 5), (7, 7), (12, 10)]:
            # 顺序：1k → 代码 → 32k → 64k；1k 比更长的档位慢也不重测
            samples = [self.sample(tg_tps=v) for v in [15]*n + [20]*n + [30]*3 + [25]]
            with mock.patch.object(speedtest, "run_single_completion", side_effect=samples) as run, \
                    mock.patch.object(speedtest, "server_busy", return_value=False), \
                    mock.patch.object(speedtest, "measure_ttft_overhead", return_value=None), \
                    mock.patch.object(speedtest, "calibrate_chars_per_token", return_value=4):
                results = speedtest.run_benchmark_tiers("local", "m", [1024, 32768, 65536], 256, requested,
                    warmup=False, pro=True, ctx_limit=65536, drafter="test", log=lambda *args: None)
            self.assertEqual(run.call_count, n*2 + 4)
            self.assertEqual([r["sample_count"] for r in results], [n, 3, 1, n])
            self.assertEqual([r["tg_tps"] for r in results], [15, 30, 25, 20])
            self.assertEqual(results[-1]["workload"], "code")
            self.assertTrue(all(r["mode"] == "pro" for r in results))

    def test_native_estimated_count_warning(self):
        samples = [self.sample(tokens_estimated=True)]
        text = "".join(speedtest.tier_quality_warnings(samples, 256))
        self.assertIn("服务端原生计时", text)
        self.assertNotIn("估算生成速度", text)
        self.assertEqual(speedtest.measurement_quality(samples)["confidence"], "C")

    def test_ttft_relative_and_absolute_limits(self):
        for center, step, expected in [(20, 10, "S"), (20, 11, "A"), (200, 20, "S"), (200, 21, "A")]:
            samples = [self.sample(ttft_ms=center + offset) for offset in (-step, 0, step)]
            self.assertEqual(speedtest.measurement_quality(samples)["confidence"], expected)

    def test_invalid_round_excluded_from_all_stats(self):
        samples = [self.sample(tg_tps=t) for t in (98, 99, 101, 102, 12000)]
        lines = []
        with mock.patch.object(speedtest, "run_single_completion", side_effect=samples):
            result, _ = speedtest.benchmark_context("local", "m", 1024, 256, 5, pro=True,
                                                    log=lambda msg, *args: lines.append(msg))
        self.assertEqual(result["tg_tps"], 100)
        self.assertEqual(result["confidence"], "A")
        self.assertEqual(result["cv_pct"]["tg_tps"], 1.83)
        self.assertEqual(result["excluded_runs"], [{"run": 5, "reason": "implausible_tg"}])
        self.assertIn("有效 4/5", speedtest.quality_text(result))
        self.assertFalse(any("预计" in line for line in lines))
        self.assertEqual(speedtest.measurement_quality(samples[-2:])["confidence"], "N/A")
        self.assertEqual(speedtest.measurement_quality(samples[-1:])["sample_count"], 0)


class InstallerVersionTests(unittest.TestCase):
    """镜像更新有先后：一键脚本只安装版本一致的 speedtest.py 和 ui.py。"""

    def test_ui_version_matches_client_version(self):
        import ui
        self.assertEqual(ui.UI_VERSION, speedtest.CLIENT_VERSION)

    def test_mismatched_ui_is_refused_with_a_message(self):
        import ui
        err = io.StringIO()
        with mock.patch.object(ui, "UI_VERSION", "0.0.1"), mock.patch("sys.stderr", err):
            self.assertIsNone(speedtest._import_ui_module())
        self.assertIn("版本不一致", err.getvalue())

    @unittest.skipIf(os.name == "nt" or not shutil.which("bash") or not shutil.which("curl"), "needs bash and curl")
    def test_run_sh_only_installs_matching_files(self):
        here = os.path.dirname(os.path.abspath(speedtest.__file__))
        with open(os.path.join(here, "run.sh"), encoding="utf-8") as f:
            script = f.read()
        st = lambda v: f'CLIENT_VERSION = "{v}"\nprint("RAN", CLIENT_VERSION)\n'
        ui_ = lambda v: f'UI_VERSION = "{v}"\n'
        html = "<html>login</html>"
        # (每个源的 speedtest.py 和 ui.py, 已安装的, 最终 speedtest.py 版本, 最终 ui.py 版本)
        for name, sources, want_st, want_ui in (
                ("第一个源就一致", [(st(3), ui_(3)), (st(2), ui_(2))], "3", "3"),
                ("第一个源混搭，换下一个", [(st(2), ui_(3)), (st(3), ui_(3))], "3", "3"),
                ("旧 ui.py 没有版本号", [(st(3), "x = 1\n"), (st(3), ui_(3))], "3", "3"),
                ("都不一致，只装终端测速", [(st(3), ui_(2)), (st(2), ui_(3))], "3", None),
                ("登录页不算脚本", [(html, html), (st(3), ui_(3))], "3", "3"),
                ("缺 ui.py", [(st(3), None)], "3", None),
                ("全部失败，保留本地", [(html, html), (None, None)], "1", "1")):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                web, inst = os.path.join(tmp, "web"), os.path.join(tmp, "inst")
                os.makedirs(inst)
                for i, files in enumerate(sources):
                    os.makedirs(os.path.join(web, str(i)))
                    for fname, text in zip(("speedtest.py", "ui.py"), files):
                        if text is not None:
                            with open(os.path.join(web, str(i), fname), "w", encoding="utf-8") as f:
                                f.write(text)
                for fname, text in (("speedtest.py", st(1)), ("ui.py", ui_(1)), ("prompt-corpus.txt", "x")):
                    with open(os.path.join(inst, fname), "w", encoding="utf-8") as f:
                        f.write(text)
                urls = "\n".join(f'    "file://{web}/{i}"' for i in range(len(sources)))
                patched, n = re.subn(r"  BASE_URLS=\(\n.*?\n  \)", lambda _: f"  BASE_URLS=(\n{urls}\n  )", script, flags=re.S)
                self.assertEqual(n, 1)
                run = os.path.join(tmp, "run.sh")
                with open(run, "w", encoding="utf-8") as f:
                    f.write(patched)
                env = {k: v for k, v in os.environ.items() if not k.startswith("LLM_SPEEDTEST_")}
                env.update(HOME=tmp, LLM_SPEEDTEST_DIR=inst, LLM_SPEEDTEST_LANG="zh")
                p = subprocess.run(["bash", run, "--lang", "zh"], env=env, stdin=subprocess.DEVNULL, capture_output=True,
                                   text=True, encoding="utf-8", timeout=60, start_new_session=True)
                self.assertEqual((p.returncode, p.stdout.split()[-2:]), (0, ["RAN", want_st]), p.stdout + p.stderr)
                left = sorted(f for f in os.listdir(inst) if f != "__pycache__")
                self.assertEqual(left, ["prompt-corpus.txt", "speedtest.py"] + (["ui.py"] if want_ui else []))
                if want_ui:
                    with open(os.path.join(inst, "ui.py"), encoding="utf-8") as f:
                        self.assertEqual(f.read(), ui_(want_ui))


class TestModeTests(unittest.TestCase):
    """Presets picked from a menu, slow-tier question, 64k fallback and keeping results on Ctrl+C."""

    def _run(self, ctxs, fail=None, pp=3000.0, slow_first=False, **kw):
        calls: List[int] = []

        def fake_bc(endpoint, model, target, gen, runs, **k):
            calls.append("code" if k.get("workload") == "code" else target)
            if fail and target in fail and k.get("workload") != "code":
                raise fail[target]
            res = {"ctx_prompt": target, "tg_tps": 30.0 if slow_first and target == 1024 else 50.0, "pp_tps": pp, "gen_tokens": gen, "runs": 1}
            return (dict(res, workload="code") if k.get("workload") == "code" else res), 4.0

        with mock.patch.object(speedtest, "benchmark_context", side_effect=fake_bc), \
                mock.patch.object(speedtest, "server_busy", return_value=False), \
                mock.patch.object(speedtest, "measure_ttft_overhead", return_value=None), \
                mock.patch.object(speedtest, "calibrate_chars_per_token", return_value=4.0):
            res = speedtest.run_benchmark_tiers("local", "m", ctxs, 256, 3, warmup=False, drafter="x",
                                                log=lambda *a: None, **kw)
        return calls, [r.get("workload") or r["ctx_prompt"] for r in res]

    STD = [1024, 32768, 131072]

    def test_menu_choices(self):
        for answer, ctx, pro in (("", "1k,32k,128k", False), ("1", "1k,32k,128k", False), ("乱输", "1k,32k,128k", False),
                                 ("2", "1k", False), ("3", "1k,32k,64k,128k,256k", False), ("4", "1k,32k,128k", True)):
            args = speedtest.parse_args([])
            with mock.patch("builtins.input", return_value=answer), mock.patch("sys.stderr", io.StringIO()):
                self.assertEqual((speedtest.choose_test_mode(args), args.pro), (ctx, pro), answer)

            self.assertEqual(args.quick, answer == "2")

    def test_quick_cli_and_web(self):
        import ui
        args = speedtest.parse_args(["--quick"])
        self.assertEqual(args.ctx, "1k")
        self.assertTrue(ui.options_from_args(speedtest, args)["quick"])
        self.assertIn('data-mode="quick"', ui.render_page("token", "local"))
        for extra in (["--pro"], ["--ctx", "32k"]):
            with mock.patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
                speedtest.parse_args(["--quick"] + extra)

    def test_quick_sample_counts(self):
        with mock.patch.object(speedtest, "run_single_completion", return_value=MeasurementQualityTests().sample()), \
                mock.patch.object(speedtest, "server_busy", return_value=False), \
                mock.patch.object(speedtest, "measure_ttft_overhead", return_value=None), \
                mock.patch.object(speedtest, "calibrate_chars_per_token", return_value=4):
            res = speedtest.run_benchmark_tiers("local", "m", [1024], 256, 3, warmup=False, quick=True,
                                                drafter="test", log=lambda *args: None)
        self.assertEqual([r["sample_count"] for r in res], [3, 1])
        self.assertEqual([r["mode"] for r in res], ["quick", "quick"])
        self.assertEqual(res[-1]["workload"], "code")

    def test_declining_long_tier_also_stops_retries(self):
        calls, results = self._run(self.STD, pp=300, adaptive=True, slow_first=True, confirm=lambda *_: False)
        self.assertEqual(calls, [1024, "code", 32768])
        self.assertEqual(results, [1024, 32768, "code"])

    def test_confirmation_thresholds_include_32k(self):
        for tiers, pro, pp, expected in [
                (self.STD, False, 200, ["32k"]), (self.STD, False, 300, ["128k"]),
                (speedtest.KNOWN_CTX_TIERS, False, 300, ["256k"]),
                (self.STD, True, 200, ["128k"]), (self.STD, True, 180, ["32k"])]:
            asked = []
            self._run(tiers, pp=pp, adaptive=True, pro=pro, confirm=lambda label, *_: asked.append(label) or False)
            self.assertEqual(asked, expected)

    def test_menu_offers_the_web_page_only_with_a_desktop(self):
        for web, want in ((True, speedtest.OPEN_WEB_UI), (False, "1k,32k,128k")):
            err = io.StringIO()
            with mock.patch.object(speedtest, "can_open_web_ui", return_value=web), \
                    mock.patch("builtins.input", return_value="5"), mock.patch("sys.stderr", err):
                self.assertEqual(speedtest.choose_test_mode(speedtest.parse_args([])), want)
            self.assertEqual("网页版" in err.getvalue(), web)
        for platform_name, env, want in (
                ("darwin", {}, True), ("win32", {}, True), ("linux", {}, False), ("linux", {"DISPLAY": ":0"}, True),
                ("linux", {"WAYLAND_DISPLAY": "wayland-0"}, True), ("linux", {"SSH_CONNECTION": "x"}, True)):
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(speedtest.sys, "platform", platform_name):
                self.assertEqual(speedtest.can_open_web_ui(), want, (platform_name, env))
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(speedtest.sys, "platform", "darwin"), \
                mock.patch.object(speedtest.importlib.util, "find_spec", return_value=None):
            self.assertFalse(speedtest.can_open_web_ui())

    def test_web_page_over_ssh_prints_the_forward_command(self):
        import ui
        for env, want in (
                ({"SSH_CONNECTION": "10.0.0.2 50000 10.0.0.9 22"}, "-L 127.0.0.1:18998:127.0.0.1:18998 bob@10.0.0.9"),
                ({"SSH_CONNECTION": "10.0.0.2 50000 10.0.0.9 2222"}, "-L 127.0.0.1:18998:127.0.0.1:18998 -p 2222 bob@10.0.0.9"),
                ({"SSH_TTY": "/dev/pts/0"}, "-L 127.0.0.1:18998:127.0.0.1:18998 bob@这台机器的地址"),
                ({}, None)):
            server = mock.Mock(server_address=("127.0.0.1", 18998))
            err = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True), mock.patch("getpass.getuser", return_value="bob"), \
                    mock.patch.object(ui, "create_ui_server", return_value=(server, "t")), \
                    mock.patch.object(ui.threading, "Timer") as timer, mock.patch("sys.stderr", err):
                ui.serve_ui(speedtest, submit_url="", stats_url="")
            self.assertEqual(timer.called, want is None, env)
            if want:
                self.assertIn("ssh -N -o ConnectTimeout=10 -o ExitOnForwardFailure=yes", err.getvalue())
                self.assertIn('-o PermitLocalCommand=yes -o "LocalCommand=echo ', err.getvalue())
                lines = speedtest.strip_ansi(err.getvalue()).splitlines()
                idx = next(
                    i for i, line in enumerate(lines) if line.startswith("ssh -N "))
                self.assertTrue(lines[idx].endswith(want))
                self.assertIn("▼", lines[idx - 1])
                self.assertIn("▲", lines[idx + 1])
                self.assertIn("http://127.0.0.1:18998", lines)
            else:
                self.assertNotIn("ssh -N", err.getvalue())

    def test_web_page_opens_with_the_connected_service_and_model(self):
        import ui
        ep = _serve_routes(self, {}, model="Qwen3.8-27B-Q4_K_M")
        with mock.patch.object(speedtest, "can_open_web_ui", return_value=True), \
                mock.patch("builtins.input", return_value="5"), mock.patch("sys.stderr", io.StringIO()), \
                mock.patch.object(speedtest, "run_benchmark_tiers") as run, \
                mock.patch.object(ui, "serve_ui", return_value=0) as serve:
            self.assertEqual(speedtest.main(["--endpoint", ep, "--interactive", "--dry-run"]), 0)
        run.assert_not_called()
        opts = serve.call_args.kwargs["options"]
        self.assertEqual((opts["endpoint"], opts["model"], opts["dry_run"]), (ep, "Qwen3.8-27B-Q4_K_M", True))
        self.assertNotIn("quant", opts)
        self.assertNotIn("ctx", opts)

    def test_code_runs_before_long_tiers_and_is_reported_last(self):
        calls, res = self._run(self.STD)
        self.assertEqual(calls, [1024, "code", 32768, 131072])
        self.assertEqual(res, self.STD + ["code"])

    def test_slow_tier_is_asked_about(self):
        asked = []
        for go in (False, True):
            calls, res = self._run(self.STD, pp=300.0, adaptive=True,
                                   confirm=lambda lbl, r: asked.append(lbl) or go)
            self.assertEqual(131072 in res, go)
            self.assertIn("code", res)
        self.assertEqual(asked, ["128k", "128k"])

    def test_slow_tier_question_shows_no_time_estimate(self):
        asked, err = [], io.StringIO()
        with mock.patch("builtins.input", lambda p="": asked.append(p) or "y"), mock.patch("sys.stderr", err):
            self.assertTrue(speedtest.confirm_slow_tier("128k", [{"ctx_prompt": 1024, "tg_tps": 50.0}]))
        self.assertIn("128k", asked[0])
        self.assertNotRegex(asked[0] + err.getvalue(), "预计|分钟")

    def test_fast_machine_or_typed_tiers_are_not_asked(self):
        def never(*_a):
            raise AssertionError("should not ask")
        self.assertIn(131072, self._run(self.STD, adaptive=True, confirm=never)[1])
        self.assertIn(131072, self._run(self.STD, pp=200.0, adaptive=False, confirm=never)[1])

    def test_falls_back_to_64k(self):
        self.assertEqual(self._run(self.STD, adaptive=True, ctx_limit=100000)[1], [1024, 32768, 65536, "code"])
        self.assertEqual(self._run(self.STD, adaptive=True, ctx_limit=40000)[1], [1024, 32768, "code"])
        self.assertEqual(self._run(self.STD, adaptive=True, fail={131072: RuntimeError("oom")})[1],
                         [1024, 32768, 65536, "code"])
        calls, _ = self._run(self.STD, adaptive=True, fail={131072: TimeoutError("slow")})
        self.assertNotIn(65536, calls)
        self.assertEqual(self._run(self.STD, ctx_limit=100000)[1], [1024, 32768, "code"])

    def test_interrupt_keeps_finished_tiers(self):
        stop = {131072: KeyboardInterrupt()}
        self.assertEqual(self._run(self.STD, fail=stop, keep_partial=True)[1], [1024, 32768, "code"])
        with self.assertRaises(KeyboardInterrupt):
            self._run(self.STD, fail=stop)
        with self.assertRaises(KeyboardInterrupt):
            self._run(self.STD, fail={1024: KeyboardInterrupt()}, keep_partial=True)

    def test_webui_asks_the_page(self):
        import ui
        import urllib.request
        srv, tok = ui.create_ui_server(speedtest, "http://127.0.0.1:9/x", "", options={})
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def call(path, body=None):
            req = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}{path}",
                                         data=None if body is None else json.dumps(body).encode(),
                                         headers={"X-Speedtest-Token": tok})
            with opener.open(req, timeout=10) as resp:
                return json.loads(resp.read())

        for go in (True, False):
            got = []

            def fake(*_a, **kw):
                got.append((kw["adaptive"], kw["confirm"]("128k", [])))
                return [{"ctx_prompt": 1024, "tg_tps": 50}]

            with mock.patch.object(speedtest, "run_benchmark_tiers", side_effect=fake), \
                    mock.patch.object(speedtest, "detect_hardware", return_value={"kind": "gpu"}), \
                    mock.patch.object(speedtest, "detect_server_ctx_limit", return_value=None), \
                    mock.patch.object(speedtest, "probe_server", return_value={}):
                call("/api/start", {"endpoint": "http://127.0.0.1:9/v1", "model": "m", "adaptive": True})
                deadline, status = time.time() + 20, {}
                while time.time() < deadline and status.get("state") not in ("done", "error"):
                    status = call("/api/status")
                    if status["ask"]:
                        self.assertEqual(status["ask"], {"label": "128k"})
                        call("/api/answer", {"go": go})
                    time.sleep(0.02)
            self.assertEqual(status["state"], "done", status)
            self.assertEqual(got, [(True, go)])


class ResultPageTests(unittest.TestCase):
    def test_auto_upload_requires_successful_opt_in_and_can_be_revoked(self):
        import ui
        import http.client
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(speedtest, "get_client_id_path", return_value=os.path.join(tmp, "client_id")), \
                mock.patch.object(speedtest, "http_json", return_value={"record_id": 1}) as send:
            def session(url="https://example.invalid/submit", dry=False):
                server, token = ui.create_ui_server(speedtest, url, "", options={"dry_run": dry})
                threading.Thread(target=server.serve_forever, daemon=True).start()
                self.addCleanup(server.server_close)
                self.addCleanup(server.shutdown)

                def post(path="/api/upload", **flags):
                    conn = http.client.HTTPConnection(*server.server_address, timeout=5)
                    try:
                        conn.request("POST", path, json.dumps({"payload": {"results": []}, **flags}),
                                     {"X-Speedtest-Token": token})
                        response = conn.getresponse()
                        response.read()
                        return response.status
                    finally:
                        conn.close()
                return post

            post = session()
            self.assertEqual(post(automatic=True), 409)
            send.assert_not_called()
            self.assertEqual(post(remember=False), 200)
            self.assertEqual(post(automatic=True), 409)
            send.side_effect = OSError("offline")
            self.assertEqual(post(remember=True), 502)
            send.side_effect = None
            self.assertEqual(post(automatic=True), 409)
            self.assertEqual(post(remember=True), 200)
            self.assertEqual(session()(automatic=True), 200)
            self.assertEqual(session(dry=True)(automatic=True), 403)
            self.assertEqual(session("https://other.invalid")(automatic=True), 409)
            self.assertEqual(post("/api/auto-upload/off"), 200)
            self.assertEqual(post(automatic=True), 409)
            self.assertEqual(send.call_count, 4)

    def test_automatic_upload_never_carries_the_note(self):
        import ui
        import http.client
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(speedtest, "get_client_id_path", return_value=os.path.join(tmp, "client_id")), \
                mock.patch.object(speedtest, "http_json", return_value={"record_id": 1}) as send:
            server, token = ui.create_ui_server(speedtest, "https://example.invalid/submit", "")
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)

            def call(method, path, body=None):
                conn = http.client.HTTPConnection(*server.server_address, timeout=5)
                try:
                    conn.request(method, path, json.dumps(body) if body is not None else None, {"X-Speedtest-Token": token})
                    return json.loads(conn.getresponse().read())
                finally:
                    conn.close()

            payload = {"results": [], "nickname": "bob", "note": "old flags"}
            self.assertIs(call("GET", "/api/status")["auto_upload"], False)
            call("POST", "/api/upload", {"payload": payload, "remember": True})
            self.assertIn("old flags", str(send.call_args))
            self.assertIs(call("GET", "/api/status")["auto_upload"], True)
            call("POST", "/api/upload", {"payload": payload, "automatic": True})
            self.assertEqual(send.call_count, 2)
            self.assertIn("bob", str(send.call_args))
            self.assertNotIn("old flags", str(send.call_args))
            call("POST", "/api/auto-upload/off", {})
            self.assertIs(call("GET", "/api/status")["auto_upload"], False)

    def test_rank_text_is_plain_and_tier_names_match_the_plan(self):
        import ui
        html = ui._render_html("tok", "https://example.com/submit")
        self.assertIn(".textContent = extraLine", html)
        self.assertNotRegex(html, r"esc(Txt)?\((n|res\.\w+)\)")  # 用 textContent 显示，再转义会露出 &amp;
        self.assertNotIn("+ 'K'", html)

    def test_failed_tiers_and_upload_json_stay_visible(self):
        import ui
        html = ui._render_html("tok", "https://example.com/submit")
        self.assertIn('<details id="review" open>', html)
        self.assertNotIn("$('review').open = false", html)
        self.assertIn("$('review').open = true", html)
        self.assertIn('id="failed-note"', html)
        self.assertIn("renderFailed(st.progress)", html)
        self.assertIn(" 未通过，没有计入成绩", html)

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_model_path_is_reduced_to_the_file_name(self):
        import ui
        html = ui._render_html("tok", "https://example.com/submit")
        func = re.search(r"function fileName\(name\) \{.*?\n\}", html, re.S).group(0)
        names = ["/Users/bob/m/Qwen.gguf", "C:\\Users\\bob\\Qwen.gguf", "/Users/bob/mlx/Qwen/", "org/Qwen", "Qwen", "/"]
        out = subprocess.run(["node", "-e", f"{func}\nconsole.log(JSON.stringify({json.dumps(names)}.map(fileName)))"],
                             capture_output=True, text=True, check=True).stdout
        self.assertEqual(json.loads(out), ["Qwen.gguf", "Qwen.gguf", "Qwen", "Qwen", "Qwen", "/"])
        self.assertIn("$('tested-model').textContent = fileName(model)", html)


class ProgressTests(unittest.TestCase):
    def test_bar(self):
        with mock.patch.dict(os.environ, {"WT_SESSION": "1"}):
            self.assertEqual(speedtest.progress_bar(0.5, 10), "█" * 5 + "░" * 5)
            self.assertEqual(speedtest.progress_bar(2, 4), "████")
            for tick in range(12):
                bar = speedtest.progress_bar(0.5, 10, tick)
                self.assertEqual((len(bar), bar[:5], bar.count("▒")), (10, "█████", 3))

    def test_live_rate_excludes_first_batch_and_resets_each_round(self):
        state = speedtest.new_progress(["1k"])
        rates = []
        # 服务端数出 28 个 token、流式估算 35 个：下一轮按 0.8 校准；token 数本身是估算的那一轮不参与校准
        replies = iter([{"gen_tokens": 28}, {"gen_tokens": 99, "tokens_estimated": True}, {"gen_tokens": 28}, {"gen_tokens": 35}])

        def stream(*args, on_tokens, **kwargs):
            with mock.patch.object(speedtest.time, "monotonic", side_effect=[10, 10.05, 10.5]):
                on_tokens(5)
                on_tokens(7)
                self.assertIsNone(state["live_tps"])
                on_tokens(35)
                rates.append(state["live_tps"])
            return MeasurementQualityTests().sample(**next(replies))

        with mock.patch.object(speedtest, "run_single_completion", side_effect=stream):
            speedtest.benchmark_context("local", "m", 1024, 256, 3, log=lambda *a: None, progress=state)
            speedtest.benchmark_context("local", "m", 1024, 256, 1, log=lambda *a: None, progress=state, workload="code")
        self.assertEqual(rates, [60, 48, 48, 60])  # 代码题不沿用文字题的比例

    def test_state_follows_runs_and_generated_text(self):
        seen = []
        state = speedtest.new_progress(["1k", "32k"])

        def fake(*_a, on_tokens=None, **_k):
            seen.append((state["run"], state["phase"], state["frac"]))
            on_tokens(128)
            seen.append((state["run"], state["phase"], state["frac"]))
            on_tokens(9999)
            self.assertLess(state["frac"], state["run"] / state["runs"])
            return MeasurementQualityTests().sample()

        with mock.patch.object(speedtest, "run_single_completion", side_effect=fake):
            speedtest.benchmark_context("local", "m", 1024, 256, 2, log=lambda *a: None, progress=state)
        self.assertEqual(seen, [(1, "read", 0.0), (1, "generate", 0.25), (2, "read", 0.5), (2, "generate", 0.75)])
        self.assertEqual((state["frac"], state["label"]), (1.0, "1k"))
        self.assertIn("1/2", speedtest.progress_item(state))
        line = speedtest._TierBar(state, enabled=False)._line("x", 0, "3s")
        self.assertIn("[1k]", line)
        self.assertNotRegex(line, "预计|分钟")

    def test_plan_lists_every_test_in_order(self):
        std = [1024, 32768, 131072]
        for kw, plan, done in (
                ({}, ["1k", "代码", "32k", "128k"], ["1k", "代码", "32k", "128k"]),
                ({"code": False}, ["1k", "32k", "128k"], ["1k", "32k", "128k"]),
                ({"adaptive": True, "ctx_limit": 100000}, ["1k", "代码", "32k", "64k"], ["1k", "代码", "32k", "64k"]),
                ({"adaptive": True, "fail": {131072: RuntimeError("oom")}}, ["1k", "代码", "32k", "64k"],
                 ["1k", "代码", "32k", "64k"]),
                ({"adaptive": True, "pp": 300, "confirm": lambda *_: False}, ["1k", "代码", "32k", "128k"],
                 ["1k", "代码", "32k"])):
            state = speedtest.new_progress()
            TestModeTests()._run(std, progress=state, **kw)
            self.assertEqual((state["plan"], [state["plan"][i] for i in state["done"]]), (plan, done), kw)
            self.assertEqual(state["result_targets"], [int(t[:-1]) * 1024 for t in done if t.endswith("k")])

    def test_crashed_tier_is_marked_failed(self):
        oom = RuntimeError("oom")
        for kw, plan, failed in (
                ({"fail": {131072: oom}}, ["1k", "代码", "32k", "128k"], [3]),
                ({"adaptive": True, "fail": {131072: oom, 65536: oom}}, ["1k", "代码", "32k", "64k"], [3]),
                # 32k 失败后不再测 128k：128k 是「未测」，不是「未通过」
                ({"fail": {32768: oom}}, ["1k", "代码", "32k", "128k"], [2])):
            state = speedtest.new_progress()
            TestModeTests()._run([1024, 32768, 131072], progress=state, **kw)
            self.assertEqual((state["plan"], state["failed"]), (plan, failed), kw)
            self.assertEqual(state["done"], list(range(failed[0])))
        state = speedtest.new_progress()
        with self.assertRaises(RuntimeError):
            TestModeTests()._run([1024, 32768], progress=state, fail={1024: oom})
        self.assertEqual((state["done"], state["failed"]), ([], [0]))

    def test_similar_contexts_have_independent_rows(self):
        state = speedtest.new_progress()
        TestModeTests()._run(speedtest.parse_ctx_list("1k,1100"), progress=state)
        self.assertEqual(state["plan"], ["1024", "代码", "1100"])
        self.assertEqual(state["result_targets"], [1024, 1100])
        self.assertEqual(state["done"], [0, 1, 2])
        self.assertIn("3/3", speedtest.progress_item(state))

    def test_retry_has_own_live_row_and_preserves_original(self):
        for invalid in (False, True):
            state = speedtest.new_progress()
            speeds = iter([30, 50, 12000 if invalid else 40])

            def sample(*args, on_tokens, **kw):
                on_tokens(128)
                if state["current"] == 2:
                    self.assertEqual(state["done"], [0, 1])
                    self.assertEqual(state["phase"], "generate")
                    self.assertEqual(state["frac"], 0.5)
                    self.assertIn("3/3", speedtest.progress_item(state))
                return MeasurementQualityTests().sample(tg_tps=next(speeds))

            with mock.patch.object(speedtest, "run_single_completion", side_effect=sample), \
                    mock.patch.object(speedtest, "server_busy", return_value=False), \
                    mock.patch.object(speedtest, "measure_ttft_overhead", return_value=None), \
                    mock.patch.object(speedtest, "calibrate_chars_per_token", return_value=4):
                results = speedtest.run_benchmark_tiers("local", "m", [1024, 32768], 256, 1,
                    code=False, warmup=False, drafter="test", log=lambda *args: None, progress=state)
            self.assertEqual(state["plan"], ["1k", "32k", "复测 1k"])
            self.assertEqual(state["done"], [0, 1] if invalid else [0, 1, 2])
            self.assertEqual(state["failed"], [2] if invalid else [])
            self.assertEqual(results[0]["tg_tps"], 30 if invalid else 40)
