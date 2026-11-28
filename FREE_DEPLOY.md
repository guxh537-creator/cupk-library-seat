# 当前免费部署

程序已部署到现有 GitHub 私有仓库。当前版本、每日时间、开关和验证范围见 [README.md](README.md)。

日常不需要打开 Mac 或手动运行。GitHub 定时运行可能延迟；备选触发不会保证 10:00 前成功。

仓库 Settings → Secrets and variables → Actions → Variables：

- `CUPK_ENABLED=true`：启用主账号；`false` 暂停。
- `CUPK_FREE_ONLY=true`：免费限制必须启用。
- `CUPK_SECONDARY_ENABLED=true`：启用副账号。
- `CUPK_TERTIARY_ENABLED=true`：启用第三账号。
- 第四账号的定时预约开关在工作流中设置为 `false`，自 2026-11-29 起停用。

主账号 Secrets 为 `CUPK_USERNAME` 与 `CUPK_PASSWORD`，不要把实际密码放入源码、命令行或截图。

学校 WebVPN 使用主账号的融合门户账号。另设置仓库 Secret `CUPK_WEBVPN_PASSWORD` 为融合门户密码，工作流会通过 `CUPK_WEBVPN_ENABLED=true` 启用网关连接。副账号和第三账号的图书馆登录仍使用各自的 Secrets。

账号 Billing 的 Actions 预算已设为 0 美元并开启 Stop usage。八次计划任务的配置时长上限合计 1,240 分钟／31 天，不含手动运行及其他仓库消耗。额度不足时停止，不能保证每一天都有可用额度。

手动 Run workflow 仅验证云端扫码登录和状态读取，不会创建预约。每日真实预约仅由首次 schedule 事件触发。成功与否应以学校个人预约列表为准。
