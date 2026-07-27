$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $ProjectRoot

$VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (Test-Path -LiteralPath $VenvPython) {
    & $VenvPython -m wechat_quiz_bot run --config (Join-Path $ProjectRoot "config.toml")
} else {
    python -m wechat_quiz_bot run --config (Join-Path $ProjectRoot "config.toml")
}
exit $LASTEXITCODE
