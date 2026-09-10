# GitHub Actions 免费部署

当前：已于 2026-09-09 完成部署并开启自动预约。

- 私有仓库：[guxh537-creator/cupk-library-seat](https://github.com/guxh537-creator/cupk-library-seat)。
- [云端只读检查 #1](https://github.com/guxh537-creator/cupk-library-seat/actions/runs/34240315125) 成功：登录、2A096 规则、个人预约及私有仓库状态读取均通过；20 项保护测试通过。
- `CUPK_USERNAME`、`CUPK_PASSWORD` 已保存到 GitHub Secrets；`CUPK_FREE_ONLY=true`、`CUPK_ENABLED=true` 已核实。
- 账号 Actions 预算为 0 美元，Stop usage 为 Yes；免费额度耗尽停止使用。
- 首次启用后的计划预约为 2026-09-10 08:30，北京时间；尚未测试真实预约提交。

## 费用和时间

使用自己的 **GitHub 私有仓库**，标准 `ubuntu-latest` runner，Python 3.12。GitHub Free 当前包含私有仓库每月 2000 分钟和 500 MB artifact 存储；本项目不使用 artifact 或 Actions 缓存。每天四次计划触发：08:07 运行最多 35 分钟，08:37、09:07、09:37 的三次备用运行各最多 5 分钟，合计每天最多 50 分钟、31 天最多约 1550 分钟。正常首次约 25 分钟，已预约成功后的备用运行通常快速结束。手动检查、重跑和账号其他项目共享免费额度。

**必须先确保免费额度用完后停止，不允许超额付费。** 如果账号没有有效付款方式，官方说明用完额度后会阻止运行。如果账号已有付款方式，在 Billing → Budgets and alerts 为该仓库的 Actions 设置 0 美元预算并勾选 **Stop usage when budget limit is reached**，核对保存结果。单纯设置提醒不会阻止收费。若界面不允许设置有效的零费用硬限制，先不要启用任务；不能仅凭本地变量保证零收费。

预算限制核对完成后，才将仓库变量 `CUPK_FREE_ONLY` 设为 `true`。这是人工确认标记，程序无法代替 GitHub 计费系统强制限制费用。预算或付款设置改变后需重新核对。

定时任务计划在北京时间 08:07 启动，08:29:30 登录，08:30 进入预约；另在 08:37、09:07、09:37 计划备用触发，尽量在 10:00 前执行。提前等待减轻排队延迟的影响，但 **不保证准时或每天触发**。2026-09-10 已授权迟到补约：任务迟到时，以实际运行后的下一分钟为开始，仍在当天 23:00 结束；当前学校要求最短 60 分钟，因此最晚开始为 22:00。免费额度耗尽、网络不可达、座位占用或剩余时长不足仍可能导致漏约。

官方依据：

- [GitHub Actions 免费额度及超额阻止规则](https://docs.github.com/en/billing/concepts/product-billing/github-actions)
- [设置预算并阻止超额使用](https://docs.github.com/en/billing/how-tos/set-up-budgets)
- [定时任务可能延迟或被丢弃](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)

## 仓库内容

建议创建自己的私有仓库 `cupk-library-seat`，把免费部署压缩包里的文件上传到默认分支，保留 `.github/workflows/reserve.yml` 路径。不要把 ZIP 压缩包本身当成程序上传，先解压；不上传 `.secrets`、`.venv` 或本地个人执行记录。

仓库只允许自己和可信人员访问。运行时使用 GitHub 自动生成的 `GITHUB_TOKEN`，仅对该仓库启用 `contents: write`，用于写入 `booking-state/日期.json` 的预约状态。学校学号密码不进入源码、Git 提交或执行记录。

`booking-state` 是持久化防重复记录：在预约 POST 之前先创建当天记录；如果 GitHub 写入失败，就停止预约。如果预约请求超时或进程中断，新 runner 能看到该记录，避免重复请求。GitHub API 的 SHA 校验防止并发覆盖。请勿自动删除这些记录。

此持久化依赖默认分支允许工作流写文件；如果启用了阻止这种提交的分支保护，应先解决配置，不能关闭状态保护来强行预约。

## 账号配置

GitHub 仓库 Settings → Secrets and variables → Actions → Secrets：

| Secret 名称 | 内容 |
| --- | --- |
| `CUPK_USERNAME` | 学校预约账号 |
| `CUPK_PASSWORD` | 学校预约密码 |

这会把学校账号密码交给 GitHub Secrets 存储，并由 GitHub 托管 runner 取出后登录学校预约网站。需要本人同意，或由本人在 GitHub 页面亲自填写。不要新建一个含密码的普通配置文件。

同页 Variables：

| 变量 | 初始值 | 用途 |
| --- | --- | --- |
| `CUPK_FREE_ONLY` | 核对零付费限制后设为 `true` | 允许任务使用免费额度 |
| `CUPK_ENABLED` | `false` | 自动预约开关 |

## 只读云端测试，然后启用

1. Actions → Library seat reservation → Run workflow。手动触发只读取登录、规则和个人预约，不提交预约。
2. 确认任务成功，日志显示登录及 2A096 规则查询成功、`Private repository state access OK`。此检查只证明状态可读；真实运行中，写入失败会在提交预约前停止。
3. 将 `CUPK_ENABLED` 改成 `true`。下一次计划运行才会提交真实预约。源码没有 `push` 触发器，上传或修改代码不会立即预约。
4. 第一次定时运行后在学校个人中心核对座位与时段，之后查看 Actions 日志和当天 `booking-state` 文件。

重新运行旧任务也只做检查，不重复提交预约。工作流从公开仓库或非默认分支运行时会跳过，防止错误部署。

## 暂停和异常

将 `CUPK_ENABLED` 设为 `false`，或在 Actions 禁用该工作流，可暂停后续预约。已经在运行的任务需要另行取消，已提交的预约需去学校网站处理。

GitHub 任务失败不代表一定没预约成功；若当天状态为 `unknown` 或 `submitting`，先查看学校个人中心。程序不会取消已有预约、改选座位、代替到馆签到，也不会更改你确认的最晚开始时间。

GitHub 是否给你发送失败邮件取决于个人 Actions 通知设置。当前未配置微信或短信通知。

本地及云端模拟测试已覆盖时间等待、迟到补约及闭馆前截止、只读重跑、防重复持久化、写入冲突及原有预约保护；云端可达性已验证，真实预约及状态写入仍需首次定时运行后核对。

## 两个账号共用免费 runner

新增的第二个账号使用 `config-secondary.json`（2A103）、`CUPK_USERNAME_2` 和 `CUPK_PASSWORD_2` Secrets；只读云端测试通过后将 `CUPK_SECONDARY_ENABLED=true`。`CUPK_ENABLED` 仍是总开关，单独暂停第二个账号只需将 `CUPK_SECONDARY_ENABLED=false`。

同一台 runner 上的两个独立进程同时等待和运行，不新增一台 runner；每天四次计划任务共最多 50 分钟。登录会话、凭据和防重复记录按账号隔离，第一账号保留原记录路径，第二账号写入 `booking-state/secondary/日期.json`。一个账号失败不会中止另一个；任一失败会使整次工作流显示失败，查看具体日志区分。

学校登录和预约 POST 在两个进程间共用请求锁，每次完成后至少间隔 10 秒再发送下一次；不重发 POST，也不绕过服务器限流。

2026-09-09 双账号部署验证完成：[云端检查 #4](https://github.com/guxh537-creator/cupk-library-seat/actions/runs/34311256997) 中 2A096 和 2A103 登录、规则、个人预约与仓库状态读取均成功，26 项保护测试通过。`CUPK_SECONDARY_ENABLED=true` 已保存；两个账号首次启用后的计划预约为 2026-09-10 08:30。此次检查未提交新预约。

2026-09-10 更新：两个账号均取消 08:32 截止，已通过 29 项测试，包括 12:29:49 启动时预约 12:30–23:00、22:00 最晚开始边界和迟到后防重复。原定时触发、免费用量限制、学校规则及已有预约保护继续生效。

四次触发仍由 GitHub 调度，无法保证至少一次在 10:00 前执行。共用并发组，正在执行的任务不会被备用任务取消；后续运行登录核对已有预约及当天持久化记录，防止重复提交。手动运行和重新运行仍仅检查，最多 5 分钟，使用账号共享的免费额度。
