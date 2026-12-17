import { gettext } from "../utils/i18n";
import { Collapse } from "bootstrap";

function initPalette() {
  const group = document.querySelector(".dee-sidebar .dee-palette");
  if (!group) return;

  const root = document.documentElement;
  const choices = group.querySelectorAll("button[value]");
  const toggle = group.querySelector(".dee-palette-toggle");
  function syncPalette() {
    choices.forEach(choice => {
      const active = choice.value === root.dataset.deePalette;
      choice.setAttribute("aria-pressed", String(active));
      if (!active) {
        toggle.title = choice.title;
        toggle.setAttribute("aria-label", choice.title);
      }
    });
  }

  group.addEventListener("click", event => {
    const button = event.target.closest("button");
    if (!button) return;
    const palette =
      button.value || (root.dataset.deePalette === "olive" ? "teal" : "olive");
    root.dataset.deePalette = palette;
    syncPalette();
    // Canvas charts observe only data-bs-theme. Notify them without changing mode.
    const mode = root.getAttribute("data-bs-theme");
    if (mode) root.setAttribute("data-bs-theme", mode);
    try {
      localStorage.setItem("dee-palette", palette);
    } catch {
      // The palette still applies to the current page.
    }
  });
  syncPalette();
}

function initSidebar(mobile) {
  const toggle = document.querySelector(".dee-sidebar-toggle");
  if (!toggle) return;

  const root = document.documentElement;
  const collapseLabel = toggle.getAttribute("aria-label");
  const labels = document.querySelectorAll(".dee-sidebar .dee-nav-label");

  function syncSidebar() {
    const collapsed =
      !mobile.matches && root.classList.contains("dee-sidebar-collapsed");
    toggle.setAttribute("aria-expanded", String(!collapsed));
    toggle.title = collapsed ? toggle.dataset.expandLabel : collapseLabel;
    toggle.setAttribute("aria-label", toggle.title);

    labels.forEach(label => {
      const control = label.closest("a, button");
      if (collapsed) control.title = label.textContent.trim();
      else control.removeAttribute("title");
    });
  }

  toggle.addEventListener("click", () => {
    const collapsed = root.classList.toggle("dee-sidebar-collapsed");
    syncSidebar();
    try {
      localStorage.setItem("dee-sidebar", collapsed ? "collapsed" : "expanded");
    } catch {
      // The toggle still works when the browser blocks storage.
    }
  });
  mobile.addEventListener("change", syncSidebar);
  syncSidebar();
}

// Presentation only: navigation focus, initials and tabs over existing content.
function initShell() {
  const initials = name =>
    name
      .trim()
      .split(/\s+/)
      .slice(0, 2)
      .map(word => word[0])
      .join("")
      .toUpperCase();
  const userName = window.init?.userName || gettext("Account");
  document.querySelectorAll("[data-dee-user-initials]").forEach(el => {
    el.textContent = initials(userName);
  });
  document.querySelectorAll("[data-dee-user-name]").forEach(el => {
    el.textContent = userName;
  });
  document.querySelectorAll("[data-dee-team-name]").forEach(el => {
    el.textContent = window.init?.teamName || gettext("Your account");
  });
  document.querySelectorAll(".dee-sidebar a.nav-link").forEach(link => {
    if (new URL(link.href).pathname === window.location.pathname) {
      link.setAttribute("aria-current", "page");
    }
  });

  const drawer = document.getElementById("base-navbars");
  const toggle = document.querySelector(".navbar-toggler");
  const mobile = window.matchMedia("(max-width: 991px)");
  initSidebar(mobile);
  initPalette();
  if (drawer && toggle) {
    const background = [...document.querySelectorAll("body > main, body > footer")];
    const previousInert = new Map();
    function lockDrawer(open) {
      document.body.classList.toggle("dee-drawer-open", open);
      background.forEach(el => {
        if (open) {
          if (!previousInert.has(el)) previousInert.set(el, el.inert);
          el.inert = true;
        } else if (previousInert.has(el)) {
          el.inert = previousInert.get(el);
          previousInert.delete(el);
        }
      });
    }
    drawer.addEventListener("show.bs.collapse", () => {
      if (mobile.matches) lockDrawer(true);
    });
    drawer.addEventListener("shown.bs.collapse", () => {
      if (!mobile.matches) return;
      lockDrawer(true);
      drawer.querySelector("a, button")?.focus();
    });
    drawer.addEventListener("hidden.bs.collapse", () => {
      lockDrawer(false);
      if (mobile.matches) toggle.focus();
    });
    mobile.addEventListener("change", () => {
      lockDrawer(false);
      Collapse.getOrCreateInstance(drawer, { toggle: false }).hide();
    });
    drawer.addEventListener("click", event => {
      const link = event.target.closest("a[href]");
      if (
        mobile.matches &&
        link &&
        !link.hasAttribute("data-bs-toggle") &&
        link.getAttribute("href") !== "#"
      ) {
        Collapse.getOrCreateInstance(drawer, { toggle: false }).hide();
      }
    });
    document.addEventListener("keydown", event => {
      if (!mobile.matches || !drawer.classList.contains("show")) return;
      if (event.key === "Escape") {
        event.preventDefault();
        Collapse.getOrCreateInstance(drawer, { toggle: false }).hide();
        return;
      }
      if (event.key !== "Tab") return;
      const focusable = [
        toggle,
        ...drawer.querySelectorAll("a[href], button, select, [tabindex]"),
      ].filter(
        el =>
          el.getClientRects().length &&
          getComputedStyle(el).visibility !== "hidden" &&
          !el.disabled &&
          el.tabIndex >= 0,
      );
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (
        !event.shiftKey &&
        (document.activeElement === last || !focusable.includes(document.activeElement))
      ) {
        event.preventDefault();
        first.focus();
      }
    });
  }

  const tabs = document.querySelector(".dee-profile-tabs");
  if (!tabs) return;
  const sections = [...document.querySelectorAll("[data-dee-profile-section]")];
  if (!sections.length) {
    tabs.remove();
    return;
  }
  tabs.setAttribute("role", "tablist");
  const buttons = sections.map((section, index) => {
    const button = document.createElement("button");
    button.type = "button";
    button.id = `dee-profile-tab-${index}`;
    button.textContent =
      section.querySelector("h3")?.textContent.trim() ||
      section.dataset.deeProfileSection;
    button.setAttribute("role", "tab");
    section.id = section.id || `dee-profile-section-${index}`;
    section.setAttribute("role", "tabpanel");
    section.setAttribute("aria-labelledby", button.id);
    section.tabIndex = 0;
    button.setAttribute("aria-controls", section.id);
    tabs.append(button);
    return button;
  });
  function select(index) {
    sections.forEach((section, i) => {
      section.hidden = i !== index;
      buttons[i].setAttribute("aria-selected", String(i === index));
      buttons[i].tabIndex = i === index ? 0 : -1;
    });
    // Charts measure their container again when the activity tab becomes visible.
    window.dispatchEvent(new Event("resize"));
  }
  buttons.forEach((button, index) => {
    button.addEventListener("click", () => select(index));
    button.addEventListener("keydown", event => {
      let next;
      if (event.key === "ArrowRight") next = (index + 1) % buttons.length;
      if (event.key === "ArrowLeft")
        next = (index + buttons.length - 1) % buttons.length;
      if (event.key === "Home") next = 0;
      if (event.key === "End") next = buttons.length - 1;
      if (next !== undefined) {
        event.preventDefault();
        select(next);
        buttons[next].focus();
      }
    });
  });
  const solves = sections.findIndex(
    section => section.dataset.deeProfileSection === "Solves",
  );
  select(solves < 0 ? 0 : solves);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initShell, { once: true });
} else {
  initShell();
}
