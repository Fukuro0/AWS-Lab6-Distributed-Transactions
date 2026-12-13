#!/bin/bash
set -e

SERVICE="${1:-}"

case "$SERVICE" in
    warehouse) PORT=8081 ;;
    bank)      PORT=8082 ;;
    shop)      PORT=8080 ;;
    *)
        echo "Usage: $0 {warehouse|bank|shop}"
        exit 1
        ;;
esac

# Stop the service running on the specified port
if fuser -s "$PORT/tcp"; then
    fuser -k -TERM "$PORT/tcp"
    echo "Service $SERVICE stopped."
else
    echo "Service $SERVICE is not running."
fi