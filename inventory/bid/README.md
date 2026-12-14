# Bid Manager Survey (`bid`, `#8`)

Inspected consumer: `Town-of-Provincetown/tools` at `origin/prod` (`bc2b4399f5ee4a7139dc5f29bbe0094745b412d3`), files `bid-manager/src/api/index.ts`, `bid-manager/src/api/mockClient.ts`, `bid-manager/src/api/mockData.ts`, `bid-manager/src/types/domain.ts`, `bid-manager/src/utils/format.ts`, and `bid-manager/ARCHITECTURE.md`.

## Client Boundary & State Separation

- `src/api/index.ts` selects `HttpBidManagerApi(VITE_API_BASE_URL)` when an API base URL is configured, otherwise `MockBidManagerApi`.
- `MockBidManagerApi` persists a `WorkspaceSnapshot` (`session`, `users`, `vendors`, `bids`, `inbox`) in browser `localStorage` under key `ptown_bid_manager_prod_v1`, seeded from `createInitialSnapshot()` in `mockData.ts`.
- **Catalog boundary**:
  - `procurement.reference` (`status: "approved"`, `synthetic: false`): reusable solicitation statuses (`draft`, `open`, `closed`), participation statuses (`invited`, `interested`, `withdrawn`), requirement categories (`Technical`, `Compliance`, `Schedule`, `Pricing`), recipient scopes (`interested`, `interested_and_invited`), persona roles (`manager`, `vendor`), and notification kinds (`auth_code`, `invite`, `interest_confirm`, `qa_response`, `announcement`).
  - `demo.bids` (`status: "approved"`, `synthetic: true`): sanitized 5-row synthetic sample of solicitation, requirement, Q&A, and addendum metadata with zero contact strings, zero vendor identities, and zero `localStorage` session or inbox state.
  - **Excluded**: all user contact details, vendor rosters, 6-digit auth challenges, simulated inbox messages, and live `localStorage` workspace state.
