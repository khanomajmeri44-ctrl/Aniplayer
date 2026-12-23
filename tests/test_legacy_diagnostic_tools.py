"""Run diagnostic wiring with synthetic clients; never execute live entrypoints."""
from __future__ import annotations

import ast
import json
import tempfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from ab_monitor.capabilities.agent import AgentMetadataCapabilities
from ab_monitor.config import AppConfig
from ab_monitor.integrations.capabilities import LegacyCatalogAdapter
from ab_monitor.integrations.legacy import LegacyRuntime, build_runtime
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.agent import AgentService

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("failure", [False, True])
def test_agent_eval_uses_ports_and_always_closes_isolated_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: bool) -> None:
    tree = ast.parse((ROOT / "tools/eval_agent_e2e.py").read_text())
    nodes = [node for node in tree.body if isinstance(node, (ast.ClassDef, ast.FunctionDef)) and node.name in {"StubMonitor", "run_case"}]
    compiled = compile(ast.Module(body=nodes, type_ignores=[]), str(ROOT / "tools/eval_agent_e2e.py"), "exec")
    closed = []
    original_close = LegacyRuntime.close
    def close(runtime: LegacyRuntime) -> None:
        closed.append(runtime.config.root_dir)
        original_close(runtime)
        runtime.repository.engine.dispose()
    monkeypatch.setattr(LegacyRuntime, "close", close)
    config = replace(AppConfig.from_env(), root_dir=tmp_path, state_db=tmp_path / "state.db",
        legacy_module=ROOT / "ab_bangumi_monitor.py")
    model = SimpleNamespace(available=lambda: True,
        chat_tools=lambda *args, **kwargs: {"content": json.dumps({"answer": "synthetic answer", "items": []})},
        chat_json=lambda *args, **kwargs: {}, parse_json_content=json.loads)
    namespace = dict(Any=Any, SimpleNamespace=SimpleNamespace, tempfile=tempfile, replace=replace, Path=Path,
        StateRepository=StateRepository, build_runtime=build_runtime, CONFIG=config,
        AgentMetadataCapabilities=AgentMetadataCapabilities, LegacyCatalogAdapter=LegacyCatalogAdapter,
        AgentService=AgentService, configured_model=lambda *args: model, diagnostic_model_trace=lambda *args: "synthetic",
        AI={}, SNAPSHOT={"items": []}, QB_TORRENTS=[], BGM_SEARCH={"data": []}, CASE_RESULTS=[])
    exec(compiled, namespace)
    def check(*args: Any) -> bool:
        if failure:
            raise RuntimeError("synthetic check failure")
        return True
    if failure:
        with pytest.raises(RuntimeError, match="synthetic check failure"):
            namespace["run_case"]("synthetic", "hello", {"check": check})
    else:
        namespace["run_case"]("synthetic", "hello", {"check": check})
        assert namespace["CASE_RESULTS"] == [("synthetic", True)]
    assert len(closed) == 1
