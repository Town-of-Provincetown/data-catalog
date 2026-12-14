# Survey #10 — Lex Municipal Code Reader (`lex`)

- **Inspected branches & revisions**:
  - `origin/main` (`ad64a35cf85c191b7bbd2e48d2b08c62689c69c5`): planning docs and source register (`research/provincetown/SOURCES.md`, `SHELLFISH.md`).
  - `origin/design/structure-mode` (`6dcd97d141f1a13306c310ec3d6cdc3915e24518`): active alpha reader build branch (`.github/workflows/alpha.yml`), `prototype/src/{import.py,build.py,repository.py,provisions.js,catalog.js,structure.js}`, `prototype/src/SHA256SUMS`, `jurisdictions/provincetown/*/manifest.json`, Decisions `0001`–`0004`.
  - `origin/gh-pages` (`4ec9e3ee0746a7d66b94711aa76932eaa7b122f5`): published static site (`https://town-of-provincetown.github.io/lex/` -> `index.html` redirecting to `Lex.html`, 5,501,212 bytes, SHA-256 `311fce177a2b27c887fb5587dc7bdc99fb7d6d6c5648999744910c81a9401cb3`).

## 1. Upstream Reuse & Verified Collection Metrics

`lex` reuses the four Town source editions owned by `lean` (`#9`) via `reads` and `parents` (`law.source-editions`, `law.bylaws-general`, `law.bylaws-zoning`, `law.regs-harbor`, `law.regs-parking` at `2026-12-14.1`). All four `SHA256SUMS` digests, page counts (`353` total pages), and manifest fingerprints match identically across `tools/lex-lean/regulations_source/SHA256SUMS`, `lex@origin/design/structure-mode`, and `lex@origin/gh-pages:Lex.html`:

| Code | Folder | `lean` Parent ID | Cover Revision | Effective Date | PDF SHA-256 | Pages | IDs | Aliases | Editorial `head` |
| --- | --- | --- | --- | --- | --- | ---: | ---: | ---: | --- |
| `g` | `general-bylaws` | `law.bylaws-general` | `2026-10-05` | `null` | `29f8de9892c7fd74345a72adaa50a92ab049eba421e759b819f2ffda418423f2` | 102 | 1,274 | 31 | `null` |
| `z` | `zoning` | `law.bylaws-zoning` | `2026-06-30` | `null` | `2951ba5cc166c937a8ba69e70d8a578f6e3257b1a1e165bd49a23bd7857e14a5` | 138 | 1,821 | 24 | `null` |
| `h` | `harbor` | `law.regs-harbor` | `2022-05-09` | `null` | `c7ddc09618c10a1f75d1f8e6cac261c4be701e9d91d14dcec920358b74857c64` | 55 | 604 | 13 | `null` |
| `p` | `parking-and-traffic` | `law.regs-parking` | `2026-11-09` | `null` | `d3f1302c7392730492d50ca03f9b0ef5558c345c8dd7963f63d1462db2d82408` | 58 | 1,099 | 4 | `null` |

## 2. Layer Separation (Text, OCR, Pages, Editorial Structure)

1. **Imported text (`pdftotext -layout`)**: Extracted per page in `prototype/src/import.py`; all 353 pages in `Lex.html` contain non-empty `pdftotext` output (`0` empty pages).
2. **OCR & figure images**: `import.py` invokes `tesseract` only when `pdftotext` yields blank text on a page with embedded images, and saves WebP renders (`figures.json`, 26 pages: `h39`, `h55`, and 24 Zoning pages `z92`–`z129`).
3. **Source pages & page-to-provision deep links**: `provisions.js` and `catalog.js` map 1-indexed pages and provision tokens into `#code/<cover_revision>/<code>/<provision_id>` links (verified samples: `#code/2026-10-05/g/4-1-1` on page 12, `#code/2026-10-05/g/9-4` on page 33 referenced from `p` page 10, `#code/2026-06-30/z/5300` on page 64, `#code/2026-11-09/p/4-10-1` on page 21).
4. **Editorial structure & decisions**: `jurisdictions/provincetown/*/manifest.json`, `structure/*.json`, and `history/` store immutable structural groupings separately from imported source text and legislative effective dates (Decisions `0001`–`0004`; all four `head` pointers are currently `null`).

## 3. Rights, Exclusions & V1-to-V2 Mapping

- **Rights**: `law.reader-structure` publishes structural metadata, digests, counts, and sample deep-link coordinates (`file`, `data/reader-structure.json`). Full extracted text and WebP figures in `Lex.html` remain unconfirmed for municipal PDF redistribution.
- **Local-only / Excluded**: Browser `localStorage` drafts (`lex:groups:v1:*`, `lex:editorial:v1:*`), uncommitted local working-tree edits, and unverified effective dates (`null`).

| Legacy / Reader Reference | V1 Catalog ID (`2026-12-14.1`) | V2 Target (`#43`) |
| --- | --- | --- |
| `prototype/src/SHA256SUMS` & Town PDFs | `law.bylaws-general`, `law.bylaws-zoning`, `law.regs-harbor`, `law.regs-parking` (owned by `lean`) | Import from pinned catalog source editions instead of hardcoded commit URL in `import.py` |
| `jurisdictions/provincetown/*/manifest.json` + `Lex.html` | `law.reader-structure` | Reconciled collection registry, citation index, and deep-link crosswalk |
