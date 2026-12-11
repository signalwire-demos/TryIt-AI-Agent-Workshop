import pathlib

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse

# Re-exported for anything still importing it from here; the console's
# six pages all use admin.auth directly.
from admin.auth import check_admin_auth as _check_admin_auth  # noqa: F401

router = APIRouter()

_WEB_DIR = pathlib.Path(__file__).resolve().parent.parent / "web"


# Browsers, crawlers and the iOS home screen ask the site root for these no
# matter what the page links, so a bare /favicon.ico 404 left tryit with no tab
# icon. The mark is the SignalWire logo's four strokes, cut from the brand
# asset builder's full logo SVG.
_ROOT_ICONS = {
    "/favicon.ico": ("favicon.ico", "image/x-icon"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
    "/apple-touch-icon.png": ("apple-touch-icon.png", "image/png"),
}


def _root_icon(name: str, media_type: str):
    def serve():
        return FileResponse(_WEB_DIR / name, media_type=media_type,
                            headers={"Cache-Control": "public, max-age=86400"})
    return serve


for _path, (_name, _type) in _ROOT_ICONS.items():
    router.add_api_route(_path, _root_icon(_name, _type), methods=["GET"],
                         include_in_schema=False)


def _workshop_context(request: Request) -> dict:
    from experiences.registry import rail_groups
    import sessions
    _sid, rec = sessions.current_session(request)
    settings = request.app.state.settings
    # The step cards print the SWML URL SignalWire actually fetches, so the
    # page needs the live basic-auth pair and canonical origin — the same three
    # inputs swx.provision.authed_url() builds the provisioned URL from.
    # Without them the cards would fall back to a placeholder credential and
    # the browser's own origin, which is not the URL SignalWire fetches.
    return {"session_id": request.state.session_id,
            "rail_groups": rail_groups(),
            "claimed": list(rec.get("claimed", [])),
            "swml_app_url": settings.app_url or "",
            "swml_auth_user": settings.swml_auth_user or "",
            "swml_auth_password": settings.swml_auth_password or ""}


@router.get("/")
def home(request: Request):
    return request.app.state.templates.TemplateResponse(
        request, "workshop.html", _workshop_context(request))


@router.get("/staging")
def staging_workshop(request: Request):
    """The "Ask SignalWire" workshop, for A/B testing against / before it ships.

    Same page as /, with the guide versions in experiences/workshop_staging in
    place of the four Sigmond versions. Unlinked and noindex; set
    WORKSHOP_STAGING=0 to turn it off.
    """
    import os
    if os.getenv("WORKSHOP_STAGING", "1") == "0":
        raise HTTPException(status_code=404)
    from experiences.workshop_staging.steps_meta import staging_steps
    response = request.app.state.templates.TemplateResponse(
        request, "workshop.html",
        {**_workshop_context(request), "staging_steps": staging_steps(
            getattr(request.app.state, "staging_unavailable", ()))})
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


@router.get("/experiences")
def experiences_home(request: Request):
    from experiences.registry import EXPERIENCES, rail_groups
    import sessions
    _sid, rec = sessions.current_session(request)
    provision_ok = request.app.state.settings.stable_public_host
    from experiences.demo_toggles import disabled_keys
    off = disabled_keys()
    external_frames = {e["key"]: e["external_url"] for e in EXPERIENCES
                        if e.get("external_frame") and e["key"] not in off}
    return request.app.state.templates.TemplateResponse(
        request, "shell.html",
        {"session_id": request.state.session_id,
            "rail_groups": rail_groups(),
            "claimed": list(rec.get("claimed", [])),
         "initial_partial_name": "partials/overview_content.html",
         "provision_ok": provision_ok,
         "external_frames": external_frames})


@router.get("/experiences/{key}")
def experience_page(key: str, request: Request):
    from experiences.registry import get
    from experiences.demo_toggles import is_off
    entry = get(key)
    if not entry or entry.get("hidden") or is_off(key):
        raise HTTPException(status_code=404, detail="No such experience")
    if entry.get("hosted_ui"):
        return RedirectResponse("/apps/" + key + "/")
    if not entry["live"] and not entry.get("spotlight"):
        return RedirectResponse(entry["external_url"])
    provision_ok = request.app.state.settings.stable_public_host
    return request.app.state.templates.TemplateResponse(
        request, entry["template"],
        {"session_id": request.state.session_id, "exp": entry, "provision_ok": provision_ok})


@router.get("/experiences/{key}/partial")
def experience_partial(key: str, request: Request):
    from experiences.registry import get
    from experiences.demo_toggles import is_off
    entry = get(key)
    if not entry or entry.get("hidden") or is_off(key):
        raise HTTPException(status_code=404, detail="No such experience")
    if entry.get("hosted_ui"):
        return RedirectResponse("/apps/" + key + "/")
    if not entry["live"] and not entry.get("spotlight"):
        raise HTTPException(status_code=404)
    provision_ok = request.app.state.settings.stable_public_host
    return request.app.state.templates.TemplateResponse(
        request, f"partials/{key}_content.html",
        {"session_id": request.state.session_id, "exp": entry, "provision_ok": provision_ok})
