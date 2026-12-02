from tests.fixtures_local import CatalogCase
from textile_drop.contracts import Rejected, TextileIntakeReader
import math


class TestReceiptRecheck(CatalogCase):

    def issued(self, request_id, **station_changes):
        return self.perform(request_id=request_id, **station_changes)

    def recheck(self, prior_id, request_id, **station_changes):
        return self.perform(previous=prior_id, request_id=request_id, **station_changes)

    def test_withdrawn_reading_never_returns_after_catalog_rollback(self):
        # A removed queue reading is permanently retired; a directory rollback cannot resurrect it.
        self.portal.station_registry.publish({'base': 1, 'operation_id': 'withdraw-reading',
                                              'remove': [self.first['id']]})
        self.portal.station_registry.rollback({'base': 2, 'to': 1, 'operation_id': 'bring-back'})
        visible = {record['id'] for record in self.portal.station_registry.station_snapshot().textile_intake_records}
        self.assertNotIn(self.first['id'], visible)
        with self.assertRaises(Rejected) as reuse:
            self.portal.station_registry.publish({'base': 3, 'operation_id': 'reuse-withdrawn',
                                                   'upsert': [self.first]})
        self.assertEqual(reuse.exception.code, 'record-revoked')

    def test_other_station_readings_only_retry_matches_original_receipt(self):
        # A supplementary publication for an unnamed station must not change a frozen receipt.
        before = self.issued('frozen-before')
        published_keys = {item['donation_station'] for item in before['items']}
        supplement = dict(self.first)
        supplement['id'] = 'satellite-reading'
        supplement['dropoff_name'] = 'Clothing Donation · 补报点'
        supplement['textile_intake_group'] = 'satellite-reading'
        supplement['samples'] = [{'at': self.station_as_of - 300, 'received_at': self.station_as_of - 290,
                                  'schema': 2, 'value': 7}]
        self.amend_station(upsert=[supplement])
        again = TextileIntakeDeskShim.search(self, self.station_request_body(request_id='frozen-before'))
        self.assertEqual(again, before)
        self.assertTrue(published_keys - {supplement['id']})

    def test_late_observation_does_not_rewrite_issued_estimate_basis(self):
        before = self.issued('pinned')
        basis = {item['donation_station']: (item['estimate']['high'], item['feature']['value'])
                 for item in before['items']}
        late = self.first | {'samples': self.first['samples'] + [
            {'at': self.station_as_of - 60, 'received_at': self.station_as_of - 50, 'schema': 2, 'value': 1}]}
        self.amend_station(upsert=[late])
        after = self.recheck('pinned', 'pinned-recheck')
        for item in after['items']:
            self.assertEqual((item['estimate']['high'], item['feature']['value']),
                             basis[item['donation_station']])

    def test_one_withdrawn_station_keeps_the_other_reachable_slot(self):
        before = self.issued('slots')
        keys = [item['donation_station'] for item in before['items']]
        self.assertTrue(len(keys) >= 2)
        self.portal.station_registry.publish(
            {'base': 1, 'operation_id': 'withdraw-one', 'remove': [keys[0]]})
        after = self.recheck('slots', 'slots-recheck')
        self.assertIn(keys[0], [item['dropoff'] for item in after['recheck']['dropped']])
        self.assertIn(keys[1], [item['dropoff'] for item in after['recheck']['followable']])
        self.assertEqual(after['state'], 'collection-advised')
        self.assertTrue(after['items'])
        self.assertEqual([item['dropoff'] for item in after['suggested_visits']], keys[1:])

    def effective_close(self, key):
        record = next(r for r in self.portal.station_registry.station_snapshot().textile_intake_records if r['id'] == key)
        return min(record['textile_intake_live_until'], record['safe_until'] - self.station_edition.station_rules['return_buffer'])

    def test_slot_that_would_wait_past_closing_is_dropped(self):
        before = self.issued('closing')
        key = [item['donation_station'] for item in before['items']][0]
        after = self.recheck('closing', 'closing-recheck', station_as_of=self.effective_close(key) - 1)
        dropped = {item['dropoff']: item['reason'] for item in after['recheck']['dropped']}
        self.assertEqual(dropped.get(key), 'point-closes-before-collection')

    def test_arrival_before_closing_is_followable_with_latest_departure(self):
        before = self.issued('reachable')
        key = [item['donation_station'] for item in before['items']][0]
        visit = next(v for v in before['suggested_visits'] if v['dropoff'] == key)
        departure_deadline = self.effective_close(key) - math.ceil(visit['travel_and_wait_upper_minutes'] * 60) - 1
        after = self.recheck('reachable', 'reachable-recheck', station_as_of=departure_deadline)
        followable = {item['dropoff']: item for item in after['recheck']['followable']}
        self.assertIn(key, followable)
        self.assertGreaterEqual(followable[key]['latest_departure'], departure_deadline)

    def test_fully_retracted_receipt_falls_back_without_reinventing_visits(self):
        before = self.issued('gone')
        base = 1
        for index, item in enumerate(before['items']):
            self.amend_station(station_edition_id=base + index, operation_id=f'retract-{index}',
                               remove=[item['donation_station']])
        after = self.recheck('gone', 'gone-recheck')
        self.assertEqual(after['state'], 'check-collection-times')
        self.assertEqual(after['items'], [])
        self.assertEqual(after['recheck']['followable'], [])

    def test_retry_after_others_readings_does_not_conflict(self):
        before = self.issued('supplemented')
        supplement = dict(self.first)
        supplement['id'] = 'satellite-reading'
        supplement['dropoff_name'] = 'Clothing Donation · 补报点'
        supplement['textile_intake_group'] = 'satellite-reading'
        supplement['samples'] = [{'at': self.station_as_of - 300, 'received_at': self.station_as_of - 290,
                                  'schema': 2, 'value': 7}]
        supplement['textile_intake_live_until'] = self.station_as_of + 100
        supplement['area'] = 'campus'
        self.amend_station(upsert=[supplement])
        again = TextileIntakeDeskShim.search(self, self.station_request_body(request_id='supplemented'))
        self.assertEqual(again, before)

    def test_retry_after_a_locked_station_changed_still_conflicts(self):
        before = self.issued('locked')
        key = before['items'][0]['donation_station']
        self.amend_station(station_edition_id=1, operation_id='touch-locked',
                           upsert=[self.first | {'dropoff_queue_minutes': 41.0}])
        self.assertIn(key, [item['donation_station'] for item in before['items']])
        with self.assertRaises(Rejected) as conflict:
            TextileIntakeDeskShim.search(self, self.station_request_body(request_id='locked'))
        self.assertEqual(conflict.exception.code, 'decision-id-in-use')


class TextileIntakeDeskShim:
    @staticmethod
    def search(case, body):
        from textile_drop.portal import TextileIntakeDesk
        return TextileIntakeDesk(case.path).search(body, case.reader)


class TestPreviousResolution(CatalogCase):
    def test_unknown_previous_is_rejected(self):
        with self.assertRaises(Rejected) as fault:
            self.perform(previous='never-issued', request_id='orphan-recheck')
        self.assertEqual(fault.exception.code, 'unknown-previous-receipt')

    def test_previous_from_another_reader_is_rejected(self):
        self.portal.search(self.station_request_body(request_id='other-readers'), TextileIntakeReader('intruder', ('public',)))
        with self.assertRaises(Rejected) as fault:
            self.perform(previous='other-readers', request_id='stolen-recheck')
        self.assertEqual(fault.exception.code, 'previous-receipt-unavailable')
