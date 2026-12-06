
import subprocess
import sys
import os
import signal
import time
from pathlib import Path

# Paths
BACKEND_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_ROOT = BACKEND_ROOT.parent / "impressable-pwa"

processes = []

def signal_handler(sig, frame):
    print("\nShutting down services...")
    for p in processes:
        if os.name == 'nt':
            # Windows: terminate mostly works, but sometimes needs taskkill for tree
            subprocess.call(['taskkill', '/F', '/T', '/PID', str(p.pid)])
        else:
            p.terminate()
    sys.exit(0)

def main():
    signal.signal(signal.SIGINT, signal_handler)
    
    print(f"Starting Backend in {BACKEND_ROOT}...")
    # Run via python -m app.main to use the __main__ block which respects settings.bind_port
    backend_cmd = [sys.executable, "-m", "app.main"]
    backend_proc = subprocess.Popen(
        backend_cmd, 
        cwd=BACKEND_ROOT,
        env={**os.environ, "PYTHONUNBUFFERED": "1"}
    )
    processes.append(backend_proc)

    print(f"Starting Frontend in {FRONTEND_ROOT}...")
    # Use 'npm.cmd' on Windows, 'npm' on Unix
    npm_cmd = "npm.cmd" if os.name == 'nt' else "npm"
    frontend_proc = subprocess.Popen(
        [npm_cmd, "run", "dev"], 
        cwd=FRONTEND_ROOT,
        shell=False # Shell=True might be needed for npm on windows if not using .cmd
    )
    processes.append(frontend_proc)

    print("Services started. Press Ctrl+C to stop.")
    
    # Keep main thread alive
    while True:
        time.sleep(1)
        # Check if either process died
        if backend_proc.poll() is not None:
            print("Backend process exited unexpectedly.")
            signal_handler(None, None)
        if frontend_proc.poll() is not None:
            print("Frontend process exited unexpectedly.")
            signal_handler(None, None)

if __name__ == "__main__":
    main()
