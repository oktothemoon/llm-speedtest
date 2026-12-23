#Requires -Version 5.1
# llm-speedtest 一键启动脚本（Windows PowerShell）
# 无需预先安装 Git；自动检测 Python 3.9+（避开微软商店空壳），缺失时提供指引或 winget 自动安装。
# 首次运行会询问界面语言（1 简体中文 / 2 English，直接回车 = 系统语言），选择会被记住。
# 用法:
#   irm https://raw.githubusercontent.com/oktothemoon/llm-speedtest/main/run.ps1 | iex
# 可选环境变量:
#   $env:LLM_SPEEDTEST_BASE_URL  自定义下载源（设置后只用这一个源；默认依次尝试 GitHub raw 与 jsDelivr 各节点）
#   $env:LLM_SPEEDTEST_DIR       本地安装目录（默认 $HOME\llm-speedtest）
#   $env:LLM_SPEEDTEST_LANG      界面语言 zh / en（设置后不再询问，并记住这次的选择）
#   $env:LLM_SPEEDTEST_NO_COMMAND=1  不安装短命令 llmspeed

function Invoke-LlmSpeedtest {
    param(
        [Parameter(ValueFromRemainingArguments = $true)]
        [string[]]$ForwardArgs
    )

    $ErrorActionPreference = "Stop"

    try {
        [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    } catch {}

    try {
        [Net.ServicePointManager]::SecurityProtocol = `
            [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    } catch {}

    # 下载源按顺序尝试：国内网络常在 TLS 握手阶段被掐断 GitHub raw，失败就换下一个源
    $BaseUrls = if ($env:LLM_SPEEDTEST_BASE_URL) {
        @($env:LLM_SPEEDTEST_BASE_URL.TrimEnd('/'))
    } else {
        @(
            "https://raw.githubusercontent.com/oktothemoon/llm-speedtest/main",
            "https://cdn.jsdelivr.net/gh/oktothemoon/llm-speedtest@main",
            "https://fastly.jsdelivr.net/gh/oktothemoon/llm-speedtest@main",
            "https://gcore.jsdelivr.net/gh/oktothemoon/llm-speedtest@main"
        )
    }

    $InstallDir = if ($env:LLM_SPEEDTEST_DIR) {
        $env:LLM_SPEEDTEST_DIR
    } else {
        Join-Path $HOME "llm-speedtest"
    }

    function Write-Info([string]$Msg) { Write-Host "[llm-speedtest] $Msg" -ForegroundColor Cyan }
    function Write-Ok([string]$Msg)   { Write-Host "[llm-speedtest] $Msg" -ForegroundColor Green }
    function Write-Warn([string]$Msg) { Write-Host "[llm-speedtest] $Msg" -ForegroundColor Yellow }
    function Write-Err([string]$Msg)  { Write-Host "[llm-speedtest] $Msg" -ForegroundColor Red }

    # --- 界面语言：--lang 参数 → LLM_SPEEDTEST_LANG → 上次保存的选择 → 询问（默认系统语言） ---
    # 结果通过 LLM_SPEEDTEST_LANG 传给 speedtest.py，避免问两次；保存位置与 speedtest.py 相同。
    function Get-NormLang([string]$Value) {
        if (-not $Value) { return $null }
        $s = $Value.Trim().ToLower()
        if ($s.StartsWith("zh") -or $s -in @("cn", "chinese")) { return "zh" }
        if ($s.StartsWith("en") -or $s -eq "english") { return "en" }
        return $null
    }

    $script:UiLang = "zh"
    function Tr([string]$Zh, [string]$En) {
        if ($script:UiLang -eq "en") { return $En }
        return $Zh
    }

    $langWanted = $null
    $noAsk = $false
    for ($i = 0; $i -lt $ForwardArgs.Count; $i++) {
        $a = $ForwardArgs[$i]
        if ($a -eq "--lang" -and $i + 1 -lt $ForwardArgs.Count) { $langWanted = $ForwardArgs[$i + 1] }
        elseif ($a -like "--lang=*") { $langWanted = $a.Substring(7) }
        elseif ($a -in @("--non-interactive", "--yes", "-y", "--detect-only")) { $noAsk = $true }
    }
    $langBase = if ($env:APPDATA) { $env:APPDATA } else { Join-Path $HOME ".config" }
    $langFile = Join-Path (Join-Path $langBase "llm-speedtest") "lang"
    function Save-LangFile([string]$Value) {
        try {
            New-Item -ItemType Directory -Path (Split-Path $langFile) -Force | Out-Null
            Set-Content -Path $langFile -Value $Value -Encoding ASCII
        } catch {}
    }
    $savedLang = $null
    if (Test-Path $langFile) {
        try { $savedLang = Get-NormLang ((Get-Content $langFile -TotalCount 1 -ErrorAction Stop) | Out-String) } catch {}
    }
    $chosen = Get-NormLang $langWanted
    if (-not $chosen) { $chosen = Get-NormLang $env:LLM_SPEEDTEST_LANG }
    if ($chosen) {
        # 参数或环境变量主动指定的语言也记住；irm | iex 无法带参数，选错后只能靠环境变量改
        if ($chosen -ne $savedLang) { Save-LangFile $chosen }
    } elseif ($savedLang) {
        $chosen = $savedLang
    } else {
        $sysLang = "en"
        try { if ((Get-UICulture).Name.ToLower().StartsWith("zh")) { $sysLang = "zh" } } catch {}
        $chosen = $sysLang
        $canAsk = $false
        try { $canAsk = -not [Console]::IsInputRedirected } catch {}
        if (-not $noAsk -and $canAsk) {
            $defNum = if ($sysLang -eq "en") { "2" } else { "1" }
            $defName = if ($sysLang -eq "en") { "English" } else { "简体中文" }
            Write-Host ""
            Write-Host "请选择语言 / Select language:"
            Write-Host "  1) 简体中文"
            Write-Host "  2) English"
            for ($try = 0; $try -lt 3; $try++) {
                $ans = ""
                try { $ans = Read-Host "直接回车 = $defName / Press Enter for $defName [$defNum]" } catch { break }
                $ans = "$ans".Trim().ToLower()
                if ($ans -eq "") { break }
                if ($ans -eq "1") { $chosen = "zh"; break }
                if ($ans -eq "2") { $chosen = "en"; break }
                $picked = Get-NormLang $ans
                if ($picked) { $chosen = $picked; break }
                Write-Host "请输入 1 或 2 / Please enter 1 or 2."
            }
            Save-LangFile $chosen
            # 提示用"另一种语言"写，选错的人才看得懂
            $psUrl = "https://raw.githubusercontent.com/oktothemoon/llm-speedtest/main/run.ps1"
            if ($chosen -eq "en") {
                Write-Host "✓ Selected: English (remembered)" -ForegroundColor Green
                Write-Host "  选错了？想换成简体中文，请运行：`$env:LLM_SPEEDTEST_LANG=`"zh`"; irm $psUrl | iex"
            } else {
                Write-Host "✓ 已选择：简体中文（已记住）" -ForegroundColor Green
                Write-Host "  Wrong language? To switch to English, run: `$env:LLM_SPEEDTEST_LANG=`"en`"; irm $psUrl | iex"
            }
            Write-Host ""
        }
    }
    $script:UiLang = $chosen

    $script:FoundOldPython = $null

    function Test-PythonCandidate {
        param(
            [string]$Exe,
            [string[]]$Prefix = @()
        )
        if (-not $Exe) { return $null }
        if ($Exe -like "*\WindowsApps\*") { return $null }
        if (-not (Test-Path $Exe -ErrorAction SilentlyContinue)) { return $null }

        try {
            $verOut = & $Exe @Prefix -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>$null
            if ($LASTEXITCODE -ne 0 -or -not $verOut) { return $null }
            $verStr = ($verOut | Select-Object -First 1).ToString().Trim()
            & $Exe @Prefix -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)" 2>$null
            if ($LASTEXITCODE -eq 0) {
                return @{ Exe = $Exe; Prefix = $Prefix; Version = $verStr }
            }
            if (-not $script:FoundOldPython) {
                $script:FoundOldPython = "$verStr ($Exe)"
            }
        } catch {}
        return $null
    }

    function Find-Python {
        $script:FoundOldPython = $null

        # 1. PATH 中的 py / python / python3（跳过 WindowsApps 微软商店空壳）
        $cmdPy = Get-Command py -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($cmdPy -and $cmdPy.Source) {
            $res = Test-PythonCandidate -Exe $cmdPy.Source -Prefix @("-3")
            if ($res) { return $res }
        }

        foreach ($name in @("python", "python3")) {
            $cmd = Get-Command $name -ErrorAction SilentlyContinue | Select-Object -First 1
            if ($cmd -and $cmd.Source) {
                $res = Test-PythonCandidate -Exe $cmd.Source
                if ($res) { return $res }
            }
        }

        # 2. 常见官方安装路径（处理刚装完还没刷新 PATH 的情况）
        $searchRoots = @(
            (Join-Path $env:LOCALAPPDATA "Programs\Python"),
            $env:ProgramFiles,
            ${env:ProgramFiles(x86)}
        ) | Where-Object { $_ -and (Test-Path $_) }

        foreach ($root in $searchRoots) {
            $dirs = Get-ChildItem -Path $root -Directory -Filter "Python3*" -ErrorAction SilentlyContinue |
                Sort-Object Name -Descending
            foreach ($d in $dirs) {
                $exe = Join-Path $d.FullName "python.exe"
                $res = Test-PythonCandidate -Exe $exe
                if ($res) { return $res }
            }
        }

        return $null
    }

    function Refresh-SessionPath {
        $machinePath = [Environment]::GetEnvironmentVariable("Path", "Machine")
        $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
        $parts = @($machinePath, $userPath) | Where-Object { $_ }
        if ($parts.Count -gt 0) {
            $env:Path = $parts -join ";"
        }
    }

    function Show-ManualPythonGuide {
        Write-Host ""
        Write-Info (Tr "请按以下步骤安装 Python 3.9+（约 1 分钟）：" "Install Python 3.9+ like this (about 1 minute):")
        Write-Host ("  " + (Tr "1. 打开官方下载页：" "1. Open the official download page: ") + "https://www.python.org/downloads/windows/")
        Write-Host ("  " + (Tr "2. 运行安装包时，务必勾选底部的 [Add python.exe to PATH]，再点 Install Now" "2. In the installer, tick [Add python.exe to PATH] at the bottom, then click Install Now")) -ForegroundColor Yellow
        Write-Host ("  " + (Tr "3. 安装完成后，重新打开一个 PowerShell 窗口，再次粘贴运行本命令即可。" "3. When done, open a new PowerShell window and run this command again."))
        Write-Host ""
    }

    # 读出文件里的版本号；文件不存在或读不到时返回空字符串
    function Get-FileVersion {
        param(
            [string]$Path,
            [string]$Name
        )
        if (-not (Test-Path $Path)) { return "" }
        $hit = Select-String -Path $Path -Pattern ('^' + $Name + ' = "([^"]+)"') | Select-Object -First 1
        if ($hit) { return $hit.Matches[0].Groups[1].Value }
        return ""
    }

    function Download-FileSafe {
        param(
            [string]$Url,
            [string]$Dest
        )
        $tmp = "$Dest.tmp.$PID"
        # Windows PowerShell 5.1 的 Invoke-WebRequest 边下边刷进度条，会把下载拖慢好几倍
        $oldProgress = $ProgressPreference
        $ProgressPreference = 'SilentlyContinue'
        try {
            $iwrParams = @{
                Uri     = $Url
                OutFile = $tmp
                TimeoutSec = 60
            }
            if ($PSVersionTable.PSVersion.Major -lt 6) {
                $iwrParams["UseBasicParsing"] = $true
            }
            Invoke-WebRequest @iwrParams
            if ((Test-Path $tmp) -and ((Get-Item $tmp).Length -gt 0)) {
                Move-Item -Path $tmp -Destination $Dest -Force
                return $true
            }
        } catch {
        } finally {
            $ProgressPreference = $oldProgress
        }
        if (Test-Path $tmp) {
            Remove-Item -Path $tmp -Force -ErrorAction SilentlyContinue
        }
        return $false
    }

    # --- 第 1 步：检测或引导安装 Python 3.9+ ---
    $py = Find-Python
    if (-not $py) {
        Write-Host ""
        if ($script:FoundOldPython) {
            Write-Warn (Tr "检测到当前 Python 版本过低：$($script:FoundOldPython)（本工具需要 Python 3.9 及以上版本）。" "Python is too old: $($script:FoundOldPython) (this tool needs Python 3.9 or newer).")
        } else {
            Write-Warn (Tr "未检测到可用的 Python 3.9+ 环境（本工具基于纯 Python 标准库，无需额外第三方依赖）。" "No Python 3.9+ found (this tool only uses the Python standard library, no other dependencies).")
        }

        $winget = Get-Command winget -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($winget) {
            Write-Host ""
            Write-Info (Tr "检测到系统自带 winget，可一键安装官方 Python 3.12（用户级安装，不影响系统）：" "winget is available and can install the official Python 3.12 for your user only:")
            Write-Host "  winget install -e --id Python.Python.3.12 --scope user"
            Write-Host ""
            $ans = ""
            try {
                $ans = Read-Host (Tr "是否现在使用 winget 自动安装 Python 3.12？[Y/n]" "Install Python 3.12 with winget now? [Y/n]")
            } catch {
                $ans = "n"
            }
            if ([string]::IsNullOrWhiteSpace($ans) -or $ans.Trim().ToLower() -in @("y", "yes")) {
                Write-Info (Tr "正在通过 winget 安装 Python 3.12，请稍候..." "Installing Python 3.12 with winget, please wait...")
                try {
                    & winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
                } catch {}
                Refresh-SessionPath
                $py = Find-Python
                if ($py) {
                    Write-Ok (Tr "Python $($py.Version) 安装成功：$($py.Exe)" "Python $($py.Version) installed: $($py.Exe)")
                } else {
                    Write-Warn (Tr "winget 安装未生效或需要新终端才能生效。" "The winget install did not take effect, or needs a new terminal.")
                    Show-ManualPythonGuide
                    return
                }
            } else {
                Show-ManualPythonGuide
                return
            }
        } else {
            Show-ManualPythonGuide
            return
        }
    }

    # --- 第 2 步：获取 / 更新 speedtest.py（ui.py 可选）（无需 Git） ---
    if (-not (Test-Path $InstallDir)) {
        New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
    }

    $speedtestPath = Join-Path $InstallDir "speedtest.py"
    $uiPath = Join-Path $InstallDir "ui.py"
    $gitDir = Join-Path $InstallDir ".git"
    $gitCmd = Get-Command git -ErrorAction SilentlyContinue | Select-Object -First 1
    $syncedByGit = $false

    if ((Test-Path $gitDir) -and $gitCmd) {
        Write-Info (Tr "检测到本地 Git 仓库（$InstallDir），正在更新..." "Found a local Git checkout ($InstallDir), updating...")
        try {
            & git -C $InstallDir pull --ff-only 2>$null | Out-Null
            if ($LASTEXITCODE -eq 0 -and (Test-Path $speedtestPath)) {
                Write-Ok (Tr "已通过 Git 更新到最新版本。" "Updated to the latest version with Git.")
                $syncedByGit = $true
            }
        } catch {}
        if (-not $syncedByGit -and (Test-Path $speedtestPath)) {
            Write-Warn (Tr "Git 自动更新未完成（可能网络异常或存在本地修改），将继续使用本地文件。" "Git update did not finish (network problem or local changes); using the local files.")
            $syncedByGit = $true
        }
    }

    if (-not $syncedByGit) {
        Write-Info (Tr "正在下载最新测速脚本到 $InstallDir ..." "Downloading the latest script to $InstallDir ...")
        # speedtest.py 是必需的；ui.py（网页界面）和 prompt-corpus.txt（测速题目）从同一个源顺带下载，
        # 失败不中断：题目文件缺失时 speedtest.py 会自己再下载一次。
        # 镜像更新有先后，可能一个文件是新版、另一个还是旧版，混用会报错：版本一致才安装，否则换下一个源；
        # 都不一致时用第一个源的 speedtest.py，不装网页版
        $downloaded = $false
        $fallback = "$speedtestPath.fallback"
        Remove-Item -Path $fallback -Force -ErrorAction SilentlyContinue
        foreach ($base in $BaseUrls) {
            $srcHost = ([Uri]$base).Host
            Write-Info ((Tr "尝试下载源：" "Trying mirror: ") + $srcHost)
            $version = ""
            if (Download-FileSafe -Url "$base/speedtest.py" -Dest "$speedtestPath.new") {
                $version = Get-FileVersion -Path "$speedtestPath.new" -Name "CLIENT_VERSION"
            }
            # 读不到版本号说明下到的不是脚本（如网络登录页），按下载失败处理
            if ($version) {
                Download-FileSafe -Url "$base/ui.py" -Dest "$uiPath.new" | Out-Null
                if ((Get-FileVersion -Path "$uiPath.new" -Name "UI_VERSION") -ne $version) {
                    Remove-Item -Path "$uiPath.new" -Force -ErrorAction SilentlyContinue
                    if (Test-Path $fallback) {
                        Remove-Item -Path "$speedtestPath.new" -Force -ErrorAction SilentlyContinue
                    } else {
                        Move-Item -Path "$speedtestPath.new" -Destination $fallback -Force
                    }
                    Write-Warn ("$srcHost " + (Tr "上的文件不完整或版本不一致（可能还没更新完），换下一个下载源..." "has missing or mismatched files (it may still be updating), trying the next mirror..."))
                    continue
                }
                Move-Item -Path "$speedtestPath.new" -Destination $speedtestPath -Force
                Move-Item -Path "$uiPath.new" -Destination $uiPath -Force
                # 题目文件内容固定（约 1 MB），已有就不再重复下载；内容不对时 speedtest.py 按 sha256 校验后自己重新下载
                $corpusPath = Join-Path $InstallDir "prompt-corpus.txt"
                if (-not ((Test-Path $corpusPath) -and ((Get-Item $corpusPath).Length -gt 0))) {
                    if (Download-FileSafe -Url "$base/prompt-corpus.txt" -Dest "$corpusPath.new") {
                        Move-Item -Path "$corpusPath.new" -Destination $corpusPath -Force
                    } else {
                        Remove-Item -Path "$corpusPath.new" -Force -ErrorAction SilentlyContinue
                    }
                }
                # 短命令 llmspeed 靠它再次启动；下不到就保留旧的，不影响这次测速
                $ps1Path = Join-Path $InstallDir "run.ps1"
                if ((Download-FileSafe -Url "$base/run.ps1" -Dest "$ps1Path.new") -and
                    (Select-String -Path "$ps1Path.new" -Pattern "function Invoke-LlmSpeedtest" -SimpleMatch -Quiet)) {
                    Move-Item -Path "$ps1Path.new" -Destination $ps1Path -Force
                } else {
                    Remove-Item -Path "$ps1Path.new" -Force -ErrorAction SilentlyContinue
                }
                $downloaded = $true
                break
            }
            Remove-Item -Path "$speedtestPath.new" -Force -ErrorAction SilentlyContinue
            Write-Warn ("$srcHost " + (Tr "连接失败，换下一个下载源..." "failed, trying the next mirror..."))
        }
        if (-not $downloaded -and (Test-Path $fallback)) {
            Move-Item -Path $fallback -Destination $speedtestPath -Force
            Remove-Item -Path $uiPath -Force -ErrorAction SilentlyContinue
            $downloaded = $true
            Write-Warn (Tr "没有找到版本一致的网页版文件，这次只装终端测速。想用网页版，请过几小时重新运行同一条命令。" "No matching web UI file was found, so only the terminal benchmark is installed. To get the web UI, run the same command again in a few hours.")
        }
        Remove-Item -Path $fallback -Force -ErrorAction SilentlyContinue
        if (-not $downloaded) {
            if (Test-Path $speedtestPath) {
                Write-Warn (Tr "所有下载源都连接失败，将继续使用本地已有版本。" "All mirrors failed; using the version already on disk.")
            } else {
                Write-Err (Tr "所有下载源都连接失败（GitHub raw 和 jsDelivr 都连不上）。" "All mirrors failed (neither GitHub raw nor jsDelivr is reachable).")
                Write-Host ""
                Write-Host (Tr "这通常是临时的网络波动，请过一两分钟后重新运行同一条命令。" "This is usually a temporary network issue; run the same command again in a minute or two.") -ForegroundColor Yellow
                Write-Host (Tr "如果多次重试仍然失败：" "If it keeps failing:")
                Write-Host ("  " + (Tr "1. 检查网络或代理设置" "1. Check your network or proxy settings"))
                Write-Host ("  " + (Tr "2. 或用浏览器打开 https://github.com/oktothemoon/llm-speedtest ，点 Code → Download ZIP，解压后运行 python speedtest.py" "2. Or open https://github.com/oktothemoon/llm-speedtest in a browser, click Code → Download ZIP, unzip it and run python speedtest.py"))
                return
            }
        } else {
            Write-Ok (Tr "脚本已就绪。" "Script is ready.")
        }
    }

    # --- 安装短命令 llmspeed ---
    # 放进系统默认就在 PATH 里的用户目录 WindowsApps，不改 PATH、不要管理员权限；名字被别的软件占用时不覆盖。
    # 任何一步失败都不影响测速。
    function Install-ShortCommand {
        if ($env:LLM_SPEEDTEST_NO_COMMAND -or -not $env:LOCALAPPDATA -or -not $env:APPDATA) { return $false }
        $source = Join-Path $InstallDir "run.ps1"
        if (-not (Test-Path $source)) { return $false }
        $binDir = Join-Path $env:LOCALAPPDATA "Microsoft\WindowsApps"
        $onPath = @($env:PATH -split ";" | Where-Object { $_.TrimEnd("\") -eq $binDir }).Count -gt 0
        if (-not $onPath -or -not (Test-Path $binDir)) { return $false }
        $cmdPath = Join-Path $binDir "llmspeed.cmd"
        $found = Get-Command llmspeed -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($found -and $found.Source -ne $cmdPath) { return $false }
        $isNew = -not (Test-Path $cmdPath)
        if (-not $isNew -and -not (Select-String -Path $cmdPath -Pattern "llm-speedtest launcher" -SimpleMatch -Quiet)) { return $false }

        # Windows PowerShell 5.1 把没有 BOM 的文件当成 ANSI 读，中文会乱码甚至报错，所以另存一份带 BOM 的
        $utf8Bom = New-Object System.Text.UTF8Encoding($true)
        $launchDir = Join-Path $env:APPDATA "llm-speedtest"
        New-Item -ItemType Directory -Path $launchDir -Force | Out-Null
        $text = [System.IO.File]::ReadAllText($source, [System.Text.Encoding]::UTF8)
        [System.IO.File]::WriteAllText((Join-Path $launchDir "run.ps1"), $text, $utf8Bom)

        $lines = @("@echo off", "rem llm-speedtest launcher", "setlocal")
        if ($env:LLM_SPEEDTEST_DIR) { $lines += "set `"LLM_SPEEDTEST_DIR=$InstallDir`"" }
        $lines += 'powershell -NoProfile -ExecutionPolicy Bypass -File "%APPDATA%\llm-speedtest\run.ps1" %*'
        Set-Content -Path $cmdPath -Value $lines -Encoding Oem
        if ($isNew) { Write-Ok (Tr "已添加短命令，以后再测直接输入：llmspeed" "Short command added. To run again, just type: llmspeed") }
        return $true
    }
    $hasCommand = $false
    try { $hasCommand = Install-ShortCommand } catch {}

    # --- 第 3 步：启动测速工具 ---
    Push-Location $InstallDir
    $prevCommandEnv = $env:LLM_SPEEDTEST_COMMAND
    if ($hasCommand) { $env:LLM_SPEEDTEST_COMMAND = "llmspeed" }
    $prevLangEnv = $env:LLM_SPEEDTEST_LANG
    $env:LLM_SPEEDTEST_LANG = $script:UiLang
    try {
        $pyArgs = @()
        if ($py.Prefix -and $py.Prefix.Count -gt 0) {
            $pyArgs += $py.Prefix
        }
        $pyArgs += $speedtestPath
        if ($ForwardArgs -and $ForwardArgs.Count -gt 0) {
            $pyArgs += $ForwardArgs
        }
        & $py.Exe @pyArgs
    } finally {
        $env:LLM_SPEEDTEST_LANG = $prevLangEnv
        $env:LLM_SPEEDTEST_COMMAND = $prevCommandEnv
        Pop-Location
    }
}

Invoke-LlmSpeedtest @args
