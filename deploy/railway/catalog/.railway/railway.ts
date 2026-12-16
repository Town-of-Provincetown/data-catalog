import { bucket, defineRailway, project, service } from "railway/iac";

export default defineRailway(() => {
  const candidates = bucket("catalog-candidates", { region: "iad" });

  function job(name: string, cronSchedule: string, timeout: string) {
    return service(name, {
      build: {
        buildEnvironment: "V3",
        builder: "DOCKERFILE",
        dockerfilePath: "deploy/railway/catalog/Dockerfile",
      },
      start: `timeout --kill-after=30s ${timeout} python -m deploy.railway.catalog.worker ${name}`,
      replicas: { "us-east4-eqdc4a": 1 },
      deploy: { cronSchedule, restartPolicyType: "NEVER" },
      env: {
        AWS_ACCESS_KEY_ID: "${{catalog-candidates.ACCESS_KEY_ID}}",
        AWS_DEFAULT_REGION: "${{catalog-candidates.REGION}}",
        AWS_ENDPOINT_URL_S3: "${{catalog-candidates.ENDPOINT}}",
        AWS_SECRET_ACCESS_KEY: "${{catalog-candidates.SECRET_ACCESS_KEY}}",
        CATALOG_BUCKET: "${{catalog-candidates.BUCKET}}",
      },
    });
  }

  return project("data-catalog", {
    variables: { managed: true },
    resources: [
      candidates,
      job("forecast-monitor", "*/15 * * * *", "10m"),
      job("forecast-refresh", "35 * * * *", "40m"),
      job("catalog-health", "17 */6 * * *", "15m"),
    ],
  });
});
