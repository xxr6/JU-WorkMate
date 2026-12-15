param([switch]$Setup, [switch]$AllowPlaintext)
$ErrorActionPreference = 'Stop'
$workspace = Split-Path $PSScriptRoot -Parent
Set-Location -LiteralPath $workspace
$python = Join-Path $workspace '.venv/Scripts/python.exe'
$config = Join-Path $workspace '.env.local'
if ($Setup) {
    $setupArgs = @('backend/tools/dev_setup.py')
    if ($AllowPlaintext) { $setupArgs += '--allow-plaintext' }
    & $python @setupArgs
    if ($LASTEXITCODE -ne 0) { throw 'Development setup failed' }
}
if (-not (Test-Path -LiteralPath $config)) {
    throw 'Initialize first: .\scripts\start-dev.ps1 -Setup (use -AllowPlaintext only for a development PostgreSQL server without TLS).'
}
New-Item -ItemType Directory -Path (Join-Path $workspace 'runtime') -Force | Out-Null
$processes = @{}
$existing = $null
try {
    $existing = Invoke-RestMethod 'http://127.0.0.1:8000/api/v1/health/live' -TimeoutSec 2
} catch { }
if ($existing -and $existing.status -ne 'alive') { throw 'Unexpected server on port 8000' }
if (-not $existing) {
    $api = Start-Process -FilePath $python -ArgumentList @('-m','app','--env-file',('"' + $config + '"'),'--reload','--port','8000') -WorkingDirectory $workspace -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $workspace 'runtime/api.stdout.log') -RedirectStandardError (Join-Path $workspace 'runtime/api.stderr.log')
    $processes.api = $api.Id
}
$existingPage = $null
try {
    $existingPage = Invoke-WebRequest 'http://127.0.0.1:5173/' -TimeoutSec 2 -UseBasicParsing
} catch { }
if ($existingPage -and $existingPage.Content -notmatch 'JWM') { throw 'Unexpected server on port 5173' }
if (-not $existingPage) {
    $node = (Get-Command node.exe -ErrorAction Stop).Source
    $vite = Join-Path $workspace 'frontend/node_modules/vite/bin/vite.js'
    $ui = Start-Process -FilePath $node -ArgumentList @(('"' + $vite + '"'),'--host','127.0.0.1','--port','5173') -WorkingDirectory (Join-Path $workspace 'frontend') -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $workspace 'runtime/ui.stdout.log') -RedirectStandardError (Join-Path $workspace 'runtime/ui.stderr.log')
    $processes.ui = $ui.Id
}
$pidFile = Join-Path $workspace 'runtime/dev-processes.json'
$existingWorker = $null
if (Test-Path -LiteralPath $pidFile) {
    $saved = Get-Content -LiteralPath $pidFile -Raw | ConvertFrom-Json
    if ($saved.worker) {
        $candidate = Get-CimInstance Win32_Process -Filter "ProcessId=$([int]$saved.worker)"
        if ($candidate -and $candidate.ExecutablePath -eq $python -and $candidate.CommandLine.Contains('app.workers.runner')) { $existingWorker = $candidate }
    }
}
if ($existingWorker) { $processes.worker = $existingWorker.ProcessId } else {
    $worker = Start-Process -FilePath $python -ArgumentList @('-m','app.workers.runner','--env-file',('"' + $config + '"')) -WorkingDirectory $workspace -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $workspace 'runtime/worker.stdout.log') -RedirectStandardError (Join-Path $workspace 'runtime/worker.stderr.log')
    $processes.worker = $worker.Id
}
$processes | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $workspace 'runtime/dev-processes.json') -Encoding utf8
Write-Output 'Console: http://127.0.0.1:5173/   API docs: http://127.0.0.1:8000/docs'
Write-Output 'Accounts: runtime/dev-access.json (never commit). Source edits reload automatically; restart workers after worker-code changes.'
