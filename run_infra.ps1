# QuantCopilot AI - Local dev infrastructure (PostgreSQL + Redis)
#
# Starts the two stores the backend expects, idempotently:
#   * PostgreSQL 18 project-local cluster on 127.0.0.1:5433
#       data dir : %LOCALAPPDATA%\QuantCopilot\pgdata
#       creds    : postgres / postgres, database quantcopilot  (see backend/.env)
#       (port 5433 is used because the Windows PostgreSQL 18 service already
#        owns 5432 with its own superuser password)
#   * Redis 8 (redis-windows msys2 build) on 127.0.0.1:6379
#       binaries : %LOCALAPPDATA%\QuantCopilot\redis8\Redis-8.12.2-Windows-x64-msys2
#
# Daemons are created through WMI so they are fully detached: they inherit no
# console/stdout handles from this script, which means the script exits
# immediately instead of blocking on a long-lived child process.
#
# Usage:  powershell -ExecutionPolicy Bypass -File .\run_infra.ps1
#         powershell -ExecutionPolicy Bypass -File .\run_infra.ps1 -Stop

[CmdletBinding()]
param(
    [switch]$Stop
)

$ErrorActionPreference = "Stop"

$root = Join-Path $env:LOCALAPPDATA "QuantCopilot"
$pgData = Join-Path $root "pgdata"
$pgPort = 5433
$redisPort = 6379
$redisBin = Join-Path $root "redis8\Redis-8.12.2-Windows-x64-msys2"

function Test-Port([int]$Port) {
    return [bool](Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
}

function Get-PgBin {
    return @(
        "C:\Program Files\PostgreSQL\18\bin",
        "C:\Program Files\PostgreSQL\17\bin"
    ) | Where-Object { Test-Path (Join-Path $_ "pg_ctl.exe") } | Select-Object -First 1
}

# Launch a long-lived daemon fully detached from this console.
function Start-Detached {
    param(
        [Parameter(Mandatory)] [string] $Exe,
        [Parameter(Mandatory)] [string] $Arguments,
        [Parameter(Mandatory)] [string] $WorkDir,
        [Parameter(Mandatory)] [string] $OutLog,
        [Parameter(Mandatory)] [string] $ErrLog
    )
    $inner = "cd /d `"$WorkDir`" && `"$Exe`" $Arguments > `"$OutLog`" 2> `"$ErrLog`""
    $res = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
        CommandLine = "cmd.exe /c $inner"
    }
    if ($res.ReturnValue -ne 0) {
        throw "Failed to launch $Exe (WMI Win32_Process.Create returned $($res.ReturnValue))."
    }
    return $res.ProcessId
}

function Stop-Port([int]$Port, [string]$Label) {
    $conns = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    foreach ($pid_ in ($conns | Select-Object -ExpandProperty OwningProcess -Unique)) {
        Write-Host "[-] Stopping $Label (pid $pid_) ..." -ForegroundColor Yellow
        Stop-Process -Id $pid_ -Force -ErrorAction SilentlyContinue
    }
}

# ---------- stop ----------
if ($Stop) {
    $pgBin = Get-PgBin
    if ($pgBin -and (Test-Path (Join-Path $pgData "PG_VERSION"))) {
        Write-Host "[-] Stopping PostgreSQL (fast shutdown) ..." -ForegroundColor Yellow
        try {
            & (Join-Path $pgBin "pg_ctl.exe") -D $pgData -m fast stop *> $null
        } catch {
            # fall through to the port-based force stop below
        }
    }
    Stop-Port $redisPort "Redis"
    if (Test-Port $pgPort) { Stop-Port $pgPort "PostgreSQL (forced)" }
    for ($i = 0; $i -lt 20 -and ((Test-Port $pgPort) -or (Test-Port $redisPort)); $i++) {
        Start-Sleep -Milliseconds 500
    }
    Write-Host "Infrastructure stopped." -ForegroundColor Cyan
    return
}

# ---------- PostgreSQL ----------
if (Test-Port $pgPort) {
    Write-Host "[=] PostgreSQL already listening on 127.0.0.1:$pgPort" -ForegroundColor Yellow
} else {
    $pgBin = Get-PgBin
    if (-not $pgBin) { throw "PostgreSQL binaries not found under Program Files." }
    if (-not (Test-Path (Join-Path $pgData "PG_VERSION"))) {
        throw "Cluster not initialised at $pgData (expected a PG_VERSION file)."
    }

    # A force-killed server leaves postmaster.pid behind; drop it if the pid is dead.
    $pidFile = Join-Path $pgData "postmaster.pid"
    if (Test-Path $pidFile) {
        $stalePid = (Get-Content $pidFile -TotalCount 1) -as [int]
        if (-not $stalePid -or -not (Get-Process -Id $stalePid -ErrorAction SilentlyContinue)) {
            Write-Host "[*] Removing stale postmaster.pid (pid $stalePid is not running)." -ForegroundColor Yellow
            Remove-Item $pidFile -Force -ErrorAction SilentlyContinue
        }
    }

    Write-Host "[+] Starting PostgreSQL 18 on 127.0.0.1:$pgPort ..." -ForegroundColor Green
    Start-Detached -Exe (Join-Path $pgBin "postgres.exe") `
        -Arguments "-D `"$pgData`"" `
        -WorkDir $pgBin `
        -OutLog (Join-Path $root "pg.stdout.log") `
        -ErrLog (Join-Path $root "pg.log") | Out-Null

    for ($i = 0; $i -lt 60 -and -not (Test-Port $pgPort); $i++) { Start-Sleep -Milliseconds 500 }
    if (-not (Test-Port $pgPort)) { throw "PostgreSQL failed to start. See $root\pg.log" }
    Write-Host "[+] PostgreSQL ready." -ForegroundColor Green
}

# ---------- Redis ----------
if (Test-Port $redisPort) {
    Write-Host "[=] Redis already listening on 127.0.0.1:$redisPort" -ForegroundColor Yellow
} else {
    if (-not (Test-Path (Join-Path $redisBin "redis-server.exe"))) {
        throw "Redis binaries not found at $redisBin"
    }
    $conf = Join-Path $redisBin "redis.qc.conf"
    if (-not (Test-Path $conf)) {
        Set-Content -Path $conf -Encoding ascii -Value @"
bind 127.0.0.1
port $redisPort
protected-mode yes
appendonly no
save ""
loglevel notice
dir .
"@
    }
    Write-Host "[+] Starting Redis on 127.0.0.1:$redisPort ..." -ForegroundColor Green
    # The MSYS2 build resolves the config path relative to its working directory.
    Start-Detached -Exe (Join-Path $redisBin "redis-server.exe") `
        -Arguments "redis.qc.conf" `
        -WorkDir $redisBin `
        -OutLog (Join-Path $root "redis8.log") `
        -ErrLog (Join-Path $root "redis8.err") | Out-Null

    for ($i = 0; $i -lt 60 -and -not (Test-Port $redisPort); $i++) { Start-Sleep -Milliseconds 500 }
    if (-not (Test-Port $redisPort)) { throw "Redis failed to start. See $root\redis8.log" }
    Write-Host "[+] Redis ready." -ForegroundColor Green
}

Write-Host "Infrastructure up: PostgreSQL 127.0.0.1:$pgPort, Redis 127.0.0.1:$redisPort" -ForegroundColor Cyan
