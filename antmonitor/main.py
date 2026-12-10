#!/usr/bin/env python3
"""Refactored ANT+ Heart Rate Monitor with model/UI separation."""
import os
import sys
import json
import math
import time
import hashlib
import logging
import threading
import urllib.error
import urllib.request
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from PyQt6.QtWidgets import QApplication, QMainWindow, QLabel, QVBoxLayout, QWidget
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QObject, QPointF, QRectF, QTimer
from PyQt6.QtGui import (QFont, QKeySequence, QShortcut, QColor, QPainter, QPen,
                         QPainterPath, QLinearGradient, QBrush, QIcon)

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)
# openant logs a USB read-timeout warning every second while no ANT+ device is in range
logging.getLogger("openant.base.ant").setLevel(logging.ERROR)

try:
    from openant.easy.node import Node
    from openant.devices.heart_rate import HeartRate
except ImportError:
    print("Error: openant not installed. Run: pip install openant")
    sys.exit(1)


class SafeHeartRate(HeartRate):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self._attached = getattr(self, '_attached', False)

    def _on_data(self, data):
        try:
            super()._on_data(data)
        except Exception as e:
            if "CHANNEL_IN_WRONG_STATE" in str(e) or "error 21" in str(e):
                if len(data) > 8 and not self._attached:
                    self.device_id = data[9] + (data[10] << 8)
                    self.trans_type = data[12]
                    self._attached = True
                try:
                    self.on_data(data)
                    if hasattr(self, 'on_device_data') and self.on_device_data and len(data) >= 8:
                        from openant.devices.heart_rate import HeartRateData
                        hr_data = HeartRateData()
                        hr_data.heart_rate = data[7]
                        hr_data.beat_time = int.from_bytes(data[4:6], byteorder="little") / 1024
                        hr_data.beat_count = data[6]
                        self.on_device_data(data[0], "heart_rate", hr_data)
                except Exception:
                    pass
            else:
                raise


class AntWorker(QThread):
    bpm_update = pyqtSignal(int)
    status_update = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.running = True
        self.node = None

    def run(self):
        self.status_update.emit("Connecting to ANT+...")
        try:
            self.node = Node()
            self.node.set_network_key(0x00, [0xB9, 0xA5, 0x21, 0xFB, 0xBD, 0x72, 0xC3, 0x45])
            hr_sensor = SafeHeartRate(self.node, device_id=42687, trans_type=209)

            def on_found():
                self.status_update.emit("Heart rate sensor found!")

            def on_device_data(page, page_name, data):
                try:
                    bpm = data.heart_rate
                    if bpm > 0:
                        self.bpm_update.emit(bpm)
                        self.status_update.emit("Connected")
                except Exception:
                    pass

            hr_sensor.on_found = on_found
            hr_sensor.on_device_data = on_device_data

            def run_node():
                try:
                    self.node.start()
                except Exception:
                    pass

            t = threading.Thread(target=run_node, daemon=True)
            t.start()
            while self.running:
                self.msleep(100)
        except Exception as e:
            self.status_update.emit(f"unavailable ({e or type(e).__name__}; is the dongle plugged in?)")

    def stop(self):
        self.running = False
        if self.node:
            try:
                self.node.stop()
            except Exception:
                pass
        self.quit()
        self.wait()


HR_SERVICE_UUID = "0000180d-0000-1000-8000-00805f9b34fb"
HR_MEASUREMENT_UUID = "00002a37-0000-1000-8000-00805f9b34fb"
# Name prefixes of preferred BLE straps (Coospo H6 advertises as e.g. "H6M 40977")
PREFERRED_BLE_NAMES = ("H6", "COOSPO")


def parse_hr_measurement(data: bytes) -> int:
    """Parse a BLE Heart Rate Measurement (0x2A37) notification into BPM."""
    if not data:
        return 0
    if data[0] & 0x01:  # 16-bit heart rate value
        return int.from_bytes(data[1:3], "little") if len(data) >= 3 else 0
    return data[1] if len(data) >= 2 else 0


class BleWorker(QThread):
    """Connects to a Bluetooth LE heart rate strap (e.g. Coospo H6) and streams BPM."""
    bpm_update = pyqtSignal(int)
    status_update = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.running = True
        self.device_name = None

    def run(self):
        try:
            import bleak  # noqa: F401
        except ImportError:
            self.status_update.emit("BLE unavailable (pip install bleak)")
            return
        import asyncio
        try:
            asyncio.run(self._main())
        except Exception as e:
            logger.warning("BLE worker stopped: %s", e)
            self.status_update.emit(f"BLE error: {e}")

    async def _find_device(self):
        from bleak import BleakScanner
        found = await BleakScanner.discover(timeout=5.0, return_adv=True)
        candidates = [
            (d, adv) for d, adv in found.values()
            if HR_SERVICE_UUID in [u.lower() for u in adv.service_uuids]
        ]
        if not candidates:
            return None

        def rank(item):
            d, adv = item
            name = (d.name or adv.local_name or "").upper()
            preferred = any(name.startswith(p) for p in PREFERRED_BLE_NAMES)
            return (0 if preferred else 1, -(adv.rssi or -999))

        candidates.sort(key=rank)
        return candidates[0][0]

    async def _main(self):
        import asyncio
        from bleak import BleakClient

        while self.running:
            self.status_update.emit("Scanning Bluetooth...")
            try:
                device = await self._find_device()
            except Exception as e:
                logger.warning("BLE scan failed: %s", e)
                device = None
            if device is None:
                await asyncio.sleep(2)
                continue

            self.device_name = device.name or device.address
            logger.info("Connecting to BLE HR device %s (%s)", self.device_name, device.address)
            disconnected = asyncio.Event()
            try:
                async with BleakClient(device, disconnected_callback=lambda _c: disconnected.set()) as client:
                    def on_notify(_char, data: bytearray):
                        bpm = parse_hr_measurement(bytes(data))
                        if bpm > 0:
                            self.bpm_update.emit(bpm)

                    await client.start_notify(HR_MEASUREMENT_UUID, on_notify)
                    self.status_update.emit(f"Connected: {self.device_name}")
                    while self.running and not disconnected.is_set():
                        await asyncio.sleep(0.2)
            except Exception as e:
                logger.warning("BLE connection to %s failed: %s", self.device_name, e)
            if self.running:
                self.status_update.emit("BLE disconnected, retrying...")
                await asyncio.sleep(1)

    def stop(self):
        self.running = False
        self.wait(3000)


HISTORY_SECS = 10 * 60  # heart rate graph window
HR_STALE_SECS = 30  # hide the heart rate readout when no reading arrived for this long

LLU_CONFIG_PATH = Path(os.environ.get(
    "ANTMONITOR_LLU_CONFIG", Path.home() / ".antmonitor" / "librelinkup.json"))
LLU_POLL_SECS = 60
GLUCOSE_MAX_GAP_SECS = 6 * 60
GLUCOSE_ONLY_WINDOW_SECS = 3 * 3600  # graph window for the glucose-only display  # longer gaps between readings are drawn as interpolated
A1C_WINDOW_SECS = 24 * 3600  # moving average behind the estimated A1c (glucose-only display)
A1C_BUCKET_SECS = 5 * 60  # readings averaged per bucket so 1-min live values don't outweigh 5-min history
A1C_MIN_COVERAGE_SECS = 3600
GLUCOSE_STORE_PATH = LLU_CONFIG_PATH.parent / "glucose_history.json"
TREND_ARROWS = {1: "↓", 2: "↘", 3: "→", 4: "↗", 5: "↑"}


class LibreLinkUpError(Exception):
    pass


class LibreLinkUpClient:
    """Minimal LibreLinkUp (follower) API client, same endpoints the LibreLinkUp app uses."""

    def __init__(self, email, password, region=None):
        self.email = email
        self.password = password
        self.region = region
        self.token = None
        self.account_id = None

    @property
    def base(self):
        if self.region and self.region != "global":
            return f"https://api-{self.region}.libreview.io/llu"
        return "https://api.libreview.io/llu"

    def _request(self, path, body=None, auth=True):
        headers = {
            "product": "llu.android",
            "version": "4.16.0",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
        }
        if auth:
            headers["Authorization"] = f"Bearer {self.token}"
            headers["Account-Id"] = hashlib.sha256(self.account_id.encode()).hexdigest()
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, headers=headers,
                                     method="POST" if data else "GET")
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            if e.code == 401:
                self.token = None
            raise LibreLinkUpError(f"HTTP {e.code}") from e

    def login(self):
        for _ in range(3):
            r = self._request("/auth/login", {"email": self.email, "password": self.password}, auth=False)
            data = r.get("data") or {}
            if data.get("redirect") and data.get("region"):
                self.region = data["region"]
                continue
            status = r.get("status")
            if status == 4:
                raise LibreLinkUpError("accept the updated terms in the LibreLinkUp phone app")
            if status != 0 or "authTicket" not in data:
                msg = (r.get("error") or {}).get("message") or f"status {status}"
                raise LibreLinkUpError(f"login failed: {msg}")
            self.token = data["authTicket"]["token"]
            self.account_id = data["user"]["id"]
            return
        raise LibreLinkUpError("login failed: too many region redirects")

    @staticmethod
    def _parse_ts(m):
        try:
            return datetime.strptime(m["FactoryTimestamp"], "%m/%d/%Y %I:%M:%S %p") \
                .replace(tzinfo=timezone.utc).timestamp()
        except (KeyError, ValueError, TypeError):
            return None

    def latest(self):
        """Latest reading plus recent history (graph endpoint, ~15 min resolution)."""
        if not self.token:
            self.login()
        r = self._request("/connections")
        conns = r.get("data") or []
        if not conns:
            raise LibreLinkUpError("no LibreLinkUp connections (is sharing set up?)")
        conn = conns[0]
        history = []
        try:
            g = self._request(f"/connections/{conn['patientId']}/graph").get("data") or {}
            conn = g.get("connection") or conn
            for item in g.get("graphData") or []:
                ts = self._parse_ts(item)
                if ts is not None and item.get("ValueInMgPerDl") is not None:
                    history.append((ts, item["ValueInMgPerDl"]))
        except (LibreLinkUpError, KeyError) as e:
            logger.debug("LibreLinkUp graph unavailable: %s", e)
        m = conn.get("glucoseMeasurement") or {}
        ts = self._parse_ts(m)
        if ts is not None and m.get("ValueInMgPerDl") is not None:
            history.append((ts, m["ValueInMgPerDl"]))
        return {
            "mgdl": m.get("ValueInMgPerDl"),
            "value": m.get("Value"),
            "mmol": m.get("GlucoseUnits") == 0,
            "trend": TREND_ARROWS.get(m.get("TrendArrow"), ""),
            "timestamp": ts,
            "target_low": conn.get("targetLow") or 70,
            "target_high": conn.get("targetHigh") or 180,
            "history": history,
        }


class GlucoseWorker(QThread):
    """Polls LibreLinkUp for the latest FreeStyle Libre reading."""
    glucose_update = pyqtSignal(dict)
    status_update = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.running = True

    def run(self):
        if not LLU_CONFIG_PATH.exists():
            self.status_update.emit(f"disabled (no credentials at {LLU_CONFIG_PATH})")
            return
        try:
            cfg = json.loads(LLU_CONFIG_PATH.read_text(encoding="utf-8"))
            if not cfg.get("email") or not cfg.get("password"):
                self.status_update.emit(f"disabled (fill in email/password in {LLU_CONFIG_PATH})")
                return
            client = LibreLinkUpClient(cfg["email"], cfg["password"], cfg.get("region"))
        except Exception as e:
            self.status_update.emit(f"bad config {LLU_CONFIG_PATH}: {e}")
            return

        while self.running:
            try:
                reading = client.latest()
                self.glucose_update.emit(reading)
                logger.debug("Glucose %s", reading)
            except Exception as e:
                self.status_update.emit(f"error: {e}")
            for _ in range(LLU_POLL_SECS * 4):
                if not self.running:
                    return
                self.msleep(250)

    def stop(self):
        self.running = False
        self.wait(3000)


class HrDisplay(QWidget):
    """BPM + glucose readout drawn on top of a heart-rate-over-time graph.

    Everything is painted directly so text scales with the widget size
    (down to ~20px for the heart rate when the window is minified).
    """
    MIN_BPM_PX = 20
    AXIS_MIN_HEIGHT = 80  # hide axis labels below this widget height

    def __init__(self, model, dark: bool, parent=None):
        super().__init__(parent)
        self.model = model
        self.dark = dark
        self.glucose_only = model.glucose_only
        self.window_secs = GLUCOSE_ONLY_WINDOW_SECS if self.glucose_only else HISTORY_SECS
        self.bpm = None
        self.glucose = None
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, dark)
        self.setMinimumSize(60, 24)
        model.bpm_changed.connect(self._on_bpm)
        model.glucose_changed.connect(self._on_glucose)
        self.startTimer(30_000)  # keep glucose age/staleness fresh

    def _on_bpm(self, bpm):
        self.bpm = bpm
        self.update()

    def _on_glucose(self, g):
        self.glucose = g
        self.update()

    def timerEvent(self, _e):
        self.update()

    def _glucose_parts(self):
        """Returns (value_text, suffix_text, QColor) for the latest reading, or None.
        The suffix holds the trend arrow and, when stale, the reading's age."""
        g = self.glucose
        if not g or g.get("mgdl") is None:
            return None
        mgdl = g["mgdl"]
        value = f"{g['value']:.1f}" if g["mmol"] else f"{mgdl:.0f}"
        suffix = g["trend"] or ""
        age_min = (time.time() - g["timestamp"]) / 60 if g.get("timestamp") else 0
        if age_min > 10:
            return value, f"{suffix} ({age_min:.0f}m)".strip(), QColor("#888888")
        if mgdl < g["target_low"]:
            color = "#ff5050" if self.dark else "#c00000"
        elif mgdl > g["target_high"]:
            color = "#ffb030" if self.dark else "#c06000"
        else:
            color = "#60e070" if self.dark else "#008000"
        return value, suffix, QColor(color)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        if self.dark:
            bg = QPainterPath()
            bg.addRoundedRect(r, 6, 6)
            p.fillPath(bg, QColor(0, 0, 0, 140))
        else:
            p.fillRect(r, QColor(240, 240, 240))

        show_axes = r.height() >= self.AXIS_MIN_HEIGHT
        p.setFont(QFont("Arial", 7))
        fm = p.fontMetrics()
        if show_axes:
            label_w = fm.horizontalAdvance("200") + 5
            half = fm.height() / 2
            plot = r.adjusted(label_w, fm.height() + half + 2, -label_w, -half - 2)
        else:
            label_w = 0
            plot = r.adjusted(2, 2, -2, -2)

        self._paint_graph(p, r, plot, fm, label_w, show_axes)
        self._paint_readout(p, plot)

    def _a1c_text(self):
        """Estimated A1c from the 24h moving average (shorter while history fills up)."""
        est = self.model.a1c_estimate()
        if not est:
            return None
        a1c, _mean, hours = est
        span = "24h" if hours >= 23.5 else f"{hours:.0f}h"
        return f"{a1c:.1f}% {span}"

    @staticmethod
    def _nice_scale(values, min_span, steps):
        """Round a value range to tick multiples. Returns (lo, hi, step)."""
        lo, hi = min(values), max(values)
        if hi - lo < min_span:  # keep small fluctuations from looking dramatic
            mid = (hi + lo) / 2
            lo, hi = mid - min_span / 2, mid + min_span / 2
        step = next((s for s in steps if (hi - lo) / s <= 4), steps[-1])
        lo = math.floor(lo / step) * step
        hi = math.ceil(hi / step) * step
        if hi == lo:
            hi = lo + step
        return lo, hi, step

    def _glucose_points(self):
        """Glucose (wall time, display-unit value) in the window, plus the reading just
        before it so the line enters from the left edge."""
        g = self.glucose or {}
        factor = 1 / 18.0182 if g.get("mmol") else 1.0
        now = time.time()
        items = sorted(self.model.glucose_history.items())
        inside = [(t, v * factor) for t, v in items if now - t <= self.window_secs]
        before = [(t, v * factor) for t, v in items if now - t > self.window_secs]
        if before:
            inside.insert(0, before[-1])
        return inside, bool(g.get("mmol"))

    def _paint_graph(self, p, r, plot, fm, label_w, show_axes):
        now_m = time.monotonic()
        now_w = time.time()
        hr = [(t, b) for t, b in self.model.hr_history if now_m - t <= HISTORY_SECS]
        gl, mmol = self._glucose_points()
        if len(hr) < 2 and not gl:
            return

        grid_c = QColor(255, 255, 255, 40) if self.dark else QColor(0, 0, 0, 30)
        red = (255, 85, 100) if self.dark else (230, 40, 60)
        green = (90, 220, 110) if self.dark else (0, 140, 40)

        win = self.window_secs

        def xpos(age):
            return plot.right() - age / win * plot.width()

        def scale_y(lo, hi):
            return lambda v: plot.bottom() - (v - lo) / (hi - lo) * plot.height()

        def axis_label(y, txt, color, left):
            if not show_axes:
                return
            p.setPen(QColor(*color, 200))
            if left:
                rect = QRectF(r.left(), y - fm.height() / 2, label_w - 3, fm.height())
                align = Qt.AlignmentFlag.AlignRight
            else:
                rect = QRectF(plot.right() + 3, y - fm.height() / 2, label_w, fm.height())
                align = Qt.AlignmentFlag.AlignLeft
            p.drawText(rect, int(align | Qt.AlignmentFlag.AlignVCenter), txt)

        p.save()
        # Vertical time grid (2 min steps for HR, 30 min for glucose-only), labels on top
        grid_mins = 30 if win > 3600 else 2
        for mins in range(0, win // 60 + 1, grid_mins):
            x = xpos(mins * 60)
            p.setPen(QPen(grid_c, 1, Qt.PenStyle.DotLine))
            p.drawLine(QPointF(x, plot.top()), QPointF(x, plot.bottom()))
            if show_axes:
                p.setPen(QColor(255, 255, 255, 140) if self.dark else QColor(0, 0, 0, 120))
                if mins == 0:
                    txt = "now"
                elif mins % 60 == 0:
                    txt = f"-{mins // 60}h"
                else:
                    txt = f"-{mins}m"
                tw = fm.horizontalAdvance(txt)
                p.drawText(QPointF(min(max(x - tw / 2, plot.left()), plot.right() - tw),
                                   r.top() + fm.ascent() + 1), txt)

        # Heart rate: horizontal grid + left scale + filled line
        if len(hr) >= 2:
            lo, hi, step = self._nice_scale([b for _, b in hr], 20, (5, 10, 20, 50))
            ypos = scale_y(lo, hi)
            v = lo
            while v <= hi:
                p.setPen(QPen(grid_c, 1))
                p.drawLine(QPointF(plot.left(), ypos(v)), QPointF(plot.right(), ypos(v)))
                axis_label(ypos(v), str(int(v)), red, left=True)
                v += step

            line = QPainterPath(QPointF(xpos(now_m - hr[0][0]), ypos(hr[0][1])))
            for t, b in hr[1:]:
                line.lineTo(QPointF(xpos(now_m - t), ypos(b)))
            area = QPainterPath(line)
            area.lineTo(QPointF(xpos(now_m - hr[-1][0]), plot.bottom()))
            area.lineTo(QPointF(xpos(now_m - hr[0][0]), plot.bottom()))
            area.closeSubpath()
            grad = QLinearGradient(0, plot.top(), 0, plot.bottom())
            grad.setColorAt(0, QColor(*red, 70 if self.dark else 55))
            grad.setColorAt(1, QColor(*red, 5))
            p.fillPath(area, QBrush(grad))
            p.setPen(QPen(QColor(*red, 170 if self.dark else 120), 1.5))
            p.drawPath(line)

        # Glucose: right scale + line, clipped to the plot area
        if gl:
            lo, hi, step = self._nice_scale([v for _, v in gl], 2 if mmol else 40,
                                            (1, 2, 5) if mmol else (10, 20, 50, 100))
            ypos = scale_y(lo, hi)
            g = self.glucose or {}
            if self.glucose_only and g.get("target_low") and g.get("target_high"):
                # Shade the target range
                factor = 1 / 18.0182 if mmol else 1.0
                t_lo = max(lo, g["target_low"] * factor)
                t_hi = min(hi, g["target_high"] * factor)
                if t_hi > t_lo:
                    p.fillRect(QRectF(QPointF(plot.left(), ypos(t_hi)), QPointF(plot.right(), ypos(t_lo))),
                               QColor(*green, 22))
            v = lo
            while v <= hi + 1e-9:
                if len(hr) < 2:
                    p.setPen(QPen(grid_c, 1))
                    p.drawLine(QPointF(plot.left(), ypos(v)), QPointF(plot.right(), ypos(v)))
                axis_label(ypos(v), f"{v:g}", green, left=False)
                if self.glucose_only:
                    axis_label(ypos(v), f"{v:g}", green, left=True)
                v += step

            p.setClipRect(plot)
            solid = QPen(QColor(*green, 200 if self.dark else 170), 2)
            # LibreLinkUp history is 5-min and ends ~20 min before the live value;
            # draw unmeasured stretches as a faint dashed bridge instead of real data.
            bridge = QPen(QColor(*green, 110), 1.5, Qt.PenStyle.DashLine)
            for (t0, v0), (t1, v1) in zip(gl, gl[1:]):
                p.setPen(solid if t1 - t0 <= GLUCOSE_MAX_GAP_SECS else bridge)
                p.drawLine(QPointF(xpos(now_w - t0), ypos(v0)), QPointF(xpos(now_w - t1), ypos(v1)))
            p.setPen(solid)
            last_t, last_v = gl[-1]
            if now_w - last_t <= win:
                p.setBrush(QColor(*green, 220))
                p.drawEllipse(QPointF(xpos(now_w - last_t), ypos(last_v)), 2.5, 2.5)
        p.restore()

    def _paint_readout(self, p, plot):
        """Big primary number with a smaller secondary text to its right, sized to fit.
        Normal mode: heart rate + glucose. Glucose-only: glucose + trend/age."""
        gl = self._glucose_parts()
        neutral = QColor(255, 255, 255, 235) if self.dark else QColor(0, 0, 0)
        hist = self.model.hr_history
        hr_live = bool(self.bpm and hist and time.monotonic() - hist[-1][0] <= HR_STALE_SECS)
        if self.glucose_only or (not hr_live and gl):
            # No live heart rate: don't show HR at all, glucose takes the main slot
            primary = gl[0] if gl else "--"
            primary_color = gl[2] if gl else neutral
            secondary = gl[1] if gl else ""
        else:
            primary = str(self.bpm) if self.bpm else "--"
            primary_color = neutral
            secondary = f"{gl[0]} {gl[1]}".strip() if gl else ""
        secondary_color = gl[2] if gl else neutral
        # Glucose-only: estimated A1c under the number, at 1/3 of its size
        footer = self._a1c_text() if self.glucose_only else None
        FOOT = 1 / 3  # footer font size relative to the number
        GAP = 0.15  # gap between number and footer, in number-font px

        def fonts(px):
            bf = QFont("Arial")
            bf.setBold(True)
            bf.setPixelSize(max(1, int(px)))
            gf = QFont("Arial")
            gf.setFamilies(["Arial", "Segoe UI Symbol", "Apple Symbols"])  # trend arrows
            gf.setBold(True)
            gf.setPixelSize(max(1, int(px * 0.5)))
            return bf, gf

        def widths(px):
            bf, gf = fonts(px)
            p.setFont(bf)
            bw = p.fontMetrics().horizontalAdvance(primary)
            gw = 0
            if secondary:
                p.setFont(gf)
                gw = p.fontMetrics().horizontalAdvance(secondary) + px * 0.25
            return bw, gw

        def footer_font(px):
            f = QFont("Arial")
            f.setBold(True)
            f.setPixelSize(max(1, int(px * FOOT)))
            return f

        # Digit cap height is ~0.72em: fill most of the plot height, then fit width
        block = 0.72 + ((GAP + 1.15 * FOOT) if footer else 0)  # block height in px units
        px = plot.height() * 0.9 / block
        bw, gw = widths(px)
        avail = plot.width() * 0.92
        if bw + gw > avail:
            px *= avail / (bw + gw)
        if footer:
            p.setFont(footer_font(px))
            fw = p.fontMetrics().horizontalAdvance(footer)
            if fw > avail:
                px *= avail / fw
        px = max(self.MIN_BPM_PX, px)
        bw, gw = widths(px)
        bf, gf = fonts(px)

        p.setFont(bf)
        cap = p.fontMetrics().capHeight()
        x = plot.center().x() - (bw + gw) / 2
        if footer:
            p.setFont(footer_font(px))
            ffm = p.fontMetrics()
            top = plot.center().y() - (cap + px * GAP + ffm.height()) / 2
            baseline = top + cap
            # Soft drop shadow lifts it off the graph line
            path = QPainterPath()
            path.addText(QPointF(plot.center().x() - ffm.horizontalAdvance(footer) / 2,
                                 baseline + px * GAP + ffm.ascent()), p.font(), footer)
            fpx = px * FOOT
            off = max(1.0, fpx * 0.07)
            shadow = path.translated(off, off)
            alpha = 150 if self.dark else 45
            for width, a in ((fpx * 0.22, alpha // 5), (fpx * 0.12, alpha // 3)):  # blur
                p.strokePath(shadow, QPen(QColor(0, 0, 0, a), width, Qt.PenStyle.SolidLine,
                                          Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.fillPath(shadow, QColor(0, 0, 0, alpha))
            p.fillPath(path, neutral)
            p.setFont(bf)
        else:
            baseline = plot.center().y() + cap / 2
        p.setPen(primary_color)
        p.drawText(QPointF(x, baseline), primary)
        if secondary:
            p.setFont(gf)
            p.setPen(secondary_color)
            p.drawText(QPointF(x + bw + px * 0.25, baseline), secondary)


class Model(QObject):
    """Combines BLE and ANT+ sources; BLE (Coospo H6) wins whenever it is live."""
    bpm_changed = pyqtSignal(int)
    status_changed = pyqtSignal(str)
    source_changed = pyqtSignal(str)
    glucose_changed = pyqtSignal(dict)

    BLE_STALE_SECS = 5.0

    def __init__(self, glucose_only=False):
        super().__init__()
        self.glucose_only = glucose_only
        self._last_ble = 0.0
        self._source = None
        self.hr_history = deque()  # (monotonic time, bpm)

        # Glucose-only mode never creates the HR workers: no BLE scanning, no USB polling
        self.hr_workers = []
        if not glucose_only:
            self.ble_worker = BleWorker()
            self.ble_worker.bpm_update.connect(self._on_ble_bpm)
            self.ble_worker.status_update.connect(lambda s: self._log_status("BLE", s))

            self.ant_worker = AntWorker()
            self.ant_worker.bpm_update.connect(self._on_ant_bpm)
            self.ant_worker.status_update.connect(lambda s: self._log_status("ANT+", s))
            self.hr_workers = [self.ble_worker, self.ant_worker]

        self.glucose_worker = GlucoseWorker()
        self.glucose_history = {}  # wall-clock timestamp -> mg/dL
        if glucose_only:
            self._load_glucose_store()
        self.glucose_worker.glucose_update.connect(self._on_glucose)
        self.glucose_worker.status_update.connect(lambda s: self._log_status("Libre", s))

    def _log_status(self, src, status):
        logger.info("[%s] %s", src, status)
        self.status_changed.emit(f"{src}: {status}")

    def _set_source(self, source):
        if source != self._source:
            self._source = source
            logger.info("Displaying heart rate from %s", source)
            self.source_changed.emit(source)

    def _on_ble_bpm(self, bpm):
        self._last_ble = time.monotonic()
        logger.debug("BLE bpm %d", bpm)
        self._set_source(f"{self.ble_worker.device_name or 'BLE'} (BLE)")
        self._push_bpm(bpm)

    def _on_ant_bpm(self, bpm):
        if time.monotonic() - self._last_ble < self.BLE_STALE_SECS:
            return  # BLE strap is live; prefer it
        self._set_source("ANT+")
        self._push_bpm(bpm)

    def _push_bpm(self, bpm):
        now = time.monotonic()
        self.hr_history.append((now, bpm))
        while self.hr_history and now - self.hr_history[0][0] > HISTORY_SECS:
            self.hr_history.popleft()
        self.bpm_changed.emit(bpm)

    def _glucose_keep_secs(self):
        # Glucose-only keeps a day (A1c average) and saves it, since LibreLinkUp only serves ~12h
        return (A1C_WINDOW_SECS if self.glucose_only else GLUCOSE_ONLY_WINDOW_SECS) + 3600

    def _load_glucose_store(self):
        try:
            data = json.loads(GLUCOSE_STORE_PATH.read_text(encoding="utf-8"))
            cutoff = time.time() - self._glucose_keep_secs()
            self.glucose_history.update(
                (float(ts), float(v)) for ts, v in data if float(ts) >= cutoff)
        except FileNotFoundError:
            pass
        except Exception as e:
            logger.warning("could not read %s: %s", GLUCOSE_STORE_PATH, e)

    def _save_glucose_store(self):
        try:
            tmp = GLUCOSE_STORE_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(sorted(self.glucose_history.items())), encoding="utf-8")
            tmp.replace(GLUCOSE_STORE_PATH)
        except Exception as e:
            logger.warning("could not save %s: %s", GLUCOSE_STORE_PATH, e)

    def a1c_estimate(self):
        """(estimated A1c %, mean mg/dL, hours covered) over the last 24h, or None.
        Uses GMI (Bergenstal 2018), the CGM-based A1c estimate: 3.31 + 0.02392 * mean mg/dL."""
        cutoff = time.time() - A1C_WINDOW_SECS
        buckets = {}
        for ts, mgdl in self.glucose_history.items():
            if ts >= cutoff:
                buckets.setdefault(int(ts // A1C_BUCKET_SECS), []).append(mgdl)
        if len(buckets) * A1C_BUCKET_SECS < A1C_MIN_COVERAGE_SECS:
            return None
        mean = sum(sum(v) / len(v) for v in buckets.values()) / len(buckets)
        covered = min(A1C_WINDOW_SECS, len(buckets) * A1C_BUCKET_SECS) / 3600
        return 3.31 + 0.02392 * mean, mean, covered

    def _on_glucose(self, g):
        cutoff = time.time() - self._glucose_keep_secs()
        for ts, mgdl in g.get("history", []):
            self.glucose_history[ts] = mgdl
        for ts in [t for t in self.glucose_history if t < cutoff]:
            del self.glucose_history[ts]
        if self.glucose_only:
            self._save_glucose_store()
        self.glucose_changed.emit(g)

    def start(self):
        for w in self.hr_workers:
            w.start()
        self.glucose_worker.start()

    def stop(self):
        self.glucose_worker.stop()
        for w in self.hr_workers:
            w.stop()


def _mac_pin_on_top(widget):
    """macOS: keep a window above other apps' windows even when this app is inactive,
    on every Space and over full-screen apps (Qt's StaysOnTop hint alone loses that)."""
    if sys.platform != "darwin":
        return
    try:
        import AppKit
        import objc
        ns_window = objc.objc_object(c_void_p=int(widget.winId())).window()
        if ns_window is None:
            return
        ns_window.setLevel_(AppKit.NSFloatingWindowLevel)
        ns_window.setHidesOnDeactivate_(False)
        ns_window.setCollectionBehavior_(
            AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
            | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary)
    except Exception as e:
        logger.debug("could not pin window on top: %s", e)


class OverlayWindow(QMainWindow):
    closed = pyqtSignal()

    def __init__(self, model):
        super().__init__(None)
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
        if sys.platform != "darwin":
            # Tool keeps the overlay out of the Windows taskbar; on macOS Qt drops a
            # Tool window back to normal level whenever the app loses focus
            flags |= Qt.WindowType.Tool
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow, True)

        central = QWidget()
        central.setObjectName("overlayCentral")
        central.setStyleSheet("background: transparent;")
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)

        self.display = HrDisplay(model, dark=True)
        layout.addWidget(self.display)

        # Shortcuts to close overlay
        sc_o = QShortcut(QKeySequence('O'), self, activated=self.close_overlay)
        sc_o.setContext(Qt.ShortcutContext.ApplicationShortcut)
        sc_esc = QShortcut(QKeySequence('Esc'), self, activated=self.close_overlay)
        sc_esc.setContext(Qt.ShortcutContext.ApplicationShortcut)

        # Drag/resize state
        self._drag_pos = None
        self._resizing = False
        self._resize_start = None
        self._mouse_start = None

    def showEvent(self, event):
        super().showEvent(event)
        _mac_pin_on_top(self)
        QTimer.singleShot(0, lambda: _mac_pin_on_top(self))  # after Qt applies its own level

    def close_overlay(self):
        self.hide()
        self.closed.emit()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            g = event.globalPosition().toPoint()
            r = self.rect()
            margin = 20
            pos = event.pos()
            if (r.right() - pos.x() <= margin) and (r.bottom() - pos.y() <= margin):
                self._resizing = True
                self._resize_start = self.size()
                self._mouse_start = g
            else:
                self._drag_pos = g - self.frameGeometry().topLeft()
        event.accept()

    def mouseMoveEvent(self, event):
        g = event.globalPosition().toPoint()
        if self._resizing and self._resize_start is not None and self._mouse_start is not None:
            delta = g - self._mouse_start
            new_w = max(60, self._resize_start.width() + delta.x())
            new_h = max(24, self._resize_start.height() + delta.y())
            self.resize(new_w, new_h)
        elif self._drag_pos is not None:
            try:
                self.move(g - self._drag_pos)
            except Exception:
                pass
        event.accept()

    def mouseReleaseEvent(self, event):
        self._drag_pos = None
        self._resizing = False
        self._resize_start = None
        self._mouse_start = None
        event.accept()


class HeartRateMonitor(QMainWindow):
    def __init__(self, model: Model):
        super().__init__()
        self.model = model
        self.setWindowTitle("Glucose" if model.glucose_only else "Heart Rate Monitor")
        # Smaller default size for a minimal display area
        self.setGeometry(100, 100, 240, 150)
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)

        self.display = HrDisplay(model, dark=False)
        self.setCentralWidget(self.display)

        # overlay window (top-level, not parented)
        self.overlay = OverlayWindow(model)
        self.overlay.closed.connect(self._on_overlay_closed)

        if not model.glucose_only:
            self.model.source_changed.connect(
                lambda src: self.setWindowTitle(f"Heart Rate - {src}"))

        # shortcuts
        sc_o = QShortcut(QKeySequence('O'), self, activated=self.toggle_overlay)
        sc_o.setContext(Qt.ShortcutContext.ApplicationShortcut)
        sc_esc = QShortcut(QKeySequence('Esc'), self, activated=self.exit_overlay)
        sc_esc.setContext(Qt.ShortcutContext.ApplicationShortcut)


    def showEvent(self, event):
        super().showEvent(event)
        _mac_pin_on_top(self)
        QTimer.singleShot(0, lambda: _mac_pin_on_top(self))  # after Qt applies its own level

    def toggle_overlay(self):
        if self.overlay.isVisible():
            self.overlay.hide()
            self.show()
            self.raise_()
        else:
            # show overlay positioned over main
            geom = self.geometry()
            self.overlay.setGeometry(geom)
            self.hide()
            self.overlay.show()
            self.overlay.raise_()

    def _on_overlay_closed(self):
        self.show()
        self.raise_()

    def exit_overlay(self):
        if self.overlay.isVisible():
            self.overlay.hide()
            self.show()

    def closeEvent(self, event):
        self.model.stop()
        event.accept()


class MacStatusItem(QObject):
    """macOS menu bar readout: glucose (and heart rate when live), with a small menu."""

    def __init__(self, model, window):
        super().__init__()
        import AppKit
        self.AppKit = AppKit
        self.model = model
        self.glucose = None
        self.bpm = None
        self.bpm_at = 0.0

        # pyobjc class names are global; define the menu target class once per process
        target_cls = MacStatusItem.__dict__.get("_target_cls")
        if target_cls is None:
            class AntmonitorStatusTarget(AppKit.NSObject):
                def showWindow_(self, _sender):
                    self.on_show()

                def quitApp_(self, _sender):
                    QApplication.quit()
            target_cls = MacStatusItem._target_cls = AntmonitorStatusTarget
        self.target = target_cls.alloc().init()
        self.target.on_show = lambda: (window.exit_overlay(), window.showNormal(),
                                       window.raise_(), window.activateWindow())

        bar = AppKit.NSStatusBar.systemStatusBar()
        self.item = bar.statusItemWithLength_(AppKit.NSVariableStatusItemLength)
        menu = AppKit.NSMenu.alloc().init()
        for title, sel in (("Show Window", "showWindow:"), ("Quit", "quitApp:")):
            mi = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, sel, "")
            mi.setTarget_(self.target)
            menu.addItem_(mi)
        self.item.setMenu_(menu)
        self._render()

        model.glucose_changed.connect(self._on_glucose)
        model.bpm_changed.connect(self._on_bpm)
        self.startTimer(30_000)  # age/staleness

    def _on_glucose(self, g):
        self.glucose = g
        self._render()

    def _on_bpm(self, bpm):
        self.bpm, self.bpm_at = bpm, time.monotonic()
        self._render()

    def timerEvent(self, _e):
        self._render()

    def _render(self):
        AppKit = self.AppKit
        parts = []  # (text, NSColor or None)
        if self.bpm is not None and time.monotonic() - self.bpm_at < HR_STALE_SECS:
            parts.append((f"♥{self.bpm} ", None))
        g = self.glucose
        if g and g.get("mgdl") is not None:
            mgdl = g["mgdl"]
            value = f"{g['value']:.1f}" if g["mmol"] else f"{mgdl:.0f}"
            text = f"{value}{g['trend'] or ''}"
            age_min = (time.time() - g["timestamp"]) / 60 if g.get("timestamp") else 0
            if age_min > 10:
                parts.append((f"{text} ({age_min:.0f}m)", AppKit.NSColor.secondaryLabelColor()))
            elif mgdl < g["target_low"]:
                parts.append((text, AppKit.NSColor.systemRedColor()))
            elif mgdl > g["target_high"]:
                parts.append((text, AppKit.NSColor.systemOrangeColor()))
            else:
                parts.append((text, None))
        if not parts:
            parts.append(("🩸 --", AppKit.NSColor.secondaryLabelColor()))

        font = AppKit.NSFont.monospacedDigitSystemFontOfSize_weight_(
            0, AppKit.NSFontWeightMedium)
        title = AppKit.NSMutableAttributedString.alloc().init()
        for text, color in parts:
            attrs = {AppKit.NSFontAttributeName: font}
            if color is not None:
                attrs[AppKit.NSForegroundColorAttributeName] = color
            title.appendAttributedString_(
                AppKit.NSAttributedString.alloc().initWithString_attributes_(text, attrs))
        self.item.button().setAttributedTitle_(title)


def _run(glucose_only: bool):
    app_id, icon = (("antmonitor.Glucose", "glucose.ico") if glucose_only
                    else ("antmonitor.HeartRateMonitor", "icon.ico"))
    if sys.platform == "win32":
        # Own taskbar identity (icon/pinning) instead of grouping under python.exe
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
        except Exception:
            pass
    if sys.platform == "darwin":
        # App menu / Dock name instead of "Python"
        try:
            from Foundation import NSBundle
            info = NSBundle.mainBundle().localizedInfoDictionary() or NSBundle.mainBundle().infoDictionary()
            info["CFBundleName"] = "Glucose Monitor" if glucose_only else "Heart Rate Monitor"
        except Exception:
            pass
    app = QApplication(sys.argv)
    app.setWindowIcon(QIcon(str(Path(__file__).with_name(icon))))
    model = Model(glucose_only=glucose_only)
    win = HeartRateMonitor(model)
    win.show()
    status_item = None
    if sys.platform == "darwin":
        try:
            status_item = MacStatusItem(model, win)  # noqa: F841 (keep alive)
        except Exception as e:
            logger.warning("menu bar item unavailable: %s", e)
    app.aboutToQuit.connect(model.stop)
    if sys.platform == "darwin":
        # Qt resets window levels when the app gains or loses focus; pin again each time
        app.applicationStateChanged.connect(lambda _s: QTimer.singleShot(0, lambda: [
            _mac_pin_on_top(w) for w in (win, win.overlay) if w.isVisible()]))
    model.start()
    sys.exit(app.exec())


def main():
    """Heart rate (BLE/ANT+) with glucose alongside; `--glucose` for glucose only."""
    _run("--glucose" in sys.argv[1:])


def glucose_main():
    """Glucose-only display (LibreLinkUp); no heart rate sensors are touched."""
    _run(True)


if __name__ == '__main__':
    main()
