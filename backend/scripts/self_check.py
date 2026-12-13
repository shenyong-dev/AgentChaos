"""Offline engineering self-check for SQL bundle, OpenAPI, active schemas and 4-domain adapters."""

import argparse
import ast
import json
import sys
from importlib.util import resolve_name
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.adapters import adapter_for, domain_of, evaluator_for
from app.core.config import Settings
from app.external.schema import Card, Entry
from scripts.database_bundle import DIRECTORY as SQL_DIRECTORY
from scripts.database_bundle import bundle_files
from scripts.export_contracts import CONTRACTS, drifted_contracts
from scripts.export_openapi import DESTINATION as OPENAPI_PATH
from scripts.export_openapi import expected_openapi_bytes

SCHEMA_CONTRACTS = tuple(item for item in CONTRACTS if item[0] != OPENAPI_PATH.name)


def check_sql_bundle() -> tuple[bool, str]:
    files = bundle_files()
    changed = [
        name
        for name, data in files.items()
        if not (SQL_DIRECTORY / name).exists()
        or (SQL_DIRECTORY / name).read_bytes() != data.encode("utf-8")
    ]
    if changed:
        return False, "SQL bundle differs: " + ", ".join(changed)
    manifest = json.loads(files["manifest.json"])
    return True, f"SQL bundle OK (revision {manifest['schema_revision']}, {len(files)} files)"


def check_openapi() -> tuple[bool, str]:
    payload = expected_openapi_bytes()
    if not OPENAPI_PATH.exists() or OPENAPI_PATH.read_bytes() != payload:
        return False, "docs/architecture/openapi.json differs from FastAPI app"
    spec = json.loads(payload.decode("utf-8"))
    return True, f"OpenAPI OK ({len(spec['paths'])} paths)"


def check_active_schemas() -> tuple[bool, str]:
    drifted = drifted_contracts(SCHEMA_CONTRACTS)
    if drifted:
        return False, "Schema drift detected: " + ", ".join(drifted)
    return True, f"Architecture schema contracts OK ({len(SCHEMA_CONTRACTS)} files)"


def check_adapters() -> tuple[bool, str]:
    settings = Settings(_env_file=None)
    entry = Entry(
        id="demo_ext",
        endpoint="https://example.com/agent",
        pinned_ip="93.184.216.34",
        credential_env="AGENTCHAOS_EXTERNAL_DEMO_TOKEN",
        card=Card(
            protocol="agentchaos-http-1", name="Demo Ext", revision="v1", side_effects=False,
            request_lookup=True, cancellation=True, cancel_before_execute=True, billing="free",
        ),
        enabled=True,
        author_relation="external_developer",
    )
    samples = (
        ("langgraph_booking", "booking"),
        ("reference_refund", "refund"),
        ("hosted_dialogue:" + "a" * 32, "hosted"),
        ("external_http:demo_ext", "external"),
    )
    for kind_name, expected_domain in samples:
        if domain_of(kind_name) != expected_domain:
            return False, f"domain_of({kind_name}) != {expected_domain}"
        ev_manifest, ev_fn = evaluator_for(kind_name)
        if not isinstance(ev_manifest, dict) or not callable(ev_fn):
            return False, f"evaluator_for({kind_name}) invalid"
        inst = adapter_for(
            None, settings, kind_name, entry=entry if expected_domain == "external" else None,
        )
        if inst.kind != kind_name or inst.domain != expected_domain:
            return False, f"adapter_for({kind_name}) returned a different target"
    refund_path = Path(__file__).resolve().parents[1] / "app" / "adapters" / "refund.py"
    tree = ast.parse(refund_path.read_text(encoding="utf-8"))
    imported_modules = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported_modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = resolve_name("." * node.level + (node.module or ""), "app.adapters")
            imported_modules.add(module)
            imported_modules.update(f"{module}.{alias.name}" for alias in node.names)
    forbidden = {
        "app.services.booking",
        "app.agents.retrieval",
        "app.agents.registry",
    }
    leaked = sorted(
        name for name in forbidden
        if any(module == name or module.startswith(name + ".") for module in imported_modules)
    )
    if leaked:
        return False, "RefundAdapter still imports booking modules: " + ", ".join(leaked)
    return (
        True,
        "4-domain TargetAdapter checks OK (booking/refund/external/hosted, Refund decoupled)",
    )


def run_all() -> list[dict]:
    checks = (
        ("sql_bundle", check_sql_bundle),
        ("openapi", check_openapi),
        ("active_schemas", check_active_schemas),
        ("adapters", check_adapters),
    )
    results = []
    for name, fn in checks:
        try:
            ok, detail = fn()
        except (OSError, ValueError, SyntaxError) as exc:
            ok, detail = False, f"Check failed ({type(exc).__name__})."
        results.append({"check": name, "ok": ok, "detail": detail})
    return results


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Print JSON summary.")
    args = parser.parse_args(argv)
    results = run_all()
    if args.json:
        print(json.dumps({"ok": all(r["ok"] for r in results), "checks": results}, indent=2))
    else:
        for item in results:
            tag = "PASS" if item["ok"] else "FAIL"
            print(f"[{tag}] {item['check']}: {item['detail']}")
    return 0 if all(r["ok"] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
