# Hardware catalog

This directory is the **management record** for LED panels and their driver
signals: what has actually been proven on glass, which column/row driver ICs
it uses, how the HUB75 pins are wired, and which gateware preset, layout
config, bitstream and firmware go together.

> **It is not the only source of truth.** The executable hardware definitions
> are `gateware/colorlight.py` (`PANELS`), `gateware/spwm_chips.py` (`CHIPS`),
> and the layout configs under `custom/example/configs/`. This catalog is
> validated against those tables by `tools/panel_catalog.py`, so a drift is
> reported instead of silently becoming a wrong bitstream.
>
> `docs/PANELS.md` remains the long-form bring-up record and chip-family
> explanation. The two output stages ("families") are explained there in
> detail.

## Layout

```
hardware/
  README.md
  panels/
    _template.yml                  copy this for a new panel
    p2.5-128x64-icn2037bp.yml      proven plain-HUB75 128x64
    p2.5-172x86-dp3265s.yml        proven S-PWM high-refresh (nominal 172, measured 175)
tools/panel_catalog.py             list + validate the catalog
```

Run the validator:

```bash
./build.sh panel-catalog
# or, on a host with PyYAML:
python3 tools/panel_catalog.py --check
```

The tool prints a table and exits non-zero if a catalog field disagrees with
the gateware preset, chip table, layout config, or missing bitstream.

## Currently proven 5A-75E panels

| Id | Nominal (supplier) | Measured on glass | Scan | Groups | Stage | Column driver | Row driver | Preset | Bitstream |
|---|---|---|---|---|---|---|---|---|---|
| `p2.5-128x64-icn2037bp` | 128x64 | 128x64 | 1/32 | 2 | `hub75` (plain / 普刷) | ICN2037BP shift-register | ICN2012 binary decoder | `128x64` | `bitstreams/128x64.bit` |
| `p2.5-172x86-dp3265s` | 172x86 | **175x86** | 1/43 | 2 | `icn1065` (S-PWM / 高刷) | DP3265S 16-channel S-PWM | ICND2018AP 74HC595 PMOS | `175x86-dp3265s` | `bitstreams/175x86-dp3265s.bit` |

`p2.5-128x64-icn2037bp` was the earlier plain-HUB75 bench pair: 2x1 layout,
`rgb_order: GBR`, 8 column chips per chain, 32-row address, six outputs. Its
single-panel 1x1 example is
`custom/example/configs/p2.5-128x64-icn2037bp.yml`; the proven pair is
`custom/bench-2x1.yml`.

`p2.5-172x86-dp3265s` is the current high-refresh card. The supplier's label
says 172x86; **this unit's visible glass is 175x86** (chain columns 1..175).
The first 174-column build left chain column 175 dark at the right edge; that
is why the catalog records both nominal and measured values. The bitstream
and config drive the measured 175 columns. If another unit really has 172
columns, make a new preset with `visible_columns: 172` and re-test — do not
reuse this bitstream blindly.

### Important: the two panels use different firmware output counts

- Current high-refresh build: `hub75.rs` has `OUTPUTS = 1`; bitstream uses
  `--outputs 1`; catalog `outputs: 1`.
- The old plain 128x64 bench pair: `OUTPUTS = 6`; bitstream uses
  `--outputs 6`; catalog `outputs: 6`.
- `build.sh` refuses to build firmware whose constant disagrees with
  `--outputs`. When switching between the two panels, change the source
  constant as well as the command-line value. The catalog records which value
  belongs to each panel.

## Signal map: why the two families are not interchangeable

The HUB75 connector is the same physical connector, but the pins mean
different things once the S-PWM output stage is selected.

| Panel | Output stage | A / B / C / D / E | CLK | LAT | OE | RGB pins |
|---|---|---|---|---|---|---|
| 128x64 plain | `hub75` | **row address bits 0..4** (1/32 scan; D/E are real address bits) | column shift clock | column latch | output enable | R1/G1/B1 = group 0; R2/G2/B2 = group 1 |
| 175x86 high-refresh | `icn1065` | **A = `~BK` (DCLK), B = `LCK` (RCLK), C = `DIN` (SDI), D/E low** | panel shift clock (DP3265S DCLK) | DP3265S DATA_LATCH/LE and prefix pulses | ROW pulse to DP3265S (advances internal scan counter) | S-PWM data words for the two groups |

For the high-refresh panel the row chain is **six** ICND2018AP parts (48
outputs, 43 used), not an address decoder. The mapping is stored in the
`dp3265s` chip table (`row_a_src=2`, `row_b_src=1`, `row_c_src=0`,
`row_inv=1`, `row_lck_dly=2`, row slot 64, `sweep_adv=0`, `vsync_align=1`) and
mirrored in the panel YAML `signals.row_serial`; the validator compares the
two. A new S-PWM row wiring must change both the chip table and the catalog
entry.

## Add a new panel

1. **Read the module.** Record the vendor/label resolution, the driver IC part
   numbers (column and row), the scan count, RGB groups, column-chain chip
   count/channels, visible columns, and row-chain outputs. Use a left-edge
   ruler and the rightmost column/white border to settle the **measured**
   columns; never trust the label when the glass disagrees.
2. **Pick the output stage.**
   - Shift-register/bit-plane panel (ICN2037, MBI5124, ...): plain `hub75`
     stage; HUB75 A-E are row address lines (or the module's decoder input).
   - S-PWM panel (DP3265S, DP3264S, ICND1065L, ...): `icn1065` stage; add or
     extend the `SpwmChip` table in `gateware/spwm_chips.py` (register table,
     scan, row mapping, sweep/vsync timing). The row pins are protocol pins,
     not always an address.
3. **Add the gateware preset** in `gateware/colorlight.py` `PANELS`, with
   `columns` = full column chain, `visible_columns` = measured glass,
   `chain_lead` = unused channels at the start, `rows`, `scan`, `groups`, and
   the driver/chip name.
4. **Add a layout config** under `custom/example/configs/` (or `custom/` for
   your site) with `panel_width`/`panel_height`, `J*`, `mode`, `rgb_order`, and
   for S-PWM `drive: <chip_table>`. Bake it with `--default-config` when
   flashing.
5. **Add the catalog YAML** from `panels/_template.yml`: set `status: bring_up`
   until it is tested, record nominal vs measured, signals, chain counts,
   preset, config, bitstream and outputs. Run
   `./build.sh panel-catalog`.
6. **Build and test on glass** — color bars, white-border ruler, top/bottom
   group split, uniform grey; then flash and power-cycle test. Mark
   `status: proven`, fill `proven_on`, and update `docs/PANELS.md` and this
   table.
7. **Keep the signal map honest.** If the driver IC protocol or row mapping
   differs, add the fields to the chip table and the panel YAML; add the entry
   to the signal table above. The catalog validator is intentionally strict
   about preset geometry, config dimensions, row serial values, chip timing
   and bitstream/config existence.

Current high-refresh build commands (the source tree is in this mode):

```bash
EXP_PIPELINE=1 EXP_TRIPLE=1 ./build.sh --panel 175x86-dp3265s --outputs 1 --no-compress bitstream
./build.sh --panel 175x86-dp3265s --outputs 1 \
    --default-config custom/example/configs/p2.5-175x86-dp3265s.yml firmware
```

For the old plain panel the `hub75.rs` `OUTPUTS` constant must be `6` before
building with `--outputs 6`; `build.sh` enforces the match.

See also: `docs/PANELS.md` (full panel records), `docs/FLASHING.md` (bitstream
and firmware offsets), `gateware/spwm_chips.py`, `gateware/colorlight.py`.
