# Harbor Tools Index & Embedded Views Survey (`embeds`, `#12`)

Inspected consumers:
- `Town-of-Provincetown/tools` at `origin/prod` (`bc2b4399f5ee4a7139dc5f29bbe0094745b412d3`): `index.html`, `water-level/index.html`, `docs/windy-and-secrets.md`, `config.example.js`, `.github/workflows/pages.yml`, `README.md`.
- `Town-of-Provincetown/macmillan` at `origin/prod` (`ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0`): `src/ui/share.ts`, `src/core/viewState.ts`, `src/ui/waterfrontMap.ts`.

## Portal & Unlinked Tool Routes

- `tools/index.html` links **only** `water-level/` (`Provincetown water level (Eastern Time)`).
- Three sibling folders in `tools` are deployed or present without root navigation links:
  1. `wind-and-tide/`: static single-file HTML demo (`wind`, `#7`).
  2. `bid-manager/`: Vite React source directory (`bid`, `#8`); `bid-manager/index.html` points to `/src/main.tsx` and requires a build step rather than running directly as raw files on GitHub Pages.
  3. `lex-lean/`: Lean 4 verification pilot and legal archive (`lean`, `#9`).

## Windy Integration & Secret Rules (`docs/windy-and-secrets.md`)

| Option | Static Pages | Notion `/embed` | Custom Overlays | Secret / Key Rule |
| --- | --- | --- | --- | --- |
| Windy Embed Widget (`https://embed.windy.com`) | Yes (`<iframe>`) | Yes | No | No key needed |
| Windy Map Forecast API | Yes (Leaflet JS) | Via hosted page only | Yes | Browser key `WINDY_MAP_KEY` injected into `config.js` at deploy time and restricted to GitHub Pages origin |
| Windy Point Forecast API | Scheduled Actions JSON only | No | N/A | Server-side secret only; never in `config.js` or browser JS |
| Windy Webcams API | Scheduled Actions JSON only | No | N/A | Server-side secret only; never in `config.js` or browser JS |
| Windy Plugins | No (`windy.com` only) | No | Inside `windy.com` | Publish key only |

## Water Level & MacMillan Embeds

- `water-level/` supports direct launch and `<iframe>` / Notion embedding with responsive height (`--h:clamp(340px,52vh,620px)`), light/dark CSS (`color-scheme: light dark`, `:root[data-theme=light|dark]`), and automatic 10-minute client polling of NOAA NWPS `PVHM3` and CO-OPS `8446121`.
- MacMillan (`views.waterfront`) exposes shareable public views via `?view=` and `?asset=` URL parameters limited to built-in public layers (`viewState.ts`) and performs dataset hash mismatch detection (`viewDatasetChanged`).
