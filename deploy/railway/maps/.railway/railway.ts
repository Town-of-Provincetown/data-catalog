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
      MAPS_ALLOWED_ORIGINS: prod
        ? "https://town-of-provincetown.github.io"
        : "https://town-of-provincetown.github.io,http://127.0.0.1:*,http://localhost:*",
      MAPS_PUBLIC_BASE_URL: preserve(),
    },
  });

  const mapStorage = group("Map Storage", [mapCandidates, mapPublished, mapRestricted]);
  const mapDelivery = group("Map Delivery", [mapsDelivery]);

  return project("data-catalog", {
    variables: { managed: true },
    resources: [mapStorage, mapDelivery],
  });
});
