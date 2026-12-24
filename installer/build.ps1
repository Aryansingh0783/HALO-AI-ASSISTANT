# Builds dist/Halo and dist/Halo-Setup-<version>.exe.
# Needs uv, and Inno Setup 6 (jrsoftware.org) in .tools\inno or its usual place.
param([switch]$Trial, [switch]$SkipProgram, [switch]$Fast)
$ErrorActionPreference = 'Stop'
$env:PYTHONUTF8 = '1'
$root = Split-Path -Parent $PSScriptRoot

function Invoke-Step([string]$Name, [scriptblock]$Step) {
    Write-Host "== $Name"
    & $Step
    if ($LASTEXITCODE -ne 0) { throw "$Name failed" }
}

Push-Location -LiteralPath $root
try {
    $compiler = @(
        "$root\.tools\inno\ISCC.exe"
        "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe"
    ) | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
    if (-not $compiler) { throw 'Inno Setup 6 is missing.' }

    if (-not $SkipProgram) {
        Invoke-Step 'Packages' { uv sync --locked --quiet --group package }
        Invoke-Step 'Icon and licences' { uv run --no-sync python installer/prepare.py }
        Invoke-Step 'Program' {
            uv run --no-sync pyinstaller --noconfirm --log-level ERROR `
                --workpath build/pyinstaller --distpath dist installer/halo.spec
        }
    }
    $version = uv run --no-sync python -c "from importlib.metadata import version; print(version('halo'))"
    $options = @("/DAppVersion=$version", '/Qp')
    if ($Trial) { $options += '/DTrial' }
    if ($Fast) { $options += '/DFast' }
    Invoke-Step 'Installer' { & $compiler @options installer/halo.iss }
    Get-ChildItem dist -Filter '*Setup*.exe' | Get-FileHash -Algorithm SHA256 |
        ForEach-Object { "$($_.Hash.ToLower())  $(Split-Path -Leaf $_.Path)" }
} finally {
    Pop-Location
}
