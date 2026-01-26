#!/bin/bash

# Voice Assistant Startup Script for MiniPC

set -e

# Configuration
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$SCRIPT_DIR"
VENV_DIR="$PROJECT_DIR/.venv"
LOG_DIR="$PROJECT_DIR/logs"
DATA_DIR="$PROJECT_DIR/data"

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

# Logging function
log() {
    echo -e "${GREEN}[$(date +'%Y-%m-%d %H:%M:%S')]${NC} $1"
}

error() {
    echo -e "${RED}[ERROR]${NC} $1" >&2
}

warn() {
    echo -e "${YELLOW}[WARNING]${NC} $1"
}

info() {
    echo -e "${BLUE}[INFO]${NC} $1"
}

# Check if running as root
if [[ $EUID -eq 0 ]]; then
   error "This script should not be run as root"
   exit 1
fi

# Create necessary directories
log "Creating necessary directories..."
mkdir -p "$LOG_DIR" "$DATA_DIR"

# Check if virtual environment exists
if [ ! -d "$VENV_DIR" ]; then
    error "Virtual environment not found at $VENV_DIR"
    error "Please run 'poe install' first"
    exit 1
fi

# Check if model exists
if [ ! -f "$PROJECT_DIR/models/mistral-7b-instruct-v0.1.Q4_K_M.gguf" ]; then
    warn "LLM model not found. Downloading..."
    mkdir -p "$PROJECT_DIR/models"
    cd "$PROJECT_DIR/models"
    wget -nc https://huggingface.co/TheBloke/Mistral-7B-Instruct-v0.1-GGUF/resolve/main/mistral-7b-instruct-v0.1.Q4_K_M.gguf
    cd "$PROJECT_DIR"
fi

# Set environment variables
export ENVIRONMENT=production
export HOST=0.0.0.0
export PORT=7860
export LOG_LEVEL=info
export LIMIT_CONCURRENCY=100
export LIMIT_MAX_REQUESTS=1000
export TIMEOUT_KEEP_ALIVE=5
export BACKLOG=2048

# Activate virtual environment and start
log "Starting Voice Assistant..."
log "Service will be available at: http://0.0.0.0:7860"
log "Health check: http://0.0.0.0:7860/health"
log "Status: http://0.0.0.0:7860/status"

# Start the application
exec "$VENV_DIR/bin/python" "$PROJECT_DIR/src/main.py" 