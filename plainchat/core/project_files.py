"""Ленивое дерево проекта и загрузка выбранных текстовых файлов."""

from __future__ import annotations

import os
import re
from pathlib import Path, PurePosixPath
from typing import Any

from .attachments import bytes_to_text, looks_binary
from .folder_tools import (
    SECRET_FILE, SKIPPED_DIRS, ToolError, canonical_roots, guarded_directory,
    is_inside, read_project_bytes, resolve_allowed,
)
from .metering import estimate_text

MAX_TREE_FILE_BYTES = 2 * 1024 * 1024
MAX_CONTEXT_FILE_CHARS = 400_000
EXCLUDED_FILE = re.compile(
    r"\.(log|tmp|bak|bin|exe|dll|pyd|so|zip|7z|rar|png|jpe?g|webp|gif|pdf|docx)$",
    re.IGNORECASE,
)
AUTO_SELECT_MAX_TOKENS = 40_000
AUTO_SELECT_MAX_FILES = 100
AUTO_SELECT_MAX_SCANNED = 5_000
BUILD_FILE_NAMES = {
    "androidmanifest.xml", "build.gradle", "build.gradle.kts", "settings.gradle",
    "settings.gradle.kts", "gradle.properties", "package.json", "tsconfig.json",
    "jsconfig.json", "composer.json", "manifest.json", "pyproject.toml",
    "requirements.txt", "setup.py", "setup.cfg", "pipfile", "cargo.toml", "go.mod",
    "pom.xml",
}
LOCK_FILE_NAMES = {
    "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml",
    "poetry.lock", "pipfile.lock", "cargo.lock", "go.sum", "composer.lock",
}
SOURCE_FILE = re.compile(
    r"\.(py|js|jsx|ts|tsx|java|kt|kts|go|rs|c|h|cpp|hpp|cs|php|rb|swift|dart|sql|sh|ps1)$",
    re.IGNORECASE,
)
RESOURCE_FILE = re.compile(
    r"\.(xml|yaml|yml|toml|ini|cfg|properties|html|css|scss)$",
    re.IGNORECASE,
)
README_FILE = re.compile(r"^readme(\..*)?$", re.IGNORECASE)


def context_relevance(relative: str) -> int | None:
    """0 — сборка/манифесты, 1 — код, 2 — ресурсы, 3 — README; None — не выбирать."""
    path = PurePosixPath(relative.replace(os.sep, "/"))
    name = path.name.lower()
    if name in LOCK_FILE_NAMES:
        return None
    if name in BUILD_FILE_NAMES or path.suffix.lower() in (".csproj", ".sln"):
        return 0
    if SOURCE_FILE.search(name):
        return 1
    if RESOURCE_FILE.search(name):
        return 2
    if README_FILE.match(name):
        return 3
    return None


def _glob_regex(pattern: str, directory_only: bool) -> re.Pattern[str]:
    pattern = pattern.lstrip("/")
    prefix = "(?:^|.*/)" if "/" not in pattern else "^"
    body = ""
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "*":
            if index + 1 < len(pattern) and pattern[index + 1] == "*":
                body += ".*"
                index += 1
            else:
                body += "[^/]*"
        elif char == "?":
            body += "[^/]"
        else:
            body += re.escape(char)
        index += 1
    suffix = "(?:$|/)" if directory_only else "$"
    return re.compile(prefix + body + suffix, re.IGNORECASE)


class IgnoreRules:
    def __init__(self, root: str) -> None:
        self.rules: list[tuple[bool, re.Pattern[str]]] = []
        try:
            text = read_project_bytes(Path(root) / ".gitignore", MAX_TREE_FILE_BYTES).decode("utf-8-sig")
        except (OSError, ToolError, UnicodeError):
            return
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            negated = line.startswith("!")
            if negated:
                line = line[1:]
            directory_only = line.endswith("/")
            self.rules.append((
                negated,
                _glob_regex(line.rstrip("/"), directory_only),
            ))

    def ignored(self, relative: str) -> bool:
        relative = relative.replace(os.sep, "/")
        ignored = False
        for negated, pattern in self.rules:
            if pattern.search(relative):
                ignored = not negated
        return ignored


def scan_directory(root: str, relative: str = "") -> list[dict[str, Any]]:
    root_path = Path(root).resolve(strict=True)
    directory = (root_path / relative).resolve(strict=True)
    if not is_inside(str(root_path), str(directory)):
        raise OSError("Путь находится вне подключённой папки")
    rules = IgnoreRules(str(root_path))
    result = []

    with guarded_directory(directory), os.scandir(directory) as entries:
        ordered = sorted(entries, key=lambda item: (not item.is_dir(follow_symlinks=False), item.name.lower()))
        for entry in ordered:
            if entry.is_symlink() or entry.is_junction():
                continue
            rel = str(PurePosixPath(relative.replace(os.sep, "/")) / entry.name)
            rel = rel.removeprefix("./")
            if entry.is_dir(follow_symlinks=False):
                if entry.name not in SKIPPED_DIRS and not rules.ignored(rel):
                    result.append({
                        "name": entry.name,
                        "path": entry.path,
                        "relative": rel,
                        "isDir": True,
                        "tokens": 0,
                    })
                continue
            if (
                not entry.is_file(follow_symlinks=False)
                or SECRET_FILE.match(entry.name)
                or EXCLUDED_FILE.search(entry.name)
                or rules.ignored(rel)
                or entry.stat(follow_symlinks=False).st_size > MAX_TREE_FILE_BYTES
            ):
                continue
            try:
                data = read_project_bytes(Path(entry.path), MAX_TREE_FILE_BYTES)
                if looks_binary(data):
                    continue
                text = bytes_to_text(data, Path(entry.name).suffix.lower())
            except (OSError, ToolError, ValueError):
                continue
            if text is None:
                continue
            result.append({
                "name": entry.name,
                "path": entry.path,
                "relative": rel,
                "isDir": False,
                "tokens": estimate_text(text),
            })
    return result


def select_relevant_files(
    roots: list[str],
    *,
    max_tokens: int = AUTO_SELECT_MAX_TOKENS,
    max_files: int = AUTO_SELECT_MAX_FILES,
) -> list[str]:
    """Выбирает манифесты, сборку, код, ресурсы и README, не превышая бюджет контекста."""
    candidates: list[tuple[int, int, str, str, int]] = []
    scanned = 0
    for root in roots:
        pending = [""]
        while pending and scanned < AUTO_SELECT_MAX_SCANNED:
            relative = pending.pop()
            try:
                entries = scan_directory(root, relative)
            except (OSError, ToolError):
                continue
            for entry in entries:
                scanned += 1
                if entry["isDir"]:
                    pending.append(entry["relative"])
                    continue
                rank = context_relevance(entry["relative"])
                if rank is None:
                    continue
                depth = len(PurePosixPath(entry["relative"]).parts)
                candidates.append((
                    rank,
                    depth,
                    entry["relative"].casefold(),
                    entry["path"],
                    entry["tokens"],
                ))

    selected: list[str] = []
    total_tokens = 0
    for _rank, _depth, _relative, path, tokens in sorted(candidates):
        if len(selected) >= max_files:
            break
        if total_tokens + tokens > max_tokens:
            continue
        selected.append(path)
        total_tokens += tokens
    return sorted(selected)


def load_project_files(paths: list[str], roots: list[str]) -> list[dict[str, Any]]:
    files = []
    roots = canonical_roots(roots)
    for requested in paths:
        try:
            path = resolve_allowed(requested, roots)
            if SECRET_FILE.match(os.path.basename(path)):
                raise OSError("Файл может содержать секреты")
            data = read_project_bytes(Path(path), MAX_TREE_FILE_BYTES)
            text = bytes_to_text(data, Path(path).suffix.lower())
            if text is None:
                raise OSError(f"Двоичный файл нельзя добавить в контекст: {path}")
            root = next(item for item in roots if is_inside(item, path))
            name = Path(os.path.relpath(path, root)).as_posix()
            files.append({
                "path": path,
                "name": name,
                "text": text[:MAX_CONTEXT_FILE_CHARS],
                "truncated": len(text) > MAX_CONTEXT_FILE_CHARS,
            })
        except (OSError, ToolError, ValueError) as err:
            files.append({
                "path": requested,
                "name": os.path.basename(requested),
                "text": "",
                "error": str(err),
            })
    return sorted(files, key=lambda item: item["name"].casefold())
