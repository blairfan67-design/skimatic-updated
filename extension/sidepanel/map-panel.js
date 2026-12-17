// "Article map" card: the article's sections (from /outline, via background.js
// OUTLINE), drawn as a structure strip and a list; both jump to a section on the
// page. "Support" sets how much help the page gives (MAP_VIEW), and "Guess the key
// sentence" turns the key sentences into a small game. One AI call per article,
// kept per tab by background.js, so coming back to a tab costs nothing.
// Spec: docs/ACCESSIBILITY.md, "Article map".
// Uses helpers from sidepanel.js ($, send, pageCall, onPageMessage, setBusy, isBusy,
// setSwitch, switchOn, friendlyError, NO_ACCESS). AI text is shown with textContent.

(function () {
  const getBtn = $("map-get");
  const body = $("map-body");
  const strip = $("map-strip");
  const list = $("map-list");
  const statusEl = $("map-status");
  const levelHint = $("map-level-hint");
  const guessBtn = $("map-guess");
  const scoreEl = $("map-score");
  const levelInputs = [...document.querySelectorAll('input[name="map-level"]')];

  const ROLE = Object.fromEntries(SCR_ROLES.map((r) => [r.key, r]));
  const CUES = self.SCR_ROLE_UNDERLINES || {};

  let sections = [];      // [{start_id, end_id, role, label, size}] for the page shown
  let level = 2;
  let guess = false;
  let hasHighlights = false;
  let generation = 0;     // bumped on every tab/page change; late replies are dropped

  const LEVEL_HINTS = {
    1: "Only the sections and their labels. Read each part and find its point yourself.",
    2: "Sections plus the key sentence of each part.",
    3: "Sections, key sentences, and each key sentence's backbone (who did what).",
  };

  function setMapStatus(text, kind = "") {
    if (statusEl.textContent !== text) statusEl.textContent = text;
    statusEl.className = "status map-status" + (kind ? " " + kind : "");
  }

  function renderLevelHint() {
    let text = LEVEL_HINTS[level];
    if (level > 1 && !hasHighlights) text += " Click “Highlight this article” to add the key sentences.";
    levelHint.textContent = text;
  }

  function renderScore(t) {
    if (!guess || !t || !t.total) { scoreEl.textContent = ""; return; }
    scoreEl.textContent = t.tried
      ? `${t.right} of ${t.tried} right · ${t.total - t.tried} paragraph${t.total - t.tried === 1 ? "" : "s"} left`
      : `${t.total} paragraph${t.total === 1 ? "" : "s"} to guess in.`;
  }

  function jump(section) {
    pageCall({ type: "JUMP_TO_PARAGRAPH", paragraph_id: section.start_id }).then((res) => {
      if (!res.ok) setMapStatus(res.error || "That section isn't on the page.", "error");
    });
  }

  // ---------- Drawing the map ----------
  function render() {
    strip.textContent = "";
    list.textContent = "";
    body.hidden = !sections.length;
    getBtn.querySelector(".btn-label").textContent = sections.length ? "Map again" : "Map this article";
    if (!sections.length) return;

    const n = sections.length;
    sections.forEach((s, i) => {
      const role = ROLE[s.role];
      const name = s.label || role.label;
      const where = `Section ${i + 1} of ${n}: ${name}, ${role.label}`;

      const seg = document.createElement("button");
      seg.type = "button";
      seg.className = "map-seg";
      seg.style.flexGrow = String(Math.max(1, s.size || 1));
      seg.style.setProperty("--c", `var(--role-${s.role})`);
      seg.setAttribute("aria-label", where);
      seg.title = `${name} · ${role.label}`;
      seg.addEventListener("click", () => jump(s));
      strip.append(seg);

      const li = document.createElement("li");
      const row = document.createElement("button");
      row.type = "button";
      row.className = "map-item";
      row.style.setProperty("--c", `var(--role-${s.role})`);
      const cue = CUES[s.role] || {};
      row.style.setProperty("--cue-style", cue.style === "wavy" ? "double" : cue.style || "solid");
      const swatch = document.createElement("span");
      swatch.className = "map-swatch";
      swatch.setAttribute("aria-hidden", "true");
      const label = document.createElement("span");
      label.className = "map-label";
      label.textContent = name;
      const roleEl = document.createElement("span");
      roleEl.className = "map-role";
      roleEl.textContent = role.label;
      row.append(swatch, label, roleEl);
      row.setAttribute("aria-label", `${where}. Jump to it.`);
      row.addEventListener("click", () => jump(s));
      li.append(row);
      list.append(li);
    });
  }

  function showView() {
    levelInputs.forEach((input) => { input.checked = Number(input.value) === level; });
    setSwitch(guessBtn, guess);
    renderLevelHint();
  }

  // ---------- Getting the map (one AI call) ----------
  getBtn.addEventListener("click", async () => {
    if (isBusy(getBtn)) return;
    setBusy(getBtn, true);
    getBtn.classList.add("loading");
    const label = getBtn.querySelector(".btn-label");
    label.textContent = "Mapping…";
    setMapStatus("Reading the article and finding its parts…");
    const asked = generation;

    const info = await send({ type: "TAB_INFO" });
    const res = info.ok && info.data && info.data.access === false
      ? (send({ type: "REQUEST_ACCESS" }), { ok: false, error: NO_ACCESS })
      : await send({ type: "OUTLINE" });

    setBusy(getBtn, false);
    getBtn.classList.remove("loading");
    if (asked !== generation) return; // the reader moved to another tab meanwhile
    if (!res.ok || !res.data) {
      render();
      return setMapStatus(friendlyError(res.error || "The AI didn't answer properly. Try again."), "error");
    }
    sections = Array.isArray(res.data.sections) ? res.data.sections : [];
    render();
    // A fresh map starts at the default view.
    level = 2;
    guess = false;
    showView();
    pageCall({ type: "MAP_VIEW", level, guess });
    const mapped = res.data.mapped ?? sections.length;
    setMapStatus(
      mapped
        ? `Mapped ${sections.length} section${sections.length === 1 ? "" : "s"}. Click one to jump to it.`
        : "Couldn't find these sections on the page. Try reloading it.",
      mapped ? "success" : "error"
    );
  });

  // ---------- Support level and guess mode ----------
  levelInputs.forEach((input) => input.addEventListener("change", async () => {
    if (!input.checked) return;
    level = Number(input.value);
    renderLevelHint();
    const res = await pageCall({ type: "MAP_VIEW", level, guess });
    if (!res.ok) setMapStatus(friendlyError(res.error), "error");
  }));

  guessBtn.addEventListener("click", async () => {
    guess = !switchOn(guessBtn);
    setSwitch(guessBtn, guess);
    const res = await pageCall({ type: "MAP_VIEW", level, guess });
    if (!res.ok) return setMapStatus(friendlyError(res.error), "error");
    renderScore(res);
    if (guess && !res.total) {
      scoreEl.textContent = "Highlight the article first: the key sentences are what you guess.";
    }
  });

  onPageMessage("GUESS_STATE", (msg) => {
    const n = (v) => (Number.isInteger(v) && v >= 0 ? v : 0);
    renderScore({ right: n(msg.right), tried: n(msg.tried), total: n(msg.total) });
  });

  onPageMessage("HIGHLIGHTS_STATE", (msg) => {
    hasHighlights = Array.isArray(msg.items) && msg.items.length > 0;
    renderLevelHint();
  });

  // ---------- Another tab or page: show its map, if it has one ----------
  self.scrMapRefresh = async function () {
    const asked = ++generation;
    sections = [];
    level = 2;
    guess = false;
    render();
    showView();
    renderScore(null);
    setMapStatus("");
    const res = await send({ type: "OUTLINE", cachedOnly: true });
    if (asked !== generation || !res.ok || !res.data) return;
    sections = Array.isArray(res.data.sections) ? res.data.sections : [];
    render();
    const state = await pageCall({ type: "MAP_STATE" });
    if (asked !== generation || !state.ok) return;
    level = [1, 2, 3].includes(state.level) ? state.level : 2;
    guess = state.guess === true;
    showView();
    renderScore(state);
  };

  showView();
  scrMapRefresh();
})();
