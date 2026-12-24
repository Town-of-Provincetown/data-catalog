import { preview } from "./preview.js";
import { subjects, types, offices, describe } from "./model.js";

const esc = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const svg = (d) =>
  `<svg aria-hidden="true" width="21" height="21" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${d}"/></svg>`;
const arrow = svg("M9 6L15 12L9 18");
const lens = svg("M17 10A7 7 0 1 1 3 10A7 7 0 1 1 17 10M15 15L21 21");
const uniq = (values) => [...new Set(values)];
const href = (page, params = {}) =>
  "#" + page + "?" + new URLSearchParams(params);
const art = (name) => new URL("./art/" + name + ".svg", import.meta.url).href;
const tabs = ["Explore", "Datasets", "Stations", "Tools", "Providers"];
const providerNames = (d) => d.providers.map((p) => p.name);
const stationNames = {
  PVHM3: "Provincetown Harbor water levels",
  8446121: "Provincetown tide predictions",
  KPVC: "Provincetown Municipal Airport",
};
const officeCodes = [
  ["NWPS", "NWS"],
  ["CO-OPS", "Coast Survey"],
];
const hasUnit = (d, code) =>
  d.units.some((u) => code === u || officeCodes[code]?.includes(u));
const searchBox = (label) =>
  `<label class="finder">${lens}<input type="search" aria-label="${esc(label)}" placeholder="${esc(label)}"></label>`;

// The same-origin shell sizes its switcher using the platform's fonts.
// Measure the visible icon edge on desktop, keeping the CSS gutter elsewhere.
function alignWithHeader(root) {
  const frame = window.frameElement;
  const logo = frame?.ownerDocument.querySelector(
    '#page .tool-logo[src$="data-catalog.svg"]',
  );
  if (!logo) return;
  const update = () => {
    const box = logo.getBoundingClientRect();
    // The mark starts at x=66 in the 360-unit data-catalog.svg viewBox.
    const inset =
      box.left + box.width * (66 / 360) - frame.getBoundingClientRect().left;
    if (innerWidth > 1110 && box.width && inset > 0) {
      root.style.setProperty("--catalog-gutter", Math.round(inset) + "px");
    } else {
      root.style.removeProperty("--catalog-gutter");
    }
  };
  const observer = new ResizeObserver(update);
  observer.observe(logo);
  observer.observe(frame);
  observer.observe(logo.closest(".location") || logo);
  window.addEventListener("pagehide", () => observer.disconnect(), {
    once: true,
  });
  update();
}

export function mount({
  state,
  getHealthStatus,
  selectDataset,
  selectTool,
  selectStation,
  detailContent,
}) {
  const { catalog, observations, health } = state;
  const records = catalog.records.map((r) => describe(r, getHealthStatus(r)));
  const providers = new Map(
    records.flatMap((d) => d.providers.map((p) => [p.name, p.group])),
  );
  const supplied = (name) =>
    records.filter((d) => providerNames(d).includes(name));
  const toolsFor = (ds) =>
    catalog.tools.filter((t) =>
      ds.some((d) => d.record.consumers.includes(t.consumer)),
    );
  const idsFor = (ds) => uniq(ds.flatMap((d) => d.stations));
  const localStations = (ds) =>
    (observations?.stations || []).filter((s) =>
      ds.some((d) => d.record.provider === s.provider),
    );
  const root = document.createElement("main");
  root.id = "discovery";
  const dialog = document.createElement("dialog");
  dialog.setAttribute("aria-label", "Catalog details");
  dialog.className = "explore-detail";
  dialog.addEventListener("close", () => detailContent.replaceChildren());
  let page, params, base, provider, subject, view, query, filters, sort, unit;
  const find = (s) => root.querySelector(s);
  const providerLink = (name) =>
    `<a href="${esc(href("providers", { name }))}">${esc(name)}</a>`;
  function explore() {
    return `<div class="intro"><form>${searchBox("Search by dataset, keyword or source")}<button>Search</button></form></div>
      <div class="split">
      <details class="drawer"><summary>Browse by data type</summary>
      <div class="type-list"><h2>Browse by data type</h2>${types
        .map(
          ([name, path]) =>
            `<a href="${esc(href("datasets", { type: name }))}">${svg(path)}${esc(name)}${arrow}</a>`,
        )
        .join("")}</div></details>
      <section><h2>Browse by subject</h2><div class="tiles">${subjects
        .map(
          ([slug, name, description]) =>
            `<a class="panel" href="#datasets?subject=${slug}"><img src="${art(slug)}" alt=""><div><strong>${esc(name)}</strong>${arrow}<small>${esc(description)}</small></div></a>`,
        )
        .join("")}</div></section></div>`;
  }
  function heading() {
    if (provider) {
      const noaa = provider === "NOAA";
      return `<div class="crumb"><a href="#providers">Providers</a> / ${esc(providers.get(provider))} / ${noaa ? "U.S. Department of Commerce / " : ""}${esc(provider)}</div>
        <div class="hero"><img src="${art(noaa ? "noaa" : "maps")}" alt=""><div><h1>${esc(provider)}</h1>
        ${noaa ? `<p>National Oceanic and Atmospheric Administration</p><a target="_blank" rel="noopener" href="https://www.noaa.gov/">Visit noaa.gov ${svg("M5 19L19 5M6 5H19V18")}</a>` : `<p>${esc(providers.get(provider))} · Catalog provider</p>`}</div></div><div id="profile"></div>`;
    }
    const title = subject?.[1] || page;
    return `${subject ? '<div class="crumb"><a href="#explore">Explore</a> / ' + esc(title) + "</div>" : ""}
      <div class="heading">${subject ? `<img src="${art(subject[0])}" alt="">` : ""}<div>${subject ? `<h1>${esc(title)}</h1>` : ""}<small>${esc(
        subject?.[2] ||
          {
            Datasets: `${uniq(records.map((d) => d.record.id)).length} datasets · ${records.length} editions`,
            Providers: "Browse organizations represented in the catalog",
            Tools: "Surveyed Town tools and projects",
            Stations: "Observation stations and catalog station references",
          }[page],
      )}</small></div>${searchBox("Search " + title)}</div>`;
  }
  function facets() {
    if (provider) {
      const branch = (label, key) =>
        `<button data-unit="${esc(key)}" aria-pressed="${key === unit}">${esc(label)}<span>${key === "" ? base.length : base.filter((d) => hasUnit(d, key)).length}</span></button>`;
      return `${
        provider === "NOAA"
          ? `<h2>Offices & services</h2>${branch("All NOAA", "")}${offices.map(([name, children], i) => branch(name, String(i)) + '<div class="indent">' + children.map((child, j) => branch(child, officeCodes[i][j])).join("") + "</div>").join("")}`
          : `<h2>Subjects</h2>${branch("All subjects", "")}${subjects
              .filter(([slug]) => base.some((d) => d.subjects.includes(slug)))
              .map(
                ([slug, label]) =>
                  `<button data-unit="${slug}" aria-pressed="${unit === slug}">${esc(label)}<span>${base.filter((d) => d.subjects.includes(slug)).length}</span></button>`,
              )
              .join("")}`
      }
        <p>Joint sources count once per edition in the provider total. Tool links include surveyed dependencies.</p><p>Health snapshot<br>${esc(health?.generated_at || "Unavailable")}<br>Overdue checks need refreshing.</p>`;
    }
    const group = (title, key, get, labels = {}) => {
      const values = uniq(base.flatMap(get)).sort();
      return `<details ${["provider", "type", "status"].includes(key) ? "open" : ""}><summary>${title}</summary><div>${values
        .map(
          (v) =>
            `<label><input type="checkbox" data-key="${key}" value="${esc(v)}" ${filters[key]?.includes(v) ? "checked" : ""}>${esc(labels[v] || v)}<span>${base.filter((d) => get(d).includes(v)).length}</span></label>${
              key === "provider" && v === "NOAA"
                ? `<div class="indent">${officeCodes
                    .flat()
                    .map((u, i) =>
                      !base.some((d) => d.units.includes(u))
                        ? ""
                        : `<label><input type="checkbox" data-key="unit" value="${u}">${esc(offices[Math.floor(i / 2)][1][i % 2])}</label>`,
                    )
                    .join("")}</div>`
                : ""
            }`,
        )
        .join("")}</div></details>`;
    };
    return (
      `<div class="filter-title"><h2>Filters</h2><button id="clear">Clear all</button></div>` +
      group("Data provider", "provider", providerNames) +
      group("Data type", "type", (d) => d.kinds) +
      group("Review status", "status", (d) => [d.record.status]) +
      group("Source health", "health", (d) => [d.health]) +
      group(
        "Subject",
        "subject",
        (d) => d.subjects,
        Object.fromEntries(subjects),
      ) +
      group(
        "Used by",
        "tool",
        (d) => d.record.consumers,
        Object.fromEntries(catalog.tools.map((t) => [t.consumer, t.name])),
      )
    );
  }
  function matches(d) {
    const values = {
      provider: providerNames(d),
      type: d.kinds,
      unit: d.units,
      subject: d.subjects,
      health: [d.health],
      status: [d.record.status],
      tool: d.record.consumers,
    };
    const { provider: org = [], unit: service = [], ...other } = filters;
    const providerMatch =
      !(org.length || service.length) ||
      org.some((v) => values.provider.includes(v)) ||
      service.some((v) => values.unit.includes(v));
    return (
      providerMatch &&
      Object.entries(other).every(
        ([k, v]) => !v.length || v.some((item) => values[k].includes(item)),
      )
    );
  }
  function directory() {
    const items = [...providers].filter(([name, group]) =>
      (name + " " + group).toLowerCase().includes(query),
    );
    return uniq(items.map(([, group]) => group))
      .sort()
      .map(
        (group) =>
          `<section><h2>${esc(group)}</h2>${items
            .filter(([, g]) => g === group)
            .sort()
            .map(
              ([name]) =>
                `<a class="entry" href="${esc(href("providers", { name }))}">${esc(name)}<span>${supplied(name).length}</span>${arrow}</a>`,
            )
            .join("")}</section>`,
      )
      .join("");
  }
  function results() {
    let ds = unit
      ? base.filter((d) =>
          provider === "NOAA" ? hasUnit(d, unit) : d.subjects.includes(unit),
        )
      : base;
    if (provider) {
      const counts = [
        ds.length,
        idsFor(ds).length + localStations(ds).length,
        toolsFor(ds).length,
        ds.filter((d) => d.health !== "unchecked").length,
      ];
      find("#profile").innerHTML = [
        "Datasets",
        "Station IDs",
        "Town tools & projects",
        "Source checks",
      ]
        .map(
          (n, i) =>
            `<button data-view="${i}" aria-pressed="${view === i}">${n} <span>${counts[i]}</span></button>`,
        )
        .join("");
    }
    let html = "",
      count = 0;
    if (page === "Providers" && !provider) html = directory();
    else if (view === 2) {
      html = (provider ? toolsFor(ds) : catalog.tools)
        .filter((t) =>
          (t.name + " " + t.consumer).toLowerCase().includes(query),
        )
        .map(
          (t) =>
            `<button class="entry" data-tool="${esc(t.consumer)}">${esc(t.name)}<span>${esc(t.migration_status)}</span>${arrow}</button>`,
        )
        .join("");
    } else if (view === 1) {
      html = (provider ? localStations(ds) : observations?.stations || [])
        .filter((s) =>
          [s.station, s.title, s.provider]
            .join(" ")
            .toLowerCase()
            .includes(query),
        )
        .map(
          (s) =>
            `<button class="entry" data-station="${esc(s.station)}">${esc(s.title)}<span>${esc(s.station)}</span>${arrow}</button>`,
        )
        .join("");
      html += idsFor(ds)
        .filter((id) =>
          (id + " " + stationNames[id]).toLowerCase().includes(query),
        )
        .map(
          (id) =>
            `<details class="station"><summary>${id} · ${stationNames[id]}</summary>${ds
              .filter((d) => d.stations.includes(id))
              .map(row)
              .join("")}</details>`,
        )
        .join("");
    } else {
      ds = ds.filter(
        (d) =>
          matches(d) &&
          d.search.includes(query) &&
          (view !== 3 || d.health !== "unchecked"),
      );
      if (sort)
        ds.sort((a, b) =>
          sort === "name"
            ? a.name.localeCompare(b.name)
            : a.record.provider.localeCompare(b.record.provider),
        );
      else if (subject?.[0] === "weather" || provider === "NOAA") {
        const priority = [
          "water.observed",
          "water.astronomical",
          "water.forecast",
          "wind.observed",
          "water.waves",
          "wind.model",
          "weather.observed-harbor",
          "water.station-pvhm3",
        ];
        const score = (d) =>
          priority.includes(d.record.id)
            ? priority.indexOf(d.record.id)
            : priority.length;
        ds.sort((a, b) => score(a) - score(b));
      }
      count = ds.length;
      if (count)
        html =
          `<div class="line columns"><span>Dataset</span><span>${provider ? "Office or service" : "Data provider"}</span><span>Data type</span><span>Source health</span></div>` +
          ds.map(row).join("");
    }
    if (find("#total"))
      find("#total").textContent =
        count + (count === 1 ? " edition" : " editions");
    find("#entries").innerHTML =
      html || "<p>No matching records. Try another search or selection.</p>";
  }
  function row(d) {
    const { record: r, units, stations, kinds, health: status } = d;
    const info = [
      ...stations,
      r.id,
      r.edition,
      r.status !== "approved" ? r.status : "",
      r.synthetic ? "Synthetic" : "",
    ].filter(Boolean);
    const names = providerNames(d);
    return `<div class="line"><button data-record="${records.indexOf(d)}"><span class="icon">${svg(types.find((t) => t[0] === kinds[0])[1])}</span><span>${esc(d.name)}<small>${esc(info.join(" · "))}</small></span></button>
      <div>${provider ? esc(units.join(" · ") || r.provider) : names.map(providerLink).join(" · ")}${!provider && units.length ? "<small>" + esc(units.join(" · ")) + "</small>" : ""}</div>
      <span>${esc(kinds.join(" · "))}</span><span class="health" data-status="${esc(status)}">${esc(status)}</span><span>${arrow}</span></div>`;
  }
  root.innerHTML = `<nav aria-label="Catalog">${tabs
    .map(
      (name) =>
        `<a href="#${name.toLowerCase()}" data-tab="${name}">${name}</a>`,
    )
    .join(
      "",
    )}<a href="forecast/" target="_blank" rel="noopener">Forecast ${svg("M5 19L19 5M6 5H19V18")}</a><a href="./" target="_blank" rel="noopener">Catalog ${esc(catalog.release_version)} ${svg("M5 19L19 5M6 5H19V18")}</a></nav><div class="content"></div>`;

  const nav = find("nav");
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
  window.addEventListener("pagehide", () => resize.disconnect(), {
    once: true,
  });

  function selectTab() {
    const previous = find("nav [aria-current]");
    const active = find(`[data-tab="${page}"]`);
    nav.toggleAttribute(
      "data-still",
      !!window.frameElement?.ownerDocument.documentElement.hasAttribute(
        "data-still",
      ),
    );
    // Start from the underline's current position even if a slide is interrupted.
    const indicator = find(".tab-indicator") || document.createElement("span");
    const from = indicator.getBoundingClientRect();
    if (previous && previous !== active) {
      previous.removeAttribute("aria-current");
      previous.textContent = previous.dataset.tab;
    }
    active.setAttribute("aria-current", "page");
    // Subjects and provider profiles have their own, more specific heading.
    active.innerHTML = subject || provider ? page : `<h1>${page}</h1>`;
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

  function render() {
    const [path, raw] = location.hash.slice(1).split("?");
    params = new URLSearchParams(raw);
    page = tabs.find((t) => t.toLowerCase() === path) || "Explore";
    provider =
      page === "Providers" && providers.has(params.get("name"))
        ? params.get("name")
        : null;
    subject =
      page === "Datasets" &&
      subjects.find((s) => s[0] === params.get("subject"));
    base = provider
      ? supplied(provider)
      : subject
        ? records.filter((d) => d.subjects.includes(subject[0]))
        : records;
    query = (params.get("q") || "").trim().toLowerCase();
    view = page === "Stations" ? 1 : page === "Tools" ? 2 : 0;
    unit = sort = "";
    filters = {};
    if (types.some(([n]) => n === params.get("type")))
      filters.type = [params.get("type")];
    const sidebar = provider || page === "Datasets";
    selectTab();
    find(".content").innerHTML =
      page === "Explore"
        ? explore()
        : heading() +
          `<div class="${sidebar ? "results" : ""}">
        ${sidebar ? '<aside><details class="drawer" ' + "><summary>" + (provider ? "Browse this provider" : "Filter datasets") + '</summary><div class="facets">' + facets() + "</div></details></aside>" : ""}<section>
        ${provider ? '<div class="controls"><h2>' + esc(provider) + "</h2>" + searchBox("Search this view") + "</div>" : page === "Datasets" ? '<div class="controls"><h2 id="total" aria-live="polite"></h2><label>Sort by <select><option value="">Relevance</option><option value="name">Name A–Z</option><option value="provider">Provider</option></select></label></div>' : ""}
        <div id="entries" class="${page === "Providers" && !provider ? "directory" : ""}"></div></section></div>`;
    const drawer = find(".drawer");
    if (drawer) drawer.open = matchMedia("(min-width:801px)").matches;
    if (page !== "Explore") {
      find("input[type=search]").value = params.get("q") || "";
      results();
    }
    window.scrollTo(0, 0);
  }
  matchMedia("(min-width:801px)").addEventListener("change", (e) => {
    const drawer = find(".drawer");
    if (drawer) drawer.open = e.matches;
  });
  root.onsubmit = (e) => {
    e.preventDefault();
    location.hash = href("datasets", { q: find("input").value.trim() });
  };
  root.oninput = ({ target: t }) => {
    if (page === "Explore") return;
    if (t.type === "search") query = t.value.trim().toLowerCase();
    if (t.tagName === "SELECT") sort = t.value;
    if (t.type === "checkbox") {
      if (t.dataset.key === "unit" && t.checked) {
        find('input[value="NOAA"]').checked = false;
        filters.provider = (filters.provider || []).filter((v) => v !== "NOAA");
      }
      if (t.value === "NOAA") {
        root
          .querySelectorAll("[data-key=unit]")
          .forEach((el) => (el.checked = false));
        filters.unit = [];
      }
      const key = t.dataset.key;
      filters[key] = [
        ...root.querySelectorAll('input[data-key="' + key + '"]:checked'),
      ].map((c) => c.value);
    }
    results();
  };
  root.onclick = (e) => {
    const btn = e.target.closest("button");
    if (!btn) return;
    const key = btn.dataset;
    if (btn.id === "clear") {
      query = sort = "";
      filters = {};
      find("input[type=search]").value = "";
      find("select").value = "";
      find(".facets").innerHTML = facets();
    } else if (key.view !== undefined) {
      view = Number(key.view);
      query = "";
      find("input[type=search]").value = "";
    } else if (key.unit !== undefined) {
      unit = key.unit;
      if (!matchMedia("(min-width:801px)").matches)
        find(".drawer").open = false;
      find(".facets").innerHTML = facets();
    } else if (key.record !== undefined) {
      const r = records[key.record].record;
      selectDataset(r);
      const panel = preview(r);
      if (panel) detailContent.querySelector(".detail-header").after(panel);
      return;
    } else if (key.tool)
      return selectTool(catalog.tools.find((t) => t.consumer === key.tool));
    else if (key.station)
      return selectStation(
        observations.stations.find((s) => s.station === key.station),
      );
    else return;
    results();
  };
  render();
  const css = document.createElement("link");
  css.rel = "stylesheet";
  css.href = new URL("./styles.css", import.meta.url);
  document.head.append(css);
  document.body.append(root, dialog);
  alignWithHeader(root);
  dialog.append(detailContent);
  document.body.classList.add("in-woodblock");
  window.addEventListener("hashchange", () => {
    dialog.close();
    render();
  });
  return dialog;
}
