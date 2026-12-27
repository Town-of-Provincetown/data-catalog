// WoodBlock addresses for catalog views.
//
// The frame keeps its own hash, such as #providers?name=MassGIS&view=2.
// WoodBlock carries up to three plain segments, such as providers/massgis/tools.
import { subjects, types, offices, officeCodes } from "./model.js";

const slug = (text) =>
  text
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-|-$/g, "");
const pages = ["explore", "datasets", "stations", "tools", "providers"];
const views = ["", "stations", "tools", "checks"];

// Name each choice in a provider's rail, matching the data-unit values.
const nationalOffices = offices.flatMap(([name], i) => [
  [String(i), slug(name)],
  ...officeCodes[i].map((code) => [code, slug(code)]),
]);
const units = (provider) => [
  ["", ""],
  ...(provider === "NOAA" ? nationalOffices : subjects.map(([id]) => [id, id])),
];
const details = (provider) =>
  units(provider).flatMap(([unit, name]) =>
    views.map((view, i) => ({
      unit,
      view: i ? String(i) : "",
      path: [name, view].filter(Boolean).join("-"),
    })),
  );

export function createRoutes(providers) {
  const datasets = [
    ...subjects.map(([id]) => [id, "subject", id]),
    ...types.map(([name]) => [slug(name), "type", name]),
  ];

  function toPath(hash) {
    const [page, query] = hash.split("?");
    if (page === "datasets") {
      const params = new URLSearchParams(query);
      const match = datasets.find(
        ([, key, value]) => params.get(key) === value,
      );
      return match ? "datasets/" + match[0] : page;
    }
    if (page === "providers") {
      const params = new URLSearchParams(query);
      const name = params.get("name");
      if (!providers.includes(name)) return page;
      const detail = details(name).find(
        (d) =>
          d.unit === (params.get("unit") || "") &&
          d.view === (params.get("view") || ""),
      );
      return [page, slug(name), detail?.path].filter(Boolean).join("/");
    }
    return pages.includes(page) && page !== "explore" ? page : "home";
  }

  // WoodBlock opens a new frame with only the segments after the section, so
  // accept massgis/tools as well as providers/massgis/tools.
  function toHash(path) {
    let [page, name, detail] = path.split("/");
    if (page === "home") return "explore";
    if (!pages.includes(page)) {
      [name, detail] = [page, name];
      page = datasets.some(([id]) => id === name) ? "datasets" : "providers";
    }
    const params = new URLSearchParams();
    if (page === "datasets") {
      const match = datasets.find(([id]) => id === name);
      if (match) params.set(match[1], match[2]);
    }
    if (page === "providers") {
      const provider = providers.find((p) => slug(p) === name);
      if (provider) {
        params.set("name", provider);
        const match = details(provider).find((d) => d.path === (detail || ""));
        if (match?.unit) params.set("unit", match.unit);
        if (match?.view) params.set("view", match.view);
      }
    }
    return page + (params.size ? "?" + params : "");
  }
  return { toPath, toHash };
}

// WoodBlock owns the history, so replace this frame's hash and report the move.
export function connectShell({ toPath, toHash }) {
  const current = () => location.hash.slice(1);
  const route = () => toPath(current());
  // A search has no address of its own. Keep it for Back and Forward.
  const visited = new Map();
  const remember = () => visited.set(route(), current());
  let kit;
  const show = (hash) => {
    kit.replaceHash(hash);
    remember();
  };
  const script = document.createElement("script");
  script.src = "/design-system/kit/v1/tool.js";
  script.onload = () => {
    kit = window.woodblockKit;
    remember();
    kit.connect({
      id: "data-catalog",
      route,
      go(path) {
        if (path !== route()) show(visited.get(path) || toHash(path));
        return true;
      },
      // A selected link opens exactly as written, without an earlier search.
      follow(url) {
        const hash = url.hash.slice(1);
        if (
          url.origin !== location.origin ||
          url.pathname !== location.pathname ||
          !pages.includes(hash.split("?")[0])
        )
          return null;
        show(hash);
        return route();
      },
    });
  };
  document.head.append(script);
  return {
    open(hash) {
      if (!kit) return void (location.hash = hash);
      show(hash);
      window.woodblock.notify(route());
    },
    // A choice within the page updates the address without a new history entry.
    update() {
      if (!kit) return;
      remember();
      window.woodblock.notify(route(), "replace");
    },
  };
}
