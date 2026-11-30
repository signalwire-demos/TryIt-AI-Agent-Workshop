"""Questions the guide could not answer, kept so a person can follow up.

record() never raises: a failed write must not turn into a failed tool call
on a live conversation. An escalation is also posted to
GUIDE_ESCALATION_WEBHOOK when that is set (a Slack incoming webhook, or
anything that takes {"text": ...}), off the request thread.
"""
from __future__ import annotations

import logging
import os
import threading

import requests

import db as dbmod
from models import GuideQuestion

log = logging.getLogger(__name__)


def session_id_from(raw_data: dict | None) -> str | None:
    try:
        from workshop import live_events
        return live_events.session_id_from_global_data(raw_data)
    except Exception:
        return None


def record(kind: str, question: str, raw_data: dict | None = None, *,
           name: str | None = None, contact: str | None = None,
           agent: str | None = None) -> bool:
    question = " ".join(str(question or "").split())[:2000]
    if not question or dbmod.SessionLocal is None:
        return False
    call_id = str((raw_data or {}).get("call_id") or "")[:64] or None
    s = dbmod.SessionLocal()
    try:
        s.add(GuideQuestion(kind=kind, question=question,
                            name=(name or "").strip()[:120] or None,
                            contact=(contact or "").strip()[:200] or None,
                            call_id=call_id, session_id=session_id_from(raw_data),
                            agent=agent))
        s.commit()
    except Exception:
        log.exception("guide question not recorded")
        return False
    finally:
        s.close()
    if kind == "escalated":
        _notify(question, name)
    return True


def _notify(question: str, name: str | None) -> None:
    url = os.getenv("GUIDE_ESCALATION_WEBHOOK", "").strip()
    if not url:
        return
    # Contacts live only in the questions table, never in a webhook or a log.
    text = (f"Workshop question for the SignalWire team from {name or 'a caller'}"
            f" (contact saved in admin): {question}")

    def post():
        try:
            requests.post(url, json={"text": text}, timeout=5)
        except Exception:
            log.warning("guide escalation webhook failed")

    threading.Thread(target=post, daemon=True).start()
