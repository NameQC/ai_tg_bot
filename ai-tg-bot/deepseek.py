"""DeepSeek API 客户端（OpenAI 兼容接口）。"""
from __future__ import annotations

from typing import Any

import httpx

from config import Config


class DeepSeekError(Exception):
    """DeepSeek 调用失败，携带可展示给用户的错误信息。"""


class DeepSeekClient:
    def __init__(self, config: Config):
        self.config = config
        self._client = httpx.AsyncClient(
            base_url=config.deepseek_base_url,
            headers={
                "Authorization": f"Bearer {config.deepseek_api_key}",
                "Content-Type": "application/json",
            },
            timeout=config.request_timeout,
        )

    async def chat(self, messages: list[dict[str, str]], model: str | None = None) -> str:
        payload: dict[str, Any] = {
            "model": model or self.config.deepseek_model,
            "messages": messages,
            "stream": False,
            "temperature": 0.7,
            "max_tokens": 4096,
        }
        try:
            response = await self._client.post("/chat/completions", json=payload)
        except httpx.TimeoutException as exc:
            raise DeepSeekError("请求超时了，请稍后重试。") from exc
        except httpx.RequestError as exc:
            raise DeepSeekError(f"无法连接 DeepSeek：{exc}") from exc

        if response.status_code != 200:
            detail = ""
            try:
                body = response.json()
                detail = (body.get("error") or {}).get("message", "")
            except Exception:
                detail = response.text[:200]
            raise DeepSeekError(f"DeepSeek 返回错误（{response.status_code}）：{detail or '未知错误'}")

        try:
            data = response.json()
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, ValueError) as exc:
            raise DeepSeekError("DeepSeek 返回的数据格式异常，请重试。") from exc

        return (content or "").strip() or "（模型返回了空内容）"

    async def close(self) -> None:
        await self._client.aclose()
