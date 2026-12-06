"""Decoration in stages: non-planar passes in the middle of the print.

A single non-planar layer at the end only works where the print head can still reach the
decorated spot once the whole part is printed. On a winter village the snow on a low roof
next to a tall house cannot be printed at the end – the nozzle cone or the heater block
would run into the tall walls – but it can be printed while the tall house is still low.

For every point of the design the plan knows two layers:

ready  the surface below it is finished and the next planar layer lies above the
       decoration bead – from this layer change on the point may be printed
dead   the last layer change at which the head (the boxes of the head profile, see
       collision.py) still clears the part as printed so far (H clipped to the layer Z)

A point may be printed at any layer change in [ready, dead].  The strokes are cut where
those windows stop overlapping, and the pieces are grouped into as few stops as possible
(interval stabbing, greedy by deadline – optimal for the number of stops).  Each stop is
generated on the part as printed so far and inserted at its layer change (after Bambu's
wipe and retract, before the layer-change G-code); afterwards the filament, temperature,
fan, retraction and nozzle position are handed back exactly as the print left them.
Points without any window (e.g. snow touching a wall that keeps growing) are left out and
reported.  When the head reaches every point at the end, the result is the classic single
layer at the end, byte for byte.
"""
from __future__ import annotations

import copy
import dataclasses
import math
import re
from dataclasses import dataclass

import numpy as np

from . import collision, generate as G, surface
from .bambu import Job
from .parse import Toolpaths
from .surface import Grid

EPS = 1e-3


@dataclass
class Boundary:
    layer: int            # 0-based layer after which the block is inserted
    z: float              # Z of that layer = nozzle height at the insertion point
    z_next: float         # Z of the following layer (inf after the last one)
    line: int             # index into job.lines where the block is inserted
    end: bool             # after the last layer: the classic single layer
    allowed: bool = True
    why: str = ""


@dataclass
class State:
    """Machine state just before a line of the original G-code."""
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    tool: int = -1
    retracted: float = 0.0    # mm of filament pulled back (what the print unretracts next)
    abs_e: bool = False
    e: float = 0.0            # E position (absolute extrusion only)
    fan: str | None = None    # last part-fan command line
    temp: float | None = None  # last nozzle temperature set (M104 / M109)
    feature: str | None = None
    line_width: str | None = None
    skip_block: bool = False  # inside an M624 … M625 object block


# ---------------------------------------------------------------------------- G-code side

def boundaries(job: Job, tp: Toolpaths) -> list[Boundary]:
    """Every layer change where a block may go, plus the end of the print."""
    lines = job.lines
    lo, hi = job.exec_start, job.insert_at
    n = len(tp.layer_z)
    end = Boundary(layer=max(0, n - 1), z=float(tp.layer_z[-1]) if n else float(tp.max_z),
                   z_next=math.inf, line=hi, end=True)
    if n < 2:
        return [end]
    ch = [i for i in range(lo, hi) if lines[i].startswith("; CHANGE_LAYER")]
    seq = job.raw("print_sequence").strip().strip('"').lower()
    zs = np.asarray(tp.layer_z, dtype=np.float64)
    if len(ch) != n or seq == "by object" or np.any(np.diff(zs) < -1e-6):
        why = "by object" if seq == "by object" else "layers"
        return [Boundary(layer=k, z=float(zs[k]), z_next=float(zs[k + 1]), line=ch[k + 1] if k + 1 < len(ch) else hi,
                         end=False, allowed=False, why=why) for k in range(n - 1)] + [end]
    out = []
    for k in range(n - 1):
        c = ch[k + 1]
        stop = min(ch[k + 2] if k + 2 < n else hi, c + 150)
        ins = None
        wipe_end = None
        for j in range(c + 1, stop):
            s = lines[j]
            if s.startswith("; layer num/total_layer_count"):
                ins = j
                break
            if s.startswith("; WIPE_END"):
                wipe_end = j
        if ins is None:
            if wipe_end is not None:
                ins = wipe_end + 1
                if ins < stop and re.match(r"^G1 E-", lines[ins]):
                    ins += 1
            else:
                ins = c          # before the layer change: still inside the old layer
        out.append(Boundary(layer=k, z=float(zs[k]), z_next=float(zs[k + 1]), line=ins, end=False))
    out.append(end)
    return out


def machine_states(lines: list[str], stops: list[int]) -> dict[int, State]:
    """State just before each of the given line indices (one pass over the G-code)."""
    want = sorted(set(int(s) for s in stops))
    out: dict[int, State] = {}
    if not want:
        return out
    st = State()
    abs_xyz = True
    wi = 0
    last = want[-1]
    for i in range(0, min(last, len(lines)) + 1):
        while wi < len(want) and want[wi] == i:
            out[i] = copy.copy(st)
            wi += 1
        if i >= last or i >= len(lines):
            break
        ln = lines[i]
        if not ln:
            continue
        c0 = ln[0]
        if c0 == " " or c0 == "\t":
            ln = ln.lstrip()
            if not ln:
                continue
            c0 = ln[0]
        if c0 == ";":
            if ln.startswith("; FEATURE: "):
                st.feature = ln
            elif ln.startswith("; LINE_WIDTH: "):
                st.line_width = ln
            continue
        code = ln.split(";", 1)[0].split()
        if not code:
            continue
        cmd = code[0]
        if cmd in ("G0", "G1", "G2", "G3"):
            ev = None
            for w in code[1:]:
                k = w[0]
                try:
                    v = float(w[1:])
                except ValueError:
                    continue
                if k == "X":
                    st.x = v if abs_xyz else st.x + v
                elif k == "Y":
                    st.y = v if abs_xyz else st.y + v
                elif k == "Z":
                    st.z = v if abs_xyz else st.z + v
                elif k == "E":
                    ev = v
            if ev is not None:
                de = (ev - st.e) if st.abs_e else ev
                if st.abs_e:
                    st.e = ev
                if de < 0:
                    st.retracted += -de
                elif de > 0:
                    st.retracted = max(0.0, st.retracted - de)
        elif cmd == "G90":
            abs_xyz = True
        elif cmd == "G91":
            abs_xyz = False
        elif cmd == "G92":
            for w in code[1:]:
                if w[0] == "E":
                    try:
                        st.e = float(w[1:])
                    except ValueError:
                        st.e = 0.0
        elif cmd == "M82":
            st.abs_e = True
        elif cmd == "M83":
            st.abs_e = False
        elif cmd == "M106":
            ps = [w for w in code[1:] if w[0] == "P"]
            if not ps or ps[0] == "P1":
                st.fan = " ".join(code)
        elif cmd in ("M104", "M109"):
            for w in code[1:]:
                if w[0] == "S":
                    try:
                        st.temp = float(w[1:])
                    except ValueError:
                        pass
        elif cmd == "M624":
            st.skip_block = True
        elif cmd == "M625":
            st.skip_block = False
        elif c0 == "T":
            t = cmd[1:]
            if t.isdigit() and int(t) < 255:
                st.tool = int(t)
    return out


# ---------------------------------------------------------------------------- planning

def clip_grid(g: Grid, z: float) -> Grid:
    """The part as printed up to a layer at height z (seen from above).

    min(H, z) is exact for walls and conservative under overhangs (material that is not
    there yet counts as an obstacle)."""
    c = copy.copy(g)
    with np.errstate(invalid="ignore"):
        c.H = np.minimum(g.H, z).astype(np.float32)
        if g.ZN is not None:
            c.ZN = np.minimum(g.ZN, z).astype(np.float32)
        if g.Hs is not None:
            c.Hs = np.minimum(g.Hs, z).astype(np.float32)
        if g.S is not None:
            c.S = np.where(g.H > z, 0.0, g.S).astype(np.float32)
    return c


def _stack_estimate(g: Grid, pts: list[np.ndarray], orders: list[int], radius: float, bead: float) -> list[np.ndarray]:
    """per point: bead height x number of earlier elements that come within `radius`
    (they are printed below it, the line is laid onto them)"""
    out = [np.zeros(len(q)) for q in pts]
    uo = sorted(set(orders))
    if len(uo) < 2:
        return out
    res = max(g.res, 0.25)
    nx = int(math.ceil(g.nx * g.res / res)) + 2
    ny = int(math.ceil(g.ny * g.res / res)) + 2
    cnt = np.zeros((ny, nx), dtype=np.int16)
    r = int(math.ceil(radius / res))
    yy, xx = np.mgrid[-r:r + 1, -r:r + 1]
    disk = (xx * xx + yy * yy) * res * res <= radius * radius + 1e-9
    oy, ox = yy[disk], xx[disk]

    for o in uo:
        mine = [k for k, oo in enumerate(orders) if oo == o]
        q = np.vstack([pts[k] for k in mine])
        cx = np.clip(np.rint((q[:, 0] - g.x0) / res).astype(np.int64), 0, nx - 1)
        cy = np.clip(np.rint((q[:, 1] - g.y0) / res).astype(np.int64), 0, ny - 1)
        below = cnt[cy, cx].astype(np.float64) * bead
        at = 0
        for k in mine:
            out[k] = below[at:at + len(pts[k])]
            at += len(pts[k])
        lin = np.unique(cy * nx + cx)          # every element counts once per cell
        uy, ux = lin // nx, lin % nx
        cover = np.zeros((ny, nx), dtype=bool)
        for dy, dx in zip(oy.tolist(), ox.tolist()):
            cover[np.clip(uy + dy, 0, ny - 1), np.clip(ux + dx, 0, nx - 1)] = True
        cnt += cover
    return out


def plan(job: Job, tp: Toolpaths, g: Grid, paths: list[dict], p: G.Params, head: dict) -> dict:
    """Assign every piece of the design to a layer change.

    Returns {"bounds": [Boundary], "stops": {allowed index: [path dicts]}, "unreachable":
    [(x, y, z)], "unreachable_mm": float, "splits": int, "need": bool}"""
    if g.ZN is None:
        surface.analyze(g)
    bnds = boundaries(job, tp)
    allowed = [b for b in bnds if b.allowed]
    Zs = np.array([b.z for b in allowed], dtype=np.float64)
    Zn = np.array([b.z_next for b in allowed], dtype=np.float64)
    last = len(allowed) - 1
    off = p.z_offset
    bead = max(abs(off), 0.02)
    clear = max(0.0, float(p.stage_clear))

    # the same input cleaning and resampling as generate()
    items = []
    for item in paths:
        pts = np.asarray(item.get("pts", []), dtype=np.float64).reshape(-1, 2)
        if len(pts) < 2:
            continue
        keep = np.r_[True, np.hypot(*np.diff(pts, axis=0).T) > 1e-4]
        pts = pts[keep]
        if len(pts) < 2:
            continue
        gap0 = float(np.hypot(*(pts[0] - pts[-1])))
        closed = bool(item.get("closed", False)) or gap0 < 1e-3
        if closed and gap0 >= 1e-3:
            if len(pts) < 3:
                closed = False
            else:
                pts = np.vstack([pts, pts[:1]])
        items.append({"src": item, "dense": G._resample(pts, p.step), "closed": closed,
                      "order": int(item.get("order", 0) or 0)})
    if not items:
        return {"bounds": bnds, "allowed": allowed, "stops": {}, "unreachable": [], "unreachable_mm": 0.0,
                "splits": 0, "need": False}

    dense = [it["dense"] for it in items]
    stk = (_stack_estimate(g, dense, [it["order"] for it in items], p.line_width + g.tip_r + 0.05, bead)
           if p.stack else [np.zeros(len(q)) for q in dense])
    allp = np.vstack(dense)
    owner = np.repeat(np.arange(len(items)), [len(q) for q in dense])
    zn = surface.sample_max(g.ZN, g, allp[:, 0], allp[:, 1])
    st_all = np.concatenate(stk)
    fin = np.isfinite(zn)
    zn_f = np.where(fin, zn, 0.0)
    z_noz = zn_f + off + st_all
    z_top = np.maximum(z_noz, zn_f)
    # lowest the nozzle may go there (slope compensation takes part of the offset back)
    z_low = zn_f + (min(off, G.SLOPE_MIN_CLEAR) if p.slope_comp > 0 else off) + st_all
    zdead = np.full(len(allp), np.inf)
    if fin.any() and head is not None:
        zdead[fin] = collision.reach_limit(g, allp[fin, 0], allp[fin, 1], z_low[fin], head,
                                           tip_tol=max(0.0, -off) + 0.1)
    r_pos = np.maximum(np.searchsorted(Zs, zn_f - EPS, side="left"),
                       np.searchsorted(Zn, z_top + clear, side="left"))
    d_pos = np.searchsorted(Zs, zdead + 1e-4, side="right") - 1
    r_pos = np.where(fin, r_pos, 0)
    d_pos = np.where(fin, np.minimum(d_pos, last), last)
    r_pos = np.minimum(r_pos, last)

    pieces = []
    unreach = []
    unreach_mm = 0.0
    splits = 0
    need = bool(np.any(d_pos[fin] < last)) if fin.any() else False
    for k, it in enumerate(items):
        sel = owner == k
        R, D, P = r_pos[sel], d_pos[sel], it["dense"]
        Zt = z_top[sel]
        ds = np.r_[0.0, np.hypot(*np.diff(P, axis=0).T)]
        segs = []          # (a, b, lo, hi) index ranges, b exclusive
        a = None
        lo, hi = 0, last
        for i in range(len(P)):
            if R[i] > D[i]:                       # no layer change reaches this point
                unreach.append((float(P[i, 0]), float(P[i, 1]), float(Zt[i])))
                unreach_mm += float(ds[i])
                if a is not None:
                    segs.append((a, i, lo, hi))
                    a = None
                continue
            if a is None:
                a, lo, hi = i, int(R[i]), int(D[i])
                continue
            nlo, nhi = max(lo, int(R[i])), min(hi, int(D[i]))
            if nlo > nhi:                         # the windows stop overlapping: cut here
                segs.append((a, i, lo, hi))
                splits += 1
                a, lo, hi = i, int(R[i]), int(D[i])
            else:
                lo, hi = nlo, nhi
        if a is not None:
            segs.append((a, len(P), lo, hi))
        ring = it["closed"] and len(segs) == 1 and segs[0][0] == 0 and segs[0][1] == len(P)
        if it["closed"] and len(segs) > 1 and segs[0][0] == 0 and segs[-1][1] == len(P):
            # a ring cut somewhere: join the last and the first piece over the seam
            a1, b1, lo1, hi1 = segs[-1]
            a0, b0, lo0, hi0 = segs[0]
            nlo, nhi = max(lo0, lo1), min(hi0, hi1)
            if nlo <= nhi:
                segs = [(a1, b0 + len(P), nlo, nhi)] + segs[1:-1]
                splits -= 1
        for (a_, b_, lo_, hi_) in segs:
            if b_ > len(P):
                # over the seam: P[-1] is P[0], so the ring goes on with P[1:]
                q = np.vstack([P[a_:], P[1:b_ - len(P)]])
            else:
                q = P[a_:b_]
            if len(q) < 2:
                continue
            src = it["src"]
            piece = {k2: v for k2, v in src.items() if k2 not in ("pts", "closed")}
            piece["pts"] = q.tolist() if not ring else P[:-1].tolist()
            piece["closed"] = bool(ring)
            pieces.append((hi_, it["order"], lo_, piece))

    # as few stops as possible: greedy by deadline
    pieces.sort(key=lambda t: (t[0], t[1]))
    stops: dict[int, list[dict]] = {}
    point = None
    for hi_, _o, lo_, piece in pieces:
        if point is None or lo_ > point:
            point = hi_
        stops.setdefault(point, []).append(piece)
    return {"bounds": bnds, "allowed": allowed, "stops": stops, "unreachable": unreach,
            "unreachable_mm": unreach_mm, "splits": max(0, splits), "need": need or bool(unreach)}


# ---------------------------------------------------------------------------- generation

SUM_KEYS = ("toolchanges", "purge_mm3", "time_s", "dir_up_mm", "dir_down_mm", "dir_before_mm",
            "stacked_mm", "travel_plan_mm", "down_plan_mm", "travel_mm", "retracts", "short_travels",
            "wipe_mm", "coast_mm", "self_lift_mm", "slowed_mm", "batches", "precedences", "touches",
            "touch_skipped")


def _combine(results: list[G.Result], p: G.Params) -> dict:
    st: dict = {}
    for k in SUM_KEYS:
        st[k] = sum(r.stats.get(k, 0) for r in results)
    for k in ("length_mm", "filament_mm", "volume_mm3", "strokes"):
        d: dict = {}
        for r in results:
            for s, v in r.stats.get(k, {}).items():
                d[s] = d.get(s, 0) + v
        st[k] = d
    st["max_z"] = max(r.stats.get("max_z", 0.0) for r in results)
    mins = [r.stats["min_z"] for r in results if r.stats.get("strokes")]
    st["min_z"] = min(mins) if mins else 0.0
    st["dir_down_max"] = max(r.stats.get("dir_down_max", 0.0) for r in results)
    st["cuts"] = [c for r in results for c in r.stats.get("cuts", [])]
    st["elements"] = max(r.stats.get("elements", 0) for r in results)
    st["end_z"] = results[-1].stats.get("end_z", 0.0)
    st["colors"] = sorted({c for r in results for c in r.stats.get("colors", [])})
    sp: dict = {}
    for r in results:
        sp.update(r.stats.get("speed_mm_s", {}))
    st["speed_mm_s"] = sp
    st["dir"] = {"cuts": len(st["cuts"]),
                 "up_mm": round(st["dir_up_mm"], 2),
                 "down_mm": round(st["dir_down_mm"], 2),
                 "before_mm": round(st["dir_before_mm"], 2),
                 "down_max": round(st["dir_down_max"], 3),
                 "travel_mm": round(st["travel_plan_mm"], 1),
                 "plan_down_mm": round(st["down_plan_mm"], 2),
                 "retracts": st["retracts"],
                 "travel_real_mm": round(st["travel_mm"], 1)}
    return st


def generate_staged(job: Job, tp: Toolpaths, g: Grid, paths: list[dict], p: G.Params, head: dict) -> G.Result:
    """generate() with the decoration split over as many layer changes as the head needs."""
    pl = plan(job, tp, g, paths, p, head)
    allowed = pl["allowed"]
    info = {"stages": [], "unreachable_mm": round(pl["unreachable_mm"], 2), "stage_splits": pl["splits"],
            "stage_warnings": []}
    unreach = pl["unreachable"]
    if len(unreach) > 2000:
        unreach = [unreach[i] for i in np.linspace(0, len(unreach) - 1, 2000).astype(np.int64)]
    info["unreachable"] = [[round(a, 3), round(b, 3), round(c, 3)] for a, b, c in unreach]
    blocked = sum(1 for b in pl["bounds"] if not b.allowed)
    if blocked and len(allowed) == 1:
        info["stage_warnings"].append("only_end")

    if not pl["need"] or not pl["stops"]:
        # the head reaches everything at the end: the classic single layer, unchanged
        res = G.generate(job, tp, g, paths, p)
        res.stats.update(info)
        res.stats["stages"] = [{"layer": len(tp.layer_z), "z": round(float(res.stats.get("max_z", 0.0)), 3),
                                "end": True, "strokes": sum(res.stats.get("strokes", {}).values()),
                                "time_s": round(res.stats.get("time_s", 0.0), 1),
                                "toolchanges": res.stats.get("toolchanges", 0)}]
        return res

    keys = sorted(pl["stops"])
    mids = [allowed[k] for k in keys if not allowed[k].end]
    states = machine_states(job.lines, [b.line for b in mids])
    hnp = None
    results: list[G.Result] = []
    stages = []
    for k in keys:
        b = allowed[k]
        sp = pl["stops"][k]
        if b.end:
            res = G.generate(job, tp, g, sp, p, hnp=hnp)
        else:
            st = states[b.line]
            if st.skip_block:
                info["stage_warnings"].append(f"skip_block@{b.layer + 1}")
            gs = clip_grid(g, b.z)
            tps = dataclasses.replace(tp, last_filament=st.tool if st.tool >= 0 else tp.last_filament,
                                      max_z=b.z, layer_z=list(tp.layer_z[:b.layer + 1]),
                                      end_pos=(st.x, st.y, st.z))
            ps = copy.copy(p)
            ps.probe = False         # a G92 in the middle of the print would shift the rest of it
            hand = {"x": st.x, "y": st.y, "z": st.z, "slot": tps.last_filament, "retracted": st.retracted,
                    "fan": st.fan, "temp": st.temp, "abs_e": st.abs_e, "e": st.e,
                    "feature": st.feature, "line_width": st.line_width, "layer": b.layer, "layer_z": b.z}
            res = G.generate(job, tps, gs, sp, ps, layer_num=b.layer, hnp=hnp, handoff=hand)
            ext = res.moves[res.moves[:, 0] == 0] if len(res.moves) else res.moves
            if len(ext):
                top = float(max(ext[:, 4].max(), ext[:, 7].max()))
                if top > b.z_next - 0.02:
                    info["stage_warnings"].append(f"high@{b.layer + 1}:{top:.2f}>{b.z_next:.2f}")
        hnp = res.hnp
        results.append(res)
        stages.append({"layer": b.layer + 1, "z": round(b.z, 3), "end": b.end, "line": b.line,
                       "strokes": sum(res.stats.get("strokes", {}).values()),
                       "time_s": round(res.stats.get("time_s", 0.0), 1),
                       "toolchanges": res.stats.get("toolchanges", 0),
                       "colors": res.stats.get("colors", [])})

    # one result: blocks concatenated (preview, code view, collision check), stops kept apart (merge)
    lines_all: list[str] = []
    mv, fl, rt, tc = [], [], [], []
    blocks = []
    for res, sg in zip(results, stages):
        off_l = len(lines_all)
        txt = res.gcode.rstrip("\n").split("\n")
        m = res.moves.copy()
        if len(m):
            m[:, 8] += off_l
        sg["moves"] = [int(sum(len(x) for x in mv)), int(sum(len(x) for x in mv) + len(m))]
        mv.append(m)
        fl.append(res.flags if res.flags is not None else np.zeros(len(m), np.uint8))
        rt.append(res.retracts if res.retracts is not None else np.zeros((0, 3), np.float32))
        tc.append(res.touches if res.touches is not None else np.zeros((0, 3), np.float32))
        lines_all += txt
        blocks.append({"line": sg["line"], "end": sg["end"], "layer": sg["layer"] - 1, "z": sg["z"],
                       "gcode": res.gcode, "time_s": float(res.stats.get("time_s", 0.0)),
                       "max_z": float(res.max_z), "slots": list(res.stats.get("colors", []))})
    stats = _combine(results, p)
    stats.update(info)
    stats["stages"] = [{k: v for k, v in sg.items() if k != "line"} for sg in stages]
    out = G.Result(gcode="\n".join(lines_all) + "\n",
                   moves=np.vstack(mv).astype(np.float32) if mv else np.zeros((0, 9), np.float32),
                   stats=stats, max_z=max(r.max_z for r in results), end_slot=results[-1].end_slot,
                   flags=np.concatenate(fl).astype(np.uint8),
                   retracts=np.vstack(rt).astype(np.float32),
                   touches=np.vstack(tc).astype(np.float32), hnp=hnp)
    out.stages = blocks
    return out


def stage_grids(g: Grid, res: G.Result) -> list[tuple[Grid, int, int]]:
    """(grid as printed at that stop, first move, end move) for the collision check"""
    if not getattr(res, "stages", None):
        return [(g, 0, len(res.moves))]
    out = []
    for blk, sg in zip(res.stages, res.stats.get("stages", [])):
        a, b = sg.get("moves", [0, 0])
        out.append((g if blk["end"] else clip_grid(g, blk["z"]), a, b))
    return out
