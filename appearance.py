"""Qt artwork and report presentation. Log fragments are always escaped."""

from html import escape

from PyQt5.QtCore import QPointF, Qt
from PyQt5.QtGui import QColor, QPainter, QPen, QPixmap, QPolygonF

from reports import Report

STYLE = """
QWidget { background: #101518; color: #ecf2f4; font-size: 14px; }
QLabel { background: transparent; }
QLabel#brand { font-size: 19px; font-weight: 650; }
QLabel#headline { font-size: 25px; font-weight: 650; }
QLabel#help { color: #a9bac1; font-size: 14px; }
QLabel#status { color: #9daeb6; font-size: 13px; }
QLabel#badge { color: #80e4bb; font-size: 13px; }
QLabel#filename { font-weight: 600; color: #d6f9ea; }
QCheckBox { spacing: 9px; padding: 5px 0; font-weight: 600; }
QCheckBox::indicator { width: 16px; height: 16px; border: 1px solid #72918c; background: #171f23; border-radius: 4px; }
QCheckBox::indicator:checked { background: #73e6b5; border: 3px solid #277959; width: 12px; height: 12px; }
QCheckBox::indicator:hover { border-color: #b2feed; }
QComboBox { background: #171f23; border: 1px solid #2c393e; border-radius: 8px; padding: 9px; }
QComboBox QAbstractItemView { selection-background-color: #296851; selection-color: #fff; }
QProgressBar { border: none; background: #253137; }
QProgressBar::chunk { background: #73e6b5; }
QPushButton { background: #253137; border: 1px solid #38474d; border-radius: 7px;
              font-weight: 600; padding: 9px 17px; color: #e8f0f1; }
QPushButton:hover { background: #304148; border-color: #597179; }
QPushButton:pressed { background: #1a2429; }
QPushButton#primary { background: #73e6b5; color: #0b2a20; border-color: #73e6b5; }
QPushButton#primary:hover { background: #94f6cf; }
QPushButton#primary:pressed { background: #5ac89c; }
QPushButton#back { color: #a6ebcd; background: transparent; border: 0; padding-left: 0; }
QPushButton#back:hover { color: white; }
QPushButton:focus, QLineEdit:focus { border: 1px solid #b2feed; }
QPushButton:disabled { background: #20292e; color: #8ea2ab; border-color: #29363c; }
QTabWidget::pane { border: none; border-top: 1px solid #2c383f; top: -1px; }
QTabBar { font-weight: 600; }
QTabBar::tab { padding: 13px 18px; min-width: 116px; color: #9fb0b8; border-bottom: 2px solid transparent; }
QTabBar::tab:selected { color: #82efbf; border-color: #73e6b5; }
QTabBar::tab:hover { color: #f6fffd; }
QFrame#drop { background: #171f23; border: 1px dashed #43585c; border-radius: 14px; }
QFrame#drop QLabel { background: transparent; }
QTextBrowser, QLineEdit { background: #171f23; border: 1px solid #2c393e; border-radius: 10px;
                           selection-background-color: #296851; selection-color: white; padding: 8px; }
QScrollBar:vertical { background: transparent; width: 10px; }
QScrollBar::handle:vertical { background: #40545a; border-radius: 5px; min-height: 24px; }
QScrollBar::handle:vertical:hover { background: #668289; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
"""


def artwork(size: int, mods=False, logo=False) -> QPixmap:
    """Draw an original isometric cube and inspection lens at any display scale."""
    pix = QPixmap(size * 2, size * 2)
    pix.setDevicePixelRatio(2)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size / 128, size / 128)
    p.setPen(Qt.NoPen)

    def face(color, *points):
        p.setBrush(QColor(color))
        p.drawPolygon(QPolygonF([QPointF(x, y) for x, y in points]))

    def cube(x, y, w):
        d = w * 0.53
        h = w * 1.13
        face("#32bc8c", (x - w, y), (x, y + d), (x, y + d + h), (x - w, y + h))
        face("#198062", (x + w, y), (x, y + d), (x, y + d + h), (x + w, y + h))
        face("#89f2c2", (x, y - d), (x + w, y), (x, y + d), (x - w, y))
        face("#58d69e", (x - w, y), (x, y + d), (x, y + d + h * 0.28), (x - w, y + h * 0.28))
        face("#2ba67c", (x + w, y), (x, y + d), (x, y + d + h * 0.28), (x + w, y + h * 0.28))

    if logo:
        cube(64, 32, 55)
    else:
        p.setBrush(QColor("#0c1518"))
        p.drawEllipse(QPointF(64, 107), 48, 9)
        if mods:
            cube(39, 60, 26)
            cube(90, 60, 26)
            cube(64, 31, 26)
        else:
            cube(56, 40, 39)
            p.setPen(QPen(QColor("#112428"), 16, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(94, 90, 112, 108)
            p.setBrush(QColor("#154841"))
            p.drawEllipse(QPointF(80, 76), 23, 23)
            p.setPen(QPen(QColor("#d6fbec"), 8, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(98, 94, 112, 108)
            p.drawEllipse(QPointF(80, 76), 23, 23)
            p.setPen(QPen(QColor("#75dcb2"), 4, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(72, 77, 78, 83)
            p.drawLine(78, 83, 89, 70)
        for x, y, w in [(5, 38, 5), (22, 15, 6), (102, 20, 8), (115, 38, 4), (10, 91, 5)]:
            p.fillRect(x, y, w, w, QColor("#457f72"))
    p.end()
    return pix


def report_html(report: Report) -> str:
    def section(name):
        return f'<p style="margin-top:22px;color:#7fe7bb;font-weight:600">{name}</p>'

    html = [
        f'<span style="font-size:23px;font-weight:600">{escape(report.title)}</span>',
        f'<p style="color:#b0c2cb">{escape(report.explanation)}</p>',
        '<table width="100%" cellspacing="2" cellpadding="4">',
    ]
    for key, value in report.facts:
        color = "#94f5cd" if key == "Check first" else "#e4edf0"
        html.append(
            f'<tr><td width="24%" style="color:#9eb3bb">{escape(key)}</td>'
            f'<td style="color:{color}"><b>{escape(value)}</b></td></tr>'
        )
    html.append("</table>")
    if report.steps:
        html.append(section("What to try"))
        for number, step in enumerate(report.steps, 1):
            html.append(f'<p><b style="color:#7fe7bb">{number}.</b>&nbsp; {escape(step)}</p>')
    for title, items in [("Evidence", report.evidence), ("Scanned files", report.inventory)]:
        if items:
            html.append(section(title))
            html.extend(f'<p style="color:#bbccd3">{escape(item)}</p>' for item in items)
    return "".join(html)
