<div align="center">
  <a href="https://itbanana.com/en/llm-speed">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="./assets/banner-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset="./assets/banner-light.svg">
      <img alt="LLM-SPEEDTEST by ITBANANA.COM" src="./assets/banner-dark.svg" width="820">
    </picture>
  </a>

  <p>
    <a href="https://itbanana.com/en/llm-speed"><img src="./assets/badge-leaderboard.svg" alt="Speed Leaderboard itbanana.com"></a>
    <img src="https://img.shields.io/badge/Python-3.9%2B-38bdf8?style=flat-square&logo=python&logoColor=white" alt="Python 3.9+">
    <img src="https://img.shields.io/badge/Dependencies-Zero-22c55e?style=flat-square" alt="Zero Dependencies">
    <img src="https://img.shields.io/badge/Platform-Windows%20%7C%20macOS%20%7C%20Linux-64748b?style=flat-square" alt="Cross Platform">
    <a href="./LICENSE"><img src="https://img.shields.io/badge/License-MIT-0ea5e9?style=flat-square" alt="MIT License"></a>
  </p>

  <p><b>A lightweight, open-source, zero-dependency tool for standardized local LLM inference speed testing</b></p>

  <p><a href="./README.md">简体中文</a> · <b>English</b></p>
</div>

> 🏆 **Get on the leaderboard as soon as you finish!**
> Want to know how your GPU / Mac ranks among the same hardware, how many `tok/s` you are behind the top result for your card, or how others squeeze out maximum speed? Run this tool once. It automatically runs a standardized benchmark across `1k / 32k / 128k` context sizes plus a coding task (`64k / 256k` optional), and once you confirm the upload you appear **in real time** on the [Local LLM Speed Leaderboard (itbanana.com/en/llm-speed)](https://itbanana.com/en/llm-speed) and the [Local LLM Hardware Picker (itbanana.com/en/llm-hardware)](https://itbanana.com/en/llm-hardware):
> - 🏅 **See your rank among the same GPU and overall right away** (reaching #1 earns a dedicated champion card and a direct highlighted link)
> - 🏷️ **Optional display name and a one-line tuning recipe** (engine version, KV cache precision, MTP on/off, etc.) so you can show off your setup and let others copy it
> - 🔒 **100% measured on your own machine with hardware locked in**: credible, no fakes, no personal data collected
>
> 🧭 **No model installed yet?** No need to run anything first. Open the [Local LLM Hardware Picker (itbanana.com/en/llm-hardware)](https://itbanana.com/en/llm-hardware), choose your GPU and RAM, and see estimated speeds plus real results from the same hardware.

Works with any locally running OpenAI-compatible server (`llama.cpp`, `Strata`, `Basalt`, `vLLM`, `SGLang`, `Ollama`, `LM Studio`, `Unsloth Desktop`, `Jan`, `Atomic Chat`, `MLX`, `Splash`, `Radiance`, `Project Maya`, `Avalon`, `NInfer`, `Seppia`, `Halocline`, `Xolotl`, `qwen4_fast`, `Gufo`, `Halogen`, `Loom`, `Crimson`, `Saber`, `B-Line`, `ds4`, `FreeToken`, `colibri`, `MTPLX`, and more).

> **Local machine only**: to keep hardware specs 100% trustworthy, the tool only allows testing on the machine that is running the model (`127.0.0.1` / `localhost` / the machine's own NIC IP). If your model runs on a remote Linux server, SSH into that server first and run the tool there.

> **Note**: the terminal guide is available in English (pick `2` on first run, or pass `--lang en`). The leaderboard and hardware picker have English pages too ([itbanana.com/en/llm-speed](https://itbanana.com/en/llm-speed)).

---

## Quick Start (one command, no Git needed, straight to the leaderboard)

Git is not required. If Python 3.9+ is not installed, the script detects this and gives install instructions (`winget` on Windows, Homebrew on macOS, the system package manager on Linux).

**macOS / Linux:**
```bash
curl -fsSL https://raw.githubusercontent.com/oktothemoon/llm-speedtest/main/run.sh | bash
```

**Windows (PowerShell):**
```powershell
irm https://raw.githubusercontent.com/oktothemoon/llm-speedtest/main/run.ps1 | iex
```

> ⚡ **No need to look up this command again**: the installer also adds a short command, so next time just type `llmspeed` (it updates itself, and options work as usual, e.g. `llmspeed --quick`). It only goes into a folder you can already write to, without admin rights; on macOS / Linux it asks before touching your shell profile. To skip it, set `LLM_SPEEDTEST_NO_COMMAND=1` before running; to remove it, delete the `llmspeed` file (`llmspeed.cmd` on Windows).

> 🌐 **Seeing `curl: (35) TLS connect error` / `unexpected eof`, or the command just hangs?** Your network temporarily can't reach GitHub (common in mainland China); wait a minute or two and run it again. If it keeps failing on macOS / Linux, use the jsDelivr mirror: `curl -fsSL https://cdn.jsdelivr.net/gh/oktothemoon/llm-speedtest@main/run.sh | bash`.

> 🪟 **Windows says `The underlying connection was closed: An unexpected error occurred on a send`?** Windows PowerShell 5.1 doesn't enable TLS 1.2 by default, or your network can't reach GitHub. Use this command instead: it enables TLS 1.2 first, then downloads from the jsDelivr mirror:
> ```powershell
> [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12; irm https://cdn.jsdelivr.net/gh/oktothemoon/llm-speedtest@main/run.ps1 | iex
> ```

<details>
<summary>Prefer not to pipe into a shell? Manual download / Git clone (so you can audit the source first)</summary>

**macOS / Linux (Git):**
```bash
cd ~ && if [ -d llm-speedtest/.git ]; then git -C llm-speedtest pull --ff-only || true; else git clone https://github.com/oktothemoon/llm-speedtest.git; fi && cd llm-speedtest && python3 speedtest.py
```

**Windows PowerShell (Git):**
```powershell
cd $HOME; if (Test-Path llm-speedtest\.git) { git -C llm-speedtest pull --ff-only } else { git clone https://github.com/oktothemoon/llm-speedtest.git }; if (Test-Path llm-speedtest\speedtest.py) { cd llm-speedtest; python speedtest.py }
```

Or click **Code → Download ZIP** at the top of the GitHub page, unzip, and run `python3 speedtest.py` in the folder (`python speedtest.py` on Windows).

</details>

On first run it asks for the UI language (`1` 简体中文 / `2` English; press Enter for your system language). The choice is remembered. Picked the wrong one? Right after you choose, the screen shows how to switch, in the other language. On macOS / Linux add the option to the one-line command, e.g. `curl -fsSL https://raw.githubusercontent.com/oktothemoon/llm-speedtest/main/run.sh | bash -s -- --lang en`. On Windows set the environment variable first, e.g. `$env:LLM_SPEEDTEST_LANG="en"; irm https://raw.githubusercontent.com/oktothemoon/llm-speedtest/main/run.ps1 | iex`. Either way the new choice is remembered.

Then you get a guided terminal flow (works locally or over SSH): it detects your hardware, scans ports and models (and prompts for an API key if the server needs one) → lets you pick a test by number (Enter = standard) → runs it → shows the scorecard and the plain-text JSON → optional display name / tuning note → confirm to upload and get your personal result card and a direct leaderboard link.

> 💡 **No model running on this machine?** Before exiting, the tool prints a link to the [Hardware Picker](https://itbanana.com/en/llm-hardware) so you can check estimated speeds first, then come back and run a real test once a model is installed. (It only prints the link and sends no data. In a local terminal, press Enter to open it in your browser; over SSH and with `--non-interactive` it only prints.)

---

## Advanced CLI Options (optional, mainly for scripts and AI agents)
| Option | Description |
|---|---|
| `--cli` | Go straight to terminal CLI mode (this is already the default) |
| `--endpoint URL` | Local OpenAI-compatible URL or port (e.g. `8080` or `http://127.0.0.1:8080/v1`); auto-scans if omitted |
| `--api-key KEY` | API key for the local server (optional, never uploaded; in interactive mode a 401 also triggers a prompt) |
| `--ctx 1k,32k,128k` | Choose input context sizes, comma-separated, `k` suffix supported (default `1k,32k,128k`; `64k` and `256k` can be added; sizes beyond the server limit are skipped; an invalid value stops with an error before testing) |
| `--no-code` | Skip the code tier. A fixed coding task runs by default after the first text tier (thinking off, up to 512 tokens a run): with speculative decoding such as MTP / DFlash2, code is much faster, so this tier has its own board on the leaderboard and is never mixed with the text tiers |
| `--gen-tokens 256` | Max generated tokens per run (default `256`, same for every context size) |
| `--quick` | Quick test with three 1k runs by default and one code run. Use `--runs` to adjust 1k. Incompatible with `--ctx` and `--pro`. |
| `--pro` | Pro mode: 5 runs for 1k and code (`--runs` sets 5–10), 3 for 32k, 1 for longer sizes. Shows variation, no best-of retries |
| `--runs 3` | Runs for contexts under 16k, median is reported (default `3`; 1 run at 32k and above) |
| `--engine` / `--quant` / `--kv-cache` / `--mtp` / `--drafter` | Inference engine, quantization, KV cache precision (`f16`/`bf16`/`fp8`/`int8`/`q8_0`/`q4_0`), whether speculative decoding is on (`--mtp`, whichever drafter: MTP, DFlash2, Hybrid, etc.), and which drafter runs (`mtp`/`dflash2`/`hybrid`/`dspark`/`eagle`/`lookup`/`off`). When left out, the server's own report is used first |
| `--name` / `--note` | Optional public display name (≤20 chars) and one-line tuning note (≤120 chars) for the leaderboard; anonymous by default. A name typed in the wizard or web page is remembered on this machine |
| `--anonymous` / `--client-id ID` | Do not attach the local random anonymous `client_id` / set a `client_id` manually (reuse your old record on a new machine) |
| `--ram-type` / `--ram-channels` | RAM generation (`DDR4`/`DDR5`, etc.) and channel count |
| `--lang en` / `--lang zh` | UI language (English / Simplified Chinese), remembered for later runs; the `LLM_SPEEDTEST_LANG` environment variable works too. If omitted, the first interactive run asks, defaulting to your system language |
| `--detect-only` | Print the auto-detected hardware specs and exit |
| `--dry-run` / `--non-interactive` / `--yes` | Test without uploading / disable the interactive wizard / upload without confirmation |
| `--resubmit [file]` | Re-upload a previously saved result. Every result is saved automatically to `~/.config/llm-speedtest/results/` (`%APPDATA%\llm-speedtest\results\` on Windows), so you can resubmit later if an upload failed or you skipped it. Without a file, the latest result that was not uploaded successfully is used. Add `--dry-run` to only print the JSON that would be uploaded, or `--anonymous` to upload without the `client_id` (the local file is not changed) |

> **Why does a result say "copied part skipped" or "thinking off"?** Some models begin their thinking by retyping the prompt. Speculative decoding guesses copied text almost perfectly, so the measured speed can be several times higher than normal chat or writing. When the tool detects this, it discards the run and repeats the tier. For short prompts thinking stays on and timing starts once the copy is finished ("copied part skipped"). For long prompts, slow machines or a model that never stops copying, thinking is turned off instead ("thinking off"). Both are labelled in the terminal results and the local web page.

---

## Privacy (zero personal information — feel free to have your AI audit the source)

- **Never collected**: username, hostname, local file paths, command-line arguments, API keys, MAC address, GPU UUID, hardware serial numbers, environment variables.
- **Looked at locally, never uploaded**: when neither the API nor the model name reveals the quant, the tool reads the command line of the inference process on that port and the names of the weight files it has open, and takes only the quant name from them (e.g. `IQ3_XXS`). The command and paths themselves are neither saved nor uploaded. When the process is named `llama-server`, the folder the program is in is also looked at to tell Avalon from llama.cpp; that path is not saved or uploaded either. Splash and qwen4_fast do not report a version over their API, so it is read from their install records on this machine (`release.json` in the Splash install folder, `~/.qwen4_fast/state.json`); only the version is taken.
- **Local random anonymous `client_id`**: on first run a purely random UUID is generated and stored locally (`~/.config/llm-speedtest/client_id`; it contains nothing about your machine or identity) so your results can be linked when you later upgrade your GPU/RAM or retune. Add `--anonymous` or delete the file to avoid attaching it.
- **Plain text before upload**: the web page shows the exact JSON that will be sent. The terminal shows the results first; press `v` when asked to upload to see the full JSON (`--dry-run`, `--yes` and non-interactive runs print it directly). By default nothing is uploaded until you confirm.
- **Upload reminder**: if an upload you confirmed fails because of a network or server problem, the terminal offers to upload it next time you start. Results you chose not to upload are never brought up.
- **Your display name is only remembered locally** in `~/.config/llm-speedtest/nickname`, shared by the terminal and the web page. Clear the field, or type `-` in the terminal, to delete it. It is not filled in with `--anonymous`, and `--yes` / `--non-interactive` never use it automatically.
- **Web auto-upload** is opt-in after a successful manual submission. Future web runs for the same OS account and destination submit automatically with the optional nickname but without notes. Turn it off above the run button. Keep manual confirmation on shared accounts.
- **No raw IP stored server-side**: the server only uses a salted one-way hash for hourly rate limiting and de-duplication.
- **Zero third-party dependencies**: all code lives in two pure-Python standard-library files, `speedtest.py` and `ui.py` (plus the benchmark text `prompt-corpus.txt`, taken from public-domain Sherlock Holmes stories). If in doubt, hand them to your AI to review before running.

---

## Methodology

Pick a test by number before it starts; no flags to remember:

| Test | What runs | Rough time |
|---|---|---|
| **Standard** (recommended, just press Enter) | 1k x3, code x1–2, 32k and 128k x1 | Baseline |
| **Quick** (menu 2 or `--quick`) | Three 1k runs by default and one code run | Skips long contexts for faster tuning |
| **Full** | Standard plus 64k and 256k | About 3x standard |
| **Pro** | Same sizes; 1k and code x5, 32k x3, 128k x1, with variation shown | About 1.5–2x standard |

- The menu also offers the web page, where you pick settings and see progress and results in the browser. Over SSH it prints a port-forwarding command to run on your own computer so you can open the page there.
- From 32k onward, you are asked before a tier that takes a while. Press Enter to keep completed results and skip all remaining tiers and retries.
- Try `python3 speedtest.py --quick --dry-run` for a local quick test. Add `--no-code` to skip code.
- Every test has a progress bar. Servers report no progress while reading the prompt, so it only animates then; during generation it estimates progress from streamed output. Only validated results show as complete. Automatic retries have their own rows.
- If 128k does not fit, 64k is tested instead.
- In the terminal, Ctrl+C stops early and keeps finished results. Uploading is still your choice.
- No questions are asked when you choose sizes with `--ctx` or use `--non-interactive`.

CV is sample standard deviation divided by the mean, in percent, for TG, PP and TTFT. Lower is steadier. A single sample or zero mean gives —.

- **S** requires native TG and PP timings, reported input and output counts, at least three clean runs and no exclusions. TG and PP CV must each be ≤5%. TTFT needs CV ≤10% or sample standard deviation ≤10ms.
- **A** meets the native timing and count requirements but misses an S condition. **B** includes client timing. **C** includes estimated counts even when generation speed is native.
- Only invalid timings (buffered bursts or implausible speeds) are excluded. Normal variability remains. Any exclusion caps the grade at A. If at least half the runs are invalid, the tier is discarded before saving or uploading.

Each tier includes `mode`, `confidence`, `cv_pct`, valid `sample_count`, batch size `sample_total` and `excluded_runs`. A winning single retry in standard mode shows 1/1 while `runs` includes earlier attempts.

- One short warm-up request is sent first (not counted) so cold starts do not skew results.
- Each run's prompt starts with a different random run marker, preventing the engine from hitting its KV prefix cache and inflating prompt-processing speed.
- Exact `timings` returned by the engine (`predicted_per_second` / `prompt_per_second`) are preferred; the client-side SSE-measured `sse_tg_tps` is also recorded independently for server-side cross-checking.
- For Ollama the tool switches to the native `/api/chat` endpoint and reads the engine's internal timings (`prompt_eval_duration` / `eval_duration`), and reads the actually allocated context length from `/api/ps`; larger sizes are skipped automatically (Ollama's OpenAI-compatible endpoint silently truncates oversized input).
- When llama.cpp runs a model that ships MTP layers (such as Qwen4) and no draft stats come back, the tool points out that llama-server leaves speculative decoding off unless started with `--spec-type draft-mtp`.
- Engine, version, quantization, KV cache precision and drafter are read from what the inference server reports about itself first (Strata / Maya `/metrics` and `/health` (for Strata this is the engine version, such as `0.1.81`, not the app version `0.2.x`; the engine is what sets the speed), SGLang `/get_server_info`, vLLM `/version` and `/metrics`, Splash `/status`, Ollama `/api/version`, `/api/ps` and `/api/show` (safetensors models that Ollama runs on MLX on a Mac are recorded as `mlx`, GGUF models as `llamacpp`), llama.cpp `/props` (when it cannot be read, the version comes from `system_fingerprint` in the test replies), LM Studio `/api/v0/models` (one model may run on llama.cpp, MLX or Splash, so one native 1-token request reads the engine actually used from the reply's `runtime`; with Splash its version is recorded too), Unsloth `/api/inference/status`; Avalon has llama.cpp's process name and `build_info`, so it is recognized by the `-Avalon-` in the model file name in `/props`, or by its `avalon:` metrics when started with `--metrics`, or failing both by the program sitting in an `Avalon` folder; Xolotl still reports `strata` as its `service`, so its `service_name` is used; qwen4_fast's engine, quant, speculation mode and context limit all come from `/health`, but its KV precision is not reported when it is started with a custom `--engine-cmd`, so enter it by hand; Gufo, Saber, B-Line, ds4, FreeToken, colibri and MTPLX are recognized by `owned_by` in `/v1/models`, and Halogen, Loom and Crimson by their metric prefixes in `/metrics`; when a server names itself as an unknown engine, it is not guessed: the name it reports is pre-filled for you to check or change). When neither the API nor the model name has the quant, it is looked up in the inference process's command line and weight file names (not possible for servers in Docker or run by another user; with two different quants it does not guess), and you are asked only if that fails too: the terminal lists common quants for your engine, so you can enter a number or a name (Enter skips), and the web UI suggests the same list in the quantization box. Which endpoint and field to read lives in [`probe-rules.json`](probe-rules.json); the script tries to fetch the latest copy from the leaderboard server (ignored when older than the built-in one), so an engine renaming a field needs no script update. `detected_from` in the uploaded data says whether each value was reported by the server (`server`), seen in draft stats while testing (`timings`), parsed from the model name (`name`), guessed from weak signals (`guess`) or typed by the user (`user`).
- When the server returns draft stats (`draft_n` / `draft_n_accepted`), speculative decoding is recorded as on along with the per-size draft acceptance rate. Strata / Basalt / Maya / Avalon enable MTP by default, and NInfer / Seppia / Halocline / Xolotl / qwen4_fast / ds4 / FreeToken / colibri / MTPLX support speculative decoding too (qwen4_fast's Hybrid is DFlash2 + Prompt Lookup, not MTP); because the switch affects results enormously, a very short request checks it first when the server does not report it, and you are asked only if it still cannot be confirmed.
- When several inference servers run on the machine at once, they are listed for you to pick one, with a warning that the others take VRAM / RAM and lower the scores.
- If several different GPU models all hold the model (e.g. RTX 5090 + RTX 5060 Ti), the result is tagged with `gpu_mix` as a mixed setup and is not ranked as a single card.
- Results on 1-bit-class quants (IQ1_S, IQ1_M, TQ1_0, 1.58-bit…) go to a separate "1-bit extreme quants" section of the leaderboard and do not count toward the main board, hardware ranking or same-setup rank; 2-bit (Q2_K, IQ2_XXS…) and above stay on the main board.
- Ant Group’s Agent-Venus models are Qwen fine-tunes and are ranked on the board of the model they are based on: Agent-Venus-35BA3B on Qwen4-35B-A3B, Agent-Venus-125BA6B on Qwen3.8-Flash-Next.
- Common modded large-VRAM cards are recognized automatically (e.g. `RTX 4090` + `48GB` maps to `rtx4090-48`).

## Running the Self-Tests

```bash
python3 -m unittest test_speedtest.py
python3 run_tests.py   # the same tests in parallel processes, several times faster
# Windows:
python -m unittest test_speedtest.py
```

## License

MIT
