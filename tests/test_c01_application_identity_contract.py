from __future__ import annotations

import ast
from pathlib import Path

from tests.c01_application_identity import resolve_c01_session_factory


class _Request:
    def __init__(self, application_factory=None):
        self.application_factory = application_factory
        self.requested = []

    def getfixturevalue(self, name):
        self.requested.append(name)
        assert name == "application_session_factory"
        return self.application_factory


def test_c01_session_factory_defaults_to_bootstrap_without_resolving_app_fixture():
    bootstrap = object()
    request = _Request()

    selected = resolve_c01_session_factory(request, bootstrap, enabled=False)

    assert selected is bootstrap
    assert request.requested == []


def test_c01_session_factory_resolves_application_fixture_only_when_enabled():
    bootstrap = object()
    application = object()
    request = _Request(application)

    selected = resolve_c01_session_factory(request, bootstrap, enabled=True)

    assert selected is application
    assert request.requested == ["application_session_factory"]


def test_c01_scenario_routes_every_application_service_through_selected_factory():
    source = Path("tests/test_c01_intake_to_operator_update.py").read_text(
        encoding="utf-8"
    )
    tree = ast.parse(source)
    expected = {
        "TaskRuntime",
        "StateAssessmentBuilder",
        "StrategyService",
        "PlanService",
        "TaskDispatcher",
        "OperatorApplicationAdapter",
    }
    actual = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in expected:
                actual[node.func.id] = node.args[0]

    assert set(actual) == expected
    assert all(
        isinstance(argument, ast.Name)
        and argument.id == "c01_session_factory"
        for argument in actual.values()
    )


def test_c01_opt_in_also_enables_loopback_only_network_guard():
    source = Path("tests/conftest.py").read_text(encoding="utf-8")
    assert 'WATCH_C01_USE_APPLICATION_TEST_IDENTITY' in source
    assert 'install_loopback_only_network_guard(monkeypatch)' in source


def test_c01_scenario_is_skipped_outside_its_on_demand_wrapper():
    scenario = Path("tests/test_c01_intake_to_operator_update.py").read_text(
        encoding="utf-8"
    )
    wrapper = Path(
        "scripts/verification/C-01-one-source-evidence-on-demand.ps1"
    ).read_text(encoding="utf-8")
    assert "pytest.mark.skipif" in scenario
    assert "WATCH_C01_ON_DEMAND_EXECUTION" in scenario
    assert "WATCH_C01_ON_DEMAND_EXECUTION = '1'" in wrapper
    assert "C01_ON_DEMAND_EXECUTION_GATE=ENABLED" in wrapper
