"""Render the motion prototypes at actual size: MP4 clips and frame strips.

Usage:
    QT_QPA_PLATFORM=offscreen uv run python -m experiments.art.motion.render_clips OUT \
        [--scale 1|2] [--only NAME ...] [--variants normal calm reduced] \
        [--no-clips] [--no-strips] [--no-compare]

``--scale 2`` sets QT_SCALE_FACTOR=2 before Qt starts (a Retina screen):
every pixel is the size it would be there. Each clip shows the same moment
on three synthetic desktops side by side: light (light bubble), dark (the
dark bubble, as in dark mode) and busy (light bubble). Moyena is drawn by
the production renderer at its real size (120 px window); the bubble's
layout, placement and cached artwork come from the production bubble.
Nothing is captured from any screen. Needs ffmpeg for the clips.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QPoint, QRect, QRectF
from PySide6.QtGui import QColor, QFont, QImage, QPainter
from PySide6.QtWidgets import QApplication
from scripts.render_bubble_previews import paint_background

from experiments.art.motion import timelines as tl
from experiments.art.motion.bubble import MotionSpeechBubble
from experiments.art.motion.paint import paint_bubble, paint_character
from experiments.art.motion.timing import CharacterFrame, Frame, Timeline, Variant
from moyena.appearance.expressions import Expression
from moyena.appearance.skins import skin_named
from moyena.character.movement import Rect
from moyena.dialogue.catalogue import REPLY_LABELS
from moyena.dialogue.feedback import Reply
from moyena.ui.renderer import CharacterRenderer
from moyena.ui.speech_bubble import BubbleTone, SpeechBubble

PANEL = (600, 230)
HEIGHT = 120
FPS = 60
STRIP_MS = 1000.0 / 30.0  # every ~33 ms
PRE_ROLL_MS = 250.0
HOLD_MS = 700.0
BACKGROUNDS = ("light desktop", "dark desktop", "busy desktop")


@dataclass(frozen=True)
class Case:
    text: str
    replies: tuple[str, ...]
    tone: str


CHECK_IN = Case(
    "Psst… 25 minutes already. Still at it?",
    ("STILL_WORKING", "JUST_BROWSING", "DONT_DISTURB"),
    "CHECK_IN",
)
BREAK = Case(
    "A little breather? It's been an hour.", ("TAKE_BREAK", "REMIND_LATER", "SKIP"), "BREAK"
)
ACK_WORK = Case("Okay! I'll keep you company.", (), "ACK")
ACK_BREAK = Case("Hehe, okay. Stretch a little!", (), "ACK")
CASES: dict[str, tuple[Case, Case]] = {"4b-take-a-break": (BREAK, ACK_BREAK)}


class Studio:
    """Moyena and its bubbles on a synthetic desktop, at real size."""

    def __init__(self, scale: float) -> None:
        self.scale = scale
        w, h = PANEL
        self.size = (w, h)
        self.area = Rect(0, 0, w, h)
        self.char_rect = QRectF(w - 175, h - HEIGHT - 16, round(HEIGHT * 0.85), HEIGHT)
        self.renderer = CharacterRenderer(skin_named("jelly_mochi"))
        body = self.renderer.body_rect(self.char_rect.width(), self.char_rect.height())
        self.anchor = Rect(
            round(self.char_rect.x() + body.x()),
            round(self.char_rect.y() + body.y()),
            round(body.width()),
            round(body.height()),
        )
        self._bubbles: dict[tuple[str, bool], MotionSpeechBubble] = {}

    def replies(self, case: Case) -> list[tuple[Reply, str]]:
        return [(Reply[r], REPLY_LABELS[Reply[r]]) for r in case.replies]

    def bubble(self, case: Case, dark: bool) -> MotionSpeechBubble:
        key = (case.text, dark)
        if key not in self._bubbles:
            b = MotionSpeechBubble()
            b.set_dark(dark)
            b.present(
                case.text,
                self.replies(case),
                anchor=self.anchor,
                areas=[self.area],
                tone=BubbleTone[case.tone],
            )
            b.finish_motion()
            self._bubbles[key] = b
        return self._bubbles[key]

    def blank(self) -> QImage:
        w, h = self.size
        img = QImage(
            round(w * self.scale), round(h * self.scale), QImage.Format.Format_ARGB32_Premultiplied
        )
        img.setDevicePixelRatio(self.scale)
        return img

    def scene(self, frame: Frame, bg: str, main: Case, ack: Case) -> QImage:
        dark = bg == "dark desktop"
        img = self.blank()
        p = QPainter(img)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            paint_background(p, bg, *self.size)
            paint_character(p, self.renderer, self.char_rect, frame.character)
            for case, f in ((main, frame.bubble), (ack, frame.ack)):
                if not f.visible:
                    continue
                b = self.bubble(case, dark)
                p.save()
                p.translate(b.x(), b.y())
                p.setClipRect(QRectF(0, 0, b.width(), b.height()))  # its window
                paint_bubble(p, b, f)
                p.restore()
        finally:
            p.end()
        return img

    def crop(self, main: Case, ack: Case) -> QRect:
        r = self.char_rect.toAlignedRect()
        for case in (main, ack):
            r = r.united(self.bubble(case, False).geometry())
        r = r.adjusted(-10, -10, 10, 10).intersected(QRect(0, 0, *self.size))
        r.setWidth(r.width() + r.width() % 2)  # even sizes for H.264
        r.setHeight(r.height() + r.height() % 2)
        return r

    def src(self, crop: QRect) -> QRect:
        s = self.scale
        return QRect(
            round(crop.x() * s),
            round(crop.y() * s),
            round(crop.width() * s),
            round(crop.height() * s),
        )

    def row(self, frame: Frame, crop: QRect, main: Case, ack: Case) -> QImage:
        gap = 6
        cw, ch = crop.width(), crop.height()
        n = len(BACKGROUNDS)
        out = QImage(
            round((cw * n + gap * (n - 1)) * self.scale),
            round(ch * self.scale),
            QImage.Format.Format_RGBA8888,
        )
        out.setDevicePixelRatio(self.scale)
        out.fill(QColor(250, 250, 250))
        p = QPainter(out)
        for i, bg in enumerate(BACKGROUNDS):
            image = self.scene(frame, bg, main, ack).copy(self.src(crop))
            p.drawImage(QPoint((cw + gap) * i, 0), image)
        p.end()
        return out

    def strip(  # noqa: PLR0917
        self,
        timeline: Timeline,
        crop: QRect,
        main: Case,
        ack: Case,
        bgs: Sequence[str],
        title: str,
    ) -> QImage:
        times: list[float] = []
        t = 0.0
        while t < timeline.duration_ms:
            times.append(t)
            t += STRIP_MS
        times.append(timeline.duration_ms)
        cols = 6 if timeline.duration_ms < 1500 else 10
        rows_per_bg = -(-len(times) // cols)
        label_h, gap, head = 14, 4, 24
        cw, ch = crop.width(), crop.height()
        total_w = cols * (cw + gap) + gap
        total_h = head + len(bgs) * rows_per_bg * (ch + label_h + gap) + gap
        out = QImage(
            round(total_w * self.scale), round(total_h * self.scale), QImage.Format.Format_ARGB32
        )
        out.setDevicePixelRatio(self.scale)
        out.fill(QColor(250, 250, 250))
        p = QPainter(out)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        font = QFont()
        font.setPixelSize(13)
        p.setFont(font)
        p.setPen(QColor(50, 56, 70))
        p.drawText(QRectF(gap, 4, total_w, 18), title)
        font.setPixelSize(10)
        p.setFont(font)
        y = head
        for bg in bgs:
            for i, t in enumerate(times):
                c, r = i % cols, i // cols
                x = gap + c * (cw + gap)
                yy = y + r * (ch + label_h + gap)
                p.drawText(QRectF(x, yy, cw, label_h), f"{bg.split()[0]}  {t:.0f} ms")
                img = self.scene(timeline.at(t), bg, main, ack)
                p.drawImage(QPoint(x, yy + label_h), img.copy(self.src(crop)))
            y += rows_per_bg * (ch + label_h + gap)
        p.end()
        return out


def encode(frames: Sequence[QImage], path: Path) -> None:
    """Raw RGBA frames through ffmpeg into an H.264 MP4 (60 fps)."""
    if not frames:
        return
    ww, hh = frames[0].width(), frames[0].height()
    ww -= ww % 2
    hh -= hh % 2
    cmd = [
        *("ffmpeg", "-loglevel", "error", "-y"),
        *("-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{ww}x{hh}", "-r", str(FPS), "-i", "-"),
        *("-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "14", "-preset", "medium"),
        *("-movflags", "+faststart", str(path)),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    assert proc.stdin is not None
    for f in frames:
        g = f.copy(0, 0, ww, hh).convertToFormat(QImage.Format.Format_RGBA8888)
        proc.stdin.write(bytes(g.constBits()))
    proc.stdin.close()
    if proc.wait() != 0:
        raise RuntimeError(f"ffmpeg failed for {path}")


def clip_frames(timeline: Timeline, render: Callable[[Frame], QImage]) -> list[QImage]:
    first = render(timeline.at(0.0))
    frames = [first] * round(PRE_ROLL_MS * FPS / 1000)
    n = int(timeline.duration_ms * FPS / 1000) + 1
    for i in range(n):
        frames.append(render(timeline.at(min(i * 1000.0 / FPS, timeline.duration_ms))))
    frames += [render(timeline.end())] * round(HOLD_MS * FPS / 1000)
    return frames


def compare(studio: Studio, out: Path, tag: str) -> None:
    """Side by side: the current v3 entrance (the production bubble driven by
    its own QVariantAnimation: 190 ms fade, scale 0.92 -> 1 from the tail)
    and the new entrance (wind-up, droplet, spring, word fade), twice, on
    the light and the dark desktop."""
    scale = studio.scale
    olds: dict[bool, SpeechBubble] = {}
    for dark in (False, True):
        b = SpeechBubble(animate=True)
        b.set_dark(dark)
        olds[dark] = b
    new = tl.build("5a-word-fade", Variant.NORMAL)
    crop = studio.crop(CHECK_IN, CHECK_IN)
    src = studio.src(crop)
    cw, ch = crop.width(), crop.height()
    label_h, gap = 18, 6
    cycle = PRE_ROLL_MS + max(new.duration_ms, 190.0) + HOLD_MS
    font = QFont()
    font.setPixelSize(12)
    frames: list[QImage] = []
    curious = CharacterFrame(expression=Expression.CURIOUS)
    for _ in range(2):
        for b in olds.values():
            b.hide()
            b.present(
                CHECK_IN.text,
                studio.replies(CHECK_IN),
                anchor=studio.anchor,
                areas=[studio.area],
                tone=BubbleTone.CHECK_IN,
            )
        for i in range(round(cycle * FPS / 1000)):
            t = i * 1000.0 / FPS - PRE_ROLL_MS
            img = QImage(
                round((2 * cw + gap) * scale),
                round(2 * (ch + label_h) * scale),
                QImage.Format.Format_RGBA8888,
            )
            img.setDevicePixelRatio(scale)
            img.fill(QColor(250, 250, 250))
            p = QPainter(img)
            p.setFont(font)
            p.setPen(QColor(50, 56, 70))
            p.drawText(QRectF(4, 2, cw, label_h - 2), "current v3: fade + scale 0.92 -> 1, 190 ms")
            p.drawText(
                QRectF(cw + gap + 4, 2, cw, label_h - 2), "new: wind-up, droplet, spring, word fade"
            )
            for r, (bg, dark) in enumerate((("light desktop", False), ("dark desktop", True))):
                y = r * (ch + label_h) + label_h
                old = olds[dark]
                old._anim.setCurrentTime(min(max(round(t), 0), old._anim.duration()))
                panel = studio.blank()
                q = QPainter(panel)
                q.setRenderHint(QPainter.RenderHint.Antialiasing)
                paint_background(q, bg, *studio.size)
                paint_character(q, studio.renderer, studio.char_rect, curious)
                if t >= 0:
                    q.drawPixmap(QPoint(old.x(), old.y()), old.grab())
                q.end()
                p.drawImage(QPoint(0, y), panel.copy(src))
                frame = new.at(min(max(t, 0.0), new.duration_ms))
                scene = studio.scene(frame, bg, CHECK_IN, CHECK_IN)
                p.drawImage(QPoint(cw + gap, y), scene.copy(src))
            p.end()
            frames.append(img)
    (out / "compare").mkdir(parents=True, exist_ok=True)
    encode(frames, out / "compare" / f"v3-fade-vs-new-emergence{tag}.mp4")
    for b in olds.values():
        b.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("--scale", type=int, default=1, choices=(1, 2))
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--variants", nargs="*", default=[v.value for v in Variant])
    ap.add_argument("--no-strips", action="store_true")
    ap.add_argument("--no-clips", action="store_true")
    ap.add_argument("--no-compare", action="store_true")
    args = ap.parse_args()
    if args.scale != 1 and "QT_SCALE_FACTOR" not in os.environ:
        os.environ["QT_SCALE_FACTOR"] = str(args.scale)
    if not args.no_clips and shutil.which("ffmpeg") is None:
        sys.exit("ffmpeg is needed for the clips (or pass --no-clips)")
    _app = QApplication.instance() or QApplication(sys.argv[:1])
    studio = Studio(float(args.scale))
    out: Path = args.out
    tag = f"@{args.scale}x"
    (out / "clips").mkdir(parents=True, exist_ok=True)
    (out / "strips").mkdir(parents=True, exist_ok=True)
    for name in args.only or tl.PROTOTYPES:
        main_case, ack = CASES.get(name, (CHECK_IN, ACK_WORK))
        crop = studio.crop(main_case, ack)
        for vname in args.variants:
            timeline = tl.build(name, Variant(vname))
            stem = f"{name}-{vname}"
            if not args.no_clips:

                def render(f: Frame, c: QRect = crop, m: Case = main_case, a: Case = ack) -> QImage:
                    return studio.row(f, c, m, a)

                encode(clip_frames(timeline, render), out / "clips" / f"{stem}{tag}.mp4")
            if not args.no_strips:
                bgs = BACKGROUNDS if name != "hero" else ("light desktop",)
                title = (
                    f"{name} / {vname}: {timeline.duration_ms:.0f} ms, "
                    f"a frame every 33 ms, actual size {tag}"
                )
                image = studio.strip(timeline, crop, main_case, ack, bgs, title)
                image.save(str(out / "strips" / f"{stem}{tag}.png"))
            print(f"{stem}{tag}: {timeline.duration_ms:.0f} ms", flush=True)
    if not args.no_compare:
        compare(studio, out, tag)
        print(f"compare{tag}: done", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
