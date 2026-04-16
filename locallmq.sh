#!/bin/bash
# LocalLMQ — Process management script for macOS
# Usage: ./locallmq.sh {start|stop|restart|status|logs|install|uninstall}

set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PLIST_NAME="com.locallmq.server"
PLIST_SRC="$SCRIPT_DIR/$PLIST_NAME.plist"
PLIST_DST="$HOME/Library/LaunchAgents/$PLIST_NAME.plist"
LOG_DIR="$HOME/.locallmq/logs"
PID_FILE="$HOME/.locallmq/locallmq.pid"

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[0;33m'
CYAN='\033[0;36m'
NC='\033[0m'

info()  { echo -e "${CYAN}▸${NC} $1"; }
ok()    { echo -e "${GREEN}✓${NC} $1"; }
warn()  { echo -e "${YELLOW}!${NC} $1"; }
err()   { echo -e "${RED}✕${NC} $1"; }

ensure_dirs() {
    mkdir -p "$LOG_DIR"
    mkdir -p "$HOME/.locallmq"
}

# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------

cmd_install() {
    info "Installing LocalLMQ as a launchd service..."
    ensure_dirs

    if [ ! -f "$PLIST_SRC" ]; then
        err "Plist file not found: $PLIST_SRC"
        err "Run this script from the locallmq project directory."
        exit 1
    fi

    # Copy plist to LaunchAgents
    cp "$PLIST_SRC" "$PLIST_DST"

    # Replace placeholders with actual paths
    PYTHON_PATH=$(which python3)
    sed -i '' "s|__PYTHON__|$PYTHON_PATH|g" "$PLIST_DST"
    sed -i '' "s|__WORKDIR__|$SCRIPT_DIR|g" "$PLIST_DST"
    sed -i '' "s|__LOGDIR__|$LOG_DIR|g" "$PLIST_DST"
    sed -i '' "s|__HOME__|$HOME|g" "$PLIST_DST"

    ok "Installed plist to $PLIST_DST"

    # Load the service
    launchctl load "$PLIST_DST"
    ok "LocalLMQ service loaded"
    info "Service will start automatically on login"
    info "Use './locallmq.sh start' to start now"
}

cmd_uninstall() {
    info "Uninstalling LocalLMQ service..."

    if [ -f "$PLIST_DST" ]; then
        launchctl unload "$PLIST_DST" 2>/dev/null || true
        rm -f "$PLIST_DST"
        ok "Service uninstalled"
    else
        warn "Service not installed"
    fi
}

cmd_start() {
    info "Starting LocalLMQ..."

    if [ -f "$PLIST_DST" ]; then
        # launchd mode
        launchctl start "$PLIST_NAME"
        sleep 1
        if cmd_is_running; then
            ok "LocalLMQ started (launchd)"
            info "Dashboard: http://localhost:8000"
            info "Logs: $LOG_DIR/"
        else
            err "Failed to start. Check logs: $LOG_DIR/stderr.log"
            exit 1
        fi
    else
        # Manual mode (foreground)
        ensure_dirs
        info "Running in foreground (not installed as service)"
        info "Dashboard: http://localhost:8000"
        cd "$SCRIPT_DIR"
        exec python3 -m uvicorn locallmq.main:app \
            --host 0.0.0.0 --port 8000 --workers 1
    fi
}

cmd_stop() {
    info "Stopping LocalLMQ..."

    if [ -f "$PLIST_DST" ]; then
        launchctl stop "$PLIST_NAME"
        ok "LocalLMQ stopped"
    else
        # Find and kill uvicorn process
        PIDS=$(pgrep -f "uvicorn locallmq.main:app" || true)
        if [ -n "$PIDS" ]; then
            kill $PIDS
            ok "LocalLMQ stopped (PID: $PIDS)"
        else
            warn "LocalLMQ is not running"
        fi
    fi
}

cmd_restart() {
    cmd_stop
    sleep 2
    cmd_start
}

cmd_is_running() {
    pgrep -f "uvicorn locallmq.main:app" > /dev/null 2>&1
}

cmd_status() {
    echo ""
    echo -e "  ${CYAN}LocalLMQ Status${NC}"
    echo "  ─────────────────────────────────"

    # Process
    if cmd_is_running; then
        PID=$(pgrep -f "uvicorn locallmq.main:app")
        ok "  Process:  running (PID $PID)"
    else
        err "  Process:  not running"
        echo ""
        return
    fi

    # Service
    if [ -f "$PLIST_DST" ]; then
        ok "  Service:  installed (launchd)"
    else
        warn "  Service:  not installed (manual mode)"
    fi

    # Health check
    HEALTH=$(curl -s http://localhost:8000/v1/health 2>/dev/null || echo '{"status":"unreachable"}')
    STATUS=$(echo "$HEALTH" | python3 -c "import sys,json; print(json.load(sys.stdin).get('status','?'))" 2>/dev/null || echo "?")
    MEM=$(echo "$HEALTH" | python3 -c "import sys,json; print(json.load(sys.stdin).get('memory_percent','?'))" 2>/dev/null || echo "?")
    THERMAL=$(echo "$HEALTH" | python3 -c "import sys,json; print(json.load(sys.stdin).get('thermal_state','?'))" 2>/dev/null || echo "?")
    QUEUE=$(echo "$HEALTH" | python3 -c "import sys,json; print(json.load(sys.stdin).get('queue_depth','?'))" 2>/dev/null || echo "?")
    OLLAMA=$(echo "$HEALTH" | python3 -c "import sys,json; print(json.load(sys.stdin).get('ollama_connected','?'))" 2>/dev/null || echo "?")

    case $STATUS in
        healthy)  ok "  Health:   $STATUS" ;;
        degraded) warn "  Health:   $STATUS" ;;
        *)        err "  Health:   $STATUS" ;;
    esac

    echo -e "  Memory:   ${MEM}%"
    echo -e "  Thermal:  ${THERMAL}"
    echo -e "  Queue:    ${QUEUE}"
    echo -e "  Ollama:   ${OLLAMA}"
    echo -e "  Dashboard: http://localhost:8000"
    echo ""
}

cmd_logs() {
    if [ -f "$LOG_DIR/stdout.log" ]; then
        info "Showing last 50 lines (stdout + stderr)..."
        echo "── stdout ──"
        tail -30 "$LOG_DIR/stdout.log"
        echo ""
        echo "── stderr ──"
        tail -20 "$LOG_DIR/stderr.log"
    else
        warn "No log files found. Is the service installed?"
        info "For manual mode, logs appear in the terminal."
    fi
}

cmd_tail() {
    if [ -f "$LOG_DIR/stdout.log" ]; then
        info "Tailing logs (Ctrl+C to stop)..."
        tail -f "$LOG_DIR/stdout.log" "$LOG_DIR/stderr.log"
    else
        warn "No log files found."
    fi
}

# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

case "${1:-}" in
    install)    cmd_install ;;
    uninstall)  cmd_uninstall ;;
    start)      cmd_start ;;
    stop)       cmd_stop ;;
    restart)    cmd_restart ;;
    status)     cmd_status ;;
    logs)       cmd_logs ;;
    tail)       cmd_tail ;;
    *)
        echo ""
        echo -e "  ${CYAN}LocalLMQ${NC} — Process Manager"
        echo ""
        echo "  Usage: $0 <command>"
        echo ""
        echo "  Commands:"
        echo "    install     Install as launchd service (auto-start on login)"
        echo "    uninstall   Remove launchd service"
        echo "    start       Start the server"
        echo "    stop        Stop the server"
        echo "    restart     Restart the server"
        echo "    status      Show process status + health check"
        echo "    logs        Show recent log output"
        echo "    tail        Follow log output in real-time"
        echo ""
        ;;
esac
