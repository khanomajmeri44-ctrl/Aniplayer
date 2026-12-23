"""Controlled observations of the actual old follow and notification rules."""
from __future__ import annotations

import copy
import threading
from types import SimpleNamespace

FOLLOW_METHODS = ['_user_follow_id', '_user_follow_store', '_user_follow_keys', 'annotate_user_follows',
                  '_set_user_follow_keys', '_remove_user_follow_keys', 'record_user_mikan_follow',
                  'remove_user_mikan_follow_if_job', 'user_follow_payload']
NOTIFICATION_METHODS = ['episode_release_signature', 'sweep_episode_release_notifications',
                        '_append_episode_release_entries', 'notifications_payload', 'mark_notifications_read']


class MemoryCache:
    def __init__(self):
        self.items = {}
        self.writes = []
        self.failed_sections = set()

    def get_any(self, namespace, key):
        return copy.deepcopy(self.items.get((namespace, str(key))))

    def set(self, namespace, key, value):
        if namespace in self.failed_sections:
            raise OSError('fixture cache failure')
        self.items[namespace, str(key)] = copy.deepcopy(value)
        self.writes.append([namespace, str(key)])

    def update(self, namespace, key, mutate):
        value = mutate(self.get_any(namespace, key))
        self.set(namespace, key, value)
        return copy.deepcopy(value)


def legacy_services(core, cache, users, forward, lookup):
    class Harness:
        EPISODE_RELEASE_FEED_LIMIT = core.Monitor.EPISODE_RELEASE_FEED_LIMIT
        EPISODE_RELEASE_FEED_TTL_SECONDS = core.Monitor.EPISODE_RELEASE_FEED_TTL_SECONDS
    for name in FOLLOW_METHODS + NOTIFICATION_METHODS:
        setattr(Harness, name, getattr(core.Monitor, name))
    monitor = Harness()
    monitor.cache = cache
    monitor.auth = SimpleNamespace(list_users=users)
    monitor.notify_sweep_lock = threading.Lock()
    monitor.episode_release_forwarder = forward
    monitor.status_item_by_id = lookup
    core.now_iso = lambda: '2026-10-06T00:00:00+00:00'
    core.time = SimpleNamespace(time=lambda: 1791244800.0)
    return monitor, monitor


def scenarios(core, factory):
    observations = {}
    def observe(name, action):
        try:
            observations[name] = {'value': copy.deepcopy(action())}
        except Exception as exc:
            observations[name] = {'error': type(exc).__name__, 'message': str(exc)}
    cards = {19: {'id': 19, 'title': 'Fixture show', 'rss_link': 'https://mikanani.me/RSS/Bangumi?bangumiId=2968',
                  'cover_remote': 'https://fixture.test/cover.jpg'}}
    cache = MemoryCache()
    forwards = []
    user_listing_fails = False
    forwarding_fails = False
    def users():
        if user_listing_fails:
            raise OSError('fixture user listing failure')
        return [{'id': 'u1', 'username': 'alice'}, {'id': 'u2', 'username': 'bob'}]
    def forward(owner, entry):
        if forwarding_fails:
            raise OSError('fixture forwarding failure')
        forwards.append([owner, copy.deepcopy(entry)])
    follows, notifications = factory(core, cache, users, forward, lambda value: copy.deepcopy(cards.get(value)))
    for index, card in enumerate([{}, cards[19], {'id': 'invalid', 'rss_link': 'https://fixture.test/rss'},
                                  {'id': 20, 'rss_link': ''}, {'id': '19', 'rss_link': cards[19]['rss_link']}]):
        observe(f'identity-{index}', lambda card=card: core.user_follow_identity_keys(card))
        observe(f'card-keys-{index}', lambda card=card: core.user_follow_card_keys(card))
    observe('empty-owner-rejected', lambda: follows._user_follow_store({}))
    observe('no-user-annotation', lambda: follows.annotate_user_follows({'items': [cards[19]]}, None))
    observe('manual-follow', lambda: follows.user_follow_payload({'bangumi_id': 19, 'follow': True}, {'id': 'u1'}))
    observe('other-user-not-followed', lambda: follows.annotate_user_follows({'items': [copy.deepcopy(cards[19])]}, {'id': 'u2'}))
    observe('missing-card-rejected', lambda: follows.user_follow_payload({'bangumi_id': 20, 'follow': True}, {'id': 'u1'}))
    observe('bad-card-id-rejected', lambda: follows.user_follow_payload({'bangumi_id': 0}, {'id': 'u1'}))
    follows.record_user_mikan_follow('u1', 2968, 'Fixture show', source_job_id='fixture-job')
    follows.record_user_mikan_follow('u2', 9999, 'Other show')
    observe('subscription-follow-store', lambda: follows._user_follow_store('u1'))
    follows.remove_user_mikan_follow_if_job('u1', 2968, 'different-job')
    observe('unrelated-job-retains-follow', lambda: follows._user_follow_keys('u1') == set(follows._user_follow_store('u1')['items']))
    def payload(numbers):
        card = copy.deepcopy(cards[19])
        card['episode_statuses'] = [{'episode': value, 'status': 'complete'} for value in numbers]
        return {'items': [card]}
    observe('signature-filter', lambda: notifications.episode_release_signature([{}, {'episode': 'x', 'status': 'complete'},
                                                                               {'episode': 12.5, 'status': 'complete'},
                                                                               {'episode': 2, 'status': 'missing'}, {'episode': 1, 'status': 'complete'}]))
    notifications.sweep_episode_release_notifications(payload([1]))
    observe('first-sweep-no-feed', lambda: notifications.notifications_payload({'id': 'u1'}))
    observe('first-sweep-no-forward', lambda: forwards)
    notifications.sweep_episode_release_notifications(payload([1, 2]))
    observe('new-release-feed', lambda: notifications.notifications_payload({'id': 'u1'}))
    observe('other-user-empty-feed', lambda: notifications.notifications_payload({'id': 'u2'}))
    observe('new-release-forward', lambda: forwards)
    notifications.sweep_episode_release_notifications(payload([1, 2]))
    observe('same-sweep-dedup-feed', lambda: notifications.notifications_payload({'id': 'u1'}))
    observe('same-sweep-no-extra-forward', lambda: forwards)
    entry_id = notifications.notifications_payload({'id': 'u1'})['items'][0]['id']
    observe('mark-other-user-id-isolated', lambda: notifications.mark_notifications_read({'ids': [entry_id]}, {'id': 'u2'}))
    observe('mark-specific-read', lambda: notifications.mark_notifications_read({'ids': [entry_id]}, {'id': 'u1'}))
    notifications.sweep_episode_release_notifications(payload([1, 2, 12.5]))
    observe('decimal-release-feed', lambda: notifications.notifications_payload({'id': 'u1'}))
    observe('mark-all-read', lambda: notifications.mark_notifications_read({'mark_all': True}, {'id': 'u1'}))
    follows.remove_user_mikan_follow_if_job('u1', 2968, 'fixture-job')
    observe('matching-job-removes-subscribe-key', lambda: follows._user_follow_store('u1'))
    observe('manual-unfollow', lambda: follows.user_follow_payload({'bangumi_id': 19, 'follow': False}, {'id': 'u1'}))
    before = len(cache.writes)
    for _ in range(100):
        notifications.notifications_payload({'id': 'u1'})
        follows.annotate_user_follows({'items': [copy.deepcopy(cards[19])]}, {'id': 'u1'})
    observe('hundred-ordinary-reads-write-count', lambda: len(cache.writes) - before)
    cache.items['notify_feed', 'u1'] = {'other': 'fixture-extension', 'items': [None, {'id': 'valid', 'read': False}, 'invalid']}
    observe('malformed-feed-filtered', lambda: notifications.notifications_payload({'id': 'u1'}))
    observe('mark-read-preserves-extension', lambda: notifications.mark_notifications_read({'mark_all': True}, {'id': 'u1'}))
    follows.record_user_mikan_follow('u1', 2968, 'Fixture show')
    notifications.sweep_episode_release_notifications(payload([1, 2, 12.5]))
    user_listing_fails = True
    observe('listing-failure-isolated', lambda: notifications.sweep_episode_release_notifications(payload([1, 2, 3, 12.5])))
    user_listing_fails = False
    forwarding_fails = True
    observe('forwarding-failure-isolated', lambda: notifications.sweep_episode_release_notifications(payload([1, 2, 3, 12.5])))
    observe('forwarding-failure-keeps-persisted-feed', lambda: notifications.notifications_payload({'id': 'u1'}))
    forwarding_fails = False
    cache.failed_sections.add('notify_feed')
    prior_forward_count = len(forwards)
    observe('feed-write-failure-isolated', lambda: notifications.sweep_episode_release_notifications(payload([1, 2, 3, 4, 12.5])))
    observe('failed-feed-does-not-forward', lambda: len(forwards) - prior_forward_count)
    cache.failed_sections.clear()
    cache.items['notify_feed', 'u1'] = {'items': [{'id': f'old-{i}', 'created_at': '2026-10-05T00:00:00+00:00', 'read': False} for i in range(60)] + [{'id': 'expired', 'created_at': '1970-01-01T00:00:00+00:00', 'read': False}]}
    notifications._append_episode_release_entries(['u1'], cards[19], [5])
    observe('feed-limit-and-ttl', lambda: {'count': len(cache.items['notify_feed', 'u1']['items']), 'expired_kept': any(row.get('id') == 'expired' for row in cache.items['notify_feed', 'u1']['items']), 'new_first': cache.items['notify_feed', 'u1']['items'][0]['episodes']})
    # JSON fixture preserves tuple/list output equivalently.
    import json
    return json.loads(json.dumps(observations))
