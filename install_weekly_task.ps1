param(
    [string]$ConfigPath = ""
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
if ([string]::IsNullOrWhiteSpace($ConfigPath)) {
    $ConfigPath = Join-Path $ProjectRoot "config.toml"
}
if (-not (Test-Path -LiteralPath $ConfigPath)) {
    throw "找不到配置文件：$ConfigPath。请先复制 config.example.toml 为 config.toml。"
}

$ConfigText = Get-Content -LiteralPath $ConfigPath -Raw
$DayMatch = [regex]::Match($ConfigText, '(?m)^\s*day\s*=\s*"([^"]+)"')
$TimeMatch = [regex]::Match($ConfigText, '(?m)^\s*time\s*=\s*"([^"]+)"')
$Day = if ($DayMatch.Success) { $DayMatch.Groups[1].Value } else { "MON" }
$Time = if ($TimeMatch.Success) { $TimeMatch.Groups[1].Value } else { "09:00" }

$AllowedDays = @("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")
if ($Day -notin $AllowedDays) {
    throw "schedule.day 必须是 MON/TUE/WED/THU/FRI/SAT/SUN，当前为：$Day"
}
if ($Time -notmatch '^(?:[01]\d|2[0-3]):[0-5]\d$') {
    throw "schedule.time 必须是 HH:mm，当前为：$Time"
}

$TaskName = "WeChatWeeklyQuizBot"
$RunScript = Join-Path $ProjectRoot "run.ps1"
$TaskCommand = "pwsh.exe -NoProfile -ExecutionPolicy Bypass -File `"$RunScript`""

# /IT 很重要：界面自动化只能在用户已登录的交互式桌面中运行。
schtasks.exe /Create /TN $TaskName /TR $TaskCommand /SC WEEKLY /D $Day /ST $Time /IT /F
if ($LASTEXITCODE -ne 0) {
    throw "计划任务创建失败，schtasks 退出码：$LASTEXITCODE"
}
Write-Host "已创建计划任务 $TaskName：每周 $Day $Time（仅在当前用户已登录时运行）。"
