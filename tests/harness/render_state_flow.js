/* Renders state-flow.js headlessly so tests can assert on what it DRAWS.

   Reading the source for a string only proves the string exists. These tests
   need the opposite: that a payload with an agent graph produces ghost edges
   with nobody clicking anything, and that a function node attributes its
   result text to the function. So load the real module, hand it a stub
   element, and print the HTML it wrote.

   Usage: node render_state_flow.js <state-flow.js> <payload.json>
   The payload is {state_flow, agent_graph}; the HTML lands on stdout. */
"use strict";
const fs = require("fs");

const src = fs.readFileSync(process.argv[2], "utf8");
const payload = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));

// Only the selectors the renderer looks up. Anything else resolves to null,
// which is what a render with no toggle button looks like from the inside.
const found = { ".mermaid": {}, ".sf-canvas": {} };
let html = "";

const el = {
  set innerHTML(v) { html = v; },
  get innerHTML() { return html; },
  getAttribute() { return null; },
  setAttribute() {},
  querySelector(sel) { return found[sel] || null; }
};

// mermaid.run must exist or the renderer takes its never-blank fallback path
// and overwrites the canvas with a plain list.
const win = { mermaid: { run() {} }, document: {} };
global.window = win;

// state-flow.js is an IIFE ending in `})(window)`.
eval(src);

win.renderStateFlow(el, payload.state_flow, payload.agent_graph);
process.stdout.write(html);
