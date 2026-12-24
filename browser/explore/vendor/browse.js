// Browse v1. The host owns routing, record markup and data access.
export function searchBox(label) {
  const input = document.createElement("input");
  input.type = "search";
  input.placeholder = label;
  input.setAttribute("aria-label", label);
  return `<label class="finder"><svg aria-hidden="true" width="21" height="21" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M17 10A7 7 0 1 1 3 10A7 7 0 1 1 17 10M15 15L21 21"/></svg>${input.outerHTML}</label>`;
}

// Content and rail are trusted application markup. Escape dynamic text before interpolation.
export function browseLayout({
  content,
  rail,
  railLabel = "Filters",
  cards = false,
}) {
  if (!rail) return content;
  const summary = document.createElement("summary");
  summary.textContent = railLabel;
  const drawer = `<details class="drawer">${summary.outerHTML}${rail}</details>`;
  return cards
    ? `<div class="split">${drawer}<section>${content}</section></div>`
    : `<div class="results"><aside>${drawer}</aside><section>${content}</section></div>`;
}

export function createBrowse(root, { label, tabs, actions = [] }) {
  root.setAttribute("data-wb-browse", "");
  const nav = document.createElement("nav");
  nav.setAttribute("aria-label", label);
  const content = document.createElement("div");
  content.className = "content";
  const links = new Map();
  for (const name of tabs) {
    const link = document.createElement("a");
    link.dataset.tab = name;
    link.textContent = name;
    link.href = "#" + encodeURIComponent(name.toLowerCase());
    links.set(name, link);
    nav.append(link);
  }
  nav.append(...actions);
  root.replaceChildren(nav, content);

  function revealTab() {
    const active = nav.querySelector("[aria-current]");
    if (!active) return;
    const box = active.getBoundingClientRect();
    const bounds = nav.getBoundingClientRect();
    if (box.left < bounds.left || box.right > bounds.right) {
      const gutter = parseFloat(getComputedStyle(nav).paddingLeft);
      nav.scrollLeft +=
        box.left < bounds.left
          ? box.left - bounds.left - gutter
          : box.right - bounds.right + gutter;
    }
  }
  // Also handle a deep link, delayed fonts, or a change in orientation.
  const resize = new ResizeObserver(revealTab);
  resize.observe(nav);
  nav.querySelectorAll("[data-tab]").forEach((tab) => resize.observe(tab));

  function selectTab(page, ownHeading) {
    const previous = nav.querySelector("[aria-current]");
    const active = links.get(page);
    nav.toggleAttribute(
      "data-still",
      document.documentElement.hasAttribute("data-still") ||
        !!window.frameElement?.ownerDocument.documentElement.hasAttribute(
          "data-still",
        ),
    );
    // Start from the underline's current position even if a slide is interrupted.
    const indicator =
      nav.querySelector(".tab-indicator") || document.createElement("span");
    const from = indicator.getBoundingClientRect();
    if (previous && previous !== active) {
      previous.removeAttribute("aria-current");
      previous.textContent = previous.dataset.tab;
    }
    active.setAttribute("aria-current", "page");
    const label = document.createElement(ownHeading ? "span" : "h1");
    label.textContent = page;
    active.replaceChildren(label);
    indicator.className = "tab-indicator";
    indicator.setAttribute("aria-hidden", "true");
    active.append(indicator);
    if (!previous || previous === active) return;
    revealTab();
    const to = active.getBoundingClientRect();
    if (from.width && to.width) {
      indicator.style.setProperty("--tab-offset", from.left - to.left + "px");
      indicator.style.setProperty("--tab-width", from.width + "px");
      indicator.classList.add("slide");
    }
  }

  const desktop = matchMedia("(min-width:801px)");
  function syncDrawer() {
    const drawer = content.querySelector(".drawer");
    if (drawer) drawer.open = desktop.matches;
  }
  desktop.addEventListener("change", syncDrawer);
  return {
    show(name, html, { ownHeading = false } = {}) {
      if (!links.has(name)) throw new RangeError("Unknown Browse tab");
      selectTab(name, ownHeading);
      content.innerHTML = html;
      syncDrawer();
    },
    collapseRail() {
      if (!desktop.matches)
        content.querySelector(".drawer")?.removeAttribute("open");
    },
    destroy() {
      resize.disconnect();
      desktop.removeEventListener("change", syncDrawer);
      root.replaceChildren();
      root.removeAttribute("data-wb-browse");
    },
  };
}
