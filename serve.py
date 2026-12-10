"""Production entry point: the waitress WSGI server (multi-threaded, works on Linux, macOS and Windows).

    python serve.py

Use this instead of run.py anywhere real people log in. run.py is the local demo launcher: Flask's development
server, one request at a time, Simulation Lab on. This file refuses to start with settings that are unsafe for a
shared deployment (see preflight()). HTTPS is terminated by a reverse proxy in front of it: see docs/DEPLOY.md.
"""
import os
import sys

from app import config


def preflight(env=os.environ) -> tuple[list[str], list[str]]:
    """(errors, warnings). Errors stop the server; warnings are printed."""
    errors, warnings = [], []
    if env.get("FU_SIMULATION_LAB", "0") == "1":
        errors.append("FU_SIMULATION_LAB=1: the Simulation Lab writes synthetic data into the live database. Unset it.")
    if env.get("FU_COOKIE_SECURE", "0") != "1":
        if env.get("FU_ALLOW_HTTP", "0") == "1":
            warnings.append("FU_COOKIE_SECURE is off (FU_ALLOW_HTTP=1): session cookies travel without HTTPS. Testing only.")
        else:
            errors.append("FU_COOKIE_SECURE is not 1: serve over HTTPS and set FU_COOKIE_SECURE=1 "
                          "(or FU_ALLOW_HTTP=1 for a throwaway test on a trusted network).")
    host = env.get("FU_HOST", "127.0.0.1")
    if host not in ("127.0.0.1", "::1", "localhost") and env.get("FU_PROXY_HOPS", "0") != "0":
        warnings.append(f"FU_HOST={host} with FU_PROXY_HOPS set: clients that reach the app directly can forge X-Forwarded-For. "
                        "Bind to 127.0.0.1 behind the proxy, or firewall the port.")
    if host not in ("127.0.0.1", "::1", "localhost") and env.get("FU_PROXY_HOPS", "0") == "0":
        warnings.append(f"FU_HOST={host}: the app is reachable directly, without the HTTPS proxy.")
    domain = env.get("FU_COMPANY_DOMAIN", "")
    if not domain:
        warnings.append("FU_COMPANY_DOMAIN is not set: every employee reply will be rejected (authentication check fails closed).")
    elif domain.endswith(".test"):
        warnings.append(f"FU_COMPANY_DOMAIN={domain} is the synthetic demo domain.")
    if not env.get("FU_DB"):
        warnings.append(f"FU_DB is not set: using {config.DB_PATH}")
    return errors, warnings


def main():
    errors, warnings = preflight()
    for w in warnings:
        print("WARNING:", w, file=sys.stderr)
    if errors:
        for e in errors:
            print("ERROR:", e, file=sys.stderr)
        print("Not starting. See docs/DEPLOY.md.", file=sys.stderr)
        sys.exit(1)
    from waitress import serve
    from app.web import create_app
    app = create_app(simulation_lab=False)
    host, port = os.environ.get("FU_HOST", "127.0.0.1"), int(os.environ.get("FU_PORT", "5055"))
    threads = int(os.environ.get("FU_THREADS", "8"))
    print(f"Follow-up Monitor on http://{host}:{port} (waitress, {threads} threads, proxy hops {app.config['PROXY_HOPS']})", file=sys.stderr)
    serve(app, host=host, port=port, threads=threads, ident="followup",
          # waitress would otherwise DELETE X-Forwarded-* (its default) before Flask's ProxyFix, controlled by FU_PROXY_HOPS,
          # reads them. Without FU_PROXY_HOPS the headers are ignored anyway.
          trusted_proxy=None, clear_untrusted_proxy_headers=False)


if __name__ == "__main__":
    main()
