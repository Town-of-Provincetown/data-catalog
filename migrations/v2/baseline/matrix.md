# V2 Baseline Consumer & Dependency Matrix (`v1.0.0`)

Read-only baseline generated from `#2` (`inventory/coverage/ledger.json`), `#36` (`registry/relationships/editions.json`), and `releases/v1/index.json` for `#38`.

- **Surveyed consumers:** 30 (`28` active, `2` owner-deferred: `mooring` `#54`, `access` `#59`)
- **Manifest `reads` bindings:** 137
- **Missed eligible consumers:** 0 (no new V2 tickets required)

## Consumer Summary (30 Surveyed Consumers)

| Consumer | V1 | V2 | Integration | Test Owner | Reads | Access | Status |
| --- | --- | --- | --- | --- | ---: | --- | --- |
| `access` | 19 | 59 | — | Chapter 91 Working Group Steward | 1 | `restricted` | `deferred-owner-exception` |
| `bathy` | 14 | 47 | — | Harbormaster & GIS Steward | 3 | `restricted` | `ready-for-v2` |
| `bid` | 8 | 41 | — | Harbormaster Tools Maintainer | 2 | `public` | `ready-for-v2` |
| `built` | 23 | 50 | #68 | MacMillan Digital Twin Maintainer | 8 | `mixed` | `ready-for-v2` |
| `chart` | 31 | 56 | #69 | PierKeeper Platform Maintainer | 2 | `public` | `ready-for-v2` |
| `design` | 11 | 44 | — | Design System Maintainer | 0 | `public` | `ready-for-v2` |
| `embeds` | 12 | 70 | — | Harbormaster Tools Maintainer | 3 | `public` | `ready-for-v2` |
| `flood` | 24 | 52 | #68 | MacMillan Digital Twin Maintainer | 8 | `public` | `ready-for-v2` |
| `habitat` | 16 | 51 | — | Town GIS & Conservation Steward | 4 | `reference-only` | `ready-for-v2` |
| `inventory` | 34 | 65 | #69 | PierKeeper Platform & Harbormaster Steward | 9 | `mixed` | `ready-for-v2` |
| `lean` | 9 | 42 | — | Civic Code Research Maintainer | 0 | `public` | `ready-for-v2` |
| `lex` | 10 | 43 | — | Civic Code Research Maintainer | 5 | `public` | `ready-for-v2` |
| `marina` | 18 | 57 | — | Harbormaster & Pier Steward | 0 | `mixed` | `ready-for-v2` |
| `marine` | 25 | 53 | #68 | MacMillan Digital Twin Maintainer | 12 | `mixed` | `ready-for-v2` |
| `mooring` | 17 | 54 | — | Harbormaster Staff | 0 | `restricted` | `deferred-owner-exception` |
| `pack` | 30 | 66 | #68 | MacMillan Digital Twin Maintainer | 22 | `public` | `ready-for-v2` |
| `parcels` | 13 | 45 | — | Town GIS Steward | 5 | `mixed` | `ready-for-v2` |
| `permits` | 35 | 67 | #69 | PierKeeper Platform & Harbormaster Steward | 4 | `restricted` | `ready-for-v2` |
| `pier` | 28 | 62 | #68 | Harbormaster & Pier Engineering Steward | 2 | `public` | `ready-for-v2` |
| `qgis` | 20 | 60 | — | Town GIS Steward | 13 | `restricted` | `ready-for-v2` |
| `relay` | 29 | 64 | #68 | Harbormaster & Pier Ops Steward | 1 | `restricted` | `ready-for-v2` |
| `replay` | 27 | 58 | #68 | MacMillan Digital Twin Maintainer | 2 | `public` | `ready-for-v2` |
| `sonar` | 15 | 49 | — | Harbormaster & GIS Steward | 3 | `restricted` | `ready-for-v2` |
| `surveys` | 33 | 63 | #69 | PierKeeper Platform Maintainer | 4 | `restricted` | `ready-for-v2` |
| `terrain` | 22 | 48 | #68 | MacMillan Digital Twin Maintainer | 5 | `reference-only` | `ready-for-v2` |
| `towns` | 32 | 61 | #69 | PierKeeper Platform Maintainer | 3 | `mixed` | `ready-for-v2` |
| `water` | 6 | 39 | #70 | Harbormaster Tools Maintainer | 4 | `public` | `ready-for-v2` |
| `weather` | 26 | 55 | #68 | MacMillan Digital Twin Maintainer | 4 | `public` | `ready-for-v2` |
| `wind` | 7 | 40 | #70 | Harbormaster Tools Maintainer | 6 | `public` | `ready-for-v2` |
| `world` | 21 | 46 | #68 | MacMillan Digital Twin Maintainer | 2 | `mixed` | `ready-for-v2` |

## All 137 Manifest `reads` Bindings

| Consumer | Target ID | Edition | Dist | Status | Approval Boundary | Test Owner | V2 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `access` | `property.parcels` | `2026-12-14.1` | `file` | `approved` | `approved-public` | Chapter 91 Working Group Steward | 59 |
| `bathy` | `survey.harbor-delivery` | `2026-12-14.1` | `metadata` | `candidate` | `candidate-restricted-metadata-only` | Harbormaster & GIS Steward | 47 |
| `bathy` | `terrain.bathymetry-survey` | `2026-12-14.1` | `metadata` | `candidate` | `candidate-restricted-metadata-only` | Harbormaster & GIS Steward | 47 |
| `bathy` | `terrain.bathymetry-edited` | `2026-12-14.1` | `metadata` | `candidate` | `candidate-restricted-metadata-only` | Harbormaster & GIS Steward | 47 |
| `bid` | `procurement.reference` | `2026-12-14.1` | `file` | `approved` | `approved-public` | Harbormaster Tools Maintainer | 41 |
| `bid` | `demo.bids` | `2026-12-14.1` | `file` | `approved` | `approved-public-synthetic` | Harbormaster Tools Maintainer | 41 |
| `built` | `terrain.elevation` | `2026-12-14.1` | `reference` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 50 |
| `built` | `coast.structures` | `2026-12-14.1` | `file` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 50 |
| `built` | `property.parcels` | `2026-12-14.1` | `file` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 50 |
| `built` | `property.assessments` | `2026-12-14.1` | `file` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 50 |
| `built` | `property.buildings` | `2026-12-14.1` | `file` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 50 |
| `built` | `property.landmarks` | `2026-12-14.1` | `file` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 50 |
| `built` | `infrastructure.roads` | `2026-12-14.1` | `reference` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 50 |
| `built` | `environment.canopy` | `2026-12-14.1` | `reference` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 50 |
| `chart` | `imagery.satellite` | `2026-12-14.1` | `service` | `approved` | `approved-public` | PierKeeper Platform Maintainer | 56 |
| `chart` | `chart.archive` | `2026-12-14.1` | `metadata` | `candidate` | `candidate-public-metadata-only` | PierKeeper Platform Maintainer | 56 |
| `embeds` | `water.station-pvhm3` | `2026-12-14.1` | `file` | `approved` | `approved-public` | Harbormaster Tools Maintainer | 70 |
| `embeds` | `views.waterfront` | `2026-12-14.1` | `reference` | `approved` | `approved-public` | Harbormaster Tools Maintainer | 70 |
| `embeds` | `views.harbor` | `2026-12-14.1` | `file` | `approved` | `approved-public` | Harbormaster Tools Maintainer | 70 |
| `flood` | `terrain.topobathy` | `2026-12-14.1` | `file` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 52 |
| `flood` | `coast.structures` | `2026-12-14.1` | `file` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 52 |
| `flood` | `property.buildings` | `2026-12-14.1` | `file` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 52 |
| `flood` | `infrastructure.roads` | `2026-12-14.1` | `reference` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 52 |
| `flood` | `flood.reach` | `2026-12-14.1` | `file` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 52 |
| `flood` | `flood.scenarios` | `2026-12-14.1` | `file` | `approved` | `approved-public-synthetic` | MacMillan Digital Twin Maintainer | 52 |
| `flood` | `flood.exposure` | `2026-12-14.1` | `file` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 52 |
| `flood` | `flood.reference` | `2026-12-14.1` | `reference` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 52 |
| `habitat` | `coast.habitat` | `2026-12-14.1` | `reference` | `approved` | `approved-public` | Town GIS & Conservation Steward | 51 |
| `habitat` | `coast.eelgrass-survey` | `2026-12-14.1` | `metadata` | `candidate` | `candidate-restricted-metadata-only` | Town GIS & Conservation Steward | 51 |
| `habitat` | `boundaries.reference` | `2026-12-14.1` | `reference` | `approved` | `approved-public` | Town GIS & Conservation Steward | 51 |
| `habitat` | `chart.archive` | `2026-12-14.1` | `metadata` | `candidate` | `candidate-public-metadata-only` | Town GIS & Conservation Steward | 51 |
| `inventory` | `harbor.mooring-evidence` | `2026-12-14.1` | `file` | `approved` | `approved-public-synthetic` | PierKeeper Platform & Harbormaster Steward | 65 |
| `inventory` | `harbor.field-design` | `2026-12-14.1` | `file` | `approved` | `approved-public-synthetic` | PierKeeper Platform & Harbormaster Steward | 65 |
| `inventory` | `infrastructure.asset-registry` | `2026-12-14.1` | `metadata` | `candidate` | `candidate-restricted-metadata-only` | PierKeeper Platform & Harbormaster Steward | 65 |
| `inventory` | `basemap.street` | `2026-12-14.1` | `service` | `approved` | `approved-reference-only` | PierKeeper Platform & Harbormaster Steward | 65 |
| `inventory` | `basemap.nautical` | `2026-12-14.1` | `reference` | `approved` | `approved-public` | PierKeeper Platform & Harbormaster Steward | 65 |
| `inventory` | `boundaries.municipal` | `2026-12-14.1` | `reference` | `approved` | `approved-public` | PierKeeper Platform & Harbormaster Steward | 65 |
| `inventory` | `municipality.public-facts` | `2026-12-14.1` | `file` | `approved` | `approved-public-synthetic` | PierKeeper Platform & Harbormaster Steward | 65 |
| `inventory` | `survey.layer-contract` | `2026-12-14.1` | `file` | `approved` | `approved-public-synthetic` | PierKeeper Platform & Harbormaster Steward | 65 |
| `inventory` | `survey.depth-tile` | `2026-12-14.1` | `file` | `approved` | `approved-public-synthetic` | PierKeeper Platform & Harbormaster Steward | 65 |
| `lex` | `law.source-editions` | `2026-12-14.1` | `file` | `approved` | `approved-public` | Civic Code Research Maintainer | 43 |
| `lex` | `law.bylaws-general` | `2026-12-14.1` | `reference` | `approved` | `approved-reference-only` | Civic Code Research Maintainer | 43 |
| `lex` | `law.bylaws-zoning` | `2026-12-14.1` | `reference` | `approved` | `approved-reference-only` | Civic Code Research Maintainer | 43 |
| `lex` | `law.regs-harbor` | `2026-12-14.1` | `reference` | `approved` | `approved-reference-only` | Civic Code Research Maintainer | 43 |
| `lex` | `law.regs-parking` | `2026-12-14.1` | `reference` | `approved` | `approved-reference-only` | Civic Code Research Maintainer | 43 |
| `marine` | `terrain.topobathy` | `2026-12-14.1` | `file` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 53 |
| `marine` | `coast.structures` | `2026-12-14.1` | `file` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 53 |
| `marine` | `property.landmarks` | `2026-12-14.1` | `file` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 53 |
| `marine` | `terrain.bathymetry-survey` | `2026-12-14.1` | `metadata` | `candidate` | `candidate-restricted-metadata-only` | MacMillan Digital Twin Maintainer | 53 |
| `marine` | `coast.eelgrass-survey` | `2026-12-14.1` | `metadata` | `candidate` | `candidate-restricted-metadata-only` | MacMillan Digital Twin Maintainer | 53 |
| `marine` | `infrastructure.pier` | `2026-12-14.1` | `file` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 53 |
| `marine` | `water.observed` | `2026-12-14.1` | `service` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 53 |
| `marine` | `water.astronomical` | `2026-12-14.1` | `service` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 53 |
| `marine` | `water.station-pvhm3` | `2026-12-14.1` | `file` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 53 |
| `marine` | `marine.harbor-depth` | `2026-12-14.1` | `reference` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 53 |
| `marine` | `marine.navigation` | `2026-12-14.1` | `file` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 53 |
| `marine` | `coast.eelgrass-state` | `2026-12-14.1` | `service` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 53 |
| `pack` | `imagery.satellite` | `2026-12-14.1` | `service` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 66 |
| `pack` | `imagery.aerial` | `2026-12-14.1` | `reference` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 66 |
| `pack` | `terrain.elevation` | `2026-12-14.1` | `reference` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 66 |
| `pack` | `terrain.topobathy` | `2026-12-14.1` | `file` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 66 |
| `pack` | `coast.structures` | `2026-12-14.1` | `file` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 66 |
| `pack` | `property.buildings` | `2026-12-14.1` | `file` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 66 |
| `pack` | `property.landmarks` | `2026-12-14.1` | `file` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 66 |
| `pack` | `infrastructure.roads` | `2026-12-14.1` | `reference` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 66 |
| `pack` | `environment.canopy` | `2026-12-14.1` | `reference` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 66 |
| `pack` | `flood.reach` | `2026-12-14.1` | `file` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 66 |
| `pack` | `flood.scenarios` | `2026-12-14.1` | `file` | `approved` | `approved-public-synthetic` | MacMillan Digital Twin Maintainer | 66 |
| `pack` | `flood.exposure` | `2026-12-14.1` | `file` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 66 |
| `pack` | `flood.reference` | `2026-12-14.1` | `reference` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 66 |
| `pack` | `marine.harbor-depth` | `2026-12-14.1` | `reference` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 66 |
| `pack` | `marine.navigation` | `2026-12-14.1` | `file` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 66 |
| `pack` | `coast.eelgrass-state` | `2026-12-14.1` | `service` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 66 |
| `pack` | `weather.current` | `2026-12-14.1` | `metadata` | `candidate` | `candidate-reference-only-metadata-only` | MacMillan Digital Twin Maintainer | 66 |
| `pack` | `coast.shoreline` | `2026-12-14.1` | `file` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 66 |
| `pack` | `harbor.replay` | `2026-12-14.1` | `file` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 66 |
| `pack` | `infrastructure.pier` | `2026-12-14.1` | `file` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 66 |
| `pack` | `infrastructure.asset-registry` | `2026-12-14.1` | `metadata` | `candidate` | `candidate-restricted-metadata-only` | MacMillan Digital Twin Maintainer | 66 |
| `pack` | `operations.asset-status` | `2026-12-14.1` | `metadata` | `candidate` | `candidate-restricted-metadata-only` | MacMillan Digital Twin Maintainer | 66 |
| `parcels` | `property.parcels` | `2026-12-14.1` | `file` | `approved` | `approved-public` | Town GIS Steward | 45 |
| `parcels` | `property.assessments` | `2026-12-14.1` | `file` | `approved` | `approved-public` | Town GIS Steward | 45 |
| `parcels` | `property.addresses` | `2026-12-14.1` | `file` | `approved` | `approved-public` | Town GIS Steward | 45 |
| `parcels` | `property.parcel-exports` | `2026-12-14.1` | `metadata` | `candidate` | `candidate-restricted-metadata-only` | Town GIS Steward | 45 |
| `parcels` | `property.structures-2025` | `2026-12-14.1` | `metadata` | `excluded` | `excluded-quarantined` | Town GIS Steward | 45 |
| `permits` | `boundaries.municipal` | `2026-12-14.1` | `reference` | `approved` | `approved-public` | PierKeeper Platform & Harbormaster Steward | 67 |
| `permits` | `municipality.public-facts` | `2026-12-14.1` | `file` | `approved` | `approved-public-synthetic` | PierKeeper Platform & Harbormaster Steward | 67 |
| `permits` | `harbor.places` | `2026-12-14.1` | `file` | `approved` | `approved-public-synthetic` | PierKeeper Platform & Harbormaster Steward | 67 |
| `permits` | `harbor.asset-types` | `2026-12-14.1` | `file` | `approved` | `approved-public-synthetic` | PierKeeper Platform & Harbormaster Steward | 67 |
| `pier` | `harbor.reconstruction` | `2026-12-14.1` | `file` | `approved` | `approved-public` | Harbormaster & Pier Engineering Steward | 62 |
| `pier` | `harbor.float-layout` | `2026-12-14.1` | `file` | `approved` | `approved-public` | Harbormaster & Pier Engineering Steward | 62 |
| `qgis` | `terrain.bathymetry-edited` | `2026-12-14.1` | `metadata` | `candidate` | `candidate-restricted-metadata-only` | Town GIS Steward | 60 |
| `qgis` | `survey.sidescan` | `2026-12-14.1` | `metadata` | `candidate` | `candidate-restricted-metadata-only` | Town GIS Steward | 60 |
| `qgis` | `survey.targets` | `2026-12-14.1` | `metadata` | `candidate` | `candidate-restricted-metadata-only` | Town GIS Steward | 60 |
| `qgis` | `coast.eelgrass-survey` | `2026-12-14.1` | `metadata` | `candidate` | `candidate-restricted-metadata-only` | Town GIS Steward | 60 |
| `qgis` | `coast.habitat` | `2026-12-14.1` | `reference` | `approved` | `approved-public` | Town GIS Steward | 60 |
| `qgis` | `boundaries.reference` | `2026-12-14.1` | `reference` | `approved` | `approved-public` | Town GIS Steward | 60 |
| `qgis` | `chart.archive` | `2026-12-14.1` | `metadata` | `candidate` | `candidate-public-metadata-only` | Town GIS Steward | 60 |
| `qgis` | `harbor.mooring-evidence` | `2026-12-14.1` | `file` | `approved` | `approved-public-synthetic` | Town GIS Steward | 60 |
| `qgis` | `harbor.field-design` | `2026-12-14.1` | `file` | `approved` | `approved-public-synthetic` | Town GIS Steward | 60 |
| `qgis` | `harbor.reconstruction` | `2026-12-14.1` | `file` | `approved` | `approved-public` | Town GIS Steward | 60 |
| `qgis` | `harbor.float-layout` | `2026-12-14.1` | `file` | `approved` | `approved-public` | Town GIS Steward | 60 |
| `qgis` | `imagery.aerial` | `2026-12-14.1` | `reference` | `approved` | `approved-public` | Town GIS Steward | 60 |
| `qgis` | `imagery.satellite` | `2026-12-14.1` | `service` | `approved` | `approved-public` | Town GIS Steward | 60 |
| `relay` | `infrastructure.asset-registry` | `2026-12-14.1` | `metadata` | `candidate` | `candidate-restricted-metadata-only` | Harbormaster & Pier Ops Steward | 64 |
| `replay` | `water.astronomical` | `2026-12-14.1` | `service` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 58 |
| `replay` | `wind.observed` | `2026-12-14.1` | `service` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 58 |
| `sonar` | `survey.harbor-delivery` | `2026-12-14.1` | `metadata` | `candidate` | `candidate-restricted-metadata-only` | Harbormaster & GIS Steward | 49 |
| `sonar` | `survey.sidescan` | `2026-12-14.1` | `metadata` | `candidate` | `candidate-restricted-metadata-only` | Harbormaster & GIS Steward | 49 |
| `sonar` | `survey.targets` | `2026-12-14.1` | `metadata` | `candidate` | `candidate-restricted-metadata-only` | Harbormaster & GIS Steward | 49 |
| `surveys` | `terrain.bathymetry-survey` | `2026-12-14.1` | `metadata` | `candidate` | `candidate-restricted-metadata-only` | PierKeeper Platform Maintainer | 63 |
| `surveys` | `survey.sidescan` | `2026-12-14.1` | `metadata` | `candidate` | `candidate-restricted-metadata-only` | PierKeeper Platform Maintainer | 63 |
| `surveys` | `basemap.street` | `2026-12-14.1` | `service` | `approved` | `approved-reference-only` | PierKeeper Platform Maintainer | 63 |
| `surveys` | `basemap.nautical` | `2026-12-14.1` | `reference` | `approved` | `approved-public` | PierKeeper Platform Maintainer | 63 |
| `terrain` | `terrain.elevation` | `2026-12-14.1` | `reference` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 48 |
| `terrain` | `terrain.topobathy` | `2026-12-14.1` | `file` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 48 |
| `terrain` | `coast.structures` | `2026-12-14.1` | `file` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 48 |
| `terrain` | `imagery.aerial` | `2026-12-14.1` | `reference` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 48 |
| `terrain` | `terrain.bathymetry-survey` | `2026-12-14.1` | `metadata` | `candidate` | `candidate-restricted-metadata-only` | MacMillan Digital Twin Maintainer | 48 |
| `towns` | `boundaries.reference` | `2026-12-14.1` | `reference` | `approved` | `approved-public` | PierKeeper Platform Maintainer | 61 |
| `towns` | `basemap.street` | `2026-12-14.1` | `service` | `approved` | `approved-reference-only` | PierKeeper Platform Maintainer | 61 |
| `towns` | `basemap.nautical` | `2026-12-14.1` | `reference` | `approved` | `approved-public` | PierKeeper Platform Maintainer | 61 |
| `water` | `water.observed` | `2026-12-14.1` | `service` | `approved` | `approved-public` | Harbormaster Tools Maintainer | 39 |
| `water` | `water.forecast` | `2026-12-14.1` | `service` | `approved` | `approved-public` | Harbormaster Tools Maintainer | 39 |
| `water` | `water.astronomical` | `2026-12-14.1` | `service` | `approved` | `approved-public` | Harbormaster Tools Maintainer | 39 |
| `water` | `water.station-pvhm3` | `2026-12-14.1` | `file` | `approved` | `approved-public` | Harbormaster Tools Maintainer | 39 |
| `weather` | `water.observed` | `2026-12-14.1` | `service` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 55 |
| `weather` | `water.forecast` | `2026-12-14.1` | `service` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 55 |
| `weather` | `water.astronomical` | `2026-12-14.1` | `service` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 55 |
| `weather` | `water.station-pvhm3` | `2026-12-14.1` | `file` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 55 |
| `wind` | `property.buildings` | `2026-12-14.1` | `file` | `approved` | `approved-public` | Harbormaster Tools Maintainer | 40 |
| `wind` | `infrastructure.roads` | `2026-12-14.1` | `reference` | `approved` | `approved-public` | Harbormaster Tools Maintainer | 40 |
| `wind` | `flood.reach` | `2026-12-14.1` | `file` | `approved` | `approved-public` | Harbormaster Tools Maintainer | 40 |
| `wind` | `demo.wind-field` | `2026-12-14.1` | `file` | `approved` | `approved-public-synthetic` | Harbormaster Tools Maintainer | 40 |
| `wind` | `demo.tide-surge` | `2026-12-14.1` | `file` | `approved` | `approved-public-synthetic` | Harbormaster Tools Maintainer | 40 |
| `wind` | `demo.extra-water` | `2026-12-14.1` | `file` | `approved` | `approved-public-synthetic` | Harbormaster Tools Maintainer | 40 |
| `world` | `imagery.satellite` | `2026-12-14.1` | `service` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 46 |
| `world` | `imagery.aerial` | `2026-12-14.1` | `reference` | `approved` | `approved-public` | MacMillan Digital Twin Maintainer | 46 |
