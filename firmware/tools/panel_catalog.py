#!/usr/bin/env python3
"""Validate and list the hardware panel catalog.

The catalog under ``hardware/panels`` is the human-facing management record:
which panel is proven, which driver ICs and HUB75 pin roles it uses, and
which gateware preset, layout config and bitstream belong together.  The
executable source of truth remains ``gateware/colorlight.py`` (PANELS) and
``gateware/spwm_chips.py`` (CHIPS); this script checks that the catalog and
those tables do not drift apart.

It uses only ast + PyYAML, so it runs both on a host and inside the build
container:

    python3 tools/panel_catalog.py          # list + validate
    python3 tools/panel_catalog.py --check  # validation, for build.sh
"""
from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
PANEL_DIR = ROOT / "hardware" / "panels"
COLORLIGHT = ROOT / "gateware" / "colorlight.py"
SPWM_CHIPS = ROOT / "gateware" / "spwm_chips.py"

CHIP_ROW_DEFAULTS = {
    "row_a_src": 1,
    "row_b_src": 2,
    "row_c_src": 0,
    "row_inv": 0,
    "row_lck_w": 2,
    "row_bk_w": 4,
    "row_lck_dly": 1,
    "row_din": 0,
    "sweep_adv": 0,
    "vsync_align": 0,
    "row_slot": None,
}


def _literal(node, default=None):
    try:
        return ast.literal_eval(node)
    except Exception:
        return default


def load_panels():
    """Parse the literal PANELS dict without importing migen/litex."""
    tree = ast.parse(COLORLIGHT.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "PANELS":
                    return ast.literal_eval(node.value)
    raise SystemExit(f"PANELS assignment not found in {COLORLIGHT}")


def load_chip_tables():
    """Return {chip_name: keyword args} for every SpwmChip(...) table."""
    tree = ast.parse(SPWM_CHIPS.read_text(encoding="utf-8"))
    tables = {}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "SpwmChip"):
            continue
        kw = {}
        for keyword in node.keywords:
            if keyword.arg is not None:
                kw[keyword.arg] = _literal(keyword.value)
        name = kw.get("name")
        if isinstance(name, str):
            tables[name] = kw
    return tables


def chip_reg(regs, address):
    for entry in regs or []:
        if isinstance(entry, (tuple, list)):
            word = entry[0]
        else:
            word = entry
        if isinstance(word, int) and (word >> 8) == address:
            return word & 0xFF
    return None


def chip_timing(chip):
    """Return the values the SpwmChip constructor would derive, for the
    fields the catalog records."""
    regs = chip.get("regs") or []
    r03 = chip_reg(regs, 0x03)
    r04 = chip_reg(regs, 0x04)
    passes = None
    levels = None
    grey = None
    if chip.get("pwm_range_from_regs") and r03 is not None and r04 is not None:
        passes = (r03 & 0x7F) + 1
        levels = 4 * ((r04 & 0x7F) + 1) * passes
        grey = max(1, (levels - 1).bit_length())
    else:
        if chip.get("display_passes") is not None:
            passes = chip["display_passes"]
        if chip.get("grey_bits") is not None:
            grey = chip["grey_bits"]
    return {
        "display_passes": passes,
        "pwm_levels": levels,
        "grey_bits": grey,
        "sweep_adv": chip.get("sweep_adv", CHIP_ROW_DEFAULTS["sweep_adv"]),
        "vsync_align": chip.get("vsync_align", CHIP_ROW_DEFAULTS["vsync_align"]),
        "row_slot": chip.get("row_slot", CHIP_ROW_DEFAULTS["row_slot"]),
    }


def load_config(path):
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except Exception as exc:
        return {"__error__": f"{exc}"}
    return data if isinstance(data, dict) else {}


class Report:
    def __init__(self):
        self.errors = []
        self.warnings = []
        self.info = []

    def err(self, panel, msg):
        self.errors.append(f"{panel}: {msg}")

    def warn(self, panel, msg):
        self.warnings.append(f"{panel}: {msg}")

    def add_info(self, msg):
        self.info.append(msg)


def _config_paths(entry):
    layout = entry.get("layout") or {}
    out = []
    for key in ("proven_config", "example_config", "config"):
        value = layout.get(key)
        if value:
            out.append((key, value))
    return out


def _grid_expectation(entry, key):
    layout = entry.get("layout") or {}
    if key == "proven_config":
        return layout.get("proven_grid")
    if key == "example_config":
        return layout.get("example_grid")
    return layout.get("grid")


def validate_entry(entry, panels, chips, report):
    pid = entry.get("id")
    label = pid or "<missing id>"

    for field in ("id", "name", "status", "refresh_class", "nominal", "measured",
                  "scan", "rgb_groups", "output_stage", "column_driver",
                  "row_driver", "signals", "column_chain", "row_chain",
                  "gateware", "layout"):
        if field not in entry:
            report.err(label, f"missing required field {field!r}")

    if not pid:
        return
    if entry.get("status") not in ("bring_up", "proven", "retired"):
        report.err(label, f"status must be bring_up/proven/retired, got {entry.get('status')!r}")
    if entry.get("status") == "proven" and not entry.get("proven_on"):
        report.err(label, "status: proven requires proven_on")
    if entry.get("refresh_class") not in ("plain_hub75", "spwm"):
        report.err(label, "refresh_class must be plain_hub75 or spwm")
    if entry.get("output_stage") not in ("hub75", "icn1065"):
        report.err(label, "output_stage must be hub75 or icn1065")

    nominal = entry.get("nominal") or {}
    measured = entry.get("measured") or {}
    ncols, nrows = nominal.get("columns"), nominal.get("rows")
    mcols, mrows = measured.get("columns"), measured.get("rows")
    if not all(isinstance(v, int) and v > 0 for v in (ncols, nrows, mcols, mrows)):
        report.err(label, "nominal/measured must have positive integer columns and rows")
    elif (ncols, nrows) != (mcols, mrows):
        if not entry.get("geometry_note"):
            report.err(label, "nominal != measured but geometry_note is missing")
        else:
            report.add_info(
                f"{label}: nominal {ncols}x{nrows}, measured {mcols}x{mrows} "
                f"({entry['geometry_note']})"
            )

    scan, groups = entry.get("scan"), entry.get("rgb_groups")
    if not isinstance(scan, int) or scan <= 0:
        report.err(label, "scan must be a positive integer")
    if not isinstance(groups, int) or groups <= 0:
        report.err(label, "rgb_groups must be a positive integer")

    chain = entry.get("column_chain") or {}
    if not isinstance(chain.get("chain_columns"), int) or chain.get("chain_columns", 0) <= 0:
        report.err(label, "column_chain.chain_columns must be positive")
    else:
        total = chain.get("chain_columns")
        visible = chain.get("visible_columns")
        lead = chain.get("lead_unused", 0)
        tail = chain.get("tail_unused", 0)
        chips_n = chain.get("chips")
        chans = chain.get("channels_per_chip")
        if not all(isinstance(v, int) and v >= 0 for v in (visible, lead, tail)):
            report.err(label, "column_chain visible/lead/tail must be non-negative integers")
        elif visible + lead + tail != total:
            report.err(label, f"column_chain {visible}+{lead}+{tail} != chain_columns {total}")
        if isinstance(chips_n, int) and isinstance(chans, int) and chips_n * chans != total:
            report.err(label, f"column_chain {chips_n}x{chans} channels != chain_columns {total}")
        if visible != mcols:
            report.err(label, f"column_chain.visible_columns {visible} != measured.columns {mcols}")

    row_chain = entry.get("row_chain") or {}
    rtype = row_chain.get("type")
    if rtype == "serial_74hc595":
        if not isinstance(row_chain.get("bits"), int) or row_chain.get("bits", 0) < scan:
            report.err(label, f"row_chain.bits must be an integer >= scan ({scan})")
        if row_chain.get("scan_used") != scan:
            report.err(label, f"row_chain.scan_used {row_chain.get('scan_used')} != scan {scan}")
    elif rtype == "parallel_address":
        lines = row_chain.get("address_lines")
        if not isinstance(lines, int) or (1 << lines) < scan:
            report.err(label, f"row_chain.address_lines {lines} cannot address scan {scan}")
    else:
        report.err(label, f"row_chain.type must be serial_74hc595 or parallel_address, got {rtype!r}")

    gw = entry.get("gateware") or {}
    preset_name = gw.get("preset")
    if preset_name not in panels:
        report.err(label, f"gateware.preset {preset_name!r} is not in colorlight.PANELS")
        return
    preset = panels[preset_name]

    expected_stage = "icn1065" if preset.get("driver") == "icn1065" else "hub75"
    if entry.get("output_stage") != expected_stage:
        report.err(label, f"output_stage {entry.get('output_stage')!r} but preset uses {expected_stage!r}")
    if entry.get("refresh_class") == "spwm" and expected_stage != "icn1065":
        report.err(label, "refresh_class spwm requires an icn1065 preset")
    if entry.get("refresh_class") == "plain_hub75" and expected_stage != "hub75":
        report.err(label, "refresh_class plain_hub75 requires a hub75 preset")

    if preset.get("columns") != chain.get("chain_columns"):
        report.err(label, f"preset columns {preset.get('columns')} != chain_columns {chain.get('chain_columns')}")
    if preset.get("rows") != mrows:
        report.err(label, f"preset rows {preset.get('rows')} != measured.rows {mrows}")
    if preset.get("scan") != scan:
        report.err(label, f"preset scan {preset.get('scan')} != catalog scan {scan}")
    if preset.get("groups", 2) != groups:
        report.err(label, f"preset groups {preset.get('groups', 2)} != rgb_groups {groups}")
    p_visible = preset.get("visible_columns", preset.get("columns"))
    if p_visible != mcols:
        report.err(label, f"preset visible_columns {p_visible} != measured.columns {mcols}")
    p_lead = preset.get("chain_lead", 0)
    if p_lead != chain.get("lead_unused", 0):
        report.err(label, f"preset chain_lead {p_lead} != lead_unused {chain.get('lead_unused', 0)}")
    p_module_w = preset.get("module_w", p_visible)
    if p_module_w != mcols:
        report.err(label, f"preset module_w {p_module_w} != measured.columns {mcols}")

    chip_table = gw.get("chip_table")
    if expected_stage == "icn1065":
        p_chip = preset.get("chip", "icnd1065")
        if chip_table not in chips:
            report.err(label, f"chip_table {chip_table!r} is not a SpwmChip table")
        elif chip_table != p_chip:
            report.err(label, f"preset chip {p_chip!r} != chip_table {chip_table!r}")
        else:
            chip = chips[chip_table]
            row = entry.get("signals", {}).get("row_serial") or {}
            row_map = {
                "a_src": "row_a_src", "b_src": "row_b_src", "c_src": "row_c_src",
                "inv": "row_inv", "lck_dly": "row_lck_dly", "lck_w": "row_lck_w",
                "bk_w": "row_bk_w", "din_row": "row_din",
            }
            for cat_key, chip_key in row_map.items():
                if cat_key not in row:
                    report.err(label, f"signals.row_serial missing {cat_key}")
                    continue
                expected = chip.get(chip_key, CHIP_ROW_DEFAULTS.get(chip_key))
                if expected is not None and row[cat_key] != expected:
                    report.err(label, f"row_serial.{cat_key} {row[cat_key]} != {chip_key} {expected}")
            timing = chip_timing(chip)
            for timing_key, chip_key in (
                ("display_passes", "display_passes"),
                ("grey_bits", "grey_bits"),
                ("sweep_adv", "sweep_adv"),
                ("vsync_align", "vsync_align"),
                ("row_slot", "row_slot"),
            ):
                if timing_key not in gw:
                    report.err(label, f"gateware.{timing_key} missing for S-PWM panel")
                elif timing.get(chip_key) is not None and gw[timing_key] != timing[chip_key]:
                    report.err(label, f"gateware.{timing_key} {gw[timing_key]} != chip {chip_key} {timing[chip_key]}")
            clk_div = preset.get("clk_div")
            if "clk_div" in gw and clk_div is not None and gw["clk_div"] != clk_div:
                report.err(label, f"gateware.clk_div {gw['clk_div']} != preset clk_div {clk_div}")
            driver_part = (entry.get("column_driver") or {}).get("part", "")
            if driver_part.lower() != chip_table.lower():
                report.err(label, f"column_driver.part {driver_part!r} != chip_table {chip_table!r}")
    else:
        if chip_table is not None:
            report.err(label, "hub75 output stage must have chip_table: null")
        if preset.get("driver") not in (None, "hub75"):
            report.err(label, f"hub75 preset has unexpected driver {preset.get('driver')!r}")

    # Every layout config must describe the same panel and, for S-PWM, the
    # same chip table.  The 1x1 vs 2x1 difference is only the J* layout.
    layout = entry.get("layout") or {}
    color = gw.get("color_order")
    if not isinstance(color, str) or color not in ("RGB", "RBG", "GRB", "GBR", "BRG", "BGR"):
        report.err(label, "gateware.color_order must be one of the six RGB orders")
    for key, rel in _config_paths(entry):
        path = ROOT / rel
        data = load_config(path)
        if data is None:
            report.err(label, f"layout.{key} {rel} does not exist")
            continue
        if "__error__" in data:
            report.err(label, f"layout.{key} {rel} is not valid YAML: {data['__error__']}")
            continue
        if data.get("panel_width") != mcols or data.get("panel_height") != mrows:
            report.err(label, f"{rel}: panel_width/height {data.get('panel_width')}x{data.get('panel_height')} != {mcols}x{mrows}")
        if data.get("rgb_order") != color:
            report.err(label, f"{rel}: rgb_order {data.get('rgb_order')!r} != gateware.color_order {color!r}")
        if expected_stage == "icn1065":
            if data.get("drive") != chip_table:
                report.err(label, f"{rel}: drive {data.get('drive')!r} != chip_table {chip_table!r}")
        elif data.get("drive") not in (None, ""):
            report.err(label, f"{rel}: plain-HUB75 config must not set drive (got {data.get('drive')!r})")
        expected_grid = _grid_expectation(entry, key)
        if expected_grid and data.get("grid") != expected_grid:
            report.err(label, f"{rel}: grid {data.get('grid')!r} != expected {expected_grid!r}")

    # The bitstream is a build artifact; a proven row must have it on disk.
    bitstream = layout.get("bitstream")
    if not bitstream:
        report.err(label, "layout.bitstream is required")
    elif not (ROOT / bitstream).is_file():
        report.err(label, f"bitstream {bitstream} does not exist in the firmware tree")

    # Driver-chip references on the non-S-PWM side are informative, but the
    # row-driver chain counts must agree with row_chain when both are given.
    rd = entry.get("row_driver") or {}
    if "chips" in rd and rtype == "serial_74hc595":
        if rd.get("chips") != row_chain.get("chips"):
            report.err(label, f"row_driver.chips {rd.get('chips')} != row_chain.chips {row_chain.get('chips')}")
    if "outputs" in rd and rtype == "serial_74hc595":
        if rd.get("outputs") != row_chain.get("bits"):
            report.err(label, f"row_driver.outputs {rd.get('outputs')} != row_chain.bits {row_chain.get('bits')}")
    if "used" in rd and rtype == "serial_74hc595":
        if rd.get("used") != row_chain.get("scan_used"):
            report.err(label, f"row_driver.used {rd.get('used')} != row_chain.scan_used {row_chain.get('scan_used')}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true",
                        help="validate and exit non-zero on errors (used by build.sh)")
    args = parser.parse_args()

    panels = load_panels()
    chips = load_chip_tables()
    files = sorted(p for p in PANEL_DIR.glob("*.yml") if not p.name.startswith("_"))
    if not files:
        print(f"No panel records found in {PANEL_DIR}", file=sys.stderr)
        return 2

    report = Report()
    entries = []
    seen = set()
    for path in files:
        entry = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(entry, dict):
            report.err(path.name, "top-level YAML must be a mapping")
            continue
        pid = entry.get("id")
        if pid in seen:
            report.err(path.name, f"duplicate id {pid!r}")
        seen.add(pid)
        if path.stem != pid:
            report.err(path.name, f"filename stem {path.stem!r} != id {pid!r}")
        entries.append(entry)
        validate_entry(entry, panels, chips, report)

    print(f"{'ID':34} {'STATUS':9} {'CLASS':11} {'NOMINAL':9} {'MEASURED':9} {'SCAN':4} {'GRP':3} {'STAGE':7} {'PRESET':22} BITSTREAM")
    print("-" * 150)
    for e in entries:
        g = e.get("gateware") or {}
        n = e.get("nominal") or {}
        m = e.get("measured") or {}
        lay = e.get("layout") or {}
        print(f"{str(e.get('id')):34} {str(e.get('status')):9} "
              f"{str(e.get('refresh_class')):11} "
              f"{str(n.get('columns'))+'x'+str(n.get('rows')):9} "
              f"{str(m.get('columns'))+'x'+str(m.get('rows')):9} "
              f"{str(e.get('scan')):4} {str(e.get('rgb_groups')):3} "
              f"{str(e.get('output_stage')):7} {str(g.get('preset')):22} "
              f"{lay.get('bitstream')}")
    print()
    for line in report.info:
        print("INFO:", line)
    for line in report.warnings:
        print("WARN:", line)
    for line in report.errors:
        print("ERROR:", line)
    if report.errors:
        print(f"FAILED: {len(report.errors)} error(s)")
        return 1
    print(f"OK: {len(entries)} panel record(s) validated "
          f"({len(panels)} presets, {len(chips)} S-PWM chip tables available)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
