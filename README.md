> 2026-09-10 更新：GitHub 定时任务已改用 `qr_reserve.py`，通过学校官方扫码预约入口，仅处理主账号的 2A096。第二账号不再传入定时或手动检查任务。下文旧 `reserve.py` 命令仅供旧版参考。
>
> 每天北京时间 08:07 提前启动，等待到 08:30；另有 08:37、09:07、09:37 三次补跑。GitHub 可能延迟，不能保证 10:00 前启动。运行时按官方可选分钟数计算到当天 23:00；无法满足官方时长选项则不提交。已有有效预约或当天已有提交记录时不重复预约。不会额外调用签到、取消或暂离接口。
>
> 验证情况：本地 38 项测试通过；已用主账号验证外网扫码登录与个人预约查询。今天已有有效预约，因此没有为了测试新增或取消预约。首次定时新预约仍需查看学校返回的记录和签到状态。手动运行工作流只做检查，绿勾不表示新预约成功。

# 图书馆每日座位预约

目标：每天北京时间 **08:30 提交当天**的预约，图书馆二层「油气能源阅览区 IA」（菜单显示“浏览区”）**2A096**，结束时间 **23:00**。

**已于 2026-09-09 部署到 GitHub 私有仓库并开启每日预约。** [查看运行记录](https://github.com/guxh537-creator/cupk-library-seat/actions/workflows/reserve.yml)。云端只读检查通过。2026-09-10 起允许当天迟到补约：实际开始时间顺延到运行后的下一分钟，仍在 23:00 结束；学校至少要求 60 分钟，最晚可预约开始时间为 22:00。2026-09-10 已实际预约 2A096 的 14:27–23:00 并从学校个人预约列表核实。

`CUPK_ENABLED=true`、`CUPK_FREE_ONLY=true` 已保存；学校凭据存于 GitHub Secrets。已核实账号 Actions 预算为 0 美元且 Stop usage 为 Yes。暂停时在仓库 Settings → Secrets and variables → Actions → Variables 将 `CUPK_ENABLED` 改为 `false`。

按“只接受免费”的要求，首选 [GitHub Actions 免费部署说明](FREE_DEPLOY.md)。不需要购买服务器，Mac 关机时也可运行；但 GitHub 定时任务可能延迟甚至不执行，不能保证每天 08:30 预约成功。

## 第二个账号

新增账号（尾号 6704）对应同一区域的 **2A103**，座位编号 `100558256`；第一个账号仍对应 **2A096**。两个账号均按每天 08:30 提交当天至 23:00，迟到时按实际运行后的下一分钟开始，仍在 23:00 结束。

第二个账号使用独立 Secrets `CUPK_USERNAME_2`、`CUPK_PASSWORD_2`，由变量 `CUPK_SECONDARY_ENABLED=true` 启用；改为 `false` 可只暂停第二个账号。总开关 `CUPK_ENABLED` 控制两个账号。

`multi_account.py` 在同一个 runner 上启动两个独立进程，各自登录、查询和预约；一个账号失败不会取消另一个。共享云端等待时间，每日四次计划任务合计最多 50 runner 分钟，不因两个账号翻倍。第一个账号继续使用 `booking-state/日期.json`，第二个使用 `booking-state/secondary/日期.json`，写入仓库时依次执行，避免提交冲突。学校登录和预约 POST 请求间隔至少 10 秒，以遵守同一来源的请求频率限制；等待后开始时间已过则停止，不提交过期时段。

手动运行工作流会检查两个账号，不实际预约。本地检查第二个账号：

```bash
CUPK_PROFILE=secondary .venv/bin/python reserve.py check --credentials .secrets/account-secondary.json
```

## 已核对的规则

2026-09-08 在 [学校预约系统](https://res.cupk.edu.cn/#/ic/seatPredetermine/100557616) 登录查询：

- 区域编号 `100557616`，座位编号 `100558249`，名称 `2A096`。
- 开放 08:30–23:00，最短 60 分钟，最长 870 分钟（14 小时 30 分钟）。
- 当前未开启登录和预约验证码。
- 页面会把已经过去的开始时间顺延至下一分钟。2026-09-10 已按你的确认取消 08:32 限制：迟到时仍尝试当天剩余时段，开始为实际运行后的下一分钟，结束保持 23:00。剩余不足学校要求的最短时长（当前 60 分钟）时跳过。
- 规则中的取消时限 `cancelTime` 为 30 分钟。实际签到要求以预约成功后的官网提示为准；程序只预约，不代替到馆签到。

## 运行方式

程序固定使用北京时间，和主机默认时区无关。Linux 定时器每天 08:29:30 启动，提前登录，08:30 才进入预约步骤。查询耗时、服务器负载和网络延迟都会影响实际提交时刻，不能保证抢到座位。

程序只选择 2A096；座位被占用、闭馆、规则不允许、当天有其他有效预约时停止，不换座、不取消已有预约。只读请求可有限重试；预约 POST 不自动重发。提交后查询个人预约中的座位、开始和结束时间，核对一致才记录成功。

`state/日期.json` 记录提交前状态和最终结果，并使用进程锁防止同时运行。若提交超时，程序查询个人预约确认结果。确认不了会记录 `unknown` 并失败退出，后续运行也不会盲目重复提交。状态为 `submitting`、`unknown`、`rejected` 时，先查看官网再人工处理；不要直接清空状态重试。

## Mac 本地只读检查

本机虚拟环境已安装完成：

```bash
cd '/Users/guxiaohui/Desktop/预约座位'
.venv/bin/python reserve.py check
.venv/bin/python -m unittest -v
```

账号保存在 `.secrets/account.json`，目录权限为 700，文件权限为 600，已加入 `.gitignore`；源代码与部署压缩包不包含密码。该文件是本地明文配置，不是加密保险箱。请求密码使用网站规定的 RSA 公钥加密并经验证证书的 HTTPS 发送，登录 token 只存在于进程内存。

需要重新输入密码时执行 `.venv/bin/python reserve.py setup`。也支持同时设置 `CUPK_USERNAME` 和 `CUPK_PASSWORD` 环境变量；不要把实际密码写进命令行或代码。

## 免费部署

免费方案使用 GitHub 私有仓库和标准 Ubuntu runner，每天计划 08:07 提前启动，08:29:30 登录，08:30 进入预约流程；另在 08:37、09:07、09:37 增加三次备用触发，争取在 10:00 前执行。首次提前运行最多 35 分钟，三次备用运行各最多 5 分钟，每天合计最多 50 分钟，31 天至多约 1550 runner 分钟（不含手动检查及重跑），低于 GitHub Free 当前的每月 2000 分钟额度；该额度与账号其他私有仓库共享。先确认不允许超额收费，再启用任务。见 [免费部署说明](FREE_DEPLOY.md)。

GitHub 云端需要能通过正常网络访问 `https://res.cupk.edu.cn/`。本机验证可访问不代表云端可访问，部署后先手动触发只读检查。不需要域名。

提前启动只能容纳一部分排队延迟。若任务迟到，程序会按实际时间尝试当天剩余时段；不改变 23:00 的结束时间，也不取消已有预约。见 [GitHub 官方定时事件说明](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)。

## 备选：在已有的免费 Ubuntu 设备安装

把 `cupk-seat-deploy.tar.gz` 上传到自己的服务器并解压，然后进入解压后的目录。压缩包不含账号密码，需要在服务器重新输入。

```bash
mkdir -p cupk-seat-src
tar -xzf cupk-seat-deploy.tar.gz -C cupk-seat-src
cd cupk-seat-src
sudo apt-get update
sudo apt-get install -y python3 python3-venv ca-certificates
sudo bash deploy/install.sh
```

安装脚本创建专用用户 `cupk-seat`，程序位于 `/opt/cupk-seat`，凭据位于 `/etc/cupk-seat/account.json`，执行记录位于 `/var/lib/cupk-seat`。首次安装不会自动开启定时器。

输入账号并验证（密码隐藏输入）：

```bash
sudo -u cupk-seat /opt/cupk-seat/.venv/bin/python /opt/cupk-seat/reserve.py setup --credentials /etc/cupk-seat/account.json
sudo -u cupk-seat /opt/cupk-seat/.venv/bin/python /opt/cupk-seat/reserve.py check --credentials /etc/cupk-seat/account.json
```

确认输出“登录、座位、规则及个人预约查询成功”后，开启时钟同步和定时器：

```bash
sudo timedatectl set-ntp true
timedatectl status
sudo systemd-analyze verify /etc/systemd/system/cupk-seat.service /etc/systemd/system/cupk-seat.timer
systemd-analyze calendar '*-*-* 08:29:30 Asia/Shanghai'
sudo systemctl enable --now cupk-seat.timer
systemctl list-timers cupk-seat.timer
```

检查下一次启动时间对应北京时间 08:29:30。`enable --now` 启用的是定时器，不会立即提交一次预约。定时器不补执行关机期间错过的任务。

查看运行结果：

```bash
sudo journalctl -u cupk-seat.service -n 60 --no-pager
sudo ls -l /var/lib/cupk-seat
```

预约失败会使服务返回非零状态并保留日志。当前没有配置微信、短信或邮件推送，需在官网个人中心或服务器日志查看结果。

暂停每日预约：

```bash
sudo systemctl disable --now cupk-seat.timer
```

若当次服务已经启动，暂停定时器不会停止这次运行，可另执行 `sudo systemctl stop cupk-seat.service`；若请求已发送，应到官网确认结果。停止程序不会取消已有预约。

## 验证范围与维护

- 只读联调：登录、公共配置、2A096 规则、个人预约列表。
- 模拟测试覆盖时间边界、占用检查、座位身份核对、重复提交、提交后验证、响应丢失、进程中断和验证码变化。
- 尚未在 Linux 服务器实装运行，已于 2026-09-10 本地实际预约 2A096 并核对成功；云端定时的真实提交仍需运行后核对。
- 学校更新接口、账号密码、验证码或预约规则后，程序可能停止并报告错误，需要重新验证。修改座位必须同时核对座位编号与名称。

实现依据为网站公开前端：`config/config.js`、`chunk-e67d8da4_1758072601795.js`、`chunk-bea8137a_1758072601795.js`、`chunk-2d6f8859_1758072601795.js`。程序调用正常登录与预约接口，不执行签到，也不绕过验证码或时长限制。

2026-09-09 双账号部署验证完成：[云端检查 #4](https://github.com/guxh537-creator/cupk-library-seat/actions/runs/34311256997) 中 2A096 和 2A103 登录、规则、个人预约与仓库状态读取均成功，26 项保护测试通过。`CUPK_SECONDARY_ENABLED=true` 已保存；两个账号首次启用后的计划预约为 2026-09-10 08:30。此次检查未提交新预约。

2026-09-10 上午备用触发：北京时间 08:07、08:37、09:07、09:37，共四次。多个运行不会取消正在执行的任务；后续运行检查已有预约和防重复记录，不盲目重发。遇到 GitHub 整体调度延迟时仍可能全部晚于 10:00，迟到补约授权继续有效。
