import samples from "./samples.js";

// Only geometry and selected display columns are included in the client bundle.
function footprints(rings) {
  return rings
    .map((ring) => {
      const points = ring.map(([lon, lat]) => [
        lon * Math.cos((42.05 * Math.PI) / 180),
        -lat,
      ]);
      const xs = points.map((p) => p[0]),
        ys = points.map((p) => p[1]);
      const x = Math.min(...xs),
        y = Math.min(...ys);
      const w = Math.max(...xs) - x,
        h = Math.max(...ys) - y;
      const scale = 80 / Math.max(w, h);
      const coords = points
        .map(([a, b]) =>
          [50 + (a - x - w / 2) * scale, 50 + (b - y - h / 2) * scale].join(
            ",",
          ),
        )
        .join(" ");
      return `<svg viewBox="0 0 100 100" width="20%" aria-hidden="true"><polygon points="${coords}" fill="#b4cffc" stroke="#2450a8" stroke-width="1.2"/></svg>`;
    })
    .join("");
}
function tides(series) {
  const values = series.map((p) => p[1]);
  const low = Math.floor(Math.min(...values)),
    high = Math.ceil(Math.max(...values));
  const points = series
    .map(([hour, value]) =>
      [40 + hour * 11, 15 + (115 * (high - value)) / (high - low)].join(","),
    )
    .join(" ");
  return `<svg viewBox="0 0 600 160" width="100%" role="img" aria-label="Synthetic water level over 48 hours, from ${low} to ${high} feet MLLW">
    <path d="M40 15V130H568" stroke="#53647b" fill="none"/>
    <polyline points="${points}" fill="none" stroke="#1d52ac" stroke-width="3"/>
    <text x="4" y="22">${high}</text><text x="4" y="130">${low}</text>
    <text x="40" y="151">0 h</text><text x="290" y="151">24 h</text><text x="534" y="151">48 h</text></svg>`;
}
export function preview(record) {
  const sample = samples[record.id];
  if (
    !sample ||
    record.status !== "approved" ||
    record.access !== "public" ||
    record.rights?.redistribution !== "permitted" ||
    sample.sha256 !== record.distribution?.sha256
  )
    return;
  const panel = document.createElement("figure");
  const caption = document.createElement("figcaption");
  if (record.id === "property.buildings") {
    caption.textContent = "Five building footprints · Individually scaled";
    panel.innerHTML = footprints(sample.values);
  } else if (record.id === "demo.tide-surge") {
    caption.textContent =
      "Synthetic tide and surge · Total water level in feet MLLW";
    panel.innerHTML = tides(sample.values);
  } else {
    caption.textContent = "Synthetic bid requirements";
    const table = document.createElement("table");
    for (const row of [["Title", "Status", "Category"], ...sample.values]) {
      const tr = table.insertRow();
      for (const value of row) {
        const cell = document.createElement(tr.rowIndex === 0 ? "th" : "td");
        cell.textContent = value;
        tr.append(cell);
      }
    }
    panel.append(table);
  }
  panel.prepend(caption);
  const source = document.createElement("small");
  source.textContent = record.rights.attribution;
  panel.append(source);
  return panel;
}
