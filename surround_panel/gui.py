"""Surround Panel - Qt control panel."""
from __future__ import annotations

import math
import os
import subprocess
import sys
import traceback

from PyQt6.QtCore import QObject, QPointF, QProcess, QRectF, QRunnable, Qt, QThreadPool, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QBrush, QColor, QFont, QIcon, QPainter, QPainterPath, QPalette, QPen
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QComboBox, QDoubleSpinBox, QFrame,
    QGridLayout, QGroupBox, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMainWindow,
    QMessageBox, QPushButton, QRadioButton, QScrollArea, QSizePolicy, QSlider, QSpinBox,
    QStackedWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from . import __version__, core, detect, effects, flatpak, pw, settings as settings_mod, tones, upmix, wiring

APP_ID = "surround-panel"

# speaker placement on the room map: (angle in degrees, 0 = straight ahead; radius 0..1)
PLACE = {"front-left": (-30, .9), "front-right": (30, .9), "front-center": (0, .9),
         "lfe": (68, .95), "rear-left": (-140, .9), "rear-right": (140, .9),
         "side-left": (-95, .9), "side-right": (95, .9), "rear-center": (180, .9),
         "mono": (0, .9), "front-left-of-center": (-15, .9), "front-right-of-center": (15, .9)}


# ====================================================================== background work
class _Sig(QObject):
    done = pyqtSignal(object)
    failed = pyqtSignal(str)


class Job(QRunnable):
    def __init__(self, fn, *a):
        super().__init__()
        self.fn, self.a, self.sig = fn, a, _Sig()

    def run(self):
        try:
            self.sig.done.emit(self.fn(*self.a))
        except Exception:              # report to the UI instead of dying silently
            self.sig.failed.emit(traceback.format_exc(limit=3))


# ====================================================================== room map
class SpeakerMap(QWidget):
    clicked = pyqtSignal(int)

    def __init__(self):
        super().__init__()
        self.channels: list[str] = []
        self.levels: list[float] = []
        self.active = -1
        self.hover = -1
        self.setMinimumSize(420, 330)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._pulse = 0.0
        self._timer = QTimer(self, interval=40, timeout=self._tick)

    def set_channels(self, chans, levels):
        self.channels, self.levels = list(chans), list(levels)
        self.update()

    def set_active(self, idx):
        self.active = idx
        self._pulse = 0.0
        (self._timer.start() if idx >= 0 else self._timer.stop())
        self.update()

    def _tick(self):
        self._pulse = (self._pulse + .04) % 1.0
        self.update()

    def _geometry(self):
        r = QRectF(self.rect()).adjusted(14, 14, -14, -14)
        cx, cy = r.center().x(), r.center().y() + r.height() * .04
        rad = (min(r.width() * .36, r.height() * .95), r.height() * .38)   # (x, y) radii
        return r, cx, cy, rad

    def _pos(self, ch):
        _, cx, cy, rad = self._geometry()
        ang, k = PLACE.get(ch, (0, .9))
        a = math.radians(ang)
        return QPointF(cx + math.sin(a) * rad[0] * k, cy - math.cos(a) * rad[1] * k)

    def _hit(self, p):
        for i, ch in enumerate(self.channels):
            c = self._pos(ch)
            if abs(p.x() - c.x()) < 30 and abs(p.y() - c.y()) < 30:
                return i
        return -1

    def mouseMoveEvent(self, e):
        h = self._hit(e.position())
        if h != self.hover:
            self.hover = h
            self.setCursor(Qt.CursorShape.PointingHandCursor if h >= 0 else Qt.CursorShape.ArrowCursor)
            self.update()

    def leaveEvent(self, e):
        self.hover = -1
        self.update()

    def mousePressEvent(self, e):
        h = self._hit(e.position())
        if h >= 0:
            self.clicked.emit(h)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = self.palette()
        base, text = pal.color(QPalette.ColorRole.Base), pal.color(QPalette.ColorRole.Text)
        accent = pal.color(QPalette.ColorRole.Highlight)
        mid = QColor(text)
        mid.setAlphaF(.18)
        r, cx, cy, rad = self._geometry()

        p.setPen(QPen(mid, 1.2))
        p.setBrush(base)
        p.drawRoundedRect(r, 14, 14)
        # floor rings
        for k in (.33, .66, 1.0):
            p.drawEllipse(QPointF(cx, cy), rad[0] * k * .9, rad[1] * k * .9)
        # screen
        p.setPen(QPen(mid, 4, cap=Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(cx - rad[0] * .3, r.top() + 10), QPointF(cx + rad[0] * .3, r.top() + 10))
        # listener
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(mid)
        p.drawEllipse(QPointF(cx, cy), 16, 16)
        nose = QPainterPath()
        nose.moveTo(cx - 6, cy - 14)
        nose.lineTo(cx, cy - 24)
        nose.lineTo(cx + 6, cy - 14)
        p.drawPath(nose)

        f = QFont(self.font())
        f.setPointSizeF(f.pointSizeF() * .9)
        p.setFont(f)
        for i, ch in enumerate(self.channels):
            c = self._pos(ch)
            on = i == self.active
            if on:
                for k in range(3):
                    ph = (self._pulse + k / 3) % 1.0
                    col = QColor(accent)
                    col.setAlphaF(max(0.0, .55 * (1 - ph)))
                    p.setPen(QPen(col, 2))
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.drawEllipse(c, 20 + ph * 34, 20 + ph * 34)
            body = QRectF(c.x() - 17, c.y() - 21, 34, 42) if ch != "lfe" else QRectF(c.x() - 22, c.y() - 19, 44, 38)
            p.setPen(QPen(accent if on or i == self.hover else mid.darker(), 1.6))
            fill = QColor(accent) if on else QColor(text)
            fill.setAlphaF(.9 if on else (.16 if i == self.hover else .09))
            p.setBrush(fill)
            p.drawRoundedRect(body, 7, 7)
            p.setBrush(Qt.BrushStyle.NoBrush)
            cone = body.center()
            p.drawEllipse(cone, 9 if ch != "lfe" else 13, 9 if ch != "lfe" else 13)
            if ch != "lfe":
                p.drawEllipse(QPointF(cone.x(), body.top() + 7), 3, 3)
            # level arc
            lvl = self.levels[i] if i < len(self.levels) else 1.0
            p.setPen(QPen(accent, 3, cap=Qt.PenCapStyle.RoundCap))
            p.drawArc(QRectF(c.x() - 26, c.y() - 26, 52, 52), 225 * 16, int(-270 * 16 * max(0, min(1, lvl))))
            p.setPen(text)
            label = pw.PRETTY.get(ch, ch)
            p.drawText(QRectF(c.x() - 60, c.y() + 26, 120, 18), Qt.AlignmentFlag.AlignCenter, label)
        p.end()


# ====================================================================== small widgets
def h1(text):
    l = QLabel(text)
    f = l.font()
    f.setPointSizeF(f.pointSizeF() * 1.35)
    f.setWeight(QFont.Weight.DemiBold)
    l.setFont(f)
    return l


def hint(text):
    l = QLabel(text)
    l.setWordWrap(True)
    l.setForegroundRole(QPalette.ColorRole.PlaceholderText)
    return l


class ChannelStrip(QWidget):
    changed = pyqtSignal(int, int)      # index, raw volume
    test = pyqtSignal(int)

    def __init__(self, idx, channel):
        super().__init__()
        self.idx = idx
        v = QVBoxLayout(self)
        v.setContentsMargins(4, 0, 4, 0)
        v.setSpacing(4)
        self.name = QLabel(pw.PRETTY.get(channel, channel))
        self.name.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.slider = QSlider(Qt.Orientation.Vertical)
        self.slider.setRange(0, 150)
        self.slider.setMinimumHeight(150)
        self.slider.setTickPosition(QSlider.TickPosition.TicksBothSides)
        self.slider.setTickInterval(25)
        self.db = QLabel()
        self.db.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.db.setMinimumWidth(64)
        b = QPushButton("Test")
        b.setToolTip("Play a test sound on this speaker")
        b.clicked.connect(lambda: self.test.emit(self.idx))
        for w in (self.name, self.slider, self.db, b):
            v.addWidget(w, 0, Qt.AlignmentFlag.AlignHCenter)
        self.slider.valueChanged.connect(self._moved)

    def _moved(self, pct):
        raw = int(pw.NORM * pct / 100)
        self.db.setText(self._fmt(raw))
        self.changed.emit(self.idx, raw)

    @staticmethod
    def _fmt(raw):
        d = pw.vol_to_db(raw)
        return "-inf dB" if d == float("-inf") else f"{d:+.1f} dB"

    def set_raw(self, raw):
        if self.slider.isSliderDown():
            return
        self.slider.blockSignals(True)
        self.slider.setValue(round(raw * 100 / pw.NORM))
        self.slider.blockSignals(False)
        self.db.setText(self._fmt(raw))


# ====================================================================== pages
class SpeakersPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.sink = None
        self.strips: list[ChannelStrip] = []
        self.player = None
        self.queue: list[int] = []
        self._pending = None
        self._push = QTimer(self, singleShot=True, interval=60, timeout=self._push_volumes)

        root = QVBoxLayout(self)
        root.addWidget(h1("Speakers"))
        row = QGridLayout()
        self.output = QComboBox()
        self.profile = QComboBox()
        self.wiring = QComboBox()
        for k, v in wiring.SWAPS.items():
            self.wiring.addItem(v, k)
        row.addWidget(QLabel("Output device"), 0, 0)
        row.addWidget(self.output, 0, 1)
        row.addWidget(QLabel("Speaker setup"), 1, 0)
        row.addWidget(self.profile, 1, 1)
        row.addWidget(QLabel("Wiring"), 2, 0)
        row.addWidget(self.wiring, 2, 1)
        row.setColumnStretch(1, 1)
        root.addLayout(row)

        self.map = SpeakerMap()
        self.map.clicked.connect(self.test_one)
        root.addWidget(self.map, 3)
        root.addWidget(hint("Click a speaker to hear it. If the sound comes from the wrong place, "
                            "check the cable colours on the Connectors page or use Wiring."))

        strips_box = QFrame()
        strips_box.setFrameShape(QFrame.Shape.StyledPanel)
        self.strip_row = QHBoxLayout(strips_box)
        root.addWidget(strips_box, 2)

        btns = QHBoxLayout()
        self.mute = QCheckBox("Mute")
        self.master = QSlider(Qt.Orientation.Horizontal)
        self.master.setRange(0, 150)
        self.master.setToolTip("Master: moves all speakers together, keeping their balance")
        self.master_lbl = QLabel()
        b_all = QPushButton("Test all speakers")
        b_eq = QPushButton("Even out levels")
        b_eq.setToolTip("Set every speaker to the master level")
        btns.addWidget(QLabel("Master"))
        btns.addWidget(self.master, 1)
        btns.addWidget(self.master_lbl)
        btns.addWidget(self.mute)
        btns.addWidget(b_eq)
        btns.addWidget(b_all)
        root.addLayout(btns)

        self.output.activated.connect(self._output_chosen)
        self.profile.activated.connect(self._profile_chosen)
        self.wiring.activated.connect(self._wiring_chosen)
        self.mute.toggled.connect(lambda m: self.sink and self.win.safe(pw.set_mute, self.sink["name"], m))
        self.master.valueChanged.connect(self._master_moved)
        b_all.clicked.connect(self.test_all)
        b_eq.clicked.connect(self._even)

    # ---- data
    def refresh(self, sinks=None, cards=None):
        sinks = sinks if sinks is not None else pw.sinks()
        outs = core.output_sinks(sinks)
        sel = core.resolve_output(self.win.s, sinks)
        self.output.blockSignals(True)
        self.output.clear()
        for o in outs:
            self.output.addItem(f"{o['description']}  ({len(o['channels'])} ch)", o["name"])
        if sel:
            self.output.setCurrentIndex(max(0, self.output.findData(sel["name"])))
        self.output.blockSignals(False)
        self.sink = sel
        self._fill_profiles(cards)
        self.wiring.setEnabled(bool(sel and sel.get("alsa_card") is not None and len(sel["channels"]) > 2))
        if sel:
            self.wiring.setCurrentIndex(max(0, self.wiring.findData(self.win.s["wiring"].get(sel["name"], "none"))))
        self._rebuild_strips()

    def _fill_profiles(self, cards):
        self.profile.blockSignals(True)
        self.profile.clear()
        card = None
        if self.sink and self.sink.get("device_name"):
            card = next((c for c in (cards or pw.cards()) if c["name"] == self.sink["device_name"]), None)
        if card:
            for name, p in card["profiles"].items():
                if p.get("sinks") and p.get("available", True):
                    self.profile.addItem(p.get("description", name), f"{card['name']}|{name}")
            i = self.profile.findData(f"{card['name']}|{card['active_profile']}")
            if i >= 0:
                self.profile.setCurrentIndex(i)
        self.profile.setEnabled(card is not None)
        self.profile.blockSignals(False)

    def _rebuild_strips(self):
        chans = self.sink["channels"] if self.sink else []
        if [s.name.text() for s in self.strips] != [pw.PRETTY.get(c, c) for c in chans]:
            while self.strip_row.count():
                w = self.strip_row.takeAt(0).widget()
                if w:
                    w.deleteLater()
            self.strips = []
            self.strip_row.addStretch(1)
            for i, c in enumerate(chans):
                st = ChannelStrip(i, c)
                st.changed.connect(self._strip_moved)
                st.test.connect(self.test_one)
                self.strips.append(st)
                self.strip_row.addWidget(st)
            self.strip_row.addStretch(1)
        self.update_levels()

    def update_levels(self):
        if not self.sink:
            self.map.set_channels([], [])
            return
        vols = self.sink["volumes"]
        for st, v in zip(self.strips, vols):
            st.set_raw(v)
        self.map.set_channels(self.sink["channels"], [v / pw.NORM for v in vols])
        m = max(vols) if vols else 0
        if not self.master.isSliderDown():
            self.master.blockSignals(True)
            self.master.setValue(round(m * 100 / pw.NORM))
            self.master.blockSignals(False)
        self.master_lbl.setText(f"{round(m * 100 / pw.NORM)}%")
        self.mute.blockSignals(True)
        self.mute.setChecked(self.sink["mute"])
        self.mute.blockSignals(False)

    # ---- volume
    def _strip_moved(self, idx, raw):
        if not self.sink:
            return
        self.sink["volumes"][idx] = raw
        self.map.set_channels(self.sink["channels"], [v / pw.NORM for v in self.sink["volumes"]])
        self._push.start()

    def _master_moved(self, pct):
        if not self.sink:
            return
        vols = self.sink["volumes"]
        cur = max(vols) or 1
        target = pw.NORM * pct / 100
        self.sink["volumes"] = [int(v * target / cur) if cur > 1 else int(target) for v in vols]
        self.master_lbl.setText(f"{pct}%")
        self.update_levels()
        self._push.start()

    def _even(self):
        if self.sink:
            m = max(self.sink["volumes"])
            self.sink["volumes"] = [m] * len(self.sink["volumes"])
            self.update_levels()
            self._push.start()

    def _push_volumes(self):
        if self.sink:
            self.win.safe(pw.set_channel_volumes, self.sink["name"], self.sink["volumes"])

    # ---- tests
    def test_one(self, idx):
        self.queue = []
        self._play(idx)

    def test_all(self):
        if self.sink:
            self.queue = list(range(1, len(self.sink["channels"])))
            self._play(0)

    def _play(self, idx):
        if not self.sink:
            return
        if self.player and self.player.poll() is None:
            self.player.terminate()
        self.map.set_active(idx)
        self.player = tones.play(self.sink["name"], self.sink["channels"], idx)
        QTimer.singleShot(150, self._poll_player)

    def _poll_player(self):
        if self.player and self.player.poll() is None:
            QTimer.singleShot(150, self._poll_player)
            return
        if self.queue:
            nxt = self.queue.pop(0)
            QTimer.singleShot(250, lambda: self._play(nxt))
        else:
            self.map.set_active(-1)

    # ---- device changes
    def _output_chosen(self, i):
        self.win.s["output_sink"] = self.output.itemData(i)
        self.win.save_and_apply("Switching output...")

    def _profile_chosen(self, i):
        card, prof = self.profile.itemData(i).split("|", 1)
        self.win.run(lambda: pw.set_card_profile(card, prof), "Changing speaker setup...",
                     then=lambda _: QTimer.singleShot(600, self.win.refresh_all))

    def _wiring_chosen(self, i):
        if self.sink:
            self.win.s["wiring"][self.sink["name"]] = self.wiring.itemData(i)
            self.win.save_and_apply("Updating speaker wiring...")


class UpmixPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        root = QVBoxLayout(self)
        root.addWidget(h1("Upmix"))
        root.addWidget(hint("Spread stereo music, video and voice across all your speakers."))

        self.group = QButtonGroup(self)
        modes = [("off", "Off", "Stereo plays from the front speakers only."),
                 ("stereo", "Stereo apps  (recommended)",
                  "Upmixes stereo; games and movies with real 5.1/7.1 keep their own channels."),
                 ("all", "Everything",
                  "All audio goes through the Surround Panel device and is upmixed - also apps that "
                  "ignore the setting above. Multichannel audio is folded to stereo first.")]
        box = QGroupBox("Mode")
        bl = QVBoxLayout(box)
        for key, title, desc in modes:
            rb = QRadioButton(title)
            rb.setProperty("mode", key)
            self.group.addButton(rb)
            bl.addWidget(rb)
            bl.addWidget(hint("      " + desc))
        root.addWidget(box)

        tune = QGroupBox("Tuning")
        g = QGridLayout(tune)
        self.method = QComboBox()
        self.method.addItem("Smart (separates ambience)", "psd")
        self.method.addItem("Simple (copy to rear)", "simple")
        self.lfe = QSpinBox(suffix=" Hz", minimum=0, maximum=300, singleStep=10)
        self.lfe.setSpecialValueText("off")
        self.fc = QSpinBox(suffix=" Hz", minimum=1000, maximum=20000, singleStep=500)
        self.delay = QDoubleSpinBox(suffix=" ms", minimum=0, maximum=40, singleStep=1, decimals=1)
        self.widen = QSlider(Qt.Orientation.Horizontal)
        self.widen.setRange(0, 100)
        self.norm = QCheckBox("Prevent clipping (slightly quieter)")
        rows = [("Method", self.method), ("Subwoofer crossover", self.lfe), ("Center high-cut", self.fc),
                ("Rear delay", self.delay), ("Stereo widening", self.widen), ("", self.norm)]
        for r, (lbl, w) in enumerate(rows):
            g.addWidget(QLabel(lbl), r, 0)
            g.addWidget(w, r, 1)
        g.setColumnStretch(1, 1)
        root.addWidget(tune)

        self.foreign = QLabel()
        self.foreign.setWordWrap(True)
        self.take = QPushButton("Let Surround Panel manage it")
        self.take.clicked.connect(self._take_over)
        fl = QHBoxLayout()
        fl.addWidget(self.foreign, 1)
        fl.addWidget(self.take)
        root.addLayout(fl)

        self.fp_box = QGroupBox("Flatpak apps that ignore upmix")
        fv = QVBoxLayout(self.fp_box)
        fv.addWidget(hint("Tick an app to make it use the PulseAudio route, where upmix applies "
                          "(e.g. Spotify). Restart the app afterwards."))
        self.fp_list = QListWidget()
        self.fp_list.setMaximumHeight(150)
        fv.addWidget(self.fp_list)
        root.addWidget(self.fp_box)

        apply = QPushButton("Apply")
        apply.setDefault(True)
        apply.clicked.connect(self._apply)
        ar = QHBoxLayout()
        ar.addWidget(hint("Applying restarts the PulseAudio layer: sound pauses for a second."), 1)
        ar.addWidget(apply)
        root.addLayout(ar)
        root.addStretch(1)

    def refresh(self):
        s = self.win.s
        for b in self.group.buttons():
            b.setChecked(b.property("mode") == s["upmix"])
        u = s["upmix_params"]
        self.method.setCurrentIndex(max(0, self.method.findData(u["method"])))
        self.lfe.setValue(int(u["lfe_cutoff"]))
        self.fc.setValue(int(u["fc_cutoff"]))
        self.delay.setValue(float(u["rear_delay"]))
        self.widen.setValue(int(float(u.get("stereo_widen", 0)) * 100))
        self.norm.setChecked(bool(u["normalize"]))
        found = upmix.foreign_configs()
        self._foreign = found
        self.foreign.setVisible(bool(found))
        self.take.setVisible(any(f.startswith(os.path.expanduser("~")) for f in found))
        if found:
            self.foreign.setText("Another config also turns upmix on, so 'Off' won't fully work:\n  "
                                 + "\n  ".join(found))
        self.fp_box.setVisible(flatpak.available())
        self.fp_list.clear()
        for app in flatpak.apps():
            it = QListWidgetItem(app)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if flatpak.is_routed(app) else Qt.CheckState.Unchecked)
            self.fp_list.addItem(it)

    def _collect(self):
        s = self.win.s
        b = self.group.checkedButton()
        s["upmix"] = b.property("mode") if b else "off"
        s["upmix_params"].update(method=self.method.currentData(), lfe_cutoff=self.lfe.value(),
                                 fc_cutoff=self.fc.value(), rear_delay=self.delay.value(),
                                 stereo_widen=self.widen.value() / 100, normalize=self.norm.isChecked())
        s["flatpak_pulse"] = [self.fp_list.item(i).text() for i in range(self.fp_list.count())
                              if self.fp_list.item(i).checkState() == Qt.CheckState.Checked]

    def _apply(self):
        self._collect()
        self.win.save_and_apply("Applying upmix...")

    def _take_over(self):
        mine = [f for f in self._foreign if f.startswith(os.path.expanduser("~"))]
        if not mine:
            return
        # adopt its tuning so nothing changes audibly
        self.win.s["upmix_params"].update(upmix.parse_params(mine[0]))
        if self.win.s["upmix"] == "off":
            self.win.s["upmix"] = "stereo"
        moved = [upmix.take_over(f) for f in mine]
        self.win.toast("Moved to backup: " + ", ".join(moved))
        self.refresh()
        self._apply()


class EffectsPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self._live = QTimer(self, singleShot=True, interval=80, timeout=self._push_live)
        root = QVBoxLayout(self)
        root.addWidget(h1("Sound Effects"))
        root.addWidget(hint("Effects run on the Surround Panel device: every app's stereo sound is "
                            "processed, then upmixed to your speakers when upmix is on."))

        env = QGroupBox("Environment")
        ev = QVBoxLayout(env)
        grid = QGridLayout()
        self.env_group = QButtonGroup(self)
        self.env_group.setExclusive(True)
        for i, name in enumerate(effects.ENVIRONMENTS):
            b = QPushButton(name)
            b.setCheckable(True)
            b.setMinimumHeight(34)
            self.env_group.addButton(b)
            grid.addWidget(b, i // 5, i % 5)
        ev.addLayout(grid)
        ar = QHBoxLayout()
        ar.addWidget(QLabel("Effect amount"))
        self.amount = QSlider(Qt.Orientation.Horizontal)
        self.amount.setRange(0, 200)
        self.amount_lbl = QLabel()
        ar.addWidget(self.amount, 1)
        ar.addWidget(self.amount_lbl)
        ev.addLayout(ar)
        root.addWidget(env)

        eq = QGroupBox("Equalizer")
        eqv = QVBoxLayout(eq)
        top = QHBoxLayout()
        self.eq_on = QCheckBox("Enabled")
        self.preset = QComboBox()
        self.preset.addItems(list(effects.EQ_PRESETS) + ["Custom"])
        reset = QPushButton("Reset")
        top.addWidget(self.eq_on)
        top.addStretch(1)
        top.addWidget(QLabel("Preset"))
        top.addWidget(self.preset)
        top.addWidget(reset)
        eqv.addLayout(top)
        bands = QHBoxLayout()
        self.bands: list[QSlider] = []
        self.band_lbls: list[QLabel] = []
        for f in effects.EQ_FREQS:
            col = QVBoxLayout()
            val = QLabel("0")
            val.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            sl = QSlider(Qt.Orientation.Vertical)
            sl.setRange(-120, 120)
            sl.setMinimumHeight(140)
            sl.setTickPosition(QSlider.TickPosition.TicksBothSides)
            sl.setTickInterval(60)
            lab = QLabel(f"{f // 1000}k" if f >= 1000 else str(f))
            lab.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            col.addWidget(val)
            col.addWidget(sl, 1, Qt.AlignmentFlag.AlignHCenter)
            col.addWidget(lab)
            bands.addLayout(col)
            sl.valueChanged.connect(self._band_moved)
            self.bands.append(sl)
            self.band_lbls.append(val)
        eqv.addLayout(bands)
        root.addWidget(eq, 1)

        self.path = hint("")
        root.addWidget(self.path)

        self.env_group.buttonClicked.connect(self._env_chosen)
        self.amount.valueChanged.connect(self._amount_moved)
        self.eq_on.toggled.connect(self._eq_toggled)
        self.preset.activated.connect(self._preset_chosen)
        reset.clicked.connect(lambda: self._set_preset("Flat"))

    def refresh(self):
        s = self.win.s
        for b in self.env_group.buttons():
            b.setChecked(b.text() == s["environment"])
        self.amount.blockSignals(True)
        self.amount.setValue(int(s["env_amount"] * 100))
        self.amount.blockSignals(False)
        self.amount_lbl.setText(f"{int(s['env_amount'] * 100)}%")
        self.eq_on.blockSignals(True)
        self.eq_on.setChecked(s["eq_on"])
        self.eq_on.blockSignals(False)
        self.preset.setCurrentText(s["eq_preset"])
        self._show_gains(s["eq"])
        self._path_text()

    def _path_text(self):
        on = core.effects_active(self.win.s)
        self.path.setText("Audio path: apps -> Surround Panel (EQ, environment"
                          + (", upmix" if self.win.s["upmix"] != "off" else "") + ") -> speakers"
                          if on else "Audio path: apps -> speakers directly (no effects active).")

    def _show_gains(self, gains):
        for sl, lbl, g in zip(self.bands, self.band_lbls, gains):
            sl.blockSignals(True)
            sl.setValue(int(round(g * 10)))
            sl.blockSignals(False)
            lbl.setText(f"{g:+.1f}" if g else "0")

    def _env_chosen(self, b):
        self.win.s["environment"] = b.text()
        self.win.save_and_apply(f"Loading {b.text()}...")

    def _amount_moved(self, v):
        self.win.s["env_amount"] = v / 100
        self.amount_lbl.setText(f"{v}%")
        self._live.start()

    def _band_moved(self, _):
        gains = [sl.value() / 10 for sl in self.bands]
        self.win.s["eq"] = gains
        self.win.s["eq_preset"] = "Custom"
        self.preset.setCurrentText("Custom")
        for lbl, g in zip(self.band_lbls, gains):
            lbl.setText(f"{g:+.1f}" if g else "0")
        if not self.win.s["eq_on"]:
            self.eq_on.setChecked(True)      # moving a band turns the EQ on
            return
        self._live.start()

    def _eq_toggled(self, on):
        self.win.s["eq_on"] = on
        self.win.save_and_apply("Starting equalizer..." if on else "Stopping equalizer...")

    def _preset_chosen(self, _):
        self._set_preset(self.preset.currentText())

    def _set_preset(self, name):
        if name not in effects.EQ_PRESETS:
            return
        self.win.s["eq"] = list(effects.EQ_PRESETS[name])
        self.win.s["eq_preset"] = name
        self._show_gains(self.win.s["eq"])
        self.preset.setCurrentText(name)
        if self.win.s["eq_on"]:
            self._live.start()
        else:
            self.eq_on.setChecked(True)

    def _push_live(self):
        settings_mod.save(self.win.s)
        if core.effects_active(self.win.s) and core.service_running():
            effects.set_live(effects.live_params(self.win.s))
            # keep the on-disk config in step for the next start
            self.win.run(lambda: core.apply_effects(self.win.s, core.resolve_output(self.win.s), []), None)
        else:
            self.win.save_and_apply("Starting effects...")


class ConnectorsPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        root = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(h1("Connectors"), 1)
        b_ref = QPushButton("Refresh")
        b_copy = QPushButton("Copy report")
        top.addWidget(b_ref)
        top.addWidget(b_copy)
        root.addLayout(top)
        root.addWidget(hint("Every sound card and jack this computer reports, what each jack is "
                            "used for and whether something is plugged in."))
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Jack / device", "Used as", "Plugged", "Notes"])
        self.tree.setRootIsDecorated(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        root.addWidget(self.tree, 1)
        self.advice = QVBoxLayout()
        root.addLayout(self.advice)
        b_ref.clicked.connect(self.refresh)
        b_copy.clicked.connect(self._copy)
        self._report = ""

    def refresh(self):
        self.win.run(lambda: detect.detect(), None, then=self._show)

    def _dot(self, color):
        from PyQt6.QtGui import QPixmap
        pm = QPixmap(14, 14)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(QColor(detect.COLOR_HEX.get(color, "#00000000")))
        p.setPen(QPen(QColor("#777"), 1))
        p.drawEllipse(1, 1, 12, 12)
        p.end()
        return QIcon(pm)

    def _show(self, cards):
        self._report = detect.report(cards)
        self.tree.clear()
        for c in cards:
            ch = f" - up to {c.max_playback_channels} channels" if c.max_playback_channels else ""
            top = QTreeWidgetItem([f"{c.name}{ch}", c.kind.replace("hda-analog", "analog (HD-Audio)"),
                                   "", c.active_profile or ""])
            f = top.font(0)
            f.setBold(True)
            top.setFont(0, f)
            self.tree.addTopLevelItem(top)
            for co in c.codecs:
                if c.kind == "hdmi":
                    continue
                for p in co.pins:
                    if not p.is_physical_jack:
                        continue
                    note = []
                    if p.overridden or (p.is_output_now and p.hw.device in ("Mic In", "Line In")):
                        note.append(f"retasked, normally {p.hw.device}")
                    it = QTreeWidgetItem([f"{p.hw.color} jack, {p.hw.location.replace('External ', '')}",
                                          p.role, {True: "yes", False: "no", None: "?"}[p.plugged],
                                          "; ".join(note)])
                    it.setIcon(0, self._dot(p.hw.color))
                    top.addChild(it)
            for m in c.hdmi_monitors:
                top.addChild(QTreeWidgetItem([m["monitor"], "HDMI / DisplayPort", "yes",
                                              f"{m['max_channels']} channels"]))
            top.setExpanded(True)
        for i in range(4):
            self.tree.resizeColumnToContents(i)
        while self.advice.count():
            w = self.advice.takeAt(0).widget()
            if w:
                w.deleteLater()
        for a in detect.advise(cards):
            self.advice.addWidget(self._advice_row(a))

    def _advice_row(self, a):
        box = QFrame()
        box.setFrameShape(QFrame.Shape.StyledPanel)
        h = QHBoxLayout(box)
        l = QLabel(a.text)
        l.setWordWrap(True)
        h.addWidget(l, 1)
        if a.action == "retask-51":
            b = QPushButton("Enable 5.1 on these jacks...")
            b.clicked.connect(lambda: self._retask("apply"))
            h.addWidget(b)
        elif a.action == "retask-revert":
            from . import retask
            if os.path.exists(retask.MODPROBE):
                b = QPushButton("Undo retasking...")
                b.clicked.connect(lambda: self._retask("revert"))
                h.addWidget(b)
        elif a.action and a.action.startswith("profile:"):
            b = QPushButton("Use it")
            card = next((c for c in detect.detect(include_jacks=False) if c.index == a.card), None)
            prof = a.action.split(":", 1)[1]
            if card and card.pa_card:
                b.clicked.connect(lambda: self.win.run(lambda: pw.set_card_profile(card.pa_card, prof),
                                                       "Switching profile...",
                                                       then=lambda _: self.win.refresh_all()))
                h.addWidget(b)
        return box

    def _retask(self, what):
        from . import retask
        if what == "apply":
            text = retask.plan_text()
            r = QMessageBox.question(self, "Enable 5.1 jack retasking",
                                     text + "\n\nThis needs your admin password and a reboot. Continue?")
            if r != QMessageBox.StandardButton.Yes:
                return
        helper = os.path.join(os.path.dirname(os.path.abspath(__file__)), "retask.py")
        proc = subprocess.run(["pkexec", sys.executable, "-I", helper, what], capture_output=True, text=True)
        msg = (proc.stdout + proc.stderr).strip() or ("Done." if proc.returncode == 0 else "Cancelled.")
        QMessageBox.information(self, "Jack retasking", msg)
        self.refresh()

    def _copy(self):
        QApplication.clipboard().setText(self._report)
        self.win.toast("Report copied to clipboard")


# ====================================================================== window
class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.s = settings_mod.load()
        self.pool = QThreadPool.globalInstance()
        self.setWindowTitle("Surround Panel")
        self.setWindowIcon(QIcon.fromTheme(APP_ID, QIcon.fromTheme("audio-speakers")))
        self.resize(1000, 760)

        central = QWidget()
        lay = QHBoxLayout(central)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.nav = QListWidget()
        self.nav.setFixedWidth(176)
        self.nav.setFrameShape(QFrame.Shape.NoFrame)
        self.nav.setIconSize(self.nav.iconSize() * 1.3)
        self.stack = QStackedWidget()
        self.speakers = SpeakersPage(self)
        self.upmix = UpmixPage(self)
        self.effects = EffectsPage(self)
        self.connectors = ConnectorsPage(self)
        for page, title, icon in ((self.speakers, "Speakers", "audio-speakers"),
                                  (self.upmix, "Upmix", "media-playlist-shuffle"),
                                  (self.effects, "Sound Effects", "view-media-equalizer"),
                                  (self.connectors, "Connectors", "audio-card")):
            it = QListWidgetItem(QIcon.fromTheme(icon), title)
            it.setSizeHint(it.sizeHint().expandedTo(it.sizeHint().__class__(0, 40)))
            self.nav.addItem(it)
            sc = QScrollArea()
            sc.setWidgetResizable(True)
            sc.setFrameShape(QFrame.Shape.NoFrame)
            page.layout().setContentsMargins(20, 16, 20, 16)
            sc.setWidget(page)
            self.stack.addWidget(sc)
        self.nav.currentRowChanged.connect(self.stack.setCurrentIndex)
        lay.addWidget(self.nav)
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.VLine)
        lay.addWidget(sep)
        lay.addWidget(self.stack, 1)
        self.setCentralWidget(central)
        self.nav.setCurrentRow(0)

        self.status = QLabel()
        self.statusBar().addWidget(self.status, 1)
        self.busy = QLabel()
        self.statusBar().addPermanentWidget(self.busy)
        v = pw.versions()
        self.statusBar().addPermanentWidget(QLabel(f"PipeWire {v['pipewire'] or '?'}  ·  v{__version__}"))

        q = QAction(self)
        q.setShortcut("Ctrl+Q")
        q.triggered.connect(self.close)
        self.addAction(q)

        # live updates from the sound server
        self._refresh_timer = QTimer(self, singleShot=True, interval=250, timeout=self.refresh_live)
        self.sub = QProcess(self)
        self.sub.readyReadStandardOutput.connect(self._on_event)
        self.sub.start("pactl", ["subscribe"])

        self.refresh_all()
        if not v["pipewire"] or not v["server"] or "PipeWire" not in (v["server"] or ""):
            QTimer.singleShot(300, lambda: QMessageBox.warning(
                self, "PipeWire not running",
                "Surround Panel needs PipeWire with pipewire-pulse. Current sound server: "
                f"{v['server'] or 'none'}"))

    # ---- helpers used by pages
    def run(self, fn, busy_text, then=None):
        job = Job(fn)
        if busy_text:
            self.busy.setText(busy_text)
            self.setCursor(Qt.CursorShape.BusyCursor)

        def done(res):
            self.busy.setText("")
            self.unsetCursor()
            if then:
                then(res)

        def failed(err):
            self.busy.setText("")
            self.unsetCursor()
            QMessageBox.warning(self, "Something went wrong", err)
        job.sig.done.connect(done)
        job.sig.failed.connect(failed)
        self.pool.start(job)

    def safe(self, fn, *a):
        try:
            fn(*a)
        except Exception as e:
            self.toast(str(e))

    def toast(self, text):
        self.statusBar().showMessage(text, 6000)

    def save_and_apply(self, busy_text):
        settings_mod.save(self.s)
        s = dict(self.s)

        def after(msgs):
            if msgs:
                self.toast("  ".join(msgs))
            self.refresh_all()
        self.run(lambda: core.apply(s), busy_text, then=after)

    def refresh_all(self):
        self.s = settings_mod.load()
        self.speakers.refresh()
        self.upmix.refresh()
        self.effects.refresh()
        self.connectors.refresh()
        self._status()

    def refresh_live(self):
        self.speakers.refresh()
        self._status()

    def _status(self):
        out = core.resolve_output(self.s)
        via = core.effects_active(self.s)
        self.status.setText(f"Output: {out['description'] if out else 'none'}   ·   "
                            f"{'through Surround Panel' if via else 'direct'}   ·   upmix: {self.s['upmix']}")

    def _on_event(self):
        data = bytes(self.sub.readAllStandardOutput()).decode(errors="replace")
        if any(k in data for k in ("on sink", "on card", "on server")):
            self._refresh_timer.start()

    def closeEvent(self, e):
        self.sub.kill()
        self.sub.waitForFinished(500)
        super().closeEvent(e)


def run():
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("Surround Panel")
    app.setDesktopFileName(APP_ID)
    w = Window()
    w.show()
    return app.exec()
