"""
spinner.py - 15 animated tool spinners for Cortex IDE.

All native Qt (QPainter + QTimer), no assets or dependencies. Use
spinner_for("read", size=16). Names map to classes, e.g. read -> ArcSpinner,
edit -> OrbitSpinner, grep -> BarsSpinner; anything unknown -> GridSpinner.
"""

import math
import random
import time
from PyQt6.QtCore import Qt, QTimer, QRectF, QPointF
from PyQt6.QtGui import QPainter, QPen, QColor, QPolygonF
from PyQt6.QtWidgets import QWidget

from src.ui.tokens import TOKENS as T


# Spinners take one colour per tool kind (dark-background palette), kept the
# QColor they were built with, so light theme left pale shapes and live
# switches kept old colours. Adapt at PAINT time: on light, deepen pale colours
# to 4.5:1; on dark, lift only colours under the 3:1 graphics minimum so the
# demo palette stays exactly as designed there.
_MIN_CONTRAST_LIGHT = 4.5
_MIN_CONTRAST_DARK = 3.0
_adapted: dict = {}


def _luminance(c: QColor) -> float:
    def ch(v: float) -> float:
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * ch(c.redF()) + 0.7152 * ch(c.greenF()) + 0.0722 * ch(c.blueF())


def _contrast(a: QColor, b: QColor) -> float:
    la, lb = _luminance(a), _luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def themed_color(color: QColor) -> QColor:
    """`color` adjusted to read on the current theme's background."""
    from src.ui.tokens import is_dark
    dark = is_dark()
    key = (color.rgb(), dark)
    hit = _adapted.get(key)
    if hit is not None:
        return hit
    bg = QColor(T['bg'])
    out = QColor(color)
    target = _MIN_CONTRAST_DARK if dark else _MIN_CONTRAST_LIGHT
    if _contrast(out, bg) < target:
        h, s, l, a = out.getHslF()
        h = max(h, 0.0)  # achromatic colours report -1
        step = 0.02 if dark else -0.02
        while 0.0 < l < 1.0 and _contrast(out, bg) < target:
            l = min(1.0, max(0.0, l + step))
            out = QColor.fromHslF(h, s, l, a)
    _adapted[key] = out
    return out


# Shared easing helpers
def _smoothstep(t: float) -> float:
    """Smooth cubic S-curve: 0→1."""
    t = max(0.0, min(1.0, t))
    return t * t * (3 - 2 * t)

def _sine_ease(t: float) -> float:
    """Sinusoidal ease-in-out."""
    return 0.5 - 0.5 * math.cos(math.pi * t)

def _triangle(t: float) -> float:
    """Triangle wave 0→1→0 over [0,1]."""
    return 1.0 - abs(2.0 * (t % 1.0) - 1.0)


# One clock for every spinner. A QTimer per spinner woke Python 60 times a
# second for each running tool row, also inside collapsed groups and off-screen.
class _AnimationClock:
    _INTERVAL = 16  # ~60 fps

    def __init__(self):
        self._subs: set = set()
        self._timer = None
        self._last = 0.0

    def _ensure_timer(self) -> QTimer:
        # Rebuilt if Qt deleted it with the application object.
        try:
            if self._timer is not None:
                self._timer.isActive()
                return self._timer
        except RuntimeError:
            pass  # silent-ok: the old timer died with its QApplication
        self._timer = QTimer()
        self._timer.setInterval(self._INTERVAL)
        self._timer.timeout.connect(self._tick)
        return self._timer

    def _stop_timer(self) -> None:
        try:
            if self._timer is not None:
                self._timer.stop()
        except RuntimeError:
            self._timer = None

    def add(self, widget) -> None:
        self._subs.add(widget)
        timer = self._ensure_timer()
        if not timer.isActive():
            self._last = time.monotonic()
            timer.start()

    def discard(self, widget) -> None:
        self._subs.discard(widget)
        if not self._subs:
            self._stop_timer()

    def _tick(self) -> None:
        now = time.monotonic()
        # Capped, so a stalled GUI thread does not make every spinner jump.
        dt = min(now - self._last, 0.1)
        self._last = now
        for w in list(self._subs):
            try:
                if not w._alive:
                    self._subs.discard(w)
                elif w.isVisible() and not w.visibleRegion().isEmpty():
                    w._advance(dt)
            except RuntimeError:
                self._subs.discard(w)  # silent-ok: the widget was deleted
        if not self._subs:
            self._stop_timer()


_CLOCK = _AnimationClock()


# Base class
class _BaseSpinner(QWidget):
    _INTERVAL = 16  # ~60 fps
    _alive = True   # guard flag: set False on destroyed to prevent use-after-free

    def __init__(self, size: int, color: str, parent=None):
        super().__init__(parent)
        self._size = size
        self._color = QColor(color)
        self._t = 0.0
        self._alive = True
        self._running = True
        self.setFixedSize(size, size)
        # Leave the clock before the C++ widget is freed, or a tick paints freed memory.
        self.destroyed.connect(self._on_destroyed, type=Qt.ConnectionType.DirectConnection)
        _CLOCK.add(self)

    def _on_destroyed(self):
        """Called by Qt when the C++ widget is being destroyed."""
        self._alive = False
        _CLOCK.discard(self)

    def set_color(self, c: str):
        if not self._alive:
            return
        self._color = QColor(c)
        self.update()

    def is_running(self) -> bool:
        return self._alive and self._running

    def stop(self):
        if not self._alive:
            return
        self._running = False
        _CLOCK.discard(self)
        try:
            self.update()
        except RuntimeError:
            pass  # silent-ok: the widget was deleted before the repaint

    def start(self):
        if not self._alive or self._running:
            return
        self._running = True
        _CLOCK.add(self)

    def _advance(self, dt: float):
        """One clock step; only called while the spinner is on screen."""
        self._t += dt
        self.update()

    def _c(self, alpha: float = 1.0) -> QColor:
        if not self._alive:
            return QColor(0, 0, 0, 0)
        try:
            from src.ui.tokens import is_dark
            c = QColor(themed_color(self._color))
            alpha = max(0.0, min(1.0, alpha))
            if not is_dark():
                # The fades were tuned on a dark page, where 12% of a bright
                # colour still glows. On paper the faint frames vanish, so
                # light mode keeps a floor under them.
                alpha = 0.3 + 0.7 * alpha
            c.setAlphaF(alpha)
            return c
        except RuntimeError:
            self._alive = False
            return QColor(0, 0, 0, 0)

    def _painter(self, e) -> QPainter:
        if not self._alive:
            return None
        try:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            return p
        except RuntimeError:
            self._alive = False
            return None

    def paintEvent(self, e):
        """Guard the base paintEvent, if QPainter fails, don't crash."""
        if not self._alive:
            return
        super().paintEvent(e)


# 1. ArcSpinner, read: sweeping arc with a fading tail
class ArcSpinner(_BaseSpinner):
    """
    A 270° arc that accelerates through its rotation with a
    ghost tail fading behind it. Much more dynamic than a plain arc.
    """
    def __init__(self, size=14, color="#58a6ff", parent=None):
        super().__init__(size, color, parent)

    def paintEvent(self, e):
        p = self._painter(e)
        if p is None:
            return
        s = self._size
        margin = s * 0.14
        rect = QRectF(margin, margin, s - 2 * margin, s - 2 * margin)

        # Angle oscillates with eased acceleration feel
        angle_deg = (self._t * 300) % 360

        # Ghost tail: 3 arcs with fading alpha behind the head
        for i, (span, alpha, width) in enumerate([
            (200, 0.10, 1.2),
            (120, 0.20, 1.5),
            (60,  0.40, 1.8),
        ]):
            pen = QPen(self._c(alpha), width)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            start = int((-angle_deg + 180) * 16)
            p.drawArc(rect, start, int(-span * 16))

        # Bright leading arc
        pen = QPen(self._c(0.95), 2.0)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        start = int((-angle_deg + 180) * 16)
        p.drawArc(rect, start, int(-30 * 16))
        p.end()


# 2. DotsSpinner, terminal/bash: 3 chasing dots with bounce
class DotsSpinner(_BaseSpinner):
    """
    3 dots orbit, each with a size pulse so the leading dot
    'eats' into the gap, energetic, terminal-feel.
    """
    def __init__(self, size=14, color="#f0883e", parent=None):
        super().__init__(size, color, parent)

    def paintEvent(self, e):
        p = self._painter(e)
        if p is None:
            return
        p.setPen(Qt.PenStyle.NoPen)
        cx = cy = self._size / 2
        r = self._size * 0.33
        base_dot = max(1.5, self._size * 0.11)
        cycle = (self._t * 1.4) % 1.0

        for i in range(3):
            offset = i / 3.0
            phase = (cycle - offset) % 1.0
            # Leading dot is biggest and brightest
            scale = 0.6 + 0.5 * _smoothstep(1.0 - phase)
            alpha = 0.35 + 0.65 * (1.0 - phase)
            angle = 2 * math.pi * (cycle - offset)
            x = cx + r * math.cos(angle)
            y = cy + r * math.sin(angle)
            dr = base_dot * scale
            p.setBrush(self._c(alpha))
            p.drawEllipse(QPointF(x, y), dr, dr)
        p.end()


# 3. PulseRing, web_search: concentric ripple rings
class PulseRing(_BaseSpinner):
    """
    Two concentric rings expanding outward and fading,
    staggered so there's always motion, like a sonar ping.
    """
    def __init__(self, size=14, color="#56d4dd", parent=None):
        super().__init__(size, color, parent)

    def paintEvent(self, e):
        p = self._painter(e)
        if p is None:
            return
        p.setBrush(Qt.BrushStyle.NoBrush)
        cx = cy = self._size / 2
        max_r = self._size * 0.44

        for offset in (0.0, 0.5):
            phase = ((self._t * 0.85) + offset) % 1.0
            r = max_r * _sine_ease(phase)
            alpha = 0.85 * (1.0 - phase)
            width = max(1.0, 2.5 * (1.0 - phase))
            pen = QPen(self._c(alpha), width)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.drawEllipse(QPointF(cx, cy), r, r)

        # Solid centre dot
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self._c(0.7))
        dot = self._size * 0.09
        p.drawEllipse(QPointF(cx, cy), dot, dot)
        p.end()


# 4. BarsSpinner, grep: equaliser bars with smooth sine
class BarsSpinner(_BaseSpinner):
    """
    5 bars (not 4) rising and falling with offset sine phases.
    Bars use smooth easing so motion looks musical, not robotic.
    """
    _PHASES = [0.0, 0.28, 0.56, 0.84, 1.12]

    def __init__(self, size=14, color="#bc8cff", parent=None):
        super().__init__(size, color, parent)

    def paintEvent(self, e):
        p = self._painter(e)
        if p is None:
            return
        p.setPen(Qt.PenStyle.NoPen)
        n = 5
        bw = self._size * 0.11
        gap = (self._size - n * bw) / (n + 1)
        max_h = self._size * 0.72
        min_h = self._size * 0.18

        for i, phase_offset in enumerate(self._PHASES):
            raw = 0.5 + 0.5 * math.sin(self._t * 5.5 + phase_offset * math.pi * 2)
            h = min_h + (max_h - min_h) * _smoothstep(raw)
            alpha = 0.45 + 0.55 * ((h - min_h) / (max_h - min_h))
            x = gap + i * (bw + gap)
            y = (self._size - h) / 2
            p.setBrush(self._c(alpha))
            p.drawRoundedRect(QRectF(x, y, bw, h), bw * 0.45, bw * 0.45)
        p.end()


# 5. OrbitSpinner, edit: two dots counter-orbiting
class OrbitSpinner(_BaseSpinner):
    """
    Two dots orbit in opposite directions on the same track,
    with a comet tail on each. More visual interest than one dot.
    """
    def __init__(self, size=14, color="#3fb950", parent=None):
        super().__init__(size, color, parent)

    def paintEvent(self, e):
        p = self._painter(e)
        if p is None:
            return
        cx = cy = self._size / 2
        r = self._size * 0.36
        dot_r = max(1.8, self._size * 0.12)
        spd = self._t * 2.2

        # Faint track ring
        pen = QPen(self._c(0.10), 1.0)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(cx, cy), r, r)
        p.setPen(Qt.PenStyle.NoPen)

        for direction in (1, -1):
            angle = spd * direction
            # Tail: 4 ghost dots fading behind
            for j in range(4, 0, -1):
                tail_angle = angle - direction * j * 0.22
                tx = cx + r * math.cos(tail_angle)
                ty = cy + r * math.sin(tail_angle)
                tail_alpha = 0.08 * (4 - j + 1)
                tail_r = dot_r * (0.5 + 0.12 * (4 - j))
                p.setBrush(self._c(tail_alpha))
                p.drawEllipse(QPointF(tx, ty), tail_r, tail_r)
            # Head dot
            x = cx + r * math.cos(angle)
            y = cy + r * math.sin(angle)
            p.setBrush(self._c(0.92))
            p.drawEllipse(QPointF(x, y), dot_r, dot_r)
        p.end()


# 6. GridSpinner, thinking/fallback: 4×4 breathing grid
class GridSpinner(_BaseSpinner):
    """
    4×4 grid of squares. Corner squares are hidden.
    Inner squares pulse brighter, outer squares pulse dimmer.
    Each cell has a unique random delay and duration for organic feel.
    """
    OUTER  = {1, 2, 4, 7, 8, 11, 13, 14}
    CORNER = {0, 3, 12, 15}

    def __init__(self, size=18, color="#7c6ce7", parent=None):
        super().__init__(size, color, parent)
        self._cells = []
        for i in range(16):
            self._cells.append({
                "col": i % 4,
                "row": i // 4,
                "delay":  random.uniform(0.0, 1.5),
                "dur":    random.uniform(0.9, 1.8),
                "outer":  i in self.OUTER,
                "corner": i in self.CORNER,
            })

    def _opacity(self, cell: dict) -> float:
        phase = ((self._t - cell["delay"]) / cell["dur"]) % 1.0
        eased = _smoothstep(_triangle(phase))
        lo, hi = (0.12, 0.45) if cell["outer"] else (0.28, 1.0)
        return lo + (hi - lo) * eased

    def paintEvent(self, e):
        p = self._painter(e)
        if p is None:
            return
        p.setPen(Qt.PenStyle.NoPen)
        unit = self._size / 4.0
        pad  = unit * 0.18
        sq   = unit - 2 * pad

        for cell in self._cells:
            if cell["corner"]:
                continue
            p.setBrush(self._c(self._opacity(cell)))
            x = cell["col"] * unit + pad
            y = cell["row"] * unit + pad
            p.drawRoundedRect(QRectF(x, y, sq, sq), 1.5, 1.5)
        p.end()


# 7. StackSpinner, list_dir: lines sweeping in from left
class StackSpinner(_BaseSpinner):
    """
    4 horizontal lines that appear sequentially from left to right
    and then reset. Feels like a directory listing loading in.
    """
    def __init__(self, size=14, color="#79c0ff", parent=None):
        super().__init__(size, color, parent)

    def paintEvent(self, e):
        p = self._painter(e)
        if p is None:
            return
        p.setPen(Qt.PenStyle.NoPen)
        n = 4
        rh = self._size * 0.13
        gap = (self._size * 0.82 - n * rh) / (n - 1)
        y0  = self._size * 0.09
        cycle_t = (self._t * 0.9) % 1.0
        max_w = self._size * 0.72

        for i in range(n):
            # Each row appears staggered; progress within its window
            row_start = i / (n + 1)
            row_end   = (i + 1.4) / (n + 1)
            local = (cycle_t - row_start) / (row_end - row_start)
            progress = _smoothstep(max(0.0, min(1.0, local)))

            # Width grows from 0 → max_w, then fades
            w = max_w * progress
            alpha = 0.3 + 0.65 * _smoothstep(progress)
            p.setBrush(self._c(alpha))
            y = y0 + i * (rh + gap)
            p.drawRoundedRect(
                QRectF(self._size * 0.14, y, w, rh),
                rh * 0.4, rh * 0.4
            )
        p.end()


# 8. PenSpinner, write: nib tip with an ink trail
class PenSpinner(_BaseSpinner):
    """
    A triangular pen nib sweeps left→right with a wavy ink trail
    that fades behind it. The nib pulses slightly at the extremes.
    """
    def __init__(self, size=14, color="#56d364", parent=None):
        super().__init__(size, color, parent)

    def paintEvent(self, e):
        p = self._painter(e)
        if p is None:
            return
        s = self._size
        # Pen position: smooth bounce left ↔ right
        raw = (self._t * 0.75) % 1.0
        ease = _sine_ease(raw)
        px = s * 0.15 + s * 0.70 * ease
        py = s * 0.72

        # Ink trail: dots from previous positions
        TRAIL = 10
        for j in range(TRAIL, 0, -1):
            tp = ((self._t * 0.75) - j * 0.03) % 1.0
            te = _sine_ease(tp)
            tx = s * 0.15 + s * 0.70 * te
            ty = s * 0.72 + s * 0.06 * math.sin(tp * math.pi * 3)
            a = 0.08 + 0.35 * (j / TRAIL)
            dr = max(0.7, s * 0.045 * (j / TRAIL))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(self._c(a))
            p.drawEllipse(QPointF(tx, ty), dr, dr)

        # Pen nib, triangle pointing down
        nib = s * 0.13
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self._c(0.92))
        tip = QPolygonF([
            QPointF(px,         py + nib * 0.7),
            QPointF(px - nib,   py - nib * 0.5),
            QPointF(px + nib,   py - nib * 0.5),
        ])
        p.drawPolygon(tip)

        # Ink dot at nib tip
        p.setBrush(self._c(1.0))
        p.drawEllipse(QPointF(px, py + nib * 0.7), s * 0.04, s * 0.04)
        p.end()


# 9. ScatterSpinner, glob: particles scatter then contract
class ScatterSpinner(_BaseSpinner):
    """
    6 particles fly outward from centre then snap back in.
    Pattern suggests globbing across a filesystem.
    """
    _ANGLES = [0, 60, 120, 180, 240, 300]

    def __init__(self, size=14, color="#d2a8ff", parent=None):
        super().__init__(size, color, parent)

    def paintEvent(self, e):
        p = self._painter(e)
        if p is None:
            return
        p.setPen(Qt.PenStyle.NoPen)
        cx = cy = self._size / 2
        max_r = self._size * 0.40
        dot_r = max(1.2, self._size * 0.09)
        cycle = (self._t * 0.9) % 1.0

        for deg in self._ANGLES:
            # Each particle uses a slightly offset phase for organic feel
            phase = (cycle + deg / 720.0) % 1.0
            # Scatter out then fade, then snap back
            if phase < 0.5:
                r = max_r * _smoothstep(phase * 2.0)
                alpha = 0.2 + 0.75 * _smoothstep(phase * 2.0)
            else:
                r = max_r * (1.0 - _smoothstep((phase - 0.5) * 2.0))
                alpha = 0.2 + 0.75 * (1.0 - _smoothstep((phase - 0.5) * 2.0))

            rad = math.radians(deg + self._t * 25)
            x = cx + r * math.cos(rad)
            y = cy + r * math.sin(rad)
            p.setBrush(self._c(alpha))
            p.drawEllipse(QPointF(x, y), dot_r, dot_r)
        p.end()


# 10. RadarSpinner, search: radar sweep with fading trail
class RadarSpinner(_BaseSpinner):
    """
    A sweep line rotates inside a dim ring, leaving a conical
    green-fade trail behind it, proper radar aesthetics.
    """
    def __init__(self, size=14, color="#bc8cff", parent=None):
        super().__init__(size, color, parent)

    def paintEvent(self, e):
        p = self._painter(e)
        if p is None:
            return
        cx = cy = self._size / 2
        R = self._size / 2 - 1.5

        # Dim outer ring
        ring_c = self._c(0.18)
        p.setPen(QPen(ring_c, 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(cx, cy), R, R)

        # Sweep angle
        angle = (self._t * 220) % 360

        # Fading trail: 8 ghost lines behind the sweep
        TRAIL = 8
        for j in range(TRAIL, 0, -1):
            trail_angle = math.radians(angle - j * 7.0)
            alpha = 0.05 + 0.35 * (1.0 - j / TRAIL)
            width = max(0.8, 1.5 * (1.0 - j / TRAIL))
            pen = QPen(self._c(alpha), width)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.drawLine(
                QPointF(cx, cy),
                QPointF(cx + R * math.cos(trail_angle),
                        cy + R * math.sin(trail_angle))
            )

        # Bright sweep line
        rad = math.radians(angle)
        pen = QPen(self._c(0.90), 1.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawLine(
            QPointF(cx, cy),
            QPointF(cx + R * math.cos(rad), cy + R * math.sin(rad))
        )

        # Centre dot
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self._c(0.8))
        p.drawEllipse(QPointF(cx, cy), self._size * 0.07, self._size * 0.07)
        p.end()


# 11. DownloadSpinner, web_fetch: arrow descending with pulse
class DownloadSpinner(_BaseSpinner):
    """
    A single chevron-arrow descends with a leading glow,
    and a horizontal baseline pulses when the arrow lands.
    """
    def __init__(self, size=14, color="#39c5cf", parent=None):
        super().__init__(size, color, parent)

    def paintEvent(self, e):
        p = self._painter(e)
        if p is None:
            return
        s = self._size
        cycle = (self._t * 0.85) % 1.0
        ease  = _sine_ease(cycle)

        # Arrow descends from top 20% to bottom 70%
        y = s * 0.18 + s * 0.52 * ease
        alpha = 0.3 + 0.65 * _smoothstep(1.0 - abs(ease - 0.5) * 2.0)

        # Chevron arrow: two lines meeting at a point
        hw = s * 0.22
        pen = QPen(self._c(alpha), max(1.2, s * 0.10))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.drawLine(QPointF(s * 0.5 - hw, y - s * 0.14),
                   QPointF(s * 0.5,       y + s * 0.0))
        p.drawLine(QPointF(s * 0.5 + hw, y - s * 0.14),
                   QPointF(s * 0.5,       y + s * 0.0))

        # Vertical stem above chevron
        pen2 = QPen(self._c(alpha * 0.8), max(1.2, s * 0.09))
        pen2.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen2)
        p.drawLine(QPointF(s * 0.5, s * 0.12),
                   QPointF(s * 0.5, y - s * 0.02))

        # Baseline pulse when arrow is near bottom
        land_alpha = max(0.0, (ease - 0.6) / 0.4) * 0.6
        if land_alpha > 0.01:
            pen3 = QPen(self._c(land_alpha), max(1.0, s * 0.07))
            pen3.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen3)
            expand = s * 0.25 * _smoothstep((ease - 0.6) / 0.4)
            p.drawLine(QPointF(s * 0.5 - expand, s * 0.82),
                       QPointF(s * 0.5 + expand, s * 0.82))
        p.end()


# 12. CheckSpinner, task: rows filling left to right
class CheckSpinner(_BaseSpinner):
    """
    3 rows sequentially fill from left to right, one at a time,
    cycling continuously. Feels like a checklist being completed.
    """
    def __init__(self, size=14, color="#e3b341", parent=None):
        super().__init__(size, color, parent)

    def paintEvent(self, e):
        p = self._painter(e)
        if p is None:
            return
        p.setPen(Qt.PenStyle.NoPen)
        s = self._size
        n = 3
        rh  = s * 0.12
        gap = (s * 0.78 - n * rh) / (n - 1)
        x0  = s * 0.11
        max_w = s * 0.78
        cycle = (self._t * 0.7) % 1.0

        # Which row is actively filling (0, 1, 2)
        active = int(cycle * n)
        row_phase = (cycle * n) % 1.0

        for i in range(n):
            y = s * 0.11 + i * (rh + gap)
            if i < active:
                # Completed rows, full width, dimmer
                p.setBrush(self._c(0.55))
                p.drawRoundedRect(QRectF(x0, y, max_w, rh), rh * 0.4, rh * 0.4)
            elif i == active:
                # Active row, growing
                w = max_w * _smoothstep(row_phase)
                p.setBrush(self._c(0.90))
                p.drawRoundedRect(QRectF(x0, y, w, rh), rh * 0.4, rh * 0.4)
                # Track (empty portion)
                p.setBrush(self._c(0.12))
                p.drawRoundedRect(QRectF(x0 + w, y, max_w - w, rh), rh * 0.4, rh * 0.4)
            else:
                # Pending rows, dim track
                p.setBrush(self._c(0.12))
                p.drawRoundedRect(QRectF(x0, y, max_w, rh), rh * 0.4, rh * 0.4)
        p.end()


# 13. NodesSpinner, team: triangle nodes with pulsing edges
class NodesSpinner(_BaseSpinner):
    """
    3 nodes in a triangle. Edges pulse sequentially (A→B→C→A)
    and each node brightens when its outgoing edge activates.
    Slow, calm rotation of the whole triangle.
    """
    def __init__(self, size=14, color="#ff7b72", parent=None):
        super().__init__(size, color, parent)

    def paintEvent(self, e):
        p = self._painter(e)
        if p is None:
            return
        s = self._size
        cx = cy = s / 2
        R = s * 0.30
        node_r = max(1.8, s * 0.12)

        # Slowly rotate the triangle
        base_angle = self._t * 0.4
        pts = [
            QPointF(cx + R * math.cos(base_angle + math.radians(a)),
                    cy + R * math.sin(base_angle + math.radians(a)))
            for a in (90, 210, 330)
        ]

        # Edge cycle: which edge is active
        edge_cycle = (self._t * 1.1) % 1.0
        edges = [(0, 1), (1, 2), (2, 0)]
        active_edge = int(edge_cycle * 3)
        edge_phase  = (edge_cycle * 3) % 1.0

        # Draw edges
        for ei, (a, b) in enumerate(edges):
            if ei == active_edge:
                alpha = 0.2 + 0.75 * _smoothstep(_triangle(edge_phase))
                width = 1.0 + 1.0 * _smoothstep(_triangle(edge_phase))
            else:
                alpha = 0.15
                width = 0.8
            pen = QPen(self._c(alpha), width)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.drawLine(pts[a], pts[b])

        # Draw nodes
        p.setPen(Qt.PenStyle.NoPen)
        for i, pt in enumerate(pts):
            is_source = (i == edges[active_edge][0])
            alpha = 0.9 if is_source else 0.35 + 0.2 * math.sin(self._t * 2 - i)
            p.setBrush(self._c(alpha))
            p.drawEllipse(pt, node_r, node_r)
        p.end()


# 14. TodoRingSpinner, todo/task: full 360° spinning ring with trail
class TodoRingSpinner(_BaseSpinner):
    """
    A full 360° spinning ring spinner for todo/task in_progress state.
    Draws a faint outer ring with a bright spinning arc that makes
    full rotations with a smooth trailing tail effect.
    """
    def __init__(self, size=16, color="#a89df0", parent=None):
        super().__init__(size, color, parent)

    def paintEvent(self, e):
        p = self._painter(e)
        if p is None:
            return
        s = self._size
        cx = s / 2
        cy = s / 2
        margin = s * 0.1
        radius = (s - 2 * margin) / 2

        # 1. Draw faint outer ring (background track)
        ring_width = max(1.5, s * 0.12)
        pen = QPen(self._c(0.12), ring_width)
        p.setPen(pen)
        rect = QRectF(margin, margin, s - 2 * margin, s - 2 * margin)
        p.drawEllipse(rect)

        # 2. Full 360° spinning arc with trailing tail
        # Rotation angle - smooth continuous rotation
        angle = (self._t * 320) % 360

        # Trailing tail segments (fainter, wider behind the head)
        tail_segments = [
            (280, 0.06, ring_width * 0.6),   # very faint long tail
            (200, 0.12, ring_width * 0.75),   # faint medium tail
            (130, 0.22, ring_width * 0.9),    # visible tail
            (70, 0.45, ring_width * 1.0),     # bright close tail
        ]
        for span, alpha, width in tail_segments:
            pen = QPen(self._c(alpha), width)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            start_angle = int((-angle + 90) * 16)
            p.drawArc(rect, start_angle, int(-span * 16))

        # 3. Bright leading arc
        arc_width = max(2.0, s * 0.16)
        pen = QPen(self._c(0.92), arc_width)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        start_angle = int((-angle + 90) * 16)
        p.drawArc(rect, start_angle, int(-45 * 16))

        # 4. Bright dot at the leading edge
        dot_r = max(1.2, s * 0.09)
        dot_angle = math.radians(-angle + 90)
        dot_x = cx + radius * math.cos(dot_angle)
        dot_y = cy + radius * math.sin(dot_angle)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self._c(1.0))
        p.drawEllipse(QPointF(dot_x, dot_y), dot_r, dot_r)

        # 5. Faint glow around leading dot
        glow_r = dot_r * 2.0
        glow_color = QColor(themed_color(self._color))
        glow_color.setAlphaF(0.15)
        p.setBrush(glow_color)
        p.drawEllipse(QPointF(dot_x, dot_y), glow_r, glow_r)

        p.end()


# 15. MemorySpinner, memory: chip blocks writing to disk
class MemorySpinner(_BaseSpinner):
    """
    Memory-save spinner: 3 horizontal bars (data blocks) that
    slide left-to-right in sequence, then flash bright as they
    'write' to disk. Like bytes streaming into a save file.
    """
    def __init__(self, size=16, color="#c9a0dc", parent=None):
        super().__init__(size, color, parent)

    def paintEvent(self, e):
        p = self._painter(e)
        if p is None:
            return
        s = self._size
        bar_w = s * 0.22
        bar_h = max(2.0, s * 0.14)
        gap = s * 0.06
        total_w = 3 * bar_w + 2 * gap
        start_x = (s - total_w) / 2
        cy = s / 2

        for i in range(3):
            # Each bar animates on its own phase
            phase = (self._t * 2.5 + i * 0.33) % 1.0

            # Slide: bars move right then snap back
            slide = math.sin(phase * math.pi) * (s * 0.18)
            x = start_x + i * (bar_w + gap) + slide

            # Brightness: flash at peak
            brightness = 0.3 + 0.7 * math.sin(phase * math.pi)

            # Draw bar with rounded ends
            pen = QPen(Qt.PenStyle.NoPen)
            p.setPen(pen)
            bar_color = self._c(brightness)
            p.setBrush(bar_color)
            rect = QRectF(x, cy - bar_h / 2, bar_w, bar_h)
            p.drawRoundedRect(rect, bar_h / 2, bar_h / 2)

            # Glow at peak
            if brightness > 0.8:
                glow_color = QColor(themed_color(self._color))
                glow_color.setAlphaF(0.15)
                p.setBrush(glow_color)
                p.drawEllipse(QPointF(x + bar_w / 2, cy), bar_h * 1.5, bar_h * 1.5)

        p.end()


# 16. CompactionSpinner, compact: context folding into summary
class CompactionSpinner(_BaseSpinner):
    """
    Compaction spinner: concentric rings that pulse inward
    (compress), then a bright flash at center when compressed.
    Like data folding into a compact summary.
    """
    def __init__(self, size=16, color="#79c0ff", parent=None):
        super().__init__(size, color, parent)

    def paintEvent(self, e):
        p = self._painter(e)
        if p is None:
            return
        s = self._size
        cx = s / 2
        cy = s / 2

        num_rings = 4
        for i in range(num_rings):
            # Each ring compresses inward at different phases
            phase = (self._t * 1.8 + i * 0.25) % 1.0

            # Radius: starts large, compresses to small, then resets
            max_r = (s / 2) * (0.9 - i * 0.12)
            min_r = max_r * 0.25
            if phase < 0.7:
                # Compressing
                t = phase / 0.7
                r = max_r - (max_r - min_r) * t
                alpha = 0.25 + 0.45 * t
            else:
                # Flash then expand
                t = (phase - 0.7) / 0.3
                r = min_r + (max_r - min_r) * t
                alpha = 0.7 - 0.45 * t

            # Draw ring
            ring_width = max(1.5, s * 0.1)
            pen = QPen(self._c(alpha), ring_width)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            rect = QRectF(cx - r, cy - r, 2 * r, 2 * r)
            p.drawEllipse(rect)

        # Center dot, bright flash at compression peak
        peak_phase = (self._t * 1.8) % 1.0
        flash = max(0, math.sin(peak_phase * math.pi * 2) ** 8)
        if flash > 0.1:
            dot_r = s * 0.06 + s * 0.04 * flash
            glow_color = QColor(themed_color(self._color))
            glow_color.setAlphaF(flash * 0.6)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(glow_color)
            p.drawEllipse(QPointF(cx, cy), dot_r, dot_r)

        p.end()


# 13. MermaidSpinner, mermaid / diagram rendering
class MermaidSpinner(QWidget):
    """
    Diamond pulsing spinner, echoes the Mermaid logo shape.

    Four interconnected diamond nodes breathe in sequence,
    with subtle connecting lines that glow during the pulse.
    Pairs well with the "◇ Mermaid" badge on diagram cards.
    """

    def __init__(self, size: int = 14, color: str = "#ff3670", parent=None):
        super().__init__(parent)
        self._base_color = QColor(color)
        self._size = size
        self._angle = 0.0
        self._alive = True  # guard flag: set False on destroyed to prevent use-after-free
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self.setFixedSize(size, size)
        # CRITICAL: Stop timer when widget is destroyed to prevent access violation.
        # Without this, QTimer fires one last time on freed C++ memory → segfault.
        self.destroyed.connect(self._on_destroyed, type=Qt.ConnectionType.DirectConnection)

    def _on_destroyed(self):
        """Called by Qt when the C++ widget is being destroyed."""
        self._alive = False

    # ── helpers ──
    def _c(self, alpha: float) -> QColor:
        if not self._alive:
            return QColor(0, 0, 0, 0)
        try:
            from src.ui.tokens import is_dark
            c = QColor(themed_color(self._base_color))
            alpha = max(0.0, min(1.0, alpha))
            if not is_dark():
                alpha = 0.3 + 0.7 * alpha    # same floor as _BaseSpinner._c
            c.setAlphaF(alpha)
            return c
        except RuntimeError:
            self._alive = False
            return QColor(0, 0, 0, 0)

    # ── public API ──
    def start(self):
        if not self._alive:
            return
        self._timer.start(50)
        # show() on a widget with no parent opens it as its own top-level
        # window: an 18px "ghost pill" with the app icon flashed on screen
        # while a mermaid diagram was generating. Without a parent yet, the
        # layout that adopts it shows it.
        if self.parent() is not None:
            self.show()

    def stop(self):
        if not self._alive:
            return
        self._timer.stop()
        try:
            self.hide()
        except RuntimeError:
            pass  # silent-ok: the widget was deleted before it could hide

    def is_running(self) -> bool:
        if not self._alive:
            return False
        return self._timer.isActive()

    def set_color(self, color: str):
        if not self._alive:
            return
        self._base_color = QColor(color)

    # ── animation ──
    def _tick(self):
        if not self._alive:
            self._timer.stop()
            return
        try:
            self._angle = (self._angle + 6.0) % 360.0
            self.update()
        except RuntimeError:
            self._alive = False
            self._timer.stop()

    def paintEvent(self, event):
        if not self._alive:
            return
        try:
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
        except RuntimeError:
            self._alive = False
            return

        s = self._size
        cx, cy = s / 2, s / 2
        r = s * 0.38  # diamond radius

        # Four diamond nodes at 0°, 90°, 180°, 270° each orbiting at distance r
        orbit_r = r * 0.65

        for i in range(4):
            base_angle = i * 90.0
            # Each node pulses out of phase
            phase = (self._angle + i * 90.0) % 360.0
            pulse = 0.4 + 0.6 * abs(math.sin(math.radians(phase)))
            alpha = 0.35 + 0.65 * pulse

            rad = math.radians(base_angle)
            nx = cx + orbit_r * math.cos(rad)
            ny = cy + orbit_r * math.sin(rad)

            # Draw a small diamond at each node
            node_r = s * 0.12 * (0.7 + 0.3 * pulse)
            diamond = QPolygonF([
                QPointF(nx, ny - node_r),
                QPointF(nx + node_r * 0.8, ny),
                QPointF(nx, ny + node_r),
                QPointF(nx - node_r * 0.8, ny),
            ])
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(self._c(alpha))
            p.drawPolygon(diamond)

        # Connecting lines between adjacent nodes
        p.setPen(QPen(self._c(0.12), 0.8))
        for i in range(4):
            a1 = math.radians(i * 90.0)
            a2 = math.radians((i + 1) * 90.0)
            x1 = cx + orbit_r * math.cos(a1)
            y1 = cy + orbit_r * math.sin(a1)
            x2 = cx + orbit_r * math.cos(a2)
            y2 = cy + orbit_r * math.sin(a2)
            p.drawLine(QPointF(x1, y1), QPointF(x2, y2))

        p.end()



# FACTORY
# 19. PlugSpinner, MCP tools: two ends meet, spark, and part
class PlugSpinner(_BaseSpinner):
    """Two dots close in, a link lights between them as they touch, then they part."""
    def __init__(self, size=14, color="#39c5cf", parent=None):
        super().__init__(size, color, parent)

    def paintEvent(self, e):
        p = self._painter(e)
        if p is None:
            return
        s = self._size
        cx = cy = s / 2
        gap = 0.5 + 0.5 * math.cos(2 * math.pi * ((self._t * 0.9) % 1.0))
        near = 1.0 - gap
        half = s * 0.06 + s * 0.22 * gap
        dot_r = max(1.6, s * 0.11)
        # The link brightens as the ends touch.
        pen = QPen(self._c(0.15 + 0.8 * near * near), 1.0 + 1.0 * near)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawLine(QPointF(cx - half, cy), QPointF(cx + half, cy))
        if near > 0.85:
            k = (near - 0.85) / 0.15
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(self._c(0.5 * (1.0 - k)), 1.0))
            ring = s * (0.12 + 0.22 * k)
            p.drawEllipse(QPointF(cx, cy), ring, ring)
        p.setPen(Qt.PenStyle.NoPen)
        for x in (cx - half, cx + half):
            p.setBrush(self._c(0.6 + 0.35 * near))
            p.drawEllipse(QPointF(x, cy), dot_r, dot_r)
        p.end()


# 20. BookSpinner, skills: an open book turning a page
class BookSpinner(_BaseSpinner):
    """Two pages from a spine; one page lifts and turns from right to left."""
    def __init__(self, size=14, color="#e3b341", parent=None):
        super().__init__(size, color, parent)

    def paintEvent(self, e):
        p = self._painter(e)
        if p is None:
            return
        s = self._size
        cx = s / 2
        base = s * 0.70
        w, drop = s * 0.36, s * 0.16
        spine = QPointF(cx, base)
        for i, a in enumerate((0.85, 0.35, 0.18)):
            pen = QPen(self._c(a), 1.6 if i == 0 else 1.0)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            lift = s * 0.07 * i
            p.drawLine(QPointF(cx, base - lift), QPointF(cx - w, base - drop - lift))
            p.drawLine(QPointF(cx, base - lift), QPointF(cx + w, base - drop - lift))
        # The turning page: right edge sweeps over the spine to the left.
        turn = _sine_ease((self._t * 0.8) % 1.0)
        ang = math.pi * turn
        tip = QPointF(cx + w * math.cos(ang), base - drop - s * 0.34 * math.sin(ang))
        pen = QPen(self._c(0.95), 1.8)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawLine(spine, tip)
        p.end()


# 21. QuestionSpinner, ask_user: a calm breathing "?" (waiting on you, not working)
class QuestionSpinner(_BaseSpinner):
    """A question mark that breathes slowly, with a faint ring easing outward."""
    def __init__(self, size=14, color="#ff7b72", parent=None):
        super().__init__(size, color, parent)

    def paintEvent(self, e):
        p = self._painter(e)
        if p is None:
            return
        s = self._size
        cx = s / 2
        breath = _sine_ease(_triangle(self._t * 0.5))
        ring = (self._t * 0.35) % 1.0
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(self._c(0.25 * (1.0 - ring)), 1.0))
        rr = s * (0.30 + 0.16 * ring)
        p.drawEllipse(QPointF(cx, s / 2), rr, rr)
        # Hook: from the left, over the top, to the lower right; then the stem.
        r = s * 0.15
        hc = QPointF(cx, s * 0.38)
        pen = QPen(self._c(0.45 + 0.5 * breath), max(1.4, s * 0.09))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawArc(QRectF(hc.x() - r, hc.y() - r, 2 * r, 2 * r), 180 * 16, -240 * 16)
        end = QPointF(hc.x() + r * math.cos(math.radians(60)), hc.y() + r * math.sin(math.radians(60)))
        p.drawLine(end, QPointF(cx, s * 0.62))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self._c(0.45 + 0.5 * breath))
        p.drawEllipse(QPointF(cx, s * 0.78), max(1.0, s * 0.06), max(1.0, s * 0.06))
        p.end()


class SettleMark(QWidget):
    """The finished tool's icon. Live finishes ease in (ok) or shake once (error);
    restored cards and instant finishes show it at once."""
    _DURATION = 0.18

    def __init__(self, size: int = 20, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._pm = None
        self._p = 1.0
        self._shake = False
        self._alive = True
        self.destroyed.connect(self._on_destroyed, type=Qt.ConnectionType.DirectConnection)

    def _on_destroyed(self):
        self._alive = False
        _CLOCK.discard(self)

    def set_pixmap(self, pm, animate: bool = False, shake: bool = False):
        self._pm = pm
        self._shake = shake
        self._p = 0.0 if animate else 1.0
        if animate:
            _CLOCK.add(self)
        self.update()

    def _advance(self, dt: float):
        self._p = min(1.0, self._p + dt / self._DURATION)
        if self._p >= 1.0:
            _CLOCK.discard(self)
        self.update()

    def paintEvent(self, e):
        if self._pm is None or not self._alive:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        k = self._p
        # Ease-out-back: a slight overshoot reads as "settled", not "swapped".
        c1 = 1.70158
        scale = 1 + (c1 + 1) * (k - 1) ** 3 + c1 * (k - 1) ** 2
        scale = 0.55 + 0.45 * scale
        dx = math.sin(k * 3 * math.pi) * 2.0 * (1.0 - k) if self._shake else 0.0
        p.setOpacity(min(1.0, 0.2 + k))
        w = self._pm.width() / max(1.0, self._pm.devicePixelRatio()) * scale
        h = self._pm.height() / max(1.0, self._pm.devicePixelRatio()) * scale
        p.drawPixmap(QRectF((self.width() - w) / 2 + dx, (self.height() - h) / 2, w, h),
                     self._pm, QRectF(self._pm.rect()))
        p.end()


_SPINNER_MAP = {
    "read":               (ArcSpinner,      "tool_read"),
    "list_dir":           (StackSpinner,    "tool_read"),
    "directory":          (StackSpinner,    "tool_read"),
    "edit":               (OrbitSpinner,    "tool_edit"),
    "edit_file":          (OrbitSpinner,    "tool_edit"),
    "write":              (PenSpinner,      "tool_write"),
    "create_file":        (PenSpinner,      "tool_write"),
    "edit_file_streaming":(PenSpinner,      "tool_write"),
    "write_file_streaming":(PenSpinner,     "tool_write"),
    "grep":               (BarsSpinner,     "tool_search"),
    "glob":               (ScatterSpinner,  "tool_search"),
    "search":             (RadarSpinner,    "tool_search"),
    "terminal":           (DotsSpinner,     "tool_terminal"),
    "bash":               (DotsSpinner,     "tool_terminal"),
    "command":            (DotsSpinner,     "tool_terminal"),
    "powershell":         (DotsSpinner,     "tool_terminal"),
    "web_search":         (PulseRing,       "tool_web"),
    "web_fetch":          (DownloadSpinner, "tool_web"),
    "thinking":           (GridSpinner,     "tool_thought"),
    "thought":            (GridSpinner,     "tool_thought"),
    "task":               (CheckSpinner,    "tool_task"),
    "todo":               (TodoRingSpinner, "tool_task"),
    "team":               (NodesSpinner,    "tool_team"),
    "mermaid":            (MermaidSpinner,  "tool_read"),
    "diagram":            (MermaidSpinner,  "tool_read"),
# memory & compaction
    "memory":             (MemorySpinner,   "tool_write"),
    "memory_write":       (MemorySpinner,   "tool_write"),
    "saving_memory":      (MemorySpinner,   "tool_write"),
    "saving_to_memory_md":(MemorySpinner,   "tool_write"),
    "compact":            (CompactionSpinner,"tool_read"),
    "compacting":         (CompactionSpinner,"tool_read"),
    "auto-continue":      (CompactionSpinner,"tool_read"),
# tools that used to borrow the Thinking spinner
    "mcp":                (PlugSpinner,     "tool_web"),
    "skill":              (BookSpinner,     "tool_task"),
    "ask_user":           (QuestionSpinner, "tool_team"),
    "recall":             (MemorySpinner,   "tool_write"),
    "security_scan":      (RadarSpinner,    "tool_search"),
    "loop":               (TodoRingSpinner, "tool_task"),
}


def spinner_for(tool_type: str, size: int = 14, color: str = None) -> QWidget:
    """Create the right spinner for a given tool type. Auto-picks style and color."""
    from src.ui.icons import resolve_tool_kind
    key = resolve_tool_kind(tool_type)
    cls, token = _SPINNER_MAP.get(key, (GridSpinner, "tool_generic"))
    c = color or T.get(token, T.get("tool_generic", "#8b949e"))
    return cls(size, c)
