import { gettext } from "../utils/i18n";

// Presentation only: this guide never opens challenges or requests instance data.
const steps = [
  [
    "navigation",
    gettext("Find your way"),
    gettext("Use the sidebar to move between event pages."),
  ],
  [
    "status",
    gettext("Filter challenges"),
    gettext("Switch between all, unsolved and solved challenges."),
  ],
  [
    "categories",
    gettext("Choose a category"),
    gettext("Filter the board by category."),
  ],
  [
    "tile",
    gettext("Read a challenge tile"),
    gettext("See points and solve counts. A check marks your solves."),
  ],
  [
    "tile",
    gettext("Submit a flag"),
    gettext("Open a tile for the brief, files, hints and flag box."),
  ],
  [
    "instance",
    gettext("Use an instance"),
    gettext("Open a container challenge to manage your instance."),
  ],
  [
    "scoreboard",
    gettext("Follow the scores"),
    gettext("See standings and scores on the scoreboard."),
  ],
  [
    "appearance",
    gettext("Make it yours"),
    gettext("Choose light or dark mode and a Teal or Olive palette."),
  ],
  [
    "account",
    gettext("Your account"),
    gettext("Find your profile, team and settings here."),
  ],
];

function visible(element) {
  return (
    element.getClientRects().length > 0 &&
    getComputedStyle(element).visibility !== "hidden" &&
    !element.closest("[hidden], [x-cloak]")
  );
}

function targets(name) {
  const selector =
    name === "instance" ? '[data-tour-instance="true"]' : `[data-tour="${name}"]`;
  return [...document.querySelectorAll(selector)];
}

function available(step) {
  return targets(step[0]).some(
    element =>
      visible(element) ||
      // The shell uses a drawer below 992px, including all phones below 768px.
      (window.matchMedia("(max-width: 991px)").matches &&
        element.closest("#base-navbars") &&
        !element.closest("[hidden]")),
  );
}

function initTour() {
  const replay = document.querySelector("[data-tour-replay]");
  const userId = window.init?.userId;
  if (!replay || !userId || !window.HTMLDialogElement?.prototype.showModal) return;

  const storageKey = `dee-tour-player-v1:${userId}`;
  const settings = window.init?.themeSettings;
  const autoEnabled = !(
    settings &&
    typeof settings === "object" &&
    !Array.isArray(settings) &&
    !("error" in settings) &&
    settings.tour === false
  );
  let dialog;
  let card;
  let heading;
  let description;
  let counter;
  let back;
  let next;
  let ring;
  let shades;
  let activeSteps = [];
  let index = 0;
  let previousFocus;
  let observer;
  let timer;
  let frame;

  function stopWaiting() {
    observer?.disconnect();
    clearTimeout(timer);
    window.removeEventListener("hashchange", scheduleAuto);
    document.removeEventListener("visibilitychange", scheduleAuto);
  }

  function finish(remember = true) {
    if (!dialog) return;
    window.removeEventListener("keydown", onKey, true);
    window.removeEventListener("resize", schedulePosition);
    window.removeEventListener("scroll", schedulePosition, true);
    cancelAnimationFrame(frame);
    const closing = dialog;
    dialog = null;
    closing.close();
    closing.remove();
    if (remember) {
      try {
        localStorage.setItem(storageKey, "done");
      } catch {
        // A blocked store must not prevent dismissing the tour.
      }
    }
    // Bootstrap closes the replay dropdown after its click handler runs.
    const focusTarget =
      previousFocus?.isConnected && visible(previousFocus)
        ? previousFocus
        : document.querySelector('[data-tour="account"] > button');
    if (focusTarget && visible(focusTarget)) focusTarget.focus({ preventScroll: true });
    else document.querySelector(".navbar-toggler")?.focus({ preventScroll: true });
  }

  function safely(callback) {
    try {
      callback();
    } catch {
      // Remove the modal immediately if a target or layout operation fails.
      finish(false);
    }
  }

  function position() {
    if (!dialog) return;
    const width = window.innerWidth;
    const height = window.innerHeight;
    let elements = targets(activeSteps[index][0]).filter(visible);
    if (activeSteps[index][0] === "account") {
      elements = elements.map(element => element.querySelector("button") || element);
    }
    // A step explains one tile; appearance explains both adjacent controls.
    if (activeSteps[index][0] !== "appearance") elements = elements.slice(0, 1);
    const rects = elements.map(element => element.getBoundingClientRect());
    const clamp = (value, max) => Math.max(0, Math.min(value, max));
    const left = rects.length
      ? clamp(Math.min(...rects.map(r => r.left)) - 6, width)
      : 0;
    const top = rects.length
      ? clamp(Math.min(...rects.map(r => r.top)) - 6, height)
      : 0;
    const right = rects.length
      ? clamp(Math.max(...rects.map(r => r.right)) + 6, width)
      : 0;
    const bottom = rects.length
      ? clamp(Math.max(...rects.map(r => r.bottom)) + 6, height)
      : 0;
    const highlighted = right > left && bottom > top;
    const box = (element, x, y, w, h) => {
      Object.assign(element.style, {
        left: `${x}px`,
        top: `${y}px`,
        width: `${w}px`,
        height: `${h}px`,
      });
    };
    ring.hidden = !highlighted;
    box(ring, left, top, right - left, bottom - top);
    if (highlighted) {
      box(shades[0], 0, 0, width, top);
      box(shades[1], 0, bottom, width, height - bottom);
      box(shades[2], 0, top, left, bottom - top);
      box(shades[3], right, top, width - right, bottom - top);
    } else {
      box(shades[0], 0, 0, width, height);
      shades.slice(1).forEach(shade => box(shade, 0, 0, 0, 0));
    }
    const { width: cardWidth, height: cardHeight } = card.getBoundingClientRect();
    let x = (width - cardWidth) / 2;
    let y = (height - cardHeight) / 2;
    if (highlighted) {
      if (width - right >= cardWidth + 24) {
        x = right + 12;
        y = top;
      } else if (left >= cardWidth + 24) {
        x = left - cardWidth - 12;
        y = top;
      } else if (height - bottom >= cardHeight + 24) {
        x = left;
        y = bottom + 12;
      } else if (top >= cardHeight + 24) {
        x = left;
        y = top - cardHeight - 12;
      }
    }
    card.style.left = `${Math.max(12, Math.min(x, width - cardWidth - 12))}px`;
    card.style.top = `${Math.max(12, Math.min(y, height - cardHeight - 12))}px`;
  }

  function schedulePosition() {
    cancelAnimationFrame(frame);
    frame = requestAnimationFrame(() => safely(position));
  }

  function showStep() {
    const step = activeSteps[index];
    heading.textContent = step[1];
    description.textContent = step[2];
    if (step[0] === "account" && window.init?.userMode !== "teams") {
      description.textContent = gettext("Find your profile and settings here.");
    }
    counter.textContent = gettext("%(current)s of %(total)s", {
      current: index + 1,
      total: activeSteps.length,
    });
    back.disabled = index === 0;
    next.textContent =
      index === activeSteps.length - 1 ? gettext("Finish") : gettext("Next");
    targets(step[0])
      .find(visible)
      ?.scrollIntoView({ block: "nearest", behavior: "instant" });
    position();
    heading.focus({ preventScroll: true });
  }

  function move(direction) {
    let candidate = index + direction;
    while (candidate >= 0 && candidate < activeSteps.length) {
      if (available(activeSteps[candidate])) {
        index = candidate;
        showStep();
        return;
      }
      activeSteps.splice(candidate, 1);
      if (direction < 0) {
        index--;
        candidate--;
      }
    }
    if (direction > 0) finish();
    else showStep();
  }

  function onKey(event) {
    if (!dialog) return;
    if (!["Escape", "ArrowLeft", "ArrowRight", "Tab"].includes(event.key)) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    safely(() => {
      if (event.key === "Escape") finish();
      if (event.key === "ArrowLeft") move(-1);
      if (event.key === "ArrowRight") move(1);
      if (event.key === "Tab") {
        const buttons = [...card.querySelectorAll("button:not(:disabled)")];
        const current = buttons.indexOf(document.activeElement);
        const delta = event.shiftKey ? -1 : 1;
        const target =
          current < 0
            ? event.shiftKey
              ? buttons.length - 1
              : 0
            : (current + delta + buttons.length) % buttons.length;
        buttons[target].focus();
      }
    });
  }

  function start() {
    if (dialog) return;
    activeSteps = steps.filter(available);
    if (!activeSteps.length) return;
    stopWaiting();
    previousFocus = document.activeElement;
    index = 0;
    dialog = document.createElement("dialog");
    dialog.className = "dee-tour";
    dialog.setAttribute("role", "dialog");
    dialog.setAttribute("aria-modal", "true");
    dialog.setAttribute("aria-labelledby", "dee-player-tour-title");
    dialog.setAttribute(
      "aria-describedby",
      "dee-player-tour-copy dee-player-tour-count",
    );
    dialog.innerHTML = `
      <div class="dee-tour-shade" aria-hidden="true"></div>
      <div class="dee-tour-shade" aria-hidden="true"></div>
      <div class="dee-tour-shade" aria-hidden="true"></div>
      <div class="dee-tour-shade" aria-hidden="true"></div>
      <div class="dee-tour-ring" aria-hidden="true"></div>
      <section class="dee-tour-card">
        <p class="dee-tour-count" id="dee-player-tour-count"></p>
        <h2 id="dee-player-tour-title" tabindex="-1"></h2>
        <p id="dee-player-tour-copy"></p>
        <div class="dee-tour-actions">
          <button type="button" data-action="skip"></button>
          <button type="button" data-action="back"></button>
          <button type="button" data-action="next"></button>
        </div>
      </section>`;
    document.body.append(dialog);
    // If the stylesheet failed to load, leave the page usable.
    if (getComputedStyle(dialog).getPropertyValue("--dee-tour-ready").trim() !== "1") {
      finish(false);
      return;
    }
    card = dialog.querySelector(".dee-tour-card");
    heading = dialog.querySelector("h2");
    description = dialog.querySelector("#dee-player-tour-copy");
    counter = dialog.querySelector(".dee-tour-count");
    back = dialog.querySelector('[data-action="back"]');
    next = dialog.querySelector('[data-action="next"]');
    dialog.querySelector('[data-action="skip"]').textContent = gettext("Skip");
    back.textContent = gettext("Back");
    next.textContent = gettext("Next");
    ring = dialog.querySelector(".dee-tour-ring");
    shades = [...dialog.querySelectorAll(".dee-tour-shade")];
    dialog.addEventListener("cancel", event => {
      event.preventDefault();
      finish();
    });
    dialog.addEventListener("click", event =>
      safely(() => {
        const action = event.target.closest("button")?.dataset.action;
        if (action === "skip") finish();
        if (action === "back") move(-1);
        if (action === "next") move(1);
      }),
    );
    window.addEventListener("keydown", onKey, true);
    window.addEventListener("resize", schedulePosition);
    window.addEventListener("scroll", schedulePosition, true);
    dialog.showModal();
    showStep();
  }

  replay.addEventListener("click", () => safely(start));

  function tryAuto() {
    if (document.hidden || window.location.hash || dialog) return;
    if (
      document.querySelector(
        ".modal.show, .modal.showing, dialog[open], .dee-drawer-open",
      )
    )
      return;
    if (!targets("status").some(visible)) return;
    // Another tab may have completed the tour while this board was loading.
    try {
      if (localStorage.getItem(storageKey)) {
        stopWaiting();
        return;
      }
    } catch {
      // Still allow a tour in this page when persistence is unavailable.
    }
    start();
  }

  function scheduleAuto() {
    clearTimeout(timer);
    timer = setTimeout(() => safely(tryAuto), 150);
  }

  const root = (window.init?.urlRoot || "").replace(/\/$/, "");
  if (
    autoEnabled &&
    window.location.pathname.replace(/\/$/, "") === `${root}/challenges`
  ) {
    observer = new MutationObserver(scheduleAuto);
    observer.observe(document.body, {
      childList: true,
      subtree: true,
      attributes: true,
    });
    window.addEventListener("hashchange", scheduleAuto);
    document.addEventListener("visibilitychange", scheduleAuto);
    scheduleAuto();
  }
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initTour, { once: true });
} else {
  initTour();
}
