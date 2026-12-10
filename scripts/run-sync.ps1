param(
    [ValidateSet('normal','watchdog','documents','evidence','invitations','agendas')][string]$Mode = 'normal',
    [switch]$Apply,
    [string]$Python = 'python'
)
$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
Push-Location -LiteralPath $repoRoot
try {
    $syncArguments = @('scraper/run_sync.py','--mode',$Mode)
    if ($Apply) { $syncArguments += '--apply' }
    & $Python @syncArguments
    $syncExitCode = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $syncExitCode
