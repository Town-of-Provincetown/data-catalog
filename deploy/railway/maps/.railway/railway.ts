import { bucket, defineRailway, group, preserve, project, service } from "railway/iac";

// Partial scope ensures applying map storage/delivery resources never removes
// catalog-candidates or scheduled forecast services managed in project "data-catalog".
export const partial = "maps";

export default defineRailway((ctx) => {
  const prod = ctx.isEnvironment("production");

  const mapCandidates = bucket("map-candidates", {
    region: "iad",
    expiryRules: [
      { prefix: "builds/", days: 14 },
      { prefix: "tmp/", days: 3 },
    ],
  });

  const mapPublished = bucket("map-published", {
    region: "iad",
  });

  const mapRestricted = bucket("map-restricted", {
    region: "iad",
  });

  // Delivery service receives ONLY map-published read-only credentials.
  // map-candidates and map-restricted are intentionally never referenced here.
  const mapsDelivery = service("maps-delivery", {
    build: {
      buildEnvironment: "V3",
      builder: "DOCKERFILE",
      dockerfilePath: "deploy/railway/maps/Dockerfile",
    },
    start: "python -B -m maps.server",
    replicas: prod ? { "us-east4-eqdc4a": 1 } : 1,
    deploy: {
      healthcheckPath: "/healthz",
      healthcheckTimeout: 10,
      restartPolicyType: "ON_FAILURE",
      restartPolicyMaxRetries: 3,
    },
    env: {
      MAPS_ENV: ctx.environment,
      MAPS_PUBLISHED_ENDPOINT: "${{map-published.ENDPOINT}}",
      MAPS_PUBLISHED_BUCKET: "${{map-published.BUCKET}}",
      MAPS_PUBLISHED_REGION: "${{map-published.REGION}}",
      MAPS_PUBLISHED_ACCESS_KEY_ID: "${{map-published.READ_ONLY_ACCESS_KEY_ID}}",
      MAPS_PUBLISHED_SECRET_ACCESS_KEY: "${{map-published.READ_ONLY_SECRET_ACCESS_KEY}}",
      MAPS_S3_ADDRESSING_STYLE: "virtual",
      // Only the catalog's own pages, local development and PierKeeper. Remove the
      // pr-862 preview site when that pull request closes.
      MAPS_ALLOWED_ORIGINS: [
        "https://town-of-provincetown.github.io",
        "http://127.0.0.1:*",
        "http://localhost:*",
        "https://pierkeeper.com",
        "https://staging.pierkeeper.com",
        "https://dev.pierkeeper.com",
        "https://web-pierkeeper-pr-862.up.railway.app",
      ].join(","),
      MAPS_PUBLIC_BASE_URL: preserve(),
      MAPS_SOCKET_TIMEOUT_SECONDS: "30.0",
    },
  });

  const PIPELINE_WATCH_PATTERNS = [
    "maps/__init__.py",
    "maps/manifest.py",
    "maps/validate.py",
    "maps/schema/**",
    "maps/storage/**",
    "maps/server/**",
    "maps/pipeline/**",
    "products/*/records/**",
    "schemas/v1/**",
    "releases/v1/index.json",
    "deploy/railway/maps/Dockerfile.pipeline",
    "deploy/railway/maps/requirements.pipeline.txt",
  ];

  // Isolated scheduled/manual map builder and publisher (#192).
  // Holds ONLY map-candidates R/W and map-published R/W; zero map-restricted or Railway account API credentials.
  const mapsBuilder = service("maps-builder", {
    build: {
      buildEnvironment: "V3",
      builder: "DOCKERFILE",
      dockerfilePath: "deploy/railway/maps/Dockerfile.pipeline",
      watchPatterns: PIPELINE_WATCH_PATTERNS,
    },
    start: "timeout --kill-after=30s 25m python -B -m maps.pipeline worker build",
    replicas: prod ? { "us-east4-eqdc4a": 1 } : 1,
    deploy: {
      cronSchedule: "15 4 * * *",
      restartPolicyType: "NEVER",
    },
    env: {
      MAPS_ENV: ctx.environment,
      MAPS_STORAGE_BACKEND: "s3",
      MAPS_S3_ADDRESSING_STYLE: "virtual",
      MAPS_S3_UPLOAD_TIMEOUT_SECONDS: "300",
      MAPS_S3_READ_TIMEOUT_SECONDS: "60",
      MAPS_RETAIN_EDITIONS: "3",
      MAPS_PUBLIC_BASE_URL: preserve(),
      MAPS_ALERT_WEBHOOK_URL: preserve(),
      MAPS_CANDIDATES_ENDPOINT: "${{map-candidates.ENDPOINT}}",
      MAPS_CANDIDATES_BUCKET: "${{map-candidates.BUCKET}}",
      MAPS_CANDIDATES_REGION: "${{map-candidates.REGION}}",
      MAPS_CANDIDATES_ACCESS_KEY_ID: "${{map-candidates.ACCESS_KEY_ID}}",
      MAPS_CANDIDATES_SECRET_ACCESS_KEY: "${{map-candidates.SECRET_ACCESS_KEY}}",
      MAPS_PUBLISHED_ENDPOINT: "${{map-published.ENDPOINT}}",
      MAPS_PUBLISHED_BUCKET: "${{map-published.BUCKET}}",
      MAPS_PUBLISHED_REGION: "${{map-published.REGION}}",
      MAPS_PUBLISHED_ACCESS_KEY_ID: "${{map-published.ACCESS_KEY_ID}}",
      MAPS_PUBLISHED_SECRET_ACCESS_KEY: "${{map-published.SECRET_ACCESS_KEY}}",
    },
  });

  // Read-only delivery & manifest health, metrics, cost, and alert monitor (#192).
  // Holds ONLY map-published read-only credentials; zero write keys, zero map-candidates, zero map-restricted.
  const mapsMonitor = service("maps-monitor", {
    build: {
      buildEnvironment: "V3",
      builder: "DOCKERFILE",
      dockerfilePath: "deploy/railway/maps/Dockerfile.pipeline",
      watchPatterns: PIPELINE_WATCH_PATTERNS,
    },
    start: "timeout --kill-after=30s 5m python -B -m maps.pipeline worker monitor",
    replicas: prod ? { "us-east4-eqdc4a": 1 } : 1,
    deploy: {
      cronSchedule: "10,40 * * * *",
      restartPolicyType: "NEVER",
    },
    env: {
      MAPS_ENV: ctx.environment,
      MAPS_STORAGE_BACKEND: "s3",
      MAPS_S3_ADDRESSING_STYLE: "virtual",
      MAPS_S3_READ_TIMEOUT_SECONDS: "60",
      MAPS_PUBLIC_BASE_URL: preserve(),
      MAPS_ALERT_WEBHOOK_URL: preserve(),
      MAPS_PUBLISHED_ENDPOINT: "${{map-published.ENDPOINT}}",
      MAPS_PUBLISHED_BUCKET: "${{map-published.BUCKET}}",
      MAPS_PUBLISHED_REGION: "${{map-published.REGION}}",
      MAPS_PUBLISHED_ACCESS_KEY_ID: "${{map-published.READ_ONLY_ACCESS_KEY_ID}}",
      MAPS_PUBLISHED_SECRET_ACCESS_KEY: "${{map-published.READ_ONLY_SECRET_ACCESS_KEY}}",
    },
  });

  const mapStorage = group("Map Storage", [mapCandidates, mapPublished, mapRestricted]);
  const mapDelivery = group("Map Delivery", [mapsDelivery]);
  const mapAutomation = group("Map Automation", [mapsBuilder, mapsMonitor]);

  return project("data-catalog", {
    variables: { managed: true },
    resources: [mapStorage, mapDelivery, mapAutomation],
  });
});
