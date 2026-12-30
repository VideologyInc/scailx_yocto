#!/usr/bin/env python3

"""
File:   viscaget_ctl.py

A v4l2-ctl-like wrapper around the `viscaget` C binary for Scailx zoomblock
(VISCA) cameras, so the portal can read and write VISCA controls the same way it
uses vvget_ctl.py for the Vivante-ISP imx sensors. Provides --list-ctrls /
--get-ctrl / --set-ctrl that shell out to viscaget.

Usage:
    viscaget_ctl.py --list-ctrls
    viscaget_ctl.py --list-ctrls --json      # portal Control[] JSON (see below)
    viscaget_ctl.py --get-ctrl gain
    viscaget_ctl.py --get-ctrl gain,wb_mode,zoom_pos
    viscaget_ctl.py --get-ctrl wb_mode,gain --json   # partial read, same shape
    viscaget_ctl.py --set-ctrl ir=night
    viscaget_ctl.py --set-ctrl ae_mode=manual,gain=6,shutter=0x07
    # persist to the camera's power-on slot after setting
    viscaget_ctl.py --set-ctrl chroma=8 --persist
    viscaget_ctl.py -d /dev/links/lvds2mipi_1 --get-ctrl zoom_pos

Notes:
    * viscaget handles mode-gating itself: setting gain/shutter/iris forces
      ae_mode=manual first; rgain/bgain force wb_mode=manual. You do NOT need to
      set those toggles yourself (unlike vvget_ctl.py).
    * --set-ctrl writes are RAM-only and lost on reboot unless --persist is given
      (which runs `viscaget save`). This mirrors vvget_ctl.py's --save-default.
    * Values may be decimal or hex (0x..). Enum controls take names (e.g.
      ir=night, wb_mode=indoor); see --list-ctrls.
    * --json emits the Scailx portal's Control[] shape (same as vvget_ctl.py), one
      object per control in PORTAL_CONTROLS, each with its live value:
        {"control": label, "id": name, "minimum", "maximum", "step", "default",
         "unit", "value", "access", "menu"?, "needs"?}
      Numeric controls carry minimum..maximum; enum controls carry a `menu` of
      choice names (value is the selected name) with a 0..len-1 index range.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys


def _find_binary():
    """Locate the viscaget binary: PATH, then alongside this script, then /usr/bin."""
    here = os.path.dirname(os.path.abspath(__file__))
    for cand in (shutil.which("viscaget"),
                 os.path.join(here, "viscaget"),
                 os.path.join(here, "..", "c", "viscaget"),
                 "/usr/bin/viscaget"):
        if cand and os.path.exists(cand):
            return cand
    return "viscaget"  # last resort; will error if truly missing


BIN = _find_binary()


def _run(args, device=None):
    cmd = [BIN]
    if device:
        cmd += ["-d", device]
    cmd += args
    return subprocess.run(cmd, capture_output=True, text=True)


_NEEDS_RE = re.compile(r"\[needs\s+(\w+)=(\S+)\]")


def _parse_list_line(line):
    """Parse one `viscaget -l` line into a portal Control[] entry.

    Line shape:  "  name  [rw] values   [needs x=y]"
    where `values` is one of: "lo..hi" (int range), "a/b/c" (enum menu),
    "(action)" (write-only action) or empty (read-only). Carries the range /
    enum choices into JSON so the portal can build sliders and dropdowns.
    """
    # "  name  [rw] rest"
    name = line.split()[0]
    rw = line.split("[", 1)[1].split("]", 1)[0] if "[" in line else "rw"
    rest = line.split("]", 1)[1].strip() if "]" in line else ""

    item = {"name": name, "access": rw}

    # pull the mode-gating precondition off the end, if any
    m = _NEEDS_RE.search(rest)
    if m:
        item["needs"] = {"control": m.group(1), "value": m.group(2)}
        rest = rest[:m.start()].strip()

    if rest == "(action)":
        item["action"] = True
    elif ".." in rest:
        lo, hi = rest.split("..", 1)
        item["minimum"] = int(lo)
        item["maximum"] = int(hi)
    elif rest:
        item["menu"] = rest.split("/")

    return item


# Controls surfaced to the Scailx portal's camera-settings panel, in display
# order, as (viscaget feature name, human label). This is the VISCA analog of
# vvget_ctl.py's CONTROLS table: a curated subset of the full feature set (the
# portal has no use for raw actions like power_reset/save or the read-only
# camera_info), so the panel shows only the adjustable image controls.
PORTAL_CONTROLS = [
    ("zoom_pos",  "Zoom"),
    ("focus_pos", "Focus"),
    ("focus_mode", "Focus Mode"),
    ("ae_mode",   "Exposure Mode"),
    ("shutter",   "Shutter"),
    ("iris",     "Iris"),
    ("gain",      "Gain"),
    ("bright",  "Brightness"),
    ("expcomp",   "Exposure Compensation"),
    ("ae_level",  "Exposure Level"),
    ("wb_mode",   "White Balance"),
    ("rgain",     "Red Gain"),
    ("bgain",     "Blue Gain"),
    ("chroma",    "Chroma"),
    ("aperture",  "Sharpness"),
    ("gamma",     "Gamma"),
    ("wdr",       "Wide Dynamic Range"),
    ("dnr",       "Noise Reduction"),
    ("mirror",    "Mirror"),
    ("flip",      "Flip"),
    ("ir",        "Day / Night (IR)"),
]
_LABEL_BY_NAME = dict(PORTAL_CONTROLS)


def _list_meta(device):
    """Parse `viscaget -l` once into {name: Control-metadata} (range/menu/needs)."""
    r = _run(["-l"], device)
    meta = {}
    for line in r.stdout.splitlines():
        if line.strip():
            item = _parse_list_line(line.strip())
            meta[item["name"]] = item
    return meta


def _read_value(device, name, is_enum):
    """Read one feature's current value via `viscaget <name>` ("name : value").

    viscaget prints enums as their menu NAME (e.g. "night", "on"; or "0xNN" if
    the code is unrecognised) and numeric features as "0xNN (decimal...)". Enum
    values come back as the string (so they match the menu); numeric values as
    the raw integer. Returns None if the read failed or didn't decode.
    """
    r = _run([name], device)
    if r.returncode:
        return None
    lines = [ln for ln in r.stdout.splitlines() if ":" in ln]
    if not lines:
        return None
    raw = lines[-1].split(":", 1)[1].strip()
    if not raw:
        return None
    token = raw.split()[0]
    if is_enum:
        return token  # the menu name (or "0xNN" for an unmapped code)
    try:
        return int(token, 0)  # "0x1000" -> 4096, "6" -> 6
    except ValueError:
        m = re.search(r"\((\d+)", raw)  # fall back to the "(decimal...)" hint
        return int(m.group(1)) if m else None


def _is_int_menu(menu):
    """True if every menu choice is a plain integer (iris/bright step tables).

    Such a feature is a numeric stepped control, not a true enum: viscaget lists
    it as a slash-menu (it's S_TABLE), but its choices ARE the values (e.g.
    0/5/6/.../17), so the portal renders a discrete slider over those numbers
    rather than a name dropdown. Decimals (gamma's 0.45) are NOT integer menus.
    """
    return bool(menu) and all(re.fullmatch(r"\d+", m) for m in menu)


def _to_control(meta, label, value):
    """Shape one feature into the portal's Control[] entry (mirrors vvget_ctl.py).

    Numeric features carry their decimal min..max; enum features carry a `menu`
    of choice names (value is the selected name) with a 0..len-1 index range so
    the frontend can build a dropdown. An integer-valued menu (iris/bright) keeps
    its `menu` as the slider's discrete stops but carries the real numeric
    min..max and a numeric value. `needs` carries viscaget's mode-gating
    precondition through for the frontend (writes auto-apply it regardless).
    """
    item = {
        "control": label,
        "id": meta["name"],
        "minimum": meta.get("minimum", 0),
        "maximum": meta.get("maximum", 0),
        "step": 1,
        "default": meta.get("minimum", 0),
        "unit": "",
        "value": value,
        "access": meta.get("access", "rw"),
    }
    if "menu" in meta:
        menu = meta["menu"]
        item["menu"] = menu
        if _is_int_menu(menu):
            nums = [int(m) for m in menu]
            item["minimum"] = min(nums)
            item["maximum"] = max(nums)
            item["default"] = nums[0]
        else:
            item["minimum"] = 0
            item["maximum"] = len(menu) - 1
            item["default"] = menu[0]
    if "needs" in meta:
        item["needs"] = meta["needs"]
    return item


def _controls_json(device, names):
    """Build Control[] entries (value + range/menu) for `names`, portal order."""
    meta_by_name = _list_meta(device)
    items = []
    for name in names:
        meta = meta_by_name.get(name)
        if not meta:
            continue
        # Integer menus (iris/bright) decode as numbers, not enum names, so read
        # them numerically even though viscaget lists them as a slash-menu.
        is_enum = "menu" in meta and not _is_int_menu(meta["menu"])
        value = _read_value(device, name, is_enum)
        items.append(_to_control(meta, _LABEL_BY_NAME.get(name, name), value))
    return items


def list_ctrls(device, as_json):
    if as_json:
        # Emit the portal's Control[] shape for the curated control set, each with
        # its live value — the same JSON the portal consumes from vvget_ctl.py.
        names = [name for name, _ in PORTAL_CONTROLS]
        print(json.dumps(_controls_json(device, names), indent=2))
        return 0
    sys.stdout.write(_run(["-l"], device).stdout)
    return 0


def get_ctrls(device, names, as_json=False):
    requested = [n.strip() for n in names.split(",") if n.strip()]
    if as_json:
        # Partial read in the same Control[] shape as --list-ctrls, for the
        # frontend's fast refresh of just the controls a mode toggle changed.
        print(json.dumps(_controls_json(device, requested), indent=2))
        return 0
    rc = 0
    for name in requested:
        r = _run([name], device)
        sys.stdout.write(r.stdout)
        if r.returncode:
            sys.stderr.write(r.stderr)
            rc = r.returncode
    return rc


def set_ctrls(device, pairs, persist):
    rc = 0
    for pair in pairs.split(","):
        pair = pair.strip()
        if not pair:
            continue
        if "=" not in pair:
            sys.stderr.write(f"error: bad --set-ctrl item '{pair}' (want name=value)\n")
            rc = 2
            continue
        name, value = pair.split("=", 1)
        r = _run([name.strip(), value.strip()], device)
        if r.returncode:
            sys.stderr.write(r.stderr)
            rc = r.returncode
    if persist and rc == 0:
        r = _run(["save"], device)
        rc = r.returncode
    return rc


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-d", "--device", help="LVDS device path (passed to viscaget -d)")
    p.add_argument("--list-ctrls", action="store_true")
    p.add_argument("--json", action="store_true",
                   help="emit the portal Control[] shape (for --list-ctrls / --get-ctrl)")
    p.add_argument("--get-ctrl", metavar="NAME[,NAME...]")
    p.add_argument("--set-ctrl", metavar="NAME=VAL[,NAME=VAL...]")
    p.add_argument("--persist", action="store_true",
                   help="run `viscaget save` after --set-ctrl so changes survive reboot")
    args = p.parse_args(argv)

    if args.list_ctrls:
        return list_ctrls(args.device, args.json)
    if args.set_ctrl:
        rc = set_ctrls(args.device, args.set_ctrl, args.persist)
        if args.get_ctrl:
            rc = get_ctrls(args.device, args.get_ctrl, args.json) or rc
        return rc
    if args.get_ctrl:
        return get_ctrls(args.device, args.get_ctrl, args.json)

    p.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
