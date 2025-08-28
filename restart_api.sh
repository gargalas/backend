#!/bin/bash
# Restart brevmd API

echo "Stopping existing API process..."
pkill -f "python.*search_api.py" 2>/dev/null || true

echo "Starting API..."
source .venv311/bin/activate
set -a
source .env
set +a

# Set a random auth secret if not already in .env
export AUTH_SECRET=${AUTH_SECRET:-"a-very-long-random-string"}

python search_api.py --port 5000

