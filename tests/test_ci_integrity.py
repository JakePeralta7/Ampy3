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


def _mypy_ci_modules() -> set[str]:
    ci_text = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text()
    type_check = ci_text.split("type-check:")[1]
    return set(re.findall(r"src/[\w/]+\.py", type_check))


def test_root_pytest_is_scoped_to_the_backend_suite():
    # clients/python is an independent uv project with its own pytest config
    # and CI job. A bare root `pytest` must not descend into it: those tests
    # import ampy3_client, which the backend environment does not install.
    root = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    assert root["tool"]["pytest"]["ini_options"]["testpaths"] == ["tests"]
    client = tomllib.loads((REPO_ROOT / "clients" / "python" / "pyproject.toml").read_text())
    assert client["tool"]["pytest"]["ini_options"]["testpaths"] == ["tests"]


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
    overlay = yaml.load((REPO_ROOT / "docker-compose.dev.yml").read_text(), Loader=_ComposeLoader)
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
