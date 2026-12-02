from collections import Counter
from copy import deepcopy
from hashlib import sha256
import math

from ..collection_capacity.conditions import check_station_eligibility
from ..contracts import Rejected, encode, finite, integer
from .contracts import FALLBACK, READY, SUBJECT_FIELD

ESTIMATE_PINNED = 'issued-estimate-basis-pinned'
CLOSED = 'point-closes-before-collection'
BUDGET = 'visit-travel-budget'


def receipt_station_keys(station_result):
    keys = {item.get(SUBJECT_FIELD) for item in station_result.get('items', [])}
    keys.update(visit.get('dropoff') for visit in station_result.get('suggested_visits', []))
    return {key for key in keys if isinstance(key, str)}


def _pinned_projection(item, visit, station_query):
    """Projected walk-and-wait derived only from the issued receipt.

    The estimation basis of an issued receipt is frozen.  Samples that arrive
    late, or queue readings withdrawn after issue, may not replace it, so a
    recheck never recomputes the upper bound from the current catalog.
    """
    if visit.get('travel_and_wait_upper_minutes') is not None:
        return finite(visit['travel_and_wait_upper_minutes'], 'travel_and_wait_upper_minutes', 0, 100_000)
    upper = item.get('estimate') or {}
    high = upper.get('high')
    if isinstance(high, str):
        high = float(high)
    upper_bound = finite(high, 'estimate high', 0, 1_000_000)
    walk = item.get('walk_m')
    speed = finite(station_query.donation_drop_need.options.get('walk_mps', 1), 'walk_mps', 0.1, 5)
    metres = finite(walk, 'walk_m', 0, 100_000) if walk is not None else 0.0
    return metres / (60 * speed) + upper_bound


def _current_record(station_edition, key):
    for record in station_edition.textile_intake_records:
        if record.get('id') == key:
            return record
    return None


def _record_blocker(record, station_query, station_rules):
    """Reasons an already-issued visit can no longer be served at all."""
    if record is None:
        return 'record-withdrawn'
    verdict = check_station_eligibility(record, station_query, station_rules)
    return None if verdict.usable else verdict.code


def _window(record, station_rules):
    """Left-closed service window, clamped by the fulfillment safety floor."""
    live_from = integer(record.get('textile_intake_live_from'), 'textile_intake_live_from')
    live_until = integer(record.get('textile_intake_live_until'), 'textile_intake_live_until')
    if live_from >= live_until:
        raise Rejected('invalid-effective-window', 'effective window must be a left-closed interval')
    safe_until = integer(record.get('safe_until', 0), 'safe_until')
    buffer = integer(station_rules.get('return_buffer', 0), 'return_buffer', maximum=172_800)
    return live_from, min(live_until, safe_until - buffer)


def adjudicate_prior_receipt(station_edition, station_query, prior_result):
    """Decide which visits of an issued receipt can still be followed now.

    Every station is judged on its own, so cancelling one station's slot does
    not discard another station's still-reachable slot.
    """
    at = station_query.donation_drop_need.station_as_of
    options = station_query.donation_drop_need.options
    cutoff = finite(options.get('minutes_available', 120), 'minutes_available', 0, 1000)
    walk_limit = finite(options.get('walk_limit', 3000), 'walk_limit', 1, 100_000)

    prior_items = deepcopy(prior_result.get('items', []))
    prior_visits = {visit.get('dropoff'): visit for visit in prior_result.get('suggested_visits', [])}

    kept_items, kept_visits, followable, dropped = [], [], [], []
    examined, reasons = [], Counter()
    for item in prior_items:
        key = item.get(SUBJECT_FIELD)
        if not isinstance(key, str):
            continue
        examined.append(key)
        visit = prior_visits.get(key, {})
        record = _current_record(station_edition, key)
        reason = _record_blocker(record, station_query, station_edition.station_rules)
        projected = live_from = live_until = None
        if reason is None:
            try:
                live_from, live_until = _window(record, station_edition.station_rules)
            except Rejected:
                reason = 'malformed-record'
            else:
                try:
                    projected = _pinned_projection(item, visit, station_query)
                except (Rejected, ValueError, TypeError):
                    reason = 'untraceable-estimate'
        if reason is None:
            metres = item.get('walk_m')
            if metres is not None:
                try:
                    over_limit = finite(metres, 'walk_m', 0, 100_000) > walk_limit
                except Rejected:
                    over_limit = False
                if over_limit:
                    reason = BUDGET
        if reason is None:
            if at >= live_until:
                reason = CLOSED
            elif at < live_from:
                reason = 'outside-effective-window'
            elif projected > cutoff:
                reason = BUDGET
            else:
                delay = math.ceil(projected * 60)
                if at + delay >= live_until:
                    reason = CLOSED
        if reason is not None:
            reasons[reason] += 1
            dropped.append({'dropoff': key, 'reason': reason})
            continue
        latest_departure = live_until - math.ceil(projected * 60) - 1
        kept_items.append(item)
        kept_visits.append(dict(visit) | {'travel_and_wait_upper_minutes': projected,
                                          'earliest_arrival': at + math.ceil(projected * 60),
                                          'latest_departure': latest_departure,
                                          'live_until': live_until})
        followable.append({'dropoff': key, 'row_version': item.get('row_version'),
                           'earliest_arrival': at + math.ceil(projected * 60),
                           'latest_departure': latest_departure, 'live_until': live_until,
                           'travel_and_wait_upper_minutes': projected,
                           'estimate': item.get('estimate')})
    return kept_items, kept_visits, followable, dropped, examined, dict(sorted(reasons.items()))


def recheck_donation_advice(station_edition, station_query, prior_result):
    kept_items, kept_visits, followable, dropped, examined, reasons = adjudicate_prior_receipt(
        station_edition, station_query, prior_result)
    station_response = {
        'state': READY if kept_items else FALLBACK,
        'items': kept_items,
        'release': station_edition.station_edition_id,
        'live_release': station_edition.station_head_version,
        'at': station_query.donation_drop_need.station_as_of,
        'request_id': station_query.donation_drop_need.station_token,
        'matched_terms': list(station_query.station_terms),
        'rewrites': list(station_query.station_changes),
        'station_processing_counts': {'indexed': len(examined), 'recalled': len(examined), 'eligible': len(examined),
                                      'contextualized': len(examined), 'selected': len(kept_items)},
        'reasons': reasons,
        'notes': [ESTIMATE_PINNED],
        'using_fallback': any(item.get('context') == 'catalog-fallback' for item in kept_items),
        'suggested_visits': kept_visits,
        'district': station_query.station_area,
        'requires_time_confirmation': any(visit.get('observed_slot') is None for visit in kept_visits),
        'recheck': {
            'prior_request_id': prior_result.get('request_id'),
            'prior_release': prior_result.get('release'),
            'prior_at': prior_result.get('at'),
            'examined': examined,
            'followable': followable,
            'dropped': dropped,
        },
        'last_rule_release': station_edition.station_edition_id,
        'unchanged_station_keys': sorted(item[SUBJECT_FIELD] for item in kept_items
                                          if isinstance(item.get('row_version'), int)
                                          and item['row_version'] < station_edition.station_edition_id),
    }
    if not kept_items and not reasons:
        station_response['reasons']['no-match'] = 1
    body = {field: value for field, value in station_response.items() if field != 'request_id'}
    station_response['receipt'] = sha256(encode(body).encode()).hexdigest()[:24]
    return station_response
