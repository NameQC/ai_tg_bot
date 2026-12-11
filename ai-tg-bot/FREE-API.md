# 换成免费 API（Gemini / Groq）

机器人本身是**通用的 OpenAI 兼容客户端**，用哪家模型只取决于 `.env` 里三行配置，代码不用改。对话列表、新对话、用户管理等所有功能都不受影响。

> 先测服务器网络能不能连到服务商，连不上就换另一家（见文末）。

---

## 方案 A：Google Gemini（推荐，免绑卡）

### 1. 拿 API Key
1. 打开 https://aistudio.google.com/apikey
2. 用 Google 账号登录，点 **Create API key**，复制生成的 key（`AIza` 开头）

### 2. 改 `.env`
```bash
cd /opt/ai-tg-bot
nano .env
```
把这四行改成：
```ini
DEEPSEEK_API_KEY=AIza你的GeminiKey
DEEPSEEK_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai
DEEPSEEK_MODEL=gemini-3.5-flash-lite
MODELS=gemini-3.5-flash-lite,gemini-3.5-flash
```

### 3. 重启并测试
```bash
systemctl restart ai-tg-bot
journalctl -u ai-tg-bot -f
```
去 Telegram 发条消息，能回复就成了。

### 免费额度参考
Gemini 免费层按分钟/按天限流，个人机器人够用。免费层的数据可能被 Google 用于改进产品，别在里面发敏感信息。

---

## 方案 B：Groq（速度快，免绑卡）

### 1. 拿 API Key
1. 打开 https://console.groq.com/keys
2. 注册/登录后点 **Create API Key**，复制（`gsk_` 开头）

### 2. 改 `.env`
```ini
DEEPSEEK_API_KEY=gsk_你的GroqKey
DEEPSEEK_BASE_URL=https://api.groq.com/openai/v1
DEEPSEEK_MODEL=llama-3.3-70b-versatile
MODELS=llama-3.3-70b-versatile,openai/gpt-oss-120b
```

### 3. 重启并测试
```bash
systemctl restart ai-tg-bot
journalctl -u ai-tg-bot -f
```

### 免费额度参考
约 30 次/分钟、1000 次/天，足够个人或小群使用。额度按组织计算。

---

## 网络连通性测试（先做这个）

大陆服务器通常连不上 Google。先测：

```bash
# 测 Gemini
curl -sS -m 10 -o /dev/null -w "Gemini HTTP:%{http_code} 耗时:%{time_total}s\n" https://generativelanguage.googleapis.com/
# 测 Groq
curl -sS -m 10 -o /dev/null -w "Groq HTTP:%{http_code} 耗时:%{time_total}s\n" https://api.groq.com/
```

- 返回 `HTTP:400`/`401`/`404` 等任意数字 → 网络通，能用
- 超时 / `Connection refused` / `Could not resolve host` → 连不上，换另一家；两家都连不上就只能给服务器配代理，或继续用付费的 DeepSeek（充 10 元能用很久）

---

## 关于模型名

`MODELS` 和 `DEEPSEEK_MODEL` 里的模型名必须是服务商当前支持的 ID，写错会报 `404 model not found`。如果不确定有哪些模型：

- Gemini：在 AI Studio 页面的模型下拉框里看
- Groq：https://console.groq.com/docs/models

机器人内点「🤖 模型」按钮即可在这些模型间切换，按钮内容由 `MODELS` 自动生成。

---

## 注意

- 换服务商后，`data/bot.db` 里的历史对话完全保留，上下文照常工作
- 之前用 DeepSeek 时保存的对话里，用户手动切换过的模型名若不在新 `MODELS` 里，不影响默认对话；重新用 `/model` 选一次即可
- API Key 不要发到公开场合，泄露了去后台重置
