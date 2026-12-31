#!/usr/bin/env python3
"""
Zero-dependency local web UI for llm-speedtest (Python 3.9+ stdlib only).
Binds strictly to 127.0.0.1 with a per-session token on all POST endpoints.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
import http.server
import json
import secrets
import sys
import threading
import urllib.error
import urllib.parse
import webbrowser
from html import escape as html_escape
from typing import Any, Dict, List, Optional, Tuple

UI_VERSION = "0.4.10"  # 必须与 speedtest.py 的 CLIENT_VERSION 相同；一键脚本靠它发现镜像上新旧混搭的文件

PRIVACY_BANNER_CLI = (
    "🔒 隐私承诺：本工具 100% 开源、零第三方依赖，仅采集本机硬件规格、推理速度与本地随机匿名 client_id，\n"
    "   绝不收集用户名、主机名、硬件序列号、文件路径、原始 IP、API Key 或任何个人数据。\n"
    "   默认手动确认，开启自动发布后网页测速完成即提交。可在网页查看完整 JSON。"
)
PRIVACY_BANNER_CLI_EN = (
    "🔒 Privacy: this tool is 100% open source with zero third-party dependencies. It only collects hardware specs,\n"
    "   inference speed and a random anonymous client_id, never user/host names, serial numbers, paths, IPs,\n"
    "   API keys or any personal data. Manual by default. Opt-in automatic submissions run on completion. Full JSON is available in the web UI."
)


def _lang(st_module: Any) -> str:
    return "en" if getattr(st_module, "LANG", "zh") == "en" else "zh"


def _t(st_module: Any, zh: str, en: str) -> str:
    return en if _lang(st_module) == "en" else zh


# 网页英文版：把中文页面里的文案片段逐个替换成英文（按顺序替换，长片段在前）。
# 页面只维护一份中文模板，新增中文文案时在这里补上对应英文；测试会检查英文页面里没有漏掉的中文。
_EN_PAIRS: List[Tuple[str, str]] = [
    ("failed.join('、') + ' 未通过，没有计入成绩。原因见上方「运行日志」。'",
     "failed.join(', ') + ' failed and is not in the results. See the run log above for the reason.'"),
    ("数据与隐私 · 默认手动发布", "Privacy · Manual submission by default"),
    ("本地模型测速", "Local LLM benchmark"),
    ("服务与模型", "Server and model"),
    (">硬件与推理<", ">Hardware and inference<"),
    ("本机接口地址或端口", "Local endpoint or port"),
    ("填写量化格式，别人才知道测的是哪种", "Fill in the quantization so others know what was tested"),
    ("量化格式", "Quantization"),
    ("天梯对应模型", "Leaderboard model"),
    ("KV Cache 精度", "KV cache precision"),
    ("本机设备", "Local device"),
    ("<b>标准测速</b>推荐 · 四档测试", "<b>Standard</b>Recommended · 4 workloads"),
    ("<b>快速测速</b>1k 和一轮代码题", "<b>Quick</b>1k and one code run"),
    ("<b>完整测速</b>加测 64k、256k · 约 3 倍耗时", "<b>Full</b>Adds 64k and 256k · ~3× time"),
    ("<b>专业测速</b>多轮采样 · 显示波动率", "<b>Pro</b>Multiple runs with variability"),
    ("'生成中' : '读题中'", "'Generating' : 'Reading'"),
    ("return '代码';", "return 'Code';"),
    ("' · 生成速度'", "' · Generation'"),
    (">读题速度<", ">Prompt processing<"),
    ('<div class="k">首字延迟</div>', '<div class="k">Time to first token</div>'),
    ("'读题速度'+'  /  tok/s'", "'Prompt processing'+'  /  tok/s'"),
    ("'首字延迟'+'  /  ms'", "'First token'+'  /  ms'"),
    ("横版", "Landscape"),
    ("竖版", "Portrait"),
    ("海报比例", "Aspect ratio"),
    ("无法复制，请右键复制图片或下载。", "Right-click the image to copy it, or download it."),
    ("复制图片", "Copy image"),
    ("图片已复制，可直接粘贴到聊天窗口。", "Image copied. Paste it into a chat."),
    ("下一步可预览数据、选填署名，确认后才会公开成绩。", "Review the data and optional nickname before publishing."),
    ("你的电脑跑大模型有多快？测一次，和同款硬件比一比",
     "How fast does your machine run LLMs? Test it and see how you stack up"),
    ("和同款硬件比一比", "Compare with the same hardware"),
    ("发布前核对成绩", "Review submission"),
    ("暂不发布", "Cancel"),
    ("'输入 '", "'Input: '"),
    ("以后测速完成后自动发布成绩", "Automatically publish future web results"),
    ("本次发布成功后生效，仅适用于测速机当前系统账号和此发布地址。", "Starts after successful submission for this OS account and destination."),
    ("自动发布只带署名，不带备注。", " The nickname is included, notes are not."),
    ("自动发布已关闭，成绩需要手动发布。", "Automatic publishing is off. Publish this result manually."),
    ("已开启自动发布，测速完成后立即提交。", "Automatic publishing is on. Results will be submitted when each test finishes."),
    ("关闭自动发布", "Turn off automatic publishing"),
    ("成绩已提交，但未能保存自动发布设置。", "Submitted, but automatic publishing could not be saved."),
    ("同配置同模型排名", "Same hardware and model"),
    ("同模型排名", "Same model"),
    ("同配置中位速度", "Hardware median"),
    ("同配置最高速度", "Hardware best"),
    ("本次生成速度", "This run"),
    ("个人最佳速度", "Personal best"),
    ("'距同配置第一'", "'Gap to first'"),
    ("排名按个人最佳计算", "Rank based on personal best"),
    ("暂无同配置对比数据", "No matching hardware data yet"),
    ("同配置暂无其他用户", "No other contributors yet"),
    ("分区名次", "Category rank"),
    ("自动提交失败，请手动重试。", "Automatic submission failed. Retry manually."),
    ("暂无排名数据", "Rank not available yet"),
    ("本次速度相对中位数", "This run vs. median"),
    ("本次距最快成绩", "Gap to fastest"),
    ("成绩已提交，暂时无法展示排名。", "Submitted. Rankings are temporarily unavailable."),
    ("分享成绩", "Share results"),
    ("成绩海报", "Result poster"),
    ("海报档位", "Poster workload"),
    ("分享失败，请保存图片后分享。", "Sharing failed. Save the PNG to share it."),
    ("保存图片", "Save PNG"),
    ("系统分享", "Share"),
    ("关闭预览", "Close preview"),
    ("仅在浏览器生成，请检查图片后再分享。", "Created locally. Review the image before sharing."),
    ("生成图片失败，请重试。", "Image generation failed. Try again."),
    ("本地实测", "LOCAL TEST"),
    ("正在预热模型", "Warming up"),
    ("已停止测速，只保留测完的档位，没有自动发布。", "Stopped. Only finished tiers are kept, and nothing was published."),
    ("已停止测速，只保留测完的档位。", "Stopped. Only finished tiers are kept."),
    ("停止测速", "Stop"),
    ("正在停止…", "Stopping…"),
    ("'已停止'", "'Stopped'"),
    ("p.counts[i] + ' 轮'", "'×' + p.counts[i]"),
    ("实时速度", "Live speed"),
    ("'正在测速'", "'Benchmarking'"),
    ("本档成绩", "Result"),
    ("测速中断", "Test interrupted"),
    ("运行日志", "Run log"),
    ("查看发布数据", "Review data"),
    ("署名与调优备注（选填）", "Nickname and tuning notes (optional)"),
    ("测速成绩", "Test results"),
    ("const SITE = 'https://itbanana.com/';", "const SITE = 'https://itbanana.com/en/';"),
    ('<html lang="zh-CN">', '<html lang="en">'),
    ("llm-speedtest · 本地大模型速度天梯图实测", "llm-speedtest · Local LLM Speed Leaderboard Benchmark"),
    ("🔒 仅限本机实测认证", "🔒 Verified local runs only"),
    ("🔒 零个人数据承诺（欢迎交给你的 AI 检查源码）：", "🔒 Zero personal data (feel free to have your AI check the source):"),
    ("本工具 100% 开源、纯 Python 标准库零第三方依赖，仅采集本机硬件型号、测速数值与本地随机匿名 <code>client_id</code>（可在高级设置关闭），<strong>绝不收集</strong>用户名、主机名、硬件序列号、本地路径、原始 IP 或 API Key。测速完成后可先完整审查明文 JSON，默认手动确认。开启自动发布后，后续网页测速完成即提交，可随时关闭。",
     "This tool is 100% open source, pure Python standard library with zero third-party dependencies. It only collects the hardware model, benchmark numbers and a random anonymous <code>client_id</code> (can be turned off in Advanced settings), and <strong>never collects</strong> user names, host names, serial numbers, local paths, IPs or API keys. After the benchmark you can review the full plain JSON; submissions require confirmation unless you opt in to automatic submission."),
    ("1. 本机推理服务与模型", "1. Local inference server and model"),
    (">检测中...<", ">Detecting...<"),
    ("本机接口地址（已自动扫描，如有自定义端口可直接填端口号如 8080 或完整地址后点重新检测）",
     "Local endpoint (auto-scanned; for a custom port, enter the port like 8080 or a full address and click Re-detect)"),
    ("http://127.0.0.1:8080/v1 或端口号 8080", "http://127.0.0.1:8080/v1 or port 8080"),
    (">重新检测<", ">Re-detect<"),
    ("已加载模型", "Loaded model"),
    ("量化版本（自动识别，可按需修改）", "Quantization (auto-detected, editable)"),
    ("点击选择或直接输入，例如 Q4_K_M", "Click to pick or type, e.g. Q4_K_M"),
    ("天梯模型（自动识别，可按需修改）", "Leaderboard model (auto-detected, editable)"),
    ("2. 本机硬件与推理配置", "2. Local hardware and inference settings"),
    ("本机硬件已锁定", "Local hardware locked"),
    ("🔒 本机自动采集并锁定（不可篡改）", "🔒 Auto-detected and locked (cannot be edited)"),
    ("正在识别本机硬件...", "Detecting local hardware..."),
    ("推理引擎（选填）", "Inference engine (optional)"),
    ("（服务自报的名字，请核对）", " (name reported by the server, please check)"),
    ("不确定 / 跳过", "Not sure / skip"),
    ("KV Cache 精度（选填，长上下文关键参数）", "KV cache precision (optional, key for long contexts)"),
    ("F16 / FP16（默认不量化）", "F16 / FP16 (default, not quantized)"),
    ("内存规格（系统无法自动读取，选填）", "Memory (cannot be auto-detected, optional)"),
    ("DDR4 双通道", "DDR4 dual channel"),
    ("DDR5 双通道", "DDR5 dual channel"),
    ("X99/X299 四通道 DDR4", "X99/X299 quad channel DDR4"),
    ("X99 四通道 DDR3", "X99 quad channel DDR3"),
    ("八通道 DDR4 工作站", "8-channel DDR4 workstation"),
    ("八通道 DDR5 工作站", "8-channel DDR5 workstation"),
    ("十二通道 DDR5 服务器", "12-channel DDR5 server"),
    ("统一内存 (Mac / AI Max)", "Unified memory (Mac / AI Max)"),
    ("<label>投机解码（MTP / DFlash2 等）", "<label>Speculative decoding (MTP, DFlash2, etc.)"),
    ('data-val="">不确定</button>', 'data-val="">Not sure</button>'),
    ('data-val="true">开启</button>', 'data-val="true">On</button>'),
    ('data-val="false">关闭</button>', 'data-val="false">Off</button>'),
    (">测试方式<", ">Test type<"),
    ("超出服务端上限的档位会自动跳过", "Tiers above the server limit are skipped"),
    ("快速测速（仅 1k 和 1 轮代码题）", "Quick (1k and one code run only)"),
    ("标准测速（推荐）", "Standard (recommended)"),
    ("完整测速（加测 64k 和 256k，时间约 3 倍）", "Full (adds 64k and 256k, about 3x the time)"),
    ("专业测速（多测几轮，显示波动率）", "Pro (more runs, shows variation)"),
    ("标准和专业测 1k、代码、32k、128k。耗时较长的档位会先问你要不要继续。",
     "Standard and Pro test 1k, code, 32k and 128k. You are asked before a tier that takes a while."),
    ("自选档位", "Pick tiers"),
    ("'✓ 完成'", "'✓ Done'"),
    ("'读题中' : '生成中'", "'Reading' : 'Generating'"),
    ("'未通过'", "'Failed'"),
    ("'等待中' : '未测'", "'Waiting' : 'Not tested'"),
    ("' 这一档读题比较久，继续测吗？\\n\\n点「确定」继续测，点「取消」不测了，直接看成绩。'",
     "' takes a while. Continue?\\n\\nOK to continue, Cancel to stop and see the results.'"),
    ("高级设置（自定义上下文、轮数、本地 API Key、匿名选项）", "Advanced settings (custom contexts, runs, local API key, anonymity)"),
    ("测试上下文（支持 k 缩写）", "Contexts to test (k suffix allowed)"),
    ("专业模式（32k 测 3 轮，更长档位 1 轮）", "Pro mode (3 runs at 32k, 1 for longer tiers)"),
    ("1k 和代码档轮数（5–10）", "Runs for 1k and code (5–10)"),
    ("可信度 / 波动率", "Confidence / CV"),
    ("短上下文轮数（32k 及以上 1 轮）", "Runs per short context (1 run at 32k and above)"),
    ("本地服务 API Key（仅用于本地连接）", "Local server API key (local use only)"),
    ('placeholder="选填"', 'placeholder="optional"'),
    ("完全匿名（不附带本地随机匿名 client_id，不关联后续硬件升级记录）",
     "Fully anonymous (no random anonymous client_id, not linked to later hardware upgrades)"),
    ("正在识别本机硬件与推理服务...", "Detecting local hardware and inference server..."),
    ("天梯署名（选填，≤20字，留空匿名，不可含网址）", "Leaderboard name (optional, ≤20 chars, empty = anonymous, no URLs)"),
    ("如：老曹 / 你的网名（留空即匿名）", "e.g. your nickname (empty = anonymous)"),
    ("一句话调优备注（选填，≤120字，方便同卡抄作业）", "One-line tuning note (optional, ≤120 chars, helps others with the same card)"),
    ("如：Strata 0.2.15 + fa=on + DDR5-6400", "e.g. Strata 0.2.15 + fa=on + DDR5-6400"),
    ("完整明文 JSON（含上方自愿填写的署名/备注，无任何隐私采集）",
     "Full plain JSON (includes the optional name / note above; no private data)"),
    ("复制 JSON", "Copy JSON"),
    ("确认发布至 itbanana.com", "Publish to itbanana.com"),
    ("硬件、模型、成绩及选填的署名和备注会公开展示。确认后将发送下方 JSON 至 ",
     "Hardware, model, scores and any display name and notes will be public. Confirmation sends the JSON below to "),
    ("测速中 · 已用 ", "Benchmarking · elapsed "),
    ("正在检测...", "Detecting..."),
    ("'重新测速' : '开始测速'", "'Run again' : 'Start benchmark'"),
    ("未知硬件", "Unknown hardware"),
    ("GB 显存)", "GB VRAM)"),
    ("'统一内存 ' : '系统内存 '", "'Unified memory ' : 'System RAM '"),
    ("'系统: '", "'OS: '"),
    ("'统一内存设备' : '独立显卡设备'", "'Unified memory device' : 'Discrete GPU device'"),
    ("`已自动识别：${localHw.ram_type}（可改选通道数）`", "`Auto-detected: ${localHw.ram_type} (you can change the channels)`"),
    ("不在列表中（不归入榜单）", "Not in the list (no leaderboard model)"),
    ("'没认出「' + fileName(rawName || '?') + '」是哪个模型，选一下成绩就能进天梯图。'",
     "'Could not recognize \"' + fileName(rawName || '?') + '\". Pick the model above to get on the leaderboard.'"),
    ("'连接中...'", "'Connecting...'"),
    ("正在连接推理服务并识别模型...", "Connecting to the server and detecting the model..."),
    ("'已连接 · ' + res.models.length + ' 个模型'", "'Connected · ' + res.models.length + ' model(s)'"),
    ("'未连接'", "'Not connected'"),
    ("'已自动连上本机服务'", "'Connected to the local server automatically'"),
    ("正在等待模型启动，检测到后会自动连接（也可以填端口后点重新检测）",
     "Waiting for a model to start; it connects automatically (or enter a port and click Re-detect)"),
    ("'初始化失败：'", "'Initialization failed: '"),
    ("硬件识别失败，请刷新页面重试", "Hardware detection failed, please reload the page"),
    ("先启动模型，启动后会自动连接", "Start your model; it will connect automatically"),
    ("选择投机解码是否开启（对速度影响很大）", "Choose whether speculative decoding is on (big effect on speed)"),
    ("选择天梯模型，成绩才能进榜", "Pick the leaderboard model to get ranked"),
    ("先不填，直接开始", "Start without it"),
    ("'开始前需要：' : '建议补充：'", "'Needed before starting:' : 'Worth adding:'"),
    ("'正在检测' : model ? '准备就绪' : '等待连接推理服务'", "'Detecting' : model ? 'Ready' : 'Waiting for a server'"),
    ("'当前模型'", "'Current model'"),
    ("'启动失败'", "'Failed to start'"),
    (" · 必选</span>", " · required</span>"),
    ("正在预热并执行测速，请稍候，进度会实时显示在这里...", "Warming up and benchmarking, please wait. Progress shows up here live..."),
    ("'启动失败：'", "'Failed to start: '"),
    ("stopRunTicker('开始测速')", "stopRunTicker('Start benchmark')"),
    ("stopRunTicker('重新测速')", "stopRunTicker('Run again')"),
    ("'\\n错误：'", "'\\nError: '"),
    ("'服务端精确计时' : '客户端流式计时'", "'server timings' : 'client stream timing'"),
    (">生成速度 (${fmtCtx(r.ctx_prompt)} · tok/s)<", ">Generation (${fmtCtx(r.ctx_prompt)} · tok/s)<"),
    (">读题速度 (${fmtCtx(r.ctx_prompt)} · tok/s)<", ">Prompt processing (${fmtCtx(r.ctx_prompt)} · tok/s)<"),
    (">首字延迟 (${fmtSrc(r.source)})<", ">Time to first token (${fmtSrc(r.source)})<"),
    ("${x.runs} 轮（${fmtSrc(x.source)}）", "${x.runs} ${x.runs == 1 ? 'run' : 'runs'} (${fmtSrc(x.source)})"),
    ("x.workload === 'code' ? '代码' :", "x.workload === 'code' ? 'Code' :"),
    ("' · 已关思考'", "' · thinking off'"),
    ("' · 已跳过抄题'", "' · copied part skipped'"),
    ("'这个速度可以放心参考。测速时模型开着思考，它先把题目原样抄了一遍。照抄特别快，算进去成绩会虚高，所以抄的那段不计，只算它自己写内容的速度。'",
     "'You can rely on this speed. Thinking was on, and the model first copied the question word for word. Copying is unusually fast and would inflate the result, so that part is left out: this is only the speed of its own writing.'"),
    ("'这条成绩是关掉模型的“思考”后测的。很多模型回答前会先思考一段。这次开着思考测时，模型一直在照抄题目，速度虚高、不能用，测速工具就自动关掉思考重测了一次。你平时开着思考用，速度可能和这里略有不同。'",
     "'This result was measured with the model’s “thinking” turned off. Many models think before they answer. With thinking on, this one kept copying the question, which made the speed look too high to use, so the tool turned thinking off and tested again. If you normally use it with thinking on, your speed may differ slightly.'"),
    ("<th>上下文档位</th><th>生成速度 (TG)</th><th>读题速度 (PP)</th><th>首字延迟</th><th>采样</th>",
     "<th>Context</th><th>Generation (TG)</th><th>Prompt (PP)</th><th>TTFT</th><th>Samples</th>"),
    ("'已复制'", "'Copied'"),
    ("'正在发布…'", "'Publishing...'"),
    ("'🔒 本机实采'", "'🔒 Verified local run'"),
    ("'🏆 恭喜！你已登上速度天梯图' : '📮 实测已提交，成绩收到啦！'",
     "'🏆 Congrats! You are on the speed leaderboard' : '📮 Submitted, result received!'"),
    ("'🧪 已收录！1-bit 极限量化成绩单独排名，不计入主榜'", "'🧪 Recorded! 1-bit quants are ranked separately, not on the main board'"),
    ("`1-bit 极限量化分区排名第 ${ranking.low_rank}${ofTotal(ranking.low_total)} 名（2-bit 及以上才计入主榜和同配置排名）`",
     "`#${ranking.low_rank}${ofTotal(ranking.low_total)} in the 1-bit extreme quant section (only 2-bit and above count for the main board and same-setup ranking)`"),
    ("'已收录到「1-bit 极限量化」分区（2-bit 及以上才计入主榜和同配置排名）'",
     "'Recorded in the \"1-bit extreme quant\" section (only 2-bit and above count for the main board and same-setup ranking)'"),
    ("'👑 新王登基！你的实测已登顶同配置同模型榜首'", "'👑 New champion! You are now #1 for this setup and model'"),
    ("'🚩 首位开荒！你为该配置+模型立下了首条实测基准'", "'🚩 Pioneer! You set the first benchmark for this setup + model'"),
    ("`🛡️ 卫冕榜首！你再次刷新了同配置最高纪录（${gainTxt}）` : '🛡️ 卫冕榜首！你仍是同配置第一'",
     "`🛡️ Title defended! You beat the record for this setup again (${gainTxt})` : '🛡️ Title defended! You are still #1 for this setup'"),
    ("`📈 刷新个人纪录！${gainTxt}`", "`📈 New personal best! ${gainTxt}`"),
    ("`（中位 ${ranking.same_hw_median} tok/s）`", "` (median ${ranking.same_hw_median} tok/s)`"),
    ("`，本次较个人历史最佳低 ${belowPb} tok/s${bestTg != null ? `（最佳 ${bestTg} tok/s）` : ''}，未刷新纪录`",
     "`, ${belowPb} tok/s below your personal best${bestTg != null ? ` (best ${bestTg} tok/s)` : ''}, no new record`"),
    ("`，刷新个人纪录 ${gainTxt}${SHOW_COUNTS ? '（该配置目前仅你一人实测）' : ''}` : '，同配置首个基准！'",
     "`, new personal best ${gainTxt}${SHOW_COUNTS ? ' (you are the only one with this setup so far)' : ''}` : ', first benchmark for this setup!'"),
    ("`，卫冕同配置榜首，刷新个人纪录 ${gainTxt}` : '，卫冕同配置榜首'",
     "`, still #1 for this setup, new personal best ${gainTxt}` : ', still #1 for this setup'"),
    ("'，当前同配置榜首！'", "', currently #1 for this setup!'"),
    ("`，距同配置第一差 ${gap} tok/s${pbTail}` : `，距同配置第一仅差 ${gap} tok/s，调优后再冲一次！`",
     "`, ${gap} tok/s behind #1 for this setup${pbTail}` : `, only ${gap} tok/s behind #1 for this setup, tune and try again!`"),
    ("`🏆 同配置同模型速度排名第 ${sameHwRank}${ofTotal(sameHwTotal)} 名${medTxt}${hwTail}`",
     "`🏆 Rank for this setup and model: #${sameHwRank}${ofTotal(sameHwTotal)}${medTxt}${hwTail}`"),
    ("`同模型速度排名第 ${sameModelRank}${ofTotal(sameModelTotal)} 名`", "`Rank for this model: #${sameModelRank}${ofTotal(sameModelTotal)}`"),
    ("`全站已汇聚 ${resp.total_runs} 次真实测速（${tc} 位贡献者），你是第 ${resp.contributor_no} 位加入的贡献者，感谢！`",
     "`${resp.total_runs} real benchmark runs from ${tc} contributors so far. You are contributor #${resp.contributor_no}. Thank you!`"),
    ("`全站已汇聚 ${resp.total_runs} 次真实测速，来自 ${tc} 位贡献者，感谢参与！`",
     "`${resp.total_runs} real benchmark runs from ${tc} contributors so far. Thanks for taking part!`"),
    ("`全站已汇聚 ${resp.total_samples || 1} 条测速记录，来自 ${tc} 位贡献者，感谢参与！`",
     "`${resp.total_samples || 1} benchmark records from ${tc} contributors so far. Thanks for taking part!`"),
    ("`同配置同模型参考基准 ${g.tg_median} tok/s${SHOW_COUNTS ? '（共 1 位实测用户）' : ''}。`",
     "`Reference for this setup and model: ${g.tg_median} tok/s${SHOW_COUNTS ? ' (1 tester)' : ''}.`"),
    ("`同配置同模型参考区间 ${g.tg_min}–${g.tg_max} tok/s（中位 ${g.tg_median} tok/s${SHOW_COUNTS ? `，共 ${g.contributors} 位实测用户` : ''}）。`",
     "`Range for this setup and model: ${g.tg_min}–${g.tg_max} tok/s (median ${g.tg_median} tok/s${SHOW_COUNTS ? `, ${g.contributors} testers` : ''}).`"),
    ("'📮 实测已提交，成绩收到啦！'", "'📮 Submitted, result received!'"),
    ("'⏳ 成绩已提交，可以在天梯页看到，暂不参与排名'", "'⏳ Submitted! It is on the leaderboard page, not ranked for now'"),
    ("`🏆 去速度天梯图查看本次 #${recId} 与个人最佳 #${bestRecId} →`",
     "`🏆 See this run #${recId} and your personal best #${bestRecId} on the leaderboard →`"),
    ("`🏆 去速度天梯图查看我的 #${recId} 排名与同卡配方 →`", "`🏆 See my #${recId} rank and same-card recipes on the leaderboard →`"),
    ("'去 itbanana.com/llm-speed 看看天梯图 →'", "'See the leaderboard at itbanana.com/en/llm-speed →'"),
    ("`去 itbanana.com 查看我的 #${recId} 实测记录 →` : '前往 itbanana.com/llm-speed 查看实测榜 →'",
     "`See my record #${recId} on itbanana.com →` : 'See the leaderboard at itbanana.com/en/llm-speed →'"),
    ("'实测 #' + recId", "'Record #' + recId"),
    ("'读题 ' + r0.pp_tps + ' tok/s' : '生成速度'", "'prompt ' + r0.pp_tps + ' tok/s' : 'generation'"),
    ("'已提交成绩'", "'Submitted'"),
    ("'发布失败：'", "'Submission failed: '"),
    ("'重新发布'", "'Retry submission'"),
    ("'仅测速模式（--dry-run），不发布'", "'Benchmark only (--dry-run), publishing disabled'"),
    ("'已通过 --api-key 提供'", "'Provided by --api-key'"),
]


def _to_english(html: str) -> str:
    for zh, en in _EN_PAIRS:
        html = html.replace(zh, en)
    return html


def render_page(token: str, default_submit_url: str, lang: str = "zh", defaults: Optional[Dict[str, Any]] = None,
                engines: Optional[List[Dict[str, Any]]] = None) -> str:
    """engines: speedtest.engine_options(), the dropdown's engine list (kept in one table in speedtest.py)."""
    html = _render_html(token, default_submit_url, defaults)
    if lang == "en":
        html = _to_english(html)
        switch = '<a class="lang-switch" href="/?lang=zh">简体中文</a>'
    else:
        switch = '<a class="lang-switch" href="/?lang=en">English</a>'
    engines = engines or []
    label = "en" if lang == "en" else "zh"
    options = "\n          ".join(f'<option value="{html_escape(e["id"])}">{html_escape(e[label])}</option>' for e in engines)
    mtp_js = json.dumps([e["id"] for e in engines if e.get("mtp")]).replace("<", "\\u003c")
    html = html.replace("<!--ENGINE_OPTIONS-->", options, 1).replace("__MTP_ENGINES__", mtp_js, 1)
    return html.replace("<!--LANG_SWITCH-->", switch, 1)


# README 横幅（assets/banner-dark.svg）里的像素字，每个字 5×7 格
_PIXEL_FONT = {
    "L": "#.... #.... #.... #.... #.... #.... #####",
    "M": "#...# ##.## #.#.# #.#.# #...# #...# #...#",
    "S": ".#### #.... #.... .###. ....# ....# ####.",
    "P": "####. #...# #...# ####. #.... #.... #....",
    "E": "##### #.... #.... ####. #.... #.... #####",
    "D": "####. #...# #...# #...# #...# #...# ####.",
    "T": "##### ..#.. ..#.. ..#.. ..#.. ..#.. ..#..",
}


def _pixel_logo() -> str:
    """The LLM-SPEEDTEST pixel lettering of the README banner as an inline SVG (same grid as the banner)."""
    def word(text: str, left: int) -> str:
        return "".join(
            f"M{left + n * 58 + col * 10} {row * 10}h8v8h-8z"
            for n, ch in enumerate(text)
            for row, line in enumerate(_PIXEL_FONT[ch].split())
            for col, cell in enumerate(line) if cell == "#")

    return (
        '<svg class="logo" viewBox="0 0 724 68" role="img" aria-label="LLM-SPEEDTEST"><defs>'
        '<linearGradient id="logo-cyan" x2="0" y2="1"><stop stop-color="#38bdf8"/><stop offset="1" stop-color="#22d3ee"/></linearGradient>'
        '<linearGradient id="logo-gold" x2="0" y2="1"><stop stop-color="#fde047"/><stop offset="1" stop-color="#f59e0b"/></linearGradient></defs>'
        f'<path fill="url(#logo-cyan)" d="{word("LLM", 0)}"/>'
        '<path fill="#64748b" d="M174 30h8v8h-8zM184 30h8v8h-8zM194 30h8v8h-8z"/>'
        f'<path fill="url(#logo-gold)" d="{word("SPEEDTEST", 212)}"/></svg>')


def _render_html(token: str, default_submit_url: str, defaults: Optional[Dict[str, Any]] = None) -> str:
    # 写进 <script> 里，"<" 要转义，防止备注之类的内容提前结束脚本
    defaults_js = json.dumps(defaults or {}).replace("<", "\\u003c")
    logo = _pixel_logo()
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>llm-speedtest · 本地大模型速度天梯图实测</title>
<style>
  :root {{
    --bg: #f6f7f9;
    --card: #ffffff;
    --line: #e5e7eb;
    --text: #111827;
    --muted: #6b7280;
    --accent: #0f766e;
    --accent-hover: #115e59;
    --accent-soft: #ccfbf1;
    --trust-bg: #f0fdfa;
    --trust-border: #99f6e4;
    --trust-text: #115e59;
    --warn-bg: #fffbeb;
    --warn-border: #fde68a;
    --warn-text: #92400e;
    --ok-bg: #ecfdf5;
    --ok-text: #065f46;
    --err-bg: #fef2f2;
    --err-text: #991b1b;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    background: var(--bg);
    color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
    line-height: 1.5;
  }}
  .wrap {{ max-width: 1180px; margin: 24px auto 60px; padding: 0 16px; }}
  .lang-switch {{ font-size: 13px; color: inherit; opacity: .75; }}
  header {{ display: flex; justify-content: space-between; align-items: baseline; margin-bottom: 14px; gap: 12px; flex-wrap: wrap; }}
  h1 {{ margin: 0; font-size: 22px; font-weight: 700; letter-spacing: -0.01em; }}
  .sub {{ color: var(--muted); font-size: 13px; }}
  .trust {{
    background: var(--trust-bg);
    border: 1px solid var(--trust-border);
    color: var(--trust-text);
    border-radius: 12px;
    padding: 11px 14px;
    font-size: 13px;
    margin-bottom: 14px;
  }}
  .trust strong {{ font-weight: 700; }}
  .card {{
    background: var(--card);
    border: 1px solid var(--line);
    border-radius: 14px;
    padding: 18px 20px;
    margin-bottom: 14px;
    box-shadow: 0 1px 2px rgba(0,0,0,0.03);
  }}
  .card-title {{ font-size: 15px; font-weight: 600; margin: 0 0 12px; display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }}
  .seg {{ display: inline-flex; background: #eef1f4; padding: 3px; border-radius: 10px; gap: 3px; }}
  .seg button {{
    border: 0; background: transparent; padding: 6px 14px; border-radius: 8px;
    font-size: 13px; font-weight: 500; color: var(--muted); cursor: pointer;
  }}
  .seg button.active {{ background: #fff; color: var(--text); box-shadow: 0 1px 2px rgba(0,0,0,0.08); }}
  .locked-box {{
    background: #f9fafb;
    border: 1px solid var(--line);
    border-radius: 11px;
    padding: 12px 14px;
    margin-bottom: 12px;
  }}
  .locked-head {{ display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }}
  .badge {{
    display: inline-flex; align-items: center; gap: 4px; font-size: 12px; font-weight: 600;
    padding: 2px 9px; border-radius: 999px; background: var(--accent-soft); color: var(--accent-hover);
  }}
  .badge-warn {{ background: var(--warn-bg); color: var(--warn-text); border: 1px solid var(--warn-border); }}
  .locked-main {{ font-size: 16px; font-weight: 700; margin-top: 6px; }}
  .locked-meta {{ font-size: 13px; color: var(--muted); margin-top: 2px; }}
  .ssh-box {{
    background: #f8fafc;
    border: 1px solid #cbd5e1;
    border-radius: 11px;
    padding: 12px 14px;
    margin-bottom: 12px;
  }}
  .row {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; margin-bottom: 12px; }}
  .row-3 {{ grid-template-columns: repeat(3, minmax(0, 1fr)); align-items: end; }}
  .row-1 {{ grid-template-columns: 1fr; }}
  @media (max-width: 640px) {{ .row, .row-3 {{ grid-template-columns: 1fr; }} }}
  label {{ display: block; font-size: 12px; font-weight: 600; color: var(--muted); margin-bottom: 5px; }}
  input, select {{
    width: 100%; padding: 8px 10px; border: 1px solid var(--line); border-radius: 9px;
    font-size: 14px; background: #fff; color: var(--text); outline: none;
  }}
  input:focus, select:focus {{ border-color: var(--accent); box-shadow: 0 0 0 3px rgba(15,118,110,0.12); }}
  .inline {{ display: flex; gap: 8px; align-items: center; }}
  .inline > input, .inline > select {{ flex: 1; }}
  .chips {{ display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; }}
  .chip {{
    border: 1px solid var(--line); background: #fff; color: var(--text);
    padding: 5px 10px; border-radius: 999px; font-size: 12px; cursor: pointer;
  }}
  .chip:hover {{ border-color: var(--accent); }}
  .chip.active {{ background: var(--accent-soft); border-color: var(--accent); color: var(--accent-hover); font-weight: 600; }}
  .btn {{
    border: 0; border-radius: 10px; padding: 9px 16px; font-size: 14px; font-weight: 600;
    cursor: pointer; display: inline-flex; align-items: center; justify-content: center; gap: 6px;
  }}
  .btn-primary {{ background: var(--accent); color: #fff; }}
  .btn-primary:hover {{ background: var(--accent-hover); }}
  .btn-primary:disabled {{ opacity: 0.55; cursor: not-allowed; }}
  .progress-box {{ margin-top: 12px; display: grid; gap: 8px; }}
  .progress-box.hidden {{ display: none; }}
  .p-row {{ display: grid; grid-template-columns: minmax(48px, max-content) 1fr minmax(0, 150px); align-items: center; gap: 10px; font-size: 13px; }}
  .p-row.wait {{ opacity: 0.55; }}
  .p-track {{ height: 10px; border-radius: 5px; background: var(--line); overflow: hidden; display: flex; }}
  .p-fill {{ background: var(--accent); transition: width 0.4s; }}
  .p-read {{ flex: 1; background: repeating-linear-gradient(90deg, var(--line) 0 20px, var(--accent) 20px 32px, var(--line) 32px 60px); opacity: 0.5; animation: p-move 1.2s linear infinite; }}
  @keyframes p-move {{ to {{ background-position: 60px 0; }} }}
  @media (prefers-reduced-motion: reduce) {{ .p-read {{ animation: none; }} }}
  .btn:disabled {{ opacity: 0.55; cursor: not-allowed; }}
  .btn-primary.is-busy:disabled {{ opacity: 0.8; cursor: progress; }}
  .spinner {{
    display: inline-block; width: 14px; height: 14px; flex-shrink: 0; border-radius: 50%;
    border: 2px solid rgba(255,255,255,0.45); border-top-color: #fff;
    animation: spin 0.8s linear infinite; vertical-align: -2px;
  }}
  .spinner-dark {{ border-color: rgba(15,118,110,0.25); border-top-color: var(--accent); }}
  @keyframes spin {{ to {{ transform: rotate(360deg); }} }}
  @media (prefers-reduced-motion: reduce) {{ .spinner {{ animation-duration: 2.4s; }} }}
  .btn-ghost {{ background: #eef1f4; color: var(--text); }}
  .btn-ghost:hover {{ background: #e2e6eb; }}
  .btn-lg {{ width: 100%; padding: 12px 18px; font-size: 15px; }}
  .banner {{ border-radius: 10px; padding: 10px 12px; font-size: 13px; margin-bottom: 12px; }}
  .banner-warn {{ background: var(--warn-bg); border: 1px solid var(--warn-border); color: var(--warn-text); }}
  .banner-ok {{ background: var(--ok-bg); color: var(--ok-text); }}
  .banner-err {{ background: var(--err-bg); color: var(--err-text); }}
  .hidden {{ display: none !important; }}
  details {{ margin-top: 8px; }}
  summary {{ cursor: pointer; font-size: 13px; color: var(--muted); user-select: none; }}
  .score-grid {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; margin: 12px 0; }}
  .metric {{ background: #f9fafb; border: 1px solid var(--line); border-radius: 10px; padding: 12px; text-align: center; }}
  .metric .v {{ font-size: 24px; font-weight: 700; color: var(--accent); }}
  .metric .k {{ font-size: 12px; color: var(--muted); margin-top: 2px; }}
  .tier-table {{ width: 100%; border-collapse: collapse; margin: 10px 0 4px; font-size: 13px; }}
  .tier-table th, .tier-table td {{ padding: 7px 10px; border-bottom: 1px solid var(--line); text-align: left; }}
  .tier-table th {{ color: var(--muted); font-weight: 600; font-size: 12px; background: #f9fafb; }}
  .tier-table td.num {{ font-variant-numeric: tabular-nums; font-weight: 600; color: var(--accent); }}
  pre {{
    background: #111827; color: #e5e7eb; padding: 12px 14px; border-radius: 10px;
    font-size: 12px; overflow-x: auto; max-height: 128px; margin: 10px 0 12px;
  }}
  .log {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; color: var(--muted); white-space: pre-wrap; margin-top: 10px; }}
  .actions {{ display: flex; gap: 10px; flex-wrap: wrap; }}
  .actions .btn-primary {{ flex: 1; }}
  .privacy {{ font-size: 12px; color: var(--muted); margin-top: 8px; }}
  .celeb {{
    background: linear-gradient(135deg, #12384d 0%, #174761 100%);
    color: #f3f7fa;
    border-radius: 14px;
    padding: 20px 22px;
    margin: 14px 0 6px;
    box-shadow: 0 10px 28px rgba(18, 56, 77, 0.22);
    position: relative;
    overflow: hidden;
  }}
  .celeb-top {{ display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; }}
  .celeb-title {{ font-size: 18px; font-weight: 800; }}
  .celeb-id {{ background: #f5b301; color: #122634; font-weight: 800; font-size: 13px; padding: 3px 10px; border-radius: 999px; }}
  .celeb-sub {{ color: #b7cfde; font-size: 13px; margin-top: 6px; }}
  .rank-delta {{ display:flex; flex-wrap:wrap; gap:10px 26px; color:#85f5d4; font-size:18px; font-weight:700; }}
  .rank-delta span:last-child {{ color:#ffdc89; }}
  .celeb-cta {{
    display: inline-flex; align-items: center; justify-content: center; gap: 6px;
    width: 100%; padding: 11px 16px; border-radius: 10px;
    background: #f5b301; color: #122634; font-weight: 700; font-size: 14px;
    text-decoration: none;
  }}
  .celeb-cta:hover {{ filter: brightness(1.06); }}
  #confetti-canvas {{
    position: fixed; inset: 0; width: 100vw; height: 100vh;
    pointer-events: none; z-index: 9999;
  }}
  body {{ background: #f2f5f6; color: #162c38; }}
  header {{ align-items: center; }}
  header > div {{ flex: 1 1 380px; }}
  h1 {{ letter-spacing: -.035em; }}
  .card {{ box-shadow: 0 5px 18px #19384a08; border-color: #dce5ea; }}
  .card-title {{ font-size: 16px; }}
  .card-title > span:first-child {{ border-left: 3px solid var(--accent); padding-left: 9px; }}
  summary {{ padding: 8px 0; color: var(--accent-hover); font-weight: 600; }}
  summary:focus-visible, button:focus-visible {{ outline: 3px solid #38bdf8; outline-offset: 2px; }}
  #settings {{ transition: opacity .3s; }}
  #settings[inert] {{ opacity: .5; }}
  #mode-chips {{ display: grid; grid-template-columns: repeat(2,minmax(0,1fr)); }}
  #mode-chips .chip {{ text-align: left; border-radius: 9px; padding: 9px 12px; white-space: normal; }}
  .log {{ max-height: 180px; overflow: auto; overflow-wrap: anywhere; padding: 12px; margin: 0; background: #f5f7fa; border-radius: 8px; }}
  #result-box {{ font-variant-numeric: tabular-nums; }}
  #tier-table-wrap {{ overflow: auto; max-height: 300px; }}
  #echo-note {{ white-space: pre-line; margin: 10px 0; padding: 9px 12px; border-left: 3px solid #d99a1c; border-radius: 6px; background: #fff7e3; color: #6b4a06; font-size: 13px; line-height: 1.6; }}
  .tier-table {{ margin: 0; white-space: nowrap; }}
  .tier-table th {{ position: sticky; top: 0; background: #edf3f6; }}
  .metric {{ text-align: left; background: #f1f6f8; border: 0; padding: 14px 18px; }}
  .metric:first-child {{ background: #105752; }}
  .metric:first-child .v {{ color: white; }}
  .metric:first-child .k {{ color: #b8eee5; }}
  .metric .v {{ font-size: 28px; letter-spacing: -.03em; overflow-wrap: anywhere; }}
  #review {{ border-top: 1px solid var(--line); margin-bottom: 10px; }}
  .actions button {{ padding: 12px; }}
  @media (max-width: 640px) {{
    .wrap {{ margin-top: 14px; padding: 0 10px; }}
    .card {{ padding: 14px; }}
    h1 {{ font-size: 18px; }}
    #mode-chips {{ grid-template-columns: 1fr; }}
    .score-grid {{ gap: 5px; }}
    .metric {{ padding: 10px 6px; }}
    .metric .v {{ font-size: clamp(15px,4vw,21px); }}
    .metric .k {{ font-size: 11px; }}
    .row > *, select, input {{ min-width: 0; max-width: 100%; }}
    .wrap {{ overflow-wrap: anywhere; }}
  }}
  header {{
    position: relative; isolation: isolate; overflow: hidden; padding: 14px 26px;
    background:
      radial-gradient(ellipse 34% 150% at 12% 40%,#38bdf82e,transparent),
      radial-gradient(ellipse 42% 170% at 78% 40%,#fde04726,transparent),
      radial-gradient(circle at 2px 2px,#33415599 1px,transparent 1.5px) 0 0/16px 16px,
      linear-gradient(135deg,#0b1120,#111827);
    color: white; border: 1px solid #1e293b; border-radius: 18px; margin-bottom: 12px;
  }}
  .logo {{ display: block; width: 235px; max-width: 100%; height: auto; margin-bottom: 9px; }}
  h1 {{ font-size: 25px; margin: 2px 0; letter-spacing: -.02em; }}
  header .sub {{ color: #a9b8ca; max-width: 54%; font-size: 12px; }}
  .lang-switch {{ align-self: flex-start; background: #0f172acc; border: 1px solid #475569; padding: 5px 12px; border-radius: 20px; text-decoration: none; opacity: 1; }}
  #privacy {{ margin: 6px 0 0; }}
  #privacy summary {{ width: fit-content; margin: 0 auto; color: #536773; font-weight: 400; font-size: 12px; }}
  .bench {{ display:grid; grid-template-columns:minmax(0,5fr) minmax(0,7fr); gap:16px; align-items:start; }}
  .side {{ min-width:0; }}
  .cockpit {{ position:sticky; top:12px; max-height:calc(100vh - 24px); overflow:auto; }}
  #outcome:has(> #logs.hidden) {{ display:none; }}
  #settings {{ counter-reset:step; }}
  #settings .card-title {{ margin-bottom: 16px; }}
  #settings .card-title span:first-child {{ border: 0; padding: 0; }}
  #settings .card-title span:first-child::before {{
    counter-increment:step; content: counter(step); color: var(--accent); background: #e6f6f1; padding: 5px 7px;
    border-radius: 6px; margin-right: 10px; font: bold 13px monospace;
  }}
  #settings .row:last-child {{ margin-bottom: 0; }}
  #settings label {{ font-weight: 500; color: #506171; }}
  .locked-box {{ background: #f3f7f8; padding: 10px 14px; border: none; }}
  .locked-head .badge {{ background: transparent; padding: 0; }}
  .locked-main {{ margin-top: 2px; }}
  input:not([type=checkbox]), select {{ min-height: 39px; background-color: #fbfcfd; border-color: #dce3e7; }}
  .btn-primary {{ background: #10685e; }}
  .btn-lg {{ box-shadow: 0 4px 10px #09625620; }}
  .modes {{ padding-bottom: 10px; }}
  #mode-chips {{ gap: 10px; margin: 0; }}
  #mode-chips .chip {{ line-height: 1.6; color: #526370; background: #f6f8fa; border-color: transparent; }}
  #mode-chips .chip:hover {{ border-color: #8dbdb2; }}
  #mode-chips .active {{ background: #edf9f5; border-color: var(--accent); color: #095f54; }}
  #mode-chips b {{ display: block; font-size: 14px; color: #152f39; }}
  #mode-chips b::before {{ content:''; display:inline-block; width:9px; height:9px; border: 2px solid #bbc8ce; border-radius:50%; margin-right:7px; }}
  #mode-chips .active b::before {{ background: var(--accent); border-color: var(--accent); box-shadow: inset 0 0 0 2px white; }}
  .metric:first-child {{ background: linear-gradient(115deg,#102431,#115950); }}
  .metric .v {{ font-family: ui-monospace, monospace; }}
  @media (max-width: 860px) {{
    .bench {{ grid-template-columns: minmax(0,1fr); gap: 0; }}
    .cockpit {{ position:static; max-height:none; }}
    header {{ padding: 18px; flex-wrap: nowrap; }}
    header .sub {{ max-width: none; }}
    h1 {{ font-size: 23px; }}
    .lang-switch {{ white-space: nowrap; }}
  }}
  #controls {{ min-width:0; margin-top:12px; }}
  #btn-stop {{ flex:0 1 auto; padding:12px 18px; background:#fdeceb; color:#a52a20; font-size:15px; }}
  #btn-stop:not(:disabled):hover {{ background:#fbdcd9; }}
  #todo {{ margin:10px 0; padding:7px 10px; background:var(--warn-bg); border-radius:10px; color:var(--warn-text); font-size:13px; }}
  #todo button {{ display:block; width:100%; margin-top:4px; padding:6px 10px; border:1px solid var(--warn-border); border-radius:8px; background:#fff; color:inherit; font:inherit; font-weight:600; text-align:left; cursor:pointer; }}
  #todo button::after {{ content:'→'; float:right; }}
  #todo button:hover {{ border-color:currentColor; }}
  .attention {{ border-radius:10px; animation:attention 1.8s ease-out; }}
  @keyframes attention {{ 0%,60% {{ box-shadow:0 0 0 5px #f5b30166; }} 100% {{ box-shadow:0 0 0 5px #f5b30100; }} }}
  #mtp-required {{ color:#b45309; }}
  #mtp-chips {{ display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); margin:0; }}
  #mtp-chips .chip {{ min-height:39px; border-radius:9px; font-size:14px; }}
  #ctx-chips .chip {{ min-height:36px; min-width:58px; font-size:14px; }}
  .mode-note {{ margin-top:6px; font-size:12px; opacity:.75; }}
  .checks {{ display:grid; justify-items:start; gap:10px; margin-top:14px; }}
  #settings .checks label {{ display:flex; align-items:flex-start; gap:8px; margin:0; line-height:1.5; color:var(--text); cursor:pointer; }}
  .checks input {{ flex:none; width:16px; height:16px; margin:1px 0 0; padding:0; }}
  .combo {{ position:relative; }}
  #quant-options {{ position:absolute; z-index:20; top:calc(100% + 4px); left:0; right:0; max-height:250px; overflow:auto; padding:5px; background:#fff; border:1px solid #cbd8de; border-radius:10px; box-shadow:0 10px 26px #19384a26; }}
  #quant-options div {{ padding:7px 10px; border-radius:7px; font-size:14px; cursor:pointer; }}
  #quant-options div:hover, #quant-options .on {{ background:#e6f6f1; }}
  #quant-options [aria-selected=true] {{ color:var(--accent-hover); font-weight:700; }}
  #dial {{ background:radial-gradient(ellipse at bottom,#105155,#101e2b 85%); border-radius:16px; text-align:center; padding:12px 0; color:#fff; }}
  #dial svg {{ display:block; width:100%; max-width:280px; margin:auto; overflow:visible; }}
  #dial-phase {{ color:#87f6d8; font-size:16px; font-weight:600; }}
  #needle {{ transform-origin:200px 178px; filter:drop-shadow(0 1px 4px #55e9da66); }}
  #arc {{ filter:drop-shadow(0 0 6px #35e7ce88); }}
  #speed {{ font:750 42px/1.1 -apple-system, sans-serif; font-variant-numeric:tabular-nums; letter-spacing:-.045em; }}
  #units {{ font-size:14px; color:#c1dce3; margin-top:0; }}
  #dial-label {{ color:#117669; font-size:14px; font-weight:650; }}
  #dial-label::before {{ content:''; display:inline-block; width:8px; height:8px; border-radius:50%; background:#17b992; margin:0 10px 2px 4px; box-shadow:0 0 0 4px #d9f7ef; }}
  #tested-model {{ display:block; margin-top:4px; overflow-wrap:anywhere; font-size:22px; font-weight:750; line-height:1.18; letter-spacing:-.035em; }}
  #controls .score-grid {{ grid-template-columns:repeat(2,minmax(0,1fr)); margin:14px 0; gap:10px; }}
  #controls .metric {{ padding:12px 14px; background:#eef4f8; border-radius:13px; }}
  #controls .metric:first-child {{ background:#eaf8f4; }}
  #controls .metric .v {{ font:750 26px/1.2 -apple-system,sans-serif; font-variant-numeric:tabular-nums; letter-spacing:-.035em; color:#183c55; }}
  #controls .metric:first-child .v {{ color:#066b60; }}
  #controls .metric .k {{ font-size:14px; font-weight:550; color:#435d6a; margin:0 0 6px; }}
  #controls .metric small {{ display:block; font-size:12px; color:#526d78; margin-top:4px; }}
  #controls .metric .v span {{ font-size:15px; letter-spacing:0; font-weight:600; }}
  #controls .progress-box {{ margin:12px 0; gap:7px; }}
  #controls .p-row {{ font-size:13px; grid-template-columns:minmax(38px,auto) 1fr minmax(76px,auto); }}
  #controls .p-row > :last-child {{ text-align:right; }}
  #dashboard.active #btn-run:not(:disabled)::before {{ content:'↻  '; font-size:18px; }}
  .tier-table td {{ padding:10px; font-size:14px; }}
  .tier-table td:nth-child(n+2):nth-child(-n+4) {{ font-size:15px; font-weight:650; }}
  .tier-table td:nth-child(5) {{ white-space:normal; min-width:92px; font-size:13px; }}
  .tier-table th {{ font-size:13px; }}
  #scan {{ opacity:0; }}
  @media(prefers-reduced-motion:no-preference) {{
    #dial.scanning #scan {{ animation:scan 1.7s ease-in-out infinite; }}
    #dial.live #dial-phase {{ animation:breathe 1.6s ease-in-out infinite alternate; }}
    #score-grid .metric {{ animation:arrive .42s ease-out both; }}
    #score-grid .metric + .metric {{ animation-delay:.09s; }}
    #dial.finished #speed {{ animation:flash .85s ease-out; }}
    #dashboard.active #btn-run {{ transition:transform .18s,box-shadow .18s; }}
    #dashboard.active #btn-run:not(:disabled):hover {{ transform:translateY(-2px); box-shadow:0 6px 14px #09625633; }}
  }}
  @keyframes scan {{ 0% {{stroke-dashoffset:15;opacity:0}} 40%,60% {{opacity:1}} 100% {{stroke-dashoffset:-100;opacity:0}} }}
  @keyframes breathe {{ to {{ text-shadow:0 0 14px #50ffcf; }} }}
  @keyframes arrive {{ from {{ opacity:0;transform:translateY(10px); }} }}
  @keyframes flash {{ 40% {{ text-shadow:0 0 24px #64ffd8; }} }}
  @media(max-width:760px) {{
    #dial svg {{ max-width:310px; }}
    #dial {{ padding:12px 0; }}
    #controls .score-grid,#controls .progress-box {{ margin:0; gap:8px; }}
    #controls .metric {{ padding:12px; }}
    #controls .metric .v {{ font-size:clamp(21px,6vw,28px); }}
    #controls .metric .v span {{ font-size:12px; }}
  }}
  .run-actions {{ display:flex; gap:10px; }}
  .run-actions .btn {{ flex:1; width:auto; min-width:0; }}
  #poster-open {{ background:#e0f7f0; color:#085d54; font-size:16px; font-weight:650; }}
  #poster-open:hover {{ background:#c7f3e6; }}
  #poster-dialog {{ width:min(94vw,490px); border:0; border-radius:20px; padding:18px; color:var(--text); }}
  #poster-dialog::backdrop {{ background:#061421b8; backdrop-filter:blur(6px); }}
  #poster-dialog .card-title {{ margin-bottom:8px; }}
  #poster-dialog select {{ width:auto; max-width:40%; }}
  #poster-dialog img {{ display:block; margin:10px auto; width:min(100%,46vh); aspect-ratio:3 / 4; background:#0d2332; border-radius:12px; }}
  #poster-dialog .sub {{ margin:8px 0; text-align:center; }}
  #poster-save {{ text-decoration:none; text-align:center; }}
  #poster-close {{ font-size:19px; padding:3px 10px; }}
  #poster-dialog.wide {{ width:min(94vw,960px,126vh); }}
  #poster-dialog.wide img {{ width:100%; aspect-ratio:16 / 9; }}
  #poster-dialog .actions {{ justify-content:center; }}
  #poster-dialog .actions .btn {{ flex:0 1 auto; padding:11px 24px; }}
  #poster-title {{ margin-right:auto; }}
  @media(max-width:560px) {{
    #poster-dialog .actions .btn {{ padding:10px 12px; }}
    #poster-title {{ flex-basis:75%; }}
    #poster-close {{ order:1; }}
    #poster-dialog select {{ order:2; max-width:49%; }}
  }}
  #upload-guide {{ text-align:center; margin:0 0 10px; font-size:12px; color:#526673; }}
  #upload-open {{ margin-bottom:5px; background:linear-gradient(110deg,#075951,#0b8574); font-size:17px; font-weight:700; }}
  #upload-open:not(:disabled):hover {{ background:#075951; }}
  #upload-open:not(.hidden) ~ .run-actions #btn-run {{ background:#edf2f5; color:#254455; box-shadow:none; }}
  #upload-dialog {{ width:min(94vw,740px); padding:22px; border:0; border-radius:18px; color:var(--text); }}
  #upload-dialog::backdrop {{ background:#061421b8; backdrop-filter:blur(5px); }}
  #upload-dialog pre {{ max-height:32vh; }}
  #upload-dialog .actions {{ position:sticky; bottom:0; padding:10px 0; background:white; }}
  #upload-dialog .privacy {{ overflow-wrap:anywhere; }}
  .auto-pref {{ display:flex; align-items:center; gap:10px; padding:12px; background:#e9f8f4; color:#105952; border-radius:10px; font-size:14px; margin:10px 0; }}
  .auto-pref input {{ width:18px; height:18px; flex:none; accent-color:#097365; }}
  #auto-status {{ justify-content:space-between; flex-wrap:wrap; }}
  #auto-off {{ background:white; color:#075951; }}
  .rank-grid {{ display:grid; gap:10px; grid-template-columns:repeat(auto-fit,minmax(min(145px,100%),1fr)); margin:14px 0; }}
  .rank-grid div {{ background:#ffffff10; padding:14px; border-radius:12px; color:#c9e1ee; font-size:13px; }}
  .rank-grid b {{ display:block; font-size:clamp(22px,2.6vw,32px); color:#fff; font-variant-numeric:tabular-nums; }}
  .rank-grid div:first-child {{ background:#ffd3631c; }}
  .rank-grid div:first-child b {{ color:#ffdb78; }}
  .rank-grid small {{ font-size:14px; color:#c9e1ee; }}
  .rank-grid:empty {{ display:none; }}
  /* Desktop: everything needed before a run fits one screen (1366x768 laptop browser); advanced settings float */
  @media(min-width:861px) {{
    .wrap {{ max-width:1240px; margin:8px auto 0; }}
    header {{ height:clamp(64px,calc(100vh - 586px),88px); padding:0 24px; border-radius:16px; margin-bottom:8px; }}
    header > div {{ display:flex; align-items:center; gap:24px; min-width:0; }}
    .logo {{ flex:none; width:auto; height:min(clamp(32px,calc(50vh - 293px),42px),3.2vw); margin:0; }}
    .headline {{ min-width:0; padding-left:24px; border-left:1px solid #334155; }}
    header .sub {{ max-width:none; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; font-size:13px; }}
    header h1 {{ font-size:21px; line-height:1.3; margin:0; white-space:nowrap; }}
    .lang-switch {{ align-self:center; padding:3px 12px; }}
    #privacy {{ margin:0; }}
    #privacy summary {{ padding:2px 0; }}
    .bench {{ gap:12px; }}
    .side {{ display:flex; flex-direction:column; }}
    #outcome:has(> #result-box.hidden) {{ order:1; margin:7px 0 0; padding:2px 16px; }}
    #outcome > #logs {{ margin-top:0; }}
    .bench .card {{ padding:8px 16px; margin-bottom:7px; }}
    .bench .cockpit, #settings > .card:last-child {{ margin-bottom:0; }}
    #settings .card-title {{ margin-bottom:7px; font-size:15px; }}
    #settings .card-title span:first-child::before {{ padding:2px 6px; }}
    #settings label {{ margin-bottom:2px; }}
    #settings input:not([type=checkbox]), #settings select, #mtp-chips .chip {{ min-height:34px; height:34px; padding-top:4px; padding-bottom:4px; }}
    #settings .inline .btn {{ height:34px; padding-top:0; padding-bottom:0; }}
    #settings .row {{ gap:8px 12px; margin:0 0 7px !important; }}
    #settings .row:last-child {{ margin-bottom:0 !important; }}
    #mode-chips {{ gap:6px; }}
    .mode-note {{ margin-top:3px; }}
    #mode-chips .chip {{ padding:5px 10px; }}
    #mode-chips b {{ display:inline-block; margin-right:8px; }}
    .modes {{ position:relative; z-index:5; }}
    #advanced {{ margin-top:0; }}
    #advanced summary {{ padding:5px 0 0; }}
    .adv-panel {{ position:absolute; left:-1px; right:-1px; top:calc(100% - 4px); padding:4px 16px 14px; background:#fff; border:1px solid #cbd8de; border-radius:0 0 14px 14px; box-shadow:0 16px 32px #19384a30; }}
    #settings .adv-panel .row {{ margin-top:9px !important; }}
    #advanced .checks {{ gap:6px; margin-top:10px; }}
    .service {{ display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); grid-auto-flow:dense; gap:7px 12px; }}
    .service > .card-title, .service > .banner {{ grid-column:1 / -1; margin-bottom:0 !important; }}
    .service > .row {{ display:contents; }}
    .service #local-bar .row {{ margin:0 !important; }}
    .hardware .locked-box {{ display:flex; flex-wrap:wrap; align-items:baseline; gap:0 12px; padding:6px 12px; margin-bottom:7px; }}
    .hardware .locked-main {{ font-size:14px; margin:0; }}
    .hardware .locked-meta {{ font-size:12px; margin:0; }}
    #dial {{ padding:8px 0; }}
    #dial svg {{ max-width:clamp(310px,calc(100vh - 340px),400px); }}
    #dial-title {{ display:flex; align-items:baseline; gap:10px; }}
    #dial-label {{ flex:none; }}
    #tested-model {{ min-width:0; margin:0; font-size:17px; }}
    #speed {{ font-size:44px; }}
    #controls {{ margin-top:8px; }}
    #controls .progress-box {{ margin:8px 0; gap:4px; }}
    #todo {{ margin:8px 0; padding:5px 10px 8px; }}
    #todo button {{ padding:4px 10px; }}
    .cockpit .btn-lg {{ padding:10px 18px; }}
  }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      {logo}
      <div class="headline">
      <h1>本地模型测速</h1>
      <div class="sub">你的电脑跑大模型有多快？测一次，和同款硬件比一比</div>
      </div>
    </div>

    <!--LANG_SWITCH-->
  </header>

  <div class="bench">
  <section class="card cockpit" id="cockpit">
    <div id="auto-status" class="auto-pref hidden">
      <span>已开启自动发布，测速完成后立即提交。</span>
      <button type="button" class="btn" id="auto-off">关闭自动发布</button>
    </div>
    <div id="auto-feedback" class="banner banner-warn hidden" role="status"></div>
    <div id="dashboard">
      <div id="dial">
        <div id="dial-phase"></div>
        <svg viewBox="0 0 400 197" aria-hidden="true">
          <defs>
            <linearGradient id="sweep"><stop stop-color="#39baff"/><stop offset="1" stop-color="#66ffce"/></linearGradient>
            <linearGradient id="steel" x2="0" y2="1"><stop stop-color="#fff"/><stop offset=".5" stop-color="#a7fbed"/><stop offset="1" stop-color="#40828e"/></linearGradient>
            <radialGradient id="hub"><stop stop-color="#315868"/><stop offset="1" stop-color="#0a1723"/></radialGradient>
          </defs>
          <g fill="none" stroke-width="10" stroke-linecap="round">
            <path d="M40 178 A160 160 0 0 1 360 178" stroke="#304654"/>
            <path id="scan" d="M40 178 A160 160 0 0 1 360 178" stroke="#86ffe7" pathLength="100" stroke-dasharray="15 120"/>
            <path id="arc" d="M40 178 A160 160 0 0 1 360 178" stroke="url(#sweep)" pathLength="100" stroke-dasharray="100" stroke-dashoffset="100"/>
          </g>
          <g id="ticks" fill="#c3d9e1" font-size="12" text-anchor="middle"></g>
          <g id="needle">
            <circle cx="40" cy="178" r="5" fill="#fff" stroke="#6bf8d4" stroke-width="2"/>
            <path d="M46 178 L201 171 L218 178 L201 185 Z" fill="url(#steel)"/>
            <path d="M46 178 L201 178 L201 185 Z" fill="#26cbb1"/>
            <path d="M46 178 L85 176.2 L85 179.8 Z" fill="#fff"/>
          </g>
          <circle cx="200" cy="178" r="13" fill="url(#hub)" stroke="url(#steel)" stroke-width="3"/>
          <circle cx="200" cy="178" r="4" fill="#80ffdf"/>
        </svg>
        <div id="speed">0</div><div id="units">tok/s</div>
      </div>
      <div id="controls">
        <div id="dial-title"><span id="dial-label"></span><span id="tested-model"></span></div>
        <div class="score-grid hidden" id="score-grid"></div>
        <p id="echo-note" class="hidden"></p>
        <div id="progress-box" class="progress-box hidden" aria-live="off"></div>
        <div id="todo" class="hidden"></div>
        <button id="upload-open" class="btn btn-primary btn-lg hidden" type="button" aria-haspopup="dialog">和同款硬件比一比</button>
        <div id="upload-guide" class="hidden">下一步可预览数据、选填署名，确认后才会公开成绩。</div>
        <div class="run-actions">
          <button id="btn-run" class="btn btn-primary btn-lg is-busy" type="button" disabled aria-busy="true"><span class="spinner" aria-hidden="true"></span>正在识别本机硬件与推理服务...</button>
          <button id="btn-stop" class="btn hidden" type="button">停止测速</button>
          <button id="poster-open" class="btn hidden" type="button" aria-haspopup="dialog">分享成绩</button>
        </div>
      </div>
    </div>
  </section>
  <div class="side">
  <section class="card" id="outcome">
      <div id="celeb-box" class="celeb hidden"></div>
    <details id="logs" class="hidden">
      <summary>运行日志</summary>
      <div id="run-log" class="log"></div>
    </details>

    <div id="result-box" class="hidden" style="margin-top:14px;">
      <div id="failed-note" class="banner banner-warn hidden" role="status"></div>
      <div id="tier-table-wrap" class="hidden"></div>
      <div id="review-home">
      <div id="review-fields">
      <details id="metadata">
        <summary>署名与调优备注（选填）</summary>
      <div class="row" style="margin-top:12px;">
        <div>
          <label for="nickname-input">天梯署名（选填，≤20字，留空匿名，不可含网址）</label>
          <input id="nickname-input" maxlength="20" placeholder="如：老曹 / 你的网名（留空即匿名）" />
        </div>
        <div>
          <label for="note-input">一句话调优备注（选填，≤120字，方便同卡抄作业）</label>
          <input id="note-input" maxlength="120" placeholder="如：Strata 0.2.15 + fa=on + DDR5-6400" />
        </div>
      </div>
      </details>
      <details id="review" open>
      <summary>查看发布数据 · JSON</summary>
      <div class="card-title" style="margin-top:10px;">
        <span>完整明文 JSON（含上方自愿填写的署名/备注，无任何隐私采集）</span>
        <button id="btn-copy" class="btn btn-ghost" style="padding:5px 10px;font-size:12px;" type="button">复制 JSON</button>
      </div>
      <pre id="json-preview"></pre>
      </details>
      </div>
      </div>

    </div>
  </section>
  <div id="settings">
  <section class="card modes">
    <div class="card-title"><span>测试方式</span><span class="sub">超出服务端上限的档位会自动跳过</span></div>
    <div>
      <div class="chips" id="mode-chips">
        <button type="button" class="chip active" data-mode="standard"><b>标准测速</b>推荐 · 四档测试</button>
        <button type="button" class="chip" data-mode="quick"><b>快速测速</b>1k 和一轮代码题</button>
        <button type="button" class="chip" data-mode="full"><b>完整测速</b>加测 64k、256k · 约 3 倍耗时</button>
        <button type="button" class="chip" data-mode="pro"><b>专业测速</b>多轮采样 · 显示波动率</button>
      </div>
      <div class="mode-note">标准和专业测 1k、代码、32k、128k。耗时较长的档位会先问你要不要继续。</div>
    </div>

    <details id="advanced">
      <summary>高级设置（自定义上下文、轮数、本地 API Key、匿名选项）</summary>
      <div class="adv-panel">
      <div style="margin-top:10px;">
        <label>自选档位</label>
        <div class="chips" id="ctx-chips">
          <button type="button" class="chip active" data-ctx="1k">1k</button>
          <button type="button" class="chip active" data-ctx="32k">32k</button>
          <button type="button" class="chip" data-ctx="64k">64k</button>
          <button type="button" class="chip active" data-ctx="128k">128k</button>
          <button type="button" class="chip" data-ctx="256k">256k</button>
        </div>
      </div>
      <div class="row row-3" style="margin-top:10px;">
        <div>
          <label for="ctx-input">测试上下文（支持 k 缩写）</label>
          <input id="ctx-input" value="1k,32k,128k" placeholder="1k,32k,128k" />
        </div>
        <div>
          <label for="runs-input" id="runs-label">短上下文轮数（32k 及以上 1 轮）</label>
          <input id="runs-input" type="number" min="1" max="10" value="3" />
        </div>
        <div>
          <label for="apikey-input">本地服务 API Key（仅用于本地连接）</label>
          <input id="apikey-input" type="password" placeholder="选填" />
        </div>
      </div>
      <div class="checks">
        <label>
          <input id="pro-input" type="checkbox" />
          <span>专业模式（32k 测 3 轮，更长档位 1 轮）</span>
        </label>
        <label>
          <input id="anonymous-toggle" type="checkbox" />
          <span>完全匿名（不附带本地随机匿名 client_id，不关联后续硬件升级记录）</span>
        </label>
      </div>
      </div>
    </details>
  </section>
  <!-- Step 1: Server & Model -->
  <section class="card service">
    <div class="card-title">
      <span>服务与模型</span>
      <span id="conn-badge" class="sub">检测中...</span>
    </div>

    <div id="local-bar">
      <div class="row row-1">
        <div>
          <label for="local-endpoint">本机接口地址或端口</label>
          <div class="inline">
            <input id="local-endpoint" placeholder="http://127.0.0.1:8080/v1 或端口号 8080" />
            <button id="btn-local-probe" class="btn btn-ghost" type="button" disabled>重新检测</button>
          </div>
        </div>
      </div>
    </div>

    <div id="probe-err" class="banner banner-err hidden"></div>

    <div class="row" style="margin-top:10px;">
      <div>
        <label for="model-select">已加载模型</label>
        <select id="model-select"></select>
      </div>
      <div>
        <label for="quant-input">量化格式</label>
        <div class="combo">
          <input id="quant-input" role="combobox" aria-expanded="false" aria-controls="quant-options" aria-autocomplete="list" autocomplete="off" placeholder="点击选择或直接输入，例如 Q4_K_M" />
          <div id="quant-options" class="hidden" role="listbox" aria-label="量化格式"></div>
        </div>
      </div>
    </div>
    <div class="row row-1" style="margin-top:10px;">
      <div>
        <label for="lb-model-select">天梯对应模型</label>
        <select id="lb-model-select"></select>
        <div id="lb-model-hint" class="sub hidden" style="margin-top:6px;color:#b45309;"></div>
      </div>
    </div>
  </section>

  <!-- Step 2: Hardware & Software -->
  <section class="card hardware">
    <div class="card-title">
      <span>硬件与推理</span>
      <span id="hw-hint" class="sub">本机硬件已锁定</span>
    </div>

    <!-- Local mode: strictly locked auto-detected hardware -->
    <div id="local-hw-view">
      <div class="locked-box">
        <div class="locked-head">
          <span class="badge">本机设备</span>
          <span class="sub" id="local-hw-os"></span>
        </div>
        <div class="locked-main" id="local-hw-main"><span class="spinner spinner-dark" aria-hidden="true"></span> 正在识别本机硬件...</div>
        <div class="locked-meta" id="local-hw-meta"></div>
      </div>
    </div>

    <!-- Optional supplementary fields (engine, KV cache, RAM DDR type, MTP) -->
    <div class="row" style="margin-top:12px;">
      <div>
        <label for="engine-select">推理引擎（选填）</label>
        <select id="engine-select">
          <option value="">不确定 / 跳过</option>
          <!--ENGINE_OPTIONS-->
        </select>
      </div>
      <div>
        <label for="kv-select">KV Cache 精度</label>
        <select id="kv-select">
          <option value="">不确定 / 跳过</option>
          <option value="f16">F16 / FP16（默认不量化）</option>
          <option value="bf16">BF16</option>
          <option value="fp8">FP8</option>
          <option value="int8">INT8</option>
          <option value="q8_0">Q8_0（llama.cpp 8-bit）</option>
          <option value="q4_0">Q4_0（llama.cpp 4-bit）</option>
          <option value="int4">INT4</option>
        </select>
      </div>
    </div>

    <div class="row" style="margin-top:8px;">
      <div id="ram-type-wrap">
        <label for="ram-preset">内存规格（系统无法自动读取，选填）</label>
        <select id="ram-preset">
          <option value="">不确定 / 跳过</option>
          <option value="DDR4|2">DDR4 双通道</option>
          <option value="DDR5|2">DDR5 双通道</option>
          <option value="DDR4|4">X99/X299 四通道 DDR4</option>
          <option value="DDR3|4">X99 四通道 DDR3</option>
          <option value="DDR4|8">八通道 DDR4 工作站</option>
          <option value="DDR5|8">八通道 DDR5 工作站</option>
          <option value="DDR5|12">十二通道 DDR5 服务器</option>
          <option value="Unified|">统一内存 (Mac / AI Max)</option>
        </select>
      </div>
      <div>
        <label>投机解码（MTP / DFlash2 等）<span id="mtp-required" class="hidden"> · 必选</span></label>
        <div class="chips" id="mtp-chips">
          <button type="button" class="chip active" data-val="">不确定</button>
          <button type="button" class="chip" data-val="true">开启</button>
          <button type="button" class="chip" data-val="false">关闭</button>
        </div>
      </div>
    </div>

  </section>
  </div>
  </div>
  </div>
  <details id="privacy"><summary>数据与隐私 · 默认手动发布</summary>
  <div class="trust">
    <strong>🔒 零个人数据承诺（欢迎交给你的 AI 检查源码）：</strong>
    本工具 100% 开源、纯 Python 标准库零第三方依赖，仅采集本机硬件型号、测速数值与本地随机匿名 <code>client_id</code>（可在高级设置关闭），<strong>绝不收集</strong>用户名、主机名、硬件序列号、本地路径、原始 IP 或 API Key。测速完成后可先完整审查明文 JSON，默认手动确认。开启自动发布后，后续网页测速完成即提交，可随时关闭。
  </div>
  </details>
</div>

<dialog id="upload-dialog" aria-labelledby="upload-title">
  <div class="card-title" id="upload-title">发布前核对成绩</div>
      <div class="privacy">
        硬件、模型、成绩及选填的署名和备注会公开展示。确认后将发送下方 JSON 至 {default_submit_url}
      </div>
  <div id="review-slot"></div>
  <label class="auto-pref"><input type="checkbox" id="remember-upload" autocomplete="off">
    <span>以后测速完成后自动发布成绩<br><span class="sub">本次发布成功后生效，仅适用于测速机当前系统账号和此发布地址。自动发布只带署名，不带备注。</span></span>
  </label>
      <div id="upload-msg" class="banner hidden"></div>
      <div class="actions">
        <button id="upload-cancel" class="btn btn-ghost" type="button">暂不发布</button>
        <button id="btn-upload" class="btn btn-primary" type="button">确认发布至 itbanana.com</button>
      </div>

</dialog>
<dialog id="poster-dialog" aria-labelledby="poster-title">
  <div class="card-title">
    <strong id="poster-title">成绩海报</strong>
    <select id="poster-format" aria-label="海报比例">
      <option value="wide">横版 16:9</option>
      <option value="tall">竖版 3:4</option>
    </select>
    <select id="poster-tier" aria-label="海报档位"></select>
    <button type="button" id="poster-close" class="btn btn-ghost" aria-label="关闭预览">×</button>
  </div>
  <img id="poster-image" alt="成绩海报">
  <div id="poster-note" class="sub" role="status"></div>
  <div class="actions">
    <button type="button" class="btn btn-primary hidden" id="poster-copy">复制图片</button>
    <a class="btn btn-ghost" id="poster-save" download="llm-speedtest.png">保存图片</a>
    <button type="button" class="btn btn-ghost hidden" id="poster-share">系统分享</button>
  </div>
</dialog>
<script>
const TOKEN = {json.dumps(token)};
const $ = (id) => document.getElementById(id);
// 投机解码开关对成绩影响很大、必须选开没开的引擎（来自 speedtest.py 的 ENGINES 表）
const MTP_ENGINES = __MTP_ENGINES__;
// 启动命令里带的参数（--ctx、--runs、--anonymous 等），作为页面各项的初始值
const DEFAULTS = Object.assign({{ ctx: '1k,32k,128k', ctx_tiers: [1024, 32768, 131072], runs: 3 }}, {defaults_js});

let localHw = null;
let mtpVal = '';
let lastPayload = null;
let pollTimer = null;
let runTicker = null;

// 指针和数字用同一种临界阻尼弹簧追目标：中途换目标时速度连续，不会跳，也不会冲过头
const needle = {{ at: 0, v: 0, to: 0 }}, digits = {{ at: 0, v: 0, to: 0 }};
let frame = 0, lastPaint = 0, pull = 9;
function spring(s, dt) {{
  const d = s.at - s.to, k = (s.v + pull * d) * dt, e = Math.exp(-pull * dt);
  s.v = (s.v - pull * k) * e;
  s.at = s.to + (d + k) * e;
}}
function paintDial(now) {{
  const dt = Math.min(.05, Math.max(0, (now - lastPaint) / 1000));
  lastPaint = now;
  spring(needle, dt);
  spring(digits, dt);
  const settled = Math.abs(needle.at - needle.to) < .0005 && Math.abs(digits.at - digits.to) < .05 && Math.abs(digits.v) < 1;
  if (settled || document.hidden || matchMedia('(prefers-reduced-motion: reduce)').matches) {{
    for (const s of [needle, digits]) {{ s.at = s.to; s.v = 0; }}
    frame = 0;
  }} else frame = requestAnimationFrame(paintDial);
  const turn = Math.min(1, Math.max(0, needle.at));
  $('needle').style.transform = 'rotate(' + turn * 180 + 'deg)';
  $('arc').style.strokeDashoffset = 100 * (1 - turn);
  $('speed').textContent = frame ? Math.max(0, digits.at).toFixed(1) : digits.to;
}}
function moveNeedle(speed, fraction) {{
  // 归零放慢一点，看得清指针落回去
  pull = speed === null ? 5 : 9;
  digits.to = speed ?? 0;
  needle.to = fraction;
  cancelAnimationFrame(frame);
  if (!frame) lastPaint = performance.now();
  paintDial(performance.now());
}}
let scale = 0, waiting = true;
function drawDial(value, phase, final = false) {{
  const speed = Number.isFinite(value) ? Math.max(0, value) : null;
  // Use 10, 20, 50, 100… and only expand the scale during a run.
  const base = 10 ** Math.floor(Math.log10(Math.max(10, speed)));
  const limit = [1, 2, 5, 10].map(n => base * n).find(n => n >= speed);
  // 归零时保留原来的刻度，等新数字来了再换，免得指针还没落下刻度先跳
  if (!scale || (speed !== null && (limit > scale || waiting || final))) {{
    scale = speed === null ? 100 : limit;
    let ticks = '';
    for (let i = 0; i <= 50; i++) {{
      const major = i % 10 === 0;
      const a = Math.PI * i / 50;
      ticks += `<path transform="rotate(${{i*3.6}} 200 178)" stroke="#93b4be" d="M54 178 h${{major ? 11 : 5}}"/>`;
      if (major) ticks += `<text x="${{200-180*Math.cos(a)}}" y="${{182-180*Math.sin(a)}}">${{scale*i/50}}</text>`;
    }}
    $('ticks').innerHTML = ticks;
  }}
  waiting = speed === null;
  $('dial').classList.toggle('scanning', running && waiting);
  $('dial').classList.toggle('live', running);
  $('dial').classList.toggle('finished', final);
  moveNeedle(speed, speed / scale);
  $('units').textContent = (speed === null ? '' : final ? '本档成绩 · ' : '实时速度 · ') + 'tok/s';
  $('dial-phase').textContent = phase;
}}
function showDashboard(on) {{
  $('dashboard').classList.toggle('active', on);
  $('upload-guide').classList.add('hidden');
  $('upload-open').classList.add('hidden');
  $('poster-open').classList.add('hidden');
  $('score-grid').classList.add('hidden');
}}
function startRunTicker() {{
  const btn = $('btn-run');
  const t0 = Date.now();
  btn.classList.add('is-busy');
  btn.setAttribute('aria-busy', 'true');
  const draw = () => {{
    const s = Math.floor((Date.now() - t0) / 1000);
    const el = s >= 60 ? Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0') : s + 's';
    btn.innerHTML = '<span class="spinner" aria-hidden="true"></span>测速中 · 已用 ' + el;
  }};
  clearInterval(runTicker);
  draw();
  runTicker = setInterval(draw, 1000);
}}

function stopRunTicker(label) {{
  clearInterval(runTicker);
  runTicker = null;
  const btn = $('btn-run');
  btn.classList.remove('is-busy');
  btn.removeAttribute('aria-busy');
  btn.textContent = label;
}}
let detecting = true;   // /api/init 或 /api/probe 进行中
let running = false;    // 测速进行中

// 识别硬件 / 探测服务期间锁住「开始测速」和「重新检测」，并在按钮上显示当前在做什么
function setDetecting(on, label) {{
  detecting = on;
  const btn = $('btn-run');
  $('btn-local-probe').disabled = on || running;
  if (running) return;
  if (on) {{
    btn.disabled = true;
    btn.classList.add('is-busy');
    btn.setAttribute('aria-busy', 'true');
    btn.innerHTML = '<span class="spinner" aria-hidden="true"></span>' + (label || '正在检测...');
  }} else {{
    btn.disabled = false;
    btn.classList.remove('is-busy');
    btn.removeAttribute('aria-busy');
    btn.textContent = lastPayload ? '重新测速' : '开始测速';
  }}
  updateTodo();
}}

function setRunning(on) {{
  running = on;
  $('settings').inert = on;
  $('btn-stop').classList.add('hidden');  // 后台接到任务后才显示
  $('btn-local-probe').disabled = on || detecting;
}}

async function api(path, body) {{
  const opts = body === undefined
    ? {{ method: 'GET' }}
    : {{ method: 'POST', headers: {{ 'Content-Type': 'application/json', 'X-Speedtest-Token': TOKEN }}, body: JSON.stringify(body) }};
  const res = await fetch(path, opts);
  const data = await res.json();
  if (!res.ok) throw Object.assign(new Error(data.error || ('HTTP ' + res.status)), {{ status: res.status }});
  return data;
}}

function formatHwSummary(hw) {{
  if (!hw) return {{ main: '未知硬件', meta: '' }};
  const cnt = hw.gpu_count > 1 ? ` ×${{hw.gpu_count}}` : '';
  const vram = hw.vram_gb ? ` (${{hw.vram_gb}}GB 显存)` : '';
  const main = `${{hw.hw_raw}}${{vram}}${{cnt}}`;
  const parts = [];
  if (hw.cpu_raw && hw.kind !== 'unified' && hw.cpu_raw !== hw.hw_raw) parts.push('CPU: ' + hw.cpu_raw);
  if (hw.hw_id) parts.push('ID: ' + hw.hw_id);
  if (hw.ram_gb) {{
    const rt = (hw.ram_type && hw.ram_type !== 'Unified') ? ' ' + hw.ram_type : '';
    parts.push((hw.kind === 'unified' ? '统一内存 ' : '系统内存 ') + hw.ram_gb + 'GB' + rt);
  }}
  if (hw.os) parts.push('系统: ' + hw.os);
  return {{ main, meta: parts.join(' · ') }};
}}

function renderLocalHw() {{
  if (!localHw) return;
  const s = formatHwSummary(localHw);
  $('local-hw-main').textContent = s.main;
  $('local-hw-meta').textContent = s.meta;
  $('local-hw-os').textContent = localHw.kind === 'unified' ? '统一内存设备' : '独立显卡设备';
  const sel = $('ram-preset');
  if (localHw.kind === 'unified') {{
    sel.value = 'Unified|';
    $('ram-type-wrap').classList.add('hidden');
  }} else {{
    $('ram-type-wrap').classList.remove('hidden');
    if (localHw.ram_type && !sel.value) {{
      const autoVal = localHw.ram_type + '|';
      let opt = Array.from(sel.options).find((o) => o.value === autoVal);
      if (!opt) {{
        opt = document.createElement('option');
        opt.value = autoVal;
        opt.textContent = `已自动识别：${{localHw.ram_type}}（可改选通道数）`;
        sel.insertBefore(opt, sel.options[1] || null);
      }}
      sel.value = autoVal;
    }}
  }}
}}

function setMtp(v) {{
  mtpVal = v;
  document.querySelectorAll('#mtp-chips .chip').forEach((b) => b.classList.toggle('active', b.dataset.val === v));
}}

function ensureOption(sel, value, label) {{
  if (![...sel.options].some((o) => o.value === value)) sel.appendChild(new Option(label, value));
  sel.value = value;
}}

const MODES = {{
  standard: {{ ctx: '1k,32k,128k', pro: false }},
  quick: {{ ctx: '1k', pro: false }},
  full: {{ ctx: '1k,32k,64k,128k,256k', pro: false }},
  pro: {{ ctx: '1k,32k,128k', pro: true }},
}};
let customContext = !!DEFAULTS.custom_context;
function currentMode() {{
  if (customContext) return '';
  const ctx = $('ctx-input').value.replace(/\\s/g, '').toLowerCase();
  return Object.keys(MODES).find((m) => MODES[m].ctx === ctx && MODES[m].pro === $('pro-input').checked) || '';
}}
function showMode() {{
  const mode = currentMode();
  document.querySelectorAll('#mode-chips .chip').forEach((b) => b.classList.toggle('active', b.dataset.mode === mode));
}}
function setMode(mode) {{
  customContext = false;
  const ctx = MODES[mode].ctx.split(',');
  $('ctx-input').value = MODES[mode].ctx;
  document.querySelectorAll('#ctx-chips .chip').forEach((b) => b.classList.toggle('active', ctx.includes(b.dataset.ctx)));
  if ($('pro-input').checked !== MODES[mode].pro) {{
    $('pro-input').checked = MODES[mode].pro;
    $('pro-input').onchange();
  }}
  showMode();
}}
document.querySelectorAll('#mode-chips .chip').forEach((b) => b.onclick = () => setMode(b.dataset.mode));
$('ctx-input').oninput = () => {{
  customContext = true;
  const typed = $('ctx-input').value.toLowerCase().split(/[\\s,，]+/);
  document.querySelectorAll('#ctx-chips .chip').forEach((b) => b.classList.toggle('active', typed.includes(b.dataset.ctx)));
  showMode();
}};

function applyDefaults() {{
  $('ctx-input').value = DEFAULTS.ctx;
  document.querySelectorAll('#ctx-chips .chip').forEach((b) =>
    b.classList.toggle('active', DEFAULTS.ctx_tiers.includes(parseInt(b.dataset.ctx, 10) * 1024)));
  const pro = $('pro-input'), count = $('runs-input'), label = $('runs-label');
  const standardLabel = label.textContent;
  let standardRuns = DEFAULTS.runs;
  count.value = standardRuns;
  pro.checked = !!DEFAULTS.pro;
  pro.onchange = () => {{
    if (pro.checked) standardRuns = count.value;
    count.min = pro.checked ? 5 : 1;
    count.value = pro.checked ? Math.max(5, standardRuns) : standardRuns;
    label.textContent = pro.checked ? '1k 和代码档轮数（5–10）' : standardLabel;
    showMode();
  }};
  pro.onchange();
  $('anonymous-toggle').checked = Boolean(DEFAULTS.anonymous);
  if (DEFAULTS.has_api_key) $('apikey-input').placeholder = '已通过 --api-key 提供';
  if (DEFAULTS.endpoint) $('local-endpoint').value = DEFAULTS.endpoint;
  if (DEFAULTS.engine) ensureOption($('engine-select'), DEFAULTS.engine, DEFAULTS.engine);
  if (DEFAULTS.kv_cache) ensureOption($('kv-select'), DEFAULTS.kv_cache, DEFAULTS.kv_cache.toUpperCase());
  if (DEFAULTS.mtp) setMtp(DEFAULTS.mtp);
  if (DEFAULTS.quant) $('quant-input').value = DEFAULTS.quant;
  if (DEFAULTS.ram_type || DEFAULTS.ram_channels) {{
    const ch = DEFAULTS.ram_channels || '';
    ensureOption($('ram-preset'), (DEFAULTS.ram_type || '') + '|' + ch,
      [DEFAULTS.ram_type, ch && ch + 'ch'].filter(Boolean).join(' '));
  }}
  if (DEFAULTS.nickname) $('nickname-input').value = DEFAULTS.nickname;
  if (DEFAULTS.note) $('note-input').value = DEFAULTS.note;
}}

let lbModels = [], derivedModelRe = null;  // 后者认微调版的名字，规则由 speedtest.py 下发
function setLbModels(list, notes) {{
  if (!Array.isArray(list) || !list.length) return;
  lbModels = list;
  const sel = $('lb-model-select');
  sel.innerHTML = '';
  const none = document.createElement('option'); none.value = ''; none.textContent = '不在列表中（不归入榜单）';
  sel.appendChild(none);
  for (const [id, label] of list) {{
    const o = document.createElement('option'); o.value = id; o.textContent = label + ((notes || {{}})[id] || ''); sel.appendChild(o);
  }}
}}

function applyDetectedModelId(modelId, rawName) {{
  const sel = $('lb-model-select');
  const hint = $('lb-model-hint');
  if (!lbModels.length) return;
  if (modelId && lbModels.some(([id]) => id === modelId)) {{
    sel.value = modelId;
    hint.classList.add('hidden');
  }} else {{
    sel.value = '';
    hint.textContent = '没认出「' + fileName(rawName || '?') + '」是哪个模型，选一下成绩就能进天梯图。';
    hint.classList.remove('hidden');
  }}
}}

function applyGuesses(res) {{
  // 没认出引擎但服务自报了名字：先填上，让用户核对
  if (res.engine_hint && !$('engine-select').value) {{
    engineHint = res.engine_hint;
    ensureOption($('engine-select'), engineHint, engineHint + '（服务自报的名字，请核对）');
  }}
  if (res.guessed_kv && !$('kv-select').value) {{
    const sel = $('kv-select');
    if (![...sel.options].some((o) => o.value === res.guessed_kv)) {{
      const o = document.createElement('option'); o.value = res.guessed_kv; o.textContent = res.guessed_kv.toUpperCase();
      sel.appendChild(o);
    }}
    sel.value = res.guessed_kv;
  }}
  if (res.guessed_mtp && mtpVal === '') setMtp(res.guessed_mtp);
}}

// 量化下拉建议随引擎变化；列表由脚本提供，和终端里的编号列表是同一份
let quantChoices = {{}};
const quantInput = $('quant-input'), quantList = $('quant-options');
let quantPick = -1;
// 点开时总是列出全部选项，开始打字才按内容筛选
function showQuants(filter = '') {{
  const all = quantChoices[$('engine-select').value] || quantChoices[''] || [];
  const list = all.filter((q) => q.toLowerCase().includes(filter.trim().toLowerCase()));
  quantPick = -1;
  quantList.replaceChildren(...list.map((q, i) => {{
    const o = document.createElement('div');
    o.id = 'quant-' + i;
    o.setAttribute('role', 'option');
    o.setAttribute('aria-selected', q === quantInput.value);
    o.textContent = q;
    o.onclick = () => pickQuant(q);
    return o;
  }}));
  quantList.classList.toggle('hidden', !list.length);
  quantInput.setAttribute('aria-expanded', list.length > 0);
  quantInput.removeAttribute('aria-activedescendant');
  const chosen = quantList.querySelector('[aria-selected=true]');
  if (chosen) quantList.scrollTop = chosen.offsetTop - 80;
}}
function hideQuants() {{
  quantList.classList.add('hidden');
  quantInput.setAttribute('aria-expanded', 'false');
  quantInput.removeAttribute('aria-activedescendant');
}}
function pickQuant(q) {{
  quantInput.value = q;
  hideQuants();
  updateTodo();
}}
quantList.onmousedown = (e) => e.preventDefault();  // 点选项或滚动条时不让输入框失焦
quantInput.onfocus = () => showQuants();
quantInput.onclick = () => {{ if (quantList.classList.contains('hidden')) showQuants(); }};
quantInput.oninput = () => showQuants(quantInput.value);
quantInput.onblur = hideQuants;
quantInput.onkeydown = (e) => {{
  const open = !quantList.classList.contains('hidden'), items = quantList.children;
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {{
    e.preventDefault();
    if (!open) return showQuants();
    items[quantPick]?.classList.remove('on');
    quantPick = (quantPick + (e.key === 'ArrowDown' ? 1 : quantPick < 0 ? 0 : -1) + items.length) % items.length;
    items[quantPick].classList.add('on');
    items[quantPick].scrollIntoView({{ block: 'nearest' }});
    quantInput.setAttribute('aria-activedescendant', items[quantPick].id);
  }} else if (e.key === 'Enter' && open && quantPick >= 0) {{
    e.preventDefault();
    pickQuant(items[quantPick].textContent);
  }} else if (e.key === 'Escape') hideQuants();
}};

let engineHint = '';
function setModels(models, guessedEngine, guessedQuant, detectedModelId) {{
  // 上一个服务自报的名字不带到新连上的服务
  if (engineHint && $('engine-select').value === engineHint) $('engine-select').value = '';
  engineHint = '';
  const sel = $('model-select');
  sel.innerHTML = '';
  // 完整路径太长会被截断，只显示文件名；有重名时才显示全路径
  const names = models.map(fileName), unique = new Set(names).size === names.length;
  for (const m of models) {{
    const o = document.createElement('option'); o.value = o.title = m; o.textContent = unique ? fileName(m) : m; sel.appendChild(o);
  }}
  if (guessedEngine && !$('engine-select').value) $('engine-select').value = guessedEngine;
  const quant = DEFAULTS.quant || guessedQuant;
  if (quant) $('quant-input').value = quant;
  const pinned = lbModels.some(([id]) => id === DEFAULTS.model_id);
  applyDetectedModelId(pinned ? DEFAULTS.model_id : detectedModelId, models && models[0]);
}}

async function probe(rawEndpoint) {{
  if (detecting || running) return;
  $('probe-err').classList.add('hidden');
  $('conn-badge').textContent = '连接中...';
  setDetecting(true, '正在连接推理服务并识别模型...');
  try {{
    const res = await api('/api/probe', {{ endpoint: rawEndpoint, api_key: $('apikey-input').value.trim() || null }});
    $('local-endpoint').value = connected = res.endpoint;
    planKey = '';  // 服务可能换了上下文上限
    setLbModels(res.leaderboard_models, res.leaderboard_model_notes);
    setModels(res.models, res.guessed_engine, res.guessed_quant, res.detected_model_id);
    applyGuesses(res);
    $('conn-badge').textContent = '已连接 · ' + res.models.length + ' 个模型';
  }} catch (e) {{
    $('conn-badge').textContent = '未连接';
    $('probe-err').textContent = e.message;
    $('probe-err').classList.remove('hidden');
  }} finally {{
    setDetecting(false);
  }}
}}

function showService(data) {{
  const err = $('probe-err');
  if (data.local_endpoint) {{
    $('local-endpoint').value = connected = data.local_endpoint;
    planKey = '';
    setModels(data.local_models, data.guessed_engine, data.guessed_quant, data.detected_model_id);
    applyGuesses(data);
    $('conn-badge').textContent = '已自动连上本机服务';
    err.classList.add('hidden');
    return;
  }}
  $('conn-badge').textContent = '正在等待模型启动，检测到后会自动连接（也可以填端口后点重新检测）';
  if (data.auth_endpoint) {{
    $('local-endpoint').value = data.auth_endpoint;
    $('conn-badge').textContent = '未连接';
  }}
  err.textContent = data.endpoint_error || '';
  err.classList.toggle('hidden', !data.endpoint_error);
  clearTimeout(scanTimer);
  scanTimer = setTimeout(scan, SCAN_MS);
}}

// 还没连上时在后台反复扫描，模型一启动就自动连接；用户自己填了地址就不再打扰
const SCAN_MS = 5000;
let scanTimer = null;
async function scan(manual) {{
  const typed = () => {{ const v = $('local-endpoint').value.trim(); return v && v !== DEFAULTS.endpoint; }};
  const busy = () => running || typed() || (!manual && (connected || detecting));
  const again = () => {{ clearTimeout(scanTimer); if (!connected) scanTimer = setTimeout(scan, SCAN_MS); }};
  if (busy() || (!manual && document.hidden)) return again();
  if (manual) {{ connected = null; setDetecting(true, '正在检测...'); }}
  try {{
    const data = await api('/api/scan', {{ api_key: $('apikey-input').value.trim() || null }});
    if (busy()) return again();
    showService(data);
    updateTodo();
  }} catch {{ again(); }}
  finally {{ if (manual) setDetecting(false); }}
}}

// 启动模型时网页常被挡在后面，切回来就马上查一次
document.addEventListener('visibilitychange', () => {{ if (!document.hidden && scanTimer && !connected) scan(); }});

async function init() {{
  setDetecting(true, '正在识别本机硬件与推理服务...');
  try {{
    const data = await api('/api/init');
    setAutoUpload(data.auto_upload);
    quantChoices = data.quant_choices || {{}};
    setLbModels(data.leaderboard_models, data.leaderboard_model_notes);
    if (data.derived_model_pattern) derivedModelRe = new RegExp(data.derived_model_pattern, 'i');
    localHw = data.local_hw;
    renderLocalHw();
    $('hw-hint').textContent = '本机硬件已锁定';
    savedNick = data.saved_nickname || '';
    showService(data);
  }} catch (e) {{
    $('conn-badge').textContent = '初始化失败：' + e.message;
    if (!localHw) $('local-hw-main').textContent = '硬件识别失败，请刷新页面重试';
  }} finally {{
    setDetecting(false);
  }}
}}

$('btn-local-probe').onclick = () => {{
  const raw = $('local-endpoint').value.trim();
  if (raw) probe(raw); else if (!detecting) scan(true);
}};
document.querySelectorAll('#mtp-chips .chip').forEach((b) => b.onclick = () => setMtp(b.dataset.val));

function syncCtxFromChips() {{
  const picked = Array.from(document.querySelectorAll('#ctx-chips .chip.active')).map((b) => b.dataset.ctx);
  if (picked.length) $('ctx-input').value = picked.join(',');
}}
// 隐私说明在页面最底部，展开后滚过去，否则内容在屏幕外看不到
$('privacy').addEventListener('toggle', () => {{
  if ($('privacy').open) $('privacy').scrollIntoView({{ block: 'nearest' }});
}});
// 电脑端的高级设置是浮层：点外面或按 Esc 收起；手机上是普通折叠区，不自动收起
const floatingAdvanced = () => $('advanced').open && matchMedia('(min-width:861px)').matches;
document.addEventListener('click', (e) => {{
  if (floatingAdvanced() && !$('advanced').contains(e.target)) $('advanced').open = false;
}});
document.addEventListener('keydown', (e) => {{
  if (e.key === 'Escape' && floatingAdvanced()) {{
    $('advanced').open = false;
    $('advanced').querySelector('summary').focus();
  }}
}});
document.querySelectorAll('#ctx-chips .chip').forEach((b) => {{
  b.onclick = () => {{
    const active = document.querySelectorAll('#ctx-chips .chip.active');
    if (b.classList.contains('active') && active.length <= 1) return;
    b.classList.toggle('active');
    customContext = true;
    syncCtxFromChips();
    showMode();
  }};
}});

$('model-select').onchange = async () => {{
  const m = $('model-select').value;
  try {{
    const res = await api('/api/infer-model', {{ model: m, endpoint: $('local-endpoint').value.trim() || null, api_key: $('apikey-input').value.trim() || null }});
    applyDetectedModelId(res.model_id, m);
    if (res.quant) $('quant-input').value = res.quant;
    if (res.engine && !$('engine-select').value) $('engine-select').value = res.engine;
    updateTodo();
  }} catch {{}}
}};

// 还缺哪些参数，直接列在开始按钮上方，点一下跳过去填
function missingItems() {{
  if (!$('local-endpoint').value.trim() || !$('model-select').value)
    return [{{ id: 'local-endpoint', must: true, text: '先启动模型，启动后会自动连接' }}];
  const items = [], engine = $('engine-select').value;
  if (MTP_ENGINES.includes(engine) && mtpVal === '')
    items.push({{ id: 'mtp-chips', must: true, text: '选择投机解码是否开启（对速度影响很大）' }});
  if (!$('quant-input').value.trim())
    items.push({{ id: 'quant-input', text: '填写量化格式，别人才知道测的是哪种' }});
  if (lbModels.length && !$('lb-model-select').value)
    items.push({{ id: 'lb-model-select', text: '选择天梯模型，成绩才能进榜' }});
  return items;
}}
function goToField(id) {{
  const el = $(id), box = el.closest('.row > div') || el;
  (el.matches('input,select') ? el : el.querySelector('button')).focus({{ preventScroll: true }});
  box.scrollIntoView({{ block: 'center', behavior: 'smooth' }});
  box.classList.remove('attention');
  void box.offsetWidth;  // 重新触发高亮动画
  box.classList.add('attention');
}}
let startAnyway = false, missingKey = '';
function updateTodo() {{
  if (running) return;
  const missing = detecting ? [] : missingItems();
  const key = missing.map((m) => m.id).join();
  if (key !== missingKey) {{
    missingKey = key;
    if (startAnyway) $('btn-run').textContent = lastPayload ? '重新测速' : '开始测速';
    startAnyway = false;
    $('todo').replaceChildren(missing.some((m) => m.must) ? '开始前需要：' : '建议补充：', ...missing.map((m) => {{
      const b = document.createElement('button');
      b.type = 'button';
      b.textContent = m.text;
      b.onclick = () => goToField(m.id);
      return b;
    }}));
  }}
  $('todo').classList.toggle('hidden', !missing.length);
  $('mtp-required').classList.toggle('hidden', !MTP_ENGINES.includes($('engine-select').value));
  const model = $('model-select').value, board = $('lb-model-select');
  if (board.value) $('lb-model-hint').classList.add('hidden');
  refreshPlan();
  if ($('dashboard').classList.contains('active')) return;  // 测过之后保留成绩，不跟着参数变
  $('dial-label').textContent = '当前模型';
  $('tested-model').textContent = board.value ? board.selectedOptions[0].textContent : model ? fileName(model) : '—';
  drawDial(null, detecting ? '正在检测' : model ? '准备就绪' : '等待连接推理服务');
}}
// 选好测速方式就列出要测的几项；档位规则由后台统一计算
let connected = null, planKey = '', plan = {{ plan: [], runs: [] }};
async function refreshPlan() {{
  if (detecting && planKey) return;
  const body = {{
    endpoint: connected, api_key: $('apikey-input').value.trim() || null,
    ctx: $('ctx-input').value.trim() || DEFAULTS.ctx, pro: $('pro-input').checked,
    runs: Number($('runs-input').value) || DEFAULTS.runs,
    quick: currentMode() === 'quick', adaptive: currentMode() !== '',
  }};
  const key = JSON.stringify(body);
  if (key === planKey) return;
  planKey = key;
  try {{
    const next = await api('/api/plan', body);
    if (key !== planKey) return;
    plan = next;
    if (!running) previewPlan();
  }} catch {{}}  // 自定义档位还没输完：保留上一次的列表
}}
function previewPlan() {{
  // 已有成绩时换了测速方式：成绩表里有同样的数字，这里让位给新的测试项
  if (lastPayload && !$('tier-table-wrap').classList.contains('hidden')) $('score-grid').classList.add('hidden');
  renderProgress({{ plan: plan.plan, counts: plan.runs, done: [], failed: [] }}, false);
}}
for (const type of ['input', 'change', 'click']) $('settings').addEventListener(type, updateTodo);

$('btn-run').onclick = async () => {{
  if (detecting || running) return;
  const ep = $('local-endpoint').value.trim();
  const model = $('model-select').value;
  const missing = missingItems();
  const next = missing.find((m) => m.must) || (startAnyway ? null : missing[0]);
  if (next) {{
    // 选填项只提醒一次：带到该填的地方，再点一次就直接开始
    if (!next.must) {{
      startAnyway = true;
      $('btn-run').textContent = '先不填，直接开始';
    }}
    goToField(next.id);
    return;
  }}

  const [ramType, ramCh] = ($('ram-preset').value || '|').split('|');
  const body = {{
    endpoint: ep,
    api_key: $('apikey-input').value.trim() || null,
    model,
    model_id: $('lb-model-select').value || null,
    quant: $('quant-input').value.trim() || null,
    engine: $('engine-select').value || null,
    kv_cache: $('kv-select').value || null,
    mtp: mtpVal === '' ? null : mtpVal === 'true',
    ctx: $('ctx-input').value.trim() || DEFAULTS.ctx,
    pro: $('pro-input').checked,
    quick: currentMode() === 'quick',
    adaptive: currentMode() !== '',
    runs: Number($('runs-input').value) || DEFAULTS.runs,
    ram_type: ramType || null,
    ram_channels: ramCh ? Number(ramCh) : null,
    anonymous: Boolean($('anonymous-toggle').checked),
  }};

  setRunning(true);
  $('btn-run').disabled = true;
  startRunTicker();
  $('auto-feedback').classList.add('hidden');
  $('result-box').classList.add('hidden');
  $('upload-msg').classList.add('hidden');
  $('run-log').textContent = '正在预热并执行测速，请稍候，进度会实时显示在这里...';
  $('celeb-box').classList.add('hidden');
  $('tested-model').textContent = fileName(model);
  $('logs').classList.remove('hidden');
  $('logs').open = false;
  $('todo').classList.add('hidden');
  lastPayload = null;
  showDashboard(true);
  $('dial-label').textContent = '正在测速';
  $('echo-note').classList.add('hidden');
  drawDial(null, '正在预热模型');
  renderProgress({{ plan: plan.plan, done: [], failed: [] }}, true);
  $('dial').scrollIntoView({{ block: 'nearest', behavior: 'smooth' }});

  try {{
    await api('/api/start', body);
    clearInterval(pollTimer);
    pollTimer = setInterval(pollStatus, 400);
    $('btn-stop').disabled = false;
    $('btn-stop').textContent = '停止测速';
    $('btn-stop').classList.remove('hidden');
  }} catch (e) {{
    $('logs').open = true;
    showDashboard(false);
    $('run-log').textContent = '启动失败：' + e.message;
    setRunning(false);
    $('btn-run').disabled = false;
    stopRunTicker('开始测速');
    updateTodo();
    previewPlan();
    drawDial(null, '启动失败');
  }}
}};
$('btn-stop').onclick = async () => {{
  $('btn-stop').disabled = true;
  $('btn-stop').textContent = '正在停止…';
  try {{ await api('/api/stop', {{}}); }}
  catch (e) {{
    feedback(e.message);
    $('btn-stop').disabled = false;
    $('btn-stop').textContent = '停止测速';
  }}
}};

// 读题阶段服务端不报进度，只放滑动动画；已完成的轮次和正在生成的内容才会填满进度条
function renderProgress(p, running) {{
  const box = $('progress-box');
  if (!p?.plan?.length) {{
    if (!running) box.classList.add('hidden');
    return;  // 预热阶段后台还没定下档位，先留着预览
  }}
  const cur = p.current ?? -1;
  if (running && cur >= 0) {{
    const generating = p.phase === 'generate';
    drawDial(generating ? p.live_tps : null, p.plan[cur] + ' · ' + (generating ? '生成中' : '读题中'));
  }}
  box.replaceChildren(...p.plan.map((label, i) => {{
    const done = p.done.includes(i), failed = p.failed.includes(i);
    const active = running && !done && !failed && i === cur;
    const row = document.createElement('div'), name = document.createElement('strong');
    const track = document.createElement('div'), fill = document.createElement('div'), text = document.createElement('span');
    row.className = 'p-row' + (done || active ? '' : ' wait');
    track.className = 'p-track';
    fill.className = 'p-fill';
    fill.style.width = (done ? 100 : active ? Math.min(99, Math.round(p.frac * 100)) : 0) + '%';
    track.append(fill);
    name.textContent = label;
    if (done) text.textContent = '✓ 完成';
    else if (failed) text.textContent = '未通过';
    else if (active) {{
      text.textContent = (p.phase === 'read' ? '读题中' : '生成中') + ' · ' + p.run + '/' + p.runs;
      if (p.phase === 'read') {{
        const read = document.createElement('div');
        read.className = 'p-read';
        track.append(read);
      }}
    }} else if (p.counts) text.textContent = p.counts[i] + ' 轮';
    else text.textContent = running && i > cur ? '等待中' : '未测';
    row.append(name, track, text);
    return row;
  }}));
  box.classList.remove('hidden');
}}

let answering = false, polling = false;
async function pollStatus() {{
  if (answering || polling || !running) return;
  polling = true;
  try {{
    const st = await api('/api/status');
    if (autoUpload && st.auto_upload === false) autoUploadRevoked();
    if (st.ask && !answering) {{
      answering = true;
      try {{
        const go = confirm(st.ask.label + ' 这一档读题比较久，继续测吗？\\n\\n点「确定」继续测，点「取消」不测了，直接看成绩。');
        await api('/api/answer', {{ go }});
      }} finally {{ answering = false; }}
      return;
    }}
    renderProgress(st.progress, st.state === 'running');
    const log = $('run-log');
    const atEnd = log.scrollHeight - log.scrollTop <= log.clientHeight + 8;
    if (st.logs?.length) log.textContent = st.logs.join('\\n');
    if (atEnd) log.scrollTop = log.scrollHeight;
    if (st.state === 'done') {{
      clearInterval(pollTimer);
      setRunning(false);
      $('btn-run').disabled = false;
      stopRunTicker('重新测速');
      lastPayload = st.payload;
      renderResult(st.payload, st.progress?.result_targets);
      renderFailed(st.progress);
      if (st.stopped) feedback(autoUpload ? '已停止测速，只保留测完的档位，没有自动发布。' : '已停止测速，只保留测完的档位。');
      else if (autoUpload) await submitResult(true);
    }} else if (st.state === 'stopped') {{
      clearInterval(pollTimer);
      setRunning(false);
      $('btn-run').disabled = false;
      stopRunTicker('开始测速');
      showDashboard(false);
      updateTodo();
      previewPlan();
      drawDial(null, '已停止');
    }} else if (st.state === 'error') {{
      clearInterval(pollTimer);
      setRunning(false);
      $('btn-run').disabled = false;
      stopRunTicker('重新测速');
      drawDial(null, '测速中断');
      $('logs').open = true;
      $('run-log').textContent = (st.logs || []).join('\\n') + '\\n错误：' + st.error;
      log.scrollTop = log.scrollHeight;
    }}
  }} catch {{}} finally {{ polling = false; }}
}}

function syncPublicMetaToPayload() {{
  if (!lastPayload) return;
  const nick = $('nickname-input').value.trim().slice(0, 20);
  const note = $('note-input').value.trim().slice(0, 120);
  if (nick) lastPayload.nickname = nick;
  else delete lastPayload.nickname;
  if (note) lastPayload.note = note;
  else delete lastPayload.note;
  $('json-preview').textContent = JSON.stringify(lastPayload, null, 2);
}}

$('nickname-input').oninput = syncPublicMetaToPayload;
// 每次启动端口都不同，浏览器存储带不到下一次，所以交给脚本存到本机
let savedNick = '';
$('nickname-input').onchange = () => {{
  savedNick = $('nickname-input').value.trim().slice(0, 20);
  api('/api/nickname', {{ nickname: savedNick }}).catch(() => {{}});
}};
$('note-input').oninput = syncPublicMetaToPayload;

function fmtSrc(s) {{
  return s === 'timings' ? '服务端精确计时' : '客户端流式计时';
}}

// 有的服务用模型文件的完整路径当模型名，只显示最后一段，避免截图带出用户名
function fileName(name) {{
  return String(name).split(/[\\\\/]/).filter(Boolean).pop() || String(name);
}}

const resultTargets = new WeakMap();
function echoTag(r) {{
  return r.echo_skipped ? ' · 已跳过抄题' : r.thinking_off ? ' · 已关思考' : '';
}}
function tierName(r) {{
  if (r.workload === 'code') return '代码';
  const target = resultTargets.get(r);
  const tokens = target || Number(r.ctx_prompt);
  if (tokens % 1024 === 0) return (tokens / 1024) + 'k';
  if (!target) {{
    for (const k of [1, 32, 64, 128, 256]) {{
      if (Math.abs(tokens - k*1024) <= k*1024*0.10) return k + 'k';
    }}
  }}
  return tokens.toLocaleString('en-US') + ' tokens';
}}

// Draw only public display fields, never a screenshot of the page or the payload.
function drawPoster(payload, r) {{
  const canvas = document.createElement('canvas');
  const wide = $('poster-format').value === 'wide';
  canvas.width = wide ? 1600 : 1080;
  canvas.height = wide ? 900 : 1440;
  const c = canvas.getContext('2d');
  const mint = '#76ffda', white = '#f6fcff', soft = '#acc9d5';
  const bg = c.createRadialGradient(530,880,30,530,880,930);
  bg.addColorStop(0,'#104a50');
  bg.addColorStop(1,'#081425');
  c.fillStyle = bg;
  c.fillRect(0,0,canvas.width,canvas.height);
  function text(value,x,y,size,color=white,weight=600,align='center',max=920) {{
    let str = String(value);
    c.fillStyle = color;
    c.textAlign = align;
    c.font = weight+' '+size+'px -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif';
    if (c.measureText(str).width > max*1.35) {{
      const chars = Array.from(str).slice(0,100);
      while (chars.length && c.measureText(chars.join('')+'…').width > max*1.35) chars.pop();
      str = chars.join('')+'…';
    }}
    c.fillText(str,x,y,max);
  }}
  function line(x,y,x2,y2,color,width=2) {{
    c.beginPath(); c.moveTo(x,y); c.lineTo(x2,y2);
    c.strokeStyle=color; c.lineWidth=width; c.stroke();
  }}
  const hw = payload.hardware || {{}}, mdl = payload.model || {{}};
  const known = lbModels.find(([id]) => id === mdl.model_id);
  // 微调版写它自己的名字，不写成底座
  const derived = derivedModelRe && String(mdl.model_raw || '').match(derivedModelRe);
  const name = derived ? derived[0] : known ? known[1] : fileName(mdl.model_raw || $('tested-model').textContent);
  text('///  LLM SPEEDTEST',72,94,34,mint,800,'left');
  text('本地实测',canvas.width-72,94,30,soft,600,'right');
  line(72,138,canvas.width-72,138,'#30505e');
  if (!wide) text(name,540,242,72,white,750);
  const device = [hw.hw_raw,hw.gpu_count>1 ? '× '+hw.gpu_count : '',hw.ram_gb ? hw.ram_gb+' GB' : '',mdl.quant].filter(Boolean);
  if (wide) {{
    text(name,848,286,56,white,750,'left',680);
    text(device.join(' · '),848,353,29,soft,500,'left',680);
  }} else text(device.join(' · '),540,306,32,soft,500);
  const speed = r.tg_tps;
  const base = 10 ** Math.floor(Math.log10(Math.max(10,speed)));
  const scale = [1,2,5,10].map(n=>base*n).find(n=>n>=speed);
  const angle = Math.PI*(1+speed/scale);
  c.save();
  if (wide) {{ c.translate(427,555); c.scale(.83,.83); }}
  else c.translate(540,824);
  const gradient = c.createLinearGradient(-400,0,400,0);
  gradient.addColorStop(0,'#3ebaff'); gradient.addColorStop(1,mint);
  function arc(end,color) {{
    c.beginPath(); c.arc(0,0,397,Math.PI,end);
    c.lineWidth=22; c.lineCap='round'; c.strokeStyle=color; c.stroke();
  }}
  arc(2*Math.PI,'#264556');
  c.shadowBlur=30; c.shadowColor='#40ebcf99';
  arc(angle,gradient);
  c.shadowBlur=0;
  for(let i=0;i<=50;i++) {{
    const a=Math.PI*(1+i/50), x=Math.cos(a), y=Math.sin(a);
    const major=i%10===0, d=major?334:350;
    line(363*x,363*y,d*x,d*y,major?white:soft,major?5:2);
    if(major) text(scale*i/50,442*x,442*y+10,28,soft);
  }}
  c.rotate(angle);
  c.beginPath(); c.moveTo(385,0); c.lineTo(-12,-16); c.lineTo(-12,16); c.closePath();
  c.fillStyle=mint; c.fill();
  line(0,0,372,0,white,4);
  c.beginPath(); c.arc(0,0,28,0,2*Math.PI); c.fillStyle='#10283b'; c.fill();
  c.strokeStyle=mint; c.lineWidth=7; c.stroke();
  c.restore();
  if (wide) {{
    text(speed,427,702,122,white,800,'center',690);
    text(tierName(r)+' · 生成速度'+echoTag(r)+'  /  tok/s',427,767,32,mint);
    line(848,437,1528,437,'#436370');
    line(848,660,1528,660,'#436370');
    text(r.pp_tps || '—',848,552,65,white,750,'left',308);
    text(r.ttft_ms || '—',1210,552,65,white,750,'left',308);
    text('读题速度'+'  /  tok/s',848,610,26,soft,500,'left',320);
    text('首字延迟'+'  /  ms',1210,610,26,soft,500,'left',320);
    text('itbanana.com/llm-speed',848,765,30,mint,600,'left');
    return canvas;
  }}
  text(speed,540,1000,143,white,800);
  text(tierName(r)+' · 生成速度'+echoTag(r)+'  /  tok/s',540,1064,35,mint);
  line(72,1115,1008,1115,'#42616b');
  line(540,1160,540,1275,'#42616b');
  text(r.pp_tps || '—',300,1218,64,white,700,'center',420);
  text(r.ttft_ms || '—',780,1218,64,white,700,'center',420);
  text('读题速度'+'  /  tok/s',300,1273,29,soft);
  text('首字延迟'+'  /  ms',780,1273,29,soft);
  text('itbanana.com/llm-speed',540,1380,32,mint,600);
  return canvas;
}}

let posterCanvas, posterFile, posterVersion = 0;
function clearPoster() {{
  posterVersion++;
  posterFile = posterCanvas = null;
  $('poster-copy').classList.add('hidden');
  $('poster-image').removeAttribute('src');
  $('poster-save').removeAttribute('href');
  $('poster-save').classList.add('hidden');
  $('poster-share').classList.add('hidden');
}}
function previewPoster() {{
  clearPoster();
  const version = posterVersion;
  $('poster-dialog').classList.toggle('wide', $('poster-format').value === 'wide');
  const index = $('poster-tier').selectedIndex;
  $('poster-note').textContent = '仅在浏览器生成，请检查图片后再分享。';
  try {{
    const canvas = drawPoster(lastPayload,lastPayload.results[index]);
    posterCanvas = canvas;
    $('poster-copy').classList.toggle('hidden', !(navigator.clipboard?.write && window.ClipboardItem));
    $('poster-image').src = $('poster-save').href = canvas.toDataURL('image/png');
    $('poster-save').download = 'llm-speedtest-'+(index+1)+'-'+canvas.width+'x'+canvas.height+'.png';
    $('poster-save').classList.remove('hidden');
    if (navigator.share && navigator.canShare && window.File) {{
      canvas.toBlob(blob => {{
        if (version !== posterVersion || !blob) return;
        posterFile = new File([blob],$('poster-save').download,{{type:'image/png'}});
        $('poster-share').classList.toggle('hidden',!navigator.canShare({{files:[posterFile]}}));
      }},'image/png');
    }}
  }} catch {{
    $('poster-note').textContent = '生成图片失败，请重试。';
  }}
}}
$('poster-open').onclick = () => {{
  if (!lastPayload || running) return;
  $('poster-tier').replaceChildren(...lastPayload.results.map((r,i)=>new Option(tierName(r),i)));
  $('poster-dialog').showModal();
  previewPoster();
}};
$('poster-format').onchange = $('poster-tier').onchange = previewPoster;
$('poster-copy').onclick = async () => {{
  const version = posterVersion;
  try {{
    const png = new Promise((resolve,reject) => posterCanvas.toBlob(b => b ? resolve(b) : reject(), 'image/png'));
    await navigator.clipboard.write([new ClipboardItem({{'image/png':png}})]);
    if (version === posterVersion) $('poster-note').textContent = '图片已复制，可直接粘贴到聊天窗口。';
  }} catch {{
    if (version === posterVersion) $('poster-note').textContent = '无法复制，请右键复制图片或下载。';
  }}
}};
$('poster-close').onclick = () => $('poster-dialog').close();
$('poster-dialog').onclose = clearPoster;
$('poster-share').onclick = async () => {{
  try {{ await navigator.share({{files:[posterFile]}}); }}
  catch(e) {{ if(e.name !== 'AbortError') $('poster-note').textContent = '分享失败，请保存图片后分享。'; }}
}};

// 测完后进度条会收起，未通过的档位要在成绩上方单独说明
function renderFailed(p) {{
  const failed = p ? p.failed.map(i => p.plan[i]) : [];
  $('failed-note').textContent = failed.length ? failed.join('、') + ' 未通过，没有计入成绩。原因见上方「运行日志」。' : '';
  $('failed-note').classList.toggle('hidden', !failed.length);
}}

function renderResult(p, targets = []) {{
  p.results.forEach((result, i) => {{
    if (targets[i]) resultTargets.set(result, targets[i]);
  }});
  const r = p.results[0];
  if (savedNick && !$('nickname-input').value && !$('anonymous-toggle').checked) $('nickname-input').value = savedNick;
  $('metadata').open = Boolean($('nickname-input').value || $('note-input').value);
  showDashboard(true);
  $('dial-label').textContent = '测速成绩';
  $('poster-open').classList.remove('hidden');
  const tier = tierName(r);
  drawDial(r.tg_tps, tier + ' · 生成速度' + echoTag(r), true);
  $('score-grid').classList.remove('hidden');
  $('score-grid').innerHTML = `
    <div class="metric"><div class="k">读题速度</div><div class="v">${{r.pp_tps || '—'}} <span>tok/s</span></div><small>${{tier}}</small></div>
    <div class="metric"><div class="k">首字延迟</div><div class="v">${{r.ttft_ms || '—'}} <span>ms</span></div><small>${{fmtSrc(r.source)}}</small></div>
  `;
  const pro = p.results.some((x) => x.mode === 'pro');
  if (p.results.length > 1 || pro) {{
    const rows = p.results.map((x) => `
      <tr>
        <td title="${{x.ctx_prompt}} tokens"><strong>${{tierName(x)}}</strong>${{echoTag(x)}}</td>
        <td class="num">${{x.tg_tps}} tok/s</td>
        <td>${{x.pp_tps || '-'}} tok/s</td>
        <td>${{x.ttft_ms || '-'}} ms</td>
        <td>${{x.runs}} 轮（${{fmtSrc(x.source)}}）</td>
        ${{!pro ? '' : `<td><b>${{['S','A','B','C','N/A'].includes(x.confidence) ? x.confidence : '—'}}</b> (${{Number(x.sample_count ?? x.runs)}}/${{Number(x.sample_total ?? x.runs)}})<br>${{['tg_tps','pp_tps','ttft_ms'].map(k => x.cv_pct?.[k] == null ? '—' : Number(x.cv_pct[k]).toFixed(2)+'%').join(' · ')}}</td>`}}
      </tr>
    `).join('');
    $('tier-table-wrap').innerHTML = `
      <table class="tier-table">
        <thead><tr><th>上下文档位</th><th>生成速度 (TG)</th><th>读题速度 (PP)</th><th>首字延迟</th><th>采样</th>${{pro ? '<th>可信度 / 波动率<br>TG · PP · TTFT</th>' : ''}}</tr></thead>
        <tbody>${{rows}}</tbody>
      </table>
    `;
    $('tier-table-wrap').classList.remove('hidden');
  }} else {{
    $('tier-table-wrap').classList.add('hidden');
  }}
  const notes = [
    ['echo_skipped', '这个速度可以放心参考。测速时模型开着思考，它先把题目原样抄了一遍。照抄特别快，算进去成绩会虚高，所以抄的那段不计，只算它自己写内容的速度。'],
    ['thinking_off', '这条成绩是关掉模型的“思考”后测的。很多模型回答前会先思考一段。这次开着思考测时，模型一直在照抄题目，速度虚高、不能用，测速工具就自动关掉思考重测了一次。你平时开着思考用，速度可能和这里略有不同。'],
  ].map(([key, note]) => [p.results.filter((x) => x[key]).map(tierName), note]).filter(([tiers]) => tiers.length);
  $('echo-note').classList.toggle('hidden', !notes.length);
  $('echo-note').textContent = notes.map(([tiers, note]) => '[' + tiers.join(' / ') + '] ' + note).join('\\n');
  syncPublicMetaToPayload();
  $('logs').open = false;
  $('review').open = true;  // 承诺过发布前展示完整明文 JSON
  $('progress-box').classList.add('hidden');
  $('result-box').classList.remove('hidden');
  document.querySelector('.bench').scrollIntoView({{ block: 'start', behavior: 'smooth' }});
  $('upload-open').classList.toggle('hidden', Boolean(DEFAULTS.dry_run));
  $('upload-guide').classList.toggle('hidden', Boolean(DEFAULTS.dry_run));
  $('upload-open').disabled = false;
  $('upload-open').textContent = '和同款硬件比一比';
  $('btn-upload').disabled = Boolean(DEFAULTS.dry_run);
  $('btn-upload').textContent = DEFAULTS.dry_run ? '仅测速模式（--dry-run），不发布' : '确认发布至 itbanana.com';
}}

$('btn-copy').onclick = () => {{
  if (!lastPayload) return;
  navigator.clipboard?.writeText(JSON.stringify(lastPayload, null, 2));
  $('btn-copy').textContent = '已复制';
  setTimeout(() => {{ $('btn-copy').textContent = '复制 JSON'; }}, 1500);
}};

// 测速次数、人数暂不展示，开关是 speedtest.py 的 SHOW_COMMUNITY_COUNTS
const SHOW_COUNTS = DEFAULTS.show_counts === true;
const ofTotal = (n) => SHOW_COUNTS ? ' / ' + n : '';
let autoUpload = false;
function setAutoUpload(enabled) {{
  autoUpload = enabled === true && !DEFAULTS.dry_run;
  $('auto-status').classList.toggle('hidden', !autoUpload);
  $('remember-upload').checked = autoUpload;
  $('remember-upload').parentElement.classList.toggle('hidden', autoUpload);
}}
function feedback(message) {{
  $('auto-feedback').textContent = message;
  $('auto-feedback').classList.remove('hidden');
}}
// 在另一个窗口关掉了自动发布
function autoUploadRevoked() {{
  setAutoUpload(false);
  feedback('自动发布已关闭，成绩需要手动发布。');
}}
$('auto-off').onclick = async () => {{
  $('auto-off').disabled = true;
  setAutoUpload(false);
  try {{ await api('/api/auto-upload/off', {{}}); }}
  catch (e) {{ setAutoUpload(true); feedback(e.message); }}
  finally {{ $('auto-off').disabled = false; }}
}};
const uploadDialog = $('upload-dialog');
$('upload-open').onclick = () => {{
  if (!lastPayload || running || DEFAULTS.dry_run) return;
  $('remember-upload').checked = autoUpload;
  $('review-slot').append($('review-fields'));
  $('review').open = true;
  uploadDialog.showModal();
  uploadDialog.scrollTop = 0;
}};
$('upload-cancel').onclick = () => uploadDialog.close();
uploadDialog.oncancel = e => {{ if ($('upload-cancel').disabled) e.preventDefault(); }};
uploadDialog.onclose = () => {{ if (!uploadDialog.open) $('review-home').append($('review-fields')); }};

$('btn-upload').onclick = () => submitResult(false);
async function submitResult(automatic) {{
  if (!lastPayload || (automatic ? !autoUpload : !uploadDialog.open) || DEFAULTS.dry_run || $('btn-upload').disabled) return;
  const remember = !automatic && !autoUpload && $('remember-upload').checked;
  // 备注说的是某一次的调法，自动发布不沿用；没发出去就放回输入框，方便手动重试
  const heldNote = automatic ? $('note-input').value : '';
  function setNote(text) {{ $('note-input').value = text; syncPublicMetaToPayload(); }}
  if (heldNote) setNote('');
  $('remember-upload').disabled = true;
  $('upload-open').disabled = true;
  $('upload-open').textContent = '正在发布…';
  $('upload-guide').classList.add('hidden');
  $('auto-feedback').classList.add('hidden');
  $('upload-cancel').disabled = true;
  $('review-fields').inert = true;
  $('btn-upload').disabled = true;
  $('btn-run').disabled = true;
  $('btn-upload').textContent = '正在发布…';
  $('upload-msg').classList.add('hidden');
  $('celeb-box').classList.add('hidden');
  let submitted = false;
  try {{
    const res = await api('/api/upload', {{ payload: lastPayload, automatic, remember }});
    submitted = true;
    if (remember) {{
      setAutoUpload(res.auto_upload_saved);
      if (!autoUpload) feedback('成绩已提交，但未能保存自动发布设置。');
    }}
    const resp = res.response || {{}};
    const ranking = resp.ranking || null;
    const firstRes = (resp.results && resp.results[0]) || {{}};
    const recId = resp.record_id || firstRes.id || null;
    const r0 = (lastPayload.results && lastPayload.results[0]) || {{}};
    const verLabel = '🔒 本机实采';
    // 网站根地址：英文页面由 _EN_PAIRS 换成 /en/，成绩链接打开英文版天梯图（服务端返回的 ladder_url 也一起换）
    const SITE = 'https://itbanana.com/';
    const pageUrl = (ranking && ranking.ladder_url
      ? ranking.ladder_url
      : (recId
        ? `https://itbanana.com/llm-speed?highlight=${{recId}}`
        : 'https://itbanana.com/llm-speed')).replace('https://itbanana.com/', SITE);

    // 名次、中位和最高速度已在卡片里用大数字显示，下面的小字不再重复
    const inGrid = !res.board_notice && !ranking?.unlisted_hw && !ranking?.low_quant;
    let extraLine = '';
    let bestRecId = null;
    let celebTitle = ranking ? '🏆 恭喜！你已登上速度天梯图' : '📮 实测已提交，成绩收到啦！';
    if (ranking && ranking.low_quant) {{
      // 1-bit 极限量化：单独分区排名，不计入主榜 / 同配置排名
      celebTitle = '🧪 已收录！1-bit 极限量化成绩单独排名，不计入主榜';
      extraLine = (ranking.low_rank != null && ranking.low_total != null)
        ? `1-bit 极限量化分区排名第 ${{ranking.low_rank}}${{ofTotal(ranking.low_total)}} 名（2-bit 及以上才计入主榜和同配置排名）`
        : '已收录到「1-bit 极限量化」分区（2-bit 及以上才计入主榜和同配置排名）';
    }} else if (ranking) {{
      const sameHwRank = ranking.same_hw_rank;
      const sameHwTotal = ranking.same_hw_total;
      const sameModelRank = ranking.same_model_rank ?? ranking.overall_rank;
      const sameModelTotal = ranking.same_model_total ?? ranking.overall_total;
      const gap = Number(ranking.gap_to_first || 0);
      const isSoleHw = sameHwTotal != null && sameHwTotal <= 1;
      // 新版后端按「个人最佳」排名并返回 is_personal_best；旧版仅靠第 1 名时的 gap 判断
      const newApi = Object.prototype.hasOwnProperty.call(ranking, 'is_personal_best');
      let isPb = true;
      let belowPb = 0;
      let bestTg = null;
      if (newApi) {{
        isPb = !!ranking.is_personal_best;
        bestTg = ranking.personal_best_tg ?? ranking.personal_best ?? null;
        let vsPb = ranking.vs_personal_best;
        if (vsPb == null && bestTg != null && ranking.submitted_tg != null) vsPb = Number(ranking.submitted_tg) - Number(bestTg);
        belowPb = isPb ? 0 : Math.round(Math.max(0, -Number(vsPb || 0)) * 10) / 10;
        if (!isPb && ranking.personal_best_record_id) bestRecId = ranking.personal_best_record_id;
      }} else if (sameHwRank === 1 && gap > 0.05) {{
        isPb = false;
        belowPb = gap;
      }}
      // 提交前的个人最佳 / 是否原本就是同卡第一（新版后端提供）：区分首位开荒、刷新个人纪录、卫冕、新王登基
      const returning = newApi && ranking.prev_personal_best != null;
      const wasTop = !!ranking.was_top;
      const gain = Number(ranking.vs_prev_best || 0);
      const gainTxt = gain > 0.05 ? `+${{Math.round(gain * 10) / 10}} tok/s` : '';
      if (sameHwRank === 1 && !isSoleHw && isPb && !(returning && wasTop)) {{
        celebTitle = '👑 新王登基！你的实测已登顶同配置同模型榜首';
      }} else if (sameHwRank === 1 && isSoleHw && isPb && !returning) {{
        celebTitle = '🚩 首位开荒！你为该配置+模型立下了首条实测基准';
      }} else if (sameHwRank === 1 && !isSoleHw && isPb && returning && wasTop) {{
        celebTitle = gainTxt ? `🛡️ 卫冕榜首！你再次刷新了同配置最高纪录（${{gainTxt}}）` : '🛡️ 卫冕榜首！你仍是同配置第一';
      }} else if (isPb && returning && gainTxt) {{
        celebTitle = `📈 刷新个人纪录！${{gainTxt}}`;
      }}
      const medTxt = (!isSoleHw && ranking.same_hw_median != null)
        ? `（中位 ${{ranking.same_hw_median}} tok/s）`
        : '';
      const pbTail = (!isPb && belowPb > 0.05)
        ? `，本次较个人历史最佳低 ${{belowPb}} tok/s${{bestTg != null ? `（最佳 ${{bestTg}} tok/s）` : ''}}，未刷新纪录`
        : '';
      let hwTail = '';
      if (sameHwRank === 1) {{
        if (!isPb) {{
          hwTail = pbTail;
        }} else if (isSoleHw) {{
          hwTail = returning ? `，刷新个人纪录 ${{gainTxt}}${{SHOW_COUNTS ? '（该配置目前仅你一人实测）' : ''}}` : '，同配置首个基准！';
        }} else if (returning && wasTop) {{
          hwTail = gainTxt ? `，卫冕同配置榜首，刷新个人纪录 ${{gainTxt}}` : '，卫冕同配置榜首';
        }} else {{
          hwTail = '，当前同配置榜首！';
        }}
      }} else {{
        if (gap > 0.05) {{
          hwTail = pbTail ? `，距同配置第一差 ${{gap}} tok/s${{pbTail}}` : `，距同配置第一仅差 ${{gap}} tok/s，调优后再冲一次！`;
        }} else {{
          hwTail = pbTail;
        }}
      }}
      const parts = [];
      if (sameHwRank != null && sameHwTotal != null) {{
        parts.push(`🏆 同配置同模型速度排名第 ${{sameHwRank}}${{ofTotal(sameHwTotal)}} 名${{medTxt}}${{hwTail}}`);
      }}
      if (sameModelRank != null && sameModelTotal != null) {{
        parts.push(`同模型速度排名第 ${{sameModelRank}}${{ofTotal(sameModelTotal)}} 名`);
      }}
      if (!inGrid) extraLine = parts.join('；');
    }}
    if (SHOW_COUNTS && resp.total_contributors) {{
      const tc = resp.total_contributors;
      const commTxt = (resp.total_runs && resp.contributor_no)
        ? `全站已汇聚 ${{resp.total_runs}} 次真实测速（${{tc}} 位贡献者），你是第 ${{resp.contributor_no}} 位加入的贡献者，感谢！`
        : (resp.total_runs
          ? `全站已汇聚 ${{resp.total_runs}} 次真实测速，来自 ${{tc}} 位贡献者，感谢参与！`
          : `全站已汇聚 ${{resp.total_samples || 1}} 条测速记录，来自 ${{tc}} 位贡献者，感谢参与！`);
      extraLine += `${{extraLine ? '。' : ''}}${{commTxt}}`;
    }}
    if (!inGrid && res.stats && res.stats.group && res.stats.group.contributors) {{
      const g = res.stats.group;
      const refTxt = (g.contributors === 1 && g.tg_min === g.tg_max)
        ? `同配置同模型参考基准 ${{g.tg_median}} tok/s${{SHOW_COUNTS ? '（共 1 位实测用户）' : ''}}。`
        : `同配置同模型参考区间 ${{g.tg_min}}–${{g.tg_max}} tok/s（中位 ${{g.tg_median}} tok/s${{SHOW_COUNTS ? `，共 ${{g.contributors}} 位实测用户` : ''}}）。`;
      extraLine += `${{extraLine ? ' ' : ''}}${{refTxt}}`;
    }}

    // 模型没认出或榜单还没开放：不说「上榜」；链接打开后单独展示本次成绩
    const boardNotice = res.board_notice || '';
    if (boardNotice) {{
      celebTitle = '📮 实测已提交，成绩收到啦！';
      extraLine = boardNotice + (extraLine ? ' ' + extraLine : '');
    }}

    // 微调版归到底座榜单：写明归入哪个榜、个人最佳是哪个模型跑的，「同模型」换成「同榜单」
    const boardWords = (text) => (res.board_wording || []).reduce((t, [a, b]) => t.replaceAll(a, b), text);
    celebTitle = boardWords(celebTitle);
    extraLine = boardWords(extraLine);
    if (res.board_model_note && !boardNotice) {{
      extraLine = res.board_model_note + (extraLine ? ' ' + extraLine : '');
    }}

    // 测了代码档：一句话说写代码快几倍、排名按文字档计
    if (res.code_note) {{
      extraLine += `${{extraLine ? ' ' : ''}}ℹ ${{res.code_note}}`;
    }}

    // 低于个人最佳且最佳可能是旧题目测的：说明是测法变了，不是机器变慢
    if (res.prompt_note) {{
      extraLine += `${{extraLine ? ' ' : ''}}ℹ ${{res.prompt_note}}`;
    }}

    const reviewNotes = Array.isArray(res.review_notes) ? res.review_notes : [];
    if (reviewNotes.length) {{
      const hasFlagged = (resp.results || []).some((r) => r && r.status === 'flagged');
      if (!ranking && hasFlagged) celebTitle = '⏳ 成绩已提交，可以在天梯页看到，暂不参与排名';
      extraLine = reviewNotes.map((n) => '⚠ ' + n).join(' ') + (extraLine ? ' ' + extraLine : '');
    }}
    const ctaText = ranking && recId
      ? (bestRecId && bestRecId !== recId
        ? `🏆 去速度天梯图查看本次 #${{recId}} 与个人最佳 #${{bestRecId}} →`
        : `🏆 去速度天梯图查看我的 #${{recId}} 排名与同卡配方 →`)
      : (boardNotice
        ? '去 itbanana.com/llm-speed 看看天梯图 →'
        : (recId ? `去 itbanana.com 查看我的 #${{recId}} 实测记录 →` : '前往 itbanana.com/llm-speed 查看实测榜 →'));
    const box = $('celeb-box');
    box.innerHTML = `
      <div class="celeb-top">
        <div class="celeb-title"></div><div class="celeb-id"></div>
      </div>
      <div class="rank-grid" id="rank-grid"></div>
      <div class="rank-delta"></div>
      <div class="celeb-sub"></div>
      <a class="celeb-cta" target="_blank" rel="noopener noreferrer"></a>
    `;
    box.querySelector('.celeb-title').textContent = celebTitle;
    box.querySelector('.celeb-id').textContent = recId ? '实测 #' + recId : verLabel;
    box.querySelector('.celeb-sub').textContent = extraLine;
    const link = box.querySelector('.celeb-cta');
    link.href = pageUrl.startsWith('https://itbanana.com/') ? pageUrl : SITE;
    link.textContent = ctaText;
    const grid = $('rank-grid');
    function metric(label, value, unit = '') {{
      const cell = document.createElement('div'), number = document.createElement('b'), suffix = document.createElement('small');
      suffix.textContent = ' ' + unit;
      number.textContent = String(value);
      number.append(suffix);
      cell.append(label, number);
      grid.append(cell);
    }}
    function rank(label, n, total) {{
      if (Number(n) > 0 && Number(total) >= Number(n)) metric(label, '#' + n, SHOW_COUNTS ? '/ ' + total : '');
    }}
    function speed(label, n) {{
      if (Number(n) > 0) metric(label, Number(n), 'tok/s');
    }}
    if (ranking?.low_quant && !boardNotice) {{
      rank('分区名次', ranking.low_rank, ranking.low_total);
    }} else if (!boardNotice && !ranking?.unlisted_hw) {{
      const group = res.stats?.group;
      const count = ranking?.same_hw_total ?? group?.contributors;
      rank(boardWords('同配置同模型排名'), ranking?.same_hw_rank, ranking?.same_hw_total);
      rank(boardWords('同模型排名'), ranking?.same_model_rank ?? ranking?.overall_rank, ranking?.same_model_total ?? ranking?.overall_total);
      if (ranking || group) speed('本次生成速度', ranking?.submitted_tg ?? r0.tg_tps);
      if (ranking?.is_personal_best === false) speed('个人最佳速度', ranking.personal_best_tg ?? ranking.personal_best);
      if (count > 1) {{
        const median = Number(ranking?.same_hw_median ?? group?.tg_median);
        const current = Number(ranking?.submitted_tg ?? r0.tg_tps);
        const delta = box.querySelector('.rank-delta');
        if (median > 0 && current > 0) {{
          const pct = (current / median - 1) * 100;
          delta.append('本次速度相对中位数 ' + (pct > 0 ? '+' : '') + pct.toFixed(1) + '%');
        }}
        if (group?.tg_max > current && current > 0) {{
          const gap = document.createElement('span');
          gap.textContent = '本次距最快成绩 ' + (group.tg_max-current).toFixed(2) + ' tok/s';
          delta.append(gap);
        }}
        speed('同配置中位速度', median);
        speed('同配置最高速度', group?.tg_max);
        if (!group?.tg_max) speed('距同配置第一', ranking?.gap_to_first);
      }}
      if (ranking?.is_personal_best === false) grid.before('排名按个人最佳计算');
      if (count === 1) grid.after(SHOW_COUNTS ? '同配置暂无其他用户' : '暂无同配置对比数据');
      else if (ranking && !ranking.same_hw_rank && !group) grid.after('暂无同配置对比数据');
    }}
    if (!grid.children.length && !boardNotice && !reviewNotes.length) grid.after('暂无排名数据');
    $('celeb-box').classList.remove('hidden');
    $('btn-upload').textContent = '已提交成绩';
    $('upload-guide').classList.add('hidden');
    $('upload-open').disabled = true;
    $('upload-open').textContent = '已提交成绩';
    uploadDialog.close();
    $('celeb-box').scrollIntoView({{block:'center'}});
    launchConfetti();
  }} catch (e) {{
    if (submitted) {{
      uploadDialog.close();
      $('upload-open').textContent = '已提交成绩';
      feedback('成绩已提交，暂时无法展示排名。');
      return;
    }}
    if (heldNote) setNote(heldNote);
    $('upload-open').disabled = false;
    if (automatic && e.status === 409) {{
      autoUploadRevoked();
      $('upload-guide').classList.remove('hidden');
      $('upload-open').textContent = '和同款硬件比一比';
      $('btn-upload').disabled = false;
      $('btn-upload').textContent = '确认发布至 itbanana.com';
      return;
    }}
    $('upload-open').textContent = '重新发布';
    if (automatic) feedback('自动提交失败，请手动重试。');
    $('upload-msg').className = 'banner banner-err';
    $('upload-msg').textContent = '发布失败：' + e.message;
    $('upload-msg').classList.remove('hidden');
    $('btn-upload').disabled = false;
    $('btn-upload').textContent = '重新发布';
  }} finally {{
    $('remember-upload').disabled = false;
    $('upload-cancel').disabled = false;
    $('review-fields').inert = false;
    $('btn-run').disabled = detecting || running;
  }}
}};

function launchConfetti() {{
  if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  const old = document.getElementById('confetti-canvas');
  if (old) old.remove();
  const canvas = document.createElement('canvas');
  canvas.id = 'confetti-canvas';
  document.body.appendChild(canvas);
  const ctx = canvas.getContext('2d');
  const dpr = window.devicePixelRatio || 1;
  const W = window.innerWidth, H = window.innerHeight;
  canvas.width = W * dpr; canvas.height = H * dpr;
  ctx.scale(dpr, dpr);
  const colors = ['#f5b301', '#0f766e', '#2dd4bf', '#fb7185', '#38bdf8', '#a78bfa'];
  const parts = Array.from({{ length: 90 }}, () => ({{
    x: W * (0.2 + Math.random() * 0.6),
    y: H * 0.35 + (Math.random() - 0.5) * 60,
    vx: (Math.random() - 0.5) * 11,
    vy: -Math.random() * 10 - 3,
    size: 5 + Math.random() * 6,
    rot: Math.random() * Math.PI * 2,
    vrot: (Math.random() - 0.5) * 0.25,
    color: colors[Math.floor(Math.random() * colors.length)],
    life: 1,
  }}));
  const start = performance.now();
  function frame(now) {{
    const elapsed = now - start;
    ctx.clearRect(0, 0, W, H);
    let alive = false;
    for (const p of parts) {{
      p.x += p.vx; p.y += p.vy; p.vy += 0.28; p.vx *= 0.99; p.rot += p.vrot;
      p.life = Math.max(0, 1 - elapsed / 2400);
      if (p.life > 0 && p.y < H + 20) {{
        alive = true;
        ctx.save();
        ctx.globalAlpha = p.life;
        ctx.translate(p.x, p.y);
        ctx.rotate(p.rot);
        ctx.fillStyle = p.color;
        ctx.fillRect(-p.size / 2, -p.size / 3, p.size, p.size * 0.65);
        ctx.restore();
      }}
    }}
    if (alive && elapsed < 2500) requestAnimationFrame(frame);
    else canvas.remove();
  }}
  requestAnimationFrame(frame);
}}

applyDefaults();
init();
</script>
</body>
</html>
"""


def _self_report_guess(st_module: Any, endpoint: str, model: str, api_key: Optional[str]) -> Dict[str, Any]:
    """KV cache and speculative-decoding state as the server reports them, to pre-fill the form (empty when unknown)."""
    if not endpoint or not hasattr(st_module, "probe_server"):
        return {}
    rep = st_module.probe_server(endpoint, model, api_key=api_key)
    out: Dict[str, Any] = {}
    if rep.get("kv"):
        out["guessed_kv"] = rep["kv"]
    if rep.get("drafter"):
        out["guessed_mtp"] = "false" if rep["drafter"] == "off" else "true"
    return out


def options_from_args(st_module: Any, args: Any) -> Dict[str, Any]:
    """Command-line options for the web UI: initial form values plus settings the page has no field for."""
    mtp = args.mtp
    drafter = st_module.normalize_drafter(args.drafter)
    if mtp is None and drafter:
        mtp = "false" if drafter == "off" else "true"
    opts = {
        "endpoint": args.endpoint, "api_key": args.api_key, "model": args.model, "model_id": args.model_id,
        "quant": args.quant, "engine": args.engine.strip().lower() if args.engine else None,
        "engine_version": args.engine_version, "backend": args.backend,
        "kv_cache": st_module.normalize_kv_cache(args.kv_cache), "mtp": mtp, "drafter": drafter,
        "ctx_limit": args.ctx_limit, "fit": args.fit,
        "ram_type": args.ram_type, "ram_channels": args.ram_channels,
        "quick": getattr(args, "quick", False), "pro": getattr(args, "pro", False), "ctx": args.ctx, "runs": max(1, min(10, int(args.runs or 3))),
        "gen_tokens": max(16, min(4096, int(args.gen_tokens or 256))),
        "no_warmup": args.no_warmup, "no_code": args.no_code, "dry_run": args.dry_run,
        "anonymous": args.anonymous, "client_id": args.client_id,
        "nickname": st_module.clean_public_text(args.nickname, 20), "note": st_module.clean_public_text(args.note, 120),
    }
    ignored = [flag for flag, val in (
        ("--hw-kind", args.hw_kind), ("--hw-id", args.hw_id), ("--hw-raw", args.hw_raw), ("--gpu-count", args.gpu_count),
        ("--vram-gb", args.vram_gb), ("--ram-gb", args.ram_gb), ("--os", args.target_os)) if val]
    if ignored:
        opts["ignored_flags"] = ignored
    return {k: v for k, v in opts.items() if v not in (None, "", False)}


# 写进网页的启动参数；api_key 和 client_id 只留在服务端，不写进页面
_PAGE_DEFAULT_KEYS = ("endpoint", "model_id", "quant", "engine", "kv_cache", "mtp", "ram_type", "ram_channels", "ctx",
                      "runs", "pro", "dry_run", "anonymous", "nickname", "note")


def create_ui_server(
    st_module: Any,
    submit_url: str,
    stats_url: str,
    port: int = 0,
    gen_tokens_default: int = 256,
    no_warmup: bool = False,
    options: Optional[Dict[str, Any]] = None,
) -> tuple[http.server.ThreadingHTTPServer, str]:
    """Create a 127.0.0.1-only local web UI server and return (server, session_token).

    options (see options_from_args) are used for every setting a request leaves out."""
    opts = dict(options or {})
    token = secrets.token_hex(16)
    page_defaults = {k: opts[k] for k in _PAGE_DEFAULT_KEYS if k in opts}
    if opts.get("ctx"):
        page_defaults["ctx_tiers"] = st_module.parse_ctx_list(opts["ctx"])
        page_defaults["custom_context"] = not opts.get("quick")
    if opts.get("api_key"):
        page_defaults["has_api_key"] = True
    if st_module.SHOW_COMMUNITY_COUNTS:
        page_defaults["show_counts"] = True
    # WebUI ports change between runs. Scope consent to this OS account and destination.
    def preference_path() -> Path:
        target = hashlib.sha256(submit_url.encode()).hexdigest()[:24]
        return Path(st_module.get_client_id_path()).parent / ("web-auto-upload-" + target)

    def auto_enabled() -> bool:
        return not opts.get("dry_run") and preference_path().is_file()

    pages: Dict[str, bytes] = {}

    def page_bytes(lang: str) -> bytes:
        if lang not in pages:
            pages[lang] = render_page(token, submit_url, lang, page_defaults, st_module.engine_options()).encode("utf-8")
        return pages[lang]
    lock = threading.Lock()
    job: Dict[str, Any] = {"state": "idle", "logs": [], "payload": None, "error": None, "ask": None, "progress": None,
                           "stopped": False}
    stop = {"signal": st_module.StopSignal()}
    ctx_limits: Dict[str, Optional[int]] = {}   # 服务端上下文上限，预览测速档位时用；重新检测或开测时更新
    answered = threading.Event()
    answer = {"go": False}

    def confirm_slow_tier(label: str, _results: List[Dict[str, Any]]) -> bool:
        """Let the page ask the user; no answer within 10 minutes (page closed) counts as no."""
        answered.clear()
        answer["go"] = False
        with lock:
            job["ask"] = {"label": label}
        answered.wait(600)
        with lock:
            job["ask"] = None
        stop["signal"].check()
        return answer["go"]

    def with_cli_model(models: List[str]) -> List[str]:
        """Put the --model choice first: the page selects the first model."""
        want = opts.get("model")
        return [want] + [m for m in models if m != want] if want else models

    def find_service(api_key: Optional[str]) -> Dict[str, Any]:
        """The server given on the command line, or whatever a scan finds, with everything the form needs."""
        ep: Optional[str] = None
        ep_error = auth_ep = None
        models: List[str] = []
        try:
            if opts.get("endpoint"):
                ep, models = st_module.resolve_endpoint(opts["endpoint"], api_key=api_key, explicit_model=opts.get("model"))
            else:
                ep, models = st_module.discover_endpoint(api_key=api_key)
                models = with_cli_model(models)
        except st_module.AuthRequiredError as e:
            ep_error, auth_ep = str(e), e.endpoint
        except Exception as e:
            ep_error = str(e) if opts.get("endpoint") else None
        first_m = models[0] if models else ""
        g_engine = st_module.infer_engine_auto(ep, first_m, api_key=api_key) if ep else None
        return {
            "local_endpoint": ep,
            "endpoint_error": ep_error,
            "auth_endpoint": auth_ep,
            "local_models": models,
            "guessed_engine": g_engine,
            "engine_hint": st_module.suggest_engine_name(ep, first_m, api_key=api_key) if ep and not g_engine else None,
            **_self_report_guess(st_module, ep or "", first_m, api_key),
            "guessed_quant": st_module.detect_server_quant(ep, first_m, api_key=api_key, engine=g_engine) if (ep and first_m) else (st_module.infer_quant(first_m) if first_m else None),
            "detected_model_id": st_module.detect_server_model_id(ep or "", first_m, api_key=api_key) if first_m else None,
        }

    def run_job(form: Dict[str, Any], signal: Any) -> None:
        cfg = {**opts, **form}   # 页面上明确给出的值（包括清空）优先，没给的用启动参数
        def log(msg: str) -> None:
            with lock:
                job["logs"].append(msg)

        try:
            endpoint = cfg["endpoint"].rstrip("/")
            if not st_module.is_local_endpoint(endpoint):
                raise ValueError(st_module.local_only_err())
            model = cfg["model"]
            api_key = cfg.get("api_key") or opts.get("api_key")
            runs = max(1, min(10, int(cfg.get("runs") or 3)))
            gen_tokens = max(16, min(4096, int(cfg.get("gen_tokens") or gen_tokens_default)))
            ctx_list = st_module.parse_ctx_list(cfg.get("ctx") or opts.get("ctx"))
            ctx_limit = opts.get("ctx_limit") or st_module.detect_server_ctx_limit(endpoint, api_key=api_key)
            ctx_limits[endpoint] = ctx_limit

            # Server-side hardware lock: ALWAYS uses fresh local auto-detection (ignores client tampering)
            hw = dict(st_module.detect_hardware())
            hw["detected_by"] = "local"

            # Only supplementary RAM type/channels can be appended when not unified
            if hw.get("kind") != "unified":
                if cfg.get("ram_type") and cfg.get("ram_type") != "Unified":
                    hw["ram_type"] = cfg.get("ram_type")
                if cfg.get("ram_channels"):
                    hw["ram_channels"] = int(cfg["ram_channels"])

            for note in getattr(st_module, "LAST_DETECT_NOTES", []):
                log(f"⚠ {note}")

            mtp = cfg.get("mtp")
            mtp = None if mtp is None else ("true" if mtp in (True, "true") else "false")
            # 页面上改了投机解码开关或引擎时，启动参数里对应的草稿器 / 版本号就不再适用
            drafter = opts.get("drafter")
            if drafter and (drafter == "off") != (mtp == "false"):
                drafter = None
            engine = cfg.get("engine") or None
            engine_version = opts.get("engine_version") if not opts.get("engine") or engine == opts["engine"] else None

            with st_module.stoppable(signal):
                results: List[Dict[str, Any]] = st_module.run_benchmark_tiers(
                    endpoint,
                    model,
                    ctx_list,
                    gen_tokens,
                    runs,
                    api_key=api_key,
                    ctx_limit=ctx_limit,
                    warmup=not (no_warmup or opts.get("no_warmup")),
                    log=lambda msg, color=None: log(st_module.strip_ansi(msg).strip()),
                    drafter=drafter if mtp != "false" else None,
                    code=not opts.get("no_code"), pro=bool(cfg.get("pro", opts.get("pro"))),
                    adaptive=bool(form.get("adaptive")), quick=bool(cfg.get("quick")) and ctx_list == [1024],
                    confirm=confirm_slow_tier,
                    progress=job["progress"], keep_partial=True,
                )
            with lock:
                job["stopped"] = signal.raised

            if not results:
                raise RuntimeError(_t(st_module, "所有上下文档位均未能完成测速，请检查服务端上下文上限设置",
                                      "No context tier finished. Check the server's context limit settings."))

            client_id = None if cfg.get("anonymous") else (
                st_module.clean_client_id(cfg.get("client_id")) or st_module.get_or_create_client_id()
            )
            known_ids = {mid for mid, _ in st_module.KNOWN_LEADERBOARD_MODELS}
            picked_mid = (cfg.get("model_id") or "").strip()
            detected_mid = picked_mid if picked_mid in known_ids else st_module.detect_server_model_id(endpoint, model, api_key=api_key)
            resolved_model_raw = st_module.resolve_model_raw(endpoint, model, model_id=detected_mid, api_key=api_key)
            import argparse as _ap
            sw_args = _ap.Namespace(
                api_key=api_key, engine=engine, engine_version=engine_version,
                kv_cache=cfg.get("kv_cache") or None, quant=cfg.get("quant") or None, drafter=drafter,
                mtp=mtp,
            )
            st_module.apply_self_report(sw_args, endpoint, model)
            st_module.fill_version_from_fingerprint(sw_args, endpoint)
            if sw_args.mtp is None and st_module.infer_mtp_from_results(results):
                sw_args.mtp = "true"
                st_module._detected_from(sw_args)["mtp"] = "timings"
            detected_engine = sw_args.engine
            detected_quant = sw_args.quant
            payload = {
                "schema_version": st_module.SCHEMA_VERSION,
                "client_version": st_module.CLIENT_VERSION,
                **({"client_id": client_id} if client_id else {}),
                "hardware": hw,
                "software": {
                    "engine": detected_engine,
                    "engine_version": sw_args.engine_version,
                    "backend": opts.get("backend"),
                    "kv_cache": st_module.normalize_kv_cache(sw_args.kv_cache),
                    "mtp": True if sw_args.mtp == "true" else (False if sw_args.mtp == "false" else None),
                    "drafter": st_module.normalize_drafter(sw_args.drafter),
                    "ctx_limit": ctx_limit,
                    "detected_from": st_module.build_detected_from(sw_args),
                },
                "model": {
                    "model_id": detected_mid,
                    "model_raw": resolved_model_raw,
                    "quant": detected_quant,
                    "fit": opts.get("fit"),
                },
                "results": results,
            }
            nick = st_module.clean_public_text(cfg.get("nickname"), 20)
            note = st_module.clean_public_text(cfg.get("note"), 120)
            if nick:
                payload["nickname"] = nick
            if note:
                payload["note"] = note
            log(_t(st_module, "测速完成！", "Benchmark finished!"))
            with lock:
                job["state"] = "done"
                job["payload"] = payload
        except st_module.BenchmarkStopped:
            log(_t(st_module, "已停止测速。", "Stopped."))
            with lock:
                job["state"] = "stopped"
        except Exception as e:
            with lock:
                job["state"] = "error"
                job["error"] = str(e)

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            pass

        def _send_json(self, status: int, data: Any) -> None:
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> Any:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
            return json.loads(raw)

        def _host_ok(self) -> bool:
            """Only serve requests addressed to this loopback server (blocks DNS-rebinding pages)."""
            port = self.server.server_address[1]
            host = (self.headers.get("Host") or "").strip().lower()
            if host in (f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"):
                return True
            self._send_json(403, {"error": "Forbidden host"})
            return False

        def do_GET(self) -> None:
            if not self._host_ok():
                return
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if path == "/" or path == "/index.html":
                wanted = (urllib.parse.parse_qs(parsed.query).get("lang") or [""])[0]
                if wanted and hasattr(st_module, "normalize_lang") and st_module.normalize_lang(wanted):
                    # 页面上切换语言：之后的测速日志也跟着切换，并记住这次选择
                    st_module.set_lang(wanted)
                    if hasattr(st_module, "save_lang"):
                        st_module.save_lang(st_module.LANG)
                html_bytes = page_bytes(_lang(st_module))
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(html_bytes)))
                self.end_headers()
                self.wfile.write(html_bytes)
            elif path == "/api/init":
                self._send_json(200, {
                    "auto_upload": auto_enabled(),
                    "local_hw": st_module.detect_hardware(),
                    "saved_nickname": st_module.load_saved_nickname(),
                    "leaderboard_models": [list(x) for x in st_module.KNOWN_LEADERBOARD_MODELS],
                    "leaderboard_model_notes": st_module.derived_choice_notes(),
                    "derived_model_pattern": st_module._DERIVED_MODEL_RE.pattern,
                    "quant_choices": st_module.quant_choices_by_engine(),
                    **find_service(opts.get("api_key")),
                })
            elif path == "/api/status":
                with lock:
                    self._send_json(200, dict(job, auto_upload=auto_enabled()))
            else:
                self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:
            if not self._host_ok():
                return
            if self.headers.get("X-Speedtest-Token") != token:
                self._send_json(403, {"error": "Invalid session token"})
                return
            path = urllib.parse.urlparse(self.path).path
            try:
                body = self._read_json()
            except Exception:
                self._send_json(400, {"error": "Invalid JSON"})
                return
            if not isinstance(body, dict):
                self._send_json(400, {"error": "Invalid JSON"})
                return
            api_key = body.get("api_key") or opts.get("api_key")

            if path == "/api/scan":
                self._send_json(200, find_service(api_key))
            elif path == "/api/nickname":
                st_module.save_nickname(str(body.get("nickname") or ""))
                self._send_json(200, {"ok": True})
            elif path == "/api/probe":
                raw_ep = (body.get("endpoint") or "").strip()
                try:
                    ep, models = st_module.resolve_endpoint(raw_ep, api_key=api_key)
                    ctx_limits.pop(ep.rstrip("/"), None)
                    if opts.get("model") in models:
                        models = with_cli_model(models)
                    first_m = models[0] if models else ""
                    g_engine = st_module.infer_engine_auto(ep, first_m, api_key=api_key)
                    self._send_json(200, {
                        "endpoint": ep,
                        "models": models,
                        "guessed_engine": g_engine,
                        "engine_hint": None if g_engine else st_module.suggest_engine_name(ep, first_m, api_key=api_key),
                        **_self_report_guess(st_module, ep, first_m, api_key),
                        "guessed_quant": st_module.detect_server_quant(ep, first_m, api_key=api_key, engine=g_engine),
                        "detected_model_id": st_module.detect_server_model_id(ep, first_m, api_key=api_key) if first_m else None,
                        "leaderboard_models": [list(x) for x in st_module.KNOWN_LEADERBOARD_MODELS],
                        "leaderboard_model_notes": st_module.derived_choice_notes(),
                    })
                except Exception as e:
                    self._send_json(400, {"error": str(e)})
            elif path == "/api/infer-model":
                m = body.get("model") or ""
                ep_raw = (body.get("endpoint") or "").strip()
                ep_ok = ep_raw if (ep_raw and st_module.is_local_endpoint(ep_raw)) else ""
                self._send_json(200, {
                    "model_id": st_module.detect_server_model_id(ep_ok, m, api_key=api_key) if ep_ok else st_module.map_model_id(m),
                    "quant": st_module.infer_quant(m),
                    "engine": st_module.infer_engine_auto("", m),
                })
            elif path == "/api/start":
                try:
                    st_module.parse_ctx_list(body.get("ctx"))
                except ValueError as e:
                    self._send_json(400, {"error": str(e)})
                    return
                with lock:
                    if job["state"] == "running":
                        self._send_json(409, {"error": _t(st_module, "已有测速正在进行中", "A benchmark is already running")})
                        return
                    job["state"] = "running"
                    job["logs"] = [_t(st_module, "开始测速...", "Starting benchmark...")]
                    job["payload"] = None
                    job["error"] = None
                    job["ask"] = None
                    job["progress"] = st_module.new_progress()
                    job["stopped"] = False
                    stop["signal"] = signal = st_module.StopSignal()
                t = threading.Thread(target=run_job, args=(body, signal), daemon=True)
                t.start()
                self._send_json(200, {"ok": True})
            elif path == "/api/stop":
                with lock:
                    if job["state"] == "running":
                        stop["signal"].stop()
                        answered.set()
                self._send_json(200, {"ok": True})
            elif path == "/api/plan":
                # 选好测速方式就能看到要测哪几项，和真正开测时用同一套规则
                try:
                    ctx_list = st_module.parse_ctx_list(body.get("ctx"))
                    runs = max(1, min(10, int(body.get("runs") or 3)))
                except (ValueError, TypeError) as e:
                    self._send_json(400, {"error": str(e)})
                    return
                ep = (body.get("endpoint") or "").strip().rstrip("/")
                limit = opts.get("ctx_limit")
                if not limit and ep and st_module.is_local_endpoint(ep):
                    if ep not in ctx_limits:
                        ctx_limits[ep] = st_module.detect_server_ctx_limit(ep, api_key=api_key)
                    limit = ctx_limits[ep]
                pro, code = body.get("pro") is True, not opts.get("no_code")
                if pro:
                    runs = max(5, runs)
                gen = max(16, min(4096, int(opts.get("gen_tokens") or gen_tokens_default)))
                tiers, labels = st_module.plan_tiers(ctx_list, gen, limit, adaptive=body.get("adaptive") is True, code=code)
                counts = [str(st_module.effective_runs_for_ctx(c, runs, pro)) for c in tiers]
                if code and tiers:
                    counts.insert(1, str(runs) if pro else "1" if body.get("quick") is True else "1–2")
                self._send_json(200, {"plan": labels, "runs": counts})
            elif path == "/api/answer":
                with lock:
                    if job["ask"]:
                        job["ask"] = None
                        answer["go"] = body.get("go") is True
                        answered.set()
                self._send_json(200, {"ok": True})
            elif path == "/api/auto-upload/off":
                try:
                    preference_path().unlink(missing_ok=True)
                except OSError as e:
                    self._send_json(500, {"error": str(e)})
                    return
                self._send_json(200, {"ok": True})
            elif path == "/api/upload":
                if opts.get("dry_run"):
                    self._send_json(403, {"error": _t(st_module, "当前是 --dry-run 模式，不发布成绩。要发布成绩请去掉 --dry-run 重新启动。",
                                                      "Running with --dry-run: nothing is published. Restart without --dry-run to publish.")})
                    return
                automatic = body.get("automatic") is True
                if automatic and not auto_enabled():
                    self._send_json(409, {"error": _t(st_module, "自动发布已关闭", "Automatic publishing is off")})
                    return
                payload = body.get("payload")
                if automatic and isinstance(payload, dict):
                    payload.pop("note", None)  # 备注只随手动确认的那一次发布
                if not isinstance(payload, dict):
                    self._send_json(400, {"error": _t(st_module, "缺少 payload", "Missing payload")})
                    return
                try:
                    resp = st_module.http_json(submit_url, payload=payload, timeout=15.0)
                except urllib.error.HTTPError as e:
                    detail = st_module.server_error_text(e.read())
                    self._send_json(502, {"error": f"HTTP {e.code}: {detail}"})
                    return
                except Exception as e:
                    self._send_json(502, {"error": str(e)})
                    return

                if not isinstance(resp, dict) or resp.get("ok") is False or resp.get("error"):
                    self._send_json(502, {"error": _t(st_module, "服务端未确认发布成功", "Submission not confirmed")})
                    return
                enabled = False
                if not automatic and body.get("remember") is True:
                    try:
                        path_pref = preference_path()
                        path_pref.parent.mkdir(parents=True, exist_ok=True)
                        path_pref.touch(mode=0o600)
                        enabled = True
                    except OSError:
                        pass  # The upload succeeded even if the preference could not be saved.
                stats = None
                hw_id = (payload.get("hardware") or {}).get("hw_id")
                model_id = (payload.get("model") or {}).get("model_id")
                gpu_count = (payload.get("hardware") or {}).get("gpu_count") or 1
                if hw_id and model_id and stats_url:
                    try:
                        q = urllib.parse.urlencode({"hw_id": hw_id, "model_id": model_id, "gpu_count": gpu_count})
                        stats = st_module.http_json(f"{stats_url}?{q}", timeout=5.0)
                    except Exception:
                        pass
                self._send_json(200, {
                    "ok": True,
                    "auto_upload_saved": enabled,
                    "response": resp,
                    "stats": stats,
                    "review_notes": st_module.review_notice(resp) if isinstance(resp, dict) else [],
                    "board_notice": st_module.board_notice(
                        model_id, resp.get("ranking") if isinstance(resp, dict) else None
                    ) or st_module.unranked_notice(payload, resp),
                    "board_model_note": st_module.board_model_note(
                        payload.get("model"), resp.get("ranking") if isinstance(resp, dict) else None),
                    "board_wording": st_module.BOARD_WORDING if st_module.derived_board_label(payload.get("model")) else [],
                    "code_note": st_module.code_tier_note(payload),
                    "prompt_note": st_module.prompt_change_note(
                        payload, resp.get("ranking") if isinstance(resp, dict) else None
                    ),
                })
            else:
                self._send_json(404, {"error": "Not found"})

    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    return server, token


def serve_ui(st_module: Any, submit_url: str, stats_url: str, port: int = 0, open_browser: bool = True,
             options: Optional[Dict[str, Any]] = None) -> int:
    if hasattr(st_module, "configure_console"):
        st_module.configure_console()
    server, _ = create_ui_server(st_module, submit_url=submit_url, stats_url=stats_url, port=port, options=options)
    actual_port = server.server_address[1]
    url = f"http://127.0.0.1:{actual_port}"
    print(f"\n{_t(st_module, PRIVACY_BANNER_CLI, PRIVACY_BANNER_CLI_EN)}\n", file=sys.stderr)
    print(_t(st_module, f"🌐 llm-speedtest 本地 WebUI 已启动：{url}", f"🌐 llm-speedtest local web UI is running: {url}"), file=sys.stderr)
    if st_module.in_ssh_session():
        open_browser = False  # 远程机器上弹出的浏览器用户看不到
        cmd = st_module.ssh_forward_command(actual_port)
        target = cmd.rsplit(" ", 1)[-1]
        print(_t(st_module,
                 f"\n👉 你正通过 SSH 连接，这里打不开浏览器，请按下面两步操作：\n\n"
                 f"1. 在自己的电脑上另开本地终端，粘贴并运行以下命令。\n"
                 f"   从 ssh 复制到 {target}，自动换行的部分也要复制。\n\n"
                 "━━━━ ▼ 复制开始 ▼ ━━━━",
                 f"\n👉 You are connected over SSH, so no browser can open here. Follow these two steps:\n\n"
                 f"1. Open a local terminal on your computer and run the command below.\n"
                 f"   Copy from ssh through {target}, including any wrapped lines.\n\n"
                 "━━━━ ▼ START COPYING ▼ ━━━━"), file=sys.stderr)
        print(st_module._c(cmd, "30;106"), file=sys.stderr)
        print(_t(st_module,
                 "━━━━ ▲ 复制结束 ▲ ━━━━\n\n"
                 "2. 看到 SSH 已连接后，保持两个窗口打开，在浏览器中访问",
                 "━━━━ ▲ END COPYING ▲ ━━━━\n\n"
                 "2. Once SSH connects, keep both windows open and visit this URL in your browser"), file=sys.stderr)
        print(st_module._c(url, "1;4;36"), file=sys.stderr)
        print(_t(st_module,
                 "\n连接超时？请改用平时登录的 SSH 地址或别名，检查端口和跳板机设置。\n"
                 "测完后回到这里按 Ctrl+C 退出。",
                 "\nOn timeout, use your usual SSH host or alias and check the port and jump host.\n"
                 "When done, press Ctrl+C here to quit."), file=sys.stderr)
    else:
        print(_t(st_module, "👉 浏览器将自动打开；测完后按 Ctrl+C 即可退出。",
                 "👉 The browser opens automatically; press Ctrl+C to quit when done."), file=sys.stderr)
    if (options or {}).get("dry_run"):
        print(_t(st_module, "🔒 --dry-run 模式：只测速，网页发布功能已禁用。", "🔒 --dry-run: benchmark only, publishing from the page is disabled."), file=sys.stderr)
    if (options or {}).get("ignored_flags"):
        flags = " ".join(options["ignored_flags"])
        print(_t(st_module, f"! 网页版只使用本机自动识别的硬件，以下参数不生效：{flags}",
                 f"! The web UI only uses auto-detected hardware; these flags have no effect: {flags}"), file=sys.stderr)
    if open_browser:
        threading.Timer(0.25, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print(_t(st_module, "\n已退出。", "\nExited."), file=sys.stderr)
    finally:
        server.server_close()
    return 0
