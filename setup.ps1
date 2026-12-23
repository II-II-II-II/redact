# One-time setup on Windows (macOS, Linux: setup.sh). The work is in bootstrap.py:
#
#   powershell -ExecutionPolicy Bypass -File setup.ps1            # asks before the big downloads
#   powershell -ExecutionPolicy Bypass -File setup.ps1 --yes      # don't ask
#   powershell -ExecutionPolicy Bypass -File setup.ps1 --help     # all options
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$check = 'import sys; sys.exit(sys.version_info < (3, 11))'
$py = $null
foreach ($v in '3.13', '3.12', '3.11') {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        & py "-$v" -c $check 2>$null
        if ($LASTEXITCODE -eq 0) { $py = @('py', "-$v"); break }
    }
}
if (-not $py) {
    foreach ($c in 'python', 'python3') {
        if (Get-Command $c -ErrorAction SilentlyContinue) {
            & $c -c $check 2>$null
            if ($LASTEXITCODE -eq 0) { $py = @($c); break }
        }
    }
}
if (-not $py) {
    Write-Host 'need Python 3.11+ from python.org, or: winget install Python.Python.3.13'
    exit 1
}
$exe, $rest = $py
& $exe @rest bootstrap.py @args
exit $LASTEXITCODE
