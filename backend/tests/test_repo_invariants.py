"""Automated enforcement tests for repository architectural, security, and hygiene invariants."""

from pathlib import Path

from scripts import self_check


def test_all_repo_invariant_checks_pass():
    for fn in (
        self_check.check_import_boundaries,
        self_check.check_guidance_and_rag,
        self_check.check_env_and_frontend_hygiene,
        self_check.check_compose_and_db_isolation,
        self_check.check_agent_doc_hygiene,
    ):
        ok, detail = fn()
        assert ok, detail


def test_import_boundaries_rejects_benchmark_and_gateway_leaks(tmp_path: Path):
    (tmp_path / "backend" / "app" / "evaluation").mkdir(parents=True)
    (tmp_path / "backend" / "app" / "adapters").mkdir(parents=True)
    (tmp_path / "backend" / "app" / "external").mkdir(parents=True)
    (tmp_path / "backend" / "app" / "leaky.py").write_text(
        "import benchmarks.t17l\n", encoding="utf-8"
    )
    (tmp_path / "backend" / "app" / "evaluation" / "engine.py").write_text(
        "from app.agents.gateway import ModelGateway\n", encoding="utf-8"
    )
    (tmp_path / "backend" / "app" / "adapters" / "refund_rules.py").write_text(
        "x = 1\n", encoding="utf-8"
    )
    (tmp_path / "backend" / "app" / "external" / "rules.py").write_text(
        "x = 1\n", encoding="utf-8"
    )
    ok, detail = self_check.check_import_boundaries(tmp_path)
    assert not ok
    assert "benchmarks" in detail
    assert "app.agents.gateway" in detail


def test_env_and_frontend_hygiene_rejects_v_html_vite_secrets_and_legacy_colors(tmp_path: Path):
    (tmp_path / "frontend" / "src").mkdir(parents=True)
    (tmp_path / ".env.example").write_text(
        "DEEPSEEK_API_KEY=sk-1234567890abcdefghijklmno\n", encoding="utf-8"
    )
    (tmp_path / "frontend" / "package.json").write_text(
        '{"dependencies": {"tailwindcss": "4.0.0"}}', encoding="utf-8"
    )
    (tmp_path / "frontend" / "src" / "Bad.vue").write_text(
        '<template><div v-html="x" style="color:#0f5132">'
        "{{ import.meta.env.VITE_API_KEY }}</div></template>\n",
        encoding="utf-8",
    )
    ok, detail = self_check.check_env_and_frontend_hygiene(tmp_path)
    assert not ok
    assert ".env.example" in detail
    assert "tailwindcss" in detail
    assert "v-html" in detail
    assert "VITE secret" in detail
    assert "legacy green" in detail


def test_compose_and_db_isolation_rejects_bad_mounts_and_isolation(tmp_path: Path):
    (tmp_path / "backend" / "app" / "db").mkdir(parents=True)
    (tmp_path / "compose.yaml").write_text(
        "services:\n"
        "  api:\n"
        "    ports: [\"0.0.0.0:8000:8000\"]\n"
        "    volumes:\n"
        "      - ./.local:/workspace/AgentChaos/.local\n"
        "      - ./.cache/jieba:/workspace/AgentChaos/.cache/jieba\n"
        "  worker:\n"
        "    volumes:\n"
        "      - ./.local:/workspace/AgentChaos/.local\n"
        "      - ./.cache/jieba:/workspace/AgentChaos/.cache/jieba\n"
        "  dispatcher:\n"
        "    volumes: []\n",
        encoding="utf-8",
    )
    (tmp_path / "backend" / "app" / "db" / "engine.py").write_text(
        'isolation_level="REPEATABLE READ"\n', encoding="utf-8"
    )
    ok, detail = self_check.check_compose_and_db_isolation(tmp_path)
    assert not ok
    assert "dispatcher" in detail
    assert "127.0.0.1" in detail
    assert "READ COMMITTED" in detail


def test_agent_doc_hygiene_rejects_bloat_stale_docs_and_broken_readme_links(tmp_path: Path):
    (tmp_path / "AGENTS.md").write_text(
        "x" * (self_check.MAX_AGENTS_MD_BYTES + 10), encoding="utf-8"
    )
    (tmp_path / "gemini.md").write_text("handoff log\n", encoding="utf-8")
    (tmp_path / "docs" / "architecture").mkdir(parents=True)
    (tmp_path / "docs" / "architecture" / "stale.md").write_text("# stale\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("[broken](docs/missing.md)\n", encoding="utf-8")
    ok, detail = self_check.check_agent_doc_hygiene(tmp_path)
    assert not ok
    assert "AGENTS.md exceeds" in detail
    assert "gemini.md" in detail
    assert "docs/architecture/stale.md" in detail
    assert "docs/missing.md" in detail
