"""Observe real assembly for test injection, without extending Runtime's API.

Production callers never receive this registry or a ServiceGraph. Tests that
need to replace a provider retain the exact assembled owner instead of adding a
Monitor backdoor to Runtime. The capture does not replace any implementation.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any
from unittest.mock import patch

from ab_monitor.runtime import factory


@dataclass
class AssemblyObservation:
    graph: Any
    identity: Any
    jobs: Any


_observations: list[AssemblyObservation] = []


@contextmanager
def capture_runtime_assembly():
    original = factory.ServiceGraph

    def construct(*args, **kwargs):
        graph = original(*args, **kwargs)
        _observations.append(AssemblyObservation(graph, args[4], args[5]))
        return graph

    start = len(_observations)
    with patch.object(factory, 'ServiceGraph', construct):
        try:
            yield
        finally:
            del _observations[start:]


def observation_for(runtime):
    matches = [row for row in _observations if row.graph.repository is runtime.repository]
    assert len(matches) == 1, 'runtime was not assembled under the test capture'
    return matches[0]


def graph_for(runtime):
    return observation_for(runtime).graph


def identity_for(runtime):
    return observation_for(runtime).identity


def jobs_for(runtime):
    return observation_for(runtime).jobs


def job_store_for(runtime):
    # Persistence fixtures inspect the actual assembled store; production roles
    # deliberately have no operation exposing this dictionary or its lock.
    return jobs_for(runtime)._store


def install_metadata_transport(runtime, transport):
    owner = graph_for(runtime).clients.metadata
    owner.network = replace(owner.network, opener=transport)


def install_catalog_transport(runtime, transport):
    graph = graph_for(runtime)
    graph.clients.catalog.transport = transport
    graph.clients.covers.transport = transport
    graph.clients = replace(graph.clients, mikan_transport=transport)


def publish_catalog_snapshot(runtime, payload: dict[str, Any]) -> None:
    """Publish a fresh fixture through the same store used by web and worker.

    A payload assigned without its timestamp is immediately stale. A real
    background rebuild could then replace it between related playback requests.
    """
    snapshot = runtime.catalog_snapshot
    snapshot.store.save(payload, snapshot.clock.time())
    assert snapshot.try_adopt_persisted_status()
