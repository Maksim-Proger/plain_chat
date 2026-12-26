"""Цвета, значки и стили. Тема следует настройке Windows."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QGuiApplication, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtWidgets import QApplication

LIGHT = {
    "bg": "#ffffff",
    "side": "#f3f4f6",
    "raised": "#ffffff",
    "soft": "#f0f1f4",
    "hover": "#e7e9ed",
    "code": "#f5f6f8",
    "text": "#1f2328",
    "muted": "#626973",
    "border": "#dcdfe4",
    "accent": "#2563eb",
    "accent_text": "#ffffff",
    "danger": "#b42318",
}
DARK = {
    "bg": "#111316",
    "side": "#191b1f",
    "raised": "#202329",
    "soft": "#22252b",
    "hover": "#2a2e35",
    "code": "#191c20",
    "text": "#e6e8eb",
    "muted": "#9aa1ab",
    "border": "#2f333a",
    "accent": "#5b8ef5",
    "accent_text": "#ffffff",
    "danger": "#f97066",
}

# Значки берём из шрифта, который входит в Windows.
GLYPHS = {
    "add": "",
    "settings": "",
    "attach": "",
    "folder": "",
    "send": "",
    "stop": "",
    "close": "",
    "chevron": "",
    "star": "",
    "star_filled": "",
}
ICON_FONTS = ("Segoe Fluent Icons", "Segoe MDL2 Assets")
CODE_FONTS = "Consolas, 'Courier New', monospace"
BASE_FONT_SIZE = 10.5
UI_FONTS = {
    "segoe": ("Segoe UI Variable Text", "Segoe UI"),
    "inter": ("Inter", "Segoe UI"),
    "roboto": ("Roboto", "Segoe UI"),
}
_current_scale = 1.0
_chat_font_size = BASE_FONT_SIZE


def px(value: int | float) -> int:
    return max(1, round(value * _current_scale))


def chat_font_size() -> float:
    return _chat_font_size


def apply_font(app: QApplication, family: str = "segoe", scale: float = 1.0) -> None:
    font = QFont()
    font.setFamilies(list(UI_FONTS.get(family, UI_FONTS["segoe"])))
    font.setPointSizeF(BASE_FONT_SIZE * scale)
    app.setFont(font)


def is_dark() -> bool:
    return QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark


def colors() -> dict[str, str]:
    return DARK if is_dark() else LIGHT


def icon_font(pixel_size: int) -> QFont:
    family = next((name for name in ICON_FONTS if QFontDatabase.hasFamily(name)), ICON_FONTS[-1])
    font = QFont(family)
    font.setPixelSize(pixel_size)
    return font


def icon(name: str, color: str | None = None, size: int = 16) -> QIcon:
    ratio = 2
    pixmap = QPixmap(size * ratio, size * ratio)
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setFont(icon_font(size - 2))
    painter.setPen(QColor(color or colors()["text"]))
    painter.drawText(QRectF(0, 0, size, size), Qt.AlignmentFlag.AlignCenter, GLYPHS[name])
    painter.end()
    return QIcon(pixmap)


def document_css() -> str:
    """Стили текста ответа модели."""
    c = colors()
    return f"""
        p {{ margin: 0 0 8px 0; }}
        ul, ol {{ margin: 0 0 8px 0; }}
        h1 {{ font-size: 17pt; font-weight: 600; margin: 14px 0 6px 0; }}
        h2 {{ font-size: 14pt; font-weight: 600; margin: 14px 0 6px 0; }}
        h3, h4, h5, h6 {{ font-size: 12pt; font-weight: 600; margin: 12px 0 6px 0; }}
        a {{ color: {c['accent']}; }}
        code {{ font-family: {CODE_FONTS}; background-color: {c['code']}; }}
        pre {{ font-family: {CODE_FONTS}; white-space: pre-wrap; margin: 0; }}
        .code-head {{ margin: 0 0 2px 0; font-size: 9pt; }}
        .code-cell {{ background-color: {c['code']}; }}
        blockquote {{ color: {c['muted']}; margin: 0 0 8px 12px; }}
        table {{ border-color: {c['border']}; border-style: solid; border-collapse: collapse; margin: 0 0 10px 0; }}
        th {{ background-color: {c['soft']}; font-weight: 600; }}
    """


def _stylesheet() -> str:
    c = colors()
    return f"""
    QMainWindow, #mainArea, #chatInner {{ background: {c['bg']}; }}
    QToolTip {{ background: {c['raised']}; color: {c['text']}; border: 1px solid {c['border']}; }}

    #sidebar {{ background: {c['side']}; border-right: 1px solid {c['border']}; }}
    #newChat {{
        background: {c['raised']}; border: 1px solid {c['border']}; border-radius: 7px;
        padding: 7px 10px; text-align: left;
    }}
    #newChat:hover {{ background: {c['hover']}; }}
    #chatList {{ background: transparent; border: 0; outline: 0; }}
    #chatList::item {{ border-radius: 6px; margin-bottom: 1px; }}
    #chatList::item:hover, #chatList::item:selected {{ background: {c['hover']}; color: {c['text']}; }}
    #chatRowTitle {{ background: transparent; color: {c['text']}; }}
    #chatDelete, #chipRemove {{ background: transparent; border: 0; border-radius: 4px; }}
    #chatDelete:hover, #chipRemove:hover {{ background: {c['soft']}; }}
    #openVoice, #openSettings {{
        background: transparent; border: 0; border-top: 1px solid {c['border']};
        color: {c['muted']}; padding: 11px 16px; text-align: left;
    }}
    #openVoice:hover, #openSettings:hover {{ color: {c['text']}; }}

    #modelButton {{
        background: transparent; border: 0; border-radius: 6px;
        font-weight: 600; padding: 5px 9px; text-align: left;
    }}
    #modelButton:hover {{ background: {c['soft']}; }}

    #modelPicker {{ background: {c['raised']}; border: 1px solid {c['border']}; }}
    #modelSearch {{ background: transparent; border: 0; border-bottom: 1px solid {c['border']}; padding: 9px 12px; }}
    #modelList {{ background: transparent; border: 0; outline: 0; }}
    #modelMessage {{ color: {c['muted']}; padding: 16px 12px; }}
    #modelShowAll {{ color: {c['muted']}; border-top: 1px solid {c['border']}; padding: 8px 12px; }}
    #modelShowAll::indicator {{ width: 13px; height: 13px; border: 1px solid {c['muted']}; border-radius: 3px; }}
    #modelShowAll::indicator:checked {{ background: {c['accent']}; border-color: {c['accent']}; }}

    #chatScroll {{ background: {c['bg']}; border: 0; }}
    #markdown, #bubble {{ font-size: {chat_font_size()}pt; }}
    QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
    QScrollBar::handle:vertical {{ background: {c['border']}; border-radius: 3px; min-height: 30px; }}
    QScrollBar::handle:vertical:hover {{ background: {c['muted']}; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: none; height: 0; }}

    #placeholderTitle {{ font-size: 16pt; font-weight: 600; }}
    #placeholderText {{ color: {c['muted']}; }}

    #markdown {{ background: transparent; border: 0; }}
    #bubble {{ background: {c['soft']}; border: 0; border-radius: 14px; }}
    #toolLine {{ color: {c['muted']}; font-size: 9.5pt; background: transparent; border: 0; text-align: left; }}
    #toolLine[status="error"] {{ color: {c['danger']}; }}
    #toolDetail {{ color: {c['muted']}; background: {c['soft']}; padding: 6px; }}
    #thinking, #messageNote {{ color: {c['muted']}; }}
    #messageError {{ color: {c['danger']}; border: 1px solid {c['danger']}; border-radius: 8px; padding: 8px 11px; }}
    #messageAction {{ background: transparent; border: 0; color: {c['muted']}; padding: 1px 0; margin-right: 10px; font-size: 9.5pt; }}
    #messageAction:hover {{ color: {c['text']}; }}

    #composer {{ background: {c['raised']}; border: 1px solid {c['border']}; border-radius: 12px; }}
    #composer[dragging="true"] {{ border: 2px solid {c['accent']}; }}
    #input {{ background: transparent; border: 0; }}
    #toolButton {{ background: transparent; border: 0; border-radius: 6px; color: {c['muted']}; padding: 6px 8px; }}
    #toolButton:hover {{ background: {c['soft']}; color: {c['text']}; }}
    #toolButton:checked {{ background: {c['soft']}; color: {c['accent']}; }}
    #sendButton {{ background: {c['accent']}; border: 0; border-radius: 8px; }}
    #sendButton:disabled {{ background: {c['hover']}; }}
    #requestEstimate {{ color: {c['muted']}; font-size: 9pt; padding: 0 6px; }}

    #chip {{ background: {c['raised']}; border: 1px solid {c['border']}; border-radius: 7px; }}
    #chip[variant="folder"] {{ border-style: dashed; }}
    #chip[variant="error"] {{ border-color: {c['danger']}; }}
    #chipLabel {{ background: transparent; font-size: 9.5pt; }}
    #chip[variant="error"] #chipLabel {{ color: {c['danger']}; }}

    QDialog {{ background: {c['raised']}; }}
    #settingsTitle {{ font-size: 14pt; font-weight: 600; }}
    #settingsLabel {{ font-weight: 600; }}
    #settingsHint {{ color: {c['muted']}; font-size: 9.5pt; }}
    #settingsError {{ color: {c['danger']}; }}
    QDialog QLineEdit, QDialog QPlainTextEdit, QDialog QComboBox, #composer QComboBox {{
        background: {c['bg']}; border: 1px solid {c['border']}; border-radius: 7px; padding: 6px 9px;
    }}
    QComboBox QAbstractItemView {{
        background: {c['raised']}; color: {c['text']}; border: 1px solid {c['border']};
        selection-background-color: {c['accent']}; selection-color: {c['accent_text']};
        outline: 0;
    }}
    QComboBox QAbstractItemView::item {{ min-height: 24px; padding: 3px 8px; color: {c['text']}; }}
    QComboBox QAbstractItemView::item:hover,
    QComboBox QAbstractItemView::item:selected,
    QComboBox QAbstractItemView::item:selected:hover {{
        background: {c['accent']}; color: {c['accent_text']};
    }}
    QMenu {{ background: {c['raised']}; color: {c['text']}; border: 1px solid {c['border']}; padding: 4px; }}
    QMenu::item {{ padding: 6px 24px 6px 10px; border-radius: 5px; }}
    QMenu::item:selected {{ background: {c['accent']}; color: {c['accent_text']}; }}
    QMenu::separator {{ height: 1px; background: {c['border']}; margin: 4px 6px; }}
    #primaryButton {{ background: {c['accent']}; color: {c['accent_text']}; border: 0; border-radius: 7px; padding: 7px 16px; }}
    #primaryButton:disabled {{ background: {c['hover']}; color: {c['muted']}; }}
    #secondaryButton {{ background: transparent; border: 1px solid {c['border']}; border-radius: 7px; padding: 7px 16px; }}
    #secondaryButton:hover {{ background: {c['hover']}; }}
    #projectTree {{ background: transparent; }}
    #projectAction {{
        background: transparent; border: 1px solid {c['border']}; border-radius: 5px;
        color: {c['muted']}; padding: 2px 7px;
    }}
    #projectAction:hover {{ background: {c['hover']}; color: {c['text']}; }}
    #projectTree QTreeWidget::indicator {{ width: 13px; height: 13px; }}
    """


def apply_theme(
    app: QApplication,
    font_family: str = "segoe",
    ui_scale: float = 1.0,
    chat_size: float = BASE_FONT_SIZE,
) -> None:
    global _current_scale, _chat_font_size
    _current_scale = max(0.8, min(1.6, ui_scale))
    _chat_font_size = max(8.0, min(18.0, chat_size))
    apply_font(app, font_family, _current_scale)
    c = colors()
    palette = QPalette()
    roles = {
        QPalette.ColorRole.Window: c["bg"],
        QPalette.ColorRole.WindowText: c["text"],
        QPalette.ColorRole.Base: c["bg"],
        QPalette.ColorRole.AlternateBase: c["soft"],
        QPalette.ColorRole.Text: c["text"],
        QPalette.ColorRole.Button: c["raised"],
        QPalette.ColorRole.ButtonText: c["text"],
        QPalette.ColorRole.ToolTipBase: c["raised"],
        QPalette.ColorRole.ToolTipText: c["text"],
        QPalette.ColorRole.Link: c["accent"],
        QPalette.ColorRole.Highlight: c["accent"],
        QPalette.ColorRole.HighlightedText: c["accent_text"],
        QPalette.ColorRole.PlaceholderText: c["muted"],
    }
    for role, value in roles.items():
        palette.setColor(role, QColor(value))
    app.setPalette(palette)
    app.setStyleSheet(_stylesheet())
