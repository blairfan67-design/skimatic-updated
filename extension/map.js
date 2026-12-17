// Article map on the page: the article's skeleton, drawn in the margin.
//
// The backend's /outline splits the article into sections (runs of paragraphs that
// do one job). Here every section gets a colored rule beside its paragraphs and a
// small label above its first one, in the reader's role colors. The rule's line
// style is the role's underline style (solid, dotted, dashed, double), so the roles
// can be told apart without color.
//
// How much help the page gives ("Support" in the panel):
//   1  Skeleton       rules and labels only; the key sentences are hidden
//   2  Key sentences  + the highlights from /analyze (the default)
//   3  Backbone       + every key sentence shows its backbone (one /simplify each)
// Guess mode hides the key sentences; the reader clicks the sentence they think is
// the key one in a paragraph, and the page shows whether it was.
//
// Builds on content.js (self.SCR_PAGE). See docs/ACCESSIBILITY.md, "Article map".

(function () {
  if (self.__scrMapLoaded) return; // guard against double injection
  self.__scrMapLoaded = true;
  const P = self.SCR_PAGE;
  if (!P) return;
  const html = document.documentElement;

  let sections = [];   // [{start_id, end_id, role, label}] for this page
  let level = 2;       // 1 | 2 | 3, see above
  let guess = false;
  let tally = { right: 0, tried: 0, total: 0 };
  let coreRun = 0;     // bumped to stop a running "Backbone" pass
  const autoCore = new Set(); // sentences the Backbone level simplified (by sentence text)

  const roleName = (role) => (SCR_ROLES.find((r) => r.key === role) || {}).label || "";
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const sentenceKey = (mark) =>
    P.marksFor(SCR.idOf(mark)).map((m) => m.dataset.scrOriginal ?? m.textContent).join("");

  // ---------- Drawing ----------
  function clearPaint() {
    document.querySelectorAll(".scr-sec-label").forEach((el) => el.remove());
    document.querySelectorAll(".scr-sec, .scr-guessable, .scr-guess-right, .scr-guess-wrong").forEach((el) => {
      el.classList.remove("scr-sec", "scr-sec-first", "scr-sec-last", "scr-sec-inset",
        "scr-guessable", "scr-guess-right", "scr-guess-wrong");
      delete el.dataset.scrSecRole;
      el.style.removeProperty("--scr-sec-gap");
    });
  }

  let painting = false;
  function paint() {
    painting = true;
    try {
      clearPaint();
      if (sections.length) {
        P.showColors(); // the reader's role colors, written onto <html> now that they're used
        P.checkDarkSite();
      }
      let mapped = 0;
      sections.forEach((s) => {
        const blocks = [];
        for (let id = s.start_id; id <= s.end_id; id++) {
          const block = P.findParagraphBlock(id);
          if (block && !blocks.includes(block)) blocks.push(block);
        }
        if (!blocks.length) return;
        mapped++;
        blocks.forEach((b, i) => {
          b.classList.add("scr-sec");
          b.classList.toggle("scr-sec-first", i === 0);
          b.classList.toggle("scr-sec-last", i === blocks.length - 1);
          b.dataset.scrSecRole = s.role;
        });
        // A label above the section, outside the paragraph, so the article's own
        // text (what Readability, highlighting and read-aloud see) stays the same.
        const label = document.createElement("div");
        label.className = "scr-sec-label";
        label.dataset.scrSecRole = s.role;
        label.setAttribute("data-scr-ignore", "");
        const dot = document.createElement("span");
        dot.className = "scr-sec-dot";
        dot.setAttribute("aria-hidden", "true");
        const text = document.createElement("span");
        text.className = "scr-sec-text";
        text.textContent = s.label || roleName(s.role);
        const role = document.createElement("span");
        role.className = "scr-sec-role";
        role.textContent = roleName(s.role);
        label.append(dot, text, role);
        blocks[0].before(label);
      });
      measureGaps();
      watchSizes();
      applyView();
      return { mapped, total: sections.length };
    } finally {
      painting = false;
    }
  }

  // One unbroken rule per section: each paragraph's rule reaches down to the next
  // paragraph of the same section (the gap is the page's own paragraph margin).
  function measureGaps() {
    const blocks = [...document.querySelectorAll(".scr-sec")];
    // The rule sits 18px left of the text; with no room there (text at the window's
    // edge), the paragraph is indented instead. Measured without the indent.
    blocks.forEach((b) => b.classList.remove("scr-sec-inset"));
    blocks.forEach((b) => b.classList.toggle("scr-sec-inset", b.getBoundingClientRect().left < 22));
    blocks.forEach((b, i) => {
      b.style.removeProperty("--scr-sec-gap");
      if (b.classList.contains("scr-sec-last")) return;
      const next = blocks[i + 1];
      if (!next) return;
      const gap = next.getBoundingClientRect().top - b.getBoundingClientRect().bottom;
      if (gap > 0 && gap < 120) b.style.setProperty("--scr-sec-gap", `${Math.round(gap)}px`);
    });
  }

  // Re-measure when a paragraph changes size: window width, reading settings, a
  // sentence shown as its backbone, a guess badge.
  let gapTimer = 0;
  const remeasure = () => {
    if (!sections.length) return;
    clearTimeout(gapTimer);
    gapTimer = setTimeout(measureGaps, 120);
  };
  addEventListener("resize", remeasure);
  const sizes = new ResizeObserver(remeasure);
  function watchSizes() {
    sizes.disconnect();
    document.querySelectorAll(".scr-sec").forEach((b) => sizes.observe(b));
  }
  // Reading settings (font, size, spacing) move paragraphs around.
  chrome.storage.onChanged.addListener((changes, area) => {
    if (area === "sync" && changes.reading && sections.length) setTimeout(measureGaps, 100);
  });

  // The reading view opened or closed, or the page re-painted its highlights: the
  // paragraphs to draw beside may be other elements now.
  let repaintTimer = 0;
  function scheduleRepaint() {
    if (painting || !sections.length) return;
    clearTimeout(repaintTimer);
    repaintTimer = setTimeout(() => { if (sections.length) paint(); }, 0);
  }
  P.on("blocks", scheduleRepaint);
  P.on("highlights", scheduleRepaint);

  // ---------- Support level and guess mode ----------
  function applyView() {
    const on = sections.length > 0;
    html.classList.toggle("scr-map-on", on);
    html.classList.toggle("scr-map-hide", on && (level === 1 || guess));
    html.classList.toggle("scr-guess", on && guess);
    P.refreshMarkButtons(); // hidden key sentences stop being buttons for screen readers

    if (on && guess) markGuessable();
    if (on && level === 3 && !guess) runBackbone();
    else stopBackbone();
  }

  // Paragraphs that hold a key sentence can be guessed in (once each).
  function markGuessable() {
    const blocks = new Set();
    P.firstMarks().forEach((m) => {
      if (P.isRoleHidden(SCR.roleOf(m))) return;
      const block = m.closest(".scr-block");
      if (block) blocks.add(block);
    });
    blocks.forEach((b) => {
      if (!b.classList.contains("scr-guess-right") && !b.classList.contains("scr-guess-wrong")) {
        b.classList.add("scr-guessable");
      }
    });
    tally.total = blocks.size;
  }

  async function runBackbone() {
    const run = ++coreRun;
    const todo = P.firstMarks().filter((m) => !P.isSimplified(m) && !P.isRoleHidden(SCR.roleOf(m)));
    if (!todo.length) return;
    P.announce(`Showing the backbone of ${todo.length} key sentence${todo.length === 1 ? "" : "s"}.`);
    for (const mark of todo) {
      if (run !== coreRun) return; // the reader changed the level meanwhile
      if (!mark.isConnected || P.isSimplified(mark)) continue;
      const key = sentenceKey(mark);
      if (await P.toggleBackbone(mark, true)) autoCore.add(key);
      // background.js allows 8 /simplify requests per 10 seconds per tab.
      await sleep(1300);
    }
  }

  // Leaving the Backbone level: put back the full sentences it simplified (no AI
  // call: the original text is kept on the page). Sentences the reader clicked
  // themselves stay as they are.
  function stopBackbone() {
    coreRun++;
    if (!autoCore.size) return;
    P.firstMarks().forEach((m) => {
      if (P.isSimplified(m) && autoCore.has(sentenceKey(m))) P.toggleBackbone(m, true);
    });
    autoCore.clear();
  }

  // Guess mode: a real click in a paragraph that holds a key sentence is a guess.
  // Right if it lands on the key sentence. Either way the answer is shown.
  P.clickHook = (e) => {
    if (!guess || !sections.length || !e.target.closest) return false;
    const block = e.target.closest(".scr-guessable");
    if (!block) return false;
    e.preventDefault(); // a link inside the paragraph doesn't navigate on a guess
    const hit = e.target.closest("mark.scr-hl");
    const right = !!hit && SCR.isOwnMark(hit) && block.contains(hit) && !P.isRoleHidden(SCR.roleOf(hit));
    block.classList.remove("scr-guessable");
    block.classList.add(right ? "scr-guess-right" : "scr-guess-wrong");
    tally.tried++;
    if (right) tally.right++;
    P.announce(right ? "Yes, that's the key sentence." : "Not quite. The key sentence is shown now.");
    P.notifyPanel({ type: "GUESS_STATE", ...tally });
    return true;
  };

  // ---------- Messages ----------
  const H = P.handlers;
  const isId = (v) => Number.isInteger(v) && v >= 0 && v < 1000;

  H.APPLY_OUTLINE = (msg) => {
    // Checked by the background already; check again, roles become CSS selectors.
    sections = (Array.isArray(msg.sections) ? msg.sections : [])
      .filter((s) => s && isId(s.start_id) && isId(s.end_id) && s.start_id <= s.end_id &&
        SCR_ROLE_KEYS.includes(s.role))
      .slice(0, 40)
      .map((s) => ({
        start_id: s.start_id, end_id: s.end_id, role: s.role,
        label: typeof s.label === "string" ? s.label.slice(0, 48) : "",
      }));
    return { ok: true, data: paint() };
  };

  H.MAP_VIEW = (msg) => {
    const wasGuess = guess;
    level = [1, 2, 3].includes(msg.level) ? msg.level : 2;
    guess = msg.guess === true;
    if (guess && !wasGuess) {
      // A fresh round: every paragraph can be guessed again.
      document.querySelectorAll(".scr-guess-right, .scr-guess-wrong").forEach((b) =>
        b.classList.remove("scr-guess-right", "scr-guess-wrong"));
      tally = { right: 0, tried: 0, total: 0 };
    } else if (!guess && wasGuess) {
      // Round over: the paragraphs go back to the chosen support level.
      document.querySelectorAll(".scr-guessable, .scr-guess-right, .scr-guess-wrong").forEach((b) =>
        b.classList.remove("scr-guessable", "scr-guess-right", "scr-guess-wrong"));
    }
    applyView();
    return { ok: true, level, guess, ...tally };
  };

  H.MAP_STATE = () => ({ ok: true, mapped: sections.length > 0, level, guess, ...tally });

  // Clearing the highlights clears the map too.
  const clearHighlights = H.CLEAR;
  H.CLEAR = (msg) => {
    sections = [];
    guess = false;
    level = 2;
    stopBackbone();
    clearPaint();
    applyView();
    return clearHighlights(msg);
  };
})();
