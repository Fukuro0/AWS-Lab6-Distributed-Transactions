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

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
SERVICE_DIR="$HOME/$SERVICE"

# Install system dependencies
sudo dnf install -y python3 python3-pip

# Create service directory
mkdir -p "$SERVICE_DIR"

# Copy application files
cp "$PROJECT_DIR/$SERVICE/"*.py "$SERVICE_DIR/"
cp "$PROJECT_DIR/requirements.txt" "$SERVICE_DIR/"

# Create virtual environment
cd "$SERVICE_DIR"
python3 -m venv venv

# Install Python dependencies
source venv/bin/activate
python -m pip install -r requirements.txt

echo "Deployment completed: $SERVICE"