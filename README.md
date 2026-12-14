# obsforge

ObsForge: a metadata enrichment service for Rubin Observatory observations
Learn more at https://obsforge.lsst.io

obsforge is developed with [FastAPI](https://fastapi.tiangolo.com) and [Safir](https://safir.lsst.io).

## Local Postgres and Redis

ObsForge local development uses Docker Compose for stateful services only. Run
the FastAPI app and arq worker on the host so that reloads and debugging stay
simple.

Start Postgres and Redis from this directory:

```sh
docker compose up -d postgres redis
```

Configure the host shell that will run ObsForge:

```sh
export OBSFORGE_DATABASE_URL=postgresql://obsforge@localhost/obsdb
export OBSFORGE_DATABASE_PASSWORD=INSECURE-PASSWORD
export OBSFORGE_ARQ_MODE=production
export OBSFORGE_ARQ_QUEUE_URL=redis://localhost:6379/0
export OBSFORGE_ALEMBIC_CONFIG_PATH=./alembic.ini
```

The FastAPI app can register jobs with only Postgres and Redis configured. To
run the worker and populate ObsCore, Visit, and VisitDetector rows, also
configure the Prompt Butler repository and the ObsCore exporter config:

```sh
export OBSFORGE_BUTLER_LABEL=prompt
export OBSFORGE_BUTLER_REPOSITORY=/path/to/prompt/butler
export OBSFORGE_OBSCORE_CONFIG=/path/to/prompt.yaml
```

The worker accepts three optional Butler dataset type settings.

| Environment variable | Default | What it selects |
| --- | --- | --- |
| `OBSFORGE_OBSCORE_DATASET_TYPE` | `preliminary_visit_image` | The image dataset type passed to the ObsCore exporter. The exporter configuration must define that type, and the registration must include at least one matching UUID. |
| `OBSFORGE_VISIT_DATASET_TYPE` | `visit_table` | The Butler table that supplies Visit metadata. The registration must include exactly one matching UUID. |
| `OBSFORGE_VISIT_DETECTOR_DATASET_TYPE` | `visit_detector_table` | The Butler table that supplies per-detector metadata for the visit. The registration must include exactly one matching UUID. |

The worker uses a remote Butler and requires a service token:

```sh
export OBSFORGE_BUTLER_ACCESS_TOKEN=...
```

To enable debug-level application logs, also set:

```sh
export OBSFORGE_LOG_LEVEL=DEBUG
```

Initialize the database and start the development server:

```sh
uv run obsforge init --reset
uv run uvicorn obsforge.main:app --reload
```

When testing queued enrichment, start the arq worker in a second shell with
the same environment:

```sh
uv run arq obsforge.worker.main.WorkerSettings
```

Exercise the local API from another shell:

```sh
BASE=http://127.0.0.1:8000/obsforge

curl -sS "$BASE/" | jq .

PAYLOAD='{
  "instrument": "LSSTCam",
  "day_obs": 20260327,
  "visit": 20260327123456,
  "datasets": [
    {
      "dataset_type": "preliminary_visit_image",
      "id": "019ba0a6-0173-765f-bf27-56884ff9342a"
    },
    {
      "dataset_type": "visit_table",
      "id": "01a1b340-154e-7fce-b26c-b671f660788f"
    },
    {
      "dataset_type": "visit_detector_table",
      "id": "01a1b340-154e-7fce-b26c-b671f6607890"
    }
  ],
  "timespan": {
    "begin": "2026-03-27T08:15:10Z",
    "end": "2026-03-27T08:15:45Z"
  }
}'

RESPONSE=$(
  curl -sS \
    -H "Content-Type: application/json" \
    -d "$PAYLOAD" \
    "$BASE/register"
)

echo "$RESPONSE" | jq .

JOB_ID=$(echo "$RESPONSE" | jq -r '.id')

curl -sS "$BASE/jobs/$JOB_ID" | jq .
```

The `datasets` entries are persisted in the job's `registration_payload`.
During enrichment, the worker selects entries whose `dataset_type` matches
`OBSFORGE_OBSCORE_DATASET_TYPE` (default `preliminary_visit_image`). At least
one matching entry is required. The worker uses the selected UUIDs and the
registered instrument and visit to constrain `lsst.dax.obscore` and upserts the
returned ObsCore records into ObsDB. The same registration must contain
exactly one UUID for each of the configured Visit and VisitDetector dataset
types. The example uses `visit_table` and `visit_detector_table`. If you
override any dataset type, use the configured name in the corresponding
`dataset_type` entry. Queued jobs use the worker's settings when they run,
so their saved payloads must also match those names.

The worker loads those Astropy tables by UUID, selects rows matching the
registered `visit`, and upserts the Visit and VisitDetector records.

The worker verifies the instrument on both Butler dataset references and
stores it in both tables. Join `visit` to `visitdetector` on both
`instrument` and `visitid`.

```sql
SELECT v.visitid, vd.detectorid
FROM visit AS v
JOIN visitdetector AS vd
    ON vd.instrument = v.instrument AND vd.visitid = v.visitid;
```

The worker links each exported ObsCore row to the verified Visit. The new
columns are null for existing ObsCore rows until enrichment writes them. Apply
the ObsCore Visit link migration before deploying the updated worker.

```sql
SELECT o.obs_id, v.visitid, v.skyrotation
FROM ivoa.obscore AS o
JOIN visit AS v USING (instrument, visitid);
```

To retry a job in `ERROR`, update `PAYLOAD` with the full registration
for the same `instrument` and `visit`. For `MissingObsCoreDatasetError`,
include at least one dataset of the configured ObsCore type. For
`ButlerDatasetCardinalityError`, include exactly one UUID for each dataset
type configured by `OBSFORGE_VISIT_DATASET_TYPE` and
`OBSFORGE_VISIT_DETECTOR_DATASET_TYPE`. Reposting replaces the failed
job's saved payload and queues another attempt under the same job ID.
Duplicate registrations in other phases keep the saved payload.

```sh
curl -sS \
  -H "Content-Type: application/json" \
  -d "$PAYLOAD" \
  "$BASE/register" | jq .
```

To abort an enrichment job:

```sh
curl -i -sS -X DELETE "$BASE/jobs/$JOB_ID"
```

The abort command must run while the queued arq job still exists, otherwise it returns:

```sh
{"detail":"Queued job not found"}
```

## Quix streams integration

ObsForge can run Quix Streams pipelines defined as YAML files in
`config/streams/`. It consumes Avro messages from Kafka, applies
transformations, and writes the results to Alembic-managed PostgreSQL tables.
The pipeline YAML also declares its Kafka consumer group, allowing each topic
pipeline to scale independently while its replicas share a stable group.

Install ObsForge and configure the connections:

```sh
uv sync
export OBSFORGE_KAFKA_BROKER_ADDRESS=kafka.example:9093
export OBSFORGE_KAFKA_USERNAME=obsforge
export OBSFORGE_KAFKA_PASSWORD=...
export OBSFORGE_SCHEMA_REGISTRY_URL=https://schema-registry.example
export OBSFORGE_SCHEMA_REGISTRY_TOKEN=...
obsforge process-stream \
  --stream-config-path config/streams/scheduler-observatory-state.yaml
```

Run the stream as a separate long-lived process from the API and arq worker.
See the [Quix Streams integration](docs/quix-streams-integration.md)
for schema ownership, deployment, evolution, and delivery decisions.
