# Runs every check in parallel, prints each result, and fails if any check fails.
$ErrorActionPreference = 'Stop'  # Otherwise a missing uv or folder skips the checks and exits 0.
$env:PYTHONUTF8 = '1'
$root = Split-Path -Parent $PSScriptRoot
$logs = Join-Path ([IO.Path]::GetTempPath()) "jarvis-verify-$PID"
Push-Location -LiteralPath $root
try {
    # Sync once up front so the parallel runs do not compete over the environment.
    uv sync --locked --quiet
    if ($LASTEXITCODE -ne 0) { Write-Host 'FAILED: uv sync --locked'; exit 1 }

    New-Item -ItemType Directory -Force $logs | Out-Null
    $noInput = Join-Path $logs 'stdin'
    New-Item -ItemType File -Force $noInput | Out-Null
    $running = foreach ($check in 'ruff check .', 'mypy src tests', 'pytest -q') {
        $log = Join-Path $logs ($check -split ' ')[0]
        $process = Start-Process uv -ArgumentList "run --no-sync $check" -NoNewWindow -PassThru `
            -RedirectStandardInput $noInput `
            -RedirectStandardOutput "$log.out" -RedirectStandardError "$log.err"
        $null = $process.Handle  # Windows PowerShell loses ExitCode unless the handle is cached.
        [pscustomobject]@{ Name = $check; Process = $process; Log = $log }
    }

    $failed = @()
    foreach ($check in $running) {
        $check.Process.WaitForExit()
        Write-Host "== $($check.Name)"
        Get-Content -Encoding UTF8 "$($check.Log).out", "$($check.Log).err" | Write-Host
        if ($check.Process.ExitCode -ne 0) { $failed += $check.Name }
    }
    if ($failed) { Write-Host "FAILED: $($failed -join ', ')"; exit 1 }
    Write-Host 'All checks passed.'
} finally {
    if (Test-Path $logs) { Remove-Item -Recurse -Force $logs }
    Pop-Location
}
