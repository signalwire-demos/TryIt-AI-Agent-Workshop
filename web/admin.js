/* Admin console behaviour.
   Both pages render fully server-side; this only adds refresh and the
   validator run, so the console still works with JavaScript disabled. */
(function () {
  "use strict";

  // ---- control room: keep the live board current without a full reload ----
  var board = document.getElementById("adm-live-board");
  if (board) {
    var refresh = function () {
      fetch("/admin/api/live", { headers: { Accept: "application/json" } })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (data) {
          if (!data) return;
          var rows = data.calls || [];
          if (!rows.length) {
            board.innerHTML =
              '<p class="adm-empty">No calls in progress. ' +
              "Start one from the gallery and it appears here.</p>";
            return;
          }
          var table = document.createElement("table");
          table.className = "adm-table";
          var head = document.createElement("thead");
          head.innerHTML =
            "<tr><th>Demo</th><th>Session</th>" +
            '<th class="adm-right">Elapsed</th></tr>';
          table.appendChild(head);

          var body = document.createElement("tbody");
          rows.forEach(function (c) {
            var tr = document.createElement("tr");
            if (c.is_ghost) tr.className = "is-ghost";

            var demo = document.createElement("td");
            var dot = document.createElement("span");
            dot.className = "adm-dot";
            demo.appendChild(dot);
            // textContent, not innerHTML: experience names reach this from
            // the database and must never be parsed as markup.
            demo.appendChild(document.createTextNode(c.experience || ""));

            var session = document.createElement("td");
            session.className = "adm-mono adm-dim";
            session.textContent = c.session_id || "";

            var elapsed = document.createElement("td");
            elapsed.className =
              "adm-mono adm-right" + (c.is_ghost ? " adm-warn" : "");
            elapsed.textContent = c.elapsed || "";

            tr.appendChild(demo);
            tr.appendChild(session);
            tr.appendChild(elapsed);
            body.appendChild(tr);
          });
          table.appendChild(body);
          board.replaceChildren(table);
        })
        .catch(function () { /* a dropped poll is not worth surfacing */ });
    };
    setInterval(refresh, 5000);
  }

  // ---- close stale rows ----
  // The form posts on its own if this never runs, which is the point: the
  // button still works without JS, it just lands on the JSON response.
  var closeForm = document.getElementById("adm-close-stale");
  if (closeForm) {
    var closeBtn = closeForm.querySelector("button");
    var closeOut = document.getElementById("adm-close-result");
    closeForm.addEventListener("submit", function (e) {
      e.preventDefault();
      closeBtn.disabled = true;
      closeBtn.textContent = "Closing";

      fetch("/admin/calls/close-stale", { method: "POST" })
        .then(function (r) {
          if (!r.ok) throw new Error("Close failed: " + r.status);
          return r.json();
        })
        .then(function (result) {
          if (closeOut) closeOut.textContent = result.closed + " closed";
          // The banner, the board and the On air count all derive from these
          // rows; reload rather than patch three places out of sync.
          window.location.reload();
        })
        .catch(function (err) {
          closeBtn.disabled = false;
          closeBtn.textContent = "Close stale rows";
          if (closeOut) closeOut.textContent = err.message;
        });
    });
  }

  // ---- fleet: switch a demo on or off for visitors ----
  // Optimistic: the switch moves at once and snaps back if the save fails.
  var toggleStatus = document.getElementById("adm-toggle-status");
  Array.prototype.forEach.call(
    document.querySelectorAll(".adm-demo-toggle"), function (box) {
      box.addEventListener("change", function () {
        var key = box.getAttribute("data-key");
        var want = box.checked;
        var tile = box.closest(".adm-tile");
        var label = box.parentNode.querySelector(".adm-switch-label");
        box.disabled = true;
        fetch("/admin/fleet/toggle", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ key: key, enabled: want }),
        })
          .then(function (r) {
            if (!r.ok) throw new Error("Save failed: " + r.status);
            return r.json();
          })
          .then(function () {
            if (tile) tile.classList.toggle("is-off", !want);
            if (label) label.textContent = want ? "On" : "Off";
            if (toggleStatus) {
              toggleStatus.textContent = key + (want ? " is on" : " is off") +
                " for visitors.";
            }
          })
          .catch(function (err) {
            box.checked = !want;
            if (toggleStatus) toggleStatus.textContent = key + ": " + err.message;
          })
          .then(function () { box.disabled = false; });
      });
    });

  // ---- validator: run on demand, never on page load ----
  var runBtn = document.getElementById("adm-run-validation");
  if (runBtn) {
    var status = document.getElementById("adm-run-status");
    runBtn.addEventListener("click", function () {
      runBtn.disabled = true;
      runBtn.textContent = "Running";
      if (status) status.textContent = "Loading every agent, about 20 seconds";

      fetch("/admin/validator/run", { method: "POST" })
        .then(function (r) {
          if (!r.ok) throw new Error("Validation request failed: " + r.status);
          return r.json();
        })
        .then(function (report) {
          if (status) {
            status.textContent =
              report.passed + "/" + report.total + " healthy";
          }
          // The server renders the table; reload to pick up the cached report
          // rather than duplicating that markup here.
          window.location.reload();
        })
        .catch(function (err) {
          runBtn.disabled = false;
          runBtn.textContent = "Run validation";
          if (status) status.textContent = err.message;
        });
    });
  }
})();
