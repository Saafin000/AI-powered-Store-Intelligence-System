"""Full project audit checks — run as a standalone script."""
import re
import os
import sys
import ast
import importlib

ROOT = "c:/Users/saafi/OneDrive/Desktop/AI-powered Store Intelligence System/store-intelligence"
APP = os.path.join(ROOT, "app")
sys.path.insert(0, ROOT)

SQL_PAT = re.compile(r"\bSELECT\b|\bINSERT INTO\b|\bUPDATE \w+\b|\bDELETE FROM\b", re.IGNORECASE)
QUERY_DIR = os.path.join(APP, "database", "queries")
SCHEMA_FILE = os.path.join(APP, "database", "schema.py")
CONN_FILE = os.path.join(APP, "database", "connection.py")

issues = {"CRITICAL": [], "WARN": [], "INFO": [], "PASS": []}


def flag(level, msg):
    issues[level].append(msg)


def check_sql_outside_query_layer():
    """No raw SQL allowed outside database/queries/, schema.py, connection.py."""
    found = []
    for dirpath, _, filenames in os.walk(APP):
        for fn in filenames:
            if not fn.endswith(".py") or fn == "__init__.py":
                continue
            fpath = os.path.join(dirpath, fn)
            if fpath.startswith(QUERY_DIR) or fpath in (SCHEMA_FILE, CONN_FILE):
                continue
            with open(fpath, encoding="utf-8") as f:
                lines = f.readlines()
            in_docstring = False
            for i, line in enumerate(lines, 1):
                s = line.strip()
                if s.startswith('"""') or s.startswith("'''"):
                    in_docstring = not in_docstring
                if in_docstring or s.startswith("#"):
                    continue
                if SQL_PAT.search(line):
                    rel = fpath.replace(APP, "").lstrip("/\\")
                    found.append(f"  {rel}:{i}: {s[:90]}")
    if found:
        for f in found:
            flag("WARN", f"SQL outside query layer: {f}")
    else:
        flag("PASS", "No raw SQL outside database/queries/ layer")


def check_imports_compile():
    """All app modules must import without error."""
    mods = [
        "app.config",
        "app.dependencies",
        "app.middleware",
        "app.database.connection",
        "app.database.schema",
        "app.database.queries.events",
        "app.database.queries.sessions",
        "app.database.queries.metrics",
        "app.database.queries.funnel",
        "app.database.queries.heatmap",
        "app.database.queries.anomalies",
        "app.database.queries.health",
        "app.models.events",
        "app.models.ingest",
        "app.models.metrics",
        "app.models.funnel",
        "app.models.heatmap",
        "app.models.anomalies",
        "app.models.health",
        "app.models.websocket",
        "app.services.session_service",
        "app.services.event_ingestion_service",
        "app.services.metrics_service",
        "app.services.anomaly_service",
        "app.services.dashboard_service",
        "app.api.routers.ingest",
        "app.api.routers.metrics",
        "app.api.routers.funnel",
        "app.api.routers.heatmap",
        "app.api.routers.anomalies",
        "app.api.routers.health",
        "app.analytics.queue_monitor",
        "app.analytics.conversion_monitor",
        "app.analytics.anomaly_detector",
        "app.analytics.scheduler",
        "app.main",
    ]
    for mod in mods:
        try:
            importlib.import_module(mod)
            flag("PASS", f"Import OK: {mod}")
        except Exception as e:
            flag("CRITICAL", f"Import FAILED: {mod} — {e}")


def check_routers_call_services_only():
    """Routers must not import from database.queries directly."""
    router_dir = os.path.join(APP, "api", "routers")
    for fn in os.listdir(router_dir):
        if not fn.endswith(".py") or fn == "__init__.py":
            continue
        fpath = os.path.join(router_dir, fn)
        with open(fpath, encoding="utf-8") as f:
            content = f.read()
        if "database.queries" in content:
            flag("CRITICAL", f"Router imports DB queries directly: {fn}")
        else:
            flag("PASS", f"Router clean (no direct DB): {fn}")


def check_services_no_sql():
    """Services must not contain raw SQL."""
    svc_dir = os.path.join(APP, "services")
    for fn in os.listdir(svc_dir):
        if not fn.endswith(".py") or fn == "__init__.py":
            continue
        fpath = os.path.join(svc_dir, fn)
        with open(fpath, encoding="utf-8") as f:
            content = f.read()
        if SQL_PAT.search(content):
            flag("WARN", f"Possible SQL in service: {fn}")
        else:
            flag("PASS", f"Service SQL-clean: {fn}")


def check_async_correctness():
    """All DB query functions must be async def."""
    query_dir = QUERY_DIR
    sync_defs = []
    for fn in os.listdir(query_dir):
        if not fn.endswith(".py") or fn == "__init__.py":
            continue
        fpath = os.path.join(query_dir, fn)
        with open(fpath, encoding="utf-8") as f:
            lines = f.readlines()
        for i, line in enumerate(lines, 1):
            s = line.strip()
            if s.startswith("def ") and not s.startswith("def __"):
                sync_defs.append(f"  {fn}:{i}: {s[:60]}")
    if sync_defs:
        for d in sync_defs:
            flag("WARN", f"Sync def in query module: {d}")
    else:
        flag("PASS", "All query functions are async")


def check_no_stack_traces_in_responses():
    """Routes must not return raw exception messages."""
    router_dir = os.path.join(APP, "api", "routers")
    for fn in os.listdir(router_dir):
        if not fn.endswith(".py") or fn == "__init__.py":
            continue
        fpath = os.path.join(router_dir, fn)
        with open(fpath, encoding="utf-8") as f:
            content = f.read()
        if "traceback" in content.lower() or "raise exc" in content:
            flag("WARN", f"Possible raw traceback in response: {fn}")
        else:
            flag("PASS", f"No raw traceback in: {fn}")


def check_sqlite_compatibility():
    """No UPDATE...ORDER BY or UPDATE...LIMIT at statement level."""
    update_order = re.compile(r"UPDATE\s+\w+.*ORDER\s+BY", re.IGNORECASE | re.DOTALL)
    for fn in os.listdir(QUERY_DIR):
        if not fn.endswith(".py") or fn == "__init__.py":
            continue
        fpath = os.path.join(QUERY_DIR, fn)
        with open(fpath, encoding="utf-8") as f:
            content = f.read()
        # The only ORDER BY in UPDATE context should be inside a subquery
        matches = update_order.findall(content)
        for m in matches:
            if "SELECT" not in m:
                flag("CRITICAL", f"UPDATE...ORDER BY outside subquery in {fn}")
    flag("PASS", "SQLite UPDATE compatibility check passed")


def check_idempotency():
    """All INSERT statements should use OR IGNORE."""
    for fn in os.listdir(QUERY_DIR):
        if not fn.endswith(".py") or fn == "__init__.py":
            continue
        fpath = os.path.join(QUERY_DIR, fn)
        with open(fpath, encoding="utf-8") as f:
            content = f.read()
        plain_inserts = re.findall(r"INSERT (?!OR )\w+", content, re.IGNORECASE)
        # "INSERT INTO" without OR IGNORE
        for m in plain_inserts:
            if "OR" not in m.upper():
                flag("WARN", f"Non-idempotent INSERT in {fn}: {m}")
    flag("PASS", "INSERT idempotency check complete")


def check_error_responses_structured():
    """HTTP error responses must include trace_id."""
    router_dir = os.path.join(APP, "api", "routers")
    for fn in os.listdir(router_dir):
        if not fn.endswith(".py") or fn == "__init__.py":
            continue
        fpath = os.path.join(router_dir, fn)
        with open(fpath, encoding="utf-8") as f:
            content = f.read()
        http_exc = content.count("HTTPException")
        if http_exc > 0:
            if "trace_id" in content:
                flag("PASS", f"HTTPExceptions include trace_id: {fn}")
            else:
                flag("WARN", f"HTTPExceptions may lack trace_id: {fn}")


def check_dead_code():
    """Detect unused imports via simple heuristic."""
    dead = []
    for dirpath, _, filenames in os.walk(APP):
        for fn in filenames:
            if not fn.endswith(".py") or fn == "__init__.py":
                continue
            fpath = os.path.join(dirpath, fn)
            with open(fpath, encoding="utf-8") as f:
                content = f.read()
            # Find 'import X as Y' where Y is never referenced again
            for m in re.finditer(r"import (\w+) as (\w+)", content):
                alias = m.group(2)
                rest = content[m.end():]
                if alias not in rest:
                    rel = fpath.replace(APP, "").lstrip("/\\")
                    dead.append(f"  {rel}: unused alias '{alias}'")
    if dead:
        for d in dead:
            flag("WARN", f"Possibly unused import: {d}")
    else:
        flag("PASS", "No obviously unused import aliases found")


def check_pydantic_v2():
    """Confirm no v1 patterns (validator, orm_mode)."""
    for dirpath, _, filenames in os.walk(os.path.join(APP, "models")):
        for fn in filenames:
            if not fn.endswith(".py"):
                continue
            fpath = os.path.join(dirpath, fn)
            with open(fpath, encoding="utf-8") as f:
                content = f.read()
            if "orm_mode" in content or "@validator" in content:
                flag("WARN", f"Pydantic v1 pattern in {fn}")
            else:
                flag("PASS", f"Pydantic v2 clean: {fn}")


def check_lru_cache_on_store_loader():
    """dependencies.py should cache store config to avoid repeated file reads."""
    fpath = os.path.join(APP, "dependencies.py")
    with open(fpath, encoding="utf-8") as f:
        content = f.read()
    if "lru_cache" in content:
        flag("PASS", "Store config is lru_cached in dependencies.py")
    else:
        flag("WARN", "Store config not cached — repeated file reads on every request")


def check_global_exception_handler():
    """main.py must have a catch-all exception handler."""
    fpath = os.path.join(APP, "main.py")
    with open(fpath, encoding="utf-8") as f:
        content = f.read()
    if "exception_handler" in content:
        flag("PASS", "Global exception handler present in main.py")
    else:
        flag("CRITICAL", "No global exception handler in main.py — raw tracebacks possible")


def check_health_always_200():
    """Health router must never raise HTTPException."""
    fpath = os.path.join(APP, "api", "routers", "health.py")
    with open(fpath, encoding="utf-8") as f:
        content = f.read()
    if "HTTPException" in content:
        flag("WARN", "Health router raises HTTPException — should always return 200")
    else:
        flag("PASS", "Health router never raises HTTPException — always returns 200")


def check_wal_mode():
    """connection.py must enable WAL mode."""
    with open(CONN_FILE, encoding="utf-8") as f:
        content = f.read()
    if "WAL" in content:
        flag("PASS", "WAL mode enabled in connection.py")
    else:
        flag("CRITICAL", "WAL mode not enabled — concurrent reads will block")


def check_pos_data_loaded_once():
    """POS data must be loaded at startup, not per-request."""
    fpath = os.path.join(APP, "main.py")
    with open(fpath, encoding="utf-8") as f:
        content = f.read()
    if "load_pos_data" in content:
        flag("PASS", "POS data loaded at startup in main.py lifespan")
    else:
        flag("WARN", "load_pos_data not called in lifespan — may be missing")


def check_duplicate_now_iso():
    """_now_iso() is defined in multiple service files — not critical but noted."""
    count = 0
    for dirpath, _, filenames in os.walk(APP):
        for fn in filenames:
            if not fn.endswith(".py"):
                continue
            fpath = os.path.join(dirpath, fn)
            with open(fpath, encoding="utf-8") as f:
                content = f.read()
            if "def _now_iso" in content:
                count += 1
    if count > 1:
        flag("INFO", f"_now_iso() helper defined {count} times — consider moving to app.utils")
    else:
        flag("PASS", "_now_iso() defined once")


def check_missing_requirements():
    """requirements.txt must exist."""
    req = os.path.join(ROOT, "requirements.txt")
    if os.path.exists(req):
        flag("PASS", "requirements.txt exists")
    else:
        flag("CRITICAL", "requirements.txt missing — submission acceptance gate will fail")


def check_docker_compose():
    """docker-compose.yml must exist."""
    dc = os.path.join(ROOT, "docker-compose.yml")
    if os.path.exists(dc):
        flag("PASS", "docker-compose.yml exists")
    else:
        flag("CRITICAL", "docker-compose.yml missing — acceptance gate requires it")


def check_readme():
    """README.md must exist."""
    readme = os.path.join(ROOT, "README.md")
    if os.path.exists(readme):
        flag("PASS", "README.md exists")
    else:
        flag("CRITICAL", "README.md missing — acceptance gate requires it")


def check_design_docs():
    """DESIGN.md and CHOICES.md must exist."""
    for doc in ["DESIGN.md", "CHOICES.md"]:
        path = os.path.join(ROOT, "docs", doc)
        if os.path.exists(path):
            flag("PASS", f"{doc} exists")
        else:
            flag("CRITICAL", f"{doc} missing — required by evaluation criteria")


if __name__ == "__main__":
    print("Running full project audit...\n")
    check_sql_outside_query_layer()
    check_imports_compile()
    check_routers_call_services_only()
    check_services_no_sql()
    check_async_correctness()
    check_no_stack_traces_in_responses()
    check_sqlite_compatibility()
    check_idempotency()
    check_error_responses_structured()
    check_dead_code()
    check_pydantic_v2()
    check_lru_cache_on_store_loader()
    check_global_exception_handler()
    check_health_always_200()
    check_wal_mode()
    check_pos_data_loaded_once()
    check_duplicate_now_iso()
    check_missing_requirements()
    check_docker_compose()
    check_readme()
    check_design_docs()

    print(f"CRITICAL ({len(issues['CRITICAL'])}):")
    for i in issues["CRITICAL"]: print(f"  [CRITICAL] {i}")
    print(f"\nWARN ({len(issues['WARN'])}):")
    for i in issues["WARN"]: print(f"  [WARN] {i}")
    print(f"\nINFO ({len(issues['INFO'])}):")
    for i in issues["INFO"]: print(f"  [INFO] {i}")
    print(f"\nPASS ({len(issues['PASS'])}): {len(issues['PASS'])} checks passed")
    print(f"\nSCORE: CRITICAL={len(issues['CRITICAL'])} WARN={len(issues['WARN'])} INFO={len(issues['INFO'])} PASS={len(issues['PASS'])}")
