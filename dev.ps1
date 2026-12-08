# ============================================================
#  Enterprise RAG Assistant  -  统一启停
#
#  为什么要有这个脚本：
#    scripts/verify_deploy.py / verify_single_port.py / verify_tokens.py
#    三个门禁都默认打 http://127.0.0.1:8099。实例没起，它们抛的是
#    httpx.ConnectError —— 看着像「代码坏了」，实际是「没开机」。
#    这个脚本把「起服务 + 等到 /api/ready 才返回」变成一条命令，
#    门禁要么真跑，要么根本不会被执行。
#
#  用法：
#    .\dev.ps1 start              起服务（默认 8099，等到 ready 才返回）
#    .\dev.ps1 start -Port 8000   换端口
#    .\dev.ps1 start -WithEdge    顺便拉起无头 Edge 的 9222 调试端口
#    .\dev.ps1 stop               停服务（含兜底按端口清理）
#    .\dev.ps1 status             报告 pid / 端口 / api/ready 三件事
#    .\dev.ps1 restart            停再起
#    .\dev.ps1 logs               看后端日志末 40 行
#
#  产物：
#    .dev_server.pid / .dev_edge.pid   进程号（已进 .gitignore）
#    logs/server.out.log / server.err.log
# ============================================================

[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [ValidateSet('start', 'stop', 'status', 'restart', 'logs', 'help')]
    [string]$Command = 'help',

    [Parameter(Position = 1)]
    [int]$Port = 8099,

    [int]$TimeoutSec = 90,

    [switch]$WithEdge,

    # 默认开真实控制台窗口：启动横幅里的随机演示密码只能在 stdout 看到
    [switch]$Hidden,

    [int]$Tail = 40
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

# PowerShell 5.1 控制台默认不是 UTF-8，中文 Write-Host 会变乱码
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

$Root    = Split-Path -Parent $MyInvocation.MyCommand.Path
$PidFile = Join-Path $Root '.dev_server.pid'
$PortFile = Join-Path $Root '.dev_server.port'
$EdgePidFile = Join-Path $Root '.dev_edge.pid'
$LogDir  = Join-Path $Root 'logs'

# ------------------------------------------------------------
# 小工具
# ------------------------------------------------------------

function Get-PythonPath {
    $venv = Join-Path $Root '.venv\Scripts\python.exe'
    if (Test-Path $venv) { return $venv }
    return 'python'
}

function Test-PortBusy([int]$p) {
    $c = New-Object System.Net.Sockets.TcpClient
    try {
        $iar = $c.BeginConnect('127.0.0.1', $p, $null, $null)
        if (-not $iar.AsyncWaitHandle.WaitOne(600)) { return $false }
        $c.EndConnect($iar)
        return $true
    } catch {
        return $false
    } finally {
        $c.Close()
    }
}

function Get-ListeningPids([int]$p) {
    $found = @()
    $lines = netstat -ano | Select-String 'LISTENING'
    foreach ($l in $lines) {
        $f = ($l.Line -replace '\s+', ' ').Trim().Split(' ')
        # Proto Local Foreign State PID
        if ($f.Count -ge 5 -and $f[1] -match ":$p$") {
            $n = 0
            if ([int]::TryParse($f[4], [ref]$n)) { $found += $n }
        }
    }
    return ($found | Sort-Object -Unique)
}

function Test-Ready([int]$p) {
    try {
        $r = Invoke-WebRequest -Uri "http://127.0.0.1:$p/api/ready" -UseBasicParsing -TimeoutSec 3
        return ($r.StatusCode -eq 200)
    } catch {
        return $false
    }
}

# pid 文件里可能有两个数：venv 的 python.exe 是个「重定向器」，
# 它把真正的解释器（如 Programs\Python\Python312\python.exe）当子进程拉起。
# 外层负责转发退出码，内层才真正监听端口。只记一个就会杀不干净、留孤儿占端口。
function Get-RecordedPids([string]$file) {
    if (-not (Test-Path $file)) { return @() }
    $raw = (Get-Content -Path $file -Raw).Trim()
    if (-not $raw) { return @() }
    $out = @()
    foreach ($piece in ($raw -split '[,\s]+')) {
        $n = 0
        if ([int]::TryParse($piece, [ref]$n)) { $out += $n }
    }
    return $out
}

function Test-Alive([int]$procId) {
    $p = Get-Process -Id $procId -ErrorAction SilentlyContinue
    if ($null -eq $p) { return $false }
    return $true
}

function Show-LogTail([string]$path, [int]$n = 15) {
    if (-not (Test-Path $path)) { return }
    Write-Host "--- $path（末 $n 行）---" -ForegroundColor DarkGray
    Get-Content -Path $path -Tail $n | ForEach-Object { Write-Host $_ }
}

# loguru 在非生产环境已落文件（src/logging_config.py），按天轮转
function Get-AppLog {
    if (-not (Test-Path $LogDir)) { return $null }
    $f = Get-ChildItem -Path $LogDir -Filter 'app_*.log' -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($f) { return $f.FullName }
    return $null
}

# ------------------------------------------------------------
# start
# ------------------------------------------------------------
function Invoke-Start {
    if (Test-PortBusy $Port) {
        $owners = Get-ListeningPids $Port
        Write-Host "[!] 端口 $Port 已被占用（PID: $($owners -join ', ')）" -ForegroundColor Yellow
        if (Test-Ready $Port) {
            Write-Host "[OK] 该端口上已有服务且 /api/ready 正常，直接复用，不重复起。" -ForegroundColor Green
            Write-Host "     http://localhost:$Port" -ForegroundColor Green
            return
        }
        Write-Host "     占用者没有响应 /api/ready。先 ``.\dev.ps1 stop``，或换 -Port。" -ForegroundColor Yellow
        exit 1
    }

    if (-not (Test-Path $LogDir)) { New-Item -ItemType Directory -Path $LogDir | Out-Null }

    $distIndex = Join-Path $Root 'frontend\dist\index.html'
    if (-not (Test-Path $distIndex)) {
        Write-Host "[!] frontend/dist 不存在 —— 8099 是「后端托管 dist」的单端口形态，" -ForegroundColor Yellow
        Write-Host "    页面会 404（/api/* 仍可用）。先跑：cd frontend; npm run build" -ForegroundColor Yellow
    }

    $py = Get-PythonPath
    # 子进程继承环境变量：PORT 决定监听端口，NLTK 关掉启动期的联网校验，
    # -u 关掉 Python 的输出缓冲，否则控制台里看不到实时日志
    $env:PORT = "$Port"
    $env:NLTK_DISABLE_IMPORT_SECURITY = '1'
    $env:PYTHONIOENCODING = 'utf-8'

    # 为什么这里**不用** -RedirectStandardOutput：
    #   1) PS 5.1 在重定向路径上会把 $env: 重建成大小写敏感的字典。本机同时
    #      存在 HTTPS_PROXY 和 https_proxy（代理软件常见），直接抛
    #      "Item has already been added. Key in dictionary: 'HTTPS_PROXY'"。
    #      不带重定向的路径不受影响——已实测。
    #   2) 重定向走的是匿名管道，dev.ps1 一退出管道读端就没了，服务下次往
    #      stdout 写会拿到 ERROR_BROKEN_PIPE 然后静默死掉。
    #   3) 启动横幅（预检报告、随机演示密码）是 print() 写到 stdout 的，不进
    #      loguru 的文件 sink。藏了窗口就等于藏了密码，登录不进去。
    # 所以：默认开一个真实控制台窗口，日志另由 loguru 落 logs/app_*.log。
    $windowStyle = 'Normal'
    if ($Hidden) { $windowStyle = 'Hidden' }

    Write-Host "[..] 启动后端：$py main.py server  端口 $Port" -ForegroundColor Cyan
    $proc = Start-Process -FilePath $py -ArgumentList @('-u', 'main.py', 'server') `
        -WorkingDirectory $Root -PassThru -WindowStyle $windowStyle

    Set-Content -Path $PidFile -Value $proc.Id -Encoding ASCII
    Set-Content -Path $PortFile -Value $Port -Encoding ASCII

    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    while ($sw.Elapsed.TotalSeconds -lt $TimeoutSec) {
        if ($proc.HasExited) {
            Write-Host "[X] 进程已退出（exit code $($proc.ExitCode)）" -ForegroundColor Red
            $appLog = Get-AppLog
            if ($appLog) { Show-LogTail $appLog 25 }
            Write-Host "    完整启动输出在刚才那个控制台窗口里（可能已关闭）。" -ForegroundColor DarkGray
            Write-Host "    想留住它：.\dev.ps1 start -Hidden 之前先跑一次手动的 main.py server" -ForegroundColor DarkGray
            Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
            exit 1
        }
        if (Test-Ready $Port) {
            $sec = [int]$sw.Elapsed.TotalSeconds
            # 补记真正监听端口的那个 pid（venv 重定向器的子进程）
            $owner = Get-ListeningPids $Port
            $allPids = @($proc.Id) + $owner | Sort-Object -Unique
            Set-Content -Path $PidFile -Value ($allPids -join ',') -Encoding ASCII

            Write-Host "[OK] 就绪 ${sec}s  PID $($allPids -join ' / ')" -ForegroundColor Green
            if ($owner -and ($owner -notcontains $proc.Id)) {
                Write-Host "     （$($proc.Id) 是 venv 的 python 重定向器，$($owner -join ',') 才是真正监听端口的进程）" -ForegroundColor DarkGray
            }
            Write-Host "     页面      http://localhost:$Port" -ForegroundColor Green
            Write-Host "     API 文档  http://localhost:$Port/docs" -ForegroundColor Green
            $appLog = Get-AppLog
            if ($appLog) { Write-Host "     日志      $appLog" -ForegroundColor DarkGray }
            if ($Hidden) {
                Write-Host "     [i] 用了 -Hidden：随机演示密码在日志里看不到，登录可能需要 DEMO_PASSWORD" -ForegroundColor Yellow
            }
            if ($WithEdge) { Invoke-Edge }
            return
        }
        Start-Sleep -Milliseconds 600
    }

    Write-Host "[X] ${TimeoutSec}s 内没等到 /api/ready（进程还活着，PID $($proc.Id)）" -ForegroundColor Red
    $appLog = Get-AppLog
    if ($appLog) { Show-LogTail $appLog 25 }
    Write-Host "    服务可能还在初始化（首次加载 embedding 模型较慢）。" -ForegroundColor DarkGray
    Write-Host "    再等等看：.\dev.ps1 status    或    .\dev.ps1 logs" -ForegroundColor DarkGray
    exit 1
}

# ------------------------------------------------------------
# 无头 Edge（verify_tokens / verify_single_port 需要 9222）
# ------------------------------------------------------------
function Invoke-Edge {
    if (Test-PortBusy 9222) {
        Write-Host "[OK] Edge 调试端口 9222 已在" -ForegroundColor Green
        return
    }

    $candidates = @(
        (Join-Path $env:ProgramFiles 'Microsoft\Edge\Application\msedge.exe'),
        (Join-Path ${env:ProgramFiles(x86)} 'Microsoft\Edge\Application\msedge.exe'),
        (Join-Path $env:LOCALAPPDATA 'Microsoft\Edge\Application\msedge.exe')
    )
    $exe = $null
    foreach ($c in $candidates) {
        if ($c -and (Test-Path $c)) { $exe = $c; break }
    }
    if (-not $exe) {
        Write-Host "[!] 找不到 msedge.exe，跳过（用 Chrome 也行，改 verify_tokens.py 的 --debug）" -ForegroundColor Yellow
        return
    }

    $ud = Join-Path $env:TEMP 'edge-wb-dev'
    $args = @(
        '--headless=new', '--disable-gpu', '--no-first-run',
        '--remote-debugging-port=9222', "--user-data-dir=$ud",
        '--window-size=1440,900', 'about:blank'
    )
    $ep = Start-Process -FilePath $exe -ArgumentList $args -PassThru -WindowStyle Hidden
    Set-Content -Path $EdgePidFile -Value $ep.Id -Encoding ASCII

    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    while ($sw.Elapsed.TotalSeconds -lt 15) {
        if (Test-PortBusy 9222) {
            Write-Host "[OK] 无头 Edge 就绪 9222（PID $($ep.Id)）" -ForegroundColor Green
            return
        }
        Start-Sleep -Milliseconds 400
    }
    Write-Host "[!] Edge 起了但 9222 没监听，verify_tokens 会失败" -ForegroundColor Yellow
}

# ------------------------------------------------------------
# stop
# ------------------------------------------------------------
function Invoke-Stop {
    $targets = @()

    foreach ($serverPid in (Get-RecordedPids $PidFile)) {
        if (Test-Alive $serverPid) { $targets += $serverPid }
        else { Write-Host "[i] pid 文件里的 $serverPid 已不在运行（陈旧记录）" -ForegroundColor DarkGray }
    }

    # 兜底：手工起过实例、pid 文件丢了，按端口找占用者
    $byPort = Get-ListeningPids $Port
    if ($byPort) { $targets += $byPort }

    $targets = $targets | Sort-Object -Unique

    if (-not $targets) {
        Write-Host "[OK] 端口 $Port 本来就空闲，没有要停的实例" -ForegroundColor Green
        Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
        return
    }

    foreach ($t in $targets) {
        try {
            Stop-Process -Id $t -Force -ErrorAction Stop
            Write-Host "[OK] 已停止 PID $t" -ForegroundColor Green
        } catch {
            # 先杀外层重定向器时，内层可能已经被一起带走，报「不存在」属正常
            Write-Host "[i] PID $t 停止时已不存在（可能随父进程一起退出）" -ForegroundColor DarkGray
        }
    }

    # 进程退出后 listen socket 立即消失，这里只是给内核一点时间
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    while ($sw.Elapsed.TotalSeconds -lt 10 -and (Test-PortBusy $Port)) {
        Start-Sleep -Milliseconds 300
    }

    if (Test-PortBusy $Port) {
        Write-Host "[X] 端口 $Port 仍被占用（可能是别的程序：$(Get-ListeningPids $Port)）" -ForegroundColor Red
        exit 1
    }

    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
    Write-Host "[OK] 端口 $Port 已释放" -ForegroundColor Green

    $edgePid = Get-RecordedPids $EdgePidFile
    if ($edgePid -and (Test-Alive $edgePid[0])) {
        try {
            Stop-Process -Id $edgePid[0] -Force -ErrorAction Stop
            Write-Host "[OK] 已停止无头 Edge（PID $($edgePid[0])）" -ForegroundColor Green
        } catch { }
    }
    Remove-Item $EdgePidFile -Force -ErrorAction SilentlyContinue
}

# ------------------------------------------------------------
# status
# ------------------------------------------------------------
function Invoke-Status {
    $busy  = Test-PortBusy $Port
    $ready = Test-Ready $Port
    $recorded = Get-RecordedPids $PidFile

    Write-Host ''
    Write-Host '  Enterprise RAG Assistant — 运行状态' -ForegroundColor Cyan
    Write-Host '  ----------------------------------'

    if ($busy) { Write-Host "  端口 $Port      监听中" -ForegroundColor Green }
    else       { Write-Host "  端口 $Port      空闲" -ForegroundColor Yellow }

    if ($ready) { Write-Host '  /api/ready      200' -ForegroundColor Green }
    else        { Write-Host '  /api/ready      不通' -ForegroundColor Yellow }

    if ($recorded.Count -gt 0) {
        $alive = @()
        $dead = @()
        foreach ($r in $recorded) {
            if (Test-Alive $r) { $alive += $r } else { $dead += $r }
        }
        if ($alive.Count -gt 0) { Write-Host "  pid 文件        $($alive -join ' / ')（存活）" }
        if ($dead.Count -gt 0)  { Write-Host "                  $($dead -join ' / ')（已失效，建议 stop 清理）" -ForegroundColor Yellow }
    } else {
        Write-Host '  pid 文件        无'
    }

    if ($busy) {
        $owners = Get-ListeningPids $Port
        Write-Host "  端口占用者       $($owners -join ', ')"
    }

    if (Test-PortBusy 9222) { Write-Host '  Edge 调试 9222  在' -ForegroundColor Green }
    else                    { Write-Host '  Edge 调试 9222  不在（verify_tokens 会失败）' -ForegroundColor Yellow }

    Write-Host '  ----------------------------------'

    if ($ready) {
        Write-Host '  门禁可以跑了：' -ForegroundColor Green
        Write-Host "    ./.venv/Scripts/python.exe scripts/verify_deploy.py --base http://127.0.0.1:$Port"
        Write-Host "    ./.venv/Scripts/python.exe scripts/verify_single_port.py --base http://127.0.0.1:$Port"
        Write-Host "    ./.venv/Scripts/python.exe scripts/verify_tokens.py --base http://127.0.0.1:$Port"
    } else {
        Write-Host '  门禁现在跑必假失败（ConnectError）。先：.\dev.ps1 start' -ForegroundColor Yellow
    }
    Write-Host ''
}

# ------------------------------------------------------------
# 入口
# ------------------------------------------------------------
switch ($Command) {
    'start'   { Invoke-Start }
    'stop'    { Invoke-Stop }
    'status'  { Invoke-Status }
    'restart' { Invoke-Stop; Invoke-Start }
    'logs'    {
        $appLog = Get-AppLog
        if (-not $appLog) {
            Write-Host "logs 目录下还没有 app_*.log（服务从没起过？）" -ForegroundColor Yellow
        } else {
            Show-LogTail $appLog $Tail
        }
    }
    default {
        Write-Host ''
        Write-Host '  Enterprise RAG Assistant — 统一启停' -ForegroundColor Cyan
        Write-Host ''
        Write-Host '    .\dev.ps1 start              起服务，等到 /api/ready 才返回'
        Write-Host '    .\dev.ps1 start -Port 8000   换端口（默认 8099，对齐三个门禁脚本）'
        Write-Host '    .\dev.ps1 start -WithEdge    顺带拉起无头 Edge 的 9222'
        Write-Host '    .\dev.ps1 start -Hidden      不开控制台窗口（启动横幅会看不到）'
        Write-Host '    .\dev.ps1 stop               停服务（pid 文件 + 端口兜底两路）'
        Write-Host '    .\dev.ps1 status             pid / 端口 / ready / 门禁提示'
        Write-Host '    .\dev.ps1 restart            停再起'
        Write-Host '    .\dev.ps1 logs               看 loguru 日志末 40 行（-Tail 200 可调）'
        Write-Host ''
        Write-Host '  也可以走 dev.bat 同名子命令，它会自动绕过执行策略限制。' -ForegroundColor DarkGray
        Write-Host ''
    }
}
