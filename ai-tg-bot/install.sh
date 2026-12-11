#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

echo "==================================="
echo " AI Telegram Bot（ai-tg-bot）一键安装"
echo "==================================="

# systemd 服务名固定为 ai-tg-bot，与实际文件夹名无关
SERVICE=ai-tg-bot
OLD_SERVICE=deepseek-tg-bot

PY=python3
SUDO=""
if [ "$(id -u)" -ne 0 ]; then SUDO="sudo"; fi
if ! command -v "$PY" >/dev/null 2>&1; then
  echo "错误：没找到 python3"; exit 1
fi
PYVER="$("$PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
if ! "$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)'; then
  echo "错误：需要 Python 3.10 或更高，当前 $("$PY" --version)"
  echo "Ubuntu 20.04 请先执行："
  echo "  sudo apt update && sudo apt install -y software-properties-common"
  echo "  sudo add-apt-repository -y ppa:deadsnakes/ppa && sudo apt update"
  echo "  sudo apt install -y python3.10 python3.10-venv"
  echo "然后把这个脚本里的 PY=python3 改成 PY=python3.10 再跑。"
  exit 1
fi

echo
echo "请填写配置（已有值直接回车保留）："

read_env() {
  local key="$1"
  [ -f "$DIR/.env" ] && grep "^${key}=" "$DIR/.env" | head -1 | cut -d= -f2- || true
}

TOKEN="$(read_env TELEGRAM_BOT_TOKEN)"
APIKEY="$(read_env DEEPSEEK_API_KEY)"
OWNER="$(read_env OWNER_IDS)"
if [ -z "$OWNER" ]; then OWNER="$(read_env OWNER_ID)"; fi
OLD_BASE="$(read_env DEEPSEEK_BASE_URL)"

# 已有配置里用的是 DeepSeek 就把默认项设在 2，避免重跑安装时误切服务商
DEFAULT_PROVIDER=1
case "$OLD_BASE" in *deepseek*) DEFAULT_PROVIDER=2;; esac

echo "选择 AI 服务（决定 API 地址和模型名）："
echo "  1) Gemini  —— 有免费额度，推荐（key 以 AIza 开头）"
echo "  2) DeepSeek —— 需充值（key 以 sk- 开头）"
read -rp "请输入 1 或 2 [$DEFAULT_PROVIDER]: " provider
provider="${provider:-$DEFAULT_PROVIDER}"
case "$provider" in
  2)
    BASE="https://api.deepseek.com"
    MODEL="deepseek-chat"
    MODELS_CFG="deepseek-chat,deepseek-reasoner"
    KEY_LABEL="DeepSeek API Key"
    KEY_PREFIX="sk-"
    ;;
  *)
    BASE="https://generativelanguage.googleapis.com/v1beta/openai"
    MODEL="gemini-3.5-flash-lite"
    MODELS_CFG="gemini-3.5-flash-lite,gemini-3.5-flash"
    KEY_LABEL="Gemini API Key"
    KEY_PREFIX="AIza"
    ;;
esac

read -rp "Telegram Bot Token [${TOKEN:-未填}]: " input; TOKEN="${input:-$TOKEN}"
read -rp "$KEY_LABEL  [${APIKEY:-未填}]: " input; APIKEY="${input:-$APIKEY}"
read -rp "主人 Telegram ID（多个用逗号分隔）[${OWNER:-未填}]: " input; OWNER="${input:-$OWNER}"

if [ -z "$TOKEN" ] || [ -z "$APIKEY" ] || [ -z "$OWNER" ]; then
  echo "错误：三项都不能为空。"; exit 1
fi
case "$APIKEY" in
  "$KEY_PREFIX"*) ;;
  *) echo "提示：key 通常以 $KEY_PREFIX 开头，请确认没复制错（仍会继续安装）。";;
esac
for id in $(echo "$OWNER" | tr ',，' '  '); do
  case "$id" in
    ''|*[!0-9]*) echo "错误：主人 ID 必须是纯数字，多个用逗号分隔。"; exit 1;;
  esac
done

cat > "$DIR/.env" <<EOF
TELEGRAM_BOT_TOKEN=$TOKEN
DEEPSEEK_API_KEY=$APIKEY
OWNER_IDS=$OWNER
DEEPSEEK_BASE_URL=$BASE
DEEPSEEK_MODEL=$MODEL
MODELS=$MODELS_CFG
DB_PATH=./data/bot.db
MAX_HISTORY=20
REQUEST_TIMEOUT=120
SYSTEM_PROMPT=你是一个友好、专业的 AI 助手。请直接、清晰地回答问题，不写废话。
EOF
chmod 600 "$DIR/.env"
echo "配置已写入 .env"

echo "准备虚拟环境..."
# 先确保 python3-venv（ensurepip）可用，否则自动安装
if ! "$PY" -c 'import ensurepip' >/dev/null 2>&1; then
  echo "缺少 python3-venv，自动安装（需要 root 或 sudo 权限）..."
  $SUDO apt-get update -qq
  $SUDO apt-get install -y "python${PYVER}-venv" || {
    echo "错误：python3-venv 安装失败，请手动执行："
    echo "  $SUDO apt-get update && $SUDO apt-get install -y python${PYVER}-venv"
    exit 1
  }
fi
# 校验已有虚拟环境：python 和 pip 必须都能用，否则重建
if [ -d "$DIR/.venv" ]; then
  if [ ! -x "$DIR/.venv/bin/python" ] || ! "$DIR/.venv/bin/python" -m pip --version >/dev/null 2>&1; then
    echo "旧虚拟环境不完整，自动重建..."
    rm -rf "$DIR/.venv"
  fi
fi
if [ ! -d "$DIR/.venv" ]; then
  echo "创建虚拟环境..."
  "$PY" -m venv "$DIR/.venv" || {
    echo "错误：虚拟环境创建失败。"
    echo "请手动执行：$SUDO apt-get install -y python${PYVER}-venv python3-pip"
    exit 1
  }
fi
echo "安装依赖（首次约需 1-2 分钟）..."
"$DIR/.venv/bin/pip" install -q -r "$DIR/requirements.txt"

echo "配置 systemd 服务..."
# 旧版服务名（deepseek-tg-bot）若还在，先停掉，避免两个进程抢同一个 Bot Token
if [ -f "/etc/systemd/system/${OLD_SERVICE}.service" ]; then
  echo "发现旧服务 ${OLD_SERVICE}，自动停用..."
  $SUDO systemctl stop "$OLD_SERVICE" >/dev/null 2>&1 || true
  $SUDO systemctl disable "$OLD_SERVICE" >/dev/null 2>&1 || true
  $SUDO rm -f "/etc/systemd/system/${OLD_SERVICE}.service"
fi
$SUDO tee "/etc/systemd/system/${SERVICE}.service" > /dev/null <<EOF
[Unit]
Description=AI Telegram Bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$DIR
ExecStart=$DIR/.venv/bin/python -B -X utf8 bot.py
Environment=PYTHONUNBUFFERED=1
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF

$SUDO systemctl daemon-reload
$SUDO systemctl enable --now "$SERVICE"

echo
echo "==================================="
echo " 安装完成"
echo "==================================="
$SUDO systemctl status "$SERVICE" --no-pager -l || true
echo
echo "常用命令："
echo "  $SUDO systemctl restart $SERVICE   重启"
echo "  journalctl -u $SERVICE -f         看实时日志"
echo "  /users                                  在 Telegram 里发，主人授权其他用户"
