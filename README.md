# Altare 每日 Bolts 自动签到

在云电脑上自动打开 [Altare 每日奖励页](https://console.altare.gg/billing/rewards/daily)，登录后点击 **Claim daily reward** 领取当天 Bolts。

账号和密码只保存在本机的 `config.json`，不会写进脚本。微信通知是可选的，走你已经搭好的 `https://notify.waylon.eu.cc/send`。

## 文件

| 文件 | 作用 |
| --- | --- |
| `altare_checkin.py` | 签到脚本 |
| `config.example.json` | 配置示例，里面没有真实账号 |
| `requirements.txt` | Python 依赖 |
| `install_and_run.bat` | Windows 一键安装并首次运行 |
| `README.md` | 本说明 |

第一次成功运行后，还会在本目录生成：

- `config.json`：你的账号、密码，以及可选的通知口令
- `profiles/`：每个账号各自的浏览器登录状态。之后每天会复用，通常不用重新登录
- `logs/altare_checkin.log`：运行记录
- `screenshots/`：失败时的页面截图

## Windows 云电脑

1. 安装 [Python 3.9+](https://www.python.org/downloads/)，安装时勾选 **Add python.exe to PATH**。
2. 把压缩包解压到一个固定文件夹，例如 `C:\altare-checkin`。
3. 双击 `install_and_run.bat`。
   - 它会安装依赖和 Chromium。
   - 如果还没有 `config.json`，会依次询问：
     - Altare 邮箱或用户名
     - 密码（输入时不显示）
     - 备注名
     - 是否再加一个账号
     - 微信通知口令（不用就直接回车）
   - 然后用有界面的浏览器跑一次签到。
4. 如果第一次登录出现验证码、邮箱 6 位验证码或两步验证，就在弹出的浏览器窗口里完成。登录状态会保存下来，以后可以无界面运行。

也可以手动执行：

```bat
python -m pip install -r requirements.txt
python -m playwright install chromium
python altare_checkin.py --headed
```

之后每天运行：

```bat
python altare_checkin.py
```

### 每天自动运行：两种选一种

**方法 A：让脚本自己守着（最简单）**

开一个命令行窗口，进入脚本目录后执行：

```bat
python altare_checkin.py --schedule 09:00
```

启动时会先立刻签到一次，然后每天按这台电脑的本地时间在 09:00 再签到。窗口不要关。关掉窗口或按 Ctrl+C 就会停止。

**方法 B：Windows 任务计划程序**

1. 打开“任务计划程序” → “创建基本任务”。
2. 触发器选“每天”，时间例如 09:00。
3. 操作选“启动程序”：
   - 程序：`python`
   - 参数：`altare_checkin.py --no-prompt`
   - 起始于：脚本所在文件夹，例如 `C:\altare-checkin`
4. 计划任务没有交互窗口，所以要先手动运行一次，把 `config.json` 配好。

## Linux 云电脑

```bash
cd /path/to/altare-checkin
python3 -m pip install -r requirements.txt
python3 -m playwright install --with-deps chromium
python3 altare_checkin.py --headed
```

如果这台 Linux 没有桌面，第一次可以先在有界面的电脑上登录并生成 `profiles/`，再把整个文件夹拷过去。也可以直接无界面运行；若遇到必须手动完成的验证，脚本会提示改用 `--headed`。

每天定时，用 cron：

```bash
crontab -e
```

加上一行（路径换成你的实际目录）：

```cron
0 9 * * * cd /path/to/altare-checkin && /usr/bin/python3 altare_checkin.py --no-prompt >> logs/cron.log 2>&1
```

或者不用 cron，后台常驻：

```bash
nohup python3 altare_checkin.py --schedule 09:00 > logs/schedule.log 2>&1 &
```

## 直接改配置文件

不想交互输入时，把 `config.example.json` 复制为 `config.json`，再改成自己的内容：

```json
{
  "notify_url": "https://notify.waylon.eu.cc/send",
  "notify_key": "",
  "notify_already_claimed": true,
  "accounts": [
    {
      "name": "主账号",
      "email": "you@example.com",
      "password": "your-password"
    }
  ]
}
```

- `accounts` 可以只留 1 个，也可以写多个。脚本会按顺序逐个签到。
- `notify_key` 填 `notify.waylon.eu.cc` 的访问口令后，每次结果会推到微信。留空则不通知。
- `notify_already_claimed` 为 `true` 时，“今天已经签到过”也会通知；改成 `false` 则这种情况不推送。失败和成功仍会通知。
- 以后要重新输入账号，运行：`python altare_checkin.py --setup`
- 只跑其中一个账号：`python altare_checkin.py --account 主账号`

在 Linux / macOS 上，保存配置时会把 `config.json` 权限设为仅当前用户可读写。

## 脚本会做什么

1. 用该账号自己的浏览器配置打开每日奖励页。
2. 如果被跳到登录页 `/login`，自动填入邮箱/用户名和密码，并点击 **Log in**。
3. 看到 **Claimed today** 就记为今天已经领过。
4. 看到 **Claim daily reward** 就点击领取。
5. 如果遇到 Altare 临时繁忙（HTTP 429 / `TRAFFIC_BUSY`），会按大约 3、6、12、24 秒的间隔重试，最多再试 4 次。
6. 尽量从页面读出本次领取的 Bolts 和连续签到天数。余额如果页面上没有显示，就不会编造。
7. 配置了 `notify_key` 时，把成功、已签到或失败的摘要发到微信。

## 注意

- 每日奖励按 UTC 日期计算，一天只能由团队所有者领取一次。如果按钮显示 **Owner can claim**，说明当前团队不是这个账号拥有的，需要先在网页上切换到自己的团队。
- Altare 登录页目前使用邮箱或用户名 + 密码。公开配置里的 Cap 验证当前是关闭的。如果以后登录出现验证、新地点邮箱验证码或两步验证，请用 `--headed` 手动完成一次。
- 不要把 `config.json` 发给别人。
