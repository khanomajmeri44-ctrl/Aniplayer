"""Identity lifecycle I/O scenarios; deterministic synthetic accounts only."""
from __future__ import annotations

import copy
import datetime as dt
import json
from pathlib import Path
from unittest.mock import patch


def scenarios(module, factory, root: Path):
    index = 0

    def entropy(size=32):
        nonlocal index
        index += 1
        return bytes([index]) * size

    results = {}
    with patch.object(module.secrets, 'token_bytes', entropy), patch.object(module.secrets, 'token_hex', lambda size=32: entropy(size).hex()), \
         patch.object(module.time, 'time', lambda: 1_700_000_000), \
         patch.object(module, 'now_iso', lambda: '2023-11-14T22:13:20+00:00'), \
         patch.object(module, 'today', lambda: dt.date(2023, 11, 14)):
        store = factory(root / 'identity.json')
        # 时间冻结的落点: 现代 AuthStore 用 SystemIdentityClock(读模块级
        # time, 上面的 patch 生效), 而 parity 捕获侧的 legacy AuthStore 用
        # IdentityClockCallbacks(timestamp=time.time)——构造时捕获的函数
        # 引用, 模块级 patch 不生效, 曾使 session_expired 再生成时读到真实
        # 时间、产出与重放侧(None)不符的假漂移(2026-11-30 审查实锤)。
        # 直接改写回调时钟, 两种装载路径共用同一冻结时间。
        clock = getattr(store, 'clock', None)
        if type(clock).__name__ == 'IdentityClockCallbacks':
            import dataclasses
            store.clock = dataclasses.replace(
                clock,
                timestamp=lambda: 1_700_000_000,
                iso=lambda: '2023-11-14T22:13:20+00:00',
                date=lambda: dt.date(2023, 11, 14),
            )

        def call(name, operation):
            try:
                value = copy.deepcopy(operation())
            except Exception as exc:
                value = {'exception': type(exc).__name__, 'message': str(exc)}
            results[name] = value

        call('uninitialized', store.public_state)
        for value in [' ab c ', 'ab', 'with/slash', 'viewer.test']:
            call('username:' + value, lambda value=value: store.validate_username(value))
        for value in ['short', 'fixture-password']:
            call('password:' + value, lambda value=value: store.validate_password(value))
        for value in [None, ['agent.use', 'invalid', 'agent.use', ' monitor.view '], 'monitor.view']:
            call('permissions:' + repr(value), lambda value=value: store.validate_permissions(value))
        for value in [-1, 'bad', float('nan'), 100001, '1.23456', 0]:
            call('traffic:' + repr(value), lambda value=value: store.validate_daily_traffic_limit(value))
        admin = store.create_first_user('owner', 'fixture-password')
        call('first_user', lambda: admin)
        call('second_setup_rejected', lambda: store.create_first_user('another', 'fixture-password'))
        viewer = store.create_user('viewer', 'fixture-viewer-password', ['monitor.view', 'agent.use'], 1.5)
        other = store.create_user('other', 'fixture-other-password')
        call('duplicate_user', lambda: store.create_user('VIEWER', 'fixture-password'))
        call('auth_case_insensitive', lambda: store.authenticate('VIEWER', 'fixture-viewer-password'))
        call('wrong_password', lambda: store.authenticate('viewer', 'wrong-password'))
        call('bad_hash', lambda: store.verify_password('fixture-password', 'invalid$hash'))
        call('email_push_unbound', lambda: store.set_user_email_push(viewer['id'], True))
        call('email_binding', lambda: store.set_user_email(viewer['id'], '  Viewer@Example.test '))
        call('email_taken', lambda: store.set_user_email(other['id'], 'viewer@example.test'))
        call('email_lookup', lambda: store.user_by_email(' VIEWER@EXAMPLE.TEST '))
        call('email_push', lambda: store.set_user_email_push(viewer['id'], True))
        call('safe_user', lambda: store.safe_user(viewer))
        call('request_admin_flag_not_authority', lambda: store.is_admin({**viewer, 'is_admin': True}))
        call('public_authenticated', lambda: store.public_state(viewer))
        token = store.make_session(viewer)
        call('session_token', lambda: token)
        call('session_valid', lambda: store.verify_session(token))
        call('session_tampered', lambda: store.verify_session(token + 'x'))
        with patch.object(module.time, 'time', lambda: 1_700_000_000 + store.SESSION_SECONDS + 1):
            if type(clock).__name__ == 'IdentityClockCallbacks':
                import dataclasses
                store.clock = dataclasses.replace(clock, timestamp=lambda: 1_700_000_000 + store.SESSION_SECONDS + 1)
            call('session_expired', lambda: store.verify_session(token))
        store.bump_session_epoch(viewer['id'])
        call('logout_revokes_session', lambda: store.verify_session(token))
        token = store.make_session(viewer)
        store.update_user(viewer['id'], password='fixture-changed-password')
        call('password_revokes_session', lambda: store.verify_session(token))
        call('changed_password_auth', lambda: store.authenticate('viewer', 'fixture-changed-password'))
        call('admin_disable_rejected', lambda: store.update_user(admin['id'], enabled=False))
        call('self_disable_rejected', lambda: store.update_user(viewer['id'], enabled=False, actor_id=viewer['id']))
        call('self_delete_rejected', lambda: store.delete_user(viewer['id'], actor_id=viewer['id']))
        call('last_admin_delete_rejected', lambda: store.delete_user(admin['id']))
        call('unknown_user_rejected', lambda: store.update_user('missing', enabled=False))
        store.record_traffic(viewer, 2048)
        call('traffic_status', lambda: store.traffic_status(viewer))
        call('traffic_remaining', lambda: store.traffic_remaining_bytes(viewer))
        call('admin_unlimited', lambda: store.traffic_remaining_bytes(admin))
        call('session_cookie', lambda: store.session_cookie('fixture-token'))
        call('clear_cookie', store.clear_cookie)
        store.update_user(viewer['id'], enabled=False)
        call('disabled_auth', lambda: store.authenticate('viewer', 'fixture-changed-password'))
        call('delete_other', lambda: store.delete_user(other['id']))
        call('email_clear', lambda: store.clear_user_email(viewer['id']))
        call('users_final', store.list_users)
        call('state_final', lambda: store.data)
        call('state_disk', lambda: json.loads(store.path.read_text()))
        legacy = root / 'historical.json'
        legacy.write_text(json.dumps({'version': 1, 'session_secret': 'fixture-historical-secret', 'extension': {'kept': True},
                                     'users': [{'id': 'admin-historical', 'username': 'older'}, {'id': 'user-historical', 'username': 'olduser', 'permissions': ['monitor.view', 'invalid'], 'extension': 'kept'}]}))
        historical = factory(legacy)
        call('historical_normalized', lambda: historical.data)
        corrupt = root / 'corrupt.json'
        corrupt.write_text('{invalid')
        broken = factory(corrupt)
        call('corrupt_public', broken.public_state)
        call('corrupt_refuses_replacement_admin', lambda: broken.create_first_user('replacement', 'fixture-password'))
    return results
