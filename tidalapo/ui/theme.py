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
TEAL, TEAL_DIM, TEAL_BG = "#3be0d1", "#103a37", "#0b2a27"
GOLD = "#ffd432"            # TIDAL's hi-res ("MAX") gold
BADGE_MINT = "#2fe0a8"      # TIDAL's mint-green quality badge (CD quality)
GOLD_DIM, GOLD_BG = "#3d3209", "#2a2306"
#: The accent (playing track, switches, selection...). Teal normally; gold while a hi-res track plays
#: (see set_accent). Read it at paint time - it can change while the app runs.
ACCENT, ACCENT_DIM, ACCENT_BG = TEAL, TEAL_DIM, TEAL_BG
#: Height of the player bar. It floats over the bottom of the window (frosted glass over the page), so
#: scrolling content leaves this much room at its end.
PLAYER_H = 88
OK = "#3fb950"
WARN = "#d29922"
ORANGE = "#f0883e"          # quality-badge warning (kept apart from gold)
BAD = "#f85149"

FONT = ('"Segoe UI Variable Text", "Segoe UI", ".AppleSystemUIFont", "SF Pro Text", "Helvetica Neue", '
        '"Noto Sans", sans-serif')
NAV_IDLE = "#8c8c8c"        # TIDAL: white at 55 %
SECTION = "#5c5c5c"         # TIDAL: white at 30-35 %

def build_style() -> str:
    """The application style sheet for the current accent."""
    return f"""
* {{ font-family: {FONT}; }}
QWidget {{ color: {TEXT}; font-size: 14px; }}
QMainWindow, QDialog, QMessageBox {{ background: {BG}; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; }}
QToolTip {{ background: {ELEVATED}; color: {TEXT}; border: 1px solid {BORDER}; padding: 4px; }}
QLabel {{ background: transparent; }}
QLabel#h1 {{ font-size: 27px; font-weight: 700; }}
QLabel#h2 {{ font-size: 19px; font-weight: 700; }}
QLabel#h3 {{ font-size: 15px; font-weight: 700; }}
QLabel#kicker {{ color: {MUTED}; font-size: 11px; font-weight: 600; letter-spacing: 1px; }}
QLabel#muted {{ color: {MUTED}; }}
QLabel#dim {{ color: {DIM}; font-size: 12px; }}
QLabel#sectionTitle {{ color: {SECTION}; font-size: 13px; font-weight: 600; padding: 12px 12px 4px 12px; }}
QLabel#badge {{ background: qradialgradient(cx:0.5, cy:0.5, radius:0.8, fx:0.5, fy:0.45, stop:0 #0f3b2d, stop:0.7 #061511, stop:1 #061511); color: {BADGE_MINT}; border: 1px solid #16483a;
               border-radius: 17px; padding: 7px 16px; font-size: 13px; font-weight: 600; }}
QLabel#badge[state="hires"] {{ background: qradialgradient(cx:0.5, cy:0.5, radius:0.8, fx:0.5, fy:0.45, stop:0 #3d3108, stop:0.7 #161203, stop:1 #161203); color: {GOLD}; border-color: #5c4a10; }}
QLabel#badge[state="warn"] {{ background: qradialgradient(cx:0.5, cy:0.5, radius:0.8, fx:0.5, fy:0.45, stop:0 #3a1d0c, stop:0.7 #150a04, stop:1 #150a04); color: {ORANGE}; border-color: #5a3015; }}
QLabel#badge[state="bad"] {{ background: qradialgradient(cx:0.5, cy:0.5, radius:0.8, fx:0.5, fy:0.45, stop:0 #3a100e, stop:0.7 #150505, stop:1 #150505); color: {BAD}; border-color: #5a1f1b; }}
QPushButton#textLink {{ background: transparent; border: none; color: {MUTED}; font-weight: 600; padding: 4px 6px; }}
QPushButton#textLink:hover {{ color: {TEXT}; }}
QLabel#infoNote {{ background: #0c1716; color: #a9d8d3; border: 1px solid #1d3533; border-radius: 8px;
                  padding: 8px 12px; }}
QLabel#badge[state="idle"] {{ background: #0e0e0e; color: {DIM}; border-color: {BORDER}; }}

QWidget#sidebar {{ background: {SIDEBAR}; border-right: 1px solid #111; }}
QWidget#playerBar {{ background: transparent; border: none; }}   /* painted: frosted glass (PlayerBar) */
QWidget#navPill {{ background: #141414; border-radius: 16px; }}

QPushButton {{ background: {ELEVATED}; color: {TEXT}; border: none; border-radius: 17px; padding: 7px 18px;
              min-height: 20px; font-weight: 600; }}
QPushButton:hover {{ background: {SELECTED}; }}
QPushButton:pressed {{ background: #303030; }}
QPushButton:disabled {{ color: {DIM}; background: #111; }}
QPushButton#primary {{ background: {TEXT}; color: #000; }}
QPushButton#primary:hover {{ background: #dcdcdc; }}
QPushButton#bigPrimary, QPushButton#bigSecondary {{ border-radius: 22px; padding: 10px 24px; min-height: 24px;
                                                   max-height: 24px; font-size: 16px; font-weight: 600; }}
QPushButton#bigPrimary {{ background: {TEXT}; color: #101010; }}
QPushButton#bigPrimary:hover {{ background: #dcdcdc; }}
QPushButton#bigSecondary {{ background: #141414; color: {TEXT}; }}
QPushButton#bigSecondary:hover {{ background: #232323; }}
QPushButton#nav {{ background: transparent; text-align: left; border-radius: 12px; padding: 9px 12px;
                  min-height: 22px; font-weight: 600; color: {NAV_IDLE}; }}
QPushButton#nav:hover {{ color: {TEXT}; }}
QPushButton#nav:checked {{ background: #262626; color: {TEXT}; }}
QToolButton {{ background: transparent; border: none; border-radius: 16px; padding: 4px; color: {TEXT}; }}
QToolButton:hover {{ background: {HOVER}; }}
QToolButton:checked {{ background: transparent; }}
QToolButton#round {{ background: {ELEVATED}; border-radius: 16px; }}
QToolButton#round:hover {{ background: {SELECTED}; }}
QToolButton#playButton {{ background: {TEXT}; border-radius: 22px; }}
QToolButton#playButton:hover {{ background: #dcdcdc; }}

QLineEdit {{ background: {ELEVATED}; border: 1px solid transparent; border-radius: 16px; padding: 5px 12px;
            selection-background-color: {ACCENT}; selection-color: #000; }}
QLineEdit:focus {{ border: 1px solid #3a3a3a; }}
QLineEdit#filter {{ border-radius: 8px; background: transparent; border: 1px solid #262626; padding: 9px 12px; }}
QLineEdit#filter:focus {{ border: 1px solid #4a4a4a; }}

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
QHeaderView::section {{ background: transparent; color: #999999; border: none; border-bottom: 1px solid {BORDER};
                        padding: 6px; font-size: 12px; font-weight: 600; }}

QSlider::groove:horizontal {{ height: 4px; background: #3a3a3a; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {TEXT}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: {TEXT}; width: 12px; height: 12px; margin: -4px 0; border-radius: 6px; }}
QSlider::groove:vertical {{ width: 4px; background: #2e2e2e; border-radius: 2px; }}
QSlider::add-page:vertical {{ background: #2e2e2e; border-radius: 2px; }}
QSlider::sub-page:vertical {{ background: #2e2e2e; border-radius: 2px; }}
QSlider::handle:vertical {{ background: {TEXT}; width: 14px; height: 14px; margin: 0 -5px; border-radius: 7px; }}
QSlider::handle:vertical:hover {{ background: {ACCENT}; }}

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


STYLE = build_style()


def is_gold() -> bool:
    return ACCENT == GOLD


def set_accent(gold: bool) -> bool:
    """Switch the accent to gold (hi-res playing) or back to teal. True if it changed - the caller then
    re-applies the style sheet and refreshes anything that baked the colour in (icons)."""
    global ACCENT, ACCENT_DIM, ACCENT_BG, STYLE
    new = (GOLD, GOLD_DIM, GOLD_BG) if gold else (TEAL, TEAL_DIM, TEAL_BG)
    if (ACCENT, ACCENT_DIM, ACCENT_BG) == new:
        return False
    ACCENT, ACCENT_DIM, ACCENT_BG = new
    STYLE = build_style()
    return True


def apply(app) -> None:  # pragma: no cover - visual
    app.setStyleSheet(build_style())
