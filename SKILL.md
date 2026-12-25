# llm-speedtest — AI Agent 操作指南（SKILL）

> **English-speaking users:** the steps below are written in Chinese; follow them as-is and add `--lang en` to every `speedtest.py` command so all terminal output and prompts are in English. Report results to the user in English.

如果你是用户的 AI Agent（如 Claude Code、Codex、Cursor、OpenClaw、Antigravity 等），用户把本仓库交给你跑本地大模型测速，请按以下 4 步执行（支持 Windows / macOS / Linux；Windows 上请将 `python3` 替换为 `python`）：

> **本机测速原则**：本工具仅支持在运行推理服务的**本机**测速（仅允许 `127.0.0.1` / `localhost`），不支持跨局域网远端测速。如果用户的推理服务运行在另一台服务器上，请先通过 SSH 登录到该服务器后再运行 `speedtest.py`。

## 第 1 步：探测本机运行中的推理服务与硬件配置
不要替用户下载模型，直接检查本机已经跑起来的 OpenAI 兼容服务：

1. 运行 `python3 speedtest.py --detect-only` 检查脚本自动识别的本机硬件规格（显卡型号、显存、内存）。
2. 如用户没有告知端口，检查本机常见推理端口（`8080`、`11434`、`1234`、`8000`、`30000`、`8888`、`1337`、`8081`）或查看当前运行的推理进程名（如 `llama-server`、`strata`、`basalt`、`vllm`、`sglang`、`ollama`、`mlx`、`splash`、`radiance`、`maya`、`ninfer-serve`、`seppia`、`halocline`；Avalon 的进程名同样是 `llama-server`；qwen4_fast 监听端口的进程是 `python`，看 `/health` 的 `service`）。Unsloth Desktop（默认端口 `8888`）的接口一律要 `sk-unsloth-` 开头的 API Key，需请用户在 Unsloth 的 Settings → API 创建后用 `--api-key` 传入。

从进程参数、启动命令或向用户确认中提取精确的元信息（**不要提取任何绝对路径、用户名或密钥**）：
- `--engine`：`strata` / `basalt` / `llamacpp` / `vllm` / `sglang` / `mlx` / `splash` / `radiance` / `maya` / `avalon` / `ninfer` / `seppia` / `halocline` / `xolotl` / `qwen4_fast`
- `--quant`：如 `GSQ-RCO IQ3_S`、`Q4_K_M`、`UD-Q4_K_XL`、`FP8`、`NVFP4`
- `--kv-cache`：KV Cache 精度，如 `f16`、`bf16`、`fp8`、`int8`、`q8_0`、`q4_0`（从启动参数如 `-ctk`/`--cache-type-k`/`--kv-cache-dtype` 或向用户确认）
- `--mtp`：`true` 或 `false`（是否开启投机解码，MTP / DFlash2 / Hybrid 等都算；不填时会先读推理服务自报的草稿器状态）
- `--drafter`：实际使用的草稿器（`mtp` / `dflash2` / `hybrid` / `dspark` / `eagle` / `lookup` / `off`，选填）
- `--ram-type` / `--ram-channels`：如 `DDR4`、`DDR5` 和通道数（若已知）
- `--fit`：`gpu`（全放显存）或 `hybrid`（显存 + 内存）
- `--name` / `--note`（完全可选）：若用户想在 [速度天梯图（itbanana.com/llm-speed）](https://itbanana.com/llm-speed) 上署名或留下调优参数备注，可传入自定义昵称（≤20 字）与调优说明（≤120 字，勿包含网址或个人信息）；用户未提供则留空保持匿名。
- `--lang`（建议传）：界面语言。用户用英文和你交流时传 `--lang en`，用中文时传 `--lang zh`，这样终端输出与提示都是用户的语言；向用户转述结果时也用用户的语言。
- `--anonymous` / `--client-id`（可选）：默认会自动附带本地随机匿名 `client_id`（保存在 `~/.config/llm-speedtest/client_id`，不含任何机器或个人隐私），便于日后升级硬件关联历史成绩；若用户希望完全不附带，可加 `--anonymous`。

## 第 2 步：先跑一次 `--non-interactive --dry-run`（仅本地测速，不上传）
默认测试 `1k`、代码、`32k`、`128k`（自动探测服务端上限，超出上限的档位自动跳过，128k 跑不了时改测 64k）。非交互模式不会询问慢档位，读题很慢的机器可先用 `--ctx 1k,32k`。AI Agent 执行时请务必带上 `--non-interactive`（避免触发终端交互问答卡住）：
```bash
python3 speedtest.py \
  --endpoint http://127.0.0.1:8080/v1 \
  --engine strata \
  --quant "GSQ-RCO IQ3_S" \
  --kv-cache int8 \
  --mtp true \
  --ram-type DDR4 \
  --ram-channels 2 \
  --fit hybrid \
  --lang zh \
  --non-interactive \
  --dry-run
```
如需指定部分档位，传 `--ctx`，例如用户要测全部档位时传 `--ctx 1k,32k,64k,128k,256k`。第一个文字档测完后默认还会加测「代码」档（固定编程题、关闭思考，单独成榜），不需要时加 `--no-code`。

快速调参时加 `--quick`，默认 1k 测 3 轮、代码题测 1 轮。可用 `--runs` 调整 1k 轮数。不要同时传 `--ctx` 或 `--pro`。交互预设从 32k 起，遇到耗时较长的档位会询问是否继续，回车保留已有成绩并跳过重测。

需要专业测速时，在上述命令中加入 `--pro`。1k 和代码默认 5 轮，可用 `--runs 7` 等指定 5–10 轮；32k 测 3 轮，更长的档位 1 轮。按有效样本取中位数，不重测取优。长档可能耗时较久，终端按档显示轮次进度，不显示预估时间；不要自行向用户承诺需要多少分钟。

报告结果时列出每档可信度、有效轮数（`sample_count` / `sample_total`）和 TG、PP、TTFT 波动率（`cv_pct`，单位为百分比，空值表示无法计算）。有异常时说明 `excluded_runs` 中的轮次与原因。C 级可能仅缺少 token 计数，不能据此断言生成速度也是估算值。

文字档若出现“照抄题目”，工具会作废这次成绩并自动重测。结果带 `echo_skipped: true` 表示思考照常开着、只计抄完题目之后的速度；带 `thinking_off: true` 表示改为关闭思考测的。向用户转述时要说明是哪一种，照抄时的高速度不能当成绩。

如果本机没有运行中的推理服务或尚未加载模型，脚本会以退出码 `1` 结束，并打印配置选择器链接 `https://itbanana.com/llm-hardware`。此时不要替用户下载模型，把该链接转告用户：在页面上选好显卡和内存即可查看预估速度与同款硬件实测成绩，装好并启动模型后再回来实测。

## 第 3 步：向用户展示明文 JSON 并征得确认
把终端输出的完整 JSON 展示给用户确认：
- 核对硬件型号（特别是魔改大显存卡，如 `rtx4090-48`、`rtx4080s-32`）、内存、量化与速度是否准确；
- 确认里面**不包含任何个人信息**（无用户名、主机名、文件路径、硬件序列号、IP；`client_id` 仅为本地纯随机 UUID）。

## 第 4 步：用户同意后再上传
如果用户之前已明确授权自动上传，或在第 3 步确认同意，去掉 `--dry-run` 加上 `--yes` 执行上传（上传至 `https://itbanana.com/api/llm-speedtest/submit`）：
```bash
python3 speedtest.py ... --yes
```

## 隐私红线
- 绝对不要把本地路径、环境变量、主机名、用户名、API Key 放进任何参数中。
- 未经用户同意不要带 `--yes` 直接上传。
