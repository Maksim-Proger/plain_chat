"""Инструменты агента: интернет, правка файлов и команды терминала."""

from __future__ import annotations

import codecs
import difflib
import hashlib
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import subprocess
import tempfile
import threading
import time
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

import truststore

from .folder_tools import (
    SECRET_FILE, ToolError, guarded_directory, read_project_bytes, regular_stat, resolve_allowed,
)

MAX_WEB_RESULTS = 5
MAX_WEB_CHARS = 20_000
MAX_FETCH_BYTES = 1024 * 1024
MAX_WRITE_CHARS = 200_000
MAX_COMMAND_CHARS = 1_000
MAX_COMMAND_OUTPUT = 20_000
COMMAND_TIMEOUT_SECONDS = 60

WEB_TOOLS = {"web_search", "fetch_url"}
WRITE_TOOLS = {"apply_patch", "edit_file", "write_file", "create_directory"}
TERMINAL_TOOL = "run_command"
AGENT_TOOL_NAMES = WEB_TOOLS | WRITE_TOOLS | {TERMINAL_TOOL}
READ_ONLY_TOOLS = {"list_directory", "read_file", "search_files", *WEB_TOOLS}

_FILE_WRITE_LOCK = threading.Lock()
MAX_EDIT_BYTES = 2 * 1024 * 1024
_NON_TEXT_SUFFIXES = {".pdf", ".docx", ".doc", ".xlsx", ".pptx", ".odt", ".rtf"}
_NON_TEXT_MAGIC = (b"PK\x03\x04", b"PK\x05\x06", b"\xd0\xcf\x11\xe0", b"{\\rtf")


def _tool(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required},
        },
    }


def agent_tool_definitions(folders: list[str], *, allow_terminal: bool) -> list[dict[str, Any]]:
    tools = [
        _tool(
            "web_search",
            "Ищет публичную информацию в интернете и возвращает короткий список результатов.",
            {"query": {"type": "string", "description": "Поисковый запрос"}},
            ["query"],
        ),
        _tool(
            "fetch_url",
            "Читает публичную веб-страницу и возвращает её текст без HTML.",
            {"url": {"type": "string", "description": "Полный http или https URL"}},
            ["url"],
        ),
    ]
    if folders:
        tools.extend([
            _tool(
                "create_directory",
                "Создаёт одну новую папку внутри уже существующей подключённой папки.",
                {"path": {"type": "string", "description": "Абсолютный путь новой папки"}},
                ["path"],
            ),
            _tool(
                "apply_patch",
                "Атомарно применяет несколько точных замен после read_file. Предпочитай этот инструмент полной перезаписи.",
                {
                    "path": {"type": "string", "description": "Абсолютный путь к файлу"},
                    "expected_sha256": {"type": "string", "description": "Ревизия из read_file"},
                    "changes": {
                        "type": "array",
                        "description": "До 20 независимых точных замен",
                        "items": {
                            "type": "object",
                            "properties": {
                                "old_text": {"type": "string"},
                                "new_text": {"type": "string"},
                            },
                            "required": ["old_text", "new_text"],
                        },
                    },
                },
                ["path", "expected_sha256", "changes"],
            ),
            _tool(
                "edit_file",
                "Заменяет один точный фрагмент текстового файла. Сначала получи ревизию через read_file.",
                {
                    "path": {"type": "string", "description": "Абсолютный путь к файлу"},
                    "old_text": {"type": "string", "description": "Точный фрагмент, который нужно заменить"},
                    "new_text": {"type": "string", "description": "Новый текст"},
                    "expected_sha256": {"type": "string", "description": "Ревизия из read_file"},
                },
                ["path", "old_text", "new_text", "expected_sha256"],
            ),
            _tool(
                "write_file",
                "Создаёт текстовый файл. Для перезаписи укажи expected_sha256 из read_file; потребуется подтверждение.",
                {
                    "path": {"type": "string", "description": "Абсолютный путь к файлу"},
                    "content": {"type": "string", "description": "Полное новое содержимое файла"},
                    "expected_sha256": {"type": "string", "description": "Только при перезаписи: ревизия из read_file"},
                },
                ["path", "content"],
            ),
        ])
        if allow_terminal:
            tools.append(_tool(
                "run_command",
                "Выполняет команду Windows после подтверждения. Рабочая папка не ограничивает доступ команды.",
                {
                    "command": {"type": "string", "description": "Команда для cmd.exe"},
                    "cwd": {"type": "string", "description": "Рабочая папка внутри подключённой папки"},
                },
                ["command"],
            ))
    return tools


def _arguments(raw_args: Any) -> dict[str, Any]:
    try:
        args = json.loads(raw_args or "{}") if isinstance(raw_args, str) else (raw_args or {})
    except ValueError as err:
        raise ToolError("Аргументы функции не являются корректным JSON.") from err
    if not isinstance(args, dict):
        raise ToolError("Аргументы функции должны быть объектом JSON.")
    return args


def tool_requires_approval(name: str, raw_args: Any, settings: dict[str, Any]) -> bool:
    if name in READ_ONLY_TOOLS:
        return False
    if name == TERMINAL_TOOL:
        return True
    if name == "write_file":
        try:
            if "expected_sha256" in _arguments(raw_args):
                return True
        except ToolError:
            return True
    return settings.get("agentMode") not in ("never", "ask_when_needed")


def _write_atomic(path: Path, data: bytes, expected: bytes | None) -> None:
    with guarded_directory(path.parent):
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            try:
                stream.write(data)
                stream.close()
                if expected is None:
                    # Link publishes the fully written file without replacing an existing name.
                    os.link(temporary, path)
                else:
                    if read_project_bytes(path, MAX_EDIT_BYTES) != expected:
                        raise ToolError("Файл изменился перед записью. Перечитай его.")
                    os.replace(temporary, path)
            finally:
                stream.close()
                temporary.unlink(missing_ok=True)


def _resolve_writable(requested: Any, roots: list[str]) -> Path:
    if not isinstance(requested, str) or not os.path.isabs(requested):
        raise ToolError("Для записи требуется абсолютный путь.")
    path = Path(requested)
    if not path.name or ":" in path.name or SECRET_FILE.match(path.name) or (
        os.name == "nt" and (path.name.endswith((".", " ")) or path.is_reserved())
    ):
        raise ToolError("Запись в этот файл запрещена.")
    parent = Path(resolve_allowed(str(path.parent), roots))
    target = parent / path.name
    try:
        regular_stat(target)
    except FileNotFoundError:
        pass
    if target.suffix.lower() in _NON_TEXT_SUFFIXES:
        raise ToolError("Этот формат нельзя записывать как обычный текст.")
    return target


def create_directory(args: dict[str, Any], roots: list[str]) -> str:
    requested = args.get("path")
    if not isinstance(requested, str) or not os.path.isabs(requested):
        raise ToolError("Для создания папки требуется абсолютный путь.")
    path = Path(requested)
    if not path.name or ":" in path.name or (
        os.name == "nt" and (path.name.endswith((".", " ")) or path.is_reserved())
    ):
        raise ToolError("Некорректное имя папки.")
    parent = Path(resolve_allowed(str(path.parent), roots))
    target = parent / path.name
    with guarded_directory(parent):
        try:
            target.mkdir()
        except FileExistsError as err:
            raise ToolError("Папка или файл с таким именем уже существует.") from err
    return f"Папка создана: {target}"


def _decode_edit(data: bytes) -> tuple[str, str, bytes]:
    if b"%PDF-" in data[:1024] or data.startswith(_NON_TEXT_MAGIC + (codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        raise ToolError("Этот формат нельзя редактировать как обычный текст.")
    for bom, encoding in ((codecs.BOM_UTF8, "utf-8"), (codecs.BOM_UTF16_LE, "utf-16-le"),
                          (codecs.BOM_UTF16_BE, "utf-16-be"), (b"", "utf-8")):
        if data.startswith(bom):
            try:
                text = data[len(bom):].decode(encoding)
            except UnicodeError as err:
                raise ToolError("Не удалось однозначно определить кодировку файла.") from err
            if any(ord(char) < 32 and char not in "\t\r\n\f" for char in text):
                raise ToolError("Файл не является обычным текстом.")
            return text, encoding, bom
    raise AssertionError("UTF-8 fallback is missing")


def _match_newlines(text: str, fragment: str) -> str:
    if "\r\n" in text and "\n" not in text.replace("\r\n", "") and "\r" not in fragment:
        return fragment.replace("\n", "\r\n")
    return fragment


def _checked_revision(path: Path, revision: Any) -> bytes:
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{64}", revision):
        raise ToolError("Укажи expected_sha256 из read_file.")
    data = read_project_bytes(path, MAX_EDIT_BYTES)
    if hashlib.sha256(data).hexdigest() != revision:
        raise ToolError("Ревизия файла не совпала. Перечитай его.")
    return data


def mutation_preview(name: str, raw_args: str, roots: list[str]) -> str:
    args = _arguments(raw_args)
    if name == "create_directory":
        return f"Создать папку: {args.get('path')}"
    if name in ("apply_patch", "edit_file"):
        if name == "edit_file":
            args = {
                "path": args.get("path"),
                "expected_sha256": args.get("expected_sha256"),
                "changes": [{"old_text": args.get("old_text"), "new_text": args.get("new_text")}],
            }
        path = _resolve_writable(args.get("path"), roots)
        data = _checked_revision(path, args.get("expected_sha256"))
        previous, _, _ = _decode_edit(data)
        updated = _patched_text(previous, _patch_changes(args))
    elif name == "write_file":
        path = _resolve_writable(args.get("path"), roots)
        content = _write_content(args)
        if "expected_sha256" in args:
            data = _checked_revision(path, args["expected_sha256"])
            previous, _, _ = _decode_edit(data)
            updated = _match_newlines(previous, content)
        else:
            previous, updated = "", content
    else:
        return raw_args
    diff = "".join(difflib.unified_diff(
        previous.splitlines(keepends=True),
        updated.splitlines(keepends=True),
        fromfile=f"{path} (до)",
        tofile=f"{path} (после)",
    )) or "Содержимое не изменится."
    return diff[:12_000] + ("\n…diff обрезан…" if len(diff) > 12_000 else "")


def overwrite_preview(raw_args: str, roots: list[str]) -> str:
    return mutation_preview("write_file", raw_args, roots)


def _patch_changes(args: dict[str, Any]) -> list[tuple[str, str]]:
    changes = args.get("changes")
    if not isinstance(changes, list) or not 1 <= len(changes) <= 20:
        raise ToolError("changes должен содержать от 1 до 20 замен.")
    result = []
    for change in changes:
        if not isinstance(change, dict):
            raise ToolError("Каждая замена должна быть объектом.")
        old_text, new_text = change.get("old_text"), change.get("new_text")
        if not isinstance(old_text, str) or not old_text or not isinstance(new_text, str):
            raise ToolError("old_text должен быть непустой строкой, new_text — строкой.")
        result.append((old_text, new_text))
    return result


def _patched_text(text: str, changes: list[tuple[str, str]]) -> str:
    for old_text, new_text in changes:
        old_text = _match_newlines(text, old_text)
        new_text = _match_newlines(text, new_text)
        start = text.find(old_text)
        if start < 0 or text.find(old_text, start + 1) >= 0:
            raise ToolError("Каждая замена должна находить ровно один фрагмент, включая перекрытия.")
        text = text[:start] + new_text + text[start + len(old_text):]
    return text


def _check_python_syntax(path: Path, text: str) -> None:
    if path.suffix.lower() != ".py":
        return
    try:
        compile(text, str(path), "exec")
    except SyntaxError as err:
        raise ToolError(f"Python-синтаксис не прошёл проверку: {err.msg}, строка {err.lineno}.") from err


def apply_patch(args: dict[str, Any], roots: list[str]) -> str:
    path = _resolve_writable(args.get("path"), roots)
    changes = _patch_changes(args)
    with _FILE_WRITE_LOCK:
        data = _checked_revision(path, args.get("expected_sha256"))
        text, encoding, bom = _decode_edit(data)
        edited_text = _patched_text(text, changes)
        _check_python_syntax(path, edited_text)
        edited = bom + edited_text.encode(encoding)
        if len(edited) > MAX_EDIT_BYTES:
            raise ToolError("Результат правки превышает допустимый размер файла.")
        _write_atomic(path, edited, data)
    return f"Файл изменён: {path}\nSHA-256: {hashlib.sha256(edited).hexdigest()}"


def edit_file(args: dict[str, Any], roots: list[str]) -> str:
    return apply_patch({
        "path": args.get("path"),
        "expected_sha256": args.get("expected_sha256"),
        "changes": [{"old_text": args.get("old_text"), "new_text": args.get("new_text")}],
    }, roots)


def _write_content(args: dict[str, Any]) -> str:
    content = args.get("content")
    if not isinstance(content, str):
        raise ToolError("content должен быть строкой.")
    if len(content) > MAX_WRITE_CHARS:
        raise ToolError(f"Содержимое больше {MAX_WRITE_CHARS:,} символов.")
    return content


def write_file(args: dict[str, Any], roots: list[str]) -> str:
    content = _write_content(args)
    path = _resolve_writable(args.get("path"), roots)
    with _FILE_WRITE_LOCK:
        if "expected_sha256" in args:
            expected = _checked_revision(path, args["expected_sha256"])
            previous, encoding, bom = _decode_edit(expected)
            updated = _match_newlines(previous, content)
            _check_python_syntax(path, updated)
            data = bom + updated.encode(encoding)
        else:
            expected = None
            _check_python_syntax(path, content)
            data = content.encode("utf-8")
        _write_atomic(path, data, expected)
    return f"Файл записан: {path}"


def _public_address(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return _public_address(str(ip.ipv4_mapped))
        if ip.sixtofour or ip.teredo or ip.is_site_local or ip.scope_id is not None:
            return False
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


def _get_public_text(url: str) -> str:
    deadline = time.monotonic() + 20

    def remaining() -> float:
        timeout = deadline - time.monotonic()
        if timeout <= 0:
            raise ToolError("Истекло время загрузки страницы.")
        return timeout

    for _ in range(5):
        try:
            parsed = urlsplit(url)
            host = parsed.hostname
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            if (parsed.scheme, port) not in (("http", 80), ("https", 443)) or not host or (
                parsed.username is not None or parsed.password is not None or "%" in host
            ):
                raise ValueError
            host = host.encode("idna").decode("ascii").rstrip(".")
            if host == "localhost" or host.endswith((".local", ".localhost")):
                raise ValueError
            addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            if not addresses or any(not _public_address(item[4][0]) for item in addresses):
                raise ValueError
        except (ValueError, OSError) as err:
            raise ToolError("Разрешены только публичные HTTP(S)-адреса.") from err

        connection = http.client.HTTPConnection(host, port, timeout=remaining())
        try:
            for family, kind, protocol, _, endpoint in addresses:
                sock = socket.socket(family, kind, protocol)
                try:
                    sock.settimeout(remaining())
                    sock.connect(endpoint)  # Используем проверенный sockaddr, не резолвим имя повторно.
                    if parsed.scheme == "https":
                        sock.settimeout(remaining())
                        tls = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                        sock = tls.wrap_socket(sock, server_hostname=host)
                    connection.sock = sock
                    break
                except OSError:
                    sock.close()
                except BaseException:
                    sock.close()
                    raise
            if connection.sock is None:
                raise ToolError("Не удалось подключиться к публичному адресу.")
            target = (parsed.path or "/") + ("?" + parsed.query if parsed.query else "")
            connection.sock.settimeout(remaining())
            connection.request("GET", target, headers={"User-Agent": "PlainChat/2.0", "Accept-Encoding": "identity"})
            with connection.getresponse() as response:
                if response.status in (301, 302, 303, 307, 308):
                    location = response.getheader("Location")
                    if not location:
                        raise ToolError("Перенаправление без адреса.")
                    url = urljoin(url, location)
                    continue
                if not 200 <= response.status < 300:
                    raise ToolError(f"Сайт вернул HTTP {response.status}.")
                if response.getheader("Content-Encoding", "identity").lower() != "identity":
                    raise ToolError("Сайт вернул сжатый ответ вместо запрошенного обычного текста.")
                data = bytearray()
                while len(data) <= MAX_FETCH_BYTES:
                    sock.settimeout(remaining())
                    chunk = response.read1(min(65536, MAX_FETCH_BYTES + 1 - len(data)))
                    if not chunk:
                        break
                    data.extend(chunk)
                charset = response.headers.get_content_charset() or "utf-8"
                try:
                    return data[:MAX_FETCH_BYTES].decode(charset, errors="replace")
                except (LookupError, UnicodeError):
                    return data[:MAX_FETCH_BYTES].decode("utf-8", errors="replace")
        finally:
            connection.close()
    raise ToolError("Слишком много перенаправлений.")


class _DuckDuckGoParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[dict[str, str]] = []
        self._current: dict[str, str] | None = None
        self._capture = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        classes = set((values.get("class") or "").split())
        if tag == "a" and "result__a" in classes:
            self._current = {"title": "", "url": values.get("href") or "", "snippet": ""}
            self._capture = "title"
        elif tag == "a" and "result__snippet" in classes and self._current is not None:
            self._capture = "snippet"

    def handle_data(self, data: str) -> None:
        if self._current is not None and self._capture:
            self._current[self._capture] += data

    def handle_endtag(self, tag: str) -> None:
        if tag != "a" or self._current is None:
            return
        if self._capture == "title":
            url = self._current["url"]
            redirect = parse_qs(urlsplit(url).query).get("uddg")
            if redirect:
                self._current["url"] = redirect[0]
            if self._current["title"].strip() and self._current["url"]:
                self.results.append({key: value.strip() for key, value in self._current.items()})
            self._current = None
        self._capture = ""


class _TextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, _attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style", "noscript"):
            self._skip += 1
        elif tag in ("p", "br", "div", "li", "tr", "h1", "h2", "h3"):
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript") and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def web_search(args: dict[str, Any], _roots: list[str]) -> str:
    query = args.get("query")
    if not isinstance(query, str) or not query.strip():
        raise ToolError("query должен быть непустой строкой.")
    parser = _DuckDuckGoParser()
    parser.feed(_get_public_text("https://html.duckduckgo.com/html/?" + urlencode({"q": query.strip()})))
    results = parser.results[:MAX_WEB_RESULTS]
    if not results:
        return "Поиск не дал результатов."
    lines = []
    for number, item in enumerate(results, start=1):
        lines.append(f"{number}. {item['title']}\n{item['url']}\n{item['snippet'][:500]}")
    return "\n\n".join(lines)[:MAX_WEB_CHARS]


def fetch_url(args: dict[str, Any], _roots: list[str]) -> str:
    url = args.get("url")
    if not isinstance(url, str) or not url.strip():
        raise ToolError("url должен быть непустой строкой.")
    parser = _TextParser()
    parser.feed(_get_public_text(url.strip()))
    text = re.sub(r"\n\s*\n+", "\n\n", "".join(parser.parts))
    text = re.sub(r"[ \t]+", " ", text).strip()
    return text[:MAX_WEB_CHARS] or "Страница не содержит читаемого текста."


def _resolve_cwd(requested: Any, roots: list[str]) -> str:
    if requested:
        return resolve_allowed(requested, roots)
    return os.path.realpath(roots[0])


def run_command(args: dict[str, Any], roots: list[str]) -> tuple[bool, str]:
    command = args.get("command")
    if not isinstance(command, str) or not command.strip():
        raise ToolError("command должен быть непустой строкой.")
    if len(command) > MAX_COMMAND_CHARS:
        raise ToolError("Команда слишком длинная.")
    cwd = _resolve_cwd(args.get("cwd"), roots)
    with tempfile.TemporaryFile() as output_file:
        completed = subprocess.run(
            command, shell=True, cwd=cwd, stdin=subprocess.DEVNULL,
            stdout=output_file, stderr=subprocess.STDOUT, timeout=COMMAND_TIMEOUT_SECONDS,
        )
        output_file.seek(0)
        captured = output_file.read(MAX_COMMAND_OUTPUT + 1)
    output = captured[:MAX_COMMAND_OUTPUT].decode("utf-8", errors="replace").strip()
    if len(captured) > MAX_COMMAND_OUTPUT:
        output += "\n…вывод обрезан…"
    return completed.returncode == 0, f"Код выхода: {completed.returncode}\n{output or '(нет вывода)'}"


HANDLERS = {
    "web_search": web_search,
    "fetch_url": fetch_url,
    "create_directory": create_directory,
    "apply_patch": apply_patch,
    "edit_file": edit_file,
    "write_file": write_file,
    "run_command": run_command,
}


def run_agent_tool(name: str, raw_args: Any, roots: list[str], settings: dict[str, Any]) -> tuple[bool, str]:
    handler = HANDLERS.get(name)
    if handler is None:
        return False, f"Неизвестная функция: {name}"
    if name == TERMINAL_TOOL and not settings.get("allowTerminal"):
        return False, "Команды терминала отключены в настройках."
    if name in WRITE_TOOLS | {TERMINAL_TOOL} and not roots:
        return False, "Сначала подключите папку проекта."
    try:
        args = _arguments(raw_args)
        if name == TERMINAL_TOOL:
            return run_command(args, roots)
        return True, handler(args, roots)
    except ToolError as err:
        return False, str(err)
    except (OSError, ValueError, http.client.HTTPException, subprocess.SubprocessError) as err:
        return False, f"Не удалось выполнить: {err}"
