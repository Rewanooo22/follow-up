"""Start the local dashboard. Binds to 127.0.0.1 only. Local use, not a production server."""
import os
import sys

from app.web import create_app

if __name__ == "__main__":
    os.environ.setdefault("FU_COMPANY_DOMAIN", "acme-demo.test")  # SYNTHETIC demo domain (assumption)
    os.environ.setdefault("FU_SIMULATION_LAB", "1")  # local demo launcher only; create_app() leaves it OFF otherwise
    app = create_app()
    port = int(os.environ.get("FU_PORT", "5055"))
    print(f"Follow-up Monitor (LOCAL SIMULATION) on http://127.0.0.1:{port}", file=sys.stderr)
    app.run(host="127.0.0.1", port=port, debug=False, threaded=False)
