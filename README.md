<div align="center">
  <a href="https://itbanana.com/llm-speed">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="./assets/banner-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset="./assets/banner-light.svg">
      <img alt="LLM-SPEEDTEST by ITBANANA.COM" src="./assets/banner-dark.svg" width="820">
    </picture>
  </a>

  <p>
    <a href="https://itbanana.com/llm-speed"><img src="./assets/badge-leaderboard.svg" alt="速度天梯图 itbanana.com"></a>
    <img src="https://img.shields.io/badge/Python-3.9%2B-38bdf8?style=flat-square&logo=python&logoColor=white" alt="Python 3.9+">
    <img src="https://img.shields.io/badge/Dependencies-Zero-22c55e?style=flat-square" alt="Zero Dependencies">
    <img src="https://img.shields.io/badge/Platform-Windows%20%7C%20macOS%20%7C%20Linux-64748b?style=flat-square" alt="Cross Platform">
    <a href="./LICENSE"><img src="https://img.shields.io/badge/License-MIT-0ea5e9?style=flat-square" alt="MIT License"></a>
  </p>

  <p><b>轻量、开源、零第三方依赖的本机大模型推理速度标准化测试工具</b></p>

  <p><b>简体中文</b> · <a href="./README.en.md">English</a></p>
</div>

> 🏆 **测完即可实时上榜！**
> 想知道你的显卡 / Mac 在同款硬件里排第几、离同卡第一还差多少 `tok/s`、别人是怎么调出极限速度的？
> 跑一遍本工具，自动完成 `1k / 32k / 128k` 上下文和写代码的标准化测速（可选加测 `64k / 256k`），确认上传后即可**实时登上 [本地大模型速度天梯图（itbanana.com/llm-speed）](https://itbanana.com/llm-speed)** 与 **[本地大模型配置选择器（itbanana.com/llm-hardware）](https://itbanana.com/llm-hardware)**：
> - 🏅 **立刻看到你的同卡排名 & 全榜排名**（登顶还有专属榜首战绩卡片与直达高亮链接）
> - 🏷️ **支持自由署名 & 留下一句话调优配方**（如引擎版本、KV Cache 精度、MTP 开关等），晒出你的神级调优，也让同卡玩家直接抄作业
> - 🔒 **100% 本机实测锁定硬件**，真实可信、零水分、零个人隐私采集
>
> 🧭 **还没装模型？** 不用跑命令，先打开 [本地大模型配置选择器（itbanana.com/llm-hardware）](https://itbanana.com/llm-hardware)，选好显卡和内存，就能看到预估速度和同款硬件的实测成绩。

支持所有本机运行中的 OpenAI 兼容接口（`llama.cpp`、`Strata`、`Basalt`、`vLLM`、`SGLang`、`Ollama`、`LM Studio`、`Unsloth Desktop`、`Jan`、`Atomic Chat`、`MLX`、`Splash`、`Radiance`、`Project Maya`、`Avalon`、`NInfer`、`Seppia`、`Halocline`、`Xolotl`、`qwen4_fast`、`Gufo`、`Halogen`、`Loom`、`Crimson`、`Saber`、`B-Line`、`ds4`、`FreeToken`、`colibri`、`MTPLX` 等）。

> **仅限本机实测**：为保证硬件规格 100% 真实可信，本工具仅允许在运行大模型的本机测速（`127.0.0.1` / `localhost` / 本机网卡 IP）。如果模型跑在远端 Linux 服务器上，请先 SSH 登录后直接在该服务器上运行。

---

## 快速开始（一条命令，免 Git，测完直接冲榜）

无需预先安装 Git；如果本机尚未安装 Python 3.9+，脚本会自动检测并给出中文安装指引（Windows 支持 `winget` 一键安装，macOS 支持 Homebrew，Linux 支持系统包管理器）。

**macOS / Linux：**
```bash
curl -fsSL https://raw.githubusercontent.com/oktothemoon/llm-speedtest/main/run.sh | bash
```

**Windows（PowerShell）：**
```powershell
irm https://raw.githubusercontent.com/oktothemoon/llm-speedtest/main/run.ps1 | iex
```

> ⚡ **再测一次不用找这条命令**：安装时会顺便添加短命令，以后在终端输入 `llmspeed` 即可（会自动更新到最新版，参数照常可用，如 `llmspeed --quick`）。它只放进你自己就能写入的目录，不需要管理员权限；macOS / Linux 需要修改终端配置文件时会先问你。不想要的话，运行前设置环境变量 `LLM_SPEEDTEST_NO_COMMAND=1`；想删除，删掉 `llmspeed` 这个文件（Windows 为 `llmspeed.cmd`）即可。

> 🌐 **报 `curl: (35) TLS connect error`、`unexpected eof`，或者长时间没反应？** 这是网络临时连不上 GitHub（国内网络常见），过一两分钟重新运行即可。多次失败的话，macOS / Linux 可以改用 jsDelivr 镜像：`curl -fsSL https://cdn.jsdelivr.net/gh/oktothemoon/llm-speedtest@main/run.sh | bash`。

> 🪟 **Windows 报 `基础连接已经关闭: 发送时发生错误`（英文系统为 `The underlying connection was closed`）？** 这是 Windows PowerShell 5.1 默认没开 TLS 1.2，或者网络连不上 GitHub。改用下面这条命令，它会先开启 TLS 1.2，再从 jsDelivr 镜像下载：
> ```powershell
> [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12; irm https://cdn.jsdelivr.net/gh/oktothemoon/llm-speedtest@main/run.ps1 | iex
> ```

<details>
<summary>不想管道运行？查看手动下载 / Git 克隆运行方式（方便先审计源码）</summary>

**macOS / Linux（Git）：**
```bash
cd ~ && if [ -d llm-speedtest/.git ]; then git -C llm-speedtest pull --ff-only || true; else git clone https://github.com/oktothemoon/llm-speedtest.git; fi && cd llm-speedtest && python3 speedtest.py
```

**Windows PowerShell（Git）：**
```powershell
cd $HOME; if (Test-Path llm-speedtest\.git) { git -C llm-speedtest pull --ff-only } else { git clone https://github.com/oktothemoon/llm-speedtest.git }; if (Test-Path llm-speedtest\speedtest.py) { cd llm-speedtest; python speedtest.py }
```

或者直接点击页面上方 **Code → Download ZIP** 下载源码，解压后在目录中运行 `python3 speedtest.py`（Windows 下为 `python speedtest.py`）。

</details>

首次运行会先询问界面语言（`1` 简体中文 / `2` English，直接回车 = 系统语言），选择会被记住。选错了也没关系，选完后屏幕上会用另一种语言提示怎么改：macOS / Linux 在一键命令末尾加参数，如 `curl -fsSL https://raw.githubusercontent.com/oktothemoon/llm-speedtest/main/run.sh | bash -s -- --lang en`；Windows 先设环境变量，如 `$env:LLM_SPEEDTEST_LANG="en"; irm https://raw.githubusercontent.com/oktothemoon/llm-speedtest/main/run.ps1 | iex`。改一次就会记住。

随后进入终端引导，适合本机或 SSH 终端：自动识别本机硬件、扫描端口与模型（如服务设置了 API Key 会直接引导输入）→ 按编号选择测试方式（直接回车 = 标准测速）→ 自动测速 → 查看成绩单与明文 JSON → 选填署名/调优备注 → 确认上传并生成专属上榜战绩卡片与天梯直达链接。

> 💡 **本机暂时没有运行中的模型？** 不用退出，工具会一直等着，每隔几秒自动检测一次，模型启动后自动继续（也可以手动输入端口）。还没装模型的话，输入 `q` 退出时会给出 [配置选择器](https://itbanana.com/llm-hardware) 链接，可以先看预估速度。（只打印链接，不发送任何数据；本机终端可按回车直接在浏览器打开，SSH 与 `--non-interactive` 下只打印不询问。）

---

## 进阶命令行参数（可选，主要供脚本与 AI 使用）
| 参数 | 说明 |
|---|---|
| `--cli` | 直接进入终端命令行模式（默认即为此模式） |
| `--endpoint URL` | 本机 OpenAI 兼容地址或端口号（如 `8080` 或 `http://127.0.0.1:8080/v1`，不填则自动扫描） |
| `--api-key KEY` | 本机推理服务 API Key（选填，绝不上传；交互模式下遇到 401 也会自动提示输入） |
| `--ctx 1k,32k,128k` | 自选输入上下文档位，逗号分隔、支持 `k` 缩写（默认 `1k,32k,128k`，可加 `64k`、`256k`；超限档位自动跳过；写错会直接报错，不会开测） |
| `--no-code` | 跳过代码档。第一个文字档测完后默认加测一道固定编程题（关闭思考，每轮最多 512 token）：开了 MTP / DFlash2 等推测解码时写代码明显更快，这一档在天梯图上单独成榜，不和文字档混排 |
| `--gen-tokens 256` | 每轮生成 token 上限（默认 `256`，各上下文档位统一） |
| `--quick` | 快速测速，默认 1k 测 3 轮、代码题测 1 轮。可用 `--runs` 调整 1k 轮数，不能与 `--ctx`、`--pro` 同用 |
| `--pro` | 专业模式：1k 和代码默认 5 轮（可用 `--runs` 指定 5–10 轮），32k 测 3 轮，更长的档位 1 轮；显示波动率，不重测取优 |
| `--runs 3` | 16k 以下短上下文的测速轮数，取中位数（默认 `3`；32k 及以上 1 轮） |
| `--engine` / `--quant` / `--kv-cache` / `--mtp` / `--drafter` | 推理引擎、量化版本、KV Cache 精度（`f16`/`bf16`/`fp8`/`int8`/`q8_0`/`q4_0`）、是否开启投机解码（`--mtp`，MTP / DFlash2 / Hybrid 等都算）、实际使用的草稿器（`mtp`/`dflash2`/`hybrid`/`dspark`/`eagle`/`lookup`/`off`）。都不填时会优先读推理服务自报的信息 |
| `--name` / `--note` | 选填：天梯图公开署名（≤20 字）与一句话调优备注（≤120 字），不填默认匿名。引导流程和网页里填过的署名会记在本机，下次自动带出 |
| `--anonymous` / `--client-id ID` | 不附带本地随机匿名 `client_id` / 手动指定 `client_id`（换新机时可沿用旧记录） |
| `--ram-type` / `--ram-channels` | 内存代数（`DDR4`/`DDR5` 等）与通道数 |
| `--lang zh` / `--lang en` | 界面语言（简体中文 / English），会记住本次选择；也可用环境变量 `LLM_SPEEDTEST_LANG`。不填时首次交互运行会询问，默认系统语言 |
| `--detect-only` | 仅打印本机自动识别的硬件规格并退出 |
| `--dry-run` / `--non-interactive` / `--yes` | 仅测不传 / 关闭交互向导 / 免确认直接上传 |
| `--resubmit [文件]` | 重新上传之前保存的成绩（每次测完都会自动保存到 `~/.config/llm-speedtest/results/`（Windows 为 `%APPDATA%\llm-speedtest\results\`），上传失败或暂不上传时可稍后补传；不填文件则取最近一次未上传成功的成绩）。加 `--dry-run` 只打印将要上传的 JSON；加 `--anonymous` 上传时去掉 `client_id`，本地文件不变 |

> **为什么有的成绩写着“已跳过抄题”或“已关思考”？** 有些模型一开始思考就把题目原文抄一遍。抄写很容易被投机解码猜中，测出的速度会虚高好几倍，平时聊天、写作达不到。工具发现抄题后会作废这次成绩并自动重测：短题目照常开着思考，等模型抄完再开始计速（“已跳过抄题”）；题目太长、机器较慢或模型抄个不停时，改为关闭思考重测（“已关思考”）。终端成绩单和本机网页都会标明。

---

## 隐私说明（零个人信息，欢迎交给你的 AI 审计源码）

- **绝不采集**：用户名、主机名、本地文件路径、命令行参数、API Key、MAC 地址、GPU UUID、硬件序列号、环境变量。
- **只在本机看一眼、不上传**：接口和模型名都认不出量化时，会读取占用该端口的推理进程的启动命令和它打开的权重文件名，只从中取出量化名（如 `IQ3_XXS`），命令和路径本身不保存、不上传。进程名是 `llama-server` 时，还会看一眼程序所在目录，用来区分 Avalon 和 llama.cpp，路径同样不保存、不上传。Splash 和 qwen4_fast 的接口不报版本号，会读取它们在本机的安装记录（Splash 安装目录里的 `release.json`、`~/.qwen4_fast/state.json`），只取版本号。
- **本地随机匿名 `client_id`**：首次运行时会在本地生成并保存一个纯随机 UUID（`~/.config/llm-speedtest/client_id`，不含任何机器或个人隐私），方便你日后升级显卡/内存或调优后再测速时关联历史成绩；如需完全不附带可加 `--anonymous` 或删除本地文件。
- **署名只记在本机**：填过的天梯署名保存在 `~/.config/llm-speedtest/nickname`，终端和网页共用，方便下次直接沿用；清空署名或终端里输入 `-` 即删除。加 `--anonymous` 时不会带出，`--yes` / `--non-interactive` 也不会自动使用。
- **上传前明文可见**：网页会完整展示即将发送的 JSON；终端先显示成绩单，确认上传时按 `v` 查看完整 JSON（`--dry-run`、`--yes` 和非交互运行会直接打印）。默认需你手动确认才会上传。
- **补传提醒**：你确认过上传、但因网络或服务端故障没传上去的成绩，下次在终端启动时会问你要不要补传；选择不上传的成绩不会提醒。
- **网页自动发布**：首次需要确认。勾选「以后测速完成后自动发布成绩」并成功提交后，测速机当前系统账号向同一地址提交的后续网页测速会自动发布成绩，只带选填的署名，不带备注。可在测速按钮上方关闭。共享账号请保持手动确认。
- **服务端不保存原始 IP**：接收端仅使用加盐单向哈希做每小时限流与同机去重。
- **零第三方依赖**：全部代码只有 `speedtest.py` 和 `ui.py` 两个纯 Python 标准库文件（另有测速题目文本 `prompt-corpus.txt`，取自公版的福尔摩斯小说），不放心可以直接丢给你的 AI 检查源码后再运行。

---

## 测试方法说明

开测前按编号选择测试方式，不用记参数：

| 测试方式 | 测什么 | 大约耗时 |
|---|---|---|
| **标准测速**（推荐，直接回车） | 1k 测 3 轮，代码 1–2 轮，32k、128k 各 1 轮 | 基准 |
| **快速测速**（菜单 2 或 `--quick`） | 1k 默认 3 轮，代码 1 轮 | 跳过长上下文，适合反复调参 |
| **完整测速** | 标准测速再加 64k、256k | 标准的约 3 倍 |
| **专业测速** | 档位同标准；1k 和代码 5 轮，32k 3 轮，128k 1 轮，并显示波动率 | 标准的约 1.5–2 倍 |

- 菜单里还可以选「打开网页版」，在浏览器里点选设置、看进度和成绩。通过 SSH 连接时，选后会给出一条端口转发命令，在自己的电脑上运行它就能打开网页。
- 从 32k 起，耗时较长的档位会先问你要不要继续。直接回车结束测速，跳过后续档位和自动重测，保留已有成绩。
- 快速试跑可执行 `python3 speedtest.py --quick --dry-run`。加 `--no-code` 可跳过代码题。
- 每项测试都有进度条。读题阶段推理服务不报告进度，只显示滑动动画；开始生成后根据流式输出估算进度，通过校验后才显示完成。自动复测会单独显示。
- 跑不了 128k 时自动改测 64k。
- 终端测速中按 Ctrl+C 可提前结束，已测完的成绩会保留，是否上传仍由你决定。
- 用 `--ctx` 自选档位，或加 `--non-interactive` 时不会提问。

每档显示生成速度 TG、读题速度 PP 和首字延迟 TTFT 的波动率（样本标准差除以均值，按百分比显示）。越低越稳定。单轮或均值为零时显示 —。

- **S** 要求 TG 和 PP 均为原生计时，输入输出 token 均有报告，至少 3 轮且无异常。TG 和 PP 波动率均须 ≤5%，TTFT 波动率 ≤10% 或样本标准差 ≤10ms。
- **A** 满足原生计时和计数要求，但未满足 S 的全部条件。**B** 含客户端测速。**C** 含估算 token 数量，生成速度仍可能是服务端原生值。
- 仅排除计时异常轮次（集中到达的流式输出或超出合理范围的速度），保留正常性能波动。出现异常时最高为 A。异常达到一半时整档无效，不保存或上传。

每档 JSON 包含 `mode`、`confidence`、`cv_pct`、有效轮数 `sample_count`、本批总轮数 `sample_total` 和异常记录 `excluded_runs`。标准模式若采用单次重测成绩，有效轮数显示 1/1，`runs` 仍计入之前的尝试。

- 先发 1 次短预热请求（不计入成绩），避免冷启动影响。
- 每轮 prompt 开头带有不同的随机轮次标识，防止引擎命中 KV 前缀缓存导致读题速度虚高。
- 优先读取引擎精确返回的 `timings`（`predicted_per_second` / `prompt_per_second`），同时独立记录客户端 SSE 流式测算的 `sse_tg_tps` 供服务端交叉校验。
- Ollama 自动改走原生 `/api/chat` 接口，读取引擎内部计时（`prompt_eval_duration` / `eval_duration`），并通过 `/api/ps` 读取实际分配的上下文长度，超出的档位自动跳过（Ollama 的 OpenAI 兼容接口会静默截断超长输入）。
- 用 llama.cpp 跑自带 MTP 层的模型（如 Qwen4）却没有草稿统计时，会提示：llama-server 默认不开投机解码，要加 `--spec-type draft-mtp` 才会用上。
- 引擎、版本、量化、KV Cache 精度和草稿器优先读取推理服务自报的信息（如 Strata / Maya 的 `/metrics`、`/health`（Strata 记的是引擎版本号，如 `0.1.81`，不是应用版本号 `0.2.x`；决定速度的是引擎），SGLang 的 `/get_server_info`，vLLM 的 `/version` 和 `/metrics`，Splash 的 `/status`，Ollama 的 `/api/version`、`/api/ps` 和 `/api/show`（Mac 上用 MLX 跑的 safetensors 模型记为 `mlx`，GGUF 模型记为 `llamacpp`），llama.cpp 的 `/props`（读不到时用测速回复里的 `system_fingerprint` 补版本号），LM Studio 的 `/api/v0/models`（同一个模型可能用 llama.cpp、MLX 或 Splash 跑，会发一个只生成 1 个 token 的原生请求，从回复的 `runtime` 读出实际用的引擎；用 Splash 时同时记下 Splash 版本号），Unsloth 的 `/api/inference/status`；Avalon 的进程名和 `build_info` 与 llama.cpp 相同，靠 `/props` 里模型文件名带的 `-Avalon-` 或开了 `--metrics` 后的 `avalon:` 指标认出，两样都没有时看程序是否装在 `Avalon` 目录里；Xolotl 的 `service` 仍写 `strata`，以 `service_name` 为准；qwen4_fast 的引擎、量化、投机解码模式和上下文上限都读自 `/health`，用 `--engine-cmd` 自定义启动时读不到 KV 精度，需手动填写；Gufo、Saber、B-Line、ds4、FreeToken、colibri、MTPLX 靠 `/v1/models` 的 `owned_by` 认出，Halogen、Loom、Crimson 靠 `/metrics` 的指标前缀认出；服务自报了不认识的引擎名时不猜，会把它自报的名字预填出来，由你核对或修改）。接口和模型名都没有量化信息时，再从推理进程的启动命令和权重文件名里找（Docker 里的服务、其他用户的进程读不到；同时有两种量化、分不清时不猜），还认不出才会询问：终端按引擎列出常见量化，输入编号或名称即可，回车跳过；网页版在量化输入框里提供同样的下拉建议。读哪个接口、哪个字段写在 [`probe-rules.json`](probe-rules.json) 里，脚本会尝试从天梯图服务端拉取最新版（比脚本自带的旧就不用），引擎改了字段名无需更新脚本。上传数据中的 `detected_from` 标明每项是服务自报（`server`）、实测草稿统计（`timings`）、模型名推断（`name`）、弱信号猜测（`guess`）还是用户填写（`user`）。
- 服务端返回草稿统计（`draft_n` / `draft_n_accepted`）时自动记为开启投机解码，并记录每档的草稿接受率；Strata / Basalt / Maya / Avalon 默认开启 MTP，NInfer / Seppia / Halocline / Xolotl / qwen4_fast / ds4 / FreeToken / colibri / MTPLX 也支持投机解码（qwen4_fast 的 Hybrid 是 DFlash2 + Prompt Lookup，不是 MTP），开关对成绩影响极大，服务端没报告时会先发一个很短的请求确认，仍无法确认才会询问。
- 本机同时运行多个推理服务时，会列出来让你选择要测哪一个，并提醒其它服务会占用显存 / 内存、拉低成绩。
- 多张不同型号显卡都加载了模型时（如 RTX 5090 + RTX 5060 Ti），成绩会附带 `gpu_mix` 标记为混搭配置，不按单卡排名。
- 1-bit 级极限量化（IQ1_S、IQ1_M、TQ1_0、1.58bit 等）的成绩单独进天梯图的「1-bit 极限量化」分区，不计入主榜、硬件排名和同配置排名；2-bit（Q2_K、IQ2_XXS 等）及以上照常进主榜。
- 蚂蚁集团的 Agent-Venus 是 Qwen 的微调版，成绩归入原版的榜单一起排名：Agent-Venus-35BA3B 归入 Qwen4-35B-A3B，Agent-Venus-125BA6B 归入 Qwen3.8-Flash-Next。
- 自动识别常见魔改大显存卡（例如根据 `RTX 4090` + `48GB` 显存自动映射为 `rtx4090-48`）。

## 运行自测

```bash
python3 -m unittest test_speedtest.py
python3 run_tests.py   # 同样的测试，多进程并行，快几倍
# Windows:
python -m unittest test_speedtest.py
```

## License

MIT
