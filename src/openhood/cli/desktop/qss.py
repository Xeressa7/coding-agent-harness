"""The desktop stylesheet, generated from one palette (pure string; no Qt, no color literals).

Every color comes from `cli/themes.py`; changing the theme changes the whole window. Object names
(`#sidebar`, `#card`...) are set by the widgets in `window.py`; `[kind="..."]` marks variants.
"""

from openhood.cli.themes import Palette

RADIUS_CONTROL = 8
RADIUS_CARD = 12


def stylesheet(p: Palette) -> str:
    return f"""
* {{ font-family: "Segoe UI Variable", "Segoe UI", sans-serif; font-size: 13px; }}
QWidget {{ background: {p.background}; color: {p.foreground}; }}
QLabel {{ background: transparent; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; border: none; }}
QComboBox {{
    background: {p.surface}; color: {p.foreground}; border: 1px solid {p.border};
    border-radius: {RADIUS_CONTROL}px; padding: 6px 10px;
}}
QComboBox QAbstractItemView {{
    background: {p.surface}; color: {p.foreground}; border: 1px solid {p.border};
    selection-background-color: {p.card}; selection-color: {p.primary};
}}
QCheckBox {{ color: {p.foreground}; spacing: 8px; padding: 4px 0 0 0; }}
QCheckBox::indicator {{
    width: 16px; height: 16px; border: 1px solid {p.muted}; border-radius: 4px;
    background: {p.surface};
}}
QCheckBox::indicator:checked {{ background: {p.button_fill}; border-color: {p.button_fill}; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {p.border}; border-radius: 5px; min-height: 24px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QToolTip {{ background: {p.card}; color: {p.foreground}; border: 1px solid {p.border}; }}

#sidebar {{ background: {p.surface}; }}
#sidebar QLabel[kind="brand"] {{ font-size: 15px; font-weight: 500; padding: 4px 8px 12px 8px; }}
#sidebar QLabel[kind="section"] {{ color: {p.muted}; font-size: 11px; padding: 14px 8px 4px 8px; }}
#sidebar QPushButton {{
    background: transparent; color: {p.muted}; text-align: left; border: none;
    padding: 8px 10px; border-radius: {RADIUS_CONTROL}px;
}}
#sidebar QPushButton:hover {{ background: {p.card}; color: {p.foreground}; }}
#sidebar QPushButton:checked {{ background: {p.card}; color: {p.primary}; }}
#sidebar QPushButton[collapsed="true"] {{ text-align: center; padding: 8px 0; }}
#sidebar QPushButton[kind="toggle"] {{ padding: 4px 8px; text-align: center; }}
#sidebar QPushButton:focus {{ border: 1px solid {p.button_fill}; }}

#card {{ background: {p.card}; border-radius: {RADIUS_CARD}px; }}
#card QWidget {{ background: transparent; }}
#card QPlainTextEdit {{ background: {p.surface}; }}
#card[kind="ask"] {{ background: {p.surface}; border: 1px solid {p.button_fill}; }}
#card QLabel[kind="section"] {{ color: {p.muted}; font-size: 11px; padding-top: 6px; }}
#card QLabel[kind="title"] {{ font-weight: 500; font-size: 14px; }}
QLabel[kind="muted"] {{ color: {p.muted}; font-size: 11px; }}
QLabel[kind="hero"] {{ font-size: 24px; font-weight: 500; }}
QLabel[kind="stat"] {{ font-size: 24px; font-weight: 500; }}
QLabel[kind="badge"] {{
    background: {p.card}; color: {p.muted}; border: 1px solid {p.border}; border-radius: 11px;
    padding: 3px 12px; font-size: 11px;
}}
QLabel[kind="badge"][tone="ok"] {{ color: {p.success}; }}
QLabel[kind="badge"][tone="warn"] {{ color: {p.warning}; }}
QLabel[kind="badge"][tone="active"] {{ color: {p.primary}; }}
QLabel[kind="role"] {{ color: {p.muted}; font-size: 11px; }}
QLabel[kind="agent"] {{ color: {p.agent}; font-size: 11px; }}
QLabel[kind="error"] {{ color: {p.error}; }}
QLabel[kind="warn"] {{ color: {p.warning}; }}
QLabel[kind="ok"] {{ color: {p.success}; }}
QLabel[kind="active"] {{ color: {p.primary}; }}

QPlainTextEdit, QLineEdit {{
    background: {p.surface}; color: {p.foreground}; border: 1px solid {p.border};
    border-radius: {RADIUS_CARD}px; padding: 8px 10px; selection-background-color: {p.button_fill};
}}
QPlainTextEdit:focus, QLineEdit:focus {{ border: 1px solid {p.button_fill}; }}

QPushButton {{
    background: {p.card}; color: {p.foreground}; border: 1px solid {p.border};
    border-radius: {RADIUS_CONTROL}px; padding: 7px 14px;
}}
QPushButton:hover {{ border: 1px solid {p.muted}; }}
QPushButton:focus {{ border: 1px solid {p.button_fill}; }}
QPushButton:disabled {{ color: {p.muted}; }}
QPushButton[kind="primary"] {{
    background: {p.button_fill}; border: 1px solid {p.button_fill}; color: {p.foreground};
}}
QPushButton[kind="chip"] {{
    background: {p.card}; color: {p.foreground}; border: 1px solid {p.border};
    border-radius: 14px; padding: 5px 14px; font-size: 12px;
}}
QPushButton[kind="chip"]:checked {{
    background: {p.button_fill}; border: 1px solid {p.button_fill};
}}
QPushButton[kind="chip"]:hover {{ border: 1px solid {p.button_fill}; color: {p.primary}; }}
QPushButton[kind="link"] {{
    background: transparent; border: none; color: {p.primary}; padding: 0; text-align: left;
}}
QPushButton[kind="danger"] {{ color: {p.error}; }}
QPushButton[kind="ghost"] {{
    background: transparent; border: none; color: {p.muted}; padding: 0;
}}
QPushButton[kind="ghost"]:hover {{ color: {p.error}; }}

QTabBar::tab {{
    background: {p.surface}; color: {p.muted}; padding: 8px 14px; margin-right: 4px;
    border-top-left-radius: {RADIUS_CONTROL}px; border-top-right-radius: {RADIUS_CONTROL}px;
}}
QTabBar::tab:hover {{ color: {p.foreground}; }}
QTabBar::tab:selected {{ background: {p.card}; color: {p.foreground}; }}

QTextEdit {{
    background: {p.surface}; color: {p.foreground}; border: 1px solid {p.border};
    border-radius: {RADIUS_CONTROL}px; padding: 6px;
}}
QTextEdit[kind="code"] {{ font-family: "Cascadia Mono", Consolas, monospace; font-size: 12px; }}

QListWidget::item:disabled {{ color: {p.muted}; padding-top: 10px; }}
QListWidget {{ background: transparent; border: none; outline: none; }}
QListWidget::item {{ padding: 7px 10px; border-radius: {RADIUS_CONTROL}px; color: {p.muted}; }}
QListWidget::item:hover {{ background: {p.card}; color: {p.foreground}; }}
QListWidget::item:selected {{ background: {p.card}; color: {p.primary}; }}
"""
