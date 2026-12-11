# Ubuntu 部署指南

长轮询模式，不需要公网 IP、域名、SSL 证书、反向代理。只要服务器能访问 Telegram 和 DeepSeek 即可。

## 最简单方式（Windows + FinalShell）

1. 在本机把 `ai-tg-bot` **整个文件夹**用 FinalShell 左侧本地文件拖到右侧服务器的 `/opt/` 下。
2. 在 FinalShell 终端执行：
   ```bash
   cd /opt/ai-tg-bot
   bash install.sh
   ```
3. 脚本依次问 Telegram Bot Token、DeepSeek API Key、主人 Telegram ID（多个用逗号分隔）。填完回车，剩下的（虚拟环境、依赖、systemd、启动）全自动。
4. 看到 `active (running)` 就成了，去 Telegram 发 `/start` 测试。

> 如果服务器上已有 `.env`，脚本会显示旧值：直接回车保留，输入新值覆盖。
> 想手动控制每一步，再看下面的分步说明。

## 0. 前置条件

- Ubuntu 22.04 / 24.04（自带 Python 3.10+，直接用）；20.04 需先装 Python 3.10
- 服务器能访问 `api.telegram.org` 和 `api.deepseek.com`（中国大陆直连 Telegram 不通，需要海外服务器或代理）
- 三样东西：Bot Token（@BotFather）、DeepSeek API Key（platform.deepseek.com）、主人 Telegram 数字 ID（可多个，@userinfobot 查询）

> 下面命令请**逐条纯文本复制**到终端执行。从富文本粘贴容易带进隐藏标签导致报错。

## 1. 安装基础环境

```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y python3 python3-venv python3-pip nano curl
python3 --version
```

`python3 --version` 必须显示 3.10 或更高。如果是 Ubuntu 20.04（默认 3.8）：

```bash
sudo apt install -y software-properties-common
sudo add-apt-repository -y ppa:deadsnakes/ppa
sudo apt update
sudo apt install -y python3.10 python3.10-venv
python3.10 --version
```

后续创建虚拟环境时把 `python3` 换成 `python3.10`。

## 2. 上传代码到服务器

在服务器上先建目录：

```bash
sudo mkdir -p /opt/ai-tg-bot
sudo chown -R $USER:$USER /opt/ai-tg-bot
```

在你本机（macOS）执行，把源码传上去（**不要传 `.venv`，那是 macOS 建的，Linux 用不了**）：

```bash
cd /Users/mr.b/WorkBuddy/spaces/2026_12_10_02-33-17/ai-tg-bot
scp bot.py config.py storage.py deepseek.py requirements.txt .env.example README.md root@服务器IP:/opt/ai-tg-bot/
```

如果你用 FinalShell，也可以直接把这几个文件上传到 `/opt/ai-tg-bot/`。

## 3. 创建虚拟环境并安装依赖

```bash
cd /opt/ai-tg-bot
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## 4. 配置

```bash
cp .env.example .env
chmod 600 .env
nano .env
```

填入三项（其余保持默认）：

```
TELEGRAM_BOT_TOKEN=你的机器人Token
DEEPSEEK_API_KEY=sk-你的DeepSeek密钥
OWNER_IDS=12345678,87654321
```

`OWNER_IDS` 可填多个纯数字 ID，用逗号分隔，每位主人都能管理用户。不能带 `@` 或其他字符。Ctrl+O 回车保存，Ctrl+X 退出。单个主人也可以继续用旧字段 `OWNER_ID`。

> 不要把真实凭证留在 `.env.example` 里，也不要把 `.env` 发给别人或提交到 git。

## 5. 先手动跑一次，确认没问题

```bash
cd /opt/ai-tg-bot
.venv/bin/python bot.py
```

看到 `Bot 启动中...` 就成功了。去 Telegram 发 `/start` 测试，然后按 Ctrl+C 停掉。

如果这一步报错：
- `缺少必要配置：...` → `.env` 没填对
- 网络相关错误 → 看第 8 节

## 6. 配置 systemd（开机自启 + 崩溃自动重启）

**这一步别省**。只靠 `nohup` 手动起，进程挂了不会自动恢复，还可能因为重复启动出现两个进程抢消息。

```bash
sudo nano /etc/systemd/system/ai-tg-bot.service
```

把下面内容粘贴进去：

```ini
[Unit]
Description=AI Telegram Bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=/opt/ai-tg-bot
ExecStart=/opt/ai-tg-bot/.venv/bin/python -B -X utf8 bot.py
Environment=PYTHONUNBUFFERED=1
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

保存后执行：

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now ai-tg-bot
sudo systemctl status ai-tg-bot
```

看到 `active (running)` 即部署完成。`-X utf8` 保证中文日志不乱码，`Restart=always` 保证崩溃后 10 秒自动拉起。

## 7. 日常运维

```bash
sudo systemctl status ai-tg-bot          # 看状态
sudo systemctl restart ai-tg-bot         # 重启
sudo systemctl stop ai-tg-bot            # 停止
journalctl -u ai-tg-bot -f              # 实时日志
journalctl -u ai-tg-bot -n 50 --no-pager  # 最近 50 行
```

改完 `.env` 或代码后，记得 `sudo systemctl restart ai-tg-bot`。

## 8. 网络排查（机器人不响应时先看这里）

检查 Telegram API 是否解析正确：

```bash
getent hosts api.telegram.org
curl -I https://api.telegram.org
curl -I https://api.deepseek.com
```

- `curl` 返回 `000` 或超时 → 网络不通
- `getent` 解析出的 IP 不在 `149.154.160.0/20` 或 `91.108.4.0/22` 段 → DNS 污染。临时修法是在 `/etc/hosts` 里硬编码一个 Telegram 官方 IP：
  ```bash
  getent ahostsv4 api.telegram.org
  sudo nano /etc/hosts
  # 追加一行：149.154.167.220 api.telegram.org
  sudo systemctl restart ai-tg-bot
  ```
  Telegram 官方 IP 会变，硬编码需要定期更新；更省事的做法是配一个每小时用 DoH 查 A 记录并自动更新 hosts 的定时任务。

再确认没有多个进程抢同一 token：

```bash
ps aux | grep '[b]ot.py'
```

正常应该只有一个 systemd 拉起的进程。

## 9. 更新代码

```bash
sudo systemctl stop ai-tg-bot
cd /opt/ai-tg-bot
# 用 scp / FinalShell 覆盖需要更新的 .py 文件
sudo systemctl start ai-tg-bot
```

数据库 `data/bot.db` 不要删，里面是全部对话历史和授权名单。

## 10. 常见问题

| 现象 | 处理 |
| --- | --- |
| 启动提示缺少配置 | 检查 `.env` 三项，尤其 `OWNER_IDS` 必须是纯数字、多个用逗号分隔 |
| 机器人不响应 | 先 `systemctl status`，再 `getent hosts api.telegram.org`，再看日志 |
| 提示"没有被授权" | 让对方发 `/myid` 拿 ID，主人用 `/users` 授权 |
| 主人进不了用户管理 | 对方 ID 不在 `OWNER_IDS` 列表里 |
| 回复很慢 | `/model` 切回 `deepseek-chat`，`deepseek-reasoner` 推理耗时较长 |
| 日志中文乱码 | systemd 里已加 `-X utf8`，确认没有覆盖 ExecStart |
