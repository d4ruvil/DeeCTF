const tourKey = "dee-tour-admin-v1";
const cardKey = "dee-admin-getting-started";
const card = document.querySelector(".dee-getting-started");
const replay = document.querySelector("[data-tour-replay]");
const drawer = window.matchMedia("(width < 992px)");

function remembered(key) {
  try {
    return localStorage.getItem(key) !== null;
  } catch (_error) {
    // Avoid repeated automatic tours if we cannot remember a dismissal.
    return key === tourKey;
  }
}

function remember(key) {
  try {
    localStorage.setItem(key, "1");
  } catch (_error) {
    // Dismissal and replay still work on this page.
  }
}

// Config normally restores the previous Bootstrap tab. Honour checklist links.
if (
  document.getElementById("config-sidebar") &&
  ["#general", "#ctftime"].includes(location.hash)
) {
  const tab = document.querySelector(
    `#config-sidebar a[href="${location.hash}"]`,
  );
  if (tab) {
    try {
      sessionStorage.setItem("activeTab", location.hash);
    } catch (_error) {
      tab.click();
    }
  }
}

if (card) {
  card.hidden = remembered(cardKey);
  const dismiss = card.querySelector("[data-dismiss-started]");
  dismiss.addEventListener("click", () => {
    card.hidden = true;
    remember(cardKey);
    document.getElementById("dee-main").focus({ preventScroll: true });
  });
  dismiss.hidden = false;
}

const features = {
  "anticheat.index": "Review incidents. Bans are never automatic.",
  "twofa.admin": "Choose login methods and who needs 2FA.",
  "registration.admin": "Approve signups and manage the waitlist.",
  "blood.page": "Set bonuses and announcements for the first solves.",
  "certificates.admin": "Choose who qualifies and what each certificate says.",
  "ops.live": "Check player activity and system health during the event.",
  "roles.page": "Give staff access as authors, judges or support staff.",
  "writeups.admin": "Review players’ explanations of their solves.",
  "archive.admin": "Freeze a copy of the results after the event.",
  "library.page": "Save challenges to reuse in future events.",
};

function availableSteps() {
  const steps = [];
  const targets = Object.create(null);
  document.querySelectorAll(".dee-admin-sidebar [data-tour]").forEach((el) => {
    // A closed mobile drawer hides all its children, even available links.
    const style = getComputedStyle(el);
    if (
      el.closest("[hidden]") ||
      style.display === "none" ||
      style.visibility === "hidden"
    )
      return;
    if (!drawer.matches && !el.getClientRects().length) return;
    const key = el.dataset.tour;
    if (!targets[key]) targets[key] = [];
    targets[key].push(el);
  });

  function add(key, title, text, pair) {
    if (!targets[key]) return;
    steps.push({
      key,
      title,
      text,
      elements: targets[key].concat(targets[pair] || []),
    });
  }

  add(
    "groups",
    "Admin sidebar",
    "Pages are grouped by task and filtered by role.",
  );
  add(
    "challenges",
    "Challenges",
    targets.config
      ? "Create a challenge or use Bulk upload for a ZIP file."
      : "Create challenges and edit the ones assigned to you.",
  );
  if (targets.users && targets.teams) {
    add(
      "users",
      "Users and teams",
      "Find player accounts and check team membership.",
      "teams",
    );
  } else {
    add("users", "Users", "Find player accounts and review their activity.");
    add("teams", "Teams", "Find teams and check their members.");
  }
  if (targets.submissions && targets.scoreboard) {
    add(
      "submissions",
      "Submissions and scoreboard",
      "Review flag attempts and check the standings.",
      "scoreboard",
    );
  } else {
    add(
      "submissions",
      "Submissions",
      "Review correct and incorrect flag attempts.",
    );
    add("scoreboard", "Scoreboard", "Check the standings and scores.");
  }
  for (const [key, text] of Object.entries(features)) {
    if (targets[key]) add(key, targets[key][0].title, text);
  }
  add("config", "Config", "Set event times, visibility and theme settings.");
  add(
    "appearance",
    "Theme and palette",
    "Switch between light and dark, then choose Teal or Olive.",
  );
  add(
    "collapse",
    "Sidebar width",
    "Collapse the sidebar for more space. Expand it for labels.",
  );
  return steps;
}

function startTour() {
  let steps = availableSteps();
  if (!steps.length) return;
  let index = 0;
  const previous = document.activeElement;
  const scrollPositions = Array.from(
    document.querySelectorAll(".dee-nav-scroll, #base-navbars"),
    (el) => [el, el.scrollTop],
  );
  const dialog = document.createElement("dialog");
  dialog.className = "dee-admin-tour";
  dialog.setAttribute("role", "dialog");
  dialog.setAttribute("aria-labelledby", "dee-tour-title");
  dialog.setAttribute("aria-describedby", "dee-tour-description");
  dialog.innerHTML = `
    <div class="dee-tour-ring" aria-hidden="true" hidden></div>
    <div class="dee-card dee-card-body">
      <div aria-live="polite" aria-atomic="true">
        <small></small>
        <h2 id="dee-tour-title"></h2>
        <p id="dee-tour-description"></p>
      </div>
      <div class="dee-tour-actions">
        <button type="button" class="btn btn-link">Skip</button>
        <button type="button" class="btn">Back</button>
        <button type="button" class="btn btn-primary" autofocus>Next</button>
      </div>
    </div>`;
  const ring = dialog.querySelector(".dee-tour-ring");
  const panel = dialog.querySelector(".dee-card");
  const [skip, back, next] = dialog.querySelectorAll("button");

  function finish() {
    window.removeEventListener("keydown", onKey, true);
    window.removeEventListener("resize", resize);
    dialog.close();
    dialog.remove();
    for (const [el, top] of scrollPositions) el.scrollTop = top;
    if (previous.isConnected) previous.focus({ preventScroll: true });
  }

  function show() {
    const { title, text, elements } = steps[index];
    dialog.querySelector("small").textContent =
      `${index + 1} of ${steps.length}`;
    dialog.querySelector("h2").textContent = title;
    dialog.querySelector("p").textContent = text;
    back.disabled = index === 0;
    next.textContent = index === steps.length - 1 ? "Finish" : "Next";
    if (!index && dialog.open) next.focus();
    ring.hidden = true;
    panel.style.top = "";
    if (drawer.matches) return;

    // Keep both links in a paired step visible inside the scrollable sidebar.
    for (const el of elements) el.scrollIntoView({ block: "nearest" });
    const boxes = elements.map((el) => el.getBoundingClientRect());
    const top = Math.min(...boxes.map((box) => box.top));
    const bottom = Math.max(...boxes.map((box) => box.bottom));
    const left = Math.min(...boxes.map((box) => box.left));
    const right = Math.max(...boxes.map((box) => box.right));
    if (bottom <= top || right <= left) return;
    Object.assign(ring.style, {
      top: `${top - 4}px`,
      left: `${left - 4}px`,
      height: `${bottom - top + 8}px`,
      width: `${right - left + 8}px`,
    });
    ring.hidden = false;
    const edge = panel.offsetHeight / 2 + 12;
    const center = Math.max(
      edge,
      Math.min((top + bottom) / 2, dialog.clientHeight - edge),
    );
    panel.style.top = `${center}px`;
  }

  function resize() {
    const key = steps[index].key;
    steps = availableSteps();
    if (!steps.length) return finish();
    const current = steps.findIndex((step) => step.key === key);
    index = current < 0 ? Math.min(index, steps.length - 1) : current;
    show();
  }

  function move(delta) {
    if (index + delta < 0) return;
    if (index + delta >= steps.length) return finish();
    index += delta;
    show();
  }

  // Handle keys before the mobile drawer's Escape and Tab handlers.
  function onKey(event) {
    if (event.key === "Tab") {
      event.stopPropagation();
      if (event.shiftKey && document.activeElement === skip) {
        event.preventDefault();
        next.focus();
      } else if (!event.shiftKey && document.activeElement === next) {
        event.preventDefault();
        skip.focus();
      }
      return;
    }
    if (!["Escape", "ArrowLeft", "ArrowRight"].includes(event.key)) return;
    event.preventDefault();
    event.stopPropagation();
    if (event.key === "Escape") finish();
    else move(event.key === "ArrowLeft" ? -1 : 1);
  }

  skip.addEventListener("click", finish);
  back.addEventListener("click", () => move(-1));
  next.addEventListener("click", () => move(1));
  dialog.addEventListener("cancel", finish);
  document.body.append(dialog);
  try {
    dialog.showModal();
    show();
    window.addEventListener("keydown", onKey, true);
    window.addEventListener("resize", resize);
    remember(tourKey);
  } catch (_error) {
    finish();
  }
}

if (
  replay &&
  typeof document.createElement("dialog").showModal === "function"
) {
  replay.addEventListener("click", startTour);
  replay.hidden = false;
  if (card && card.dataset.tourAuto === "true" && !remembered(tourKey)) {
    startTour();
  }
}
