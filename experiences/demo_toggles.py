"""Admin on/off switches for demos (the Fleet page's toggles).

A demo that is switched off is taken out of everything a visitor can reach:
the menu and the overview (registry.rail_groups), its page and partial, its
hosted app document under /apps/<key>/, its public config, chat, and token
minting. Its agent stays registered, the same way the registry's `hidden`
flag never tore an agent down, so switching it back on is instant and a call
already in progress is never cut off.

Only demos a visitor could see are switchable. `hidden` entries (the hidden
buyer, the phone tree Pathfinder navigates, the QA caller) are internal
plumbing for other demos; switching one off would break the demo that needs
it, so they are never offered.

Reads are cached per process for a few seconds: the gates run on every page
load and token request, and the Fleet page is the only writer. A write clears
this process's cache at once; any other process catches up within the TTL.
"""
import threading
import time

import db as dbmod

TTL_SECONDS = 5.0

_lock = threading.Lock()
_cache = {"at": 0.0, "keys": frozenset(), "db": None}


def toggleable_keys() -> list[str]:
    """Registry keys an admin may switch, in registry order."""
    from experiences.registry import EXPERIENCES
    return [e["key"] for e in EXPERIENCES if not e.get("hidden")]


def _load() -> frozenset:
    from models import DemoSetting
    if dbmod.SessionLocal is None:
        return frozenset()
    s = dbmod.SessionLocal()
    try:
        rows = s.query(DemoSetting.key).filter(DemoSetting.enabled.is_(False)).all()
        return frozenset(r[0] for r in rows)
    finally:
        s.close()


def disabled_keys() -> frozenset:
    """Keys an admin has switched off. Fails open: if the database cannot be
    read, every demo stays on rather than the whole site going dark."""
    now = time.monotonic()
    with _lock:
        fresh = (_cache["db"] is dbmod.SessionLocal
                 and now - _cache["at"] < TTL_SECONDS)
        if fresh:
            return _cache["keys"]
    try:
        keys = _load()
    except Exception:
        keys = frozenset()
    with _lock:
        _cache.update(at=now, keys=keys, db=dbmod.SessionLocal)
    return keys


def is_off(key: str) -> bool:
    return key in disabled_keys()


def set_enabled(key: str, enabled: bool) -> None:
    from models import DemoSetting, utcnow
    if key not in toggleable_keys():
        raise KeyError(key)
    s = dbmod.SessionLocal()
    try:
        row = s.get(DemoSetting, key)
        if row is None:
            row = DemoSetting(key=key)
            s.add(row)
        row.enabled = bool(enabled)
        row.updated_at = utcnow()
        s.commit()
    finally:
        s.close()
    invalidate()


def invalidate() -> None:
    with _lock:
        _cache.update(at=0.0, db=None)
