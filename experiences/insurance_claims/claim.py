"""The auto claim, as a state machine in code.

Code, not the prompt, decides the question order, validates and normalizes
every answer, and enforces the safety rule. The agent's two tools
(record_claim_detail, file_claim) call into ClaimStore; what they return is the
next instruction for Riley. The page renders ClaimStore.state(), never the
model's text.

State is keyed by the conversation's root id (chat-abc, chat-abc.1 ... share
one), so a claim continues across chat, call and back. In process, pruned like
legs: 3h idle, at most 2000 claims.
"""
import difflib
import re
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from experiences.insurance_claims.legs import MAX_AGE_SECONDS, MAX_ROOTS, root_of

MAX_VALUE = 200  # answers are visitor-authored; cap what is stored and echoed

SAFETY_ALERT = "Call 911 now if anyone is hurt or in danger. We'll be here when you're safe."
TOW_STEP = "Tow and rental arranged"

WHAT_HAPPENED = ["Rear-ended by another car", "I hit another car", "Hit while parked", "Hit-and-run",
                 "Hit an object or animal", "Weather or hail", "Other"]
OTHER_PARTY = ["I have their info", "They left or I don't have it", "No other vehicle"]
PHOTOS = ["Text me an upload link", "I'll add photos later"]
# How a recorded choice reads on the claim card (the stored value stays the option).
CHOICE_DISPLAY = {
    "I have their info": "Other driver's info collected",
    "They left or I don't have it": "Other driver's info missing",
    "No other vehicle": "No other vehicle involved",
    "Text me an upload link": "Photo upload link requested",
    "I'll add photos later": "Adding photos later",
}
# The review summary's clause for each "what happened" option.
WHAT_CLAUSE = {
    "Rear-ended by another car": "you were rear-ended by another car",
    "I hit another car": "you hit another car",
    "Hit while parked": "your parked car was hit",
    "Hit-and-run": "it was a hit-and-run",
    "Hit an object or animal": "you hit an object or animal",
    "Weather or hail": "the car was damaged by weather or hail",
}

# Free text to an option: first rule whose substring appears wins, so order the
# specific phrases before the general ones.
_WHAT_RULES = [
    (3, ("hit and run", "hit-and-run", "hit & run", "drove off", "fled", "took off", "ran off")),
    (2, ("parked", "parking lot", "was parked")),
    (0, ("rear-end", "rear end", "rearended", "from behind", "rear ended", "behind me")),
    (5, ("hail", "storm", "weather", "flood", "snow", "ice", "icy", "wind", "lightning", "tree fell")),
    (4, ("deer", "animal", "pole", "tree", "guardrail", "fence", "wall", "curb", "object", "post",
         "mailbox", "debris", "dog", "cat")),
    (1, ("i hit", "i rear", "i backed", "i ran into", "i slid", "my fault", "i crashed")),
]
_PARTY_RULES = [
    (2, ("no other", "single", "alone", "only me", "just me", "only my car", "just my car", "my car only", "no vehicle", "none")),
    (1, ("left", "fled", "ran", "drove off", "don't have", "dont have", "do not have", "no info",
         "didn't get", "didnt get", "unknown", "don't know", "dont know", "not have")),
    (0, ("have", "got", "exchanged", "info", "yes", "swapped", "their")),
]
_PHOTO_RULES = [
    (1, ("later", "not now", "skip", "will add", "i'll add", "ill add", "afterwards", "not")),
    (0, ("text", "link", "upload", "now", "send", "yes", "sure")),
]

_YES = {"yes", "y", "yeah", "yep", "yup", "yea", "sure", "correct", "true", "ok", "okay", "absolutely",
        "affirmative", "definitely", "please", "right", "indeed"}
_NO = {"no", "n", "nope", "nah", "not", "false", "negative", "none", "nobody", "never", "nothing"}


@dataclass(frozen=True)
class Field:
    id: str
    label: str
    question: str
    kind: str                      # yesno | choice | select | datetime | text
    options: tuple = ()
    placeholder: str = ""
    display: tuple = ()            # (yes, no) display text for a yesno field


FIELDS = (
    Field("safe", "Everyone safe", "Is everyone safe right now?", "yesno",
          display=("Everyone is safe", "Someone may be in danger")),
    Field("injuries", "Injuries", "Was anyone injured, even slightly?", "yesno",
          display=("Someone was injured", "No one was hurt")),
    Field("when", "Date and time", "When did the accident happen?", "datetime",
          options=("Today", "Yesterday"), placeholder="Date and time"),
    Field("where", "Location", "Where did it happen?", "text", placeholder="Street, city, or intersection"),
    Field("what_happened", "What happened", "What happened?", "select", options=tuple(WHAT_HAPPENED)),
    Field("drivable", "Car drivable", "Is your car drivable?", "yesno",
          display=("Drivable", "Not drivable, needs a tow")),
    Field("other_party", "Other driver", "Was another vehicle involved, and do you have the other driver's info?",
          "choice", options=tuple(OTHER_PARTY)),
    Field("police", "Police report", "Was a police report filed?", "yesno",
          display=("Report filed", "No police report")),
    Field("photos", "Photos", "Would you like an upload link texted to you for photos of the damage?",
          "choice", options=tuple(PHOTOS)),
)
BY_ID = {f.id: f for f in FIELDS}
FIELD_IDS = [f.id for f in FIELDS]
CONFIRM = "confirm"           # the review step's pseudo-field: yes files, no asks what to change
TOOL_FIELDS = FIELD_IDS + [CONFIRM]
CONFIRM_QUESTION = "Shall I file this claim?"
SAFE_AGAIN_QUESTION = "Let me know when everyone is safe. Is everyone safe now?"
CHANGE_QUESTION = "Which detail would you like to change?"


# -- normalization ----------------------------------------------------------


def _clean(value) -> str:
    return " ".join(str(value if value is not None else "").split())[:MAX_VALUE]


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z']+", text.lower())


def _yesno(text: str) -> str | None:
    words = _words(text)
    if not words:
        return None
    if words[0] in _NO:
        return "no"
    if words[0] in _YES:
        return "yes"
    if any(w in _NO for w in words) and not any(w in _YES for w in words):
        return "no"
    if any(w in _YES for w in words) and not any(w in _NO for w in words):
        return "yes"
    return None


def _match(text: str, options, rules) -> str | None:
    low = text.lower()
    for opt in options:
        if low == opt.lower():
            return opt
    for idx, needles in rules:
        # Word-start match that tolerates common endings: "rear-end" also matches
        # "rear-ended", "flood" matches "flooded", "park" matches "parked".
        if any(re.search(r"\b" + re.escape(n) + r"(?:s|d|ed|ing)?\b", low) for n in needles):
            return options[idx]
    close = difflib.get_close_matches(text.lower(), [o.lower() for o in options], n=1, cutoff=0.6)
    if close:
        return next(o for o in options if o.lower() == close[0])
    return None


_ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}))?")


def _when(text: str) -> dict:
    """Raw text as given, plus a normalized ISO value when it is one the browser
    sent (YYYY-MM-DD[THH:MM]) or Today / Yesterday."""
    out = {"value": text, "display": text[:1].upper() + text[1:], "iso": None}
    low = text.lower()
    today = date.today()
    if low in ("today", "yesterday"):
        day = today if low == "today" else today - timedelta(days=1)
        out["iso"] = day.isoformat()
        return out
    m = _ISO.match(text)
    if m:
        try:
            parsed = datetime(int(m[1]), int(m[2]), int(m[3]), int(m[4] or 0), int(m[5] or 0))
        except ValueError:
            return out
        out["iso"] = parsed.isoformat(timespec="minutes") if m[4] else parsed.date().isoformat()
        stamp = parsed.strftime("%b %-d, %Y") + (parsed.strftime(", %-I:%M %p") if m[4] else "")
        out["display"] = stamp
    return out


def normalize(field: Field, raw) -> tuple[dict | None, str]:
    """(stored answer, "") or (None, why it was refused)."""
    text = _clean(raw)
    if not text:
        return None, "empty answer"
    if field.kind == "yesno":
        v = _yesno(text)
        if v is None:
            return None, "not a yes or a no"
        return {"value": v, "display": field.display[0 if v == "yes" else 1], "iso": None}, ""
    if field.kind == "datetime":
        return _when(text), ""
    if field.kind == "select":
        opt = _match(text, field.options[:-1], _WHAT_RULES) or "Other"
        return {"value": opt, "display": opt if opt != "Other" else f"Other: {text}", "iso": None}, ""
    if field.kind == "choice":
        rules = _PARTY_RULES if field.id == "other_party" else _PHOTO_RULES
        opt = _match(text, field.options, rules)
        if opt is None:
            return None, "not one of the options"
        return {"value": opt, "display": CHOICE_DISPLAY.get(opt, opt), "iso": None}, ""
    return {"value": text, "display": text, "iso": None}, ""


# -- the store --------------------------------------------------------------


@dataclass
class Result:
    ok: bool
    text: str   # the next instruction for the agent


def _ui(field: Field) -> dict:
    ui = {"type": field.kind}
    if field.options:
        ui["options"] = list(field.options)
    if field.placeholder:
        ui["placeholder"] = field.placeholder
    return ui


class _Claim:
    def __init__(self) -> None:
        self.answers: dict[str, dict] = {}
        self.confirm: str | None = None      # None | "no" (changing a detail) | "yes"
        self.filed: dict | None = None


class ClaimStore:
    """Every conversation's claim, keyed by root id. Thread-safe; pruned lazily."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._claims: dict[str, _Claim] = {}
        self._touched: dict[str, float] = {}

    # -- internals ---------------------------------------------------------

    def _prune(self) -> None:
        """Call with the lock held."""
        now = time.time()
        stale = {r for r, t in self._touched.items() if now - t > MAX_AGE_SECONDS}
        over = len(self._touched) - len(stale) - MAX_ROOTS
        if over > 0:
            live = sorted((t, r) for r, t in self._touched.items() if r not in stale)
            stale.update(r for _, r in live[:over])
        for r in stale:
            self._touched.pop(r, None)
            self._claims.pop(r, None)

    def _get(self, conversation_id: str, create: bool) -> _Claim | None:
        root = root_of(conversation_id)
        self._prune()
        claim = self._claims.get(root)
        if claim is None and create:
            claim = self._claims[root] = _Claim()
        if claim is not None:
            self._touched[root] = time.time()
        return claim

    @staticmethod
    def _current(claim: _Claim) -> Field | None:
        # Someone not safe pauses the whole claim on the safety question.
        if ClaimStore._paused(claim):
            return BY_ID["safe"]
        return next((f for f in FIELDS if f.id not in claim.answers), None)

    @staticmethod
    def _paused(claim: _Claim) -> bool:
        safe = claim.answers.get("safe")
        return bool(safe and safe["value"] == "no")

    @staticmethod
    def _summary(claim: _Claim) -> str:
        a = claim.answers
        what = a["what_happened"]
        clause = WHAT_CLAUSE.get(what["value"], what["display"].replace("Other: ", "").rstrip("."))
        hurt = "someone was injured" if a["injuries"]["value"] == "yes" else "no one was hurt"
        car = "the car is drivable" if a["drivable"]["value"] == "yes" else "the car needs a tow"
        report = "a police report was filed" if a["police"]["value"] == "yes" else "no police report was filed"
        return (f"{a['when']['display']} at {a['where']['display']}, {clause}; "
                f"{hurt}, {car}, and {report}.")

    @staticmethod
    def _next_steps(claim: _Claim) -> list[str]:
        steps = ["An adjuster will call you within one business day to walk through the claim."]
        if claim.answers["drivable"]["value"] == "no":
            steps.append(TOW_STEP)
        if claim.answers["photos"]["value"] == FIELDS[-1].options[0]:
            steps.append("An upload link for photos of the damage would be texted to you (demo: nothing is sent).")
        else:
            steps.append("Add photos of the damage whenever you are ready; the adjuster will ask for them.")
        steps.append("Keep any repair estimates and receipts for the adjuster.")
        return steps

    def _alert(self, claim: _Claim) -> dict | None:
        safe = claim.answers.get("safe")
        if safe and safe["value"] == "no":
            return {"level": "danger", "text": SAFETY_ALERT}
        return None

    # -- tools -------------------------------------------------------------

    def record(self, conversation_id: str, field_id: str, value) -> Result:
        with self._lock:
            claim = self._get(conversation_id, create=True)
            if claim.filed:
                return Result(False, f"The claim is already filed as {claim.filed['number']}. "
                                     "Do not record anything more; tell the visitor it is filed.")
            if field_id == CONFIRM:
                return self._record_confirm(claim, value)
            field = BY_ID.get(field_id)
            if field is None:
                return Result(False, "Unknown field. Use one of: " + ", ".join(TOOL_FIELDS) + ".")
            if self._paused(claim) and field.id != "safe":
                return Result(False, "Do not continue the claim: the visitor said someone is not safe. "
                                     f"Repeat: \"{SAFETY_ALERT}\" and ask: {SAFE_AGAIN_QUESTION}")
            current = self._current(claim)
            if current and FIELD_IDS.index(field.id) > FIELD_IDS.index(current.id):
                return Result(False, f"Not yet. Ask this first: {current.question}")
            stored, why = normalize(field, value)
            if stored is None:
                return Result(False, f"Could not use that answer ({why}). Ask again: {field.question}"
                              + (" Options: " + "; ".join(field.options) + "." if field.options else ""))
            claim.answers[field.id] = stored
            if claim.confirm is not None:
                claim.confirm = None  # a detail changed: review again
            return Result(True, self._after(claim, field))

    def _record_confirm(self, claim: _Claim, value) -> Result:
        if self._current(claim):
            return Result(False, f"Not yet. Ask this first: {self._current(claim).question}")
        answer = _yesno(_clean(value))
        if answer is None:
            return Result(False, f"Could not read that as yes or no. Ask again: {CONFIRM_QUESTION}")
        if answer == "yes":
            claim.confirm = "yes"
            return Result(True, "Confirmed. Call file_claim now.")
        claim.confirm = "no"
        labels = "; ".join(f"{f.label} ({f.id})" for f in FIELDS)
        return Result(True, f"Ask: {CHANGE_QUESTION} The details are: {labels}. When they choose one, ask "
                            "that detail's question again and record the new answer with record_claim_detail.")

    def _after(self, claim: _Claim, field: Field) -> str:
        if field.id == "safe" and claim.answers["safe"]["value"] == "no":
            return (f"Recorded. Say exactly this, then stop and wait for their reply: \"{SAFETY_ALERT}\" "
                    "When they say they are safe, record safe as yes and continue.")
        nxt = self._current(claim)
        if nxt:
            return f"Recorded. Next ask: {nxt.question}"
        return (f"Recorded. Every detail is in. Read the visitor this one-sentence summary: "
                f"\"{self._summary(claim)}\" Then ask: {CONFIRM_QUESTION} Record their answer with "
                "record_claim_detail field confirm.")

    def file(self, conversation_id: str) -> Result:
        with self._lock:
            claim = self._get(conversation_id, create=True)
            if claim.filed:
                return Result(True, self._filed_text(claim))
            missing = self._current(claim)
            if missing:
                return Result(False, f"Not ready: {missing.label} is still missing. Ask: {missing.question}")
            if claim.confirm != "yes":
                return Result(False, f"Not ready: the visitor has not confirmed. Ask: {CONFIRM_QUESTION}")
            today = date.today()
            claim.filed = {
                "number": f"HP-{today:%y%m%d}-{secrets.randbelow(10000):04d}",
                "filed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "next_steps": self._next_steps(claim),
            }
            return Result(True, self._filed_text(claim))

    @staticmethod
    def _filed_text(claim: _Claim) -> str:
        f = claim.filed
        return (f"Claim filed. The claim number is {f['number']}: read it to the visitor exactly, one "
                f"character group at a time. Then tell them the next steps: " + " ".join(f["next_steps"]))

    # -- the page ----------------------------------------------------------

    def state(self, conversation_id: str) -> dict:
        with self._lock:
            claim = self._get(conversation_id, create=False) or _Claim()
            current = self._current(claim)
            fields = []
            for f in FIELDS:
                done = claim.answers.get(f.id)
                if f.id == "safe" and self._paused(claim):
                    status = "current"   # answered "no": the claim waits here
                elif done:
                    status = "done"
                elif claim.filed is None and current is f:
                    status = "current"
                else:
                    status = "pending"
                row = {"id": f.id, "label": f.label, "status": status,
                       "value": done["value"] if done else None,
                       "display": done["display"] if done else None}
                if done and done.get("iso"):
                    row["iso"] = done["iso"]
                fields.append(row)
            nxt = None
            if claim.filed:
                pass
            elif current and self._paused(claim):
                nxt = {"field": "safe", "question": SAFE_AGAIN_QUESTION,
                       "ui": {"type": "yesno", "options": ["Yes, we're safe now", "Not yet"]}}
            elif current:
                nxt = {"field": current.id, "question": current.question, "ui": _ui(current)}
            elif claim.confirm == "no":
                nxt = {"field": "change", "question": CHANGE_QUESTION,
                       "ui": {"type": "select", "options": [f.label for f in FIELDS]}}
            else:
                nxt = {"field": CONFIRM, "question": CONFIRM_QUESTION, "summary": self._summary(claim),
                       "ui": {"type": "yesno"}}
            return {"fields": fields, "next": nxt, "alert": self._alert(claim), "claim": claim.filed}
