"""Push a clicked move into the live call so Sigmond says it right away.

Upstream's nudge_ai_move (c36cd07): after a board click, inject the move
into the AI session with calling.ai_message, using absolute USER/AGENT
labels so attribution cannot flip; on success the moves count as narrated
and check_board_moves will not repeat them; on any failure they stay queued
for that poll. tryit change: the REST client is built from the same
credentials the visitor's call was minted on (their connected space, else
the house space), and the call id is the one the agent learned server-side
from that call's own SWAIG requests -- a visitor can only nudge the call
bound to their own game.
"""
import logging
import threading

from experiences.chess import state as store

logger = logging.getLogger(__name__)


def message_for(user_san, agent_san):
    reply = f" You, the AGENT, already replied {agent_san}." if agent_san else ""
    return ("CHESS BOARD UPDATE (this is NOT speech from the user). "
            f"The USER moved {user_san} by clicking the board." + reply + " "
            f"Announce this now: say the USER played {user_san}"
            + (f" and you played {agent_san}" if agent_san else "") + ", then keep "
            "watching the board. Do NOT call make_move - it is already applied.")


def _push(creds, gid, call_id, user_san, agent_san):
    try:
        from swx import provision
        provision.client_for(creds).calling.ai_message(
            call_id, message_text=message_for(user_san, agent_san), role="system")
    except Exception as e:
        logger.info("chess nudge failed for %s: %s", call_id, type(e).__name__)
        return False
    with store.locked(gid) as st:
        if st is not None:
            delivered = [s for s in (user_san, agent_san) if s]
            keep = []
            for row in st["pending"]:
                if row["san"] in delivered:
                    delivered.remove(row["san"])
                else:
                    keep.append(row)
            st["pending"] = keep
    return True


def push_async(creds, gid, call_id, user_san, agent_san):
    """Fire and forget; never blocks or fails the move."""
    if not (creds and call_id and user_san):
        return None
    t = threading.Thread(target=_push, args=(creds, gid, call_id, user_san, agent_san),
                         daemon=True, name="chess-nudge")
    t.start()
    return t
