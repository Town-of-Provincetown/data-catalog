// Serve browser/ at TEST_ORIGIN (or set TEST_ORIGIN to its subdirectory).
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const base = process.env.TEST_ORIGIN || "http://127.0.0.1:3000/data-catalog/";
(async () => {
  const b = await chromium.launch({
    executablePath: process.env.CHROMIUM_EXECUTABLE,
  });
  try {
    const p = await b.newPage();
    const errors = [];
    p.on("pageerror", (error) => errors.push(error.message));
    p.setDefaultTimeout(4500);
    await p.goto(base);
    await p.locator("#catalog-list li").first().waitFor();
    assert.equal(await p.locator("#discovery").count(), 0);
    for (const width of [2168, 1440, 390, 320]) {
      const reduced = width === 390;
      await p.emulateMedia({
        reducedMotion: reduced ? "reduce" : "no-preference",
      });
      await p.setViewportSize({ width, height: 850 });
      await p.goto(base + "?embed=woodblock&layout=v1");
      const root = p.locator("#discovery");
      await root.locator(".tiles").waitFor();
      const fits = async () =>
        assert(
          await p.evaluate(
            () => document.documentElement.scrollWidth <= innerWidth,
          ),
          p.url() + " overflows " + width,
        );
      await fits();
      assert.deepEqual(await root.locator("h1").allTextContents(), ["Explore"]);
      assert.equal(await root.locator(".intro h1").count(), 0);
      const tab = await root.locator("nav a").first().boundingBox();
      for (const selector of ["h1", ".split .drawer"]) {
        const box = await root.locator(selector).first().boundingBox();
        assert(
          Math.abs(box.x - tab.x) < 1,
          selector + " misaligned at " + width,
        );
      }
      const menu = root.locator(".split .drawer");
      const menuBox = await menu.boundingBox();
      const cards = await root.locator(".tiles").boundingBox();
      if (width > 800) {
        assert(menuBox.x + menuBox.width < cards.x);
        assert(await root.locator(".type-list a").first().isVisible());
      } else {
        assert(menuBox.y + menuBox.height < cards.y);
        assert(!(await root.locator(".type-list a").first().isVisible()));
      }
      assert.equal(await root.locator(".panel").count(), 9);
      assert.equal(await root.locator(".type-list a").count(), 9);
      const rows = root.locator("[data-record]");
      const nav = async (name) => {
        await root.locator("nav").getByText(name, { exact: true }).click();
        await root
          .locator("nav [aria-current]")
          .filter({ hasText: name })
          .waitFor();
      };
      await root.getByText("Weather & Ocean", { exact: true }).click();
      await rows.first().waitFor();
      assert.deepEqual(await root.locator("h1").allTextContents(), [
        "Weather & Ocean",
      ]);
      const active = root.locator("nav [aria-current]");
      assert.equal(await active.innerText(), "Datasets");
      assert.equal(
        await active
          .locator(".tab-indicator")
          .evaluate((bar) => getComputedStyle(bar).animationName),
        reduced ? "none" : "wb-browse-slide",
      );
      const metrics = await root.locator("nav").evaluate(async (nav) => {
        const tabs = [...nav.querySelectorAll("[data-tab]")];
        const selected = nav.querySelector("[aria-current]");
        const duration = parseFloat(
          getComputedStyle(selected).transitionDuration,
        );
        const gap = parseFloat(getComputedStyle(nav).columnGap);
        const measure = () => {
          const boxes = tabs.map((tab) => {
            const range = document.createRange();
            range.selectNodeContents(tab.querySelector("h1") || tab.firstChild);
            return range.getBoundingClientRect();
          });
          return boxes.slice(1).map((box, i) => box.left - boxes[i].right);
        };
        const gaps = measure();
        await Promise.all(
          nav.getAnimations({ subtree: true }).map((a) => a.finished),
        );
        const bar = selected
          .querySelector(".tab-indicator")
          .getBoundingClientRect();
        const target = selected.getBoundingClientRect();
        return {
          duration,
          gap,
          gaps: gaps.concat(measure()),
          aligned:
            Math.abs(bar.left - target.left) < 1 &&
            Math.abs(bar.width - target.width) < 1,
        };
      });
      assert.equal(metrics.duration, reduced ? 0 : 0.28);
      assert(metrics.aligned);
      assert(
        metrics.gaps.every((g) => Math.abs(g - metrics.gap) < 1),
        JSON.stringify(metrics),
      );
      assert(
        await root
          .locator("nav")
          .evaluate(
            (nav) =>
              parseFloat(
                getComputedStyle(nav.querySelector("[aria-current]")).fontSize,
              ) >
              parseFloat(
                getComputedStyle(nav.querySelector("a:not([aria-current])"))
                  .fontSize,
              ),
          ),
      );
      await fits();
      if (width < 801) await root.locator(".drawer>summary").click();
      await root.locator('[value="NOAA"]').check();
      await root.locator('[value="Observations"]').check();
      assert.equal(await rows.count(), 2);
      await root.locator("#clear").click();
      await root.locator(".line a").filter({ hasText: "NOAA" }).first().click();
      await root.locator(".hero").waitFor();
      await fits();
      assert.equal(await rows.count(), 8);
      assert(!(await root.innerText()).includes("${"));
      if (width < 801) await root.locator(".drawer>summary").click();
      await root.locator('[data-unit="0"]').click();
      assert.equal(await rows.count(), 4);
      await root.locator('[data-view="1"]').click();
      assert.equal(await root.locator(".station").count(), 3);
      await root.locator('[data-view="2"]').click();
      await root.locator("[data-tool]").first().click();
      await p.locator("dialog[open]").waitFor();
      await p.keyboard.press("Escape");
      await root.locator('[data-view="3"]').click();
      await fits();
      await nav("Providers");
      await root.locator(".directory").waitFor();
      await root.getByText("MassGIS", { exact: false }).first().click();
      await root.locator(".hero").waitFor();
      await fits();
      await nav("Tools");
      assert.equal(await root.locator("[data-tool]").count(), 30);
      await nav("Stations");
      await root.locator(".station").first().waitFor();
      await fits();
      await nav("Explore");
      if (width <= 800) await menu.locator("summary").click();
      await root.getByText("Map layers", { exact: true }).click();
      await rows.first().waitFor();
      assert(await root.locator('[value="Map layers"]').isChecked());
      await nav("Datasets");
      // The tab is already selected, so wait for the page to drop the filter.
      await root
        .locator('[value="Map layers"]:not(:checked)')
        .waitFor({ state: "attached" });
      for (const id of ["property.buildings", "demo.bids", "demo.tide-surge"]) {
        await root.locator("input[type=search]").fill(id);
        await rows.first().click();
        await p.locator("dialog figure").waitFor();
        await p.locator("dialog .btn-secondary").first().click();
      }
      await nav("Explore");
      await root.locator("input").fill("PVHM3");
      await root.locator("form button").click();
      await rows.first().waitFor();
      assert.equal(await rows.count(), 3);
      console.log("Explore passed at", width);
    }
    assert.deepEqual(errors, []);
  } finally {
    await b.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
