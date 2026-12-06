#!/usr/bin/env bash
# Rollt das Backend aus. Voraussetzung: aws CLI mit Zugang zum Konto, Region eu-central-1.
# Aufruf: ./deploy.sh <HostedZoneId> [AlertEmail]
set -euo pipefail
cd "$(dirname "$0")"
ZONE="${1:?HostedZoneId fehlt}"; EMAIL="${2:-}"
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
CODE_BUCKET="hems-vergleich-artifacts-${ACCOUNT}"
./build.sh
aws s3api head-bucket --bucket "$CODE_BUCKET" 2>/dev/null || \
  aws s3api create-bucket --bucket "$CODE_BUCKET" --region eu-central-1 \
    --create-bucket-configuration LocationConstraint=eu-central-1
aws s3 cp dist/lambda.zip "s3://${CODE_BUCKET}/hems-backend/lambda.zip"

aws cloudformation deploy --region us-east-1 --stack-name hems-vergleich-api-cert \
  --template-file infra/cert.yaml --parameter-overrides HostedZoneId="$ZONE"
CERT=$(aws cloudformation describe-stacks --region us-east-1 --stack-name hems-vergleich-api-cert \
  --query "Stacks[0].Outputs[?OutputKey=='CertificateArn'].OutputValue" --output text)

# Geheimnisse (HashSecret, OriginSecret) nur bei der Erstinstallation erzeugen. Bei Updates lässt sie
# "aws cloudformation deploy" unverändert, weil die Parameter keinen Standardwert haben.
SECRETS=()
if ! aws cloudformation describe-stacks --region eu-central-1 --stack-name hems-vergleich-api >/dev/null 2>&1; then
  SECRETS=(HashSecret="$(python3 -c 'import secrets; print(secrets.token_hex(24))')"
           OriginSecret="$(python3 -c 'import secrets; print(secrets.token_hex(24))')")
fi
aws cloudformation deploy --region eu-central-1 --stack-name hems-vergleich-api \
  --template-file infra/template.yaml --capabilities CAPABILITY_IAM \
  --parameter-overrides HostedZoneId="$ZONE" CertificateArn="$CERT" CodeBucket="$CODE_BUCKET" AlertEmail="$EMAIL" "${SECRETS[@]}"
# Bei geändertem Code (gleicher Schlüssel) die Funktionen aktualisieren
for f in ingest aggregate; do
  aws lambda update-function-code --region eu-central-1 --function-name "hems-vergleich-api-$f" \
    --s3-bucket "$CODE_BUCKET" --s3-key hems-backend/lambda.zip >/dev/null
done
BUCKET=$(aws cloudformation describe-stacks --region eu-central-1 --stack-name hems-vergleich-api \
  --query "Stacks[0].Outputs[?OutputKey=='DataBucketName'].OutputValue" --output text)
aws s3 cp schema/report.v1.schema.json "s3://${BUCKET}/public/schema/report.v1.schema.json" \
  --content-type application/json --cache-control "public, max-age=300"
echo "Fertig: https://api.hems-vergleich.org/v1/reports"
