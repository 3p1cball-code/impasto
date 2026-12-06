"""Multi-user mode behind an authenticating gateway (augenrahmen.de).

Without IMPASTO_GATE_KEY_FILE Impasto stays a single-user app: everything lives directly in DATA,
nothing is metered. With it, every /api request must carry

    X-Impasto-Gate      the shared key (the gateway sets it, clients never see it)
    X-Impasto-User      account id (positive integer)
    X-Impasto-Operator  "1" for the operator (no queue, all CPUs, no retention, larger uploads)
    X-Impasto-Tier      optional "creator": larger limits (IMPASTO_CREATOR_*), otherwise like any account

and each account gets its own folder DATA/u/<id>/. Heavy work runs through `work()`: accounts share
one compute slot pinned to a single CPU (operator: own lane, unpinned), each call is metered
(CPU seconds of the thread, wall time, waiting time) into DATA/usage/<YYYY-MM>.jsonl.
"""
from __future__ import annotations

import contextlib
import contextvars
import hmac
import json
import os
import re
import shutil
import threading
import time
from pathlib import Path

from fastapi import HTTPException

from .i18n import t as T
from .paths import DATA

_key_file = os.environ.get("IMPASTO_GATE_KEY_FILE", "").strip()
GATE_KEY = Path(_key_file).read_text().strip() if _key_file else ""
MULTI = bool(GATE_KEY)
# direct printing (FTPS/MQTT in the local network) only for a local single-user installation
PRINTER = os.environ.get("IMPASTO_PRINTER", "0" if MULTI else "1") == "1"

KEEP = {int(x) for x in re.findall(r"\d+", os.environ.get("IMPASTO_KEEP_USERS", ""))}
RETENTION_DAYS = float(os.environ.get("IMPASTO_RETENTION_DAYS", "7"))
USAGE_MONTHS = int(os.environ.get("IMPASTO_USAGE_MONTHS", "12"))
PUBLIC_CPU = os.environ.get("IMPASTO_PUBLIC_CPU", "")          # e.g. "1" → accounts compute on CPU 1 only
QUEUE_WAIT = float(os.environ.get("IMPASTO_QUEUE_WAIT", "120"))   # seconds an account waits for the slot
LIMITS = {   # per account (operator: None = unlimited)
    "upload_mb": float(os.environ.get("IMPASTO_UPLOAD_MB", "64")),
    "files": int(os.environ.get("IMPASTO_MAX_FILES", "20")),
    "storage_mb": float(os.environ.get("IMPASTO_STORAGE_MB", "400")),
}
CREATOR_LIMITS = {
    "upload_mb": float(os.environ.get("IMPASTO_CREATOR_UPLOAD_MB", "256")),
    "files": int(os.environ.get("IMPASTO_CREATOR_MAX_FILES", "100")),
    "storage_mb": float(os.environ.get("IMPASTO_CREATOR_STORAGE_MB", "3000")),
}
OPERATOR_UPLOAD_MB = 256

USER: contextvars.ContextVar[tuple[int, bool] | None] = contextvars.ContextVar("impasto_user", default=None)
TIER: contextvars.ContextVar[str] = contextvars.ContextVar("impasto_tier", default="")

_public_slot = threading.Semaphore(1)
_user_locks: dict[int, threading.Lock] = {}
_ul = threading.Lock()
_usage_lock = threading.Lock()
_running: dict[int, dict] = {}       # thread id → {user, kind, since, operator}
_waiting = 0
_wl = threading.Lock()


def same_key(given: str | None) -> bool:
    return bool(GATE_KEY) and hmac.compare_digest((given or "").encode(), GATE_KEY.encode())


def bind(headers) -> str | None:
    """Middleware: checks the gateway headers and remembers the account. Returns an error text
    (→ 403) or None."""
    if not MULTI:
        return None
    if not same_key(headers.get("x-impasto-gate")):
        return "gateway key missing"
    uid = headers.get("x-impasto-user", "")
    if not re.fullmatch(r"[1-9]\d{0,9}", uid):
        return "account missing"
    USER.set((int(uid), headers.get("x-impasto-operator") == "1"))
    TIER.set("creator" if headers.get("x-impasto-tier") == "creator" else "")
    return None


def current() -> tuple[int, bool]:
    u = USER.get()
    return u if u else (0, True)          # single-user mode behaves like the operator


def is_operator() -> bool:
    return current()[1]


def root() -> Path:
    """Data folder of the current account."""
    if not MULTI:
        return DATA
    uid, _ = current()
    if not uid:
        raise HTTPException(403)
    d = DATA / "u" / str(uid)
    d.mkdir(parents=True, exist_ok=True)
    return d


def limits() -> dict | None:
    if is_operator():
        return None
    return dict(CREATOR_LIMITS if TIER.get() == "creator" else LIMITS)


def upload_limit_bytes() -> int:
    lim = limits()
    return int((lim["upload_mb"] if lim else OPERATOR_UPLOAD_MB) * 1024 * 1024)


def _files_of(d: Path):
    return [p for p in d.iterdir() if p.is_dir() and re.fullmatch(r"[0-9a-f]{12}", p.name)] if d.exists() else []


def _size(d: Path) -> int:
    return sum(f.stat().st_size for f in d.rglob("*") if f.is_file())


def check_room(new_bytes: int, fid: str):
    """Before storing an upload: number of files and storage of the account."""
    lim = limits()
    if not lim:
        return
    d = root()
    files = [p for p in _files_of(d) if p.name != fid]
    if len(files) >= lim["files"]:
        raise HTTPException(409, T("error.quota_files", n=lim["files"]))
    if (_size(d) + new_bytes) > lim["storage_mb"] * 1024 * 1024:
        raise HTTPException(409, T("error.quota_storage", mb=int(lim["storage_mb"])))


def touch(d: Path):
    """Remember the last use of a file (retention counts from here)."""
    try:
        f = d / ".used"
        if not f.exists() or time.time() - f.stat().st_mtime > 600:
            f.touch()
    except OSError:
        pass


def _pin(cpus):
    try:
        old = os.sched_getaffinity(0)
        os.sched_setaffinity(0, cpus)          # pid 0 = this thread on Linux
        return old
    except (AttributeError, OSError, ValueError):
        return None


@contextlib.contextmanager
def work(kind: str, size: int = 0):
    """Heavy computation: queue, CPU pinning and metering."""
    global _waiting
    uid, op = current()
    t_wait = time.time()
    held = []
    if MULTI and not op:
        with _ul:
            lock = _user_locks.setdefault(uid, threading.Lock())
        with _wl:
            _waiting += 1
        try:
            if not lock.acquire(timeout=QUEUE_WAIT):
                raise HTTPException(429, T("error.busy_user"))
            held.append(lock)
            if not _public_slot.acquire(timeout=QUEUE_WAIT):
                raise HTTPException(503, T("error.busy"))
            held.append(_public_slot)
        except BaseException:
            for h in reversed(held):
                h.release()
            raise
        finally:
            with _wl:
                _waiting -= 1
    waited = time.time() - t_wait
    old = _pin({int(PUBLIC_CPU)}) if MULTI and not op and PUBLIC_CPU.isdigit() else None
    tid = threading.get_ident()
    _running[tid] = {"user": uid, "kind": kind, "since": time.time(), "operator": op}
    c0, w0, ok = time.thread_time(), time.time(), False
    try:
        yield
        ok = True
    finally:
        cpu, wall = time.thread_time() - c0, time.time() - w0
        _running.pop(tid, None)
        if old is not None:
            _pin(old)
        for h in reversed(held):
            h.release()
        if MULTI:
            record({"t": round(w0, 1), "u": uid, "op": op, "kind": kind, "cpu": round(cpu, 3),
                    "wall": round(wall, 3), "wait": round(waited, 3), "bytes": int(size), "ok": ok})


def _usage_dir() -> Path:
    d = DATA / "usage"
    d.mkdir(exist_ok=True)
    return d


def record(rec: dict):
    try:
        with _usage_lock, open(_usage_dir() / time.strftime("%Y-%m.jsonl", time.gmtime(rec["t"])), "a") as fh:
            fh.write(json.dumps(rec) + "\n")
    except OSError as ex:
        print(f"[usage] {ex}", flush=True)


def usage(since: float):
    out = []
    for f in sorted(_usage_dir().glob("*.jsonl")):
        y, m = map(int, f.stem.split("-"))
        if time.mktime((y, m, 1, 0, 0, 0, 0, 0, 0)) < since - 32 * 86400:
            continue
        for ln in f.read_text().splitlines():
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            if r.get("t", 0) >= since:
                out.append(r)
    return out


def stats(days: float = 1.0) -> dict:
    """For the operations dashboard: what runs now, what ran, how much is stored."""
    now = time.time()
    recs = usage(now - days * 86400)
    by_kind, by_user = {}, {}
    for r in recs:
        k = by_kind.setdefault(r["kind"], {"jobs": 0, "cpu": 0.0, "wall": 0.0, "wait": 0.0, "failed": 0})
        k["jobs"] += 1; k["cpu"] += r["cpu"]; k["wall"] += r["wall"]; k["wait"] += r.get("wait", 0)
        k["failed"] += 0 if r.get("ok", True) else 1
        u = by_user.setdefault(str(r["u"]), {"jobs": 0, "cpu": 0.0, "bytes": 0, "operator": r.get("op", False)})
        u["jobs"] += 1; u["cpu"] += r["cpu"]; u["bytes"] += r.get("bytes", 0)
    users = [p for p in (DATA / "u").iterdir() if p.is_dir()] if (DATA / "u").exists() else []
    files = sum(len(_files_of(p)) for p in users)
    return {
        "multi": MULTI, "public_cpu": PUBLIC_CPU or None, "limits": LIMITS, "creator_limits": CREATOR_LIMITS,
        "retention_days": RETENTION_DAYS,
        "running": [{"user": v["user"], "kind": v["kind"], "seconds": round(now - v["since"], 1),
                     "operator": v["operator"]} for v in list(_running.values())],
        "waiting": _waiting, "days": days,
        "jobs": len(recs), "cpu": round(sum(r["cpu"] for r in recs), 1),
        "by_kind": by_kind, "by_user": by_user,
        "storage": {"accounts": len(users), "files": files,
                    "bytes": sum(_size(p) for p in users)},
    }


def delete_user(uid: int) -> dict:
    """Account deleted on augenrahmen.de: files, designs and usage records go."""
    d = DATA / "u" / str(int(uid))
    removed = d.exists()
    if removed:
        shutil.rmtree(d)
    n = 0
    with _usage_lock:
        for f in _usage_dir().glob("*.jsonl"):
            lines = f.read_text().splitlines()
            keep = [ln for ln in lines if f'"u": {int(uid)},' not in ln]
            if len(keep) != len(lines):
                n += len(lines) - len(keep)
                f.write_text("".join(ln + "\n" for ln in keep))
    return {"files": removed, "usage_records": n}


def cleanup() -> dict:
    """Files of accounts are deleted RETENTION_DAYS after their last use; usage records after
    USAGE_MONTHS. The operator's accounts (IMPASTO_KEEP_USERS) keep their files."""
    if not MULTI:
        return {}
    gone, cutoff = 0, time.time() - RETENTION_DAYS * 86400
    for ud in (DATA / "u").iterdir() if (DATA / "u").exists() else []:
        if not ud.is_dir() or not ud.name.isdigit() or int(ud.name) in KEEP:
            continue
        for fd in _files_of(ud):
            stamps = [p.stat().st_mtime for p in (fd / ".used", fd / "meta.json") if p.exists()]
            if max(stamps or [0]) < cutoff:
                shutil.rmtree(fd, ignore_errors=True)
                gone += 1
        with contextlib.suppress(OSError):
            ud.rmdir()                       # only if empty
    old = 0
    keep_from = time.gmtime(time.time() - USAGE_MONTHS * 31 * 86400)
    for f in _usage_dir().glob("*.jsonl"):
        y, m = map(int, f.stem.split("-"))
        if (y, m) < (keep_from.tm_year, keep_from.tm_mon):
            f.unlink(); old += 1
    return {"files": gone, "usage_months": old}


def migrate_legacy():
    """Single-user data (DATA/<fid>) belongs to the operator's account once the gateway is on."""
    if not MULTI:
        return
    owner = os.environ.get("IMPASTO_LEGACY_USER", "")
    legacy = _files_of(DATA)
    if not legacy or not owner.isdigit():
        return
    dest = DATA / "u" / owner
    dest.mkdir(parents=True, exist_ok=True)
    for d in legacy:
        if not (dest / d.name).exists():
            d.rename(dest / d.name)
    print(f"[accounts] {len(legacy)} files moved to account {owner}", flush=True)


def start_cleanup():
    if not MULTI:
        return

    def loop():
        while True:
            try:
                r = cleanup()
                if r.get("files") or r.get("usage_months"):
                    print(f"[cleanup] {r}", flush=True)
            except Exception as ex:          # never stop the loop
                print(f"[cleanup] {ex}", flush=True)
            time.sleep(3600)

    threading.Thread(target=loop, daemon=True).start()
