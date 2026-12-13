#!/bin/bash
set -e

SERVICE="${1:-}"

case "$SERVICE" in
    warehouse|bank|shop)
        ;;
    *)
        echo "Usage: $0 {warehouse|bank|shop}"
        exit 1
        ;;
esac

# Configure database connection
export DB_HOST="lab6-db.crwk844yschm.us-east-1.rds.amazonaws.com"

read -r -s -p "Enter database password: " DB_PASSWORD
echo
export DB_PASSWORD

# Disable artificial transaction delay
export DECISION_DELAY=0

# Activate virtual environment
cd "$HOME/$SERVICE"
source venv/bin/activate

# Start Flask application
echo "Starting $SERVICE..."
exec python app.py