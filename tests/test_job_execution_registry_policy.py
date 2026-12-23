from dataclasses import replace

import pytest
from ab_monitor.jobs.registry import ExecutionSpec, JobExecutionRegistry, default_execution_specs

TYPES = ('subscribe', 'upload_finalize', 'agent_search', 'agent_download', 'quark_fetch',
         'quark_netdisk_fetch', 'pikpak_retrieve', 'pikpak_cleanup', 'media_scan', 'acoustic_scan', 'series_review', 'ai_subtitle',
         'ai_subtitle_batch', 'hardsub')


def specs():
    return default_execution_specs({kind: lambda *_: None for kind in TYPES})


def test_registered_types_have_explicit_no_deadline_and_separate_stopping_policies():
    registry = JobExecutionRegistry()
    for spec in specs():
        registry.register(spec)
    rows = registry.describe()
    assert {row['job_type'] for row in rows} == set(TYPES)
    assert all(row['total_deadline_seconds'] is None for row in rows)
    assert all(row['user_cancel_policy'] == 'record_ownership_stage' for row in rows)
    assert all(row['worker_stop_policy'] == 'cooperative' for row in rows)
    assert all(row['lease_loss_policy'] == 'revoke' for row in rows)
    media = registry.require('media_scan')
    assert media.mode == 'self_threaded' and media.concurrency_group == 'media_scan' and media.concurrency_limit == 1
    assert registry.types_by_mode('self_threaded') == {'media_scan', 'acoustic_scan'}
    assert {row['job_type'] for row in rows if row['priority_class'] == 'coordinator'} == {'ai_subtitle_batch'}
    assert registry.require('ai_subtitle').priority_class == 'batch'
    assert len(registry.types_by_mode('threaded')) == 12
    assert registry.types_by_mode('inline') == frozenset()
    assert registry.require('upload_finalize').cancelable is False
    assert registry.require('upload_finalize').worker_stop_policy == 'cooperative'


@pytest.mark.parametrize('changes', [
    {'mode': ''}, {'mode': 'inline'}, {'mode': 'self_threaded'},
    {'mode': 'self_threaded', 'concurrency_group': 'scan', 'concurrency_limit': 2},
    {'concurrency_group': 'scan'}, {'concurrency_limit': 1},
    {'total_deadline_seconds': 120}, {'user_cancel_policy': ''}, {'worker_stop_policy': 'uncancelable'},
    {'lease_loss_policy': 'continue'},
])
def test_registry_rejects_missing_or_contradictory_execution_policy(changes):
    registry = JobExecutionRegistry()
    with pytest.raises((ValueError, TypeError)):
        registry.register(replace(ExecutionSpec('example', lambda *_: None, 'threaded'), **changes))
    assert registry.types == ()


def test_missing_handler_is_rejected_with_explicit_policy_error():
    with pytest.raises(ValueError, match='handler'):
        default_execution_specs({'subscribe': lambda *_: None})
