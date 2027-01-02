"""CI/compose integrity guards.

The mypy --strict ratchet list lives in pyproject.toml
(``tool.ampy3.mypy_ratchet``); the CI type-check job must run mypy on at
least that baseline. These tests fail if someone shrinks the CI list below
the baseline, drops the top-level ``permissions`` restriction or a job
timeout, or removes the worker healthcheck / deployment-env forwarding
from compose.yaml.
"""

import re
import tomllib
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]


class _ComposeLoader(yaml.SafeLoader):
    """SafeLoader that understands Compose's merge tags (``!reset``)."""


def _ignore_merge_tag(loader: yaml.SafeLoader, node: yaml.Node) -> None:
    return None


_ComposeLoader.add_constructor("!reset", _ignore_merge_tag)


def _ci() -> dict:
    return yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text())


def _workflow(filename: str) -> dict:
    return yaml.safe_load(
        (REPO_ROOT / ".github" / "workflows" / filename).read_text(encoding="utf-8")
    )


def _workflow_triggers(workflow: dict) -> dict:
    # PyYAML implements YAML 1.1, where an unquoted `on` key loads as True.
    return workflow.get("on", workflow.get(True))


def _workflow_steps(filename: str, job: str) -> list[dict]:
    return _workflow(filename)["jobs"][job]["steps"]


def _mypy_ci_modules() -> set[str]:
    ci_text = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text()
    type_check = ci_text.split("type-check:")[1]
    return set(re.findall(r"(?<![\w/])app/[\w/]+\.py", type_check))


def test_root_pytest_is_scoped_to_the_backend_suite():
    # clients/python is an independent uv project with its own pytest config
    # and CI job. A bare root `pytest` must not descend into it: those tests
    # import ampy3_client, which the backend environment does not install.
    root = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    assert root["tool"]["pytest"]["ini_options"]["testpaths"] == ["tests"]
    client = tomllib.loads((REPO_ROOT / "clients" / "python" / "pyproject.toml").read_text())
    assert client["tool"]["pytest"]["ini_options"]["testpaths"] == ["tests"]


def test_repo_layout_uses_flat_app_and_root_tooling():
    # ADR 0029 normalization: the deployable app is flat app/, root scripts
    # live under tools/, Alembic config sits at the repo root, the canonical
    # API contract is contracts/openapi-v1.json, and the dev overlay uses the
    # compose.<purpose>.yaml name.
    assert (REPO_ROOT / "app" / "main.py").is_file()
    assert not (REPO_ROOT / "src").exists()
    assert (REPO_ROOT / "tools" / "bump_version.py").is_file()
    assert not (REPO_ROOT / "bump_version.py").exists()
    assert (REPO_ROOT / "alembic.ini").is_file()
    assert (REPO_ROOT / "contracts" / "openapi-v1.json").is_file()
    assert not (REPO_ROOT / "web" / "src" / "api" / "openapi.json").exists()
    assert (REPO_ROOT / "compose.dev.yaml").is_file()
    assert not (REPO_ROOT / "docker-compose.dev.yml").exists()
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY app/ ./app" in dockerfile
    assert "COPY src/" not in dockerfile
    assert "ENV PYTHONPATH=/app\n" in dockerfile
    # deploy/ is optional for deployment-only assets (ADR 0029), but canonical
    # Compose/Dockerfiles must never live there.
    deploy = REPO_ROOT / "deploy"
    if deploy.exists():
        canonical = [
            path.relative_to(REPO_ROOT).as_posix()
            for path in deploy.rglob("*")
            if path.is_file()
            and (
                (path.name.startswith("compose") and path.suffix in {".yaml", ".yml"})
                or "Dockerfile" in path.name
            )
        ]
        assert canonical == [], f"canonical Compose/Dockerfiles under deploy/: {canonical}"


def test_mypy_ratchet_baseline_exists_on_disk():
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    ratchet = pyproject["tool"]["ampy3"]["mypy_ratchet"]
    assert ratchet, "mypy ratchet baseline must not be empty"
    for module in ratchet:
        assert (REPO_ROOT / module).is_file(), f"ratchet module missing: {module}"


def test_ci_mypy_list_covers_the_ratchet_baseline():
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    baseline = set(pyproject["tool"]["ampy3"]["mypy_ratchet"])
    ci_modules = _mypy_ci_modules()
    missing = baseline - ci_modules
    assert not missing, f"CI mypy list dropped ratchet modules: {sorted(missing)}"


def test_ci_top_level_permissions_are_read_only():
    assert _ci()["permissions"] == {"contents": "read"}


def test_ci_every_job_has_a_timeout():
    for name, job in _ci()["jobs"].items():
        assert "timeout-minutes" in job, f"job {name} has no timeout-minutes"


def test_workflow_concurrency_groups_cannot_deadlock():  # regression guard
    # Three runs share a main push: standalone CI, the release top level, and
    # release's reusable "Gate on CI" call into ci.yml. Their concurrency
    # groups must all evaluate differently:
    # - ci.yml uses ${{ github.workflow }}: standalone evaluates to
    #   "CI-<ref>", but in the reusable call github.workflow resolves to the
    #   caller, giving "Build and Release-<ref>". (github.event_name cannot
    #   distinguish them: it is "push" in both contexts, so an event-based
    #   group makes standalone CI and the gate cancel each other.)
    # - release.yml uses a literal "build-and-release-" prefix: if it used
    #   ${{ github.workflow }} like ci.yml, the gate would evaluate to the
    #   same group the release run holds while waiting for it — a deadlock
    #   that GitHub cancels with a concurrency-deadlock error.
    release = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "release.yml").read_text())
    ci_group = _ci()["concurrency"]["group"]
    release_group = release["concurrency"]["group"]
    assert ci_group == "${{ github.workflow }}-${{ github.ref }}"
    assert release_group == "build-and-release-${{ github.ref }}"
    # The three evaluated groups on a main push, pairwise distinct:
    evaluated = {
        ci_group.replace("${{ github.workflow }}", "CI").replace(
            "${{ github.ref }}", "refs/heads/main"
        ),
        ci_group.replace("${{ github.workflow }}", "Build and Release").replace(
            "${{ github.ref }}", "refs/heads/main"
        ),
        release_group.replace("${{ github.ref }}", "refs/heads/main"),
    }
    assert len(evaluated) == 3
    assert _ci()["concurrency"]["cancel-in-progress"] is True
    assert release["concurrency"]["cancel-in-progress"] is False


def test_ci_drift_guard_covers_node_version():
    ci_text = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "FROM node:{node_version}-" in ci_text
    assert "Dockerfile Node version drift" in ci_text
    assert "Dev overlay Node version drift" in ci_text


def test_ci_drift_guard_covers_readthedocs_python():
    # RTD config v2 cannot request CPython 3.15 directly: the build uses a
    # pinned Miniforge tool and environment.yml pins the same Python version
    # as pyproject.toml. The CI toolchain script checks both, so guard the
    # files themselves too.
    rtd = yaml.safe_load((REPO_ROOT / ".readthedocs.yaml").read_text())
    tool = rtd["build"]["tools"]["python"]
    assert tool.startswith("miniforge3-"), f"RTD must pin Miniforge, got {tool}"
    assert "python" not in rtd, "RTD must not combine conda with python.install"
    env = yaml.safe_load((REPO_ROOT / rtd["conda"]["environment"]).read_text())
    python_version = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())["project"][
        "requires-python"
    ].removeprefix(">=")
    assert f"python={python_version}" in env["dependencies"]


def test_compose_web_and_worker_share_one_image():
    compose_text = (REPO_ROOT / "compose.yaml").read_text()
    compose = yaml.safe_load(compose_text)
    web = compose["services"]["web"]
    worker = compose["services"]["worker"]
    assert web["image"] == worker["image"]
    assert web["image"].startswith("ghcr.io/jakeperalta7/ampy3:")
    assert web["build"]["target"] == worker["build"]["target"] == "web"
    assert "ampy3-worker" not in compose_text
    assert "ampy3-web" not in compose_text


def test_postgres_image_is_pg19_and_digest_pinned_everywhere():
    # Compose, the dev overlay, and the CI PostgreSQL service must share
    # the same digest-pinned PostgreSQL 19 image. A major bump is deliberate:
    # update every location and this guard together so 18 cannot creep back.
    compose = yaml.safe_load((REPO_ROOT / "compose.yaml").read_text())
    dev_overlay = yaml.load((REPO_ROOT / "compose.dev.yaml").read_text(), Loader=_ComposeLoader)
    ci = _ci()
    images = {
        "compose.yaml": compose["services"]["postgres"]["image"],
        "compose.dev.yaml": dev_overlay["services"]["postgres"]["image"],
        **{f"ci.yml:{job}": ci["jobs"][job]["services"]["postgres"]["image"] for job in ("test",)},
    }
    pinned_pg19 = re.compile(r"postgres:19-alpine@sha256:[0-9a-f]{64}")
    for source, image in images.items():
        assert pinned_pg19.fullmatch(image), f"{source} must pin postgres:19-alpine by digest"
    assert len(set(images.values())) == 1, f"Postgres image drift across services: {images}"


def test_ci_runs_postgres_gated_tests_once_in_test_job():
    """Protects: PostgreSQL-gated migration, probe and E2E tests must run in the
    main test job only; a separate migration-tests job re-ran the same files
    and doubled CI time without adding coverage."""
    ci = _ci()
    assert "migration-tests" not in ci["jobs"]
    test_job = ci["jobs"]["test"]
    assert "postgres" in test_job["services"]
    steps = test_job["steps"]
    pytest_steps = [step for step in steps if step.get("name") == "Pytest"]
    assert len(pytest_steps) == 1
    pytest_step = pytest_steps[0]
    assert "AMPY3_TEST_DATABASE_URL" in pytest_step["env"]
    assert "--ignore" not in pytest_step["run"]
    assert "tests/test_migrations.py" not in pytest_step["run"]
    # All PostgreSQL-gated test modules must run only in the main test job;
    # no other job may invoke them, carry the test DB URL, or run pytest
    # against a PostgreSQL service.
    pg_gated_files = (
        "test_backup.py",
        "test_celery_e2e.py",
        "test_migrations.py",
        "test_phase0_bulk_expire_probe.py",
        "test_phase0_deleted_revision_probe.py",
        "test_pipeline_uow.py",
        "test_service_uow.py",
        "test_task7_dispatch.py",
        "test_task8_matching.py",
        "test_task13_performance.py",
    )
    for name, job in ci["jobs"].items():
        if name == "test" or not isinstance(job, dict):
            continue
        assert "AMPY3_TEST_DATABASE_URL" not in (job.get("env") or {}), name
        has_postgres_service = "postgres" in (job.get("services") or {})
        for step in job.get("steps", []):
            run = step.get("run", "")
            env = step.get("env") or {}
            assert "AMPY3_TEST_DATABASE_URL" not in env, name
            if not isinstance(run, str):
                continue
            for filename in pg_gated_files:
                assert filename not in run, f"{name} re-runs {filename}"
            if has_postgres_service:
                assert "pytest" not in run, f"{name} runs pytest against PostgreSQL"


def test_ci_test_job_installs_matching_pg19_client_before_pytest():
    # The backup round-trip test shells out to pg_dump/pg_restore; the
    # ubuntu runner's preinstalled client can lag the postgres:19 service and
    # fail with "server version mismatch". Pin the PGDG client before Pytest.
    steps = _workflow_steps("ci.yml", "test")
    names = [step.get("name", "") for step in steps]
    install_name = "Install PostgreSQL client (backup tests)"
    assert install_name in names, "CI test job lost the PostgreSQL client install"
    install = steps[names.index(install_name)]
    run = install["run"]
    assert "postgresql-client-19" in run
    assert "https://apt.postgresql.org/pub/repos/apt" in run
    assert "ACCC4CF8.asc" in run
    assert "/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc" in run
    assert "-pgdg main" in run
    assert "/usr/lib/postgresql/19/bin" in run
    assert 'echo "/usr/lib/postgresql/19/bin" >> "$GITHUB_PATH"' in run
    assert 'export PATH="/usr/lib/postgresql/19/bin:$PATH"' in run
    assert "pg_dump --version | grep -Eq ' 19\\.'" in run
    assert "pg_restore --version | grep -Eq ' 19\\.'" in run
    assert names.index(install_name) < names.index("Pytest")


def test_app_image_installs_matching_pg19_client_from_pgdg():
    # Keep the backup tools' major in step with the pinned server major:
    # pg_dump/pg_restore refuse a newer server, and unversioned Debian
    # postgresql-client can lag behind. The PGDG series matches the trixie
    # (Debian 13) python:3.15-slim base image.
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    without_comments = "\n".join(
        line for line in dockerfile.splitlines() if not line.lstrip().startswith("#")
    )
    logical = re.sub(r"\\\n", " ", without_comments)
    installs = re.findall(r"apt-get install\b[^&]*", logical)
    packages = {token for install in installs for token in install.split()}
    clients = {package for package in packages if package.startswith("postgresql-client")}
    assert clients == {"postgresql-client-19"}, f"Dockerfile PostgreSQL client drift: {clients}"
    assert "trixie-pgdg" in dockerfile
    assert "DEBIAN_FRONTEND=noninteractive" in dockerfile


def test_release_publishes_one_app_image():
    release_text = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text()
    release = yaml.safe_load(release_text)
    steps = release["jobs"]["build-and-push"]["steps"]
    metadata = [step for step in steps if step.get("uses", "").startswith("docker/metadata-action")]
    pushes = [step for step in steps if step.get("uses", "").startswith("docker/build-push-action")]
    assert len(metadata) == 1
    assert metadata[0]["with"]["images"].endswith("/ampy3")
    assert "ampy3-web" not in release_text
    assert "ampy3-worker" not in release_text
    assert len(pushes) == 1
    assert pushes[0]["with"]["target"] == "web"


def test_dev_overlay_builds_both_services_from_base():
    overlay = yaml.load((REPO_ROOT / "compose.dev.yaml").read_text(), Loader=_ComposeLoader)
    for service in ("web", "worker"):
        assert overlay["services"][service]["build"]["target"] == "base"
        assert overlay["services"][service]["image"] == "ampy3-web-dev"


def test_compose_worker_healthcheck_pings_celery():
    compose = yaml.safe_load((REPO_ROOT / "compose.yaml").read_text())
    healthcheck = compose["services"]["worker"]["healthcheck"]
    test_cmd = " ".join(healthcheck["test"])
    assert "inspect ping" in test_cmd
    # Entrypoint-aware branch: while the instance is unconfigured the
    # entrypoint waits for setup before exec'ing Celery, so PID 1 is not
    # celery yet — the probe must succeed (`exit 0`) in that state rather
    # than flapping unhealthy on every fresh install. The start_period
    # alone cannot provide this: it expires while the wait can still be
    # ongoing, after which a bare ping would report unhealthy.
    assert "/proc/1/cmdline" in test_cmd
    assert "grep -aq worker-entrypoint.sh /proc/1/cmdline" in test_cmd
    assert "exit 0" in test_cmd
    assert healthcheck["start_period"] in ("120s", "180s", "300s")


def test_compose_forwards_deployment_env_to_web_and_worker():
    compose = yaml.safe_load((REPO_ROOT / "compose.yaml").read_text())
    required = {
        "DATABASE_HOST",
        "DATABASE_PORT",
        "DATABASE_NAME",
        "DATABASE_USERNAME",
        "DATABASE_PASSWORD",
        "CELERY_BROKER_URL",
        "CELERY_RESULT_BACKEND",
        "APP_ENV",
        "DEBUG",
        "AMPY3_SECRET_WRAP_KEY",
    }
    runtime_ui_owned = {
        "APP_URL",
        "OIDC_ENABLED",
        "OIDC_ISSUER_URL",
        "OIDC_CLIENT_ID",
        "OIDC_CLIENT_SECRET",
        "OIDC_REDIRECT_URI",
        "OIDC_ALLOWED_GROUPS",
        "REQUIRE_AUTH",
        "TRUSTED_PROXIES",
        "HISTORY_RETENTION_ENABLED",
        "SYNC_RUN_RETENTION_DAYS",
        "AUDIT_LOG_RETENTION_DAYS",
        "RETENTION_BATCH_SIZE",
        "YTMUSIC_EXPLORE_TIMEOUT_SECONDS",
        "PLEX_CLIENT_ID",
        # Moved to UI-owned runtime settings (startup-bound).
        "CELERY_WORKER_CONCURRENCY",
        "CELERY_LOG_LEVEL",
        "LOG_FORMAT",
        "DB_POOL_TIMEOUT_SECONDS",
        "DB_STATEMENT_TIMEOUT_MS",
        # SECRET_KEY env is no longer live config (setup-owned master key).
        "SECRET_KEY",
    }
    for service in ("web", "worker"):
        env = compose["services"][service]["environment"]
        keys = {entry.split("=")[0] for entry in env}
        missing = required - keys
        assert not missing, f"{service} does not forward bootstrap env: {sorted(missing)}"
        forwarded_runtime = runtime_ui_owned & keys
        assert not forwarded_runtime, (
            f"{service} still forwards UI-owned runtime env: {sorted(forwarded_runtime)}"
        )


def test_release_workflows_trigger_only_on_shared_v_tag():
    for filename, job in (
        ("release.yml", "build-and-push"),
        ("publish-ampy3-client.yml", "build"),
        ("publish-ampy3-mcp.yml", "build-and-push"),
    ):
        text = (REPO_ROOT / ".github" / "workflows" / filename).read_text(encoding="utf-8")
        workflow = _workflow(filename)
        triggers = _workflow_triggers(workflow)
        assert triggers["push"]["tags"] == ["v*"], filename
        assert "ampy3-client-v" not in text, filename
        assert "ampy3-mcp-v" not in text, filename
        assert workflow["jobs"][job]["needs"] == "ci", filename


def test_publish_client_build_installs_dev_env_before_inspecting() -> None:
    steps = _workflow_steps("publish-ampy3-client.yml", "build")
    names = [step.get("name", "") for step in steps]
    sync_index = names.index("Install client dev environment")
    build_index = names.index("Build (no local sources)")
    inspect_index = names.index("Inspect distributions")
    assert sync_index < build_index < inspect_index
    sync = steps[sync_index]
    assert sync["working-directory"] == "clients/python"
    assert sync["run"] == "uv sync --frozen --group dev"
    inspect = steps[inspect_index]
    assert inspect["working-directory"] == "clients/python"
    assert inspect["run"] == "uv run --frozen --group dev python scripts/check_wheel.py"
    upload_index = next(
        index
        for index, step in enumerate(steps)
        if step.get("uses", "").startswith("actions/upload-artifact")
    )
    assert inspect_index < upload_index


def test_publish_mcp_build_installs_dev_env_before_inspecting() -> None:
    steps = _workflow_steps("publish-ampy3-mcp.yml", "build-and-push")
    names = [step.get("name", "") for step in steps]
    install_index = names.index("Install quoin-devtools")
    verify_index = names.index("Verify shared versions agree")
    sync_index = names.index("Install mcp dev environment")
    build_index = names.index("Build distributions (no local sources)")
    inspect_index = names.index("Inspect distributions")
    docker_build_index = next(
        index
        for index, step in enumerate(steps)
        if step.get("uses", "").startswith("docker/build-push-action")
    )
    assert install_index < verify_index
    assert verify_index < sync_index < build_index < inspect_index < docker_build_index
    sync = steps[sync_index]
    assert sync["working-directory"] == "mcp/ampy3-mcp"
    assert sync["run"] == "uv sync --frozen --group dev"
    build = steps[build_index]
    assert build["working-directory"] == "mcp/ampy3-mcp"
    assert build["run"] == "uv build --no-sources"
    inspect = steps[inspect_index]
    assert inspect["working-directory"] == "mcp/ampy3-mcp"
    assert inspect["run"] == "uv run --frozen --group dev python scripts/check_wheel.py"
    setup_uv = [step for step in steps if step.get("uses", "").startswith("astral-sh/setup-uv")]
    assert len(setup_uv) == 1
    assert setup_uv[0]["with"]["version"] == "0.14.0"


def test_mcp_wheel_checks_use_project_dev_environment() -> None:
    for path in sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml")):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        for job_name, job in (workflow.get("jobs") or {}).items():
            if not isinstance(job, dict):
                continue
            defaults = job.get("defaults") or {}
            run_defaults = defaults.get("run") or {}
            default_cwd = run_defaults.get("working-directory")
            steps = job.get("steps", [])
            for index, step in enumerate(steps):
                run = step.get("run", "")
                if not isinstance(run, str) or "scripts/check_wheel.py" not in run:
                    continue
                cwd = step.get("working-directory", default_cwd)
                if cwd != "mcp/ampy3-mcp":
                    continue
                lines = [
                    line.strip() for line in run.splitlines() if "scripts/check_wheel.py" in line
                ]
                assert lines
                for line in lines:
                    assert line == ("uv run --frozen --group dev python scripts/check_wheel.py"), (
                        f"{path.name}:{job_name} must run the MCP wheel check with the dev env"
                    )
                earlier = "\n".join(str(previous.get("run", "")) for previous in steps[:index])
                assert "uv sync --frozen --group dev" in earlier, (
                    f"{path.name}:{job_name} runs the MCP wheel check before syncing "
                    "the locked dev environment"
                )


def test_workflow_client_script_invocations_use_project_environment() -> None:
    client_scripts = (
        "scripts/check_openapi_contract.py",
        "scripts/generate_models.py",
        "scripts/check_wheel.py",
    )
    for path in sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml")):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        for job_name, job in (workflow.get("jobs") or {}).items():
            if not isinstance(job, dict):
                continue
            defaults = job.get("defaults") or {}
            run_defaults = defaults.get("run") or {}
            default_cwd = run_defaults.get("working-directory")
            for step in job.get("steps", []):
                run = step.get("run", "")
                if not isinstance(run, str) or not any(script in run for script in client_scripts):
                    continue
                cwd = step.get("working-directory", default_cwd)
                assert cwd in {"clients/python", "mcp/ampy3-mcp"}, (
                    f"{path.name}:{job_name} invokes a project script outside its project dir"
                )
                invocations = [
                    line.strip()
                    for line in run.splitlines()
                    if any(script in line for script in client_scripts)
                ]
                assert invocations
                for line in invocations:
                    assert line.startswith("uv run"), (
                        f"{path.name}:{job_name} must invoke project scripts through the "
                        f"locked uv project env, got: {line}"
                    )


def test_version_check_workflows_install_quoin_devtools_first():
    # bump_version.py imports quoin_devtools.versioning, so every workflow that
    # runs its check must install the exact-pinned helper in that job first.
    for filename in (
        "ci.yml",
        "release.yml",
        "publish-ampy3-client.yml",
        "publish-ampy3-mcp.yml",
    ):
        workflow = _workflow(filename)
        check_jobs = 0
        for job_name, job in workflow["jobs"].items():
            if not isinstance(job, dict):
                continue
            steps = job.get("steps", [])
            for index, step in enumerate(steps):
                run = step.get("run", "")
                if not isinstance(run, str) or "python tools/bump_version.py" not in run:
                    continue
                check_jobs += 1
                earlier = "\n".join(str(previous.get("run", "")) for previous in steps[:index])
                assert "quoin-devtools==0.1.0" in earlier or "requirements-dev.lock" in earlier, (
                    f"{filename}:{job_name} runs bump_version.py before installing quoin-devtools"
                )
        assert check_jobs, f"{filename}: no bump_version.py invocation found"


def test_publish_workflows_gate_on_ci_and_ver_shared_version_and_tag():
    for filename, python_version in (
        ("publish-ampy3-client.yml", "3.14"),
        ("publish-ampy3-mcp.yml", "3.15"),
    ):
        text = (REPO_ROOT / ".github" / "workflows" / filename).read_text(encoding="utf-8")
        workflow = _workflow(filename)
        assert workflow["jobs"]["ci"]["uses"] == "./.github/workflows/ci.yml", filename
        assert "python tools/bump_version.py check" in text, filename
        assert 'tag="${GITHUB_REF_NAME#v}"' in text, filename
        assert "python-version: " in text and f'"{python_version}"' in text, filename
        setup_uv = [
            step
            for job in workflow["jobs"].values()
            for step in job.get("steps", [])
            if step.get("uses", "").startswith("astral-sh/setup-uv")
        ]
        if filename == "publish-ampy3-client.yml":
            assert len(setup_uv) == 1
            assert setup_uv[0]["with"]["version"] == "0.14.0"
        assert (
            workflow["jobs"]["build" if "client" in filename else "build-and-push"]["needs"] == "ci"
        )


def test_mcp_publish_workflow_builds_from_the_project_context():
    workflow = _workflow("publish-ampy3-mcp.yml")
    steps = workflow["jobs"]["build-and-push"]["steps"]
    builds = [step for step in steps if step.get("uses", "").startswith("docker/build-push-action")]
    assert len(builds) == 1
    assert builds[0]["with"]["context"] == "./mcp/ampy3-mcp"
    assert builds[0]["with"]["file"] == "Dockerfile"


def test_mcp_publish_waits_for_client_on_pypi_before_docker_build():
    steps = _workflow_steps("publish-ampy3-mcp.yml", "build-and-push")
    names = [step.get("name", "") for step in steps]
    verify_index = names.index("Verify shared versions agree")
    tag_index = names.index("Verify tag matches ampy3-mcp version")
    wait_index = names.index("Wait for ampy3-client on PyPI")
    build_index = next(
        index
        for index, step in enumerate(steps)
        if step.get("uses", "").startswith("docker/build-push-action")
    )
    assert verify_index < tag_index < wait_index < build_index

    wait = steps[wait_index]
    assert wait["env"]["CLIENT_VERSION"] == "${{ steps.version.outputs.version }}"
    run = wait["run"]
    assert "https://pypi.org/pypi/ampy3-client/${CLIENT_VERSION}/json" in run
    assert "curl" in run
    assert "sleep 30" in run
    assert "Timed out waiting for ampy3-client" in run


def test_publish_workflows_keep_environment_gating_and_names():
    client = _workflow("publish-ampy3-client.yml")
    mcp = _workflow("publish-ampy3-mcp.yml")
    release = _workflow("release.yml")
    assert client["name"] == "Publish ampy3-client"
    assert mcp["name"] == "Publish ampy3-mcp image"
    assert release["name"] == "Build and Release"
    # PyPI Trusted Publishing depends on the workflow name and environment.
    assert client["jobs"]["publish"]["environment"]["name"] == "pypi-ampy3-client"
    assert client["jobs"]["publish"]["permissions"] == {
        "id-token": "write",
        "contents": "read",
    }
    # Docker publish stays operator-gated in its protected environment.
    assert mcp["jobs"]["build-and-push"]["environment"] == "ghcr-ampy3-mcp"
    assert mcp["jobs"]["build-and-push"]["permissions"] == {
        "contents": "read",
        "packages": "write",
    }
