#!/bin/bash

set -eo pipefail

ensure_extensions_installed() {
    PGPASSWORD="$DB_PASSWORD" psql --host "$DB_HOST" \
        --username "$DB_USER" "$DB_NAME" -c "
    CREATE EXTENSION IF NOT EXISTS CITEXT;
    CREATE EXTENSION IF NOT EXISTS pg_trgm;
    CREATE EXTENSION IF NOT EXISTS pgrowlocks;
    "
}

# Wait for database to be available
until pg_isready --quiet --host "${CENTRAL_DB_HOST:-central-db}" --port 5432; do
    sleep 1
done

### Init, generate config, migrate db ###
echo "Stripping pm2 exec command from start-odk.sh script (last 2 lines)"
head -n -2 ./start-odk.sh > ./init-odk-db.sh
chmod +x ./init-odk-db.sh

echo "Running ODKCentral start script to init environment and migrate DB"
echo "The server will not start on this run"
./init-odk-db.sh

# NOTE we modify this to ensure ODK Central tunnel works in dev
if echo "${DOMAIN:-}" | grep -Eq 'localhost|\.local($|:)'; then
    echo "Modify local.json config to use HTTP (insecure local development)"
    jq '.default.env.domain |= sub("^https:"; "http:")' \
        /usr/odk/config/local.json > /usr/odk/config/local.json.tmp && \
        mv /usr/odk/config/local.json.tmp /usr/odk/config/local.json
else
    echo "Keeping HTTPS domain in local.json for non-local deployment domain: ${DOMAIN:-unset}"
fi

# Ensure all necessary extensions installed
# https://docs.getodk.org/central-install-digital-ocean/#using-a-custom-database-server
ensure_extensions_installed

### Create admin user ###
echo "Creating test user ${SYSADMIN_EMAIL} with password ***${SYSADMIN_PASSWD: -3}"
echo "${SYSADMIN_PASSWD}" | odk-cmd --email "${SYSADMIN_EMAIL}" user-create || true

echo "Elevating user to admin"
odk-cmd --email "${SYSADMIN_EMAIL}" user-promote || true

### Run server (hardcode WORKER_COUNT=1 for dev) ###
export WORKER_COUNT=1
echo "Starting server."
exec npx pm2-runtime ./pm2.config.js
