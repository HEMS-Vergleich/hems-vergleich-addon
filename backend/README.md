# HEMS-Vergleich Backend

Ingest und öffentliche Auswertung für das Add-on. Region eu-central-1, ohne DynamoDB und API Gateway.

- `POST https://api.hems-vergleich.org/v1/reports` nimmt einen Report nach `schema/report.v1.schema.json` an.
- `DELETE https://api.hems-vergleich.org/v1/installations/{id}` löscht alle Daten einer Installation.
- `GET https://api.hems-vergleich.org/data/v1/{meta,overview}.json` und `/data/v1/peers/{klasse}.json` sind öffentlich.

Aufbau, Tests, Rollout:

    python3 -m pytest tests          # braucht moto, boto3, jsonschema
    cfn-lint infra/*.yaml
    ./deploy.sh <HostedZoneId> [AlertEmail]
