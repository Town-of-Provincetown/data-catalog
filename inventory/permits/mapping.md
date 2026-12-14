# PierKeeper `permits` Reference Vocabulary & Privacy Boundary (`#35`)

Inspected revisions in `Town-of-Provincetown/pierkeeper`:
- `origin/prod`: `92738430878bd96e5052392cf13cedeaf1cc8cb3`
- `origin/staging`: `2a7569be21b5dec5fd4504f2341f9935dd10979c`

## Published Common Reference Vocabularies (`public_reference`)

1. `harbor.permit-reference` (`2026-12-14.1`):
   - `permits/service.go` & `api/gen.go`: `spatial_mode` (`area`, `inventory`, `mooring`, `none`), `billing_period` (`annual`, `daily`, `monthly`, `one_time`, `seasonal`, `weekly`), `pricing_mode` (`flat`, `per_foot`), `waitlist_mode` (`none`, `always`, `when_full`), `capacity_mode` (`unlimited`, `fixed`, `inventory`), `expiration_mode` (`billing_period`, `none`, `interval`, `calendar_year_end`).
   - `applications/statemachine.go`: `application_status` (`submitted`, `under_review`, `approved`, `proposed`, `granted`, `rejected`, `withdrawn`, `waitlisted`, `offered`, `awaiting_applicant`) and `application_kind` (`point`, `claim_existing`).
   - `fields/fields.go` & `fields/requirement.go`: `field_type` (`text`, `textarea`, `number`, `boolean`, `select`, `date`, `address`, `document`) and `field_requirement` (`optional`, `required_to_submit`, `required_to_approve`), plus `staging` `fields/sensitive.go` blocking sensitive tax/identity numbers and payment card numbers.
   - `billing/glcode.go` & `billing/pricing.go`: `UNASSIGNED` placeholder rejected on active permit types; `PermitFeeCents` flat vs per-foot half-up rounding with minimum floor.
   - `compliance/status.go`: `compliance_state` (`ok`, `due_soon`, `missing`, `late`).
2. `harbor.vessel-types` (`2026-12-14.1`):
   - `vessels/seed.go` & `vessels/catalog.go`: 7 seeded built-in vessel types (`kayak`, `dinghy`, `powerboat`, `sailboat`, `pwc`, `commercial`, `other`) and 11 built-in vessel field definitions (`propulsion`, `beam_ft`, `draft_ft`, `registration_number`, `hull_id`, `town_permit_number`, `commercial_use`, `year`, `make`, `model`, `color`).
   - `staging` adds tender links (`vessels/tender_links.go`), fee sheet import (`permits/fee_sheet_service.go`), and `standard_conditions`.

## Local-Only Disposition (`local_only` — Excluded from `data-catalog`)

- **Transactional & Application State**: `permits`, `applications`, `application_messages`, `waitlists`.
- **Billing & Payment Records**: `invoices`, `charges`, `stripe_accounts`, `shop_purchases`.
- **People, Vessels & Compliance Evidence**: `people`, `identities`, `vessels`, `documents`, `vessel_photos`, `compliance_records`, `compliance_monitoring`, `audit_log`.
- **Tenant Isolation**: Every table is tenant-scoped via PostgreSQL RLS (`WithTenantTx`); custom permit types, GL codes, and custom vessel types belong exclusively to their owning municipality (`tenant_id`) and are never merged across towns.
