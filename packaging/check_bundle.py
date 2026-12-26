"""Проверяет, что собранной программе не нужно ничего извне.

Смотрит таблицу импорта каждого .exe, .dll и .pyd в папке сборки. Любая нужная DLL должна лежать
в самой программе, входить в состав Windows или предоставляться драйвером NVIDIA для CUDA.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pefile

# Системные библиотеки Windows и nvcuda.dll из установленного драйвера NVIDIA.
WINDOWS_DLLS = {
    "advapi32.dll", "authz.dll", "bcrypt.dll", "bcryptprimitives.dll", "cabinet.dll", "cfgmgr32.dll", "comctl32.dll",
    "comdlg32.dll", "crypt32.dll", "cryptui.dll", "d2d1.dll", "d3d9.dll", "d3d11.dll", "d3d12.dll", "dbghelp.dll", "dcomp.dll",
    "dnsapi.dll", "dwmapi.dll", "dwrite.dll", "dxgi.dll", "dxva2.dll", "gdi32.dll", "gdiplus.dll", "imm32.dll", "iphlpapi.dll",
    "combase.dll", "imagehlp.dll", "nvcuda.dll",
    "kernel32.dll", "kernelbase.dll", "mpr.dll", "msi.dll", "msimg32.dll", "msvcrt.dll", "ncrypt.dll", "netapi32.dll", "ntdll.dll",
    "ole32.dll", "oleacc.dll", "oleaut32.dll", "opengl32.dll", "pdh.dll", "powrprof.dll", "propsys.dll", "psapi.dll",
    "rpcrt4.dll", "secur32.dll", "setupapi.dll", "shcore.dll", "shell32.dll", "shlwapi.dll", "sspicli.dll",
    "user32.dll", "userenv.dll", "usp10.dll", "uxtheme.dll", "version.dll", "winhttp.dll", "wininet.dll", "winmm.dll", "winspool.drv",
    "wintrust.dll", "wldap32.dll", "ws2_32.dll", "wtsapi32.dll", "d3dcompiler_47.dll", "normaliz.dll",
    "icuuc.dll", "mscms.dll", "uiautomationcore.dll",
}


def is_windows_dll(name: str) -> bool:
    return name in WINDOWS_DLLS or name.startswith(("api-ms-win-", "ext-ms-"))


def imports_of(path: Path) -> set[str]:
    pe = pefile.PE(str(path), fast_load=True)
    pe.parse_data_directories(
        directories=[
            pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"],
            pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT"],
        ]
    )
    entries = [*getattr(pe, "DIRECTORY_ENTRY_IMPORT", []), *getattr(pe, "DIRECTORY_ENTRY_DELAY_IMPORT", [])]
    names = {entry.dll.decode("ascii", "replace").lower() for entry in entries}
    pe.close()
    return names


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    bundle = Path(sys.argv[1])
    binaries = [p for p in bundle.rglob("*") if p.suffix.lower() in (".exe", ".dll", ".pyd")]
    bundled = {p.name.lower() for p in binaries}
    missing: dict[str, list[str]] = {}
    for binary in binaries:
        for dll in imports_of(binary):
            if dll not in bundled and not is_windows_dll(dll):
                missing.setdefault(dll, []).append(binary.name)

    size = sum(p.stat().st_size for p in bundle.rglob("*") if p.is_file())
    print(f"Файлов с кодом: {len(binaries)}, весь размер: {size / 1024 / 1024:.0f} МБ")
    if missing:
        print("Программе нужны библиотеки, которых нет ни внутри неё, ни в Windows:")
        for dll, users in sorted(missing.items()):
            print(f"  {dll}: нужна для {', '.join(users[:4])}")
        return 1
    print("Всё нужное лежит внутри программы, входит в Windows или предоставляется драйвером NVIDIA.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
