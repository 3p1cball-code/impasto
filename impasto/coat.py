"""Coats: non-planar decorations designed before slicing.

A *surface job* is a job without G-code: the height map comes from the exact model
(e.g. the augenrahmen Designer renders its print mesh from above, in bed coordinates
of its 3MF export), the printer configuration (filaments, change G-code, flow …) comes
from a *profile* – an already sliced file of the same printer. Everything else in Impasto
(elements, preview, generator) runs unchanged on it; only export and send are blocked,
because there is no print to merge into yet.

A *coat* is a saved Impasto design plus a coarse reference height map of the surface it
was made on. After slicing, `apply` finds where the part really sits on the bed (it may
have been moved in the slicer), shifts the elements by that offset, maps the filament
slots by colour and merges several coats into one design.
"""
from __future__ import annotations

import base64
import copy
import json
import threading
from pathlib import Path

import numpy as np

from .bambu import Job, load_bytes
from .parse import Toolpaths
from .accounts import current, root
from .surface import Grid

REF_RES = 0.5          # mm – resolution of the reference map stored with a coat


# ------------------------------------------------------------------ profile

_prof_lock = threading.Lock()
_prof_cache: dict[tuple[str, int], Job] = {}


def profile_candidates() -> list[dict]:
    """Sliced uploads usable as printer profile, newest first."""
    out = []
    for m in root().glob("*/meta.json"):
        try:
            meta = json.loads(m.read_text())
        except Exception:
            continue
        if meta.get("kind") in ("gcode", "3mf"):
            out.append(meta)
    out.sort(key=lambda x: -x.get("uploaded", 0))
    return out


def pick_profile(fid: str | None = None) -> tuple[str, int]:
    cands = profile_candidates()
    if fid:
        for c in cands:
            if c["id"] == fid:
                return c["id"], int(c.get("plates", [1])[0])
    if not cands:
        raise ValueError("no sliced file for a printer profile")
    return cands[0]["id"], int(cands[0].get("plates", [1])[0])


def profile_job(fid: str, plate: int, filaments: list[dict] | None = None) -> Job:
    """A light Job with the profile's configuration and no print in it. `filaments`
    (from the design tool) replace the profile's colours slot by slot – the design tool's
    filament n is filament n of the later slice."""
    key = (current()[0], fid, plate)
    with _prof_lock:
        j = _prof_cache.get(key)
    if j is None:
        meta = json.loads((root() / fid / "meta.json").read_text())
        src = load_bytes((root() / fid / "source.bin").read_bytes(), meta["filename"],
                         plate if meta["kind"] == "3mf" else None)
        j = Job(lines=["; EXECUTABLE_BLOCK_START", "; non-planar coat preview – no print yet",
                       "; EXECUTABLE_BLOCK_END"],
                config=dict(src.config), header=dict(src.header), source_kind="gcode",
                exec_start=0, exec_end=2, end_gcode_start=2, insert_at=2)
        with _prof_lock:
            _prof_cache[key] = j
    j = copy.copy(j)
    j.config = dict(j.config)
    if filaments:
        cols = j.strings("filament_colour")
        for i, f in enumerate(filaments):
            if i < len(cols):
                cols[i] = f["color"].upper()
        j.config["filament_colour"] = ";".join(cols)
    return j


# ------------------------------------------------------------------ surface jobs

def b64_array(s: str, dtype) -> np.ndarray:
    return np.frombuffer(base64.b64decode(s), dtype=dtype)


def save_surface(d: Path, body: dict) -> dict:
    """Store a height map sent by a design tool. Returns the grid meta."""
    g = body["grid"]
    nx, ny = int(g["nx"]), int(g["ny"])
    if not (0 < nx <= 4000 and 0 < ny <= 4000):
        raise ValueError("grid too large")
    H = b64_array(g["H"], np.float32).reshape(ny, nx).copy()
    FIL = b64_array(g["FIL"], np.int8).reshape(ny, nx).copy() if g.get("FIL") else np.full((ny, nx), -1, np.int8)
    np.savez_compressed(d / "surface.npz", H=H, FIL=FIL,
                        geo=np.array([float(g["x0"]), float(g["y0"]), float(g["res"])]))
    return {"x0": float(g["x0"]), "y0": float(g["y0"]), "res": float(g["res"]), "nx": nx, "ny": ny}


def load_surface(d: Path) -> Grid:
    z = np.load(d / "surface.npz")
    x0, y0, res = (float(v) for v in z["geo"])
    H = z["H"].astype(np.float32)
    H[H < -1e6] = np.nan
    ny, nx = H.shape
    return Grid(x0=x0, y0=y0, res=res, nx=nx, ny=ny, H=H, FIL=z["FIL"].astype(np.int8))


def surface_toolpaths(g: Grid, top_slot: int) -> Toolpaths:
    zmax = float(np.nanmax(g.H)) if np.isfinite(g.H).any() else 0.0
    cx = g.x0 + g.nx * g.res / 2
    cy = g.y0 + g.ny * g.res / 2
    return Toolpaths(seg=np.zeros((0, 5), np.float32), width=np.zeros(0, np.float32),
                     feat=np.zeros(0, np.uint8), fil=np.zeros(0, np.int8), layer=np.zeros(0, np.int16),
                     features=[], layer_z=[round(zmax, 3)], last_filament=max(0, int(top_slot)),
                     max_z=zmax, end_pos=(cx, cy, zmax))


def top_slot(g: Grid) -> int:
    """Filament that forms most of the top surface."""
    if g.FIL is None:
        return 0
    v = g.FIL[np.isfinite(g.H) & (g.FIL >= 0)]
    if not len(v):
        return 0
    return int(np.bincount(v.astype(np.int64)).argmax())


# ------------------------------------------------------------------ reference map + registration

def reference(g: Grid, res: float = REF_RES) -> dict:
    """Coarse height map (max per cell) for registration, stored with a coat."""
    k = max(1, int(round(res / g.res)))
    ny, nx = g.ny // k, g.nx // k
    H = np.where(np.isfinite(g.H), g.H, -1.0)[:ny * k, :nx * k]
    R = H.reshape(ny, k, nx, k).max(axis=(1, 3))
    q = np.where(R >= 0, np.clip(np.rint(R * 100) + 1, 1, 65535), 0).astype(np.uint16)  # 0 = empty
    return {"x0": g.x0, "y0": g.y0, "res": g.res * k, "nx": nx, "ny": ny,
            "h": base64.b64encode(q.tobytes()).decode()}


def _ref_array(ref: dict) -> np.ndarray:
    q = b64_array(ref["h"], np.uint16).reshape(int(ref["ny"]), int(ref["nx"])).astype(np.float64)
    return np.where(q > 0, (q - 1) / 100.0, np.nan)


def _resample_to(g: Grid, res: float) -> tuple[np.ndarray, float, float]:
    k = max(1, int(round(res / g.res)))
    ny, nx = g.ny // k, g.nx // k
    H = np.where(np.isfinite(g.H), g.H, -1.0)[:ny * k, :nx * k]
    R = H.reshape(ny, k, nx, k).max(axis=(1, 3))
    return np.where(R >= 0, R, np.nan), g.x0, g.y0


def register(g: Grid, ref: dict) -> dict:
    """Where does the part of `ref` sit in `g`? Translation only (the part must not be
    rotated or tilted in the slicer). Returns dx, dy (mm, add to the coat's coordinates),
    the footprint overlap and the height error after the shift."""
    R = _ref_array(ref)
    res = float(ref["res"])
    G, gx0, gy0 = _resample_to(g, res)
    a = np.isfinite(R).astype(np.float64)
    b = np.isfinite(G).astype(np.float64)
    if a.sum() < 20 or b.sum() < 20:
        return {"ok": False, "reason": "empty"}
    # cross-correlation of the footprints (FFT), then refine with heights
    sh = (a.shape[0] + b.shape[0], a.shape[1] + b.shape[1])
    fa = np.fft.rfft2(a, sh)
    fb = np.fft.rfft2(b, sh)
    cc = np.fft.irfft2(fb * np.conj(fa), sh)
    # offset of the grid origins: bed = x0 + i*res for both
    base_i = (float(ref["x0"]) - gx0) / res
    base_j = (float(ref["y0"]) - gy0) / res
    best = None
    idx = np.argsort(cc.ravel())[::-1][:12]
    cands = []
    for f in idx:
        sj, si = np.unravel_index(f, cc.shape)
        if sj > sh[0] // 2:
            sj -= sh[0]
        if si > sh[1] // 2:
            si -= sh[1]
        cands.append((int(si), int(sj)))
    # also the "not moved" position
    cands.append((int(round(base_i)), int(round(base_j))))
    for si, sj in dict.fromkeys(cands):
        sc = _score(R, G, si, sj)
        if sc and (best is None or sc["err"] < best["err"] - 1e-9 or
                   (abs(sc["err"] - best["err"]) < 1e-9 and sc["overlap"] > best["overlap"])):
            best = {**sc, "si": si, "sj": sj}
    if best is None:
        return {"ok": False, "reason": "no overlap"}
    dx = (best["si"] - base_i) * res
    dy = (best["sj"] - base_j) * res
    ok = best["overlap"] > 0.85 and best["err"] < 0.35
    return {"ok": bool(ok), "dx": round(dx, 3), "dy": round(dy, 3), "overlap": round(best["overlap"], 3),
            "err": round(best["err"], 3), "moved": bool(abs(dx) > 0.01 or abs(dy) > 0.01)}


def _score(R, G, si, sj):
    """Ref cell (j, i) lands on grid cell (j + sj, i + si)."""
    ny, nx = R.shape
    gy, gx = G.shape
    j0, j1 = max(0, -sj), min(ny, gy - sj)
    i0, i1 = max(0, -si), min(nx, gx - si)
    if j1 <= j0 or i1 <= i0:
        return None
    r = R[j0:j1, i0:i1]
    q = G[j0 + sj:j1 + sj, i0 + si:i1 + si]
    fr = np.isfinite(r)
    both = fr & np.isfinite(q)
    n_ref = int(np.isfinite(R).sum())
    if both.sum() < 10:
        return None
    overlap = both.sum() / max(1, n_ref)
    # height error: median abs difference of the top surface (the slicer rounds to layers)
    err = float(np.median(np.abs(r[both] - q[both])))
    return {"overlap": float(overlap), "err": err}


# ------------------------------------------------------------------ apply coats

def _hex(c: str) -> np.ndarray:
    c = (c or "#888888").lstrip("#")
    try:
        return np.array([int(c[i:i + 2], 16) for i in (0, 2, 4)], float)
    except ValueError:
        return np.array([136, 136, 136], float)


def slot_map(coat_colors: list[str], job_colors: list[str]) -> dict[int, int]:
    """Coat slot → job slot: same index if the colour matches, else the nearest colour."""
    out = {}
    jc = [_hex(c) for c in job_colors]
    for i, c in enumerate(coat_colors):
        if not jc:
            out[i] = i
            continue
        cc = _hex(c)
        if i < len(jc) and np.linalg.norm(jc[i] - cc) < 40:
            out[i] = i
            continue
        out[i] = int(np.argmin([np.linalg.norm(j - cc) for j in jc]))
    return out


def shift_design(design: dict, dx: float, dy: float, slots: dict[int, int]) -> dict:
    d = copy.deepcopy(design)
    for el in d.get("elements") or []:
        tf = el.get("tf")
        if isinstance(tf, dict):
            tf["x"] = float(tf.get("x", 0)) + dx
            tf["y"] = float(tf.get("y", 0)) + dy
        for key in ("slot",):
            if key in el and isinstance(el[key], int):
                el[key] = slots.get(el[key], el[key])
        props = el.get("props")
        if isinstance(props, dict) and isinstance(props.get("rndSlots"), list):
            props["rndSlots"] = [slots.get(s, s) for s in props["rndSlots"]]
    m = d.get("mask") or {}
    if isinstance(m.get("exclude"), list):
        m["exclude"] = [[p[0] + dx, p[1] + dy] for p in m["exclude"]]
    return d


def merge_coats(coats: list[dict]) -> dict:
    """Several coats → one design. Element order = coat order (later coats on top);
    mask, analysis and params come from the first coat."""
    if not coats:
        return {"version": 1, "elements": []}
    out = copy.deepcopy(coats[0])
    out["elements"] = []
    used = set()
    for c in coats:
        for el in c.get("elements") or []:
            el = copy.deepcopy(el)
            base, k = str(el.get("id", "e")), 1
            while el.get("id") in used:
                el["id"] = f"{base}_{k}"
                k += 1
            used.add(el.get("id"))
            out["elements"].append(el)
    return out
