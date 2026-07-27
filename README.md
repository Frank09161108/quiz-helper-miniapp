# 微信小程序每周答题助手

这是一个仅在 Windows 10/11 交互式桌面运行的自动化程序。它锁定微信小程序窗口，
用通义千问视觉模型识别当前页面和按钮坐标；答题时先查询 SQLite，未命中才调用
通义千问文本模型。只有成绩页明确显示的正确答案才会进入正式题库。

## 运行逻辑

1. 首次识别登录状态；未登录时按窗口相对坐标连续完成“员工登录、姓名、密码、
   登录”，中间不重复调用模型，提交后再识别一次确认结果。
2. 进入当前答题活动并开始答题。
3. 每题按规范化题干查询 `data/question_bank.sqlite3`。
4. 命中时按正确答案文字匹配本期选项；未命中时调用 `qwen-plus`。
5. 交卷后滚动成绩页，把平台显示的正确答案和解析写回 SQLite。

`attempts` 表保存本次实际选择及来源，`questions` 表只保存平台确认答案。
写入前会按规范化题干及选项集合查重：新题插入；已有题答案一致时不做任何写入；
答案变化时不再修改题库，而是把题目、旧答案和候选新答案输出到
`data/pending_answer_updates.json`，等待人工确认；新题仍会正常新增。

若需按历史审计日志恢复旧答案，可先备份数据库，再执行：

```powershell
.\.venv\Scripts\python.exe -m wechat_quiz_bot rollback-answer-updates `
  --config .\config.toml
```

历史重复题可在备份数据库后运行：

```powershell
.\.venv\Scripts\python.exe -m wechat_quiz_bot deduplicate-db `
  --config .\config.toml
```

## 第一次配置

在 PowerShell 7 中执行：

```powershell
Set-Location -LiteralPath "E:\Coding\微信小程序"
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
```

编辑 `config.toml`：

- `account.employee_name`：员工姓名。
- `account.employee_password`：登录密码。
- `window.title_keyword`：能唯一匹配小程序窗口的标题片段。
- `schedule.day` / `schedule.time`：每周运行日期和时间。
- `automation.question_load_wait_seconds`：服务器初始化题目的专用等待时间；网络较慢时
  可从默认的 6 秒提高到 10 秒。
- `automation.option_click_wait_seconds`：选项点击后等待截图校验的时间，默认 0.8 秒。
- `automation.multi_first_option_wait_seconds`：多选题点击第一个选项后等待页面稳定的
  时间，默认 2 秒；后续选项之间不等待。
- `automation.selection_verify_attempts`：点击后核对实际勾选状态并补点的最大轮数，
  默认 3 次；校验不一致时不会进入下一题。
- `automation.low_confidence_retries`：视觉模型返回低置信度时重新截图解析的次数。
- `automation.result_expand_wait_seconds`：点击“查看答案解析”后等待题卡展开的时间。

密钥按以下顺序读取：

1. 项目根目录 `.env` 中的 `DASHSCOPE_API_KEY=sk-...`；
2. 当前进程的 `DASHSCOPE_API_KEY` 环境变量。

如环境变量经常读取失败，复制 `.env.example` 为 `.env` 后填写即可；`.env` 已被
`.gitignore` 排除。

## 逐项验证

先打开微信及答题小程序，再运行：

```powershell
.\.venv\Scripts\python.exe -m wechat_quiz_bot list-windows
.\.venv\Scripts\python.exe -m wechat_quiz_bot check-api --config .\config.toml
```

把第一条命令中能唯一匹配小程序的标题片段写入 `window.title_keyword`。首次建议把
`automation.dry_run` 改成 `true`，运行以下命令只识别当前页面而不点击：

```powershell
.\.venv\Scripts\python.exe -m wechat_quiz_bot run --config .\config.toml
```

识别正确后，将 `dry_run` 改回 `false`，再执行同一命令完成一次答题。

## 导入已有成绩长截图

可以从本项目提供的首次成绩截图预先建立题库：

```powershell
.\.venv\Scripts\python.exe -m wechat_quiz_bot import-result-image `
  ".\第一次答题记录.jpg" --config .\config.toml
```

程序会把长图切成重叠分片，只导入题干、全部选项及平台正确答案均完整的题目。
如本地保留了人工复核的 `seed/first_result_verified.json`，可无需消耗模型额度重建：

```powershell
.\.venv\Scripts\python.exe -m wechat_quiz_bot import-seed `
  ".\seed\first_result_verified.json" --config .\config.toml
```

`seed/` 包含实际题目数据，默认不会提交到版本库。

## 每周自动运行

先确保手动完整运行成功，再执行：

```powershell
pwsh -NoProfile -ExecutionPolicy Bypass -File .\install_weekly_task.ps1
```

计划任务名为 `WeChatWeeklyQuizBot`。界面自动化要求届时用户已经登录 Windows、
微信正在运行且小程序窗口已打开；因此计划任务使用交互模式，不适合锁屏或无人
登录的会话。需要删除时执行：

```powershell
schtasks.exe /Delete /TN WeChatWeeklyQuizBot /F
```

## 失败保护

- 页面识别置信度低、按钮缺失或坐标越界时立即停止，不盲点。
- 模型猜测不会直接进入正式题库。
- 运行截图保存在 `artifacts/`，便于定位识别错误；该目录不会提交到版本库。
- 若题目连续三次未切换，程序停止，避免重复切换多选项。

## 测试

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```
