"""Pure post-prompt normalization for the workshop review modal.

Ported from the SDK Workshop's call_store.py (normalize_post_prompt +
extract_* helpers, lines ~385-518 for the entry point). Unlike the donor,
these are PURE functions: no store/DB deps, no session-resolver hook, no
persistence. The showcase backend already knows which session/Call row a
payload belongs to (routes/workshop_api.py resolves that via the DB), so
this module's only job is turning a raw post-prompt webhook payload into
the normalized shape the SPA's review modal renders.
"""
import json
import math
import time


def _first(d, *keys):
    """Return the first present, truthy value among nested-safe top-level keys."""
    for k in keys:
        if isinstance(d, dict) and d.get(k):
            return d[k]
    return None


def _tool_call_values(call_log):
    """Per-function ordered lists of argument dicts and result strings.

    Neither lives in system-log metadata. Arguments come from the assistant's
    tool_calls and results from the `tool` entries, so they are collected in a
    pre-pass and paired to the system-log `function_call` entries by name and
    call order. Order matters: an agent that calls add_hints twice must not show
    the first call's arguments on both nodes.
    """
    args, results = {}, {}
    for e in call_log:
        if not isinstance(e, dict):
            continue
        role = e.get("role")
        if role == "assistant":
            for tc in (e.get("tool_calls") or []):
                fn = (tc or {}).get("function") or {}
                name = fn.get("name")
                if not name:
                    continue
                raw = fn.get("arguments")
                parsed = None
                if isinstance(raw, dict):
                    parsed = raw
                elif isinstance(raw, str) and raw.strip():
                    try:
                        parsed = json.loads(raw)
                    except (ValueError, TypeError):
                        parsed = None      # malformed args are not worth failing over
                args.setdefault(name, []).append(parsed)
        elif role == "tool":
            name = e.get("function_name")
            if name:
                content = e.get("content")
                results.setdefault(name, []).append(
                    content if isinstance(content, str) else None)
    return args, results


def _nth(bucket, name, n):
    """The nth recorded value for `name`, or None when it was not captured."""
    seq = bucket.get(name) or []
    return seq[n] if n < len(seq) else None


def extract_state_flow(raw_data):
    """Reconstruct the agent's step-machine flow from call_log system-log events.

    Follows postpromptviewer's extractStateFlow, which is the reference viewer
    for this payload: step_change entries become transitions, function_call
    entries become function nodes, session_start gives the initial step.

    It also keeps the detail the old version dropped, because that detail is
    what makes the chart worth looking at rather than a set of named boxes:
    per-call duration and real argument/result values, gather question-and-answer
    groups, how the call ended, and the counts the stat tiles read. All of it is
    already in the payload we receive; none of it needed a platform change.

    Defensive throughout: a missing key degrades to empty/None rather than
    raising, because this runs on a webhook payload we do not control.
    """
    raw_data = raw_data if isinstance(raw_data, dict) else {}
    call_log = raw_data.get("call_log")
    call_log = call_log if isinstance(call_log, list) else []

    arg_values, result_values = _tool_call_values(call_log)
    seen_calls = {}          # function name -> how many we have paired so far

    transitions, function_calls, initial_step = [], [], None
    gathers, attention_timeouts = [], []
    session_end, summarize, model = None, None, None
    open_gather = None

    for e in call_log:
        if not isinstance(e, dict) or e.get("role") != "system-log":
            continue
        md = e.get("metadata")
        md = md if isinstance(md, dict) else {}
        action = e.get("action")

        if action == "step_change":
            transitions.append({
                "from_step": md.get("from_step"),
                "from_index": md.get("from_index"),
                "to_step": md.get("to_step"),
                "to_index": md.get("to_index"),
                "trigger": md.get("trigger"),
                "context": md.get("context"),
                "timestamp": e.get("timestamp"),
                "content": e.get("content"),
            })
        elif action == "function_call":
            name = md.get("function")
            n = seen_calls.get(name, 0)
            seen_calls[name] = n + 1
            function_calls.append({
                "function": name,
                "native": md.get("native"),
                "step": md.get("step"),
                "step_index": md.get("step_index"),
                "timestamp": e.get("timestamp"),
                "duration_ms": md.get("duration_ms"),
                "arguments": _nth(arg_values, name, n),
                "result": _nth(result_values, name, n),
            })
        elif action == "session_start":
            if initial_step is None:
                initial_step = md.get("step")
            model = model or md.get("model")
        elif action == "gather_start":
            open_gather = {
                "step": md.get("step"), "step_index": md.get("step_index"),
                "output_key": md.get("output_key"),
                "total_questions": md.get("total_questions"),
                "answered": None, "completion_action": None, "questions": [],
            }
            gathers.append(open_gather)
        elif action == "gather_question":
            if open_gather is None:      # questions without a start still count
                open_gather = {"step": md.get("step"), "step_index": md.get("step_index"),
                               "output_key": None, "total_questions": None,
                               "answered": None, "completion_action": None,
                               "questions": []}
                gathers.append(open_gather)
            open_gather["questions"].append({
                "key": md.get("key"),
                "question_index": md.get("question_index"),
                "question_type": md.get("question_type"),
                "requires_confirm": md.get("requires_confirm"),
                "confirmed": None, "attempt": None,
            })
        elif action == "gather_answer" and open_gather is not None:
            idx = md.get("question_index")
            target = None
            for q in open_gather["questions"]:
                if q["question_index"] == idx or (idx is None and q["key"] == md.get("key")):
                    target = q
                    break
            if target is not None:
                target["confirmed"] = md.get("confirmed")
                target["attempt"] = md.get("attempt")
        elif action == "gather_complete":
            if open_gather is not None:
                open_gather["answered"] = md.get("answered")
                open_gather["completion_action"] = (
                    md.get("completion_action") or md.get("action"))
                open_gather["output_key"] = (
                    open_gather.get("output_key") or md.get("output_key"))
            open_gather = None
        elif action == "attention_timeout":
            attention_timeouts.append({"step": md.get("step"),
                                       "timeout_ms": md.get("timeout_ms")})
        elif action == "summarize_start":
            summarize = {"function": md.get("function"), "model": md.get("model")}
        elif action == "session_end":
            session_end = {"step": md.get("step"), "ended_by": md.get("ended_by"),
                           "reason": md.get("reason")}

    steps = {t.get(k) for t in transitions for k in ("from_step", "to_step")}
    steps.discard(None)
    if initial_step:
        steps.add(initial_step)
    triggers = [t.get("trigger") for t in transitions]

    return {
        "initial_step": initial_step,
        "transitions": transitions,
        "function_calls": function_calls,
        "gathers": gathers,
        "attention_timeouts": attention_timeouts,
        "session_end": session_end,
        "summarize": summarize,
        "model": model,
        "stats": {
            "transitions": len(transitions),
            "unique_steps": len(steps),
            "tool_calls": len(function_calls),
            "ai_initiated": triggers.count("ai_function"),
            "forced": triggers.count("webhook_action"),
            "gather_questions": sum(len(g["questions"]) for g in gathers),
        },
    }


def _us_to_sec(us):
    return (us or 0) / 1_000_000


def _mean(vals):
    return sum(vals) / len(vals) if vals else 0


def _percentile(vals, p):
    if not vals:
        return 0
    s = sorted(vals)
    idx = (p / 100) * (len(s) - 1)
    lo, hi = math.floor(idx), math.ceil(idx)
    if lo == hi:
        return s[lo]
    return s[lo] + (s[hi] - s[lo]) * (idx - lo)


def _word_count(s):
    return len(s.split()) if isinstance(s, str) and s.strip() else 0


def _num(x):
    return x if isinstance(x, (int, float)) else 0


def _sanitize_tps(v):
    return v if isinstance(v, (int, float)) and math.isfinite(v) and 0 < v < 1e9 else 0


def _rating(ms):
    """Response-time rating, same thresholds as postpromptviewer."""
    if not isinstance(ms, (int, float)):
        return None
    return ("Excellent" if ms < 1200 else "Good" if ms < 1800
            else "Fair" if ms < 2500 else "Needs Improvement")


def _headline_latency(e):
    """The user-perceived latency of a call_log entry: audio wins, then
    utterance, then raw LLM latency (postpromptviewer convention)."""
    return e.get("audio_latency") or e.get("utterance_latency") or e.get("latency") or 0


def extract_metrics(raw_data):
    """Compute headline call metrics from the post-prompt payload.

    Ported from postpromptviewer's computeMetrics. Defensive: missing data
    degrades to None/0, never raises.
    """
    raw_data = raw_data if isinstance(raw_data, dict) else {}
    cl = [e for e in (raw_data.get("call_log") or []) if isinstance(e, dict)]
    times = [t for t in (raw_data.get("times") or []) if isinstance(t, dict)]

    cs, ca = _num(raw_data.get("call_start_date")), _num(raw_data.get("call_answer_date"))
    a0, a1, ce = _num(raw_data.get("ai_start_date")), _num(raw_data.get("ai_end_date")), _num(raw_data.get("call_end_date"))
    durations = {
        "call_total_s": round(_us_to_sec((ce or a1) - cs), 1) if cs else None,
        "ai_session_s": round(_us_to_sec(a1 - a0), 1) if (a1 and a0) else None,
        "ring_s": round(_us_to_sec(ca - cs), 1) if (ca and cs) else None,
        "setup_s": round(_us_to_sec(a0 - ca), 1) if (a0 and ca) else None,
        "teardown_s": round(_us_to_sec(ce - a1), 1) if (ce and a1) else None,
    }

    assistant = [_headline_latency(e) for e in cl if e.get("role") == "assistant"
                 and (e.get("latency") is not None or e.get("audio_latency") is not None or e.get("utterance_latency") is not None)]
    tool = [(e.get("latency") or e.get("execution_latency") or 0) for e in cl
            if e.get("role") == "tool" and e.get("timestamp")]

    def stats(items):
        if not items:
            return None
        s = sorted(items)
        return {"avg": round(sum(items) / len(items)), "fastest": min(items), "slowest": max(items),
                "median": round(s[len(s) // 2]), "count": len(items),
                "under_target": sum(1 for t in items if t < 1200)}

    a_stats, t_stats = stats(assistant), stats(tool)
    ans_times = [t.get("answer_time") for t in times
                 if isinstance(t.get("answer_time"), (int, float)) and t["answer_time"] > 0 and t.get("response_word_count", 0) > 0]
    if a_stats:
        a_stats["p95"] = round(_percentile(ans_times, 95) * 1000) if ans_times else None
    avg = a_stats["avg"] if a_stats else None
    rating = _rating(avg) or "N/A"

    turns, last, total_words, by_role = 0, None, 0, {}
    for e in cl:
        r = e.get("role")
        by_role[r] = by_role.get(r, 0) + 1
        total_words += _word_count(e.get("content"))
        if r in ("user", "assistant") and r != last:
            turns += 1
            last = r
    agent_responses = sum(1 for e in cl if e.get("role") == "assistant"
                          and isinstance(e.get("content"), str) and e["content"].strip()
                          and _headline_latency(e))
    user_msgs = [e for e in cl if e.get("role") == "user"]
    confs = [e.get("confidence") for e in user_msgs if isinstance(e.get("confidence"), (int, float))]
    resp_wcs = [t.get("response_word_count", 0) for t in times if t.get("response_word_count", 0) > 0]
    conversation = {
        "turns": turns, "user_messages": len(user_msgs), "agent_responses": agent_responses,
        "total_words": total_words,
        "avg_response_words": round(_mean(resp_wcs)) if resp_wcs else 0,
        "asr_confidence_avg": round(_mean(confs) * 100, 1) if confs else None,
        "by_role": by_role,
    }

    tps = [_sanitize_tps(t.get("tps")) for t in times]
    tps = [v for v in tps if v > 0]
    tokens = {
        "input": raw_data.get("total_input_tokens"), "output": raw_data.get("total_output_tokens"),
        "avg_tps": round(_mean(tps)) if tps else 0, "peak_tps": round(max(tps)) if tps else 0,
        "wire_input": raw_data.get("total_wire_input_tokens"), "wire_output": raw_data.get("total_wire_output_tokens"),
    }

    swl = [e for e in (raw_data.get("swaig_log") or []) if isinstance(e, dict)]
    exec_l = [e.get("execution_latency") for e in cl if e.get("role") == "tool" and isinstance(e.get("execution_latency"), (int, float))]
    func_l = [e.get("function_latency") for e in cl if e.get("role") == "tool" and isinstance(e.get("function_latency"), (int, float))]
    action_types = set()
    for e in swl:
        resp = e.get("post_response") if isinstance(e.get("post_response"), dict) else {}
        for a in (resp.get("action") or []):
            if isinstance(a, dict):
                action_types.update(a.keys())
    swaig = {
        "total_calls": len(swl),
        "avg_execution_ms": round(_mean(exec_l)) if exec_l else None,
        "avg_function_ms": round(_mean(func_l)) if func_l else None,
        "action_types": len(action_types),
        "function_names": sorted({e.get("command_name") for e in swl if e.get("command_name")}),
    }

    tm = _num(raw_data.get("total_minutes"))
    billing = {
        "tts_chars": raw_data.get("total_tts_chars"), "tts_chars_per_min": raw_data.get("total_tts_chars_per_min"),
        "asr_minutes": raw_data.get("total_asr_minutes"), "total_minutes": raw_data.get("total_minutes"),
        "call_rate_per_min": round(turns / tm, 1) if tm else None,
    }

    return {"durations": durations, "latency": {"assistant": a_stats, "tool": t_stats},
            "rating": rating, "conversation": conversation, "tokens": tokens,
            "swaig": swaig, "billing": billing}


def extract_charts(raw_data):
    """Chart-ready series for the six Charts graphs. Formulas ported from
    postpromptviewer src/components/charts.js + lib/metrics/*. Defensive."""
    raw_data = raw_data if isinstance(raw_data, dict) else {}
    cl = [e for e in (raw_data.get("call_log") or []) if isinstance(e, dict)]
    times = [t for t in (raw_data.get("times") or []) if isinstance(t, dict)]

    # 1. Latency breakdown — one stacked row per assistant/tool entry with latency.
    breakdown, r_i, t_i = [], 0, 0
    for e in cl:
        role = e.get("role")
        if role not in ("assistant", "tool"):
            continue
        lat = e.get("latency") or 0
        ul = e.get("utterance_latency") or 0
        al = e.get("audio_latency") or 0
        total = al or ul or lat
        if not total:
            continue
        if role == "assistant":
            r_i += 1
            label = "R%d" % r_i
        else:
            t_i += 1
            label = "T%d" % t_i
        breakdown.append({"label": label, "role": role, "llm": lat,
                          "utterance": max(0, ul - lat), "audio": max(0, al - ul),
                          "total": total})

    def _mm(items):
        return ({"min": min(items), "avg": round(_mean(items)), "max": max(items)}
                if items else None)

    latency_stats = {
        "assistant": _mm([b["total"] for b in breakdown if b["role"] == "assistant"]),
        "tool": _mm([b["total"] for b in breakdown if b["role"] == "tool"]),
    }

    # 2. Tokens/s per turn — tool turns have no spoken words and <=1 token.
    tps = []
    for i, t in enumerate(times):
        is_tool = (t.get("response_word_count") or 0) == 0 and (t.get("tokens") or 0) <= 1
        tps.append({"label": ("T%d" if is_tool else "R%d") % (i + 1),
                    "tps": round(_sanitize_tps(t.get("tps"))),
                    "tokens": t.get("tokens") or 0, "is_tool": is_tool})

    # 3/4. ASR confidence + speech-detection timing per user message.
    asr, n = [], 0
    for e in cl:
        if e.get("role") != "user":
            continue
        n += 1
        conf = e.get("confidence")
        s2t = e.get("speaking_to_turn_detection") or 0
        t2f = e.get("turn_detection_to_final_event") or 0
        s2f = e.get("speaking_to_final_event") or 0
        barge = s2t < 0
        text = e.get("content") if isinstance(e.get("content"), str) else ""
        asr.append({"label": "Msg %d" % n, "text": text[:60],
                    "confidence_pct": round(conf * 100) if isinstance(conf, (int, float)) else None,
                    "s2t": max(0, s2t),
                    "t2f": max(0, s2f) if barge else max(0, t2f),
                    "barge": barge, "merged": (e.get("merge_count") or 0) > 1})

    # 5. Role doughnut.
    roles = {}
    for e in cl:
        r = e.get("role") or "unknown"
        roles[r] = roles.get(r, 0) + 1

    # 6. SWAIG latency by command — tool call_log entries carry both latencies.
    groups = {}
    for e in cl:
        if e.get("role") != "tool":
            continue
        g = groups.setdefault(e.get("function_name") or "unknown",
                              {"count": 0, "exec": [], "func": []})
        g["count"] += 1
        if isinstance(e.get("execution_latency"), (int, float)):
            g["exec"].append(e["execution_latency"])
        if isinstance(e.get("function_latency"), (int, float)):
            g["func"].append(e["function_latency"])
    swaig_by_command = [
        {"name": name, "count": g["count"],
         "avg_execution_ms": round(_mean(g["exec"])) if g["exec"] else 0,
         "avg_function_ms": round(_mean(g["func"])) if g["func"] else 0}
        for name, g in sorted(groups.items())
    ]

    return {"latency_breakdown": breakdown, "latency_stats": latency_stats,
            "tps": tps, "asr": asr, "roles": roles,
            "swaig_by_command": swaig_by_command}


def extract_global_data(raw_data):
    """Global Data snapshot sections (only non-empty ones), mirroring
    postpromptviewer's Global Data tab. Defensive."""
    raw_data = raw_data if isinstance(raw_data, dict) else {}
    out = {}
    gd = raw_data.get("global_data")
    if isinstance(gd, dict) and gd:
        out["global_data"] = gd
    sv = raw_data.get("SWMLVars")
    sv = sv if isinstance(sv, dict) else {}
    uv = sv.get("userVariables")
    if isinstance(uv, dict) and uv:
        out["user_variables"] = uv
    rest = {k: v for k, v in sv.items() if k != "userVariables"}
    if rest:
        out["swml_vars"] = rest
    sc = raw_data.get("SWMLCall")
    if isinstance(sc, dict) and sc:
        out["call_metadata"] = sc
    for key in ("params", "prompt_vars"):
        v = raw_data.get(key)
        if isinstance(v, dict) and v:
            out[key] = v
    pc = raw_data.get("previous_contexts")
    if isinstance(pc, list) and pc:
        out["previous_contexts"] = pc
    return out


def extract_recording(raw_data):
    """Recording pointer from SWMLVars (set by the record_call SWML verb)."""
    raw_data = raw_data if isinstance(raw_data, dict) else {}
    sv = raw_data.get("SWMLVars")
    sv = sv if isinstance(sv, dict) else {}
    return {"url": sv.get("record_call_url"),
            "result": sv.get("record_call_result"),
            "start": sv.get("record_call_start")}


def extract_timeline(raw_data):
    """Phase bar + per-role swimlane segments for the Timeline view. Defensive."""
    raw_data = raw_data if isinstance(raw_data, dict) else {}
    cl = [e for e in (raw_data.get("call_log") or []) if isinstance(e, dict)]
    cs, ca = _num(raw_data.get("call_start_date")), _num(raw_data.get("call_answer_date"))
    a0, a1, ce = _num(raw_data.get("ai_start_date")), _num(raw_data.get("ai_end_date")), _num(raw_data.get("call_end_date"))

    phases = []

    def ph(name, start, end):
        if start and end and end > start:
            phases.append({"name": name, "start": start, "end": end, "ms": round((end - start) / 1000)})

    ph("Ring", cs, ca)
    ph("Setup", ca, a0)
    ph("AI Session", a0, a1)
    ph("Teardown", a1, ce)

    lanes = {"user": [], "assistant": [], "tool": [], "say": []}
    for e in cl:
        r = e.get("role")
        start = e.get("start_timestamp") or e.get("timestamp")
        end = e.get("end_timestamp") or e.get("timestamp")
        if r == "user":
            lanes["user"].append({"start": start, "end": end, "text": e.get("content"), "confidence": e.get("confidence")})
        elif r == "assistant":
            lanes["assistant"].append({"start": start, "end": end, "text": e.get("content"), "latency": e.get("latency"), "barged": bool(e.get("barged"))})
        elif r == "tool":
            lanes["tool"].append({"start": start, "end": end, "name": e.get("function_name")})
        elif r == "system-log" and e.get("action") == "manual_say":
            lanes["say"].append({"start": start, "end": end, "text": e.get("content")})

    return {"phases": phases, "lanes": lanes, "bounds": {"ai_start": a0 or cs, "ai_end": a1 or ce}}


def normalize_post_prompt(agent_name, agent_route, raw_data):
    """Turn a raw post-prompt POST body into a normalized CallRecord dict.

    Defensive: extracts whatever is present; missing fields degrade to
    None/[] rather than raising. Exact payload shape: see
    docs/signalwire-agents/docs/post_data_complete_reference.md

    Pure function: no store/DB/session-correlation deps (unlike the donor's
    call_store.py version, which also stamped a `session` key via a
    pluggable resolver hook -- the showcase backend resolves session
    ownership at the DB-query layer before calling this, so that key is
    omitted here).
    """
    raw_data = raw_data if isinstance(raw_data, dict) else {}

    ppd = raw_data.get("post_prompt_data") or {}
    summary_raw = ppd.get("raw") if isinstance(ppd, dict) else None
    summary_parsed = ppd.get("parsed") if isinstance(ppd, dict) else None

    # Transcript: prefer processed call_log, fall back to raw_call_log.
    # Entries are enriched with per-turn observability fields when present
    # (latency/confidence/barge/merge/tool_calls/rating); plain entries stay
    # {role, content} so existing consumers are unaffected.
    transcript = []
    for e in (raw_data.get("call_log") or raw_data.get("raw_call_log") or []):
        if not isinstance(e, dict) or e.get("role") == "system-log":
            continue
        entry = {"role": e.get("role"), "content": e.get("content")}
        for k in ("latency", "utterance_latency", "audio_latency",
                  "confidence", "barge_count", "merge_count"):
            if isinstance(e.get(k), (int, float)):
                entry[k] = e[k]
        md = e.get("metadata") if isinstance(e.get("metadata"), dict) else {}
        barged = e.get("barged", md.get("barged"))
        if barged is not None:
            entry["barged"] = bool(barged)
        tc = e.get("tool_calls")
        if isinstance(tc, list) and tc:
            entry["tool_calls"] = len(tc)
        if e.get("role") == "assistant":
            head = _headline_latency(e)
            if head:
                entry["rating"] = _rating(head)
        transcript.append(entry)

    # Tool/function calls: SignalWire delivers these in `swaig_log` — each entry
    # carries the function name (`command_name`), its arguments (`command_arg`),
    # and the function's return under `post_response.response`. This is the
    # reliable source. Fall back to call_log assistant `tool_calls` (result in
    # the following role:"tool" message's `content`; note the real payload's
    # tool_call_id is often null, so pair results to calls by document order).
    tools = []
    swaig_log = raw_data.get("swaig_log") or []
    if swaig_log:
        for e in swaig_log:
            if not isinstance(e, dict):
                continue
            resp = e.get("post_response")
            result = resp.get("response") if isinstance(resp, dict) else resp
            tools.append({
                "name": e.get("command_name") or "unknown",
                "args": e.get("command_arg"),
                "result": result,
            })
    else:
        for e in (raw_data.get("call_log") or []):
            if not isinstance(e, dict):
                continue
            for tc in (e.get("tool_calls") or []):
                if not isinstance(tc, dict):
                    continue
                fn = tc.get("function") or {}
                tools.append({
                    "name": fn.get("name") or "unknown",
                    "args": fn.get("arguments"),
                    "result": None,
                })
            if e.get("role") == "tool":
                content = e.get("content")
                for t in tools:               # attach to earliest unfilled call
                    if t["result"] is None:
                        t["result"] = content
                        break

    swml_call = raw_data.get("SWMLCall") or {}
    if not isinstance(swml_call, dict):
        swml_call = {}
    swml_vars = raw_data.get("SWMLVars") or raw_data.get("prompt_vars") or {}
    call_id = raw_data.get("call_id") or f"call-{int(time.time() * 1000)}"

    # SWAIG execution log: the ground truth for debugging what each function call
    # actually did. For DataMap functions this shows the external URL SignalWire
    # hit; for define_tool functions, the agent's own /swaig endpoint. The raw
    # response + any error flags make a misbehaving tool obvious on the dashboard.
    swaig = []
    for e in (raw_data.get("swaig_log") or []):
        if not isinstance(e, dict):
            continue
        resp = e.get("post_response")
        response_text = resp.get("response") if isinstance(resp, dict) else resp
        swaig.append({
            "name": e.get("command_name"),
            "args": e.get("command_arg"),
            "url": e.get("url"),
            "response": response_text,
            "error": e.get("parse_error") or e.get("protocol_error") or e.get("error"),
            "http_code": e.get("http_code"),
            "epoch_time": e.get("epoch_time"),
        })

    rec = {
        "call_id": call_id,
        "received_at": time.time(),
        "agent_name": agent_name,
        "agent_route": agent_route,
        "summary": {"raw": summary_raw, "parsed": summary_parsed,
                    "substituted": ppd.get("substituted") if isinstance(ppd, dict) else None},
        "transcript": transcript,
        "tools": tools,
        "swaig": swaig,
        "state_flow": extract_state_flow(raw_data),
        "metrics": extract_metrics(raw_data),
        "timeline": extract_timeline(raw_data),
        "charts": extract_charts(raw_data),
        "global_data": extract_global_data(raw_data),
        "recording": extract_recording(raw_data),
        "meta": {
            # Real payload uses caller_id_number (top level) and SWMLCall.to/from.
            "caller_id_num": (raw_data.get("caller_id_number")
                              or raw_data.get("caller_id_num")
                              or _first(swml_call, "from", "from_number")),
            "caller_id_name": raw_data.get("caller_id_name"),
            "to": _first(swml_call, "to", "to_number") or _first(swml_vars, "to"),
            "from": _first(swml_call, "from", "from_number") or _first(swml_vars, "from"),
            "direction": swml_call.get("direction"),
        },
        "raw": raw_data,
    }
    return rec
