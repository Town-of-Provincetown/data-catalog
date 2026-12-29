// Discovery labels only. The catalog record retains its exact provider, rights and edition.
export const subjects = [
  [
    "weather",
    "Weather & Ocean",
    "Wind, waves and tides",
    /^(water|wind|weather)\.|^demo\.(wind-field|tide-surge|extra-water)|^harbor.replay/,
  ],
  [
    "property",
    "Land & Property",
    "Parcels, buildings and zoning",
    /^(property\.|law.bylaws-zoning|flood.exposure)/,
  ],
  [
    "harbor",
    "Harbor & Marine",
    "Moorings, piers and navigation",
    /^(harbor|marine|survey|water|projects)\.|^drawings\.(ferry-barge|macmillan)|^(coast.access|infrastructure.pier|terrain.bathymetry|basemap.nautical|chart|law.regs-harbor|views.harbor|weather.*harbor|demo.shellfish)/,
  ],
  [
    "environment",
    "Environment",
    "Wetlands, eelgrass and trees",
    /^(environment|coast)\.|shellfish/,
  ],
  [
    "climate",
    "Climate & Flooding",
    "Sea level rise and storm surge",
    /^(flood|water)\.|^(coast.structures|coast.shoreline|demo.tide|demo.extra|terrain.topobathy)/,
  ],
  [
    "infrastructure",
    "Infrastructure",
    "Roads, utilities and facilities",
    /^(infrastructure|operations|drawings)\.|coast.structures/,
  ],
  [
    "law",
    "Government & Law",
    "Bylaws, regulations and policies",
    /^(law|municipality)\.|demo.shellfish/,
  ],
  [
    "operations",
    "Town Operations",
    "Permits, bids and records",
    /^(operations|procurement|projects|views|municipality)\.|^harbor\.(permit|asset|mooring)|^demo\.(bids|workshop)/,
  ],
  [
    "maps",
    "Base Maps & Imagery",
    "Aerial photos and elevation",
    /^(basemap|boundaries|chart|imagery|terrain|survey)\./,
  ],
];
export const types = [
  [
    "Map layers",
    "M2 8L12 3L22 8L12 13ZM2 12L12 17L22 12M2 16L12 21L22 16",
    /^(basemap|boundaries|coast|property|infrastructure|marine|environment)\.|^flood.reference|^harbor\.(places|reconstruction|field|float)|^survey.targets/,
  ],
  [
    "Imagery & rasters",
    "M3 4H21V20H3ZM3 17L9 11L14 16L17 13L21 17M16 8h1v1h-1Z",
    /^(imagery|terrain|chart)\.|^survey\.(depth|sidescan|harbor)|^flood\.(reach|reference)|^marine.harbor-depth/,
  ],
  [
    "Observations",
    "M2 13H6L10 4L14 20L18 10L20 13H22",
    /^(weather\.(?!station)|water.observed|wind.observed)/,
  ],
  [
    "Forecasts",
    "M3 18L10 11L14 15L22 6M15 6H22V13",
    /^(water\.(forecast|waves|astronomical)|wind.model)/,
  ],
  [
    "Tables",
    "M3 4H21V20H3ZM3 9H21M3 14H21M10 9V20",
    /^(operations|procurement|property.assessments|flood.exposure|harbor.mooring|survey.targets|demo.bids|infrastructure.asset)/,
  ],
  [
    "Documents",
    "M5 2H14L20 8V22H5ZM14 2V8H20M9 12H16M9 16H16",
    /^law\.(?!reader|source)|^projects|^views.meeting|^survey.harbor/,
  ],
  [
    "Drawings",
    "M3 4H21V20H3ZM6 7H13V13H6ZM13 10H18M15 16H21M15 16V20",
    /^drawings\./,
  ],
  [
    "3D models",
    "M3 7L12 2L21 7V17L12 22L3 17ZM3 7L12 12L21 7M12 12V22",
    /^(property.buildings|terrain.topobathy|infrastructure.pier|environment.canopy)/,
  ],
  [
    "Simulations",
    "M5 3V21M12 3V21M19 3V21M2 8H8M9 16H15M16 10H22",
    /^(demo\.(wind|tide|extra)|flood\.(scenarios|reach)|harbor.replay)/,
  ],
  [
    "Reference data",
    "M2 4Q8 2 12 6Q16 2 22 4V20Q16 18 12 21Q8 18 2 20ZM12 6V21",
    /reference|station|contract|types|^views|^municipality|^law\.(reader|source)/,
  ],
];
export const offices = [
  [
    "National Weather Service",
    ["Water prediction (NWPS)", "Weather observations"],
  ],
  [
    "National Ocean Service",
    ["Tides & currents (CO-OPS)", "Office of Coast Survey"],
  ],
];
export const officeCodes = [
  ["NWPS", "NWS"],
  ["CO-OPS", "Coast Survey"],
];
export const services = {
  "water.observed": ["NWPS"],
  "water.forecast": ["NWPS"],
  "wind.observed": ["NWS"],
  "water.station-pvhm3": ["NWPS", "CO-OPS"],
  "water.astronomical": ["CO-OPS"],
  "harbor.replay": ["CO-OPS"],
  "chart.archive": ["Coast Survey"],
  "basemap.nautical": ["Coast Survey"],
};
export const stationIds = {
  PVHM3: ["water.observed", "water.forecast", "water.station-pvhm3"],
  8446121: ["water.station-pvhm3", "water.astronomical", "harbor.replay"],
  KPVC: ["wind.observed", "harbor.replay"],
};
export const titles = {
  "water.observed": "Observed water levels",
  "water.forecast": "Water level forecast",
  "water.station-pvhm3": "Station details & flood thresholds",
  "water.astronomical": "Tide predictions",
  "wind.observed": "Wind & weather observations",
  "water.waves": "Wave & swell forecast",
  "wind.model": "Wind & weather forecast",
  "weather.current": "Current pier conditions",
  "basemap.nautical": "New England nautical basemap",
  "chart.archive": "Historical nautical chart 13249",
  "harbor.replay": "Harbor conditions replay",
  "property.buildings": "3D building footprints",
};
const providerRules = [
  ["Federal", "NOAA", /^NOAA/],
  ["Federal", "USGS", /^U.S. Geological/],
  ["Federal", "U.S. Census Bureau", /^U\.?S\.? Census/],
  ["Federal", "NASA", /^NASA/],
  ["Federal", "FEMA", /^FEMA/],
  ["Federal", "U.S. Coast Guard", /^USCG/],
  ["Federal", "National Park Service", / & National Park Service/],
  [
    "Massachusetts",
    "MassGIS",
    /^MassGIS|^MassDOT|^Town of Provincetown GIS & MassGIS/,
  ],
  ["Massachusetts", "MassDOT", /^MassDOT/],
  ["Massachusetts", "General Court", /^Massachusetts General Court/],
  ["Massachusetts", "MassDEP", /^Massachusetts Department of Environmental/],
  [
    "Massachusetts",
    "Coastal Zone Management",
    /^Massachusetts Office of Coastal/,
  ],
  [
    "Massachusetts",
    "Division of Marine Fisheries",
    /^Massachusetts Division of Marine/,
  ],
  [
    "Municipal",
    "Town of Provincetown",
    /^Town[- ]of[- ]Provincetown|^Harbormaster staff| & Town of Provincetown/,
  ],
  [
    "Research & nonprofit",
    "Center for Coastal Studies",
    /^Center for Coastal Studies/,
  ],
  ["Research & nonprofit", "Northeast Ocean Data Portal", /^Northeast Ocean/],
  [
    "Research & nonprofit",
    "OpenStreetMap",
    /^OpenStreetMap|^MassDOT .*OpenStreetMap/,
  ],
  [
    "Research & nonprofit",
    "Iowa Environmental Mesonet",
    / and Iowa Environmental Mesonet/,
  ],
  ["Commercial", "Open-Meteo", /^Open-Meteo/],
  ["Commercial", "Esri", /^OpenStreetMap .*Esri/],
  ["Commercial", "Protomaps", / and Protomaps/],
  ["Commercial", "EOX", / & EOX/],
];
export function describe(record, health) {
  const { id, provider } = record;
  const providers = providerRules
    .filter(([, , re]) => re.test(provider))
    .map(([group, name]) => ({ group, name }));
  if (!providers.length) providers.push({ group: "Other", name: provider });
  const kinds = types.filter(([, , re]) => re.test(id)).map(([name]) => name);
  if (!kinds.length) kinds.push("Reference data");
  const subjectsForRecord = subjects
    .filter(([, , , re]) => re.test(id))
    .map(([slug]) => slug);
  const stations = Object.keys(stationIds).filter((key) =>
    stationIds[key].includes(id),
  );
  const name = titles[id] || record.title;
  const units = services[id] || [];
  const search = [
    name,
    record.title,
    id,
    record.domain,
    provider,
    ...providers.map((p) => p.name),
    ...stations,
    ...units,
    ...kinds,
    ...record.consumers,
  ]
    .join(" ")
    .toLowerCase();
  return {
    record,
    providers,
    kinds,
    subjects: subjectsForRecord,
    stations,
    name,
    units,
    search,
    health,
  };
}
