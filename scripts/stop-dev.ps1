$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
foreach ($service in @('api', 'frontend')) {
    $pidFile = Join-Path $projectRoot ".local\$service.pid"
    if (-not (Test-Path -LiteralPath $pidFile)) { continue }
    $serviceProcessId = 0
    if (![int]::TryParse((Get-Content -LiteralPath $pidFile -Raw).Trim(), [ref]$serviceProcessId) -or $serviceProcessId -le 0) {
        throw "Invalid project $service PID record."
    }
    $processRecord = Get-CimInstance Win32_Process -Filter "ProcessId=$serviceProcessId" -ErrorAction SilentlyContinue
    if (!$processRecord) { continue }
    $expected = if ($service -eq 'api') { 'uvicorn.+app\.main:app.+--port\s+8000\b' }
        else { 'node_modules[\\/]vite[\\/]bin[\\/]vite\.js.+--port\s+5173\b' }
    if (!$processRecord.CommandLine -or
        !$processRecord.CommandLine.Contains($projectRoot) -or $processRecord.CommandLine -notmatch $expected) {
        throw "PID $serviceProcessId does not match the project's $service launcher."
    }
    # The Windows venv and Uvicorn reloader have child processes.
    & taskkill.exe /PID $serviceProcessId /T /F | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Could not stop project $service process tree." }
    Remove-Item -LiteralPath $pidFile
    Write-Output "Stopped project $service process."
}
