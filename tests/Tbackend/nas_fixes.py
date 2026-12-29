"""Regression tests for the fixes on the nas-fixes branch."""

import logging
import unittest
from asyncio import run
from io import StringIO
from multiprocessing import get_context
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from backend.base.definitions import SpecialVersion
from backend.base.file_extraction import extract_filename_data


def _emit_many(queue, amount):
    from backend.internals.server import MPWebSocketQueue
    manager = MPWebSocketQueue(queue, write_only=True)
    for i in range(amount):
        manager._publish({'method': 'noop', 'data': 'x' * 200, 'i': i})


def _volume(title, year, special_version=SpecialVersion.NORMAL, number=1):
    return SimpleNamespace(
        id=1, title=title, alt_title=None, year=year, volume_number=number,
        special_version=special_version
    )


def _issues(*numbers):
    return [SimpleNamespace(calculated_issue_number=float(n)) for n in numbers]


def _match(volume, release, years, issue=None):
    from backend.implementations import matching
    result = {
        **extract_filename_data(release),
        'link': 'x', 'display_title': release, 'source': 'Usenet (T)'
    }
    with patch.object(matching, 'blocklist_contains', return_value=None):
        return matching.check_search_result_match(
            result, volume, _issues(*years), years, issue
        )


class startup_freeze(unittest.TestCase):
    def test_events_without_web_client(self):
        """A subprocess can send more than a pipe's worth of events when no
        browser ever connected."""
        from backend.internals import server as s
        ctx = get_context('spawn')
        with patch.object(s, 'SimpleQueue', ctx.SimpleQueue):
            srv = s.Server()

        outcome = {}

        class FakeWaitress:
            def run(self):
                queue = s.WebSocket().client_manager.queue
                p = ctx.Process(target=_emit_many, args=(queue, 2000))
                p.start()
                p.join(20)
                outcome['finished'] = not p.is_alive()
                p.kill()

        with patch.object(s, 'create_server', return_value=FakeWaitress()):
            srv.run('127.0.0.1', 5656, '')
        self.assertTrue(outcome['finished'], 'subprocess blocked')


class subtitles(unittest.TestCase):
    phoebe = "Phoebe and Her Unicorn: A Heavenly Nostrils Chronicle"
    tpb = SpecialVersion.TPB

    def test_moved_subtitle(self):
        r = "Phoebe.and.Her.Unicorn.v01-A.Heavenly.Nostrils.Chronicle.2014.digital.Salem-Empire"
        self.assertTrue(
            _match(_volume(self.phoebe, 2014, self.tpb), r, {1.0: 2014})['match'])

    def test_later_book_in_series(self):
        r = "Phoebe.and.Her.Unicorn.v02-Unicorn.on.a.Roll.2015.digital.Salem-Empire"
        v = _volume("Phoebe and Her Unicorn: Unicorn on a Roll", 2015, self.tpb)
        self.assertTrue(_match(v, r, {1.0: 2015})['match'])
        self.assertFalse(
            _match(_volume(self.phoebe, 2014, self.tpb), r, {1.0: 2014})['match'])

    def test_series_sharing_a_main_title_stay_apart(self):
        fim = _volume("My Little Pony: Friendship Is Magic", 2012)
        plain = _volume("My Little Pony", 2022)
        for v, r, y in (
            (fim, "My Little Pony 008 (2023) (digital) (Salem-Empire)", {8.0: 2013}),
            (fim, "My Little Pony 008 (digital)", {8.0: 2013}),
            (plain, "My Little Pony - Friendship is Magic 008 (2023)", {8.0: 2023}),
            (_volume("My Little Pony: Generations", 2022, self.tpb),
             "My.Little.Pony.v04-Sister.Switch.2023.digital", {1.0: 2022}),
        ):
            with self.subTest(v=v.title, r=r):
                self.assertFalse(_match(v, r, y)['match'])
        self.assertTrue(_match(
            plain, "My Little Pony 008 (2023) (digital) (Salem-Empire)",
            {8.0: 2023}, 8.0)['match'])


class collected_volumes(unittest.TestCase):
    def covered(self, release, special_version, issue_id=None):
        from backend.features import download_queue as dq
        handler = object.__new__(dq.DownloadHandler)
        volume = MagicMock()
        volume.get_data.return_value = _volume('T', 2023, special_version)
        with patch.object(dq, 'NzbDownload', side_effect=dq.LinkBroken('x')) as nzb, \
                patch.object(dq, 'Volume', return_value=volume, create=True), \
                patch.object(dq, 'Issue'), \
                patch.object(handler, 'link_in_queue', return_value=False):
            run(handler.add('http://x/1', 1, issue_id, False, 'Usenet (T)', release))
        return nzb.call_args.kwargs['covered_issues']

    def test_volume_as_issue(self):
        r = "My.Little.Pony.v04-Sister.Switch.2024.digital.Salem-Empire"
        self.assertEqual(
            self.covered(r, SpecialVersion.VOLUME_AS_ISSUE), 4.0)

    def test_normal_issue_unchanged(self):
        self.assertEqual(self.covered(
            "My Little Pony 008 (2023) (digital)", SpecialVersion.NORMAL), 8.0)

    def test_tpb_unchanged(self):
        self.assertIsNone(self.covered(
            "Saga v01 (2012) (digital)", SpecialVersion.TPB))


class issue_queries(unittest.TestCase):
    def test_queries(self):
        from backend.features.search import create_newznab_issue_queries as q
        self.assertEqual(q('My Little Pony', '8', 2023), (
            'My Little Pony 008 (2023)', 'My Little Pony 008', 'My Little Pony'))
        self.assertEqual(q('T', '1.5', None), ('T 1.5', 'T'))

    def test_only_newznab_gets_them(self):
        from backend.features import search as s
        seen = {'nzb': [], 'gc': []}

        async def nzb(self, session):
            seen['nzb'].append(self.query)
            return []

        async def gc(self, session):
            seen['gc'].append(self.query)
            return []

        with patch.object(s.SearchNewznab, 'search', nzb), \
                patch.object(s.SearchGetComics, 'search', gc), \
                patch.object(s, 'AsyncSession', MagicMock()) as ssn:
            ssn.return_value.__aenter__ = AsyncMock()
            ssn.return_value.__aexit__ = AsyncMock(return_value=False)
            run(s.search_multiple_queries('a', newznab_queries=('b',)))
            run(s.search_multiple_queries('c'))
        self.assertEqual(seen, {'nzb': ['b', 'c'], 'gc': ['a', 'c']})

    def test_collected_book_with_subtitle(self):
        from backend.features import search as s
        volume = MagicMock()
        volume.get_data.return_value = _volume(
            "Phoebe and Her Unicorn: A Heavenly Nostrils Chronicle",
            2014, SpecialVersion.TPB)
        volume.get_issues.return_value = []
        search = AsyncMock(return_value=[])
        with patch.object(s, 'Volume', return_value=volume), \
                patch.object(s, 'search_multiple_queries', search):
            s.manual_search(1)
        self.assertNotIn('Phoebe and Her Unicorn', search.call_args.args)
        self.assertIn('Phoebe and Her Unicorn',
                      search.call_args.kwargs['newznab_queries'])


class log_redaction(unittest.TestCase):
    def test_all_formatters(self):
        import logging.config
        from backend.base.logging import LOGGING_CONFIG
        for name in LOGGING_CONFIG['formatters']:
            out = StringIO()
            conf = {
                'version': 1, 'disable_existing_loggers': False,
                'formatters': LOGGING_CONFIG['formatters'],
                'handlers': {'h': {'class': 'logging.StreamHandler',
                                   'formatter': name, 'stream': out}},
                'loggers': {'redact': {'handlers': ['h'], 'level': 'DEBUG',
                                       'propagate': False}}
            }
            logging.config.dictConfig(conf)
            log = logging.getLogger('redact')
            log.info('Adding: https://x/api?t=get&id=abc&apikey=SECRET1')
            log.info("Changed: %s", {'comicvine_api_key': 'SECRET2', 'port': 1})
            log.info('Setting api key regenerated: SECRET3')
            try:
                raise ValueError('url: /api?apikey=SECRET4&q=pony')
            except ValueError:
                log.exception('Failed: ')
            text = out.getvalue()
            with self.subTest(formatter=name):
                self.assertNotIn('SECRET', text)
                for kept in ('id=abc', "'port': 1", 'q=pony'):
                    self.assertIn(kept, text)

    def test_percent_encoded(self):
        from backend.base.logging import RedactingFormatter
        for line, expected in {
            'u=https%3A%2F%2Fx%2Fapi%3Fapikey%3DSECRET%26id%3Dabc':
            'u=https%3A%2F%2Fx%2Fapi%3Fapikey%3D[REDACTED]%26id%3Dabc',
            'apikey%3dSECRET%26id%3dabc': 'apikey%3d[REDACTED]%26id%3dabc',
            'api_key%253DSECRET%2526id%253Dabc':
            'api_key%253D[REDACTED]%2526id%253Dabc',
            'apikey=SEC%2BRET&id=abc': 'apikey=[REDACTED]&id=abc',
            '%3Ft%3Dget%26r%3DSECRET%26i%3D1': '%3Ft%3Dget%26r%3D[REDACTED]%26i%3D1',
            'title=100%25 Pony&year%3D2023': 'title=100%25 Pony&year%3D2023',
        }.items():
            record = logging.LogRecord('x', 20, '', 0, line, None, None)
            with self.subTest(line=line):
                self.assertEqual(
                    RedactingFormatter('%(message)s').format(record), expected)


if __name__ == '__main__':
    unittest.main()
