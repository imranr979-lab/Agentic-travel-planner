/* Travel Planner AI front end (supervisor + guardrail + human-in-the-loop) */
(() => {
  "use strict";
  console.info("Travel Planner UI v3 loaded (guardrail badge + human review)");

  // ---- API routes (match app.py) -------------------------------------------
  const API = {
    health: "/health",
    plan: "/api/travel",            // POST { message, thread_id }
    resume: "/api/travel/approve",  // POST { thread_id, approved, feedback }
  };
  const MIN_LEN = 10;

  const $ = (id) => document.getElementById(id);
  const el = {
    form: $("form"), prompt: $("prompt"), submit: $("submit"), count: $("count"),
    status: $("status"), statusText: $("statusText"),
    wrap: $("result-wrap"), plan: $("plan"), error: $("error"), skeleton: $("skeleton"),
    progress: $("progress"), copy: $("copy"), pdf: $("pdf"), eyebrow: $("result-eyebrow"),
    blocked: $("blocked"), blockedReason: $("blockedReason"),
    supPanel: $("supervisor-panel"), guardrailBadge: $("guardrailBadge"), agentTags: $("agentTags"), constraints: $("constraints"), reasoning: $("reasoning"),
    reviewPanel: $("review-panel"), approvalText: $("approvalText"), feedback: $("feedback"),
    approve: $("approve"), revise: $("revise"),
  };

  let planMarkdown = "";
  let threadId = null;
  try { threadId = sessionStorage.getItem("travel_planner_thread") || null; } catch {}
  let ctrl = null;
  let ticker = null;

  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  // ---- Server status ------------------------------------------------------
  async function checkHealth() {
    try {
      const r = await fetch(API.health, { cache: "no-store" });
      if (!r.ok) throw new Error();
      setStatus("online", "Online");
    } catch {
      setStatus("offline", "Offline");
    }
  }
  function setStatus(kind, text) {
    el.status.className = "status " + kind;
    el.statusText.textContent = text;
  }

  // ---- Input handling -----------------------------------------------------
  function updateCount() {
    el.count.textContent = `${el.prompt.value.length} / ${el.prompt.maxLength}`;
    if (el.prompt.value.trim().length >= MIN_LEN) el.prompt.classList.remove("invalid");
  }
  el.prompt.addEventListener("input", updateCount);
  el.prompt.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); el.form.requestSubmit(); }
  });
  document.querySelectorAll(".chip").forEach((chip) =>
    chip.addEventListener("click", () => {
      el.prompt.value = chip.dataset.prompt;
      updateCount(); el.prompt.focus();
    })
  );

  // ---- Progress indicator ----------------------------------------------------
  // Order matches the backend graph. Classes: done | run | wait | skip | bad
  const STAGES = ["guardrail", "supervisor", "flight", "hotel", "weather", "budget", "itinerary", "review", "final"];
  const AGENT_TO_STAGE = { flight_agent: "flight", hotel_agent: "hotel", weather_agent: "weather", budget_agent: "budget", itinerary_agent: "itinerary" };
  const items = () => Array.from(el.progress.querySelectorAll("li"));
  const setStates = (map) => items().forEach((li) => (li.className = map[li.dataset.s] || ""));

  // Visual-only animation while the server works (the real result replaces it)
  function startTicker(fromStage, toStage) {
    const seq = STAGES.slice(STAGES.indexOf(fromStage), STAGES.indexOf(toStage) + 1);
    let i = 0;
    const draw = () => {
      const map = {};
      STAGES.slice(0, STAGES.indexOf(seq[0])).forEach((s) => (map[s] = "done"));
      seq.forEach((s, idx) => (map[s] = idx < i ? "done" : idx === i ? "run" : ""));
      setStates(map);
    };
    draw();
    clearInterval(ticker);
    ticker = setInterval(() => { if (i < seq.length - 1) { i++; draw(); } }, 4500);
  }
  function stopTicker() { clearInterval(ticker); ticker = null; }

  // Apply the real state reported by the backend
  function applyProgress(data, phase) {
    const sel = new Set((data.selected_agents || []).map((a) => AGENT_TO_STAGE[a]).filter(Boolean));
    const map = { guardrail: "done", supervisor: "done" };
    ["flight", "hotel", "weather", "budget", "itinerary"].forEach((s) => (map[s] = sel.has(s) ? "done" : "skip"));
    if (phase === "review") map.review = "wait";
    if (phase === "final") { map.review = "done"; map.final = "done"; }
    setStates(map);
  }

  // ---- Markdown rendering (small, escaped, no dependencies) ----------------
  function inline(s) {
    return s
      .replace(/\\([*_`#>|\[\]()\\])/g, (m, c) => `&#${c.charCodeAt(0)};`)   // \* becomes a plain *
      .replace(/&lt;br\s*\/?&gt;/gi, "<br>")   // models put <br> in table cells; text is already escaped, so only this exact tag is restored
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>")
      .replace(/(^|[^\w])_([^_\n]+)_(?![\w])/g, "$1<em>$2</em>")   // _italic_, but not snake_case words
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
  }
  function renderMarkdown(md) {
    const lines = esc(md).replace(/\r\n/g, "\n").split("\n");
    const out = []; let list = null, para = [];
    const flushPara = () => { if (para.length) { out.push(`<p>${inline(para.join(" "))}</p>`); para = []; } };
    const closeList = () => { if (list) { out.push(`</${list}>`); list = null; } };
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      let m;
      if (!line.trim()) { flushPara(); closeList(); continue; }
      if ((m = line.match(/^(#{1,4})\s+(.*)$/))) { flushPara(); closeList(); out.push(`<h${m[1].length}>${inline(m[2])}</h${m[1].length}>`); continue; }
      if (/^\s*([-*_])\1{2,}\s*$/.test(line)) { flushPara(); closeList(); out.push("<hr>"); continue; }
      if (line.includes("|") && /^\s*\|?\s*:?-{2,}/.test(lines[i + 1] || "")) {   // table
        flushPara(); closeList();
        const cells = (l) => l.trim().replace(/^\||\|$/g, "").split("|").map((c) => inline(c.trim()));
        const head = cells(line); i += 2; const rows = [];
        while (i < lines.length && lines[i].includes("|") && lines[i].trim()) rows.push(cells(lines[i++])); i--;
        out.push(`<div class="table-wrap"><table><thead><tr>${head.map((h) => `<th>${h}</th>`).join("")}</tr></thead><tbody>${rows.map((r) => `<tr>${r.map((c) => `<td>${c}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`);
        continue;
      }
      if ((m = line.match(/^\s*&gt;\s?(.*)$/))) {   // blockquote (text is already escaped, so > arrives as &gt;)
        flushPara(); closeList(); const q = [m[1]];
        while (i + 1 < lines.length && /^\s*&gt;/.test(lines[i + 1])) q.push(lines[++i].replace(/^\s*&gt;\s?/, ""));
        out.push(`<blockquote>${inline(q.join(" "))}</blockquote>`); continue;
      }
      if ((m = line.match(/^\s*[-*•]\s+(.*)$/))) { flushPara(); if (list !== "ul") { closeList(); out.push("<ul>"); list = "ul"; } out.push(`<li>${inline(m[1])}</li>`); continue; }
      if ((m = line.match(/^\s*\d+[.)]\s+(.*)$/))) { flushPara(); if (list !== "ol") { closeList(); out.push("<ol>"); list = "ol"; } out.push(`<li>${inline(m[1])}</li>`); continue; }
      closeList(); para.push(line.trim());
    }
    flushPara(); closeList();
    return out.join("\n");
  }

  // ---- Response parsing ---------------------------------------------------
  function extractPlan(data) {
    if (typeof data === "string") return data;
    const pick = data.answer ?? data.final_response ?? data.plan ?? data.response ?? data.result ?? data.itinerary;
    if (typeof pick === "string") return pick;
    if (pick && typeof pick === "object") return "```json\n" + JSON.stringify(pick, null, 2) + "\n```";
    return JSON.stringify(data, null, 2);
  }

  // ---- UI state -----------------------------------------------------------
  function setLoading(on) {
    el.submit.disabled = on;
    el.submit.classList.toggle("loading", on);
    el.submit.querySelector(".btn-label").textContent = on ? "Planning…" : "Generate Plan";
    el.approve.disabled = on; el.revise.disabled = on;
  }
  function showError(msg) { el.error.textContent = msg; el.error.hidden = false; }
  function resetResult() {
    el.error.hidden = true; el.blocked.hidden = true; el.supPanel.hidden = true; el.reviewPanel.hidden = true;
    el.plan.innerHTML = ""; planMarkdown = ""; el.copy.disabled = el.pdf.disabled = true;
    el.eyebrow.textContent = "Result"; el.feedback.value = "";
  }

  function renderSupervisor(data) {
    const agents = data.selected_agents || [];
    if (!agents.length) { el.supPanel.hidden = true; return; }
    const ICONS = { flight_agent: "✈️", hotel_agent: "🏨", weather_agent: "⛅", budget_agent: "💰", itinerary_agent: "🗓️" };
    el.agentTags.innerHTML = agents.map((a) => `<span class="tag">${ICONS[a] || ""} ${esc(a.replace("_agent", "").replace(/^./, (c) => c.toUpperCase()))} Agent</span>`).join("");
    // Guardrail badge: passed, or "unavailable" when the backend failed open
    const fellBack = /fallback/i.test(data.guardrail_reason || "");
    el.guardrailBadge.textContent = fellBack ? "Guardrail unavailable (request allowed)" : "Guardrail passed";
    el.guardrailBadge.className = "pill " + (fellBack ? "warn" : "ok");
    const tc = data.trip_constraints && !Array.isArray(data.trip_constraints) ? data.trip_constraints : {};
    const labels = { destination: "Destination", origin: "Origin", duration: "Duration", budget: "Budget", travel_style: "Travel style", special_preferences: "Preferences" };
    el.constraints.innerHTML = Object.keys(labels).map((k) => {
      let v = tc[k]; if (Array.isArray(v)) v = v.join(", ");
      return v ? `<div><dt>${labels[k]}</dt><dd>${esc(v)}</dd></div>` : "";
    }).join("");
    el.reasoning.textContent = data.supervisor_reasoning || "";
    el.supPanel.hidden = false;
  }

  // Handle any backend response: blocked, awaiting approval, or final
  function handleResult(data) {
    if (data.thread_id) {
      threadId = data.thread_id;
      try { sessionStorage.setItem("travel_planner_thread", threadId); } catch {}
    }
    if (data.guardrail_allowed === false) {
      setStates({ guardrail: "bad" });
      el.blockedReason.textContent = data.guardrail_reason || data.answer || "This request is not related to travel planning.";
      el.blocked.hidden = false; el.supPanel.hidden = true; el.reviewPanel.hidden = true;
      el.eyebrow.textContent = "Blocked";
      return;
    }
    renderSupervisor(data);
    planMarkdown = extractPlan(data);
    el.plan.innerHTML = renderMarkdown(planMarkdown);

    if (data.requires_approval) {
      applyProgress(data, "review");
      const rev = data.revision_count > 0 ? `Revision ${data.revision_count}` : "Draft";
      const left = Math.max((data.max_revisions || 3) - (data.revision_count || 0), 0);
      el.approvalText.textContent = (data.revision_count > 0
        ? `Here is the revised itinerary. Approve it, or request more changes (${left} revision${left === 1 ? "" : "s"} left). `
        : "") + (data.approval_request || "Review the draft itinerary below. Approve it, or request changes.");
      el.feedback.value = "";               // clear the previous feedback for the next round
      el.reviewPanel.hidden = false;
      el.eyebrow.textContent = `${rev} itinerary: awaiting your approval`;
      el.reviewPanel.scrollIntoView({ behavior: "smooth", block: "start" });
    } else {
      applyProgress(data, "final");
      el.reviewPanel.hidden = true;
      el.eyebrow.textContent = "Final plan";
      el.copy.disabled = el.pdf.disabled = false;
    }
  }

  async function post(url, body) {
    if (ctrl) ctrl.abort();
    ctrl = new AbortController();
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(body),
      signal: ctrl.signal,
    });
    const type = res.headers.get("content-type") || "";
    const data = type.includes("json") ? await res.json() : await res.text();
    if (!res.ok || (data && data.success === false)) {
      let detail = `Request failed (${res.status})`;
      if (data && typeof data === "object") detail = data.error || (typeof data.detail === "string" ? data.detail : detail);
      throw new Error(detail);
    }
    return data;
  }

  // ---- Submit new request ----------------------------------------------------
  el.form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const query = el.prompt.value.trim();
    if (query.length < MIN_LEN) { el.prompt.classList.add("invalid"); el.prompt.focus(); return; }

    threadId = null;   // every new request starts a new plan (thread)
    setLoading(true); resetResult();
    el.wrap.hidden = false; el.skeleton.hidden = false;
    startTicker("guardrail", "itinerary");
    el.wrap.scrollIntoView({ behavior: "smooth", block: "start" });

    try {
      const data = await post(API.plan, { message: query, thread_id: threadId });
      stopTicker(); handleResult(data);
    } catch (err) {
      stopTicker(); setStates({});
      if (err.name !== "AbortError") showError(err.message || "Something went wrong. Please try again.");
    } finally {
      el.skeleton.hidden = true; setLoading(false);
    }
  });

  // ---- Human-in-the-loop: approve / request changes --------------------------
  async function resume(approved) {
    const feedback = el.feedback.value.trim();
    if (!approved && !feedback) {
      el.feedback.focus(); el.feedback.classList.add("invalid");
      showError("Please describe the changes you want before requesting a revision.");
      return;
    }
    el.feedback.classList.remove("invalid");
    if (!threadId) { showError("The planning session was lost. Please generate the plan again."); return; }

    setLoading(true); el.error.hidden = true; el.skeleton.hidden = false;
    el.reviewPanel.hidden = true;
    // Approve -> final agent. Request changes -> relevant agents re-run, then a new draft comes back for review.
    if (approved) startTicker("review", "final"); else startTicker("flight", "review");
    try {
      const data = await post(API.resume, { thread_id: threadId, approved, feedback });
      stopTicker(); handleResult(data);
    } catch (err) {
      stopTicker();
      el.reviewPanel.hidden = false;
      if (err.name !== "AbortError") showError(err.message || "Could not continue the plan. Please try again.");
    } finally {
      el.skeleton.hidden = true; setLoading(false);
    }
  }
  el.approve.addEventListener("click", () => resume(true));
  el.revise.addEventListener("click", () => resume(false));

  // ---- Actions ------------------------------------------------------------
  el.copy.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(planMarkdown);
      const old = el.copy.textContent; el.copy.textContent = "Copied ✓";
      setTimeout(() => (el.copy.textContent = old), 1600);
    } catch { showError("Could not copy to the clipboard."); }
  });
  el.pdf.addEventListener("click", () => window.print());   // print dialog -> Save as PDF

  updateCount();
  checkHealth();
  setInterval(checkHealth, 30000);
})();
