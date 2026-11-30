"""Basic-auth gate for the admin console.

Lifted verbatim from routes/pages.py when the console grew from one page to
six, so every page shares one implementation rather than each re-deriving it.
"""
import base64
import secrets

from fastapi import HTTPException, Request

_CHALLENGE = {"WWW-Authenticate": 'Basic realm="Showcase Admin"'}


def check_admin_auth(request: Request):
    settings = request.app.state.settings
    if not (settings.admin_password and settings.admin_email):
        raise HTTPException(status_code=503, detail="Admin not configured")
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("basic "):
        raise HTTPException(status_code=401, detail="Auth required",
                            headers=_CHALLENGE)
    try:
        user, _, pw = base64.b64decode(header.split(" ", 1)[1]).decode().partition(":")
    except Exception:
        raise HTTPException(status_code=401, detail="Bad auth header",
                            headers=_CHALLENGE)
    # Both compared before the AND so the timing does not reveal which failed.
    user_ok = secrets.compare_digest(user, settings.admin_email)
    pw_ok = secrets.compare_digest(pw, settings.admin_password)
    if not (user_ok & pw_ok):
        raise HTTPException(status_code=401, detail="Bad credentials",
                            headers=_CHALLENGE)
