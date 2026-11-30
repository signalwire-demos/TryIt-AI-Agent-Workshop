/* State-flow renderer for a post-prompt call trace.
   renderStateFlow(el, state_flow, graph?)

   Draws what the call ACTUALLY did: a spine of steps in the order they were
   entered, with the functions, gather Q&A and terminal state that happened in
   each one hanging off it. Edges carry a sequence number and the reason the
   transition fired, because "5. forced" and "5. AI" mean very different things
   about who was driving.

   The routes the agent DEFINED but did not take are drawn too, greyed out, and
   they are drawn unconditionally, not hidden behind a "Show routes not taken"
   button. The contrast between the one path taken and the paths that were
   available IS the lesson this chart teaches, and a capture of the modal
   never shows what is behind a button.

   Node colours are a categorical scale keyed to node TYPE, validated with the
   dataviz palette checker against the #181a28 surface: lightness band PASS,
   CVD separation PASS (worst adjacent pair ΔE 14.6 deutan / 11.8 tritan),
   normal-vision floor PASS (18.4). Gold and turquoise are stepped darker than
   the raw brand tokens specifically to pass the lightness band on a dark
   surface, which also buys the white node text more contrast. The Gather slot is
   deliberately the one neutral (the checker flags it for low chroma; that IS the
   intent, since a scripted question should recede next to a model decision).
   Blue and purple sit under 3:1 against the surface, which the checker allows
   only with relief: every node carries a visible white label, and the legend
   names each type, so type is never communicated by colour alone.

   Dependency: window.mermaid, loaded once by the host page. */
(function (global) {
  "use strict";

  var TYPES = {
    step:     { fill: "#044EF4", stroke: "#0340c5", label: "Step / State" },
    fn:       { fill: "#B08900", stroke: "#8a6b00", label: "Function call" },
    gather:   { fill: "#6b7280", stroke: "#4b5563", label: "Gather / Q&A" },
    action:   { fill: "#601BE6", stroke: "#4a16b8", label: "Action" },
    nav:      { fill: "#2AA79B", stroke: "#1f8378", label: "Navigation" },
    terminal: { fill: "#dc2626", stroke: "#b91c1c", label: "Terminal" }
  };

  // Escapes for BOTH Mermaid label syntax and the innerHTML sinks this renderer
  // writes into — every step name, argument value and result is agent-sourced.
  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&#39;").replace(/[\n\r]/g, " ");
  }

  // Mermaid treats these as syntax even inside a quoted label.
  function label(s) {
    return esc(s).replace(/[[\](){}|]/g, " ").replace(/\s+/g, " ").trim();
  }

  function clip(s, n) {
    s = String(s == null ? "" : s).trim();
    return s.length > n ? s.slice(0, n - 1) + "…" : s;
  }

  function triggerLabel(t) {
    if (t === "ai_function") return "AI chose";
    if (t === "webhook_action") return "forced";
    if (t === "gather_complete") return "gather done";
    if (t === "auto_advance") return "auto";
    return t ? String(t).replace(/_/g, " ") : "step";
  }

  // The platform prefixes every tool result with an instruction to the model.
  // It is the same on every call, so it is noise in a diagram.
  function cleanResult(s) {
    return String(s == null ? "" : s)
      .replace(/^\s*Tool result below\.?\s*(Remain in the same language\.?)?\s*/i, "")
      .trim();
  }

  function argSummary(args) {
    if (!args || typeof args !== "object") return "";
    var keys = Object.keys(args);
    if (!keys.length) return "";
    return keys.slice(0, 2).map(function (k) {
      var v = args[k];
      if (v && typeof v === "object") v = JSON.stringify(v);
      return clip(v, 28);
    }).join(" · ");
  }

  function fmtMs(ms) {
    if (typeof ms !== "number" || !isFinite(ms)) return "";
    return ms >= 1000 ? (ms / 1000).toFixed(1) + "s" : Math.round(ms) + "ms";
  }

  /* ---- stat tiles ---------------------------------------------------------
     A tile, not a chart: these are single headline numbers with no magnitude to
     compare, so a plot would add nothing. */
  function renderStats(sf) {
    var s = (sf && sf.stats) || {};
    var tiles = [
      ["Transitions", s.transitions],
      ["States", s.unique_steps],
      ["Tool calls", s.tool_calls],
      ["AI chose", s.ai_initiated],
      ["Forced", s.forced]
    ];
    if (s.gather_questions) tiles.push(["Questions asked", s.gather_questions]);
    return '<div class="sf-stats">' + tiles.map(function (t) {
      return '<div class="sf-stat"><span class="sf-stat-label">' + esc(t[0]) +
        '</span><span class="sf-stat-value">' +
        esc(t[1] == null ? "—" : t[1]) + "</span></div>";
    }).join("") + "</div>";
  }

  function renderLegend(showRoutes) {
    var items = Object.keys(TYPES).map(function (k) {
      return '<span class="sf-key"><span class="sf-swatch" style="background:' +
        TYPES[k].fill + ";border-color:" + TYPES[k].stroke + '"></span>' +
        esc(TYPES[k].label) + "</span>";
    }).join("");
    if (showRoutes) {
      items += '<span class="sf-key"><span class="sf-swatch sf-swatch--route">' +
        "</span>Route not taken</span>";
    }
    return '<div class="sf-legend">' + items + "</div>";
  }

  /* ---- the trace ---------------------------------------------------------- */
  function buildTrace(sf, graph, showRoutes) {
    var lines = ["flowchart TB"];
    Object.keys(TYPES).forEach(function (k) {
      lines.push("  classDef " + k + " fill:" + TYPES[k].fill +
        ",stroke:" + TYPES[k].stroke + ",color:#fff,rx:4,ry:4;");
    });
    lines.push("  classDef ghost fill:#171a26,stroke:#3a3f55,color:#8b93ad,rx:4,ry:4;");

    var ids = {}, n = 0, byType = {};
    function node(key, text, type) {
      if (!(key in ids)) {
        ids[key] = "N" + (n++);
        lines.push('  ' + ids[key] + '["' + text + '"]');
        (byType[type] = byType[type] || []).push(ids[key]);
      }
      return ids[key];
    }

    // Every edge goes through here because mermaid's linkStyle addresses links
    // by order of appearance, and the routes not taken have to be dimmer than
    // the real ones. Because they are always drawn, a route-not-taken edge and
    // a this-step-called-this-tool edge are both dotted and would otherwise be
    // indistinguishable.
    var links = 0, ghostLinks = [];
    function edge(line, isGhost) {
      lines.push("  " + line);
      if (isGhost) ghostLinks.push(links);
      links++;
    }

    var trans = (sf && sf.transitions) || [];
    var fns = (sf && sf.function_calls) || [];
    var gathers = (sf && sf.gathers) || [];

    // The spine: the steps in the order the call entered them.
    var spine = [];
    if (sf && sf.initial_step) spine.push(sf.initial_step);
    trans.forEach(function (t) {
      var to = t.to_step;
      if (to && spine[spine.length - 1] !== to) spine.push(to);
    });
    if (!spine.length) {
      // No transitions at all: still show the functions that ran.
      spine.push((fns[0] && fns[0].step) || "call");
    }

    // Steps, then the numbered edge between each pair with its cause.
    spine.forEach(function (name, i) {
      node("step:" + name + ":" + i, label(name), "step");
      if (i > 0) {
        var t = trans[i - 1] || {};
        edge(ids["step:" + spine[i - 1] + ":" + (i - 1)] +
          ' -->|"' + i + ". " + label(triggerLabel(t.trigger)) + '"| ' +
          ids["step:" + name + ":" + i]);
      }
    });

    // Hang each step's work off it. Matching on step name is what the payload
    // supports: every function_call and gather records the step it ran in.
    spine.forEach(function (name, i) {
      var parent = ids["step:" + name + ":" + i];
      var used = {};

      fns.forEach(function (fc, k) {
        if (fc.step !== name || used["f" + k]) return;
        used["f" + k] = true;
        // Line lengths are kept short deliberately: they set the node width, and
        // a 40-character line makes a node wide enough to shove the whole
        // diagram sideways. They also have to stay under mermaid's
        // wrappingWidth or the label is clipped rather than wrapped.
        //
        // Every line after the name is LABELLED, and that is not decoration.
        // A vision call whose answer begins "I'm unable to provide the
        // current date..." would print that sentence bare under the function
        // name, and read as the chart saying the function could not be
        // executed. It is the opposite: the platform only logs a
        // function_call entry, a duration and a tool result for a function it
        // ran, so all three lines are evidence the call succeeded. Saying
        // "returned:" and "ran in" puts the words back on their owner.
        var body = [label(fc.function)];
        var a = argSummary(fc.arguments);
        if (a) body.push("args: " + label(clip(a, 26)));
        var r = cleanResult(fc.result);
        if (r) body.push("returned: " + label(clip(r, 24)));
        var d = fmtMs(fc.duration_ms);
        if (d) body.push("ran in " + d);
        node("fn:" + k, body.join("<br/>"), "fn");
        edge(parent + " -.-> " + ids["fn:" + k]);
      });

      gathers.forEach(function (g, k) {
        if (g.step !== name) return;
        var qs = (g.questions || []);
        var body = ["Gather" + (g.output_key ? " → " + label(g.output_key) : "")];
        qs.slice(0, 4).forEach(function (q) {
          body.push("Q: " + label(q.key) +
            (q.confirmed ? " ✓" : "") +
            (q.attempt ? " (retry " + q.attempt + ")" : ""));
        });
        if (qs.length > 4) body.push("+" + (qs.length - 4) + " more");
        if (g.answered != null) body.push(g.answered + " answered");
        node("g:" + k, body.join("<br/>"), "gather");
        edge(parent + " -.-> " + ids["g:" + k]);
        if (g.completion_action) {
          node("gn:" + k, label(g.completion_action), "nav");
          edge(ids["g:" + k] + " --> " + ids["gn:" + k]);
        }
      });
    });

    // How the call ended.
    var end = sf && sf.session_end;
    if (end && (end.ended_by || end.reason)) {
      var t = ["Call ended"];
      if (end.ended_by) t.push("by " + label(end.ended_by));
      if (end.reason) t.push(label(end.reason));
      node("end", t.join("<br/>"), "terminal");
      edge(ids["step:" + spine[spine.length - 1] + ":" +
        (spine.length - 1)] + " --> " + ids.end);
    }

    // The routes the agent COULD have taken but did not. Drawn whenever the
    // agent graph is available, which is the whole contrast the chart exists
    // to show.
    if (showRoutes && graph && graph.steps) {
      var onSpine = {};
      spine.forEach(function (s, i) { onSpine[s] = ids["step:" + s + ":" + i]; });
      var takenPairs = {};
      trans.forEach(function (t) { takenPairs[t.from_step + ">" + t.to_step] = true; });
      graph.steps.forEach(function (s) {
        (s.valid_steps || []).forEach(function (next) {
          if (takenPairs[s.name + ">" + next]) return;
          var a = onSpine[s.name] || node("ghost:" + s.name, label(s.name), "ghost");
          var b = onSpine[next] || node("ghost:" + next, label(next), "ghost");
          edge(a + " -.-> " + b, true);
        });
      });
    }

    Object.keys(byType).forEach(function (t) {
      lines.push("  class " + byType[t].join(",") + " " + t + ";");
    });
    if (ghostLinks.length) {
      lines.push("  linkStyle " + ghostLinks.join(",") +
        " stroke:#3a3f55,stroke-width:1px,opacity:0.55;");
    }
    return lines.join("\n");
  }

  global.renderStateFlow = function (el, sf, graph) {
    if (!el) return;
    var trans = (sf && sf.transitions) || [];
    var fns = (sf && sf.function_calls) || [];
    if (!trans.length && !fns.length) {
      el.innerHTML = '<p class="muted">Sigmond ran as a single step — no state ' +
        "transitions or tool calls were captured for this call.</p>";
      return;
    }

    var hasGraph = !!(graph && graph.steps && graph.steps.length);

    el.innerHTML =
      renderStats(sf) +
      renderLegend(hasGraph) +
      '<div class="sf-canvas"><div class="mermaid">' +
      buildTrace(sf, graph, hasGraph) + "</div></div>";

    var target = el.querySelector(".mermaid");
    function draw() {
      try {
        if (global.mermaid && global.mermaid.run) {
          global.mermaid.run({ nodes: [target] });
        } else {
          throw new Error("mermaid unavailable");
        }
      } catch (e) {
        // Never leave a blank panel: the trace is still readable as a list.
        var rows = trans.map(function (t, i) {
          return "<li>" + (i + 1) + ". " + esc(t.from_step) + " → " +
            esc(t.to_step) + " (" + esc(triggerLabel(t.trigger)) + ")</li>";
        }).join("");
        var canvas = el.querySelector(".sf-canvas");
        if (canvas) canvas.innerHTML = '<ul class="sf-fallback">' + rows + "</ul>";
      }
    }

    // Mermaid measures each label to size its box. If a webfont lands after
    // that measurement the glyphs render wider than the box and the label is
    // clipped, which is what produced "greetir" and "wrap_u". Waiting for the
    // font set to settle removes the race; draw anyway if it rejects.
    var fonts = global.document && global.document.fonts;
    if (fonts && fonts.ready && typeof fonts.ready.then === "function") {
      fonts.ready.then(draw, draw);
    } else {
      draw();
    }
  };
})(window);
