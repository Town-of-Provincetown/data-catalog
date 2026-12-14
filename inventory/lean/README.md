# Survey #9 — Lex Lean Shellfish Pilot (`lean`)

- **Inspected source**: `Town-of-Provincetown/tools` on `origin/prod` (`bc2b4399f5ee4a7139dc5f29bbe0094745b412d3`), directory `lex-lean/`.
- **Tool deployment context**: Unlinked from `tools/index.html`; self-contained Lean 4.19.0 research pilot (`Pilot.lean`, `lean-toolchain`, `verification.txt`, `SHA256SUMS`, `regulations_source/SHA256SUMS`).

## 1. Checksum Validation & Source Inventory

Both `SHA256SUMS` manifests in `tools/lex-lean/` were verified byte-for-byte against the Git blobs at `bc2b4399f5ee4a7139dc5f29bbe0094745b412d3` (`9` checksum entries, `8` distinct content hashes because `sources/Bylaws.pdf` and `regulations_source/general-by-laws-2026-10-05.pdf` are byte-identical):

| Catalog ID (`2026-12-14.1`) | File in `tools/lex-lean/` | SHA-256 | Bytes | Pages | Cover / Document Date | Effective Date | Consumers |
| --- | --- | --- | ---: | ---: | --- | --- | --- |
| `law.source-editions` | Pinned index (`SHA256SUMS` + `regulations_source/SHA256SUMS`) | `7cd464...` (catalog file) | — | — | Retrieved `2026-12-13` | `unverified` (`null`) | `lean`, `lex` |
| `law.bylaws-general` | `regulations_source/general-by-laws-2026-10-05.pdf` (`= sources/Bylaws.pdf`) | `29f8de9892c7fd74345a72adaa50a92ab049eba421e759b819f2ffda418423f2` | 904,370 | 102 | `2026-10-05` | `unverified` (`null`) | `lean`, `lex` |
| `law.bylaws-zoning` | `regulations_source/zoning-by-law-2026-06-30.pdf` | `2951ba5cc166c937a8ba69e70d8a578f6e3257b1a1e165bd49a23bd7857e14a5` | 5,175,984 | 138 | `2026-06-30` | `unverified` (`null`) | `lean`, `lex` |
| `law.regs-harbor` | `regulations_source/pier-mooring-and-harbor-2022-05-09.pdf` | `c7ddc09618c10a1f75d1f8e6cac261c4be701e9d91d14dcec920358b74857c64` | 848,940 | 55 | `2022-05-09` | `unverified` (`null`) | `lean`, `lex` |
| `law.regs-parking` | `regulations_source/parking-and-traffic-2026-11-09.pdf` | `d3f1302c7392730492d50ca03f9b0ef5558c345c8dd7963f63d1462db2d82408` | 910,417 | 58 | `2026-11-09` | `unverified` (`null`) | `lean`, `lex` |
| `law.state-322cmr6` | `sources/322CMR6.pdf` | `d7ba1f2c7ff97d7c4a95dec4b896cc136bc82d6525af3053d652bcd617905a36` | 4,652,490 | 94 | `2026-08-14` (Mass. Reg. #1580) | `unverified` (`null`) | `lean` |
| `law.recreation` | `sources/Recreation.pdf` | `79df745a14f8a1549b6adee5bede545ceb8057408b13a43485872a4e6e507b79` | 33,805 | 2 | `2004-03-29` (approved `2000-06-12`) | `unverified` (`null`) | `lean` |
| `law.state-mgl-c40-21d` | `sources/Section21D.txt` | `114816f5d31603a94dee3b309f64b73d5b681e898e008d5f6874d8474c99cf96` | 299 | — | Retrieved `2026-12-13` | `unverified` (`null`) | `lean` |
| `law.state-mgl-c90b` | `sources/Section52.txt` (MGL c. 130 s. 52 excerpt) | `0e2955fe5cb46bf6e1fc96fdadddca3de095803da7db5b814b0aae7ba1886b44` | 1,336 | — | Retrieved `2026-12-13` | `unverified` (`null`) | `lean` |

**Note for `#2` / `#36` reconciliation on `law.state-mgl-c90b`**: The V1 registry reserves the logical ID `law.state-mgl-c90b`, whereas `tools/lex-lean/sources/Section52.txt` and `Pilot.lean` encode **MGL c. 130 s. 52** (municipal shellfish authority and companion/boat-operator clause). The catalog record retains the canonical V1 registry ID `law.state-mgl-c90b` while preserving the true citation (`MGL c. 130 s. 52`), URL, and SHA-256 of `Section52.txt`.

## 2. Separation of Cover Revision, Effective Date, and Legal Interpretation

- **Cover revision date**: Date printed on the archived PDF cover or revision line (`2026-10-05`, `2026-06-30`, `2022-05-09`, `2026-11-09`, `2004-03-29`). The Town may replace a PDF at the same DocumentCenter URL.
- **Effective date**: Not established in the pilot files; preserved as `null` (`effective_date_status: "unverified"`). Town Clerk adoption/AG approval records must be checked independently.
- **Interpretation vs encoded model**: `Pilot.lean` and `verification.txt` test two competing readings of Provincetown Recreational Shellfishing Regulation Rule 3 ("Quahogs must be one-inch thick"):
  1. `.strict`: zero undersized quahogs (`small b = 0`) using state 1-inch hinge width (`< 1000` thousandths).
  2. `.incorporatesTolerance`: incorporates 322 CMR 6.20 5% per-container tolerance (`20 * small b <= total b`).
  - `exactlyWhenDifferent` proves the readings diverge iff `0 < small b` and `20 * small b <= total b` (first reached at `oneSmall 19`: 20 total, 1 undersized).
  - `belowTwenty` proves both readings agree for every container with fewer than 20 animals (`oneSmall 18` fails both; `tenFullSize` passes both).
  - Splitting `oneSmall 9` + `tenFullSize` fails `statePossession` because containers are never pooled.
  - Neither reading decides legal priority, whether Rule 3 governs possession, or whether a violation/penalty applies.

## 3. Rights, Exclusions & V1-to-V2 Mapping

- **Rights**: All source PDFs and statute excerpts are cataloged with `distribution.kind = "reference"`, `access = "reference-only"`, and `redistribution = "unknown"` because redistribution clearance for the municipal and state source files has not been confirmed. Only the compiled checksum index (`data/source-editions.json`) and synthetic verification cases (`data/shellfish-cases.json`) are redistributed as `file` records.
- **Local-only / Excluded**: Full PDF bytes, unverified Town authorization under MGL c. 130 s. 52, non-size shellfish rules (gauge, permit fees, weekly volume, closures, harvesting times), and enforcement discretion.

| Legacy / Pilot Source Reference | V1 Catalog ID (`2026-12-14.1`) | V2 Target (`#42`) |
| --- | --- | --- |
| `lex-lean/SHA256SUMS` + `regulations_source/SHA256SUMS` | `law.source-editions` | Pinned checksum manifest read by `lean` & `lex` |
| `regulations_source/general-by-laws-2026-10-05.pdf` / `sources/Bylaws.pdf` | `law.bylaws-general` | Shared municipal source reference |
| `regulations_source/zoning-by-law-2026-06-30.pdf` | `law.bylaws-zoning` | Shared municipal source reference |
| `regulations_source/pier-mooring-and-harbor-2022-05-09.pdf` | `law.regs-harbor` | Shared municipal source reference |
| `regulations_source/parking-and-traffic-2026-11-09.pdf` | `law.regs-parking` | Shared municipal source reference |
| `sources/322CMR6.pdf` | `law.state-322cmr6` | State catch regulation reference |
| `sources/Recreation.pdf` | `law.recreation` | Town recreational shellfishing reference |
| `sources/Section21D.txt` | `law.state-mgl-c40-21d` | State non-criminal disposition reference |
| `sources/Section52.txt` | `law.state-mgl-c90b` | State shellfish authority reference (reconcile ID vs c. 130 s. 52 in `#36`) |
| `Pilot.lean` + `verification.txt` | `demo.shellfish-cases` | Deterministic regression fixtures (`strict` & `tolerance`) |
