"""Build the demo video from the frames captured during a real end-to-end run.

Input:  demo/video/frames/NNN.png + frames.json (written by demo/e2e_demo.py with E2E_FRAMES=1)
Output: demo/video/demo.mp4 (1920x1080, H.264)

Every frame is a real grab of the FreeCAD main window, taken right after the MCP tool call shown
in its caption. The captions are the user's request and the first line of the text the AI received.
Runs with FreeCAD's Python (for PySide6) and needs ffmpeg on PATH:
    .venv-fc\\Scripts\\python.exe demo\\make_video.py
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

FC_SITE = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "FreeCAD 1.1" / "bin" / "Lib" / "site-packages"
sys.path.append(str(FC_SITE))

from PySide6.QtCore import QRect, Qt  # noqa: E402
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FRAMES = ROOT / "demo" / "video" / "frames"
OUT = ROOT / "demo" / "video" / "demo.mp4"
W, H = 1920, 1080
TOP, BOTTOM = 110, 120
STATUS = {"ok": ("✓", QColor("#16a34a")), "error": ("✗", QColor("#dc2626")),
          "manual": ("✎", QColor("#2563eb"))}
SECONDS = {"title": 5.0, "ok": 3.2, "error": 5.0, "manual": 3.5, "end": 5.0}


def font(size: int, bold: bool = False) -> QFont:
    f = QFont("Segoe UI", size)
    f.setBold(bold)
    return f


def card(title: str, lines: list[str]) -> QImage:
    img = QImage(W, H, QImage.Format_RGB32)
    img.fill(QColor("#0f172a"))
    p = QPainter(img)
    p.setPen(QColor("white"))
    p.setFont(font(46, True))
    p.drawText(QRect(0, 300, W, 120), Qt.AlignCenter, title)
    p.setFont(font(24))
    p.setPen(QColor("#cbd5e1"))
    for i, line in enumerate(lines):
        p.drawText(QRect(0, 460 + i * 52, W, 50), Qt.AlignCenter, line)
    p.end()
    return img


def frame(meta: dict) -> QImage:
    shot = QImage(str(FRAMES / meta["file"]))
    img = QImage(W, H, QImage.Format_RGB32)
    img.fill(QColor("#0f172a"))
    p = QPainter(img)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    area = QRect(0, TOP, W, H - TOP - BOTTOM)
    scaled = shot.scaled(area.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
    p.drawImage(area.x() + (area.width() - scaled.width()) // 2, area.y() + (area.height() - scaled.height()) // 2, scaled)

    # top: what the user asked
    p.setPen(QColor("#94a3b8"))
    p.setFont(font(16, True))
    p.drawText(QRect(40, 12, W - 80, 30), Qt.AlignLeft | Qt.AlignVCenter,
               f"STEP {meta['step']}  ·  " + ("USER IN FREECAD" if meta["status"] == "manual" else "USER → CLAUDE"))
    p.setPen(QColor("white"))
    p.setFont(font(26, True))
    request = meta["request"].removeprefix("USER: ")
    p.drawText(QRect(40, 44, W - 80, 56), Qt.AlignLeft | Qt.AlignVCenter | Qt.TextSingleLine,
               p.fontMetrics().elidedText(f"“{request}”", Qt.ElideRight, W - 80))

    # bottom: what the AI did and what it was told
    symbol, colour = STATUS[meta["status"]]
    y = H - BOTTOM
    p.fillRect(QRect(0, y, 10, BOTTOM), colour)
    p.setPen(colour)
    p.setFont(font(22, True))
    action = "manual action" if meta["status"] == "manual" else f"MCP tool: {meta['action']}"
    p.drawText(QRect(40, y + 10, W - 80, 40), Qt.AlignLeft | Qt.AlignVCenter, f"{symbol}  {action}")
    p.setPen(QColor("#e2e8f0"))
    p.setFont(font(19))
    result = meta["result"] or "FreeCAD updated by hand; the AI will be told about it on its next call."
    p.drawText(QRect(40, y + 54, W - 80, 50), Qt.AlignLeft | Qt.AlignVCenter | Qt.TextSingleLine,
               p.fontMetrics().elidedText(result, Qt.ElideRight, W - 80))
    p.end()
    return img


def main() -> int:
    if not shutil.which("ffmpeg"):
        print("ffmpeg not found on PATH")
        return 1
    QGuiApplication(sys.argv[:1] + ["-platform", "offscreen"])
    # The offscreen platform has no system font database: load Segoe UI explicitly.
    from PySide6.QtGui import QFontDatabase
    for name in ("segoeui.ttf", "segoeuib.ttf", "seguisym.ttf"):
        QFontDatabase.addApplicationFont(str(Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / name))
    metas = json.loads((FRAMES / "frames.json").read_text(encoding="utf-8"))
    work = FRAMES.parent / "composed"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    playlist: list[tuple[Path, float]] = []

    def add(img: QImage, seconds: float) -> None:
        path = work / f"{len(playlist):03d}.png"
        img.save(str(path))
        playlist.append((path, seconds))

    add(card("FreeCAD × Claude via MCP — AI Bridge", [
        "Real run: FreeCAD 1.1.4 GUI  ·  freecad-ai-mcp server over stdio  ·  AI Activity panel on the right",
        "Each frame is FreeCAD's own window right after the tool call in the caption.",
        "Requests are the brief's examples; manual steps are edits a user makes in FreeCAD."]), SECONDS["title"])
    for meta in metas:
        add(frame(meta), SECONDS[meta["status"]])
    add(card("Result", ["2 designs (plate with holes, hollow cylinder) · modified · requirements enforced",
                        "manual edits noticed · invalid requests refused with rollback · undo · saved + STEP/STL export",
                        "Transcript: docs/e2e-transcript.md"]), SECONDS["end"])

    lst = work / "list.txt"
    lines = []
    for path, secs in playlist:
        lines += [f"file '{path.as_posix()}'", f"duration {secs}"]
    lines.append(f"file '{playlist[-1][0].as_posix()}'")  # concat demuxer needs the last file twice
    lst.write_text("\n".join(lines), encoding="utf-8")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
                    "-vf", "fps=25,format=yuv420p", "-c:v", "libx264", "-preset", "medium", "-crf", "23",
                    "-movflags", "+faststart", str(OUT)], check=True)
    total = sum(s for _, s in playlist)
    print(f"{OUT}  ({len(playlist)} frames, {total:.0f} s, {OUT.stat().st_size // 1024} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
