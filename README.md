<p align="center">
  <img src="docs/design-2d.png" alt="Impasto – design view of a glasses front with a wave pattern" width="100%">
</p>

# Impasto

**Add one non-planar decoration layer to an already sliced Bambu Studio print – in the browser.**

You keep slicing in Bambu Studio. This app takes the finished `.gcode` or `.gcode.3mf`, works out
the surface of the part, lets you draw decoration on it (outlines, patterns, text, images, SVG)
and writes a merged `.gcode.3mf` back with a single extra non-planar pass before the end G-code.
The nozzle follows the real surface while it prints the decoration – over the rim of a lens, along
a curved housing, across a tapered front.

The example part in the screenshots is a compostable eyewear front from
[augenrahmen.de](https://augenrahmen.de) (100 % PHA, printed in Berlin) – see
[Made with augenrahmen](#made-with-augenrahmen).

> **Self-hosted or hosted.** This repository is the complete app – start it locally (see
> [Quick start](#quick-start)) or on a machine in your own network. A hosted instance with free
> accounts runs at [augenrahmen.de/impasto](https://augenrahmen.de/impasto/) (download only, no
> printer connection). The printer connection (FTPS/MQTT, AMS) is designed for a Bambu printer in
> LAN mode and needs to reach it directly, so it exists only in a local installation.

<p align="center">
  <img src="docs/print-preview-3d.png" alt="3D preview of the generated toolpath with the print head" width="100%">
</p>

## The name

*Impasto* is the painter's term for paint laid on so thickly that the brushstroke stands up from
the canvas. That is what this tool adds to a print: a raised pass of its own – one bead of
filament wide, in up to four colours – on a surface that is already finished. It decorates and
labels the surface; it does not plan the print.

## Why

Full non-planar slicing (PancakeSlicer / Orca) put the whole print into a different engine and the
result did not meet the print quality of Bambu Studio. This tool takes the opposite route: the
model is sliced perfectly normally, and only the last decorative pass is generated non-planar.
The original G-code stays untouched; the new block is inserted right before the printer's end
G-code.

## Not the only non-planar route

Non-planar printing has more than one answer, and this is not the only solution for it. Full
non-planar slicers – PancakeSlicer, Orca-based forks – go deeper: they take the model, plan the
toolpaths themselves and can lay whole layers along a curved surface. This tool does not. It takes
a print that is already sliced and adds one pass on top of it.

What it does with the technique is different in kind: it uses non-planar motion to **design and
label a surface – visually and structurally**. A raised line, a pattern, a photo, a word, in up to
four colours, exactly where you put it. The result is relief you can see and feel, not a different
toolpath for the part.

So the two do not replace each other, and neither is the better one in general. A full non-planar
slicer decides how the whole part is printed and can curve a surface; it cannot take your finished
Bambu slice, read the surface out of it and put a multi-colour pattern on the front of it. That is
the one thing this tool is built for.

## Features

- **Surface analysis from above** – height map of the topmost toolpaths on a 0.1 mm grid, angle
  from the smoothed height, nozzle radius, edge inset, minimum height and minimum area. Surfaces
  can be included and excluded with a click.
- **Elements**: contour, height lines, patterns (lines, grid, waves, zigzag, curls, circles,
  spiral, dots, diamonds, cells), freehand drawing, images (PNG/JPG, k-means colour separation), text
  and SVG. Move, scale, rotate, recolour; crop and tile images and text.
- **Height lines** – iso lines at a Z step, like a topographic map of the part: close together on
  steep places, wide apart on flat ones. The same element can instead (or as well) draw *slope
  lines* along the height gradient, 90° to the iso lines, running up and down the hill and making
  the gradients visible. Slope lines are evenly spaced streamlines (Jobard & Lefer): each one is
  traced from the foot of the hill upwards until the hill flattens, the usable surface (minus the
  margin) ends, the maximum length is used up or it comes within half a spacing of another line;
  new lines start one spacing beside the existing ones, so the gaps fill evenly. Both come from
  the smoothed height (σ), stay on the usable surface and print like every other element. All levels are extracted in a single pass over the
  grid, so the step slider stays live; if a step asks for too many lines they are thinned out to
  every n-th height instead of hanging the UI.

<p align="center">
  <img src="docs/height-lines.png" alt="Height lines at a 0.4 mm Z step on a glasses front" width="49%">
  <img src="docs/slope-lines.png" alt="Slope lines along the height gradient on the same part" width="49%">
</p>
- **Cell pattern** – organic cells (jittered Voronoi on a hex lattice, `irregular` 0 % = honeycomb,
  100 % = leather / pebbles) with a gap between the cells and rounded corners; a cell takes only the
  rounding that fits, so small cells turn into round pebbles instead of vanishing. Fill: outline,
  *rings* (the cell fills from the rim inwards as **one** continuous spiral, so a solid colour patch
  costs one path and hardly any retracts) or hatch. *Whole cells only* drops cells the edge of the
  surface would cut. Shape seed for a reproducible layout.
- **Random colours, for every element** – scatter cells, strokes, objects, pieces or *sections*
  over up to four AMS filaments with a seed: per cell (outline and fill keep one colour), per
  stroke/line, per piece on the surface, or in sections of about *n* mm along every line (a single
  continuous scribble turns colourful, neighbouring sections never share a colour). *Share* keeps
  the rest in the element colour – one base colour with a few coloured cells. The printer still
  changes colour as little as possible: all sections of a colour are printed in one batch, a colour
  only comes back where an overlap with another element forces it.

<p align="center">
  <img src="docs/cells-random.png" alt="Cell pattern with ring fill, 40 % of the cells in random AMS colours" width="100%">
</p>

- **Order is the stack** – the element list is the stacking order. Where two elements overlap, the
  lower one is printed first; everything that does not overlap is free, so all elements of a colour
  are planned as one chain and a colour only comes back when an overlap needs it. Every line is
  placed on what is really below it at print time, including partial overlaps, crossings within an
  element and loops of a single stroke: `z = max(surface + offset, line below + bead)`.
- **Uphill printing** – each section between two travels is printed so the nozzle climbs the
  surface instead of pushing material down. Strokes are split at crests (zigzag hysteresis, 3-point
  median against layer steps); threshold `0` splits every wave. Stats show the uphill share, the
  number of cuts and the descent that is left. Closed outlines start at their lowest point, so the
  cuts sit on real turns; a short, steep stub at a stroke end is printed on its own, uphill.
- **Short travels** – all sections of a colour are ordered as one chain so that the nozzle leaves a
  section where the next one starts. Every gap is a retract, a hop and a prime (that is where the
  oozing shows), so a section may also be printed the other way round when that saves more travel
  than the downhill costs: `dir_travel_weight` says how many millimetres of travel one millimetre of
  downhill is worth (`0` = shortest ways only, default `10`, `20` ≈ uphill only). The order comes from
  nearest-neighbour seeds, 2-opt/Or-opt and a few double-bridge kicks with a fixed seed (groups of
  up to 9 sections are solved exactly), so the same design always gives the same G-code.
- **Less oozing at the gaps** – a retract wipes back along the line just printed (Bambu's
  `wipe_distance`, retracting while it moves), optional coasting stops the feed shortly before a
  line that ends in a retract, travels up to `short_travel` stay down without a retract, and the hop
  over already printed lines is only `hop_bead`.
- **Speed that fits the bead** – each segment is capped by the filament's volumetric limit at the
  real gap under the nozzle (a thick bead on a slope needs more material) and slows down in tight
  curves (`curve_radius`, `curve_min`).
- **Warp allowance** – a warped part sits higher than the G-code says. `warp_ends` lifts the nozzle
  towards the ends of each part (square of the distance from the middle along its long axis),
  `warp_edge` right at the outline; measure the gap after a print and enter it.
- **Touch-off (experimental)** – instead of guessing the warp, the nozzle touches the real part.
  The A1/A1 mini sense nozzle contact with the eddy-current force sensor in the toolhead; Bambu's
  own start G-code taps the plate with `G380 S3` at 140 °C. The layer is printed in cells
  (`probe_region`, default 40 mm), each cell starts with a guarded `G380 S3` move down to a flat,
  solid spot near its middle, and `G92 Z<planned surface>` re-zeroes Z there – every later Z of the
  cell is then relative to the real part. The printer cannot report measured heights over LAN, so
  this works without reading anything back. Optional cool-down for the touch (`probe_temp`, default
  140 °C, `M109` waits for cooling on Bambu firmware) with re-heating at the purge chute. Off by
  default; test it with a hand on the printer.
- **Mid-print stops (`staged`)** – for prints where the head cannot reach everything at the end:
  snow on a low roof next to a tall house, in a lane between two houses. For every point of the
  design Impasto knows the layer from which its surface is finished (and the next planar layer
  lies `stage_clear` above the bead) and the last layer at which the print head still clears the
  part as printed so far – nozzle cone, heater sock, fans and gantry from the head profile, against
  the height map clipped to that layer. Strokes are cut where those windows stop overlapping and
  grouped into as few stops as possible (greedy by deadline, optimal). Each stop is generated on
  the part as it stands then and inserted at that layer change, after Bambu's wipe and retract and
  before its layer-change G-code; afterwards the filament is changed back and retraction,
  temperature, fan, feature and nozzle position are handed back exactly as the print left them.
  Points without any window are left out and shown in orange. When the head reaches everything at
  the end, the output is the classic single layer, byte for byte. Touch-off only runs in the last
  stop (a `G92` in the middle would shift the rest of the print).
- **Slope compensation** – on a slope the flat nozzle face touches its highest point, so the line
  centre gets a thicker bead (tip radius × tan angle). `slope_comp` takes a share of that back while
  the face keeps 0.03 mm clearance; the flow follows the smaller gap.
- **Nozzle follows the surface** – the height is the maximum of the surface under the whole nozzle
  disc plus the offset (`z_offset` can be negative). Crossings are lifted over lines already
  printed, the flow can adapt to the real gap under the nozzle.
- **Filament changes from the printer profile** – the profile's own `change_filament_gcode` is
  expanded with the Bambu purge matrix and multiplier; the colour order is chosen for minimal
  purge.
- **Optional collision check** – every move is tested against the printed model using the print
  head envelopes from PancakeSlicer (nozzle cone, heater sock, ducts, gantry). Hit boxes turn red
  in the x-ray view. The A1 mini presets include a variant **without the part cooling fan**.
- **3D preview with playback** – surface, original toolpaths, generated G-code, travels, cuts,
  collision markers, x-ray print head and the G-code view follow the slider. *Downhill* colours the
  lines red that still run downhill, *Retracts* shows every retract (dots) and the wipe/coast moves.
- **Key figures per export** – every export and every send appends its numbers (travel, retracts,
  uphill share, wipe, coast, time, filament, parameters) to `data/<id>/exports.jsonl`, so a print
  result can be matched with the settings that produced it.
- **Send to the printer, AMS only** – uploads the merged `.gcode.3mf` over FTPS and starts it over
  MQTT. Every filament used by the object *and* by the non-planar layer is mapped to an AMS tray
  (colour + material first, a free tray after that). If a filament cannot be mapped or the AMS
  cannot be read, the start is refused instead of falling back to the external spool.
- **The surface in its print colours** – the 2D drawing and the 3D surface take the colour of the
  filament that lies on top at each spot: the parser records which `T` a bead belongs to, and the
  height map keeps the filament of the bead that forms the height of a cell. After **AMS SYNC**
  these are the AMS tray colours, so the design can be judged against the real part before it is
  printed. *Neutral* keeps the grey/amber work view, *custom colour* paints the part in one colour
  of your choice (e.g. white for a natural PHA print). The setting is remembered per browser.
- **English / German UI** with a language selector; every explanation lives in a hover tooltip
  (the small `i`) instead of taking space next to the controls.

<p align="center">
  <img src="docs/print-colours.png" alt="Surface and design in the colours they are printed in" width="100%">
</p>

<p align="center">
  <img src="docs/hover-info.png" alt="Hover info explaining the surface settings" width="100%">
</p>

## Quick start

```bash
git clone https://github.com/3p1cball-code/impasto.git
cd impasto
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m impasto.server
```

Open <http://localhost:6868>.

| Variable | Default | Meaning |
|---|---|---|
| `IMPASTO_PORT` | `6868` | HTTP port |
| `IMPASTO_HOST` | `0.0.0.0` | bind address (use `127.0.0.1` for local only) |
| `IMPASTO_DATA` | `./data` | uploads, designs, variants, printer settings |

Run it as a systemd user service (autostart, restart on failure):

```bash
cp deploy/impasto.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now impasto
```

`deploy/deploy.sh user@host` syncs the working tree to another machine, installs the
requirements and restarts the service there.

### Hosting for several accounts

Behind an authenticating gateway Impasto keeps every account apart. Set `IMPASTO_GATE_KEY_FILE`;
then every `/api` request must carry `X-Impasto-Gate` (the key), `X-Impasto-User` (account id) and
optionally `X-Impasto-Operator: 1` or `X-Impasto-Tier: creator` (larger limits). The gateway sets these headers and must strip them from client
requests. Files live in `DATA/u/<id>/`, heavy work is queued and metered (`DATA/usage/*.jsonl`),
direct printing is off. Operations: `GET /api/_ops/stats`, `DELETE /api/_ops/user/{id}`,
`POST /api/_ops/cleanup` with header `X-Impasto-Ops` (same key) – never forward these paths.

| Variable | Default | Meaning |
|---|---|---|
| `IMPASTO_GATE_KEY_FILE` | – | shared key with the gateway; switches on multi-account mode |
| `IMPASTO_PRINTER` | `1` alone, `0` with gateway | direct printing (FTPS/MQTT) |
| `IMPASTO_PUBLIC_CPU` | – | accounts compute one at a time pinned to this CPU (operator unpinned) |
| `IMPASTO_UPLOAD_MB`, `IMPASTO_MAX_FILES`, `IMPASTO_STORAGE_MB` | `64`, `20`, `400` | per account (operator: 256 MB upload, no other limits) |
| `IMPASTO_CREATOR_UPLOAD_MB`, `…_MAX_FILES`, `…_STORAGE_MB` | `256`, `100`, `3000` | per account with `X-Impasto-Tier: creator` |
| `IMPASTO_RETENTION_DAYS` | `7` | files are deleted this many days after their last use |
| `IMPASTO_KEEP_USERS` | – | account ids exempt from deletion (e.g. the operator) |
| `IMPASTO_USAGE_MONTHS` | `12` | usage records are kept this long |
| `IMPASTO_LEGACY_USER` | – | single-user data found in `DATA/` moves to this account |

A hosting page may set `globalThis.IMPASTO_API` (API base, e.g. a gateway path that maps to `/api`)
and `globalThis.IMPASTO_LOGIN` (sign-in page shown on 401) before `js/main.js` loads.

## Workflow

1. **Load** a Bambu `.gcode` or a sliced `.gcode.3mf` (plate selector for multi-plate files).
2. **Surface** – set the maximum angle, edge inset, minimum height and area. The drawing shows
   what is usable (amber), too steep or too low (grey) and excluded (red). Under *View* the same
   drawing switches to **Print colours** (the part in the filaments it is printed with, AMS colours
   after *AMS Sync*), *Neutral* or one colour of your choice. Refine σ and the nozzle radius under
   *Analysis*.
3. **Elements** – add height lines, contours, patterns (incl. cells), drawings, images, text or SVG.
   Every element can get *random colours* (unit, filaments, share, seed). Everything
   is clipped to the usable surface live; each element has its own margin and optional spline
   smoothing.
4. **Print settings** – only *offset* and *flow* sit up front; line width, speed, uphill and
   everything else is under *Advanced*.
5. **Generate** – the G-code block is built, the optional collision check runs, and the 3D view
   opens with playback. The status bar shows time, filament changes, purge, uphill share, cuts and
   collisions.
6. **Export** as `.gcode.3mf` or `.gcode`, or **send** it to the printer (AMS only).

Designs and named variants are stored per file and plate, so switching between ideas is one click.
`Ctrl+Z` / `Ctrl+Y` undo and redo.

## How it works

**Surface.** The parser replays the sliced file and collects the uppermost extrusion segments.
A height map is built from above (0.1 mm cells), invalid cells are filled, the height is smoothed
(σ) and the angle is derived from the gradient. Steeper than the limit, deeper than the minimum
height or smaller than the minimum area is not printable. The nozzle radius is handled as a disc
maximum, so the nozzle cannot clip a step. The same pass notes which filament forms the height of
each cell, which is what the *Print colours* view draws (and later the AMS colours, after a sync).

**Decoration layer.** Every element becomes polylines in bed coordinates. They are clipped to the
mask (minus the element margin), optionally smoothed and simplified, then resampled at `step`.
`z` is the maximum of the surface under the nozzle disc plus `z_offset`, raised over previously
printed non-planar lines (sampled right before each line is printed) and over earlier parts of the
same line where it crosses itself, with ramps across crossings (only the lift over the surface
is ramped – a hill steeper than the ramp is followed as it is). Extrusion is derived from the line
width and the real gap below the nozzle; speed is capped per segment by the filament's maximum
volumetric speed at that gap and reduced in tight curves. Travels lift `hop` over the highest
surface point and `hop_bead` over the highest printed line along their path; short ones stay down.

**Uphill split.** For each section the surface height along the path is examined. A local crest
that runs more than the split threshold against the print direction cuts the section; both halves
are printed from their lower end. A 3-point median ignores single layer steps, `dir_end_len` keeps
cuts away from stroke ends and `dir_cap` optionally limits the number of parts. Every cut is
written to the G-code as `; impasto section …`, drawn as a dot in the 2D view and as a cross in 3D.

**Order.** Overlapping sections of different elements get a precedence (lower element first, within
line width + nozzle radius). Colour batches are formed from that: all groups of a colour whose
predecessors are done are printed together, the colour order follows the least purge. Inside a
batch the sections are chained by a nearest-neighbour pass plus 2-opt and or-opt (`impasto/tour.py`),
every move checked against the precedences. The cost of a chain is
`travel + weight × downhill`, so a long way round is only taken when it buys less descent than
`dir_travel_weight` allows. The resulting travel is shown as *travel* in the stats bar, the cuts as
`; impasto section …` in the G-code.

**Merge.** The block is inserted before Bambu's end G-code. The header, layer count, time estimate,
`M73` progress, the end Z and – for `.gcode.3mf` – `slice_info.config`, `plate_<n>.json` and the
MD5 are updated. Filament use is added to the totals.

## Printer

Tested with a Bambu Lab A1 mini in LAN mode. Enter IP and access code under *Printer* (the access
code is stored Fernet-encrypted in the data directory, never in the repository). *Discover* scans
the network for port 990; *Test* checks FTPS and MQTT and reads the serial number.

Starting a job uses the AMS only. The mapping is resolved before the upload:

| Job filament | AMS tray |
|---|---|
| same colour and material | that tray |
| same colour | that tray (flagged) |
| same material | that tray (flagged) |
| anything else | a free tray, never the external spool |
| fewer trays than filaments | the job is not started |

Nothing is sent to a printer that is currently printing; the app only uploads and, when enabled,
starts a new job.

## Collision check

`impasto/heads/` contains 56 head envelopes from [PancakeSlicer](https://github.com/zimengxiong/PancakeSlicer)
(AGPL-3.0) as axis-aligned boxes in the nozzle-tip frame. The check samples each move, tests the
nozzle cone and the boxes against the height map and reports the hit boxes and depth. The profiles
are conservative envelopes, not exact CAD. Three derived presets drop the part cooling fan and its
duct for machines where that assembly is removed
(`tools/make_head_variants.py`).

## HTTP API

The web UI is a static app on top of a small FastAPI backend. Useful endpoints:

```
POST /api/upload                              upload .gcode / .gcode.3mf
GET  /api/job/{id}?plate=2                    metadata, filaments, defaults
GET  /api/job/{id}/grid?plate=2&sigma=&tip=   height map + mask (binary)
POST /api/job/{id}/generate?plate=2           {params, paths, head} -> stats, moves, gcode
GET  /api/job/{id}/export?plate=2&fmt=3mf     merged download
GET  /api/job/{id}/exports?plate=2            key figures of earlier exports / sends
POST /api/job/{id}/send?plate=2               {start} -> FTPS upload (+ MQTT start)
GET  /api/printer/status                      state, progress, AMS trays
POST /api/surface                             {name, grid, filaments} -> surface job (no G-code)
GET  /api/job/{id}/reference                  coarse height map stored with a coat
POST /api/job/{id}/coats?plate=2              {coats, save} -> locate, shift, merge into the design
```

The `X-Impasto-Lang: de|en` header selects the language of backend messages.

## Coats: design before slicing

A design tool that knows the exact geometry (the augenrahmen Designer) can let you decorate a part
**before** it is sliced and keep that decoration as a *coat*:

1. The tool renders its print mesh from above into a height map in the bed coordinates of its 3MF
   export and sends it to `POST /api/surface`. That creates a **surface job**: no G-code, the
   printer configuration (filaments, filament change G-code, flow) comes from the newest sliced
   upload, the filament colours from the tool. Impasto runs embedded
   (`/?embed=designer&job=<id>`): file bar hidden, every saved design and every generated result is
   posted to the parent window. Generating shows the paths; export and send are blocked – there
   is no print yet.
2. The tool saves the Impasto design with its model and exports it as `.impasto.json`
   (`format: "impasto-coat"`: the design, the filament colours and a 0.5 mm reference height map
   of the exported part). One model can have several coats.
3. After slicing, `POST /api/job/{id}/coats` puts one or more coats onto the sliced print: the
   reference map is matched against the print's height map (FFT cross-correlation of the
   footprint, refined by the height error), so a part that was moved in the slicer is found and the
   coat is shifted along. Only a confident match moves a coat (footprint overlap > 85 %, median
   height error < 0.35 mm) – a rotated, tilted or different part leaves it where it was and is
   reported. Filament slots are mapped by colour, several coats are merged into one layer (later
   coats on top). The design the print had before is kept as a variant „vor Verzierung …“.

## Limits

- One decoration pass on top of a normal print – not a general non-planar slicer. With mid-print
  stops the pass is split over several layer changes, but each piece still lies on a finished
  surface.
- Mid-print stops plan with the part as printed up to a layer seen from above (`min(H, Z)`):
  exact for walls, conservative under overhangs. Every stop costs two filament changes (to the
  decoration colour and back). Prints sliced *by object* only get the stop at the end.
- Coats are located by translation only: rotating or tilting the part in the slicer is not followed.
- Stacking samples the printed lines at the line centre; two lines that overlap by less than
  ~0.4 line width are not lifted onto each other.
- The warp allowance is a model (a bow along the long axis, a ramp at the edge), not a measurement.
- Touch-off corrects one offset per cell (piecewise constant) and relies on undocumented firmware
  behaviour (`G380 S3` stops on contact, `G92 Z` re-zeroes); if a touch finds nothing within
  `probe_depth`, Z is set anyway and the cell sits up to that much too low.
- On slopes the flat nozzle sits higher than the tip by `nozzle radius × tan(angle)`; `z_offset`
  and the gap flow compensate for that. Very steep areas are excluded by the angle limit.
- The head envelopes are simplified boxes; the collision check is a warning, not a guarantee.
- Printer integration is targeted at Bambu Lab (FTPS + MQTT + AMS). Other printers can still use
  the exported G-code if they understand it.

## Tests

```bash
.venv/bin/python -m pytest -q
```

168 tests cover the G-code parser, height map, path/pattern generation, uphill splitting, the
ordering with precedences, wipe/coasting, self-crossings, curve speed, warp allowance, touch-off,
slope compensation, mid-print stops (on a synthetic winter village sliced like Bambu Studio), the
collision check, filament changes (rendered against a real Bambu tool-change block), the AMS
mapping and the HTTP API (including send and variants). The UI has no test runner; a JS syntax
check and manual browser runs are used instead.

## Made with augenrahmen

The glasses front in the screenshots is not a demo model. It is the front of a compostable eyewear
frame from **augenrahmen**: designed and 3D-printed in Berlin from 100 % PHA, a biopolymer produced
by microorganisms that breaks down completely in soil and water. Every frame is made to order –
size, pattern and colour per customer.

The non-planar wave is exactly the kind of decoration this tool adds to that part: printed onto the
real surface, not painted on.

- Website: <https://augenrahmen.de>
- Instagram: <https://www.instagram.com/augenrahmen/>

### Videos

- [Non-Planar 3D Printing – how I approached it](https://www.youtube.com/watch?v=vDr6Q35kM5s) (N3RD_ kram on YouTube)
- [Instagram reel 1](https://www.instagram.com/augenrahmen/reel/Dfx2g6cMkXK/)
- [Instagram reel 2](https://www.instagram.com/augenrahmen/reel/Dfzas7_MIjh/)

## License

AGPL-3.0-or-later. The head profiles in `impasto/heads/` come from PancakeSlicer (AGPL-3.0) and
require the same license; see `impasto/heads/ATTRIBUTION.md`. three.js is MIT, FastAPI, uvicorn,
numpy, scipy and paho-mqtt keep their own licenses.

No telemetry, no accounts, no cloud: uploads, designs and printer settings stay in `data/`.
