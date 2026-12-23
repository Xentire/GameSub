STYLESHEET = """
QMainWindow, QWidget#central, QWidget#scrollContent { background: #15171c; }
QDialog { background: #15171c; }
QScrollArea { background: #15171c; border: none; }
QScrollBar:vertical { background: #15171c; width: 8px; margin: 0; }
QScrollBar::handle:vertical { background: #343c4c; border-radius: 4px; min-height: 30px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QTableWidget { background: #1e222a; color: #e6e8ee; gridline-color: #2a2f3a; border: 1px solid #303747; border-radius: 6px; selection-background-color: #2f5d9e; selection-color: #ffffff; }
QTableWidget::item { padding: 4px 6px; }
QTableWidget::item:selected { background: #2f5d9e; color: #ffffff; }
QHeaderView::section { background: #262c38; color: #b9c2d0; border: none; border-bottom: 1px solid #343c4c; padding: 5px 6px; font-weight: 600; }
QLabel { color: #e6e8ee; font-size: 13px; }
QLabel#titleLabel { font-size: 20px; font-weight: 700; color: #ffffff; }
QLabel#subtitleLabel { color: #9aa3b2; font-size: 12px; }
QLabel#statusLabel { color: #8fd3a8; font-weight: 600; }
QLabel#detailLabel { color: #9aa3b2; font-size: 12px; }
QLabel#previewLabel { color: #f0d9a8; font-size: 13px; background: #1e222a; border-radius: 6px; padding: 8px; }
QGroupBox { color: #b9c2d0; border: 1px solid #2a2f3a; border-radius: 8px; margin-top: 12px; padding: 10px 10px 8px 10px; font-weight: 600; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; }
QComboBox, QLineEdit { background: #1e222a; color: #e6e8ee; border: 1px solid #303747; border-radius: 6px; padding: 5px 8px; min-height: 22px; }
QComboBox:disabled, QLineEdit:disabled { color: #6b7482; }
QComboBox::drop-down { border: none; width: 20px; }
QComboBox QAbstractItemView { background: #1e222a; color: #e6e8ee; selection-background-color: #2f5d9e; }
QPushButton { background: #262c38; color: #e6e8ee; border: 1px solid #343c4c; border-radius: 6px; padding: 6px 14px; }
QPushButton:hover { background: #2f3747; }
QPushButton:disabled { color: #6b7482; }
QPushButton#startButton { background: #2f6fd0; border: none; font-weight: 700; padding: 9px 18px; }
QPushButton#startButton:hover { background: #3b7ee0; }
QPushButton#startButton[running="true"] { background: #b3453a; }
QSlider::groove:horizontal { height: 4px; background: #2a2f3a; border-radius: 2px; }
QSlider::handle:horizontal { width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; background: #4f8fe6; }
QCheckBox { color: #b9c2d0; }
"""
