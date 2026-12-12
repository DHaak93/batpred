# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
"""Price forecast bands (low/high) read from rate slots.

A rate slot such as a ``raw_today`` / ``raw_tomorrow`` entry may carry optional ``low`` and
``high`` keys next to its price, in the same units as the price. They are the provider's own
low and high forecast for the slot. Providers don't publish the band's coverage and Predbat
cannot check it, so no percentile is assumed and the scenario weights are relative to the band.

Every slot key and setting name this feature uses is defined here, so it can be renamed in
one place.
"""

from utils import minute_data

# Slot keys holding the low and high price of the band, next to the slot's price key
RATE_BAND_LOW_KEY = "low"
RATE_BAND_HIGH_KEY = "high"

# Settings weighting the high and low price scenarios in the plan metric
METRIC_PRICE_HIGH_WEIGHT = "metric_price_high_weight"
METRIC_PRICE_LOW_WEIGHT = "metric_price_low_weight"

# A final rate this close to the fetched price is taken as unchanged, so the band still applies
RATE_BAND_MATCH_TOLERANCE = 1e-6


def band_value(slot, band_key, rate_key):
    """
    Return the slot's band price for band_key, or its own price when it has no usable band value

    :param slot: one rate slot (dict)
    :param band_key: RATE_BAND_LOW_KEY or RATE_BAND_HIGH_KEY
    :param rate_key: the slot's price key, e.g. "value"
    """
    nominal = slot.get(rate_key)
    value = slot.get(band_key, None)
    if value is None or isinstance(value, bool):
        return nominal
    try:
        return float(value)
    except (TypeError, ValueError):
        return nominal


def slots_have_band(slots):
    """
    True when any slot carries a low or high band key

    :param slots: list of rate slots
    """
    for slot in slots or []:
        if isinstance(slot, dict) and (RATE_BAND_LOW_KEY in slot or RATE_BAND_HIGH_KEY in slot):
            return True
    return False


def band_slots(slots, band_key, rate_key):
    """
    Copy the slots with rate_key replaced by the band price, so they can be turned into minutes
    exactly the way the nominal price is. A slot without that band key keeps its own price.

    :param slots: list of rate slots
    :param band_key: RATE_BAND_LOW_KEY or RATE_BAND_HIGH_KEY
    :param rate_key: the slot's price key
    """
    result = []
    for slot in slots:
        if not isinstance(slot, dict) or rate_key not in slot:
            result.append(slot)
            continue
        copy = dict(slot)
        copy[rate_key] = band_value(slot, band_key, rate_key)
        result.append(copy)
    return result


def fetch_rate_band(slots, rate_data, days, midnight_utc, rate_key, from_key, to_key, scale):
    """
    Build the per-minute band for a set of slots

    The low and high prices go through minute_data with the same keys and scale as the nominal
    price, so their minutes line up with rate_data one for one.

    :return: None when no slot has a band, otherwise a dict with the per-minute "nominal" price as
        fetched (rate_data) and the per-minute "low" and "high" prices
    """
    if not rate_data or not slots_have_band(slots):
        return None
    low, _ = minute_data(band_slots(slots, RATE_BAND_LOW_KEY, rate_key), days, midnight_utc, rate_key, from_key, backwards=False, to_key=to_key, scale=scale)
    high, _ = minute_data(band_slots(slots, RATE_BAND_HIGH_KEY, rate_key), days, midnight_utc, rate_key, from_key, backwards=False, to_key=to_key, scale=scale)
    return {"nominal": dict(rate_data), "low": low, "high": high}


def apply_rate_band(rates, band):
    """
    Build the low and high scenario rates from the final per-minute rates

    The band moves a minute's price by the band's offset from the fetched price. It applies only
    where the final rate is still the fetched price: a minute filled in by replication or future
    rates, or changed by a dispatch slot, saving session or override, keeps its nominal rate in
    both scenarios. With no band at all both scenarios are the nominal rates themselves.

    :param rates: final per-minute rates (dict or PackedRates)
    :param band: the result of fetch_rate_band, or None
    :return: (rates_low, rates_high)
    """
    if not band or not rates:
        return rates, rates

    nominal = band["nominal"]
    band_low = band["low"]
    band_high = band["high"]
    rates_low = {}
    rates_high = {}
    for minute, rate in rates.items():
        low = rate
        high = rate
        fetched = nominal.get(minute, None)
        if fetched is not None and abs(rate - fetched) < RATE_BAND_MATCH_TOLERANCE:
            low = rate + (band_low.get(minute, fetched) - fetched)
            high = rate + (band_high.get(minute, fetched) - fetched)
        rates_low[minute] = low
        rates_high[minute] = high
    return rates_low, rates_high


def blend_scenario_weights(weight10, weight90, weight_high, weight_low):
    """
    Return the scenario weights scaled back proportionally when together they exceed 1.0, so the
    nominal scenario never gets a negative weighting

    :return: (weight10, weight90, weight_high, weight_low)
    """
    weight_total = weight10 + weight90 + weight_high + weight_low
    if weight_total > 1.0:
        return weight10 / weight_total, weight90 / weight_total, weight_high / weight_total, weight_low / weight_total
    return weight10, weight90, weight_high, weight_low
