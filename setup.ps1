# One-time setup on Windows (macOS, Linux: setup.sh). The work is in bootstrap.py:
#
#   powershell -ExecutionPolicy Bypass -File setup.ps1            # asks before the big downloads
#   powershell -ExecutionPolicy Bypass -File setup.ps1 --yes      # don't ask
#   powershell -ExecutionPolicy Bypass -File setup.ps1 --help     # all options
Set-Location -LiteralPath $PSScriptRoot

function Test-Python([string[]]$cmd) {
    if (-not (Get-Command $cmd[0] -ErrorAction SilentlyContinue)) { return $false }
    $rest = @()
    if ($cmd.Count -gt 1) { $rest = $cmd[1..($cmd.Count - 1)] }
    $out = & $cmd[0] @rest -c 'import sys; print(sys.version_info >= (3, 11))' 2>$null
    return ($LASTEXITCODE -eq 0 -and "$out".Trim() -eq 'True')
}

$py = $null
foreach ($c in 'py -3.13', 'py -3.12', 'py -3.11', 'python', 'python3') {
    $cmd = $c -split ' '
    if (Test-Python $cmd) { $py = $cmd; break }
}
if (-not $py) {
    Write-Host 'need Python 3.11+ from python.org, or: winget install Python.Python.3.13'
    exit 1
}
Write-Host "Python: $($py -join ' ')"
$rest = @()
if ($py.Count -gt 1) { $rest = $py[1..($py.Count - 1)] }
& $py[0] @rest bootstrap.py @args
exit $LASTEXITCODE
