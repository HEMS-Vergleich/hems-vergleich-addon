# HEMS-Vergleich Backend

Ingest und öffentliche Auswertung für das Add-on. Region eu-central-1, ohne DynamoDB und API Gateway.

- `POST https://api.hems-vergleich.org/v1/reports` nimmt einen Report nach `schema/report.v1.schema.json` an.
- `DELETE https://api.hems-vergleich.org/v1/installations/{id}` löscht alle Daten einer Installation.
- `GET https://api.hems-vergleich.org/data/v1/{meta,overview}.json` und `/data/v1/peers/{klasse}.json` sind öffentlich.

Verstummte Installationen: Fehlen mehr als 4 Tage, rechnet die Aggregation mit der fortgeschriebenen Historie
weiter (`peers.carry_forward`). Gelöscht wird nur auf Anfrage (DELETE). Tage werden 400 Tage aufbewahrt.

Aufbau, Tests, Rollout:

    python3 -m pytest tests          # braucht moto, boto3, jsonschema
    cfn-lint infra/*.yaml
    ./deploy.sh <HostedZoneId> [AlertEmail]
