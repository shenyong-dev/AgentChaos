"""Offline self-check for SQL bundle, OpenAPI, active schemas, adapters, and invariants."""

import argparse
import ast
import json
import re
import sys
from importlib.util import resolve_name
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.adapters import adapter_for, domain_of, evaluator_for
from app.core.config import Settings
from app.external.schema import Card, Entry
from app.guidance.service import catalog as guidance_catalog
from scripts.database_bundle import DIRECTORY as SQL_DIRECTORY
from scripts.database_bundle import bundle_files
from scripts.export_contracts import CONTRACTS, drifted_contracts
from scripts.export_openapi import DESTINATION as OPENAPI_PATH
from scripts.export_openapi import expected_openapi_bytes

REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_CONTRACTS = tuple(item for item in CONTRACTS if item[0] != OPENAPI_PATH.name)
SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._-]{24,}\b"),
)
FORBIDDEN_APP_IMPORTS = ("benchmarks", "experiments", "reliability", "judge_checks")
PURE_EVALUATOR_FILES = (
    "backend/app/evaluation/engine.py",
    "backend/app/adapters/refund_rules.py",
    "backend/app/external/rules.py",
)
FORBIDDEN_EVALUATOR_IMPORTS = (
    "app.agents.gateway",
    "app.services.booking",
    "app.hosted.client",
    "app.external.client",
)
FORBIDDEN_FRONTEND_DEPS = {"react", "react-dom", "antd", "naive-ui", "vuetify", "tailwindcss"}
LEGACY_GREEN_HEX = re.compile(r"#(?:0f5132|198754)\b", re.IGNORECASE)
VITE_SECRET_PATTERN = re.compile(r"\bVITE_[A-Z0-9_]*(?:SECRET|API_KEY|PRIVATE_KEY|PASSWORD)\b")
MAX_AGENTS_MD_BYTES = 4096
FORBIDDEN_ROOT_AGENT_DOCS = (
    "gemini.md",
    "GEMINI.md",
    "cursor.md",
    "HANDOFF.md",
    "项目交接.md",
    "NenoSuggest.md",
    "任务规划.md",
    "传智杯智能测试赛道-团队备赛建议.md",
)
PROSE_FREE_CONTRACT_DIRS = ("docs/architecture", "docs/design", "docs/reviews")
MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)\)")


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


def _imports_in_file(path: Path, package_name: str) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = (
                resolve_name("." * node.level + (node.module or ""), package_name)
                if node.level
                else (node.module or "")
            )
            if module:
                imported.add(module)
                imported.update(f"{module}.{alias.name}" for alias in node.names)
    return imported


def _has_forbidden_import(imported: set[str], forbidden: tuple[str, ...]) -> list[str]:
    return sorted(
        target
        for target in forbidden
        if any(mod == target or mod.startswith(target + ".") for mod in imported)
    )


def check_import_boundaries(repo_root: Path = REPO_ROOT) -> tuple[bool, str]:
    app_dir = repo_root / "backend" / "app"
    violations: list[str] = []
    for py_file in sorted(app_dir.rglob("*.py")):
        rel = py_file.relative_to(repo_root / "backend").with_suffix("")
        pkg = ".".join(rel.parts[:-1]) if rel.name == "__init__" else ".".join(rel.parts[:-1])
        imported = _imports_in_file(py_file, pkg or "app")
        leaked = _has_forbidden_import(imported, FORBIDDEN_APP_IMPORTS)
        if leaked:
            violations.append(f"{py_file.relative_to(repo_root).as_posix()}: {', '.join(leaked)}")
    for rel_path in PURE_EVALUATOR_FILES:
        path = repo_root / rel_path
        if not path.is_file():
            violations.append(f"missing pure evaluator: {rel_path}")
            continue
        pkg = ".".join(path.relative_to(repo_root / "backend").with_suffix("").parts[:-1])
        imported = _imports_in_file(path, pkg)
        leaked = _has_forbidden_import(imported, FORBIDDEN_EVALUATOR_IMPORTS)
        if leaked:
            violations.append(f"{rel_path}: {', '.join(leaked)}")
    if violations:
        return False, "Import boundary violation: " + "; ".join(violations)
    return True, "AST import boundaries OK (app isolated, pure evaluators clean)"


def check_guidance_and_rag(repo_root: Path = REPO_ROOT) -> tuple[bool, str]:
    knowledge_path = repo_root / "backend" / "app" / "copilot" / "knowledge.json"
    if not knowledge_path.is_file():
        return False, "Missing backend/app/copilot/knowledge.json"
    raw = knowledge_path.read_text(encoding="utf-8")
    for pattern in SECRET_PATTERNS:
        if pattern.search(raw):
            return False, "Secret-like token detected in copilot knowledge.json"
    data = json.loads(raw)
    cat_data, cat_hash = guidance_catalog()
    if data.get("catalog_hash") != cat_hash:
        return False, "copilot/knowledge.json catalog_hash differs from guidance/catalog.json"
    actions = cat_data.get("actions", {})
    valid_actions = (
        set(actions.keys())
        if isinstance(actions, dict)
        else {item["id"] for item in actions if isinstance(item, dict) and "id" in item}
    )
    seen_ids: set[str] = set()
    bad_actions: list[str] = []
    for row in data.get("rows", []):
        row_id = str(row.get("id", ""))
        if not row_id or row_id in seen_ids:
            return False, f"Duplicate or empty knowledge row id: {row_id!r}"
        seen_ids.add(row_id)
        for act in row.get("actions", []) or row.get("action_candidates", []) or []:
            if act not in valid_actions:
                bad_actions.append(f"{row_id}:{act}")
    if bad_actions:
        return False, "Unknown guidance actions in knowledge.json: " + ", ".join(bad_actions)
    return True, f"Guidance & Copilot RAG catalog OK ({len(seen_ids)} rows, catalog hash matched)"


def check_env_and_frontend_hygiene(repo_root: Path = REPO_ROOT) -> tuple[bool, str]:
    issues: list[str] = []
    env_example = repo_root / ".env.example"
    if env_example.is_file():
        env_text = env_example.read_text(encoding="utf-8")
        for pattern in SECRET_PATTERNS:
            if pattern.search(env_text):
                issues.append(".env.example contains secret-like value")
    pkg_json = repo_root / "frontend" / "package.json"
    if pkg_json.is_file():
        pkg = json.loads(pkg_json.read_text(encoding="utf-8"))
        deps = set(pkg.get("dependencies", {})) | set(pkg.get("devDependencies", {}))
        bad_deps = sorted(deps & FORBIDDEN_FRONTEND_DEPS)
        if bad_deps:
            issues.append(
                "unauthorized UI packages in frontend/package.json: " + ", ".join(bad_deps)
            )
    fe_src = repo_root / "frontend" / "src"
    if fe_src.is_dir():
        for file_path in sorted(fe_src.rglob("*")):
            if not file_path.is_file() or file_path.suffix not in {".vue", ".ts", ".css"}:
                continue
            text = file_path.read_text(encoding="utf-8", errors="ignore")
            rel = file_path.relative_to(repo_root).as_posix()
            if file_path.suffix == ".vue" and "v-html" in text:
                issues.append(f"v-html forbidden: {rel}")
            if VITE_SECRET_PATTERN.search(text):
                issues.append(f"VITE secret variable forbidden: {rel}")
            if LEGACY_GREEN_HEX.search(text):
                issues.append(f"legacy green brand color forbidden: {rel}")
    nav_path = fe_src / "navigation.ts"
    icons_path = fe_src / "icons.ts"
    if nav_path.is_file() and icons_path.is_file():
        icons_src = icons_path.read_text(encoding="utf-8")
        nav_src = nav_path.read_text(encoding="utf-8")
        icon_keys = set(re.findall(r"^\s*([A-Za-z0-9_]+)\s*:", icons_src, re.M))
        nav_refs = set(re.findall(r"\bmoduleIcons\.([A-Za-z0-9_]+)\b", nav_src))
        missing_icons = sorted(nav_refs - icon_keys)
        if missing_icons:
            issues.append(
                "navigation.ts references missing moduleIcons: " + ", ".join(missing_icons)
            )
    if issues:
        return False, "; ".join(issues)
    return True, "Env & frontend hygiene OK (no secrets, no v-html, icons & style tokens valid)"


def check_compose_and_db_isolation(repo_root: Path = REPO_ROOT) -> tuple[bool, str]:
    issues: list[str] = []
    compose_path = repo_root / "compose.yaml"
    if compose_path.is_file():
        text = compose_path.read_text(encoding="utf-8")
        service_blocks: dict[str, str] = {}
        current: str | None = None
        for line in text.splitlines():
            m = re.match(r"^  ([a-z0-9_-]+):\s*$", line)
            if m:
                current = m.group(1)
                service_blocks[current] = ""
            elif current is not None:
                service_blocks[current] += line + "\n"
        for svc in ("api", "worker", "dispatcher"):
            block = service_blocks.get(svc, "")
            if "./.local:/workspace/AgentChaos/.local" not in block:
                issues.append(f"compose.yaml service {svc!r} missing shared ./.local mount")
            if "./.cache/jieba:/workspace/AgentChaos/.cache/jieba" not in block:
                issues.append(f"compose.yaml service {svc!r} missing shared ./.cache/jieba mount")
        for port_line in re.findall(r'ports:\s*\[([^\]]+)\]', text):
            if "127.0.0.1:" not in port_line:
                issues.append(f"compose.yaml port not bound to 127.0.0.1: {port_line.strip()}")
    engine_path = repo_root / "backend" / "app" / "db" / "engine.py"
    if engine_path.is_file():
        eng = engine_path.read_text(encoding="utf-8")
        if 'isolation_level="READ COMMITTED"' not in eng:
            issues.append("app/db/engine.py write engine must use READ COMMITTED")
        if 'isolation_level="REPEATABLE READ"' not in eng:
            issues.append("app/db/engine.py read_session must use REPEATABLE READ")
    if issues:
        return False, "; ".join(issues)
    return True, "Compose shared mounts/loopback ports & DB isolation levels OK"


def check_agent_doc_hygiene(repo_root: Path = REPO_ROOT) -> tuple[bool, str]:
    issues: list[str] = []
    agents_md = repo_root / "AGENTS.md"
    if agents_md.is_file():
        size = agents_md.stat().st_size
        if size > MAX_AGENTS_MD_BYTES:
            issues.append(f"AGENTS.md exceeds {MAX_AGENTS_MD_BYTES} B cap ({size} B)")
    seen_lower: set[str] = set()
    for name in FORBIDDEN_ROOT_AGENT_DOCS:
        low = name.lower()
        if low in seen_lower:
            continue
        seen_lower.add(low)
        if (repo_root / name).exists():
            issues.append(f"forbidden bloated/stale root agent doc present: {name}")
    for rel_dir in PROSE_FREE_CONTRACT_DIRS:
        folder = repo_root / rel_dir
        if folder.is_dir():
            stray = sorted(
                p.relative_to(repo_root).as_posix() for p in folder.rglob("*.md") if p.is_file()
            )
            if stray:
                issues.append(
                    f"prose Markdown forbidden in {rel_dir} (keep JSON contracts only): "
                    + ", ".join(stray[:5])
                )
    readme = repo_root / "README.md"
    if readme.is_file():
        for raw_target in MD_LINK_RE.findall(readme.read_text(encoding="utf-8")):
            if raw_target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            target_path = raw_target.split("#", 1)[0]
            if target_path and not (repo_root / target_path).exists():
                issues.append(f"broken local link in README.md: {raw_target}")
    if issues:
        return False, "; ".join(issues)
    return True, "Agent doc hygiene OK (minimal root AGENTS.md, no stale prose, README links valid)"


def run_all() -> list[dict]:
    checks = (
        ("sql_bundle", check_sql_bundle),
        ("openapi", check_openapi),
        ("active_schemas", check_active_schemas),
        ("adapters", check_adapters),
        ("import_boundaries", check_import_boundaries),
        ("guidance_and_rag", check_guidance_and_rag),
        ("env_and_frontend_hygiene", check_env_and_frontend_hygiene),
        ("compose_and_db_isolation", check_compose_and_db_isolation),
        ("agent_doc_hygiene", check_agent_doc_hygiene),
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
