# Catalog format v1

Use one [JSON record](../../schemas/v1/record.schema.json) per logical ID and edition. Each tool declares its reads in a [dependency manifest](../../schemas/v1/dependencies.schema.json). Both use JSON Schema 2020-12 and UTF-8.

| Path | Owner and contents |
| --- | --- |
| `products/<key>/records/<id>/<edition>.json` | The single product owner. All editions of one ID live under one [survey key](../inventory.md). |
| `products/<key>/data/<file>` | Small cleared artifacts. A file path is relative to its owning product directory. |
| `inventory/<key>/dependencies.json` | The survey owner. Pin each read to an ID and edition, record the revision inspected, outputs and exclusions. Keep field mappings alongside the manifest. |
| `inventory/coverage/keys.json` | Census owner. Optional JSON array of in-scope survey keys for the release comparison. Until then use the keys in the issue map. |

Use lowercase stable names such as `noaa.water-level` and immutable editions such as `2026-12-14.1`. Avoid personal names and addresses as identifiers. Never reuse a published edition for different bytes or meaning. Add a new record with `supersedes` pointing to the earlier edition. Retain it for rollback. Preserve the native delivery and describe every working copy, project, field package and export separately. Use pinned parents and versioned transformation evidence. Consumers may reference records owned by other surveys without copying them.

## What the record means

- Set the publication status to `candidate`, `approved` or `excluded`. The rights review concerns the proposed distribution. Use `metadata` and a safe reason while access or rights are unknown, or for restricted inputs. Exclude sensitive details even from metadata. Use `reference` for acquisition instructions, `service` for a changing endpoint, `download` for immutable external content and `file` for a small offline artifact. Only distribute cleared files with explicit permission, a field allowlist and a SHA-256 digest. Record where the rights were verified. No credentials or internal URLs.
- Record horizontal units for the native CRS. Describe working coordinates separately. Use a WGS84 bounding box in west, south, east, north order. A GeoJSON distribution uses longitude then latitude. Use `non-spatial` only if appropriate. Distinguish no vertical component (`none`) from an unverified one (`unknown`). Include the datum, epoch, units and positive direction for elevations and depths. Do not combine unresolved references. Supply a separately documented conversion product before mixing incompatible heights.
- Preserve provider time conventions in `basis`. Use UTC timestamps ending in `Z`. A service describes its request, mapped fields and maximum age. A captured reading needs an observation time. Forecast snapshots need run, issue and validity times. Record the last check separately from retrieval. Check age at display time. A successful build cannot establish current availability. Label simulations explicitly.
- Use the [publication guide](../plan.md) for approval, attribution, QA, exclusions and release decisions. A schema pass cannot establish authority or legal rights. Follow the dependency graph before publishing. A missing consumer blocks the release even if individual contributions pass.

## Examples and compatibility

The [examples](../../examples/standards/) are illustrative fixtures only. The parcel is reference-only. The gauge describes the meaning of a live interface and contains no readings. The synthetic timeline includes a small offline CSV. The example endpoints do not supply data. The invalid samples exercise missing rights, a conflicting owner when paired with the parcel, and a simulation misrepresented as an observation.

Version 1 readers require `schema_version` equal to 1 and reject unknown fields. Keep editorial clarifications and compatible fixes under `v1`. Change the schema version and supply migration instructions before changing fields, required evidence or interpretation. Keep old schemas available for pinned releases. No survey maintains a combined index.
