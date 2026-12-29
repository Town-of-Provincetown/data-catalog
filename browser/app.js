/* Read-only Town of Provincetown Data Catalog Browser */
(function () {
  "use strict";

  const LIVE_REFRESH_MS = 60 * 1000;

  const state = {
    mode: "datasets", // "datasets" | "tools" | "stations"
    catalog: null,
    observations: null,
    health: null,
    operationalHealth: null,
    healthFailed: false,
    ledger: null,
    selectedDatasetKey: null, // `${id}::${edition}`
    selectedTool: null,
    selectedStation: null,
    filters: {
      query: "",
      domain: "",
      provider: "",
      tool: "",
      kind: "",
      status: "",
      health: "",
    },
  };

  const els = {
    releaseVersion: document.getElementById("release-version"),
    canonicalEdition: document.getElementById("canonical-edition"),
    countLogical: document.getElementById("count-logical"),
    countEditions: document.getElementById("count-editions"),
    countStatus: document.getElementById("count-status"),
    countTools: document.getElementById("count-tools"),
    countHealth: document.getElementById("count-health"),
    healthBanner: document.getElementById("health-banner"),
    tabDatasets: document.getElementById("tab-datasets"),
    tabTools: document.getElementById("tab-tools"),
    tabStations: document.getElementById("tab-stations"),
    searchInput: document.getElementById("search-input"),
    datasetFilters: document.getElementById("dataset-filters"),
    filterDomain: document.getElementById("filter-domain"),
    filterProvider: document.getElementById("filter-provider"),
    filterTool: document.getElementById("filter-tool"),
    filterKind: document.getElementById("filter-kind"),
    filterStatus: document.getElementById("filter-status"),
    filterHealth: document.getElementById("filter-health"),
    clearFilters: document.getElementById("clear-filters"),
    resultsCount: document.getElementById("results-count"),
    catalogList: document.getElementById("catalog-list"),
    deferredPanel: document.getElementById("deferred-panel"),
    detailPane: document.getElementById("detail-pane"),
    detailEmpty: document.getElementById("detail-empty"),
    detailContent: document.getElementById("detail-content"),
  };

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function addKv(dl, label, value) {
    const dt = el("dt", null, label);
    const dd = el("dd");
    if (value === null || value === undefined || value === "" || value === "Unknown") {
      dd.appendChild(el("span", "unknown-val", "Unknown"));
    } else {
      dd.textContent = String(value);
    }
    dl.appendChild(dt);
    dl.appendChild(dd);
  }

  function getHealthEntry(datasetId) {
    if (!state.health || !state.health.datasets) return null;
    const raw = state.health.datasets[datasetId];
    if (!raw) return null;
    const interval = state.health.scheduler_interval_seconds || 21600;
    const lastAttempt = raw.last_attempt ? Date.parse(raw.last_attempt) : NaN;
    if (!Number.isNaN(lastAttempt) && (Date.now() - lastAttempt) / 1000 > interval * 2) {
      return Object.assign({}, raw, {
        status: "overdue",
        warning: true,
        failure_reason: raw.failure_reason || "Health check snapshot is older than 2x schedule interval",
      });
    }
    return raw;
  }

  function getHealthStatus(record) {
    const h = getHealthEntry(record.id);
    if (h) return h.status;
    return "unchecked";
  }

  function getVerifiedAdoption(consumer, targetId, targetEdition) {
    if (!state.ledger || !state.ledger.available || !Array.isArray(state.ledger.entries)) {
      return null;
    }
    return (
      state.ledger.entries.find(
        (e) =>
          e.consumer === consumer &&
          e.target_id === targetId &&
          (!targetEdition || e.target_edition === targetEdition) &&
          e.verified === true
      ) || null
    );
  }

  function badgeClassForStatus(status) {
    if (status === "fresh" || status === "reachable" || status === "approved") return "badge-" + status;
    if (status === "stale" || status === "overdue" || status === "candidate" || status === "deferred-owner-exception") {
      return status === "deferred-owner-exception" ? "badge-deferred" : "badge-" + status;
    }
    if (status === "failed" || status === "unreachable" || status === "excluded") return "badge-" + status;
    return "";
  }

  function populateSelect(selectEl, values, defaultLabel) {
    selectEl.innerHTML = "";
    selectEl.appendChild(el("option", null, defaultLabel)).value = "";
    values.forEach((v) => {
      const opt = el("option", null, v);
      opt.value = v;
      selectEl.appendChild(opt);
    });
  }

  function initFilterOptions() {
    const records = state.catalog.records || [];
    const domains = Array.from(new Set(records.map((r) => r.domain).filter(Boolean))).sort();
    const providers = Array.from(new Set(records.map((r) => r.provider).filter(Boolean))).sort();
    const tools = (state.catalog.tools || []).map((t) => t.consumer).sort();

    populateSelect(els.filterDomain, domains, "All domains");
    populateSelect(els.filterProvider, providers, "All providers");
    populateSelect(els.filterTool, tools, "All tools");
  }

  function renderSummary() {
    const c = state.catalog.counts;
    els.releaseVersion.textContent = state.catalog.release_version;
    els.canonicalEdition.textContent = "Edition " + state.catalog.canonical_edition;
    els.countLogical.textContent = String(c.logical_datasets);
    els.countEditions.textContent = String(c.editions);
    els.countStatus.textContent = `${c.approved} approved · ${c.candidate} candidate · ${c.excluded} excluded`;
    els.countTools.textContent = `${c.tools_total} total (${c.tools_active} active, ${c.tools_deferred} deferred)`;

    if (state.healthFailed || !state.health || !state.health.generated_at) {
      els.countHealth.textContent = "Unavailable (catalog remains usable)";
      els.healthBanner.hidden = false;
      els.healthBanner.textContent =
        "Live source health snapshot is currently unavailable or not yet generated. Dataset and tool metadata remain fully browsable.";
    } else {
      const s = state.health.summary || {};
      els.countHealth.textContent = `${s.fresh || 0} fresh · ${s.stale || 0} stale · ${s.failed || 0} failed · ${s.reachable || 0} ref ok`;
      const interval = state.health.scheduler_interval_seconds || 21600;
      const ageSec = (Date.now() - Date.parse(state.health.generated_at)) / 1000;
      const notices = [];
      if (!Number.isNaN(ageSec) && ageSec > interval * 2) {
        notices.push(`Health check snapshot (${state.health.generated_at}) is overdue (> ${Math.round(interval / 3600)}h). See browser/README.md to rerun manually.`);
      } else if ((s.warnings || 0) > 0 || (s.failed || 0) > 0 || (s.unreachable || 0) > 0) {
        notices.push(`Source health notice at ${state.health.generated_at}: ${s.stale || 0} stale warning(s), ${s.failed || 0} failed service(s), ${s.unreachable || 0} unreachable reference(s).`);
      }
      if (state.operationalHealth && state.operationalHealth.summary) {
        const os = state.operationalHealth.summary;
        const opInt = state.operationalHealth.scheduler_interval_seconds || 900;
        const opAge = (Date.now() - Date.parse(state.operationalHealth.generated_at)) / 1000;
        if (!Number.isNaN(opAge) && opAge > opInt * 2) {
          notices.push(`Operational forecast monitor (${state.operationalHealth.generated_at}) is overdue (> ${Math.round(opInt / 60)} min).`);
        } else if ((os.warnings || 0) > 0 || (os.provider_failure || 0) > 0 || (os.missing_data || 0) > 0 || (os.overdue || 0) > 0) {
          notices.push(`Operational forecast feeds (${state.operationalHealth.generated_at}): ${os.fresh || 0} fresh, ${os.stale || 0} stale, ${os.provider_failure || 0} failure, ${os.missing_data || 0} missing.`);
        }
      }
      if (notices.length) {
        els.healthBanner.hidden = false;
        els.healthBanner.textContent = notices.join(" ");
      } else {
        els.healthBanner.hidden = true;
      }
    }
  }

  function deriveKindLabel(rec) {
    if (rec.kind_label) return rec.kind_label;
    const m = rec.time && rec.time.meaning ? String(rec.time.meaning).toLowerCase() : "";
    if (rec.synthetic || m === "simulation" || m === "scenario") return "simulated";
    if (m === "astronomical") return "predicted";
    if (m === "forecast") return "forecast";
    if (m === "derived" || rec.role === "derived") return "derived";
    if (m === "observation") return "observed";
    return "static";
  }

  function getFilteredDatasets() {
    const q = state.filters.query.trim().toLowerCase();
    return (state.catalog.records || []).filter((r) => {
      if (state.filters.domain && r.domain !== state.filters.domain) return false;
      if (state.filters.provider && r.provider !== state.filters.provider) return false;
      if (state.filters.status && r.status !== state.filters.status) return false;
      const kLabel = deriveKindLabel(r);
      if (state.filters.kind && kLabel !== state.filters.kind) return false;
      if (state.filters.tool) {
        const tools = new Set([...(r.consumers || []), ...((r.surveyed_bindings || []).map((b) => b.consumer))]);
        if (!tools.has(state.filters.tool)) return false;
      }
      if (state.filters.health && getHealthStatus(r) !== state.filters.health) return false;
      if (q) {
        const hay = [r.id, r.title, r.provider, r.domain, r.quality, kLabel, ...(r.consumers || [])]
          .filter(Boolean)
          .join(" ")
          .toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }

  function getFilteredTools() {
    const q = state.filters.query.trim().toLowerCase();
    return (state.catalog.tools || []).filter((t) => {
      if (!q) return true;
      const hay = [t.consumer, t.name, t.area, t.migration_status, t.qgis_scope_note]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      return hay.includes(q);
    });
  }

  function getFilteredStations() {
    const q = state.filters.query.trim().toLowerCase();
    const stations = (state.observations && state.observations.stations) || [];
    return stations.filter((st) => {
      if (!q) return true;
      const hay = [st.station, st.title, st.provider, st.datum, st.status, st.coverage_vintage]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      return hay.includes(q);
    });
  }

  function renderList() {
    els.catalogList.innerHTML = "";
    if (state.mode === "datasets") {
      els.datasetFilters.hidden = false;
      els.deferredPanel.hidden = true;
      const items = getFilteredDatasets();
      els.resultsCount.textContent = `Showing ${items.length} of ${(state.catalog.records || []).length} dataset editions`;

      items.forEach((rec) => {
        const key = `${rec.id}::${rec.edition}`;
        const kLabel = deriveKindLabel(rec);
        const li = el("li", "catalog-card" + (state.selectedDatasetKey === key ? " is-selected" : ""));
        li.setAttribute("role", "option");
        li.setAttribute("aria-selected", state.selectedDatasetKey === key ? "true" : "false");
        li.setAttribute("tabindex", "0");

        const top = el("div", "card-top");
        top.appendChild(el("span", "card-id", `${rec.id} · ${rec.edition}`));
        const hStatus = getHealthStatus(rec);
        if (hStatus !== "unchecked") {
          top.appendChild(el("span", "badge " + badgeClassForStatus(hStatus), hStatus));
        }
        li.appendChild(top);
        li.appendChild(el("h2", "card-title", rec.title));

        const meta = el("div", "card-meta");
        meta.appendChild(el("span", "badge " + badgeClassForStatus(rec.status), rec.status));
        meta.appendChild(el("span", "badge", kLabel));
        meta.appendChild(el("span", "badge", rec.access));
        meta.appendChild(el("span", "badge", (rec.distribution || {}).kind || "unknown"));
        meta.appendChild(el("span", null, `Tools: ${(rec.consumers || []).length}`));
        li.appendChild(meta);

        li.addEventListener("click", () => selectDataset(rec));
        li.addEventListener("keydown", (ev) => handleCardKeydown(ev, () => selectDataset(rec)));
        els.catalogList.appendChild(li);
      });
    } else if (state.mode === "stations") {
      els.datasetFilters.hidden = true;
      els.deferredPanel.hidden = true;
      const stations = getFilteredStations();
      els.resultsCount.textContent = stations.length
        ? `Showing ${stations.length} environmental observation station(s)`
        : "No V4 observation supplement loaded (V1 catalog active)";

      stations.forEach((st) => {
        const stInfo = window.ObservationsBrowser
          ? window.ObservationsBrowser.describeStationState(st, st.health, Date.now())
          : { badge: st.status, label: st.status };
        const li = el("li", "catalog-card" + (state.selectedStation === st.station ? " is-selected" : ""));
        li.setAttribute("role", "option");
        li.setAttribute("aria-selected", state.selectedStation === st.station ? "true" : "false");
        li.setAttribute("tabindex", "0");

        const top = el("div", "card-top");
        top.appendChild(el("span", "card-id", `Station · ${st.station}`));
        top.appendChild(el("span", "badge " + badgeClassForStatus(stInfo.badge), stInfo.badge));
        li.appendChild(top);
        li.appendChild(el("h2", "card-title", st.title || st.station));

        const meta = el("div", "card-meta");
        meta.appendChild(el("span", "badge " + badgeClassForStatus(st.status), st.status));
        if (st.datum === "NAVD88") {
          meta.appendChild(el("span", "badge badge-navd88", `ft ${st.datum} (distinct from NOAA MLLW)`));
        }
        meta.appendChild(el("span", "badge", st.access));
        if (st.candidate_only) {
          meta.appendChild(el("span", "badge badge-candidate", "Metadata only"));
        }
        li.appendChild(meta);

        li.addEventListener("click", () => selectStation(st));
        li.addEventListener("keydown", (ev) => handleCardKeydown(ev, () => selectStation(st)));
        els.catalogList.appendChild(li);
      });
    } else {
      els.datasetFilters.hidden = true;
      const tools = getFilteredTools();
      els.resultsCount.textContent = `Showing ${tools.length} of ${(state.catalog.tools || []).length} surveyed tools`;

      tools.forEach((tool) => {
        const li = el("li", "catalog-card" + (state.selectedTool === tool.consumer ? " is-selected" : ""));
        li.setAttribute("role", "option");
        li.setAttribute("aria-selected", state.selectedTool === tool.consumer ? "true" : "false");
        li.setAttribute("tabindex", "0");

        const top = el("div", "card-top");
        top.appendChild(el("span", "card-id", tool.consumer));
        top.appendChild(el("span", "badge " + badgeClassForStatus(tool.migration_status), tool.migration_status));
        li.appendChild(top);
        li.appendChild(el("h2", "card-title", tool.name));

        const meta = el("div", "card-meta");
        meta.appendChild(el("span", "badge", tool.area));
        meta.appendChild(el("span", null, `Inputs: ${(tool.inputs || []).length}`));
        if (tool.v2_issue) meta.appendChild(el("span", null, `V2 #${tool.v2_issue}`));
        li.appendChild(meta);

        li.addEventListener("click", () => selectTool(tool));
        li.addEventListener("keydown", (ev) => handleCardKeydown(ev, () => selectTool(tool)));
        els.catalogList.appendChild(li);
      });

      renderDeferredBox();
    }
  }

  function renderDeferredBox() {
    const def = state.catalog.deferred_and_exceptions;
    if (!def) {
      els.deferredPanel.hidden = true;
      return;
    }
    els.deferredPanel.hidden = false;
    els.deferredPanel.innerHTML = "";
    els.deferredPanel.appendChild(el("h3", null, `Deferred Work & Approved Exceptions (${def.baseline_issue || "#38"})`));
    const p1 = el(
      "p",
      null,
      `Deferred tools: ${(def.deferred_consumers || []).map((d) => `${d.consumer} (#${d.v2_issue})`).join(", ")}.`
    );
    const p2 = el("p", null, `QGIS exclusions (${def.qgis_excluded_rows_count} rows): ${def.qgis_scope_note}`);
    els.deferredPanel.appendChild(p1);
    els.deferredPanel.appendChild(p2);
  }

  function handleCardKeydown(ev, onActivate) {
    if (ev.key === "Enter" || ev.key === " ") {
      ev.preventDefault();
      onActivate();
    } else if (ev.key === "ArrowDown") {
      ev.preventDefault();
      if (ev.currentTarget.nextElementSibling) ev.currentTarget.nextElementSibling.focus();
    } else if (ev.key === "ArrowUp") {
      ev.preventDefault();
      if (ev.currentTarget.previousElementSibling) ev.currentTarget.previousElementSibling.focus();
    }
  }

  let explorerDialog;
  function openDetailPane() {
    if (explorerDialog) {
      explorerDialog.showModal();
      explorerDialog.scrollTop = 0;
      explorerDialog.querySelector("button")?.focus();
    }
    els.detailEmpty.hidden = true;
    els.detailContent.hidden = false;
    els.detailPane.classList.add("is-open-mobile");
  }

  function closeDetailPane() {
    explorerDialog?.close();
    els.detailPane.classList.remove("is-open-mobile");
  }

  function selectDataset(rec) {
    state.selectedDatasetKey = `${rec.id}::${rec.edition}`;
    state.selectedTool = null;
    state.selectedStation = null;
    renderList();
    renderDatasetDetail(rec);
    openDetailPane();
  }

  function selectTool(tool) {
    state.selectedTool = tool.consumer;
    state.selectedDatasetKey = null;
    state.selectedStation = null;
    renderList();
    renderToolDetail(tool);
    openDetailPane();
  }

  function jumpToTool(consumerName) {
    const tool = (state.catalog.tools || []).find((t) => t.consumer === consumerName);
    if (!tool) return;
    setMode("tools");
    selectTool(tool);
  }

  function jumpToDataset(datasetId, edition) {
    const rec =
      (state.catalog.records || []).find((r) => r.id === datasetId && (!edition || r.edition === edition)) ||
      (state.catalog.records || []).find((r) => r.id === datasetId);
    if (!rec) return;
    setMode("datasets");
    selectDataset(rec);
  }

  function renderDatasetDetail(rec) {
    els.detailContent.innerHTML = "";

    const header = el("div", "detail-header");
    const titleWrap = el("div");
    titleWrap.appendChild(el("div", "card-id", `${rec.id} · Edition ${rec.edition}`));
    titleWrap.appendChild(el("h2", "card-title", rec.title));
    header.appendChild(titleWrap);

    const closeBtn = el("button", "btn-secondary", "Close");
    closeBtn.type = "button";
    closeBtn.setAttribute("aria-label", "Close detail panel");
    closeBtn.addEventListener("click", closeDetailPane);
    header.appendChild(closeBtn);
    els.detailContent.appendChild(header);

    // Overview
    const secOverview = el("section", "detail-section");
    secOverview.appendChild(el("h3", null, "Overview"));
    const dlOver = el("dl", "kv-grid");
    addKv(dlOver, "Domain / Role", `${rec.domain} / ${rec.role || "Unknown"}`);
    addKv(dlOver, "Review Status", rec.status);
    addKv(dlOver, "Access Rights", rec.access);
    addKv(dlOver, "Provider", rec.provider);
    addKv(dlOver, "Owner / Steward", `${rec.owner} / ${rec.steward}`);
    addKv(dlOver, "Synthetic Data", rec.synthetic ? "Yes (demonstration/synthetic)" : "No");
    addKv(dlOver, "Distribution", (rec.distribution || {}).kind || "Unknown");
    secOverview.appendChild(dlOver);
    const dist = rec.distribution || {};
    if (dist.kind === "download" && dist.format === "pdf" && /^https:\/\//.test(dist.url || "")) {
      const open = el("a", "btn-secondary", "Open the PDF");
      open.href = dist.url;
      open.target = "_blank";
      open.rel = "noopener";
      open.style.cssText = "display:inline-block;margin-top:12px";
      secOverview.appendChild(open);
    }
    els.detailContent.appendChild(secOverview);

    // Coverage & Quality
    const secCov = el("section", "detail-section");
    secCov.appendChild(el("h3", null, "Coverage, Resolution & Quality Limits"));
    const dlCov = el("dl", "kv-grid");
    const sp = typeof rec.spatial === "object" && rec.spatial ? rec.spatial : {};
    const tm = typeof rec.time === "object" && rec.time ? rec.time : {};
    const up = typeof rec.update === "object" && rec.update ? rec.update : {};

    addKv(
      dlCov,
      "Geographic Coverage",
      Array.isArray(sp.bbox_wgs84) ? `WGS84 bbox [${sp.bbox_wgs84.join(", ")}] (${sp.geometry || "Unknown"})` : null
    );
    addKv(dlCov, "Coordinate System", sp.native_crs ? `${sp.native_crs} (working: ${sp.working_crs || "Unknown"})` : null);
    addKv(dlCov, "Resolution", sp.resolution || null);
    addKv(dlCov, "NoData / Gaps", sp.nodata || null);
    addKv(
      dlCov,
      "Time Coverage",
      tm.valid_from || tm.valid_to ? `${tm.valid_from || "?"} to ${tm.valid_to || "?"} (${tm.meaning || "Unknown"})` : tm.basis || tm.meaning || null
    );
    addKv(dlCov, "Quality Limits", rec.quality || sp.uncertainty || null);
    addKv(dlCov, "Known Uncertainty", sp.uncertainty || null);
    addKv(dlCov, "Update Cadence", up.cadence || null);
    addKv(dlCov, "Failure Fallback", up.on_failure || null);
    secCov.appendChild(dlCov);
    els.detailContent.appendChild(secCov);

    // Source Health
    const secHealth = el("section", "detail-section");
    secHealth.appendChild(el("h3", null, "Source Health"));
    const h = getHealthEntry(rec.id);
    if (!h) {
      const msg =
        rec.status !== "approved" || rec.access === "restricted" || rec.access === "unknown"
          ? "Excluded from public health checks (non-approved or restricted/unknown access)."
          : "Not checked by HTTP monitor (static file or metadata descriptor).";
      secHealth.appendChild(el("p", "unknown-val", msg));
    } else {
      const dlH = el("dl", "kv-grid");
      addKv(dlH, "Status", h.status + (h.warning ? " (warning)" : ""));
      addKv(dlH, "Freshness Claim", h.freshness_claim ? "Yes (timestamp validated)" : "No freshness claim");
      addKv(dlH, "Last Attempt", h.last_attempt || null);
      addKv(dlH, "Last Success", h.last_success || null);
      addKv(dlH, "Source Timestamp", h.source_timestamp || null);
      addKv(dlH, "Age / Limit (s)", h.max_age_seconds ? `${h.age_seconds ?? "?"}s / ${h.max_age_seconds}s` : null);
      addKv(dlH, "Failure Reason", h.failure_reason || "None");
      secHealth.appendChild(dlH);
    }
    els.detailContent.appendChild(secHealth);

    // Tools depending on this dataset
    const secTools = el("section", "detail-section");
    secTools.appendChild(el("h3", null, "Tools Depending on This Dataset"));
    const bindings = rec.surveyed_bindings || [];
    const fallbackTools = (rec.consumers || []).filter((c) => !bindings.some((b) => b.consumer === c));
    if (!bindings.length && !fallbackTools.length) {
      secTools.appendChild(el("p", "unknown-val", "No surveyed consumer tools."));
    } else {
      const ul = el("ul", "link-list");
      bindings.forEach((b) => {
        const verified = getVerifiedAdoption(b.consumer, rec.id, b.target_edition || rec.edition);
        const li = el("li");
        const btn = el("button", "link-btn");
        btn.type = "button";
        btn.appendChild(el("span", null, `${b.consumer} (${b.migration_status || "surveyed"})`));
        btn.appendChild(
          el("span", verified ? "badge badge-verified" : "badge", verified ? "Verified adoption" : "Surveyed")
        );
        btn.addEventListener("click", () => jumpToTool(b.consumer));
        li.appendChild(btn);
        ul.appendChild(li);
      });
      fallbackTools.forEach((cname) => {
        const li = el("li");
        const btn = el("button", "link-btn");
        btn.type = "button";
        btn.appendChild(el("span", null, cname));
        btn.appendChild(el("span", "badge", "Surveyed"));
        btn.addEventListener("click", () => jumpToTool(cname));
        li.appendChild(btn);
        ul.appendChild(li);
      });
      secTools.appendChild(ul);
    }
    els.detailContent.appendChild(secTools);
  }

  function renderToolDetail(tool) {
    els.detailContent.innerHTML = "";

    const header = el("div", "detail-header");
    const titleWrap = el("div");
    titleWrap.appendChild(el("div", "card-id", `Tool · ${tool.consumer}`));
    titleWrap.appendChild(el("h2", "card-title", tool.name));
    header.appendChild(titleWrap);

    const closeBtn = el("button", "btn-secondary", "Close");
    closeBtn.type = "button";
    closeBtn.setAttribute("aria-label", "Close detail panel");
    closeBtn.addEventListener("click", closeDetailPane);
    header.appendChild(closeBtn);
    els.detailContent.appendChild(header);

    const secMeta = el("section", "detail-section");
    secMeta.appendChild(el("h3", null, "Tool Metadata"));
    const dl = el("dl", "kv-grid");
    addKv(dl, "Area", tool.area);
    addKv(dl, "Migration Status", tool.migration_status);
    addKv(dl, "Access Class", tool.access_class);
    addKv(dl, "Repo / System", tool.repo_or_system);
    addKv(dl, "Test Owner", tool.test_owner);
    addKv(dl, "V1 / V2 Issues", `#${tool.v1_issue ?? "?"} / #${tool.v2_issue ?? "?"}`);
    if (tool.qgis_scope_note) addKv(dl, "QGIS Scope (#38)", tool.qgis_scope_note);
    secMeta.appendChild(dl);
    els.detailContent.appendChild(secMeta);

    const secInputs = el("section", "detail-section");
    secInputs.appendChild(el("h3", null, `Catalog Inputs (${(tool.inputs || []).length})`));
    if (!tool.inputs || !tool.inputs.length) {
      secInputs.appendChild(el("p", "unknown-val", "No surveyed dataset inputs."));
    } else {
      const ul = el("ul", "link-list");
      tool.inputs.forEach((inp) => {
        const verified = getVerifiedAdoption(tool.consumer, inp.target_id, inp.target_edition);
        const h = getHealthEntry(inp.target_id);
        const li = el("li");
        const btn = el("button", "link-btn");
        btn.type = "button";
        btn.appendChild(el("span", null, `${inp.target_id} (${inp.target_edition})`));
        const right = el("span", "card-meta");
        right.appendChild(el("span", verified ? "badge badge-verified" : "badge", verified ? "Verified adoption" : "Surveyed"));
        if (h) right.appendChild(el("span", "badge " + badgeClassForStatus(h.status), h.status));
        btn.appendChild(right);
        btn.addEventListener("click", () => jumpToDataset(inp.target_id, inp.target_edition));
        li.appendChild(btn);
        ul.appendChild(li);
      });
      secInputs.appendChild(ul);
    }
    els.detailContent.appendChild(secInputs);
  }

  function selectStation(st) {
    state.selectedStation = st.station;
    state.selectedDatasetKey = null;
    state.selectedTool = null;
    renderList();
    renderStationDetail(st);
    openDetailPane();
  }

  async function loadLatest(st, obsApi) {
    const payload = await fetchJsonOptional(st.api_links.latest);
    st.health = payload ? obsApi.healthFromLatest(payload) : { status: "unreachable" };
    return payload;
  }

  function buildLivePanel(st, obsApi, badge) {
    const section = el("section", "detail-section");
    section.appendChild(el("h3", null, "Latest readings"));
    const box = el("div");
    box.setAttribute("aria-live", "polite");
    box.appendChild(el("p", "unknown-val", "Loading the latest readings..."));
    section.appendChild(box);

    async function refresh() {
      const payload = await loadLatest(st, obsApi);
      if (!section.isConnected) return;
      setTimeout(() => section.isConnected && refresh(), LIVE_REFRESH_MS);
      box.innerHTML = "";
      if (!payload) {
        // Never leave an old reading on screen that looks current.
        box.appendChild(el("p", "unknown-val", "The live readings are not available now. The page tries again each minute."));
      } else {
        const dl = el("dl", "kv-grid");
        obsApi.formatLatestReadings(payload).forEach((r) => addKv(dl, r.label, r.text));
        if (st.health.last_observation) {
          addKv(dl, "Observed", obsApi.formatUtcAndEastern(st.health.last_observation).eastern);
        }
        box.appendChild(dl);
        box.appendChild(
          el("p", "unknown-val", "Provisional readings. Sensor siting is not verified. Not for navigation or safety decisions.")
        );
      }
      const info = obsApi.describeStationState(st, st.health, Date.now());
      badge.className = "badge " + badgeClassForStatus(info.badge);
      badge.textContent = info.label;
    }
    refresh();
    return section;
  }

  function renderStationDetail(st) {
    els.detailContent.innerHTML = "";
    const obsApi = window.ObservationsBrowser;
    const nowMs = Date.now();
    const stInfo = obsApi
      ? obsApi.describeStationState(st, st.health, nowMs)
      : { badge: st.status, label: st.status, candidateOnly: !!st.candidate_only };

    const header = el("div", "detail-header");
    const titleWrap = el("div");
    titleWrap.appendChild(el("div", "card-id", `Station · ${st.station}`));
    titleWrap.appendChild(el("h2", "card-title", st.title || st.station));
    header.appendChild(titleWrap);

    const closeBtn = el("button", "btn-secondary", "Close");
    closeBtn.type = "button";
    closeBtn.setAttribute("aria-label", "Close detail panel");
    closeBtn.addEventListener("click", closeDetailPane);
    header.appendChild(closeBtn);
    els.detailContent.appendChild(header);

    const statusBadges = el("div", "card-meta");
    statusBadges.appendChild(el("span", "badge " + badgeClassForStatus(stInfo.badge), stInfo.label));
    if (st.datum === "NAVD88") {
      statusBadges.appendChild(el("span", "badge badge-navd88", `Datum: ${st.datum} (Epoch ${st.datum_epoch || "1988"})`));
      statusBadges.appendChild(el("span", "badge badge-mllw", "Separate from NOAA MLLW"));
    } else if (st.datum) {
      statusBadges.appendChild(el("span", "badge", `Datum: ${st.datum}`));
    }
    els.detailContent.appendChild(statusBadges);

    const secMeta = el("section", "detail-section");
    secMeta.appendChild(el("h3", null, "Station Provenance, Datum & Quality"));
    const dl = el("dl", "kv-grid");
    addKv(dl, "Provider", st.provider);
    addKv(dl, "Steward", st.steward);
    addKv(dl, "Access / Status", `${st.access} · ${st.status}`);
    addKv(dl, "Native Units", st.native_units);
    addKv(dl, "Datum Separation", st.datum_separation_note);
    addKv(dl, "Quality", st.quality);
    addKv(dl, "Coverage / Vintage", st.coverage_vintage);
    addKv(dl, "Update Cadence", st.update_cadence);
    addKv(dl, "Freshness Window", st.max_age_seconds ? `${st.max_age_seconds}s` : null);
    secMeta.appendChild(dl);
    if (obsApi && st.api_links && st.api_links.latest) {
      els.detailContent.appendChild(buildLivePanel(st, obsApi, statusBadges.firstChild));
    }
    els.detailContent.appendChild(secMeta);

    const secHealth = el("section", "detail-section");
    secHealth.appendChild(el("h3", null, "Read-Time Freshness & Health (UTC / America/New_York)"));
    if (!st.health) {
      secHealth.appendChild(el("p", "unknown-val", stInfo.label));
    } else {
      const h = st.health;
      const evalRes = obsApi
        ? obsApi.evaluateAgeAtReadTime(h.last_observation || h.source_time, h.expires_at, st.max_age_seconds, nowMs)
        : { status: h.status, age_seconds: h.age_seconds, stale: false, expires_at: h.expires_at };
      const hdl = el("dl", "kv-grid");
      addKv(hdl, "Read-Time Status", `${evalRes.status} (upstream: ${h.status})`);
      addKv(hdl, "Observed Age at Read", evalRes.age_seconds !== null ? `${evalRes.age_seconds}s` : null);
      if (obsApi && (h.last_observation || h.source_time)) {
        const tsObs = obsApi.formatUtcAndEastern(h.last_observation || h.source_time);
        addKv(hdl, "Source Time (UTC / ET)", `${tsObs.utc} | ${tsObs.eastern}`);
      }
      if (obsApi && h.expires_at) {
        const tsExp = obsApi.formatUtcAndEastern(h.expires_at);
        addKv(hdl, "Expires At (UTC / ET)", `${tsExp.utc} | ${tsExp.eastern}`);
      }
      if (h.failure_reason) addKv(hdl, "Failure Reason", h.failure_reason);
      secHealth.appendChild(hdl);
    }
    // The live panel shows current freshness for a station with a live service.
    if (!st.api_links || !st.api_links.latest) {
      els.detailContent.appendChild(secHealth);
    }

    const secLinks = el("section", "detail-section");
    secLinks.appendChild(el("h3", null, "Linked Catalog Records"));
    const linkedEntries = Object.entries(st.linked_records || {});
    if (!linkedEntries.length) {
      secLinks.appendChild(el("p", "unknown-val", "No linked catalog editions."));
    } else {
      const ul = el("ul", "link-list");
      linkedEntries.forEach(([roleKind, lrec]) => {
        const li = el("li");
        const btn = el("button", "link-btn");
        btn.type = "button";
        btn.appendChild(el("span", null, `${roleKind}: ${lrec.id} (${lrec.edition})`));
        const right = el("span", "card-meta");
        right.appendChild(el("span", "badge " + badgeClassForStatus(lrec.status), lrec.status));
        right.appendChild(el("span", "badge", lrec.kind_label || roleKind));
        btn.appendChild(right);
        btn.addEventListener("click", () => jumpToDataset(lrec.id, lrec.edition));
        li.appendChild(btn);
        ul.appendChild(li);
      });
      secLinks.appendChild(ul);
    }
    els.detailContent.appendChild(secLinks);

    const secQuery = el("section", "detail-section");
    secQuery.appendChild(el("h3", null, "Live & Bounded History Inspector"));
    if (st.restricted || st.candidate_only || !st.api_links || !st.api_links.history) {
      secQuery.appendChild(
        el(
          "p",
          "obs-results-box",
          st.restricted
            ? "Access restricted: live queries and downloads are disabled for this station."
            : "Candidate metadata only: live API and bounded history queries remain disabled until service approval."
        )
      );
      els.detailContent.appendChild(secQuery);
      return;
    }

    const form = el("form", "station-range-form");
    const endDt = new Date(nowMs);
    const startDt = new Date(nowMs - 24 * 3600 * 1000);
    const startInput = document.createElement("input");
    startInput.type = "text";
    startInput.value = startDt.toISOString().replace(/\.\d{3}Z$/, "Z");
    startInput.setAttribute("aria-label", "Start UTC ISO timestamp");
    const endInput = document.createElement("input");
    endInput.type = "text";
    endInput.value = endDt.toISOString().replace(/\.\d{3}Z$/, "Z");
    endInput.setAttribute("aria-label", "End UTC ISO timestamp");
    const runBtn = el("button", "btn-secondary", "Query Range");
    runBtn.type = "submit";
    form.appendChild(startInput);
    form.appendChild(endInput);
    form.appendChild(runBtn);
    secQuery.appendChild(form);

    const outBox = el("div", "obs-results-box", "Submit a bounded UTC range to query approved observation history.");
    secQuery.appendChild(outBox);

    if (st.api_links.exports) {
      const month = obsApi ? obsApi.formatUtcAndEastern(endDt.toISOString()).eastern.slice(0, 7) : endDt.toISOString().slice(0, 7);
      const link = el("a", null, `Download ${month} readings (CSV)`);
      link.href = `${st.api_links.exports}?month=${month}&format=csv`;
      secQuery.appendChild(link);
    }

    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      outBox.textContent = "Querying observation service...";
      const sVal = startInput.value.trim();
      const eVal = endInput.value.trim();
      if (!sVal || !eVal || Date.parse(eVal) <= Date.parse(sVal)) {
        outBox.textContent = "Invalid range: supply a bounded UTC start and end timestamp (end > start).";
        return;
      }
      const sep = st.api_links.history.includes("?") ? "&" : "?";
      const url = `${st.api_links.history}${sep}start=${encodeURIComponent(sVal)}&end=${encodeURIComponent(eVal)}&limit=50`;
      try {
        const resp = await fetch(url, { cache: "no-store" });
        if (!resp.ok) {
          outBox.textContent = `Observation service returned HTTP ${resp.status}. Offline / degraded mode preserved.`;
          return;
        }
        const payload = await resp.json();
        const formatted = obsApi
          ? obsApi.formatHistoryRows(payload.observations || payload.rows || [], payload.step_seconds || 360)
          : { rows: payload.observations || [], gaps: [] };
        outBox.textContent = `Rows: ${formatted.rows.length}; Gaps detected: ${formatted.gaps.length}${
          formatted.rows.length
            ? ` | Last row: ${formatted.rows.at(-1).observed_at_utc} (${formatted.rows.at(-1).observed_at_eastern})`
            : ""
        }${payload.next_cursor ? " | More rows are available. Use a shorter range." : ""}`;
      } catch (_err) {
        outBox.textContent = "Observation API unreachable (offline mode). Static catalog metadata remains available.";
      }
    });

    els.detailContent.appendChild(secQuery);
  }

  function setMode(mode) {
    state.mode = mode;
    els.tabDatasets.classList.toggle("is-active", mode === "datasets");
    els.tabDatasets.setAttribute("aria-selected", mode === "datasets" ? "true" : "false");
    els.tabTools.classList.toggle("is-active", mode === "tools");
    els.tabTools.setAttribute("aria-selected", mode === "tools" ? "true" : "false");
    if (els.tabStations) {
      els.tabStations.classList.toggle("is-active", mode === "stations");
      els.tabStations.setAttribute("aria-selected", mode === "stations" ? "true" : "false");
    }
    renderList();
    const obsApi = window.ObservationsBrowser;
    if (mode === "stations" && obsApi) {
      const live = getFilteredStations().filter((st) => st.api_links && st.api_links.latest);
      Promise.all(live.map((st) => loadLatest(st, obsApi))).then(() => {
        if (live.length && state.mode === "stations") renderList();
      });
    }
  }

  function wireEvents() {
    els.tabDatasets.addEventListener("click", () => setMode("datasets"));
    els.tabTools.addEventListener("click", () => setMode("tools"));
    if (els.tabStations) {
      els.tabStations.addEventListener("click", () => setMode("stations"));
    }

    els.searchInput.addEventListener("input", (e) => {
      state.filters.query = e.target.value;
      renderList();
    });
    els.filterDomain.addEventListener("change", (e) => {
      state.filters.domain = e.target.value;
      renderList();
    });
    els.filterProvider.addEventListener("change", (e) => {
      state.filters.provider = e.target.value;
      renderList();
    });
    els.filterTool.addEventListener("change", (e) => {
      state.filters.tool = e.target.value;
      renderList();
    });
    if (els.filterKind) {
      els.filterKind.addEventListener("change", (e) => {
        state.filters.kind = e.target.value;
        renderList();
      });
    }
    els.filterStatus.addEventListener("change", (e) => {
      state.filters.status = e.target.value;
      renderList();
    });
    els.filterHealth.addEventListener("change", (e) => {
      state.filters.health = e.target.value;
      renderList();
    });
    els.clearFilters.addEventListener("click", () => {
      state.filters = { query: "", domain: "", provider: "", tool: "", kind: "", status: "", health: "" };
      els.searchInput.value = "";
      els.filterDomain.value = "";
      els.filterProvider.value = "";
      els.filterTool.value = "";
      if (els.filterKind) els.filterKind.value = "";
      els.filterStatus.value = "";
      els.filterHealth.value = "";
      renderList();
    });

    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") {
        closeDetailPane();
      }
    });
  }

  async function fetchJsonOptional(url) {
    try {
      const resp = await fetch(url, { cache: "no-store" });
      if (!resp.ok) return null;
      return await resp.json();
    } catch (_err) {
      return null;
    }
  }

  async function init() {
    wireEvents();
    const [catalog, observations, health, ledger, operationalHealth] = await Promise.all([
      fetchJsonOptional("data/catalog.json"),
      fetchJsonOptional("data/observations.json"),
      fetchJsonOptional("data/health.json"),
      fetchJsonOptional("data/ledger.json"),
      fetchJsonOptional("data/operational-health.json"),
    ]);

    if (!catalog) {
      els.healthBanner.hidden = false;
      els.healthBanner.textContent = "Failed to load catalog.json. Run python -m browser.build and reload.";
      return;
    }

    state.catalog = catalog;
    state.observations = observations;
    state.health = health;
    state.operationalHealth = operationalHealth;
    state.healthFailed = !health;
    state.ledger = ledger;

    initFilterOptions();
    renderSummary();
    renderList();

    const query = new URLSearchParams(location.search);
    if (query.get("embed") === "woodblock" && query.get("layout") === "v1") {
      try {
        // Share the shell draft. The pinned Browse layout works even offline.
        if (window.parent !== window && !window.designSystem) {
          const runtime = document.createElement("script");
          runtime.src = "/design-system/system.js";
          document.head.append(runtime);
        }
        const { mount } = await import("./explore/index.js");
        explorerDialog = mount({
          state, getHealthStatus, selectDataset, selectTool, selectStation,
          detailContent: els.detailContent,
        });
      } catch (error) {
        console.error("Could not load Explore. Keeping the standalone catalog.", error);
      }
    }
  }

  init();
})();
