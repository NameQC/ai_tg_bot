"""AI API 客户端（OpenAI 兼容接口，支持 DeepSeek / Gemini / Groq）。"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from config import Config

logger = logging.getLogger("ai-tg-bot")

# 这些状态码属于临时性故障（服务端繁忙 / 限流 / 网关抖动），重试有机会成功。
RETRY_STATUS = {429, 500, 502, 503, 504}
# 每次重试前的等待秒数；共 3 次请求机会（约 6 秒）。
RETRY_DELAYS = (2, 4)


class DeepSeekError(Exception):
    """AI 服务调用失败，携带可展示给用户的错误信息。"""

    def __init__(self, message: str, status: int | None = None, retryable: bool = False):
        super().__init__(message)
        self.status = status
        self.retryable = retryable


class DeepSeekClient:
    def __init__(self, config: Config):
        self.config = config
        self.provider = self._detect_provider(config.deepseek_base_url)
        self._client = httpx.AsyncClient(
            base_url=config.deepseek_base_url,
            headers={
                "Authorization": f"Bearer {config.deepseek_api_key}",
                "Content-Type": "application/json",
            },
            timeout=config.request_timeout,
        )

    @staticmethod
    def _detect_provider(base_url: str) -> str:
        url = base_url.lower()
        if "generativelanguage.googleapis.com" in url:
            return "Gemini"
        if "groq.com" in url:
            return "Groq"
        return "DeepSeek"

    @staticmethod
    def _detail(response: httpx.Response) -> str:
        try:
            body = response.json()
            detail = (body.get("error") or {}).get("message", "")
        except Exception:
            detail = response.text[:300]
        return (detail or "未知错误")[:300]

    def _error_text(self, status: int | None, detail: str) -> str:
        head = f"{self.provider} 返回错误（{status}）：{detail}"
        if status == 503:
            return head + "\n\n服务暂时繁忙（免费额度高峰期常见），稍等几分钟再发一次，或用 /model 换个模型。"
        if status == 429:
            return head + "\n\n免费额度的每分钟/每天调用次数用完了，等额度重置，或用 /model 切换模型。"
        return head

    async def chat(self, messages: list[dict[str, str]], model: str | None = None) -> str:
        chosen = model or self.config.deepseek_model
        payload: dict[str, Any] = {
            "model": chosen,
            "messages": messages,
            "stream": False,
            "temperature": 0.7,
            "max_tokens": 4096,
        }
        attempts = len(RETRY_DELAYS) + 1
        status: int | None = None
        detail = ""

        for attempt in range(attempts):
            try:
                response = await self._client.post("/chat/completions", json=payload)
            except httpx.TimeoutException as exc:
                raise DeepSeekError("请求超时了，请稍后重试。", retryable=True) from exc
            except httpx.RequestError as exc:
                raise DeepSeekError(f"无法连接{self.provider}：{exc}", retryable=True) from exc

            if response.status_code == 200:
                try:
                    data = response.json()
                    content = data["choices"][0]["message"]["content"]
                except (KeyError, IndexError, ValueError) as exc:
                    raise DeepSeekError(
                        f"{self.provider} 返回的数据格式异常，请重试。", retryable=True
                    ) from exc
                return (content or "").strip() or "（模型返回了空内容）"

            status, detail = response.status_code, self._detail(response)
            if status not in RETRY_STATUS or attempt == attempts - 1:
                break
            logger.warning(
                "%s 临时错误 %s（%s/%s 次），%.0f 秒后自动重试：%s",
                self.provider, status, attempt + 1, attempts,
                RETRY_DELAYS[attempt], detail[:120],
            )
            await asyncio.sleep(RETRY_DELAYS[attempt])

        raise DeepSeekError(
            self._error_text(status, detail),
            status=status,
            retryable=status in RETRY_STATUS,
        )

    async def close(self) -> None:
        await self._client.aclose()
