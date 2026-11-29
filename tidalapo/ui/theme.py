"""Dark theme (colours + Qt style sheet) for the TidalAPO window."""

from __future__ import annotations

BG = "#000000"
SIDEBAR = "#050505"
PANEL = "#121212"
ELEVATED = "#1a1a1a"
HOVER = "#1f1f1f"
SELECTED = "#262626"
BORDER = "#222222"
TEXT = "#ffffff"
MUTED = "#a3a3a3"
DIM = "#6b6b6b"
ACCENT = "#3be0d1"          # active track / selection highlight
ACCENT_DIM = "#103a37"
OK = "#3fb950"
WARN = "#d29922"
BAD = "#f85149"

FONT = '"Segoe UI Variable Text", "Segoe UI", "Noto Sans", sans-serif'

STYLE = f"""
* {{ font-family: {FONT}; }}
QWidget {{ color: {TEXT}; font-size: 13px; }}
QMainWindow, QDialog, QMessageBox {{ background: {BG}; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; }}
QToolTip {{ background: {ELEVATED}; color: {TEXT}; border: 1px solid {BORDER}; padding: 4px; }}
QLabel {{ background: transparent; }}
QLabel#h1 {{ font-size: 30px; font-weight: 700; }}
QLabel#h2 {{ font-size: 19px; font-weight: 700; }}
QLabel#h3 {{ font-size: 15px; font-weight: 700; }}
QLabel#kicker {{ color: {MUTED}; font-size: 11px; font-weight: 600; letter-spacing: 1px; }}
QLabel#muted {{ color: {MUTED}; }}
QLabel#dim {{ color: {DIM}; font-size: 12px; }}
QLabel#sectionTitle {{ color: {MUTED}; font-size: 12px; font-weight: 600; padding: 10px 14px 4px 14px; }}
QLabel#badge {{ background: {ACCENT_DIM}; color: {ACCENT}; border-radius: 6px; padding: 5px 10px;
               font-size: 11px; font-weight: 700; }}
QLabel#badge[state="warn"] {{ background: #3a2c0a; color: {WARN}; }}
QLabel#badge[state="bad"] {{ background: #3d1210; color: {BAD}; }}
QLabel#badge[state="idle"] {{ background: {ELEVATED}; color: {MUTED}; }}

QWidget#sidebar {{ background: {SIDEBAR}; border-right: 1px solid #111; }}
QWidget#queuePanel {{ background: {PANEL}; border-radius: 12px; }}
QWidget#playerBar {{ background: #0b0b0b; border-top: 1px solid {BORDER}; }}

QPushButton {{ background: {ELEVATED}; color: {TEXT}; border: none; border-radius: 17px; padding: 7px 18px;
              min-height: 20px; font-weight: 600; }}
QPushButton:hover {{ background: {SELECTED}; }}
QPushButton:pressed {{ background: #303030; }}
QPushButton:disabled {{ color: {DIM}; background: #111; }}
QPushButton#primary {{ background: {TEXT}; color: #000; }}
QPushButton#primary:hover {{ background: #dcdcdc; }}
QPushButton#nav {{ background: transparent; text-align: left; border-radius: 8px; padding: 6px 12px;
                  min-height: 22px; font-weight: 600; color: #e6e6e6; }}
QPushButton#nav:hover {{ background: {HOVER}; }}
QPushButton#nav:checked {{ background: {SELECTED}; color: {TEXT}; }}
QToolButton {{ background: transparent; border: none; border-radius: 16px; padding: 4px; color: {TEXT}; }}
QToolButton:hover {{ background: {HOVER}; }}
QToolButton:checked {{ background: transparent; }}
QToolButton#round {{ background: {ELEVATED}; border-radius: 16px; }}
QToolButton#round:hover {{ background: {SELECTED}; }}
QToolButton#playButton {{ background: {TEXT}; border-radius: 22px; }}
QToolButton#playButton:hover {{ background: #dcdcdc; }}

QLineEdit {{ background: {ELEVATED}; border: 1px solid transparent; border-radius: 18px; padding: 7px 14px;
            selection-background-color: {ACCENT}; selection-color: #000; }}
QLineEdit:focus {{ border: 1px solid #3a3a3a; }}
QLineEdit#filter {{ border-radius: 10px; background: #0d0d0d; border: 1px solid {BORDER}; }}

QComboBox {{ background: {ELEVATED}; border-radius: 8px; padding: 6px 10px; }}
QComboBox QAbstractItemView {{ background: {ELEVATED}; selection-background-color: {SELECTED}; border: 1px solid {BORDER}; }}
QDoubleSpinBox, QSpinBox {{ background: {ELEVATED}; border-radius: 6px; padding: 4px 6px; }}
QCheckBox {{ spacing: 8px; background: transparent; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border-radius: 4px; border: 1px solid #555; background: #111; }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}
QGroupBox {{ border: 1px solid {BORDER}; border-radius: 12px; margin-top: 14px; padding: 14px; background: {PANEL}; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 14px; padding: 0 6px; color: {MUTED}; }}

QScrollArea {{ border: none; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: #2e2e2e; border-radius: 4px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: #444; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: #2e2e2e; border-radius: 4px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

QTableView, QListView, QTableWidget {{ background: transparent; border: none; outline: 0;
                                       selection-background-color: {SELECTED}; selection-color: {TEXT}; }}
QTableView::item {{ border: none; padding-left: 6px; }}
QTableView::item:hover {{ background: #141414; }}
QTableWidget {{ gridline-color: {BORDER}; }}
QHeaderView {{ background: transparent; }}
QHeaderView::section {{ background: transparent; color: {MUTED}; border: none; border-bottom: 1px solid {BORDER};
                        padding: 6px; font-size: 11px; font-weight: 600; }}

QSlider::groove:horizontal {{ height: 4px; background: #3a3a3a; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {TEXT}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: {TEXT}; width: 12px; height: 12px; margin: -4px 0; border-radius: 6px; }}

QTabBar::tab {{ background: transparent; color: {MUTED}; padding: 7px 16px; border-radius: 15px; margin-right: 6px;
               font-weight: 600; }}
QTabBar::tab:selected {{ background: {TEXT}; color: #000; }}
QTabBar::tab:hover:!selected {{ color: {TEXT}; }}
QTabWidget::pane {{ border: none; }}

QMenu {{ background: {ELEVATED}; border: 1px solid {BORDER}; padding: 6px; border-radius: 8px; }}
QMenu::item {{ padding: 7px 22px; border-radius: 6px; }}
QMenu::item:selected {{ background: {SELECTED}; }}
QMenu::separator {{ height: 1px; background: {BORDER}; margin: 4px 8px; }}
QPlainTextEdit {{ background: #0b0b0b; border: 1px solid {BORDER}; border-radius: 8px; }}
QStatusBar {{ background: {BG}; color: {MUTED}; }}
QSplitter::handle {{ background: {BG}; }}
"""


def apply(app) -> None:  # pragma: no cover - visual
    app.setStyleSheet(STYLE)
