/* Top-left resize grip for the corner-docked log panels (the workshop's Event
   Log and the shell's Tools drawer).

   Why not CSS `resize`: it only ever puts the grip at the bottom-RIGHT corner.
   Both panels are `position: fixed` pinned to the viewport's bottom-right, so
   that corner cannot move -- dragging it grew the box away from the cursor.
   The previous workaround re-anchored each panel by top/left on open just to
   make the bottom-right grip track the drag, which meant the panel drifted off
   its docked corner and needed stale-coordinate handling on reopen.

   Gripping the TOP-LEFT corner instead is the natural affordance for a panel
   docked bottom-right: right/bottom stay pinned by CSS, and growing width and
   height moves the top-left corner up and to the left, toward the cursor. No
   re-anchoring, no stored coordinates.

   Min/max come from the panel's own computed CSS, so sizing rules stay in one
   place (the stylesheet) rather than being duplicated here. */
(function (global) {
  "use strict";

  // Only a px value is usable as a limit. Computed min/max can come back as
  // `90vw`, `80vh`, `none`, or a percentage, and parseFloat("90vw") is 90 --
  // a nonsense 90px cap that silently pins the panel at its minimum. Anything
  // that is not px falls back to the caller's default.
  function px(value, fallback) {
    if (typeof value !== 'string' || value.slice(-2) !== 'px') return fallback;
    var n = parseFloat(value);
    return isFinite(n) && n > 0 ? n : fallback;
  }

  function clamp(v, lo, hi) {
    if (hi < lo) hi = lo;          // a bad max must never win over the min
    return Math.max(lo, Math.min(hi, v));
  }

  // Rendered-to-CSS pixel ratio. body[data-page="workshop"] carries
  // `zoom: 0.8`, so getBoundingClientRect() (rendered px, what the pointer
  // moves in) and offsetWidth / style.width (CSS px, what we set) differ by
  // 1.25x. Without this the panel tracks the cursor at the wrong speed.
  function scaleOf(box) {
    var rect = box.getBoundingClientRect();
    if (!box.offsetWidth || !rect.width) return 1;
    var s = rect.width / box.offsetWidth;
    return isFinite(s) && s > 0 ? s : 1;
  }

  function limits(box, scale) {
    var cs = global.getComputedStyle(box);
    // Viewport caps are in rendered px, so convert them to the CSS px the
    // width/height we write are measured in.
    var vw = (global.innerWidth - 24) / scale;
    var vh = (global.innerHeight - 24) / scale;
    return {
      minW: px(cs.minWidth, 280),
      minH: px(cs.minHeight, 160),
      // A panel never exceeds the viewport it floats over, even with no max set.
      maxW: Math.min(px(cs.maxWidth, Infinity), vw),
      maxH: Math.min(px(cs.maxHeight, Infinity), vh),
    };
  }

  var STEP = 24; // keyboard resize increment

  function attach(box, opts) {
    if (!box) return null;
    opts = opts || {};
    if (box.querySelector(":scope > .corner-grip")) return null; // already attached

    var grip = document.createElement("button");
    grip.type = "button";
    grip.className = "corner-grip";
    // A real button, so the panel is resizable by keyboard too -- CSS
    // `resize` never was.
    grip.setAttribute("aria-label", opts.label || "Resize panel");
    box.appendChild(grip);

    var startX = 0, startY = 0, startW = 0, startH = 0, startScale = 1, dragging = false;

    // w/h are CSS pixels, the same unit style.width is written in.
    function resizeTo(w, h, scale) {
      var lim = limits(box, scale || scaleOf(box));
      box.style.width = clamp(w, lim.minW, lim.maxW) + "px";
      box.style.height = clamp(h, lim.minH, lim.maxH) + "px";
    }

    function done() {
      if (typeof opts.onEnd === "function") opts.onEnd();
    }

    grip.addEventListener("pointerdown", function (e) {
      dragging = true;
      startX = e.clientX; startY = e.clientY;
      // offsetWidth/Height, NOT getBoundingClientRect: these are CSS pixels,
      // matching what resizeTo writes back.
      startW = box.offsetWidth; startH = box.offsetHeight;
      startScale = scaleOf(box);
      // Capture so the drag survives the pointer leaving the 16px grip.
      try { grip.setPointerCapture(e.pointerId); } catch (_) {}
      e.preventDefault();
    });

    grip.addEventListener("pointermove", function (e) {
      if (!dragging) return;
      // Up and to the left grows the panel; the docked corner stays put.
      // The pointer moves in rendered px, so divide by the scale to get the
      // CSS px delta -- otherwise the panel tracks the cursor at the wrong
      // speed under `zoom`.
      resizeTo(startW + (startX - e.clientX) / startScale,
               startH + (startY - e.clientY) / startScale,
               startScale);
    });

    function endDrag(e) {
      if (!dragging) return;
      dragging = false;
      try { grip.releasePointerCapture(e.pointerId); } catch (_) {}
      done();
    }
    grip.addEventListener("pointerup", endDrag);
    grip.addEventListener("pointercancel", endDrag);

    grip.addEventListener("keydown", function (e) {
      var dw = 0, dh = 0;
      if (e.key === "ArrowLeft") dw = STEP;
      else if (e.key === "ArrowRight") dw = -STEP;
      else if (e.key === "ArrowUp") dh = STEP;
      else if (e.key === "ArrowDown") dh = -STEP;
      else return;
      e.preventDefault();
      resizeTo(box.offsetWidth + dw, box.offsetHeight + dh);
      done();
    });

    return { grip: grip };
  }

  global.CornerResize = { attach: attach };
})(window);
