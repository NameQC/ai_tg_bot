"""配置加载：优先读取项目根目录的 .env，其次读取系统环境变量。"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent
load_dotenv(PROJECT_ROOT / ".env")


def _get(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _get_int(name: str, default: int) -> int:
    raw = _get(name, str(default))
    try:
        return int(raw)
    except ValueError:
        return default


def _parse_ids(raw: str) -> frozenset[int]:
    """解析逗号或空格分隔的多个 Telegram ID，忽略非法项。"""
    ids: set[int] = set()
    for part in raw.replace("，", ",").split(","):
        for token in part.split():
            if token.isdigit() and int(token) > 0:
                ids.add(int(token))
    return frozenset(ids)


def _parse_models(raw: str) -> tuple[str, ...]:
    """解析逗号分隔的模型 ID 列表，去重保序，至少返回一个。"""
    models: list[str] = []
    for part in raw.replace("，", ",").split(","):
        token = part.strip()
        if token and token not in models:
            models.append(token)
    return tuple(models) if models else ("deepseek-chat", "deepseek-reasoner")


@dataclass(frozen=True)
class Config:
    telegram_token: str
    deepseek_api_key: str
    deepseek_base_url: str
    deepseek_model: str
    models: tuple[str, ...]
    db_path: Path
    owner_ids: frozenset[int]
    system_prompt: str
    max_history: int
    request_timeout: int

    @property
    def owner_id(self) -> int:
        """兼容旧代码：返回其中一个主人 ID。"""
        return min(self.owner_ids) if self.owner_ids else 0

    def is_owner(self, user_id: int) -> bool:
        return user_id in self.owner_ids

    @property
    def ready(self) -> bool:
        return bool(self.telegram_token and self.deepseek_api_key and self.owner_ids)

    @classmethod
    def load(cls) -> "Config":
        db_raw = _get("DB_PATH", "./data/bot.db")
        db_path = Path(db_raw)
        if not db_path.is_absolute():
            db_path = PROJECT_ROOT / db_path
        return cls(
            telegram_token=_get("TELEGRAM_BOT_TOKEN"),
            deepseek_api_key=_get("DEEPSEEK_API_KEY"),
            deepseek_base_url=_get("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/"),
            deepseek_model=_get("DEEPSEEK_MODEL", "deepseek-chat"),
            models=_parse_models(_get("MODELS")),
            db_path=db_path,
            owner_ids=_parse_ids(_get("OWNER_IDS") or _get("OWNER_ID")),
            system_prompt=_get(
                "SYSTEM_PROMPT",
                "你是一个友好、专业的 AI 助手。请直接、清晰地回答问题，不写废话。",
            ),
            max_history=max(1, _get_int("MAX_HISTORY", 20)),
            request_timeout=max(10, _get_int("REQUEST_TIMEOUT", 120)),
        )
