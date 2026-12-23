#!/usr/bin/env bash
# llm-speedtest 一键启动脚本（macOS / Linux）
# 无需预先安装 Git；自动检测 Python 3.9+，缺失时提供指引或一键安装。
# 首次运行会询问界面语言（1 简体中文 / 2 English，直接回车 = 系统语言），选择会被记住。
# 用法:
#   curl -fsSL https://raw.githubusercontent.com/oktothemoon/llm-speedtest/main/run.sh | bash
# 可选环境变量:
#   LLM_SPEEDTEST_BASE_URL  自定义下载源（设置后只用这一个源；默认依次尝试 GitHub raw 与 jsDelivr 各节点）
#   LLM_SPEEDTEST_DIR       本地安装目录（默认 ~/llm-speedtest）
#   LLM_SPEEDTEST_LANG      界面语言 zh / en（设置后不再询问）
#   LLM_SPEEDTEST_NO_COMMAND=1  不安装短命令 llmspeed

set -euo pipefail

# 下载源按顺序尝试：国内网络常在 TLS 握手阶段被掐断 GitHub raw（curl 报 35 错误），失败就换下一个源
if [ -n "${LLM_SPEEDTEST_BASE_URL:-}" ]; then
  BASE_URLS=("${LLM_SPEEDTEST_BASE_URL%/}")
else
  BASE_URLS=(
    "https://raw.githubusercontent.com/oktothemoon/llm-speedtest/main"
    "https://cdn.jsdelivr.net/gh/oktothemoon/llm-speedtest@main"
    "https://fastly.jsdelivr.net/gh/oktothemoon/llm-speedtest@main"
    "https://gcore.jsdelivr.net/gh/oktothemoon/llm-speedtest@main"
  )
fi
INSTALL_DIR="${LLM_SPEEDTEST_DIR:-$HOME/llm-speedtest}"
OS_NAME="$(uname -s 2>/dev/null || echo unknown)"

PYTHON_BIN=""
FOUND_OLD_PYTHON=""

info()  { printf '\033[36m[llm-speedtest]\033[0m %s\n' "$*"; }
ok()    { printf '\033[32m[llm-speedtest]\033[0m %s\n' "$*"; }
warn()  { printf '\033[33m[llm-speedtest]\033[0m %s\n' "$*" >&2; }
err()   { printf '\033[31m[llm-speedtest]\033[0m %s\n' "$*" >&2; }

NO_ASK=0   # 带了 --yes 等参数时不提问

has_tty() {
  [ -e /dev/tty ] && (: </dev/tty) 2>/dev/null
}

# 界面语言：zh / en。t "中文" "English" 按当前语言输出其中一个
UI_LANG=""
t() { if [ "$UI_LANG" = "en" ]; then printf '%s' "$2"; else printf '%s' "$1"; fi; }

lang_norm() {
  case "$(printf '%s' "${1:-}" | tr '[:upper:]' '[:lower:]')" in
    zh*|cn|chinese) echo zh ;;
    en*|english) echo en ;;
    *) echo "" ;;
  esac
}

detect_system_lang() {
  local v
  for v in "${LC_ALL:-}" "${LC_MESSAGES:-}" "${LANG:-}" "${LANGUAGE:-}"; do
    case "$v" in zh*|ZH*) echo zh; return ;; esac
  done
  # macOS 终端的 LANG 常是 en_US，即使系统界面是中文；以系统首选语言为准
  if [ "$OS_NAME" = "Darwin" ] && defaults read -g AppleLanguages 2>/dev/null | sed -n '2p' | grep -Eqi '^[[:space:]]*"?zh'; then
    echo zh
    return
  fi
  echo en
}

ask_lang() {
  local def="$1" num name reply i
  if [ "$def" = "en" ]; then num=2; name="English"; else num=1; name="简体中文"; fi
  {
    echo ""
    echo "请选择语言 / Select language:"
    echo "  1) 简体中文"
    echo "  2) English"
  } >/dev/tty
  for i in 1 2 3; do
    printf '直接回车 = %s / Press Enter for %s [%s]: ' "$name" "$name" "$num" >/dev/tty
    if ! read -r reply </dev/tty; then
      echo "$def"
      return
    fi
    reply="$(printf '%s' "$reply" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')"
    case "$reply" in
      "") echo "$def"; return ;;
      1|zh*|cn) echo zh; return ;;
      2|en*) echo en; return ;;
    esac
    echo "请输入 1 或 2 / Please enter 1 or 2." >/dev/tty
  done
  echo "$def"
}

# 刚选完语言时提示怎么改回来；提示用"另一种语言"写，选错的人才看得懂。
lang_switch_hint() {
  local url="https://raw.githubusercontent.com/oktothemoon/llm-speedtest/main/run.sh"
  if [ "$UI_LANG" = "en" ]; then
    echo "✓ Selected: English (remembered)"
    echo "  选错了？想换成简体中文，请运行：curl -fsSL $url | bash -s -- --lang zh"
  else
    echo "✓ 已选择：简体中文（已记住）"
    echo "  Wrong language? To switch to English, run: curl -fsSL $url | bash -s -- --lang en"
  fi
  echo ""
}

save_lang_file() {
  if mkdir -p "$(dirname "$1")" 2>/dev/null; then
    printf '%s\n' "$2" >"$1" 2>/dev/null || true
  fi
}

# 语言按顺序决定：--lang 参数 → LLM_SPEEDTEST_LANG → 上次保存的选择 → 询问（默认系统语言）。
# 结果通过 LLM_SPEEDTEST_LANG 传给 speedtest.py，避免问两次；保存位置与 speedtest.py 相同。
choose_lang() {
  local arg prev="" want="" noask=0
  for arg in "$@"; do
    [ "$prev" = "--lang" ] && want="$arg"
    case "$arg" in
      --lang=*) want="${arg#--lang=}" ;;
      --non-interactive|--yes|-y|--detect-only) noask=1; NO_ASK=1 ;;
    esac
    prev="$arg"
  done
  local lang_file="${XDG_CONFIG_HOME:-$HOME/.config}/llm-speedtest/lang"
  local saved=""
  if [ -f "$lang_file" ]; then
    saved="$(lang_norm "$(head -n 1 "$lang_file" 2>/dev/null || true)")"
  fi
  UI_LANG="$(lang_norm "$want")"
  [ -n "$UI_LANG" ] || UI_LANG="$(lang_norm "${LLM_SPEEDTEST_LANG:-}")"
  if [ -n "$UI_LANG" ]; then
    # 参数或环境变量主动指定的语言也记住，这样选错之后改一次就行
    [ "$UI_LANG" = "$saved" ] || save_lang_file "$lang_file" "$UI_LANG"
  elif [ -n "$saved" ]; then
    UI_LANG="$saved"
  else
    local def
    def="$(detect_system_lang)"
    UI_LANG="$def"
    if [ "$noask" -eq 0 ] && has_tty; then
      UI_LANG="$(ask_lang "$def")"
      save_lang_file "$lang_file" "$UI_LANG"
      lang_switch_hint >/dev/tty
    fi
  fi
  export LLM_SPEEDTEST_LANG="$UI_LANG"
}

ask_yes_no() {
  local prompt="$1"
  local default="${2:-Y}"
  local reply=""
  if ! has_tty; then
    return 1
  fi
  if [ "$default" = "Y" ]; then
    printf '%s [Y/n]: ' "$prompt" >/dev/tty
  else
    printf '%s [y/N]: ' "$prompt" >/dev/tty
  fi
  if ! read -r reply </dev/tty; then
    return 1
  fi
  reply="$(printf '%s' "$reply" | tr '[:upper:]' '[:lower:]')"
  if [ -z "$reply" ]; then
    [ "$default" = "Y" ]
    return $?
  fi
  [ "$reply" = "y" ] || [ "$reply" = "yes" ]
}

is_macos_clt_installed() {
  [ "$OS_NAME" != "Darwin" ] || xcode-select -p >/dev/null 2>&1
}

is_macos_stub() {
  local bin_path="$1"
  [ "$OS_NAME" = "Darwin" ] && [ "$bin_path" = "/usr/bin/python3" ] && ! is_macos_clt_installed
}

check_python_candidate() {
  local cand="$1"
  [ -n "$cand" ] || return 1
  [ -x "$cand" ] || return 1
  if is_macos_stub "$cand"; then
    return 1
  fi
  local ver
  ver="$("$cand" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")' 2>/dev/null || true)"
  [ -n "$ver" ] || return 1
  if "$cand" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; then
    PYTHON_BIN="$cand"
    return 0
  fi
  if [ -z "$FOUND_OLD_PYTHON" ]; then
    FOUND_OLD_PYTHON="$ver ($cand)"
  fi
  return 1
}

find_python() {
  PYTHON_BIN=""
  FOUND_OLD_PYTHON=""
  local candidates=()
  local cmd_path

  if [ "$OS_NAME" = "Darwin" ]; then
    candidates+=(
      "/opt/homebrew/bin/python3"
      "/usr/local/bin/python3"
      "/Library/Frameworks/Python.framework/Versions/Current/bin/python3"
    )
    local fw
    for fw in /Library/Frameworks/Python.framework/Versions/3.*/bin/python3; do
      [ -x "$fw" ] && candidates+=("$fw")
    done
  fi

  local name
  for name in python3 python3.13 python3.12 python3.11 python3.10 python3.9 python; do
    cmd_path="$(command -v "$name" 2>/dev/null || true)"
    [ -n "$cmd_path" ] && candidates+=("$cmd_path")
  done

  local cand
  for cand in "${candidates[@]}"; do
    if check_python_candidate "$cand"; then
      return 0
    fi
  done
  return 1
}

guide_and_install_python() {
  echo ""
  if [ -n "$FOUND_OLD_PYTHON" ]; then
    warn "$(t "检测到当前 Python 版本过低：$FOUND_OLD_PYTHON（本工具需要 Python 3.9 及以上版本）。" "Python is too old: $FOUND_OLD_PYTHON (this tool needs Python 3.9 or newer).")"
  else
    warn "$(t "未检测到可用的 Python 3.9+ 环境（本工具基于纯 Python 标准库，无需额外第三方依赖）。" "No Python 3.9+ found (this tool only uses the Python standard library, no other dependencies).")"
  fi
  echo ""

  if [ "$OS_NAME" = "Darwin" ]; then
    if command -v brew >/dev/null 2>&1; then
      info "$(t "检测到本机已安装 Homebrew，可直接安装 Python 3.12：" "Homebrew is installed, so Python 3.12 can be installed with:")"
      echo "  brew install python@3.12"
      echo ""
      if ask_yes_no "$(t "是否现在通过 Homebrew 自动安装 Python 3.12？" "Install Python 3.12 with Homebrew now?")" "Y"; then
        brew install python@3.12 || true
        if find_python; then
          ok "$(t "Python 安装成功：" "Python installed: ")$PYTHON_BIN"
          return 0
        fi
      fi
    else
      info "$(t "macOS 安装 Python 3.9+（任选其一）：" "Install Python 3.9+ on macOS (either option):")"
      echo "  $(t "1. 推荐：前往官网下载 macOS 安装包，双击一路下一步即可：" "1. Recommended: download the macOS installer from python.org and click through it:")"
      echo "     https://www.python.org/downloads/macos/"
      echo "  $(t "2. 或在终端运行以下命令安装 Apple 命令行工具（自带 Python 3.9+）：" "2. Or install Apple's Command Line Tools (includes Python 3.9+) with:")"
      echo "     xcode-select --install"
      echo ""
      if ! is_macos_clt_installed && ask_yes_no "$(t "是否现在触发 xcode-select --install 弹窗？" "Open the xcode-select --install dialog now?")" "N"; then
        xcode-select --install || true
        info "$(t "请在弹出的系统窗口中点击「安装」，完成后重新运行本命令即可。" "Click \"Install\" in the system dialog, then run this command again.")"
        exit 1
      fi
    fi
    info "$(t "安装完成后，重新粘贴运行本命令即可开始测速。" "After installing, run this command again to start the benchmark.")"
    exit 1
  fi

  # Linux
  local sudo_cmd=""
  if [ "$(id -u)" -ne 0 ] && command -v sudo >/dev/null 2>&1; then
    sudo_cmd="sudo"
  fi

  local install_cmd=""
  if command -v apt-get >/dev/null 2>&1; then
    install_cmd="${sudo_cmd:+$sudo_cmd }apt-get update && ${sudo_cmd:+$sudo_cmd }apt-get install -y python3"
  elif command -v dnf >/dev/null 2>&1; then
    install_cmd="${sudo_cmd:+$sudo_cmd }dnf install -y python3"
  elif command -v yum >/dev/null 2>&1; then
    install_cmd="${sudo_cmd:+$sudo_cmd }yum install -y python3"
  elif command -v pacman >/dev/null 2>&1; then
    install_cmd="${sudo_cmd:+$sudo_cmd }pacman -Sy --noconfirm python"
  elif command -v zypper >/dev/null 2>&1; then
    install_cmd="${sudo_cmd:+$sudo_cmd }zypper install -y python3"
  elif command -v apk >/dev/null 2>&1; then
    install_cmd="${sudo_cmd:+$sudo_cmd }apk add --no-cache python3"
  fi

  if [ -n "$install_cmd" ]; then
    info "$(t "检测到系统包管理器，可通过以下命令安装 Python 3：" "Python 3 can be installed with your package manager:")"
    echo "  $install_cmd"
    echo ""
    if ask_yes_no "$(t "是否现在自动执行上述命令安装 Python 3？" "Run this command now to install Python 3?")" "Y"; then
      if bash -c "$install_cmd"; then
        if find_python; then
          ok "$(t "Python 安装成功：" "Python installed: ")$PYTHON_BIN"
          return 0
        fi
        warn "$(t "系统默认仓库安装的 Python 版本仍低于 3.9。" "The Python from your system repositories is still older than 3.9.")"
      else
        warn "$(t "自动安装未能完成。" "Automatic installation did not finish.")"
      fi
    fi
  fi

  echo ""
  info "$(t "请手动安装 Python 3.9+ 后重新运行本命令：" "Please install Python 3.9+ manually, then run this command again:")"
  echo "  - $(t "官网下载：" "Download: ")https://www.python.org/downloads/"
  echo "  - $(t "或使用 uv 快速获取：" "Or get it quickly with uv: ")curl -LsSf https://astral.sh/uv/install.sh | sh && uv python install 3.12"
  exit 1
}

download_file() {
  local url="$1"
  local dest="$2"
  local tmp="${dest}.tmp.$$"
  local ok_dl=0

  if command -v curl >/dev/null 2>&1; then
    # connect-timeout 覆盖 TCP + TLS 握手，握手被静默丢包时 10 秒内放弃，不会一直卡住；
    # curl 带 zlib 时请求压缩传输（文本约省 60% 流量），极少数不带 zlib 的 curl 用不了 --compressed
    local compress=()
    case "$(curl -V 2>/dev/null || true)" in
      *libz*) compress=(--compressed) ;;
    esac
    if curl -fsSL ${compress[@]+"${compress[@]}"} --connect-timeout 10 --max-time 90 -o "$tmp" "$url"; then
      ok_dl=1
    fi
  elif command -v wget >/dev/null 2>&1; then
    if wget -q --timeout=10 --tries=1 -O "$tmp" "$url"; then
      ok_dl=1
    fi
  else
    err "$(t "未找到 curl 或 wget，无法自动下载测速脚本。" "Neither curl nor wget found, cannot download the script.")"
    echo "$(t "请手动访问 https://github.com/oktothemoon/llm-speedtest 下载 speedtest.py。" "Please download speedtest.py from https://github.com/oktothemoon/llm-speedtest manually.")" >&2
    exit 1
  fi

  if [ "$ok_dl" -ne 1 ] || [ ! -s "$tmp" ]; then
    rm -f "$tmp"
    return 1
  fi
  mv -f "$tmp" "$dest"
  return 0
}

# 读出文件里的版本号，如 file_version speedtest.py CLIENT_VERSION；读不到时输出空
file_version() {
  [ -f "$1" ] || return 0
  sed -n "/^$2 = \"/{s/^[^\"]*\"\([^\"]*\)\".*/\1/p;q;}" "$1" 2>/dev/null || true
}

sync_files() {
  mkdir -p "$INSTALL_DIR"

  local git_bin=""
  git_bin="$(command -v git 2>/dev/null || true)"
  if [ "$OS_NAME" = "Darwin" ] && [ "$git_bin" = "/usr/bin/git" ] && ! is_macos_clt_installed; then
    git_bin=""
  fi

  if [ -d "$INSTALL_DIR/.git" ] && [ -n "$git_bin" ]; then
    info "$(t "检测到本地 Git 仓库（$INSTALL_DIR），正在更新..." "Found a local Git checkout ($INSTALL_DIR), updating...")"
    if "$git_bin" -C "$INSTALL_DIR" pull --ff-only >/dev/null 2>&1; then
      if [ -f "$INSTALL_DIR/speedtest.py" ]; then
        ok "$(t "已通过 Git 更新到最新版本。" "Updated to the latest version with Git.")"
        return 0
      fi
    else
      if [ -f "$INSTALL_DIR/speedtest.py" ]; then
        warn "$(t "Git 自动更新未完成（可能网络异常或存在本地修改），将继续使用本地文件。" "Git update did not finish (network problem or local changes); using the local files.")"
        return 0
      fi
    fi
  fi

  info "$(t "正在下载最新测速脚本到 $INSTALL_DIR ..." "Downloading the latest script to $INSTALL_DIR ...")"
  # speedtest.py 是必需的；ui.py（网页界面）和 prompt-corpus.txt（测速题目）从同一个源顺带下载，
  # 失败不中断：题目文件缺失时 speedtest.py 会自己再下载一次。
  # 镜像更新有先后，可能一个文件是新版、另一个还是旧版，混用会报错：版本一致才安装，否则换下一个源；
  # 都不一致时用第一个源的 speedtest.py，不装网页版
  local base="" host="" downloaded=0 version="" fallback="$INSTALL_DIR/speedtest.py.fallback"
  rm -f "$fallback"
  for base in "${BASE_URLS[@]}"; do
    host="${base#https://}"; host="${host#http://}"; host="${host%%/*}"
    info "$(t "尝试下载源：" "Trying mirror: ")$host"
    version=""
    if download_file "$base/speedtest.py" "$INSTALL_DIR/speedtest.py.new"; then
      version="$(file_version "$INSTALL_DIR/speedtest.py.new" CLIENT_VERSION)"
    fi
    # 读不到版本号说明下到的不是脚本（如网络登录页），按下载失败处理
    if [ -n "$version" ]; then
      download_file "$base/ui.py" "$INSTALL_DIR/ui.py.new" 2>/dev/null || true
      if [ "$(file_version "$INSTALL_DIR/ui.py.new" UI_VERSION)" != "$version" ]; then
        rm -f "$INSTALL_DIR/ui.py.new"
        if [ -f "$fallback" ]; then
          rm -f "$INSTALL_DIR/speedtest.py.new"
        else
          mv -f "$INSTALL_DIR/speedtest.py.new" "$fallback"
        fi
        warn "$host $(t "上的文件不完整或版本不一致（可能还没更新完），换下一个下载源..." "has missing or mismatched files (it may still be updating), trying the next mirror...")"
        continue
      fi
      mv -f "$INSTALL_DIR/speedtest.py.new" "$INSTALL_DIR/speedtest.py"
      mv -f "$INSTALL_DIR/ui.py.new" "$INSTALL_DIR/ui.py"
      # 题目文件内容固定（约 1 MB），已有就不再重复下载；内容不对时 speedtest.py 按 sha256 校验后自己重新下载
      if [ ! -s "$INSTALL_DIR/prompt-corpus.txt" ]; then
        if download_file "$base/prompt-corpus.txt" "$INSTALL_DIR/prompt-corpus.txt.new" 2>/dev/null; then
          mv -f "$INSTALL_DIR/prompt-corpus.txt.new" "$INSTALL_DIR/prompt-corpus.txt"
        else
          rm -f "$INSTALL_DIR/prompt-corpus.txt.new"
        fi
      fi
      # 短命令 llmspeed 靠它再次启动；下不到或内容不对就保留旧的，不影响这次测速
      if download_file "$base/run.sh" "$INSTALL_DIR/run.sh.new" 2>/dev/null \
          && head -n 1 "$INSTALL_DIR/run.sh.new" | grep -q '^#!.*bash' && bash -n "$INSTALL_DIR/run.sh.new" 2>/dev/null; then
        mv -f "$INSTALL_DIR/run.sh.new" "$INSTALL_DIR/run.sh"
      else
        rm -f "$INSTALL_DIR/run.sh.new"
      fi
      downloaded=1
      break
    fi
    rm -f "$INSTALL_DIR/speedtest.py.new"
    warn "$host $(t "连接失败，换下一个下载源..." "failed, trying the next mirror...")"
  done
  if [ "$downloaded" -ne 1 ] && [ -f "$fallback" ]; then
    mv -f "$fallback" "$INSTALL_DIR/speedtest.py"
    rm -f "$INSTALL_DIR/ui.py"
    downloaded=1
    warn "$(t "没有找到版本一致的网页版文件，这次只装终端测速。想用网页版，请过几小时重新运行同一条命令。" "No matching web UI file was found, so only the terminal benchmark is installed. To get the web UI, run the same command again in a few hours.")"
  fi
  rm -f "$fallback"
  if [ "$downloaded" -ne 1 ]; then
    if [ -f "$INSTALL_DIR/speedtest.py" ]; then
      warn "$(t "所有下载源都连接失败，将继续使用本地已有版本。" "All mirrors failed; using the version already on disk.")"
      return 0
    fi
    err "$(t "所有下载源都连接失败（GitHub raw 和 jsDelivr 都连不上）。" "All mirrors failed (neither GitHub raw nor jsDelivr is reachable).")"
    echo "" >&2
    echo "$(t "这通常是临时的网络波动，请过一两分钟后重新运行同一条命令。" "This is usually a temporary network issue; run the same command again in a minute or two.")" >&2
    echo "$(t "如果多次重试仍然失败：" "If it keeps failing:")" >&2
    echo "  $(t "1. 检查网络或代理设置" "1. Check your network or proxy settings")" >&2
    echo "  $(t "2. 或用浏览器打开 https://github.com/oktothemoon/llm-speedtest ，点 Code → Download ZIP，解压后运行 python3 speedtest.py" "2. Or open https://github.com/oktothemoon/llm-speedtest in a browser, click Code → Download ZIP, unzip it and run python3 speedtest.py")" >&2
    exit 1
  fi
  chmod +x "$INSTALL_DIR/speedtest.py" 2>/dev/null || true
  ok "$(t "脚本已就绪。" "Script is ready.")"
}

COMMAND_MARK="# llm-speedtest launcher"

write_command() {
  local dest="$1/llmspeed"
  {
    printf '#!/usr/bin/env bash\n%s\n' "$COMMAND_MARK"
    printf 'export LLM_SPEEDTEST_DIR=%q\n' "$INSTALL_DIR"
    printf 'exec bash "$LLM_SPEEDTEST_DIR/run.sh" "$@"\n'
  } 2>/dev/null >"$dest" && chmod +x "$dest" 2>/dev/null
}

# 安装短命令 llmspeed。优先放进已在 PATH 里、不用 sudo 就能写的目录；都没有时先问用户，同意才改终端配置文件。
# 别的软件已占用这个名字时不覆盖。任何一步失败都不影响测速。
install_command() {
  [ -f "$INSTALL_DIR/run.sh" ] && [ -z "${LLM_SPEEDTEST_NO_COMMAND:-}" ] || return 0
  local existing d rc reply line
  existing="$(command -v llmspeed 2>/dev/null || true)"
  if [ -n "$existing" ]; then
    grep -qF "$COMMAND_MARK" "$existing" 2>/dev/null || return 0
    write_command "$(dirname "$existing")" || true
    export LLM_SPEEDTEST_COMMAND=llmspeed
    return 0
  fi
  for d in "$HOME/.local/bin" "$HOME/bin" /opt/homebrew/bin /usr/local/bin; do
    case ":$PATH:" in *":$d:"*) ;; *) continue ;; esac
    if [ -d "$d" ] && [ -w "$d" ] && [ ! -e "$d/llmspeed" ] && write_command "$d"; then
      export LLM_SPEEDTEST_COMMAND=llmspeed
      ok "$(t "已添加短命令，以后再测直接输入：llmspeed" "Short command added. To run again, just type: llmspeed")"
      return 0
    fi
  done

  case "$(basename "${SHELL:-}")" in
    zsh) rc="${ZDOTDIR:-$HOME}/.zshrc" ;;
    bash)
      rc="$HOME/.bashrc"
      if [ "$OS_NAME" = "Darwin" ]; then
        rc="$HOME/.bash_profile"
        if [ ! -f "$rc" ] && [ -f "$HOME/.profile" ]; then rc="$HOME/.profile"; fi
      fi ;;
    *) return 0 ;;
  esac
  d="$HOME/.local/bin"
  line='export PATH="$HOME/.local/bin:$PATH"  # llmspeed (llm-speedtest)'
  if grep -qF "$line" "$rc" 2>/dev/null; then
    # 上次已经加过，只是当前终端还没重新打开
    if [ ! -e "$d/llmspeed" ] || grep -qF "$COMMAND_MARK" "$d/llmspeed" 2>/dev/null; then
      mkdir -p "$d" 2>/dev/null && write_command "$d" || true
    fi
    return 0
  fi
  local declined="${XDG_CONFIG_HOME:-$HOME/.config}/llm-speedtest/no_command"
  if [ "$NO_ASK" -eq 1 ] || [ -e "$declined" ] || [ -e "$d/llmspeed" ] || ! has_tty; then
    return 0
  fi
  printf '%s' "$(t "要添加短命令 llmspeed 吗？以后输入它就能再测（会在 $rc 末尾加一行）[Y/n]：" "Add the short command llmspeed to run this again? (adds one line to $rc) [Y/n]: ")" >/dev/tty
  read -r reply </dev/tty || return 0
  case "$(printf '%s' "$reply" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')" in
    ""|y|yes) ;;
    *) save_lang_file "$declined" 1; return 0 ;;
  esac
  if mkdir -p "$d" 2>/dev/null && write_command "$d" && printf '\n%s\n' "$line" 2>/dev/null >>"$rc"; then
    ok "$(t "已添加。新开一个终端窗口后，输入 llmspeed 就能再测。" "Added. Open a new terminal window, then type llmspeed to run again.")"
  else
    warn "$(t "短命令没有添加成功，不影响这次测速。" "Could not add the short command; this run is not affected.")"
  fi
}

main() {
  choose_lang "$@"

  if ! find_python; then
    guide_and_install_python
  fi

  sync_files

  cd "$INSTALL_DIR"
  INSTALL_DIR="$(pwd)"
  install_command || true
  if [ ! -t 0 ] && has_tty; then
    exec "$PYTHON_BIN" "$INSTALL_DIR/speedtest.py" "$@" </dev/tty
  else
    exec "$PYTHON_BIN" "$INSTALL_DIR/speedtest.py" "$@"
  fi
}

main "$@"
