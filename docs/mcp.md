# Data Catalog for AI agents (MCP)

[town_mcp](../town_mcp/server.py) is a read-only [MCP](https://modelcontextprotocol.io/) server. Any AI agent that
accepts a remote MCP server can ask it about past conditions, current forecasts and the Town's public datasets.
Every agent then works from the same sources as the Town's own tools.

It stores nothing and needs no credentials. It reads the public observation API, the published forecasts, the
[forecast archive](forecast/history.md) and the agency services already approved in the catalog. The dataset
register comes from `products/` at the deployed revision.

## Tools

| Tool | What it answers | Reach |
| --- | --- | --- |
| `list_measurements` | Which names can I ask for, and how far back do they go? | |
| `get_history` | What was measured? Raw, hourly or daily | Harbor weather from 2026-07-15, pressure from 2026-06-07, USGS water level from 2014-12-31, NOAA gauge about 30 days |
| `get_forecast` | What do the models expect at MacMillan Pier? | About 48 hours for wind, pressure and waves. About 72 hours for water level with surge |
| `get_tides` | When are high and low tide? | Any date, without weather or surge |
| `check_past_forecast` | What did the forecast say then, and how close was it? | From 2026-12-23. Waves have no measurement to compare |
| `search_catalog` | Which datasets cover this topic? | Newest edition of every record |
| `get_dataset` | What is this dataset, and what is in its public file? | Up to 200 rows, approved public files only |

Beyond the forecast horizon the server makes no prediction. It tells the agent to work from `get_history`, say that
the result is an estimate, name the period used and give a range.

## Rules it keeps

- Measurements, forecasts and tide predictions are labeled in every answer, with source, time and unit.
- NAVD88 and MLLW water levels have separate names and are never combined.
- A restricted, candidate or reference-only record can be described. Its file cannot be read.
- An incomplete upstream answer is refused. The station export stops at 5,000 rows without a warning, so longer
  periods are read in 20-day parts.
- Archived forecast files are checked against their published SHA-256 before use.
- Repeat questions come from a short-lived cache. People who ask the same thing at the same moment share one fetch.
- Each answer is sent once, as text. The optional second copy as structured content is off, because it doubles the size.

## Heavy use

The server is public and has no sign-in, so it must survive a flood.

| Limit | Value | Setting |
| --- | --- | --- |
| Requests each minute from one visitor | 100 | `MCP_REQUESTS_PER_VISITOR` |
| Requests each minute for the whole server | 300 | `MCP_REQUESTS_PER_MINUTE` |
| Sources read at the same time | 4 | `Cache` in [web.py](../town_mcp/web.py) |
| Data kept in the cache | 16 MB pickled, about 100 MB in memory | `Cache` in [web.py](../town_mcp/web.py) |

An AI provider sends many people's questions from the same addresses, so the visitor limit is generous. A refused
request gets a 429 answer and does not count toward the server limit. A visitor is the address in `X-Real-IP`, which
Railway's edge sets itself. Another host must do the same, or a caller can invent addresses. Many addresses together
can still use up the server limit. That stops answers for a while, and nothing else.

Add a source here only after its catalog record is approved for public access. Anything that is not public needs a
sign-in design first, because this server has none.

## Run and test

```sh
python3.12 -m venv /tmp/mcp-venv
/tmp/mcp-venv/bin/pip install --only-binary=:all: -r town_mcp/requirements.txt
/tmp/mcp-venv/bin/python -B -m unittest discover -s tests/town_mcp
/tmp/mcp-venv/bin/python -m town_mcp.server   # http://localhost:8080/mcp
```

The tests run offline on synthetic answers. To host it, build
[deploy/railway/mcp/Dockerfile](../deploy/railway/mcp/Dockerfile) from the repository root. The health check is
`/healthz`. It holds no state, so rollback means redeploying the previous image.
