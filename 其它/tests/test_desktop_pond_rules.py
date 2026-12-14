"""Exercise the native pond without a browser, user database, device or network."""

import hashlib
import json
import tempfile
import unittest
from collections import Counter
from copy import deepcopy
from pathlib import Path

from reviewdesk.workbench_store import WorkbenchStore
from reviewdesk_desktop.pond_rules import (
    CATALOG,
    ITEMS,
    QUALITIES,
    advance,
    draw_catch,
    phase,
    validate_state,
)

_EMPTY = {'biteAt': None, 'records': {}, 'lastCatch': None}


def _rolls(*values):
    return iter(values).__next__


class PondRuleTests(unittest.TestCase):
    def test_same_catalogue_and_weights_as_web_release(self):
        # Digest of the ordered catalog and qualities exports from web/src/fishing.js.
        data = json.dumps({'catalog': CATALOG, 'qualities': QUALITIES}, ensure_ascii=False, sort_keys=True)
        self.assertEqual(hashlib.sha256(data.encode()).hexdigest(),
                         '2d9a69e4bd4d25fa35d925fc725db61c7a7cd4e7853470ba424a39a64288dc6a')
        self.assertEqual([q['weight'] for q in QUALITIES], [40, 28, 18, 10, 4])
        self.assertEqual(len(ITEMS), 120)
        self.assertEqual(len({item['name'] for item in CATALOG}), 120)
        self.assertEqual(Counter(item['category'] for item in CATALOG), {'游鱼': 52, '水族': 30, '拾遗': 38})

    def test_all_items_reachable_with_exact_boundaries_and_size_rounding(self):
        start = 0
        for grade in QUALITIES:
            pool = [item for item in CATALOG if item['quality'] == grade['id']]
            roll = (start + grade['weight'] / 2) / 100
            self.assertEqual(draw_catch(_rolls(start / 100, 0, 0))['id'], pool[0]['id'])
            for i, item in enumerate(pool):
                with self.subTest(name=item['name']):
                    which = (i + .5) / len(pool)
                    self.assertEqual(draw_catch(_rolls(roll, which, 0)),
                                     {'id': item['id'], 'size': item['minSize']})
                    self.assertEqual(draw_catch(_rolls(roll, which, .999999))['size'], item['maxSize'])
            start += grade['weight']
            self.assertEqual(draw_catch(_rolls((start - .001) / 100, .999999, 0))['id'], pool[-1]['id'])
        self.assertEqual(draw_catch(_rolls(0, 0, .75)), {'id': 'crucian', 'size': 23.3})

    def test_cast_uses_milliseconds_and_wait_cannot_award_a_catch(self):
        now = 1_799_000_000_000
        self.assertEqual(phase(_EMPTY, now), 'idle')
        for roll, delay in ((0, 15_000), (.5, 25_000), (.999999, 35_000)):
            state = advance(_EMPTY, now, _rolls(roll))
            self.assertEqual(state['biteAt'], now + delay)
            self.assertEqual(phase(state, now + delay - 1), 'waiting')
            with self.assertRaises(ValueError):
                advance(state, now + delay - 1, _rolls())
            self.assertEqual(phase(state, now + delay), 'ready')
            self.assertEqual(phase(state, now + 86_400_000), 'ready')
            self.assertEqual(state['records'], {})
        self.assertIsNone(_EMPTY['biteAt'])

    def test_repeat_catches_keep_maximum_and_never_mutate_previous_revision(self):
        state = _EMPTY
        for i, (roll, current, best) in enumerate(((.5, 18.5, 18.5), (0, 9, 18.5), (.99, 27.8, 27.8)), 1):
            original = deepcopy(state)
            cast = advance(state, 0, _rolls(0))
            self.assertEqual(cast['lastCatch'], original['lastCatch'])
            caught = advance(cast, 15_000, _rolls(0, 0, roll))
            self.assertEqual(state, original)
            self.assertEqual(cast['records'], original['records'])
            self.assertIsNone(caught['biteAt'])
            self.assertEqual(caught['lastCatch'], {'id': 'crucian', 'size': current})
            self.assertEqual(caught['records'], {'crucian': {'count': i, 'best': best}})
            state = caught

    def test_reopen_web_store_and_conflicting_reel_only_awards_one_result(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        web = WorkbenchStore(root)
        self.assertEqual(web.fishing_save()['state'], _EMPTY)
        saved = {'biteAt': 1500, 'records': {'old-boot': {'count': 3, 'best': 28.5}},
                 'lastCatch': {'id': 'old-boot', 'size': 18.4}}
        web.fishing_save(0, saved)
        desktop = WorkbenchStore(root)
        pending = desktop.fishing_save()
        self.assertEqual(pending['state'], saved)
        result = desktop.fishing_save(pending['revision'], advance(saved, 1500, _rolls(0, 0, 0)))
        self.assertFalse(result['conflict'])
        self.assertEqual(result['state']['records']['old-boot'], saved['records']['old-boot'])
        self.assertEqual(result['state']['records']['crucian'], {'count': 1, 'best': 9})
        conflict = web.fishing_save(pending['revision'], advance(saved, 1800, _rolls(.99, .5, 0)))
        self.assertEqual(conflict, {**result, 'conflict': True})
        self.assertEqual(WorkbenchStore(root).fishing_save(), result)

    def test_invalid_and_future_saves_do_not_generate_a_replacement(self):
        for record in ({'count': True, 'best': 12}, {'count': 0, 'best': 12},
                       {'count': 1, 'best': float('nan')}, {'count': 1, 'best': 300}):
            with self.assertRaises(ValueError):
                validate_state({**_EMPTY, 'records': {'crucian': record}})
        for change in ({'unknown': 3}, {'biteAt': -1}, {'biteAt': True}, {'biteAt': '10'}, {'records': []},
                       {'records': {'future-fish': {'count': 2, 'best': 20}}},
                       {'lastCatch': {'id': ['crucian'], 'size': 9}},
                       {'lastCatch': {'id': 'crucian', 'size': 10}},
                       {'lastCatch': {'id': 'crucian', 'size': 10}, 'records': {'crucian': {'count': 2, 'best': 9}}}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                advance({**_EMPTY, **change}, 0, _rolls())
