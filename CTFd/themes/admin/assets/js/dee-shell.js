import $ from "jquery";
import "bootstrap/dist/js/bootstrap.bundle";

// Presentation only: keep these preferences separate from the player theme.
const root = document.documentElement;
const sidebar = document.querySelector(".dee-admin-sidebar");
const drawer = document.getElementById("base-navbars");
const mobileToggle = sidebar.querySelector(".navbar-toggler");
const backdrop = document.querySelector(".dee-drawer-backdrop");
const mobile = window.matchMedia("(width < 992px)");
const themeToggle = sidebar.querySelector("[data-dee-theme-toggle]");
const paletteGroup = sidebar.querySelector(".dee-palette");
const paletteToggle = paletteGroup.querySelector(".dee-palette-toggle");
const railToggle = sidebar.querySelector("[data-dee-sidebar-toggle]");
const pageRegions = document.querySelectorAll(
  ".dee-skip-link, main, body > footer",
);

function remember(key, value) {
  try {
    localStorage.setItem(key, value);
  } catch (_error) {
    // The controls still work when storage is unavailable.
  }
}

function syncControls() {
  const dark = root.getAttribute("data-dee-theme") === "dark";
  const themeLabel = `Switch to ${dark ? "light" : "dark"} theme`;
  themeToggle.title = themeLabel;
  themeToggle.setAttribute("aria-label", themeLabel);
  themeToggle.querySelector("[data-dee-theme-label]").textContent = dark
    ? "Light theme"
    : "Dark theme";
  themeToggle.querySelector("i").className = `fas fa-${dark ? "sun" : "moon"}`;
  paletteGroup.querySelectorAll("button[value]").forEach((choice) => {
    const active = choice.value === root.dataset.deePalette;
    choice.setAttribute("aria-pressed", String(active));
    if (!active) {
      paletteToggle.title = choice.title;
      paletteToggle.setAttribute("aria-label", choice.title);
    }
  });
  const collapsed = root.classList.contains("dee-sidebar-collapsed");
  const railLabel = `${collapsed ? "Expand" : "Collapse"} sidebar`;
  railToggle.title = railLabel;
  railToggle.setAttribute("aria-label", railLabel);
  railToggle.setAttribute("aria-expanded", String(!collapsed));
  railToggle.querySelector(".dee-nav-label").textContent = railLabel;
}

themeToggle.addEventListener("click", () => {
  const theme =
    root.getAttribute("data-dee-theme") === "dark" ? "light" : "dark";
  root.setAttribute("data-dee-theme", theme);
  root.style.colorScheme = theme;
  remember("dee-admin-theme", theme);
  syncControls();
});
paletteGroup.addEventListener("click", (event) => {
  const button = event.target.closest("button");
  if (!button) return;
  const palette =
    button.value || (root.dataset.deePalette === "olive" ? "teal" : "olive");
  root.dataset.deePalette = palette;
  remember("dee-admin-palette", palette);
  syncControls();
});
railToggle.addEventListener("click", () => {
  const collapsed = root.classList.toggle("dee-sidebar-collapsed");
  remember("dee-admin-sidebar", collapsed ? "collapsed" : "expanded");
  syncControls();
  // Charts and editors measure their available width on window resize.
  window.setTimeout(() => window.dispatchEvent(new Event("resize")), 170);
});

function setDrawer(open) {
  const visible = open && mobile.matches;
  root.classList.toggle("dee-drawer-open", visible);
  backdrop.hidden = !visible;
  const label = visible ? "Close navigation" : "Open navigation";
  mobileToggle.setAttribute("aria-label", label);
  mobileToggle.title = label;
  pageRegions.forEach((region) => {
    region.inert = visible;
  });
}
function closeDrawer() {
  if (mobile.matches) $(drawer).collapse("hide");
}
function focusDrawer() {
  (drawer.querySelector("a[href], button") || themeToggle).focus();
}
$(drawer).on("show.bs.collapse", (event) => {
  if (event.target === drawer) setDrawer(true);
});
$(drawer).on("shown.bs.collapse", (event) => {
  if (event.target !== drawer) return;
  if (mobile.matches) focusDrawer();
  else $(drawer).collapse("hide");
});
$(drawer).on("hidden.bs.collapse", (event) => {
  if (event.target !== drawer) return;
  setDrawer(false);
  if (mobile.matches) mobileToggle.focus({ preventScroll: true });
});
backdrop.addEventListener("click", closeDrawer);
// Let Bootstrap close an open menu, but keep Escape from opening a closed one.
document.addEventListener(
  "keydown",
  (event) => {
    if (
      event.key !== "Escape" ||
      event.defaultPrevented ||
      !root.classList.contains("dee-drawer-open") ||
      event.target.closest(".dropdown.show")
    )
      return;
    event.preventDefault();
    event.stopPropagation();
    closeDrawer();
  },
  true,
);
document.addEventListener("keydown", (event) => {
  if (event.defaultPrevented || !root.classList.contains("dee-drawer-open"))
    return;
  if (event.key === "Tab") {
    const focusable = Array.from(
      sidebar.querySelectorAll("a[href], button"),
    ).filter(
      (element) => element.tabIndex >= 0 && element.getClientRects().length > 0,
    );
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    const index = focusable.indexOf(document.activeElement);
    const boundary = event.shiftKey ? 0 : focusable.length - 1;
    if (first && (index === -1 || index === boundary)) {
      event.preventDefault();
      (event.shiftKey ? last : first).focus();
    }
  }
});
mobile.addEventListener("change", () => {
  const focused = document.activeElement;
  if (mobile.matches && drawer.contains(focused)) {
    mobileToggle.focus({ preventScroll: true });
  }
  if (!mobile.matches && focused === mobileToggle) {
    focusDrawer();
  }
  setDrawer(false);
  $(drawer).collapse("hide");
});
setDrawer(false);

// Hide empty permission-filtered groups, and mark the closest navigation link.
sidebar.querySelectorAll(".dee-nav-group").forEach((group) => {
  group.hidden = !group.querySelector("a[href]");
});
const current = new URL(window.location.href);
let bestScore = -1;
let activeLinks = [];
sidebar.querySelectorAll(".dee-nav-scroll a[href]").forEach((link) => {
  if (link.getAttribute("href") === "#") return;
  const url = new URL(link.href);
  if (url.origin !== current.origin) return;
  const path = url.pathname.replace(/\/$/, "");
  if (current.pathname !== path && !current.pathname.startsWith(`${path}/`))
    return;
  const paramsMatch = Array.from(url.searchParams).every(
    ([key, value]) => current.searchParams.get(key) === value,
  );
  if (!paramsMatch) return;
  const score = path.length + (url.search ? 1000 : 0);
  if (score > bestScore) {
    bestScore = score;
    activeLinks = [link];
  } else if (score === bestScore) activeLinks.push(link);
});
activeLinks.forEach((link) => {
  link.setAttribute("aria-current", "page");
  const parent = link.closest(".dropdown");
  if (parent) parent.querySelector(".dropdown-toggle").classList.add("active");
});
syncControls();
