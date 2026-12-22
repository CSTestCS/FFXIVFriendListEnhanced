"""Application entry point."""
from __future__ import annotations

import os
import sys
from pathlib import Path

from PySide6.QtGui import QColor, QIcon, QPalette
from PySide6.QtWidgets import QApplication

from .db import Database


INSTANCE_KEY = "FFXIVFriendListEnhanced-single-instance"


def resource(rel: str) -> str:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return str(base / rel)


def dark_palette() -> QPalette:
    p = QPalette()
    c = {
        QPalette.Window: "#232328", QPalette.WindowText: "#e6e6e6", QPalette.Base: "#1b1b1f",
        QPalette.AlternateBase: "#26262c", QPalette.ToolTipBase: "#2e2e35", QPalette.ToolTipText: "#e6e6e6",
        QPalette.Text: "#e6e6e6", QPalette.Button: "#2d2d33", QPalette.ButtonText: "#e6e6e6",
        QPalette.BrightText: "#ff6060", QPalette.Highlight: "#4a6fa5", QPalette.HighlightedText: "#ffffff",
        QPalette.Link: "#7fb0ff", QPalette.PlaceholderText: "#808080",
    }
    for role, col in c.items():
        p.setColor(role, QColor(col))
    p.setColor(QPalette.Disabled, QPalette.Text, QColor("#707070"))
    p.setColor(QPalette.Disabled, QPalette.ButtonText, QColor("#707070"))
    p.setColor(QPalette.Disabled, QPalette.WindowText, QColor("#707070"))
    return p


def selftest(out_path: str) -> int:
    """Used by the CI build to prove the packaged .exe works (incl. OCR)."""
    import traceback

    lines = []
    ok = True
    try:
        from PIL import Image, ImageDraw, ImageFont

        from . import ocr
        from .chatparse import parse_chat_text
        from .ui import main_window  # noqa: F401  (import check of the whole UI)

        lines.append("engines: " + ", ".join(ocr.available_engines()))
        img = Image.new("RGB", (900, 120), (12, 12, 18))
        d = ImageDraw.Draw(img)
        font = None
        for f in ("arial.ttf", "segoeui.ttf", "DejaVuSans.ttf"):
            try:
                font = ImageFont.truetype(f, 22)
                break
            except OSError:
                pass
        d.text((10, 10), "[20:41] Kae Yoshi >> see you at the party", font=font, fill=(255, 170, 220))
        d.text((10, 60), "[20:42] >>Kae Yoshi: on my way!", font=font, fill=(255, 170, 220))
        res = ocr.recognize(img)
        lines += ["ocr: " + l.text for l in res]
        from datetime import datetime

        parsed = parse_chat_text([l.text for l in res], datetime.now())
        lines += [f"parsed: {p.channel} | {p.sender} | {p.text}" for p in parsed]
        ok = any(p.sender == "Kae Yoshi" for p in parsed)
    except Exception:
        ok = False
        lines.append(traceback.format_exc())
    lines.append("RESULT: " + ("OK" if ok else "FAIL"))
    Path(out_path).write_text("\n".join(lines), encoding="utf-8")
    return 0 if ok else 1


def main() -> int:
    if len(sys.argv) >= 3 and sys.argv[1] == "--selftest":
        return selftest(sys.argv[2])
    if os.name == "nt":
        try:  # own taskbar icon instead of python's
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("FFXIVFriendListEnhanced")
        except Exception:
            pass
    app = QApplication(sys.argv)
    from PySide6.QtNetwork import QLocalServer, QLocalSocket

    # Only one copy at a time (it may already be running in the tray).
    sock = QLocalSocket()
    sock.connectToServer(INSTANCE_KEY)
    if sock.waitForConnected(300):
        sock.write(b"show")
        sock.waitForBytesWritten(300)
        return 0
    QLocalServer.removeServer(INSTANCE_KEY)
    server = QLocalServer()
    server.listen(INSTANCE_KEY)
    app.setApplicationName("FFXIV Friend List Enhanced")
    app.setStyle("Fusion")
    app.setPalette(dark_palette())
    icon = QIcon(resource("assets/icon.png"))
    app.setWindowIcon(icon)

    from .ui.main_window import MainWindow

    db = Database()
    win = MainWindow(db, icon)
    app.setQuitOnLastWindowClosed(False)  # the tray keeps running; Quit is in the tray menu
    from PySide6.QtWidgets import QSystemTrayIcon

    if "--minimized" in sys.argv and QSystemTrayIcon.isSystemTrayAvailable():
        pass  # started with Windows: stay in the tray
    else:
        win.show()

    def other_instance():
        conn = server.nextPendingConnection()
        if conn is not None:
            conn.waitForReadyRead(200)
            win.bring_to_front()

    server.newConnection.connect(other_instance)
    code = app.exec()
    db.close()
    return code


if __name__ == "__main__":
    sys.exit(main())
