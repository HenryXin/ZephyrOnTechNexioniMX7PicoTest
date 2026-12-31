#!/usr/bin/env python3
"""Show the SHT40 readings that the Cortex-M4 publishes in shared memory.

By default readings are printed to the terminal. Use --gui to open a
window on the board display.
"""

import argparse
import collections
import glob
import math
import os
import struct
import sys
import time

SHM_PATH = "/sys/devices/platform/soc/807000.sram/807000.sram"
MAGIC = 0x30344853
VERSION = 1
# Layout of struct sht40_shm in firmware/src/sht40_shm.h
LAYOUT = struct.Struct("<IIIIIIiiIIiIIII")
WORDS = struct.Struct("<15I")
FIELDS = ("magic", "version", "seq", "sample", "uptime_ms", "status",
          "temp_mc", "rh_mpct", "serial", "errors", "last_errno", "flags",
          "period_ms", "i2c_addr", "checksum")

STARTING, OK, NO_SENSOR, READ_ERROR, BUS_ERROR = range(5)
FLAG_SIMULATED = 1
POLL_S = 0.25


class ShmError(Exception):
    pass


class Reader:
    def __init__(self, path):
        self.path = path
        self.last_seq = None
        self.last_change = time.monotonic()

    def _read(self, fd):
        data = os.pread(fd, LAYOUT.size, 0)
        if len(data) != LAYOUT.size:
            raise ShmError("short read from " + self.path)
        return data

    def read(self):
        try:
            fd = os.open(self.path, os.O_RDONLY)
        except FileNotFoundError:
            raise ShmError("Shared memory not found. Boot with the SHT40 "
                           "imx7d-pico-pi-qca-m4.dtb.")
        except PermissionError:
            raise ShmError("No permission to read shared memory. Run as root.")
        try:
            for _ in range(20):
                data = self._read(fd)
                rec = dict(zip(FIELDS, LAYOUT.unpack(data)))
                if rec["magic"] != MAGIC:
                    raise ShmError("M4 firmware is not running.")
                if rec["version"] != VERSION:
                    raise ShmError("Unsupported firmware layout version %d."
                                   % rec["version"])
                words = WORDS.unpack(data)
                if (rec["seq"] % 2 == 0
                        and sum(words[:-1]) & 0xFFFFFFFF == words[-1]
                        and self._read(fd)[8:12] == data[8:12]):
                    break
                time.sleep(0.002)
            else:
                raise ShmError("Could not read a consistent sample.")
        except OSError as e:
            raise ShmError("Cannot read shared memory: %s" % e.strerror)
        finally:
            os.close(fd)

        now = time.monotonic()
        if rec["seq"] != self.last_seq:
            self.last_seq = rec["seq"]
            self.last_change = now
        limit = max(5.0, 3 * rec["period_ms"] / 1000.0)
        rec["stale"] = now - self.last_change > limit
        rec["temp"] = rec["temp_mc"] / 1000.0
        rec["rh"] = rec["rh_mpct"] / 1000.0
        rec["simulated"] = bool(rec["flags"] & FLAG_SIMULATED)
        return rec


def problem(rec):
    """Return a message when there is no live reading, else None."""
    if rec["stale"]:
        return "No update from the M4."
    status = rec["status"]
    if status == OK:
        return None
    if status == STARTING:
        return "M4 firmware is starting."
    if status == NO_SENSOR:
        return ("SHT40 not found at 0x%02x on I2C2. Check wiring: "
                "SDA JP8_27, SCL JP8_28." % rec["i2c_addr"])
    if status == READ_ERROR:
        return "SHT40 read failed (error %d)." % rec["last_errno"]
    if status == BUS_ERROR:
        return "I2C2 controller failed to start on the M4."
    return "Unknown status %d." % status


def dew_point(temp, rh):
    """Magnus approximation, in degrees Celsius."""
    rh = max(rh, 0.1)
    g = math.log(rh / 100.0) + 17.62 * temp / (243.12 + temp)
    return 243.12 * g / (17.62 - g)


def format_line(rec):
    msg = problem(rec)
    if msg:
        return msg
    return "%s#%u  %.2f C  %.2f %%RH  (dew point %.1f C)" % (
        "[SIMULATED] " if rec["simulated"] else "", rec["sample"],
        rec["temp"], rec["rh"], dew_point(rec["temp"], rec["rh"]))


def run_console(reader, once):
    shown = None
    while True:
        try:
            rec = reader.read()
            key = (rec["seq"], rec["stale"]) if not problem(rec) else problem(rec)
            line = format_line(rec)
            good = problem(rec) is None
        except ShmError as e:
            key = line = str(e)
            good = False
        if once:
            print(line)
            return 0 if good else 1
        if key != shown:
            print(time.strftime("%H:%M:%S ") + line, flush=True)
            shown = key
        time.sleep(POLL_S)


def find_display():
    """Point GTK at a running display server. Return True if one exists."""
    if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        return True
    for sock in sorted(glob.glob("/run/user/*/wayland-[0-9]")
                       + glob.glob("/run/wayland-[0-9]")):
        os.environ["XDG_RUNTIME_DIR"] = os.path.dirname(sock)
        os.environ["WAYLAND_DISPLAY"] = os.path.basename(sock)
        return True
    socks = sorted(glob.glob("/tmp/.X11-unix/X[0-9]*"))
    if socks:
        os.environ["DISPLAY"] = ":" + os.path.basename(socks[0])[1:]
        return True
    return False


def load_gtk():
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        from gi.repository import Gdk, GLib, Gtk
    except (ImportError, ValueError):
        return None
    if not Gtk.init_check(sys.argv[:1])[0]:
        return None
    return Gtk, Gdk, GLib


CSS = b"""
window { background-color: #101820; color: #e8eef2; }
.title { font-size: 22px; font-weight: bold; }
.caption { font-size: 20px; color: #9fb0bd; }
.value { font-size: 72px; font-weight: bold; }
.temp { color: #ff9f43; }
.rh { color: #4fc3f7; }
.detail { font-size: 16px; color: #9fb0bd; }
.card { background-color: #1b2733; border-radius: 12px; padding: 12px; }
.alert { font-size: 20px; color: #ffd166; }
.sim { font-size: 18px; font-weight: bold; color: #ff6b6b; }
"""

HISTORY = 300


def run_gui(reader, gtk, screenshot=None):
    Gtk, Gdk, GLib = gtk
    provider = Gtk.CssProvider()
    provider.load_from_data(CSS)
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), provider,
        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def label(text, *classes, xalign=0.5):
        w = Gtk.Label(label=text, xalign=xalign)
        for c in classes:
            w.get_style_context().add_class(c)
        return w

    win = Gtk.Window(title="SHT40")
    win.set_default_size(800, 480)
    win.fullscreen()
    win.connect("destroy", Gtk.main_quit)
    win.connect("key-press-event",
                lambda w, e: w.destroy() if e.keyval in (Gdk.KEY_Escape, Gdk.KEY_q) else None)

    root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    for side in ("top", "bottom", "start", "end"):
        getattr(root, "set_margin_" + side)(16)
    win.add(root)

    header = Gtk.Box(spacing=12)
    header.pack_start(label("SHT40 via Cortex-M4", "title", xalign=0), False, False, 0)
    sim = label("SIMULATED DATA", "sim")
    header.pack_start(sim, False, False, 0)
    info = label("", "detail", xalign=1)
    header.pack_end(info, False, False, 0)
    root.pack_start(header, False, False, 0)

    cards = Gtk.Box(spacing=12, homogeneous=True)
    root.pack_start(cards, False, False, 0)
    widgets = {}
    for key, caption in (("temp", "Temperature"), ("rh", "Humidity")):
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.get_style_context().add_class("card")
        card.pack_start(label(caption, "caption"), False, False, 0)
        value = label("--", "value", key)
        card.pack_start(value, False, False, 0)
        detail = label(" ", "detail")
        card.pack_start(detail, False, False, 0)
        cards.pack_start(card, True, True, 0)
        widgets[key] = (value, detail)

    history = collections.deque(maxlen=HISTORY)
    graph = Gtk.DrawingArea()
    graph.get_style_context().add_class("card")

    def draw(area, cr):
        w, h = area.get_allocated_width(), area.get_allocated_height()
        cr.set_source_rgb(0x1b / 255, 0x27 / 255, 0x33 / 255)
        cr.paint()
        if len(history) < 2:
            return
        pad = 14
        for idx, color, span in ((0, (1.0, 0.62, 0.26), 2.0),
                                 (1, (0.31, 0.76, 0.97), 5.0)):
            vals = [p[idx] for p in history]
            lo, hi = min(vals), max(vals)
            if hi - lo < span:
                mid = (hi + lo) / 2
                lo, hi = mid - span / 2, mid + span / 2
            cr.set_source_rgb(*color)
            cr.set_line_width(2.5)
            step = (w - 2 * pad) / (max(len(vals), 60) - 1)
            x0 = w - pad - step * (len(vals) - 1)
            for i, v in enumerate(vals):
                x = x0 + i * step
                y = h - pad - (v - lo) / (hi - lo) * (h - 2 * pad)
                (cr.line_to if i else cr.move_to)(x, y)
            cr.stroke()

    graph.connect("draw", draw)
    root.pack_start(graph, True, True, 0)

    alert = label("", "alert")
    alert.set_line_wrap(True)
    alert.set_justify(Gtk.Justification.CENTER)
    root.pack_start(alert, False, False, 0)

    state = {"sample": None, "msg": None}

    def show_problem(msg):
        if msg == state["msg"]:
            return
        state["msg"] = msg
        for value, detail in widgets.values():
            value.set_text("--")
            detail.set_text(" ")
        alert.set_text(msg)
        alert.show()
        print(time.strftime("%H:%M:%S ") + msg, flush=True)

    def update():
        try:
            rec = reader.read()
        except ShmError as e:
            show_problem(str(e))
            return True
        sim.set_visible(rec["simulated"])
        info.set_text("I2C2 0x%02x   sample %u" % (rec["i2c_addr"], rec["sample"]))
        msg = problem(rec)
        if msg:
            show_problem(msg)
            return True
        if rec["sample"] == state["sample"] and state["msg"] is None:
            return True
        if state["msg"] is not None:
            print(time.strftime("%H:%M:%S ") + "Receiving readings", flush=True)
        state["msg"] = None
        if state["sample"] is not None and rec["sample"] < state["sample"]:
            history.clear()
        state["sample"] = rec["sample"]
        alert.hide()
        t, rh = rec["temp"], rec["rh"]
        history.append((t, rh))
        ts = [p[0] for p in history]
        rs = [p[1] for p in history]
        widgets["temp"][0].set_text("%.1f\u00b0C" % t)
        widgets["temp"][1].set_text("%.1f\u00b0F    min %.1f  max %.1f"
                                    % (t * 9 / 5 + 32, min(ts), max(ts)))
        widgets["rh"][0].set_text("%.1f%%" % rh)
        widgets["rh"][1].set_text("dew point %.1f\u00b0C    min %.1f  max %.1f"
                                  % (dew_point(t, rh), min(rs), max(rs)))
        graph.queue_draw()
        return True

    def capture():
        gw = win.get_window()
        pb = Gdk.pixbuf_get_from_window(gw, 0, 0, gw.get_width(), gw.get_height())
        pb.savev(screenshot, "png", [], [])
        win.destroy()
        return False

    win.show_all()
    sim.hide()
    alert.hide()
    update()
    GLib.timeout_add(int(POLL_S * 1000), update)
    if screenshot:
        GLib.timeout_add_seconds(15, capture)
    Gtk.main()
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("-c", "--console", action="store_true",
                      help="print readings to the terminal (default)")
    mode.add_argument("-g", "--gui", action="store_true",
                      help="open the window, waiting for the display server")
    mode.add_argument("-1", "--once", action="store_true",
                      help="print one reading and exit")
    ap.add_argument("--shm", default=SHM_PATH, help=argparse.SUPPRESS)
    ap.add_argument("--screenshot", help=argparse.SUPPRESS)
    args = ap.parse_args()

    reader = Reader(args.shm)
    try:
        if not args.gui:
            return run_console(reader, args.once)
        if sys.stdout.isatty():
            print("Opening the SHT40 window on the board display. "
                  "Press Ctrl+C to quit.", flush=True)
        deadline = time.monotonic() + 60
        while not find_display():
            if time.monotonic() > deadline:
                print("No X11 or Wayland display found.", file=sys.stderr)
                return 1
            time.sleep(1)
        gtk = load_gtk()
        if gtk is None:
            print("Cannot open a GTK window.", file=sys.stderr)
            return 1
        return run_gui(reader, gtk, args.screenshot)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
