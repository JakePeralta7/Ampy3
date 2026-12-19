"""Architecture guardrails: keep layer dependencies pointing downward.

The API layer is the HTTP edge; it must not reach into the database directly
or depend on the service layer in reverse. These checks are deliberately
cheap (source scans) so they can run in every test invocation.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "app"
INTEGRATIONS = SRC / "core" / "integrations"

API_IMPORT_RE = re.compile(
    r"^\s*(?:from|import)\s+(src\.app\.api(?:\.[A-Za-z0-9_.]+)?)",
    re.MULTILINE,
)

DB_ACCESS_TOKENS = (
    "AsyncSessionLocal",
    ".execute(",
    ".commit(",
    ".flush(",
    ".delete(",
    "select(",
    "insert(",
    "update(",
)

# Files that still reach into the database from the HTTP layer. The list may
# only shrink: removing an entry requires fixing the file, and a new entry is a
# regression. Empty means every API module goes through a service.
KNOWN_DB_VIOLATIONS: set[str] = set()


def _python_files(directory: Path) -> list[Path]:
    return sorted(p for p in directory.rglob("*.py") if "__pycache__" not in p.parts)


def _id(path: Path) -> str:
    return path.relative_to(SRC).as_posix()


def _api_imports(path: Path) -> list[str]:
    return API_IMPORT_RE.findall(path.read_text(encoding="utf-8"))


def _without_decorators(text: str) -> str:
    """Drop ``@router.<verb>(...)`` lines so routing verbs are not mistaken for queries."""
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("@"))


@pytest.mark.parametrize("path", _python_files(SRC / "services"), ids=_id)
def test_services_do_not_import_api(path: Path) -> None:
    """Services are below the API layer and must not depend on it."""
    offenders = _api_imports(path)
    assert not offenders, f"{path.relative_to(ROOT)} imports the API layer: {offenders}"


@pytest.mark.parametrize("path", _python_files(SRC / "services"), ids=_id)
def test_services_do_not_raise_http_exceptions(path: Path) -> None:
    """Services raise domain errors; only the API layer knows about HTTP."""
    offenders = [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.lstrip().startswith("raise HTTPException")
    ]

    assert not offenders, (
        f"{path.relative_to(ROOT)} raises HTTPException: {offenders}. "
        "Raise a src.app.core.errors.AppError instead."
    )


@pytest.mark.parametrize("path", _python_files(SRC / "core"), ids=_id)
def test_core_does_not_import_api(path: Path) -> None:
    """Core domain logic must not depend on HTTP handlers."""
    offenders = _api_imports(path)
    assert not offenders, f"{path.relative_to(ROOT)} imports the API layer: {offenders}"


def _module_scope_imports(path: Path) -> list[str]:
    """Module names imported at runtime module scope (TYPE_CHECKING excluded)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imports: list[str] = []

    def visit(nodes: list[ast.stmt]) -> None:
        for node in nodes:
            if (
                isinstance(node, ast.If)
                and isinstance(node.test, ast.Name)
                and node.test.id == "TYPE_CHECKING"
            ):
                continue
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(node, ast.Import):
                imports.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.append(node.module)
            elif isinstance(node, ast.If):
                visit(node.body)
                visit(node.orelse)
            elif isinstance(node, ast.Try):
                visit(node.body)
                for handler in node.handlers:
                    visit(handler.body)
                visit(node.orelse)
                visit(node.finalbody)

    visit(tree.body)
    return imports


def _function_local_imports(path: Path) -> set[str]:
    """Module names imported inside functions/methods (lazy-import seam)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imports: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for child in ast.walk(node):
            if isinstance(child, ast.Import):
                imports.update(alias.name for alias in child.names)
            elif isinstance(child, ast.ImportFrom) and child.module:
                imports.add(child.module)
    return imports


INTEGRATION_FRAMEWORK_FILES = [
    INTEGRATIONS / "base.py",
    INTEGRATIONS / "registry.py",
]
INTEGRATION_ADAPTER_FILES = [
    path for path in _python_files(INTEGRATIONS) if path not in INTEGRATION_FRAMEWORK_FILES
]
INTEGRATION_RUNTIME_LAYERS = (
    "src.app.services",
    "src.app.db",
    "src.app.models",
    "src.app.api",
    "src.app.worker",
    "src.app.auth",
)


@pytest.mark.parametrize("path", INTEGRATION_FRAMEWORK_FILES, ids=_id)
def test_integration_framework_never_imports_services_or_adapters(path: Path) -> None:
    """Base/registry stay metadata-only so registry import never boots services."""
    assert path.is_file()
    imports = _module_scope_imports(path)
    assert imports, f"{path.relative_to(ROOT)} has no module-scope imports?"
    framework_only = {"__future__", "abc", "collections.abc", "enum", "typing", "pydantic"}
    if path.name == "registry.py":
        framework_only.add("src.app.core.registry")
    offenders = sorted(name for name in imports if name not in framework_only)
    assert not offenders, (
        f"{path.relative_to(ROOT)} imports beyond the integration framework: {offenders}"
    )


def test_integration_adapter_files_cover_the_dispatch_modules() -> None:
    """The adapter scan must cover real modules (never pass by empty parametrization)."""
    expected = {
        "core/integrations/dispatch/audit_plugin.py",
        "core/integrations/dispatch/client_factory.py",
        "core/integrations/dispatch/config.py",
        "core/integrations/dispatch/grouping.py",
        "core/integrations/dispatch/integration.py",
        "core/integrations/dispatch/managed_block.py",
        "core/integrations/dispatch/reconcile.py",
        "core/integrations/dispatch/subtasks.py",
    }
    assert expected <= {_id(path) for path in INTEGRATION_ADAPTER_FILES}


@pytest.mark.parametrize("path", INTEGRATION_ADAPTER_FILES, ids=_id)
def test_integration_adapters_import_runtime_layers_lazily(path: Path) -> None:
    """Adapters keep module scope cheap: services/models/DB are deferred imports."""
    offenders = sorted(
        name for name in _module_scope_imports(path) if name.startswith(INTEGRATION_RUNTIME_LAYERS)
    )
    assert not offenders, (
        f"{path.relative_to(ROOT)} imports runtime layers at module scope: {offenders}. "
        "Move them inside the function that needs them."
    )


def test_dispatch_adapter_uses_lazy_import_seams() -> None:
    """The adapter's heavy collaborators are imported inside the call path."""
    client_factory = INTEGRATIONS / "dispatch" / "client_factory.py"
    integration = INTEGRATIONS / "dispatch" / "integration.py"

    client_factory_local = _function_local_imports(client_factory)
    assert "src.app.services.crypto" in client_factory_local
    assert "dispatch_client" in client_factory_local

    integration_local = _function_local_imports(integration)
    assert "src.app.core.integrations.dispatch.client_factory" in integration_local


@pytest.mark.parametrize("path", _python_files(SRC / "api"), ids=_id)
def test_other_api_packages_have_no_direct_db_access(path: Path) -> None:
    """Every API module is a thin wrapper over the service layer.

    ``api/syncs`` is checked separately; this covers the rest of ``api/`` and is
    newline-tolerant for the files still on the allowlist.
    """
    relative = _id(path)
    text = _without_decorators(path.read_text(encoding="utf-8"))
    offenders = [token for token in DB_ACCESS_TOKENS if token in text]

    if relative in KNOWN_DB_VIOLATIONS:
        # Documented debt: assert it is still debt, so the entry can be removed
        # as soon as the file is fixed (an entry never silently outlives it).
        assert offenders, (
            f"{relative} no longer accesses the DB — remove it from KNOWN_DB_VIOLATIONS"
        )
        return

    assert not offenders, (
        f"{relative} accesses the DB directly: {offenders}. Move the query into a "
        "service; the allowlist may only shrink."
    )


def _all_imports(path: Path) -> set[str]:
    """Every import in the module, module scope or function-local."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


SCHEMAS_LAYER = "src.app.schemas"


@pytest.mark.parametrize("path", _python_files(SRC / "services"), ids=_id)
def test_services_do_not_import_http_schemas(path: Path) -> None:
    """Services return domain objects; HTTP schemas belong to the API layer.

    Even a function-local schema import couples the service layer to the HTTP
    surface, so this scans every import, not just module scope.
    """
    offenders = sorted(
        name
        for name in _all_imports(path)
        if name == SCHEMAS_LAYER or name.startswith(SCHEMAS_LAYER + ".")
    )
    assert not offenders, (
        f"{path.relative_to(ROOT)} imports HTTP schemas: {offenders}. "
        "Return a domain object and map it in src.app.api.presenters instead."
    )


WORKER_LAYER = "src.app.worker"


@pytest.mark.parametrize("path", _python_files(SRC / "services"), ids=_id)
def test_services_do_not_import_worker_at_module_scope(path: Path) -> None:
    """Services reach the worker only through injected ports or lazy imports.

    A module-scope ``src.app.worker`` import would make every service import
    pull in Celery and the task graph (BE-02 boundary).
    """
    offenders = sorted(
        name
        for name in _module_scope_imports(path)
        if name == WORKER_LAYER or name.startswith(WORKER_LAYER + ".")
    )
    assert not offenders, (
        f"{path.relative_to(ROOT)} imports the worker layer at module scope: {offenders}. "
        "Use src.app.services.dispatcher or a function-local import."
    )


CORE_RUNTIME_LAYERS = ("src.app.db", "src.app.models", "src.app.services")

#: Documented adapter exceptions for module-scope core -> runtime imports.
#: The list may only shrink. Today it is empty on purpose: the core adapters
#: that legitimately need db/models/services (core.targets.factory and
#: core.integrations.dispatch.client_factory) import them inside the call
#: path, which is the lazy seam this guard protects.
CORE_RUNTIME_MODULE_SCOPE_EXCEPTIONS: dict[str, str] = {}


def _imports_layer(module: str, layers: tuple[str, ...]) -> bool:
    return any(module == layer or module.startswith(layer + ".") for layer in layers)


@pytest.mark.parametrize("path", _python_files(SRC / "core"), ids=_id)
def test_core_imports_runtime_layers_lazily(path: Path) -> None:
    """Module-scope core -> db/models/services imports are forbidden.

    Core domain logic must import cleanly without a database or service
    container; adapters that genuinely need those layers import them inside
    the function that uses them (see the exception map above).
    """
    relative = _id(path)
    offenders = sorted(
        name for name in _module_scope_imports(path) if _imports_layer(name, CORE_RUNTIME_LAYERS)
    )
    if relative in CORE_RUNTIME_MODULE_SCOPE_EXCEPTIONS:
        assert offenders, (
            f"{relative} no longer imports runtime layers at module scope - "
            "remove it from CORE_RUNTIME_MODULE_SCOPE_EXCEPTIONS"
        )
        return
    assert not offenders, (
        f"{relative} imports runtime layers at module scope: {offenders}. "
        "Move them inside the function that needs them."
    )


@pytest.mark.parametrize("path", _python_files(SRC / "auth"), ids=_id)
def test_auth_does_not_import_api_or_worker(path: Path) -> None:
    """Auth is a runtime layer below the HTTP edge: no API/worker imports.

    The auth package may use core, db, models and services, but importing the
    API routers or the Celery worker from it would invert the dependency
    (both import auth at their own module scope).
    """
    offenders = sorted(
        name
        for name in _module_scope_imports(path)
        if _imports_layer(name, ("src.app.api", "src.app.worker"))
    )
    assert not offenders, f"{path.relative_to(ROOT)} imports upward: {offenders}"


@pytest.mark.parametrize("path", _python_files(SRC / "core"), ids=_id)
def test_core_does_not_import_auth(path: Path) -> None:
    """Auth is an edge layer; core must never depend on it."""
    offenders = sorted(
        name for name in _module_scope_imports(path) if _imports_layer(name, ("src.app.auth",))
    )
    assert not offenders, f"{path.relative_to(ROOT)} imports the auth layer: {offenders}"


def _package_dependencies(package: str) -> set[str]:
    """Top-level src.app subpackages imported anywhere in *package*."""
    dependencies: set[str] = set()
    for path in _python_files(SRC / package):
        for name in _all_imports(path):
            parts = name.split(".")
            if len(parts) > 2 and parts[0] == "src" and parts[1] == "app":
                dependencies.add(parts[2])
    return dependencies


def test_core_and_match_rules_have_no_import_cycle() -> None:
    """No mutual core <-> match_rules imports (core -> match_rules is one-way).

    schema.py used to import core.nodes to build a dynamic NodeType literal
    while core.services.matcher imported the match_rules parser/validator.
    NodeType is static now and the registry check lives in the service layer,
    so the match_rules package must stay independent of core.
    """
    core_imports = _package_dependencies("core")
    match_rules_imports = _package_dependencies("match_rules")

    assert "core" not in match_rules_imports, (
        "match_rules imports core again: "
        f"{sorted(match_rules_imports & {'core'})}. Keep NodeType static and "
        "validate against NodeRegistry outside the match_rules package."
    )
    assert not ("match_rules" in core_imports and "core" in match_rules_imports)


def test_core_domain_modules_import_without_database_env() -> None:
    """core unit tests need no DB env: the domain modules import bare.

    Runs in a subprocess with every DATABASE_* variable removed, so a
    reintroduced module-scope db/models/services import in these modules fails
    here instead of only in a deployed environment.
    """
    import os
    import subprocess
    import sys

    code = (
        "import src.app.core\n"
        "import src.app.core.nodes\n"
        "import src.app.core.services.matcher\n"
        "import src.app.core.models\n"
        "print('ok')\n"
    )
    env = {key: value for key, value in os.environ.items() if not key.startswith("DATABASE_")}
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT), str(ROOT / "src")])
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_services_import_without_celery() -> None:
    """Every services module must import with Celery unavailable.

    Runs in a subprocess so an already-imported Celery in this test process
    cannot mask a module-scope dependency in the service layer.
    """
    import os
    import subprocess
    import sys

    code = (
        "import importlib, pkgutil, sys\n"
        "sys.modules['celery'] = None\n"
        "import src.app.services as services\n"
        "for info in pkgutil.walk_packages(services.__path__, 'src.app.services.'):\n"
        "    importlib.import_module(info.name)\n"
        "print('ok')\n"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT), str(ROOT / "src")])
    env.setdefault("DATABASE_USERNAME", "test")
    env.setdefault("DATABASE_PASSWORD", "test")
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


#: Modules allowed to import the mutable process settings singleton. The list
#: may only shrink: every entry names why the process object is required there.
SETTINGS_SINGLETON_IMPORT_EXCEPTIONS: dict[str, str] = {
    "src/main.py": (
        "API composition root: builds the app and owns app.state.settings in the lifespan"
    ),
    "src/app/startup.py": (
        "Startup loader: applies config-table overrides to the process settings object"
    ),
}


def _imports_settings_singleton(path: Path) -> bool:
    """Whether *path* reaches the mutable settings singleton by any import form.

    Covers ``from src.app.settings import settings``, ``from src.app import
    settings`` (the module, then ``settings.settings``) and ``import
    src.app.settings`` (including aliases and submodule imports).
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            names = {alias.name for alias in node.names}
            if node.module == "src.app.settings" and "settings" in names:
                return True
            if node.module == "src.app" and "settings" in names:
                return True
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "src.app.settings" or alias.name.startswith("src.app.settings."):
                    return True
    return False


@pytest.mark.parametrize(
    "source",
    [
        "from src.app.settings import settings\n",
        "from src.app.settings import settings as process_settings\n",
        "from src.app import settings\n",
        "from src.app import settings as settings_module\n",
        "import src.app.settings\n",
        "import src.app.settings as settings_module\n",
    ],
)
def test_settings_singleton_detector_covers_import_forms(tmp_path: Path, source: str) -> None:
    """The ratchet must see every spelling that reaches the mutable singleton."""
    probe = tmp_path / "probe.py"
    probe.write_text(source, encoding="utf-8")
    assert _imports_settings_singleton(probe)


def test_settings_singleton_detector_ignores_non_singleton_imports(tmp_path: Path) -> None:
    probe = tmp_path / "probe.py"
    probe.write_text("from src.app.settings import Settings, settings_snapshot\n", encoding="utf-8")
    assert not _imports_settings_singleton(probe)


@pytest.mark.parametrize(
    "path", _python_files(ROOT / "src"), ids=lambda p: p.relative_to(ROOT).as_posix()
)
def test_settings_singleton_imports_are_ratcheted(path: Path) -> None:
    """Only documented bootstrap roots may import the mutable process settings.

    Everything else resolves settings through ``settings_context`` (request,
    Celery task or explicit scope), which keeps one injectable view per
    context. Function-local imports count too.
    """
    relative = path.relative_to(ROOT).as_posix()
    imports_singleton = _imports_settings_singleton(path)
    if relative in SETTINGS_SINGLETON_IMPORT_EXCEPTIONS:
        assert imports_singleton, (
            f"{relative} no longer imports the settings singleton - remove it from "
            "SETTINGS_SINGLETON_IMPORT_EXCEPTIONS"
        )
        return
    assert not imports_singleton, (
        f"{relative} imports the mutable settings singleton. Use "
        "src.app.settings_context.current_settings() (or settings_source() for the "
        "settings owner) instead."
    )
