"""Проверка адресов endpoint'ов перед передачей секретов."""

from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit


def validate_endpoint_url(url: str, *, allow_insecure_http: bool = False) -> None:
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").rstrip(".").lower()
    except ValueError as error:
        raise ValueError("Некорректный адрес endpoint'а.") from error
    if parsed.scheme not in ("http", "https") or not host or parsed.username or parsed.password:
        raise ValueError("Укажите корректный HTTP(S)-адрес без логина и пароля в URL.")
    if parsed.scheme == "https" or allow_insecure_http:
        return
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host == "localhost" or host.endswith(".localhost")
    if parsed.scheme == "http" and not loopback:
        raise ValueError(
            "Для удалённого адреса требуется HTTPS. HTTP разрешён только на loopback "
            "или при явном allowInsecureHttp."
        )
