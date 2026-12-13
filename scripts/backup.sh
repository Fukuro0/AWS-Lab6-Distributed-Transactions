#!/bin/bash
set -euo pipefail
umask 077

DB_HOST="lab6-db.crwk844yschm.us-east-1.rds.amazonaws.com"
DB_USER="admin"
BUCKET="lab6-shop-receipts-894307217785"

TIMESTAMP=$(date +%Y%m%d_%H%M%S)
BACKUP_FILE="lab6_backup_${TIMESTAMP}.sql.gz"

# Створення резервної копії баз даних
mysqldump \
    -h "$DB_HOST" \
    -u "$DB_USER" \
    -p \
    --single-transaction \
    --no-tablespaces \
    --databases shop warehouse bank \
    | gzip > "$BACKUP_FILE"

# Перевірка цілісності архіву
gzip -t "$BACKUP_FILE"

# Завантаження резервної копії до S3
aws s3 cp "$BACKUP_FILE" \
    "s3://$BUCKET/backups/$BACKUP_FILE"

echo "Backup completed: $BACKUP_FILE"
