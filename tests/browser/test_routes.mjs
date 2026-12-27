// Every catalog view that WoodBlock can link to must survive the round trip.
import assert from "node:assert/strict";
import { cpSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import test from "node:test";

// The browser loads these .js files as modules. Tell older Node versions too.
const dir = mkdtempSync(join(tmpdir(), "catalog-routes-"));
writeFileSync(join(dir, "package.json"), '{"type":"module"}');
for (const name of ["model.js", "routes.js"])
  cpSync(
    new URL("../../browser/explore/" + name, import.meta.url),
    join(dir, name),
  );
const load = (name) => import(pathToFileURL(join(dir, name)));
const { createRoutes } = await load("routes.js");
const { describe, subjects, types } = await load("model.js");

const read = (path) =>
  JSON.parse(readFileSync(new URL("../../" + path, import.meta.url)));
const providers = [
  ...new Set(
    read("browser/data/catalog.json").records.flatMap((r) =>
      describe(r, "unchecked").providers.map((p) => p.name),
    ),
  ),
];
const { toPath, toHash } = createRoutes(providers);

const hashes = ["explore", "datasets", "stations", "tools", "providers"];
const link = (page, params) => page + "?" + new URLSearchParams(params);
for (const [id] of subjects) hashes.push(link("datasets", { subject: id }));
for (const [name] of types) hashes.push(link("datasets", { type: name }));
for (const name of providers) {
  const units =
    name === "NOAA"
      ? ["", "0", "1", "NWPS", "NWS", "CO-OPS", "Coast Survey"]
      : ["", ...subjects.map(([id]) => id)];
  for (const unit of units)
    for (const view of ["", "1", "2", "3"])
      hashes.push(
        link("providers", {
          name,
          ...(unit && { unit }),
          ...(view && { view }),
        }),
      );
}

test("each view has its own address", () => {
  const paths = hashes.map(toPath);
  assert.equal(new Set(paths).size, paths.length);
  for (const [i, path] of paths.entries()) {
    assert.match(path, /^[a-z0-9-]+(\/[a-z0-9-]+){0,2}$/);
    assert(path.length <= 160, path);
    assert.equal(toHash(path), hashes[i]);
    // WoodBlock drops the section when it opens a new frame at a longer path.
    const [, ...rest] = path.split("/");
    if (rest.length) assert.equal(toHash(rest.join("/")), hashes[i]);
  }
  assert(paths.includes("providers/town-of-provincetown/harbor-tools"));
});

test("addresses that no longer match open the nearest page", () => {
  assert.equal(toHash("home"), "explore");
  assert.equal(toHash("providers/closed-agency"), "providers");
  assert.equal(toHash("datasets/closed-subject"), "datasets");
  assert.equal(toPath("datasets?q=PVHM3"), "datasets");
  assert.equal(toPath(""), "home");
});

test("the manifest lists the same sections", () => {
  assert.deepEqual(
    read("browser/woodblock.json").sections.map((s) => s.id),
    ["home", ...hashes.slice(1, 5)],
  );
});
