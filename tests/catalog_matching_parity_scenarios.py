"""Controlled transcripts for the genuine subject-matching owner."""
from __future__ import annotations

import copy

base={'id':1,'official_title':'星の旅','title_raw':'Starlight Journey','season_raw':'S2','rss_link':''}

scenarios=[
 ('override-id',{'override':{'1':101},'subject':{'id':101,'name':'星の旅'}}),
 ('override-title',{'override':{'星の旅':102},'subject':{'id':102}}),
 ('override-invalid',{'override':{'1':'bad'}}),
 ('override-empty-search',{'override':{'1':103},'search':{'data':[{'id':201,'name':'星の旅'}]}}),
 ('mikan-direct',{'rss':'https://mikanani.me/RSS/Bangumi?bangumiId=88','detail':{'bangumi':{'id':301}},'subject':{'id':301}}),
 ('mikan-fallback',{'rss':'https://mikanani.me/RSS/Bangumi?bangumiId=88','detail':{'title':'fallback','bangumi':{'id':'301','rating_score':7.1,'rating_total':9,'rank':25}}}),
 ('mikan-subject-error-fallback',{'rss':'https://mikanani.me/RSS/Bangumi?bangumiId=88','detail':{'bangumi':{'id':301}},'subject_error':'subject unavailable'}),
 ('mikan-detail-error-search',{'rss':'https://mikanani.me/RSS/Bangumi?bangumiId=88','detail_error':'detail unavailable','search':{'data':[{'id':501,'name':'星の旅'}]}}),
 ('mikan-detail-error-empty',{'rss':'https://mikanani.me/RSS/Bangumi?bangumiId=88','detail_error':'detail unavailable'}),
 ('mikan-fallback-search-error',{'rss':'https://mikanani.me/RSS/Bangumi?bangumiId=88','detail':{'bangumi':{'id':301}},'search_error':'search unavailable'}),
 ('search-error',{'search_error':'search unavailable'}),
 ('search-list',{'search':[{'id':601,'name':'星の旅'}]}),
 ('search-empty',{}),
 ('search-malformed',{'search':'unexpected'}),
 ('search-candidate-filter',{'search':{'data':[None,{}, {'id':0,'name':'星の旅'}, {'id':701,'name_cn':'星の旅'}]}}),
 ('search-first-eight',{'search':{'data':[{'id':i+1,'name':'different'} for i in range(8)]+[{'id':999,'name':'星の旅'}]}}),
 ('search-alias',{'search':{'data':[{'id':801,'name':'other','infobox':[None,{'value':['星の旅']},{'value':'星の旅'}]}]}}),
 ('query-dedup',{'ab':{'title_raw':'星の旅','season_raw':''}}),
 ('query-none',{'ab':{'official_title':'','title_raw':'','season_raw':''}}),
 ('mikan-invalid-id-search',{'rss':'https://mikanani.me/RSS/Bangumi?bangumiId=88','detail':{'bangumi':{'id':'bad'}},'search':[{'id':901,'name':'星の旅'}]}),
]

SCORE_CASES = [
    ({'name': '星の旅'}, {'official_title': '星の旅'}, ''),
    ({'name_cn': '星の旅'}, {}, '星の旅'),
    ({'name': 'other', 'infobox': [{'value': '星の旅'}]}, {'title_raw': '星の旅'}, ''),
    ({'name': '星の旅'}, {'official_title': '星の旅 第二季'}, ''),
    ({'name': 'abcdef'}, {}, 'abcxyz'),
    ({'name': 'aaaaab'}, {}, 'aaaac'),
    ({'name': ''}, {'official_title': '星の旅'}, ''),
    ({'name': '星の旅'}, {}, ''),
    ({'name': 'other', 'infobox': [{'value': ['星の旅']}, None]}, {'official_title': '星の旅'}, ''),
    ({'name': 'Other', 'infobox': {'value': '星の旅'}}, {'official_title': '星の旅'}, ''),
    ({'name': 'Star-Light Journey'}, {'title_raw': 'STAR LIGHT JOURNEY'}, ''),
]


class Provider:
    def __init__(self, config, trace):
        self.config, self.trace = config, trace

    def call(self, name, value, force_refresh=False):
        self.trace.append([name, value, force_refresh])
        key = {'subject': 'subject', 'search_subject': 'search', 'detail': 'detail'}[name]
        if self.config.get(key + '_error'):
            raise ValueError(self.config[key + '_error'])
        return copy.deepcopy(self.config.get(key, {} if key != 'subject' else None))

    def subject(self, value, force_refresh=False):
        return self.call('subject', value, force_refresh)

    def search_subject(self, value, force_refresh=False):
        return self.call('search_subject', value, force_refresh)

    def detail(self, value, force_refresh=False):
        return self.call('detail', value, force_refresh)


def legacy_factory(core, provider):
    monitor = core.Monitor.__new__(core.Monitor)
    monitor.bgm = monitor.mikan = provider
    return monitor


def observations(core, factory, scorer):
    result = {'matches': {}, 'scores': []}
    for name, config in scenarios:
        trace = []
        service = factory(core, Provider(config, trace))
        ab = copy.deepcopy(base)
        ab.update(config.get('ab', {}))
        ab['rss_link'] = config.get('rss', '')
        try:
            choice = service.choose_subject(ab, config.get('override', {}), True)
            error = None
        except Exception as exc:
            choice, error = None, f'{type(exc).__name__}: {exc}'
        result['matches'][name] = {'trace': trace, 'result': choice, 'error': error}
    for candidate, ab, query in SCORE_CASES:
        result['scores'].append(scorer(candidate, ab, query))
    return result
