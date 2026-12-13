"""Оценка контекста, тарифы, расходы и резервирование бюджета."""

from __future__ import annotations

import json
import math
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any


def _int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


@dataclass(frozen=True)
class Usage:
    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0

    @classmethod
    def from_api(cls, raw: dict[str, Any] | None) -> "Usage":
        raw = raw or {}
        details = raw.get("prompt_tokens_details") or {}
        cache_read = _int(
            raw.get("cache_read_input_tokens") or details.get("cached_tokens")
        )
        cache_write = _int(raw.get("cache_creation_input_tokens"))
        total_input = _int(
            raw.get("prompt_tokens")
            if "prompt_tokens" in raw
            else raw.get("input_tokens")
        )
        regular_input = (
            max(0, total_input - cache_read - cache_write)
            if "prompt_tokens" in raw
            else total_input
        )
        return cls(
            input=regular_input,
            output=_int(
                raw.get("completion_tokens")
                if "completion_tokens" in raw
                else raw.get("output_tokens")
            ),
            cache_read=cache_read,
            cache_write=cache_write,
        )

    def as_dict(self) -> dict[str, int]:
        return {
            "input": self.input,
            "output": self.output,
            "cacheRead": self.cache_read,
            "cacheWrite": self.cache_write,
        }


@dataclass(frozen=True)
class Rates:
    """Тарифы в рублях за один миллион токенов."""

    input: float
    output: float
    cache_read: float
    cache_write: float

    @classmethod
    def from_dict(cls, raw: Any) -> "Rates | None":
        if not isinstance(raw, dict) or "input" not in raw or "output" not in raw:
            return None
        try:
            input_rate = max(0.0, float(raw["input"]))
            return cls(
                input=input_rate,
                output=max(0.0, float(raw["output"])),
                cache_read=max(0.0, float(raw.get("cacheRead", input_rate))),
                cache_write=max(0.0, float(raw.get("cacheWrite", input_rate))),
            )
        except (TypeError, ValueError):
            return None

    def cost(self, usage: Usage) -> float:
        return (
            usage.input * self.input
            + usage.output * self.output
            + usage.cache_read * self.cache_read
            + usage.cache_write * self.cache_write
        ) / 1_000_000


def estimate_text(text: str) -> int:
    """Быстрая оценка с запасом: ASCII ≈ 3 символа/токен, Unicode ≈ 1 символ/токен."""
    if not text:
        return 0
    units = sum(1 if ord(char) < 128 else 3 for char in text)
    return max(1, math.ceil(units / 3 * 1.10))


def estimate_request(
    messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None
) -> int:
    total = 4
    if tools:
        total += estimate_text(json.dumps(tools, ensure_ascii=False))
    for message in messages:
        total += 4 + estimate_text(str(message.get("role") or ""))
        content = message.get("content")
        if isinstance(content, str):
            total += estimate_text(content)
        elif isinstance(content, list):
            for part in content:
                if part.get("type") == "text":
                    total += estimate_text(part.get("text") or "")
                elif part.get("type") == "image_url":
                    total += 1600
        if message.get("tool_calls"):
            total += estimate_text(
                json.dumps(message["tool_calls"], ensure_ascii=False)
            )
    return total


@dataclass(frozen=True)
class Estimate:
    tokens: int
    input_rub: float
    output_rub: float

    @property
    def total_rub(self) -> float:
        return self.input_rub + self.output_rub


def estimate_cost(tokens: int, output_tokens: int, rates: Rates | None) -> Estimate:
    if rates is None:
        raise BudgetError("Для выбранной модели не задан тариф.")
    return Estimate(
        tokens=tokens,
        input_rub=rates.cost(Usage(input=tokens)),
        output_rub=rates.cost(Usage(output=output_tokens)),
    )


class BudgetError(Exception):
    pass


class TokenLimitExceeded(BudgetError):
    def __init__(self, tokens: int, limit: int) -> None:
        self.tokens = tokens
        self.limit = limit
        super().__init__(f"Контекст ≈ {tokens:,} токенов при лимите {limit:,}.")


@dataclass(frozen=True)
class Reservation:
    estimate: Estimate


class ExpenseTracker:
    """Потокобезопасный учёт. Резерв не даёт параллельным чатам обойти лимит."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        self._session = 0.0
        self._reserved = 0.0
        self._month = ""
        self._month_spent = 0.0
        self._refresh_month()

    @staticmethod
    def _month_key() -> str:
        return datetime.now().astimezone().strftime("%Y-%m")

    def _refresh_month(self) -> None:
        month = self._month_key()
        if month == self._month:
            return
        self._month = month
        self._month_spent = 0.0
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return
        for line in lines:
            try:
                entry = json.loads(line)
                if str(entry.get("date", "")).startswith(month):
                    self._month_spent += float(entry.get("costRub", 0))
            except (ValueError, TypeError):
                continue

    def snapshot(self) -> dict[str, float]:
        with self._lock:
            self._refresh_month()
            return {
                "session": self._session,
                "month": self._month_spent,
                "reserved": self._reserved,
            }

    @staticmethod
    def _check(
        estimate: Estimate,
        settings: dict[str, Any],
        spent_session: float,
        spent_month: float,
        reserved: float,
        allow_token_overflow: bool,
    ) -> None:
        token_limit = int(settings.get("maxContextTokens", 60_000))
        if (
            token_limit > 0
            and estimate.tokens > token_limit
            and not allow_token_overflow
        ):
            raise TokenLimitExceeded(estimate.tokens, token_limit)

        projected = spent_session + reserved + estimate.total_rub
        session_limit = float(settings.get("sessionLimitRub", 300))
        if session_limit > 0 and projected > session_limit:
            raise BudgetError(
                f"Сессионный лимит: {projected:.2f} ₽ из {session_limit:.2f} ₽."
            )

        projected_month = spent_month + reserved + estimate.total_rub
        month_limit = float(settings.get("monthlyLimitRub", 3000))
        if month_limit > 0 and projected_month > month_limit:
            raise BudgetError(
                f"Месячный лимит: {projected_month:.2f} ₽ из {month_limit:.2f} ₽."
            )

    def preflight(
        self,
        tokens: int,
        rates: Rates | None,
        settings: dict[str, Any],
        allow_token_overflow: bool = False,
    ) -> Estimate:
        estimate = estimate_cost(
            tokens, int(settings.get("maxOutputTokens", 4096)), rates
        )
        with self._lock:
            self._refresh_month()
            self._check(
                estimate,
                settings,
                self._session,
                self._month_spent,
                self._reserved,
                allow_token_overflow,
            )
        return estimate

    def reserve(
        self,
        tokens: int,
        rates: Rates | None,
        settings: dict[str, Any],
        allow_token_overflow: bool,
    ) -> Reservation:
        estimate = estimate_cost(
            tokens, int(settings.get("maxOutputTokens", 4096)), rates
        )
        with self._lock:
            self._refresh_month()
            self._check(
                estimate,
                settings,
                self._session,
                self._month_spent,
                self._reserved,
                allow_token_overflow,
            )
            self._reserved += estimate.total_rub
        return Reservation(estimate)

    def cancel(self, reservation: Reservation) -> None:
        with self._lock:
            self._reserved = max(
                0.0, self._reserved - reservation.estimate.total_rub
            )

    def settle(
        self,
        reservation: Reservation,
        raw_usage: dict[str, Any] | None,
        *,
        chat_id: str,
        model: str,
        rates: Rates,
    ) -> dict[str, Any]:
        usage = Usage.from_api(raw_usage)
        estimated = not raw_usage
        cost = (
            reservation.estimate.total_rub if estimated else rates.cost(usage)
        )
        cache = (
            "hit" if usage.cache_read else "write" if usage.cache_write else "none"
        )
        entry = {
            "date": datetime.now().astimezone().isoformat(timespec="seconds"),
            "chatId": chat_id,
            "model": model,
            "usage": usage.as_dict(),
            "costRub": round(cost, 6),
            "estimated": estimated,
            "cache": cache,
        }
        with self._lock:
            self._refresh_month()
            self._reserved = max(
                0.0, self._reserved - reservation.estimate.total_rub
            )
            self._session += cost
            self._month_spent += cost
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry
