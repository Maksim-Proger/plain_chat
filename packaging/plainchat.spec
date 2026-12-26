# Описание сборки для PyInstaller. Запускается из packaging/build.ps1.
# Python, Qt и все библиотеки попадают внутрь программы: на компьютере пользователя ничего ставить не нужно.
import re
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files

ROOT = Path(SPECPATH).parent
VOICE_MODEL = ROOT / ".tools" / "voice_model"
VOCAL_MODEL = ROOT / ".tools" / "vocal_model"

# Части Qt, которыми программа не пользуется: без них она заметно легче.
UNUSED_QT = re.compile(
    r"opengl32sw|d3dcompiler|Qt6(Qml|Quick|Pdf|VirtualKeyboard|OpenGL|Svg|Designer|Sql|Test|Xml|Concurrent|Help)"
    r"|plugins[\\/](qmltooling|tls|networkinformation|generic|iconengines|sqldrivers|platforminputcontexts)"
    r"|imageformats[\\/]q(pdf|svg|tiff|tga|icns|wbmp)"
    r"|platforms[\\/]q(direct2d|minimal|offscreen|vnc)",
    re.IGNORECASE,
)
# Из переводов Qt нужен только русский для стандартных кнопок и меню.
UNUSED_TRANSLATION = re.compile(r"translations[\\/](?!qtbase_ru\.qm)", re.IGNORECASE)


def is_needed(entry) -> bool:
    name = entry[0]
    return not UNUSED_QT.search(name) and not UNUSED_TRANSLATION.search(name)


analysis = Analysis(
    [str(ROOT / "plainchat" / "__main__.py")],
    pathex=[str(ROOT)],
    datas=[
        (str(ROOT / "plainchat" / "assets"), "plainchat/assets"),
        (str(VOICE_MODEL), "plainchat/assets/voice_model"),
        (str(VOCAL_MODEL), "plainchat/assets/vocal_model"),
    ] + collect_data_files("speechbrain", include_py_files=True) + collect_data_files("audio_separator"),
    hiddenimports=[
        "linkify_it",
        "truststore",
        "speechbrain.dataio.encoder",
        "speechbrain.inference.speaker",
        "speechbrain.lobes.features",
        "speechbrain.lobes.models.ECAPA_TDNN",
        "speechbrain.processing.features",
        "speechbrain.utils.parameter_transfer",
    ],
    excludes=["tkinter", "test", "pytest", "PIL", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtOpenGL", "PySide6.QtSvg", "PySide6.QtPdf"],
)
analysis.binaries = [entry for entry in analysis.binaries if is_needed(entry)]
analysis.datas = [entry for entry in analysis.datas if is_needed(entry)]

archive = PYZ(analysis.pure)
executable = EXE(
    archive,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="PlainChat",
    console=False,
    upx=False,
    icon=str(ROOT / "packaging" / "icon.ico"),
)
COLLECT(executable, analysis.binaries, analysis.datas, upx=False, name="PlainChat")
