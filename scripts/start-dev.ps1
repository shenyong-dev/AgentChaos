param([switch]$Restart)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$localRoot = Join-Path $projectRoot '.local'
$temporaryRoot = Join-Path $projectRoot '.cache\tmp'
New-Item -ItemType Directory -Path $localRoot, $temporaryRoot -Force | Out-Null
$env:TEMP = $temporaryRoot
$env:TMP = $temporaryRoot
$env:UV_CACHE_DIR = Join-Path $projectRoot '.cache\uv'
$env:npm_config_cache = Join-Path $projectRoot '.cache\npm'
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $projectRoot '.cache\playwright'
$pythonPath = Join-Path $projectRoot 'backend\.venv\Scripts\python.exe'
$vitePath = Join-Path $projectRoot 'frontend\node_modules\vite\bin\vite.js'
$backend = Join-Path $projectRoot 'backend'
$apiUrl = 'http://127.0.0.1:8000'
$webUrl = 'http://127.0.0.1:5173'
if (-not (Test-Path -LiteralPath $pythonPath) -or -not (Test-Path -LiteralPath $vitePath)) {
    throw 'Install locked dependencies first; see README.md.'
}

function Get-DevListener([int]$Port, [string]$Service, [string]$Pattern) {
    $listeners = @(Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue)
    if (!$listeners.Count) { return $null }
    $file = Join-Path $localRoot "$Service.pid"
    if ($listeners.Count -ne 1 -or $listeners[0].LocalAddress -ne '127.0.0.1' -or !(Test-Path -LiteralPath $file)) {
        throw "Port $Port is occupied by an unrecognized process."
    }
    $launcherId = 0
    if (![int]::TryParse((Get-Content -LiteralPath $file -Raw).Trim(), [ref]$launcherId) -or $launcherId -le 0) {
        throw "The $Service PID record is invalid."
    }
    $launcher = Get-CimInstance Win32_Process -Filter "ProcessId=$launcherId"
    if (!$launcher -or !$launcher.CommandLine -or !$launcher.CommandLine.Contains($projectRoot) -or $launcher.CommandLine -notmatch $Pattern) {
        throw "Port $Port is occupied by an unrecognized process."
    }
    $id = $listeners[0].OwningProcess
    for ($level = 0; $level -lt 5 -and $id -gt 0; $level++) {
        if ($id -eq $launcherId) { return $launcher }
        $process = Get-CimInstance Win32_Process -Filter "ProcessId=$id"
        if (!$process -or $process.CreationDate -lt $launcher.CreationDate) { break }
        $id = $process.ParentProcessId
    }
    throw "Port $Port is not owned by the recorded $Service launcher."
}

function Test-DevPair([string]$Expected) {
    for ($attempt = 0; $attempt -lt 24; $attempt++) {
        try {
            $api = Invoke-WebRequest -UseBasicParsing -Uri "$apiUrl/openapi.json" -TimeoutSec 2
            $web = Invoke-WebRequest -UseBasicParsing -Uri "$webUrl/openapi.json" -TimeoutSec 2
            $apiStamp = $api.Headers['X-AgentChaos-Dev-Instance']
            $webStamp = $web.Headers['X-AgentChaos-Dev-Instance']
            if ($api.Content -ceq $web.Content -and ($apiStamp -join '') -ceq $Expected -and
                ($webStamp -join '') -ceq $Expected) { return $true }
        } catch { }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

$api = Get-DevListener 8000 api 'uvicorn.+app\.main:app'
$web = Get-DevListener 5173 frontend 'node_modules[\\/]vite[\\/]bin[\\/]vite\.js'
if ($Restart -and ($api -or $web)) {
    & (Join-Path $PSScriptRoot 'stop-dev.ps1')
    $api = Get-DevListener 8000 api 'uvicorn.+app\.main:app'
    $web = Get-DevListener 5173 frontend 'node_modules[\\/]vite[\\/]bin[\\/]vite\.js'
    if ($api -or $web) { throw 'The previous development session is still listening.' }
}
if ($api -and $api.CommandLine -notmatch '(?:^|\s)--reload(?:\s|$)') {
    throw 'The recorded API was started without reload. Use scripts/start-dev.ps1 -Restart.'
}

$stamp = if ($api) {
    $identity = [regex]::Match($api.CommandLine, 'X-AgentChaos-Dev-Instance:([0-9a-f]{32})')
    if (!$identity.Success) { throw 'The existing API predates instance checks. Use scripts/start-dev.ps1 -Restart.' }
    $identity.Groups[1].Value
} else { [guid]::NewGuid().ToString('N') }
$logSuffix = (Get-Date -Format 'yyyyMMdd-HHmmss-fff')
if (!$api) {
    $apiArguments = @('-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8000',
        '--reload', '--reload-dir', 'app', '--reload-dir', 'reference_agents',
        '--reload-include', '"*.json"', '--reload-include', '"*.txt"',
        '--header', "X-AgentChaos-Dev-Instance:$stamp")
    $localExternalEnvironment = Join-Path $localRoot 'api-external.env'
    if (Test-Path -LiteralPath $localExternalEnvironment -PathType Leaf) {
        $apiArguments += @('--env-file', ('"{0}"' -f $localExternalEnvironment))
    }
    $apiProcess = Start-Process -FilePath $pythonPath -ArgumentList $apiArguments `
        -WorkingDirectory $backend -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $localRoot "api-$logSuffix.stdout.log") `
        -RedirectStandardError (Join-Path $localRoot "api-$logSuffix.stderr.log")
    $apiProcess.Id | Set-Content -LiteralPath (Join-Path $localRoot 'api.pid')
}
if (!$web) {
    $previousTarget = $env:AC_API_PROXY_TARGET
    try {
        $env:AC_API_PROXY_TARGET = $apiUrl
        $webProcess = Start-Process -FilePath (Get-Command node).Source `
        -ArgumentList ('"{0}"' -f $vitePath), '--host', '127.0.0.1', '--port', '5173', '--strictPort' `
        -WorkingDirectory (Join-Path $projectRoot 'frontend') -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $localRoot "frontend-$logSuffix.stdout.log") `
        -RedirectStandardError (Join-Path $localRoot "frontend-$logSuffix.stderr.log")
    } finally {
        $env:AC_API_PROXY_TARGET = $previousTarget
    }
    $webProcess.Id | Set-Content -LiteralPath (Join-Path $localRoot 'frontend.pid')
}
if (!(Test-DevPair $stamp)) {
    throw '5173 could not verify the API on 8000. Check the latest .local/api-*.stderr.log and frontend-*.stderr.log, then use -Restart for a recognized session.'
}
Write-Output "Ready $webUrl -> $apiUrl (API auto-reload enabled)."
