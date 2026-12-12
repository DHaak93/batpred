# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""Tests for the price forecast band (low/high keys in rate slots) and the price scenario weights."""

import random
from datetime import datetime

from config import CONFIG_ITEMS
from rate_band import (
    METRIC_PRICE_HIGH_WEIGHT,
    METRIC_PRICE_LOW_WEIGHT,
    RATE_BAND_HIGH_KEY,
    RATE_BAND_LOW_KEY,
    apply_rate_band,
    band_value,
    blend_scenario_weights,
    fetch_rate_band,
    slots_have_band,
)
from tests.test_fetch_sensor_data import _check, _iso, _run_fetch
from tests.test_infra import reset_inverter, reset_rates

# Everything compute_metric reads that these tests overwrite
METRIC_STATE_ITEMS = (
    "pv_metric10_weight",
    "pv_metric90_weight",
    "metric_price_high_weight",
    "metric_price_low_weight",
    "metric_battery_value_scaling",
    "iboost_value_scaling",
    "carbon_enable",
    "carbon_metric",
    "metric_self_sufficiency",
    "metric_battery_cycle",
)


def _save(my_predbat, names):
    """Snapshot the named attributes."""
    return {name: getattr(my_predbat, name) for name in names}


def _restore(my_predbat, state):
    """Restore attributes saved by _save."""
    for name, value in state.items():
        setattr(my_predbat, name, value)


def _compute_metric_main(self, end_record, soc, soc10, cost, cost10, final_iboost, final_iboost10, battery_cycle, metric_keep, final_carbon_g, import_kwh_battery, import_kwh_house, export_kwh, soc90=None, cost90=None, final_iboost90=0.0):
    """
    compute_metric() exactly as it is on upstream main before the price scenarios, kept as the parity reference
    """
    metric = cost
    metric10 = cost10
    metric90 = cost90
    value_rate = self.battery_value_rate(self.minutes_now + end_record)
    battery_value = (soc * self.metric_battery_value_scaling + final_iboost * self.iboost_value_scaling) * value_rate
    battery_value10 = (soc10 * self.metric_battery_value_scaling + final_iboost10 * self.iboost_value_scaling) * value_rate
    metric -= battery_value
    metric10 -= battery_value10
    if metric90 is not None:
        battery_value90 = ((soc90 or 0) * self.metric_battery_value_scaling + final_iboost90 * self.iboost_value_scaling) * value_rate
        metric90 -= battery_value90
    weight10 = self.pv_metric10_weight
    weight90 = self.pv_metric90_weight if metric90 is not None else 0.0
    weight_total = weight10 + weight90
    if weight_total > 1.0:
        weight10 = weight10 / weight_total
        weight90 = weight90 / weight_total
    metric = (1.0 - weight10 - weight90) * metric + weight10 * metric10 + weight90 * (metric90 if metric90 is not None else 0.0)
    if self.carbon_enable:
        metric += (final_carbon_g / 1000) * self.carbon_metric
    metric += (import_kwh_house + import_kwh_battery) * self.metric_self_sufficiency
    metric += battery_cycle * self.metric_battery_cycle + metric_keep
    return round(metric, 4), round(battery_value, 4)


def test_price_band_keys_and_config(my_predbat):
    """The slot keys and both weight settings exist with the documented names, default 0 and expert mode."""
    failed = 0
    failed = _check(failed, RATE_BAND_LOW_KEY == "low" and RATE_BAND_HIGH_KEY == "high", "band keys should be low/high, got {}/{}".format(RATE_BAND_LOW_KEY, RATE_BAND_HIGH_KEY))
    items = {item["name"]: item for item in CONFIG_ITEMS}
    for name in (METRIC_PRICE_HIGH_WEIGHT, METRIC_PRICE_LOW_WEIGHT):
        item = items.get(name)
        if not item:
            print("ERROR: config item {} is missing".format(name))
            failed += 1
            continue
        failed = _check(failed, item.get("default") == 0.0, "{} should default to 0, got {}".format(name, item.get("default")))
        failed = _check(failed, item.get("type") == "input_number" and item.get("min") == 0 and item.get("max") == 1.0, "{} should be an input_number from 0 to 1".format(name))
        failed = _check(failed, item.get("enable") == "expert_mode", "{} should be expert mode only".format(name))
        failed = _check(failed, "provider's own low/high" in item.get("description", ""), "{} description should say the band is the provider's own low/high forecast".format(name))
    # The runtime attributes are read from the settings
    failed = _check(failed, my_predbat.metric_price_high_weight == 0 and my_predbat.metric_price_low_weight == 0, "weights should be 0 by default, got {} / {}".format(my_predbat.metric_price_high_weight, my_predbat.metric_price_low_weight))
    # Expert-mode settings are only read with expert mode on
    saved_state = my_predbat.__dict__.copy()
    saved_values = {name: my_predbat.config_index[name].get("value") for name in ("expert_mode", METRIC_PRICE_HIGH_WEIGHT, METRIC_PRICE_LOW_WEIGHT)}
    try:
        my_predbat.config_index["expert_mode"]["value"] = True
        my_predbat.config_index[METRIC_PRICE_HIGH_WEIGHT]["value"] = 0.25
        my_predbat.config_index[METRIC_PRICE_LOW_WEIGHT]["value"] = 0.1
        my_predbat.fetch_config_options()
        failed = _check(failed, my_predbat.metric_price_high_weight == 0.25 and my_predbat.metric_price_low_weight == 0.1, "configured weights not read, got {} / {}".format(my_predbat.metric_price_high_weight, my_predbat.metric_price_low_weight))
    finally:
        for name, value in saved_values.items():
            my_predbat.config_index[name]["value"] = value
        my_predbat.__dict__.clear()
        my_predbat.__dict__.update(saved_state)
    return failed


def test_price_band_slot_helpers(my_predbat):
    """band_value falls back to the price for a missing or unusable band; slots_have_band spots either key."""
    failed = 0
    failed = _check(failed, band_value({"value": 0.3, "low": 0.25}, "low", "value") == 0.25, "low band should be read")
    failed = _check(failed, band_value({"value": 0.3, "low": "0.2"}, "low", "value") == 0.2, "numeric string band should be read")
    failed = _check(failed, band_value({"value": 0.3}, "high", "value") == 0.3, "missing band should fall back to the price")
    failed = _check(failed, band_value({"value": 0.3, "high": None}, "high", "value") == 0.3, "None band should fall back to the price")
    failed = _check(failed, band_value({"value": 0.3, "high": "unknown"}, "high", "value") == 0.3, "non-numeric band should fall back to the price")
    failed = _check(failed, band_value({"value": 0.3, "high": True}, "high", "value") == 0.3, "boolean band should fall back to the price")
    failed = _check(failed, not slots_have_band([{"start": "x", "value": 1}]), "slots without keys have no band")
    failed = _check(failed, not slots_have_band([]) and not slots_have_band(None), "no slots have no band")
    failed = _check(failed, slots_have_band([{"value": 1}, {"value": 2, "high": 3}]), "a single high key is a band")
    failed = _check(failed, slots_have_band([{"value": 1, "low": 0.5}]), "a single low key is a band")
    failed = _check(failed, fetch_rate_band([{"value": 1}], {0: 100.0}, 2, my_predbat.midnight_utc, "value", "start", "end", 100.0) is None, "fetch_rate_band should be None without band keys")
    return failed


def test_price_band_fetch_octopus_rates(my_predbat):
    """raw_today/raw_tomorrow slots with low/high give a per-minute band; without the keys the rates are unchanged."""
    failed = 0
    print("*** Test: price band from raw_today / raw_tomorrow slots ***")
    old = _save(my_predbat, ("forecast_days", "midnight_utc", "io_adjusted"))
    saved_items = dict(my_predbat.ha_interface.dummy_items)
    try:
        my_predbat.forecast_days = 2
        my_predbat.midnight_utc = datetime.strptime("2026-12-11T00:00:00+00:00", "%Y-%m-%dT%H:%M:%S%z")
        my_predbat.io_adjusted = {}
        today = [
            {"start": "2026-12-11T00:00:00+00:00", "end": "2026-12-11T00:30:00+00:00", "value": 0.38278, "low": 0.34377, "high": 0.48688},
            {"start": "2026-12-11T00:30:00+00:00", "end": "2026-12-11T01:00:00+00:00", "value": 0.20},
            {"start": "2026-12-11T01:00:00+00:00", "end": "2026-12-11T01:30:00+00:00", "value": 0.10, "high": 0.30},
        ]
        tomorrow = [{"start": "2026-12-12T00:00:00+00:00", "end": "2026-12-12T00:30:00+00:00", "value": 0.15, "low": 0.05, "high": 0.25}]
        plain_today = [{key: value for key, value in slot.items() if key not in ("low", "high")} for slot in today]
        plain_tomorrow = [{key: value for key, value in slot.items() if key not in ("low", "high")} for slot in tomorrow]

        my_predbat.ha_interface.dummy_items["sensor.band_rates"] = {"state": "on", "raw_today": today, "raw_tomorrow": tomorrow}
        my_predbat.ha_interface.dummy_items["sensor.plain_rates"] = {"state": "on", "raw_today": plain_today, "raw_tomorrow": plain_tomorrow}

        band_out = {}
        rates_band = my_predbat.fetch_octopus_rates("sensor.band_rates", band_out=band_out)
        plain_out = {}
        rates_plain = my_predbat.fetch_octopus_rates("sensor.plain_rates", band_out=plain_out)
        rates_no_out = my_predbat.fetch_octopus_rates("sensor.plain_rates")

        failed = _check(failed, dict(rates_band) == dict(rates_plain) == dict(rates_no_out), "the band keys must not change the nominal rates")
        failed = _check(failed, plain_out.get("band", "missing") is None, "a sensor without band keys should report no band, got {!r}".format(plain_out.get("band", "missing")))
        band = band_out.get("band")
        if not band:
            print("ERROR: no band built from slots carrying low/high")
            return failed + 1
        # start/end/value slots are in currency units and scaled by 100, the band with them
        expect = {0: (34.377, 38.278, 48.688), 29: (34.377, 38.278, 48.688), 30: (20.0, 20.0, 20.0), 60: (10.0, 10.0, 30.0), 24 * 60: (5.0, 15.0, 25.0)}
        for minute, (low, nominal, high) in expect.items():
            got = (band["low"].get(minute), band["nominal"].get(minute), band["high"].get(minute))
            if any(value is None for value in got) or abs(got[0] - low) > 1e-6 or abs(got[1] - nominal) > 1e-6 or abs(got[2] - high) > 1e-6:
                print("ERROR: band at minute {} is {}, expected {}".format(minute, got, (low, nominal, high)))
                failed += 1
        failed = _check(failed, set(band["low"]) == set(rates_band) and set(band["high"]) == set(rates_band), "band minutes should line up with the rate minutes")
    finally:
        my_predbat.ha_interface.dummy_items.clear()
        my_predbat.ha_interface.dummy_items.update(saved_items)
        _restore(my_predbat, old)
    return failed


def test_price_band_apply(my_predbat):
    """The band applies only where the final rate is still the fetched price; no band gives the nominal rates."""
    failed = 0
    rates = {0: 30.0, 1: 30.0, 2: 5.0, 3: 20.0, 4: 22.0}
    # minute 2 was changed by an override/session, minute 3 has no band, minute 4 was not fetched (replicated)
    band = {"nominal": {0: 30.0, 1: 30.0, 2: 30.0, 3: 20.0}, "low": {0: 25.0, 1: 25.0, 2: 25.0, 3: 20.0}, "high": {0: 45.0, 1: 45.0, 2: 45.0, 3: 20.0}}
    low, high = apply_rate_band(rates, band)
    failed = _check(failed, low == {0: 25.0, 1: 25.0, 2: 5.0, 3: 20.0, 4: 22.0}, "low scenario wrong: {}".format(low))
    failed = _check(failed, high == {0: 45.0, 1: 45.0, 2: 5.0, 3: 20.0, 4: 22.0}, "high scenario wrong: {}".format(high))
    low, high = apply_rate_band(rates, None)
    failed = _check(failed, low is rates and high is rates, "without a band both scenarios should be the nominal rates")
    low, high = apply_rate_band({}, band)
    failed = _check(failed, low == {} and high == {}, "no rates should give no scenario rates")
    return failed


def test_price_band_fetch_sensor_data(my_predbat):
    """The whole fetch builds rate_import/export_low/high from the band, and leaves everything else as without it."""
    failed = 0
    print("*** Test: price band through fetch_sensor_data ***")
    ha = my_predbat.ha_interface
    load_args = {"load_today": "sensor.load_today_test"}

    def slots(value, low, high, band):
        """Two days of half-hour slots, with or without the band keys."""
        result = []
        for half_hour in range(0, 48 * 2):
            slot = {"start": _iso(my_predbat, minutes=half_hour * 30), "end": _iso(my_predbat, minutes=half_hour * 30 + 30), "value": value + (half_hour % 4) * 0.01}
            if band and half_hour % 3 != 2:
                slot["low"] = slot["value"] - low
                slot["high"] = slot["value"] + high
            result.append(slot)
        return result[:48], result[48:]

    watch = ("rate_import", "rate_export", "rate_import_low", "rate_import_high", "rate_export_low", "rate_export_high", "rate_band_import", "rate_band_export")
    results = {}
    try:
        for band in (False, True):
            imp_today, imp_tomorrow = slots(0.30, 0.05, 0.15, band)
            exp_today, exp_tomorrow = slots(0.10, 0.03, 0.05, band)
            ha.dummy_items["sensor.band_import"] = {"state": "on", "raw_today": imp_today, "raw_tomorrow": imp_tomorrow}
            ha.dummy_items["sensor.band_export"] = {"state": "on", "raw_today": exp_today, "raw_tomorrow": exp_tomorrow}
            args = dict(load_args, metric_octopus_import="sensor.band_import", metric_octopus_export="sensor.band_export")
            # An override on the first half hour: the band must not move an overridden price
            args["rates_import_override"] = [{"start": "00:00:00", "end": "00:30:00", "rate": 2.0}]
            _replans, results[band] = _run_fetch(my_predbat, args=args, save=False, watch=watch)
    finally:
        ha.dummy_items.pop("sensor.band_import", None)
        ha.dummy_items.pop("sensor.band_export", None)

    plain = results[False]
    banded = results[True]
    failed = _check(failed, dict(plain["rate_import"]) == dict(banded["rate_import"]), "band keys changed rate_import")
    failed = _check(failed, dict(plain["rate_export"]) == dict(banded["rate_export"]), "band keys changed rate_export")
    failed = _check(failed, not plain["rate_band_import"] and not plain["rate_band_export"], "no band should be flagged without the keys")
    failed = _check(failed, banded["rate_band_import"] and banded["rate_band_export"], "the band should be flagged with the keys")
    for name in ("rate_import", "rate_export"):
        failed = _check(failed, plain[name + "_low"] is not None and dict(plain[name + "_low"]) == dict(plain[name]) and dict(plain[name + "_high"]) == dict(plain[name]), "{} scenarios should equal nominal without a band".format(name))

    rate_import = banded["rate_import"]
    low = banded["rate_import_low"]
    high = banded["rate_import_high"]
    # Overridden half hour: nominal in both scenarios
    failed = _check(failed, rate_import[10] == 2.0 and low[10] == 2.0 and high[10] == 2.0, "overridden minute should stay nominal: {} {} {}".format(rate_import[10], low[10], high[10]))
    # A half hour with a band (half_hour 1) and one without (half_hour 2)
    failed = _check(failed, abs(low[40] - (rate_import[40] - 5.0)) < 1e-6 and abs(high[40] - (rate_import[40] + 15.0)) < 1e-6, "banded import minute wrong: {} {} {}".format(low[40], rate_import[40], high[40]))
    failed = _check(failed, low[70] == rate_import[70] == high[70], "an import minute without a band should be nominal")
    rate_export = banded["rate_export"]
    failed = _check(failed, abs(banded["rate_export_low"][40] - (rate_export[40] - 3.0)) < 1e-6 and abs(banded["rate_export_high"][40] - (rate_export[40] + 5.0)) < 1e-6, "banded export minute wrong")
    # Past the slots the horizon is filled with no band
    beyond = [minute for minute in rate_import if minute >= 48 * 60]
    failed = _check(failed, beyond and all(low[minute] == rate_import[minute] == high[minute] for minute in beyond), "minutes filled past the slots should carry no band")
    failed = _check(failed, set(low) == set(rate_import) and set(high) == set(rate_import), "scenario rates should cover the same minutes as rate_import")
    return failed


def test_price_band_blend_weights(my_predbat):
    """blend_scenario_weights scales all four back only when they exceed 1.0."""
    failed = 0
    failed = _check(failed, blend_scenario_weights(0.1, 0.2, 0.3, 0.1) == (0.1, 0.2, 0.3, 0.1), "weights under 1 should be unchanged")
    scaled = blend_scenario_weights(0.6, 0.2, 0.6, 0.6)
    failed = _check(failed, abs(sum(scaled) - 1.0) < 1e-9 and abs(scaled[0] - 0.6 / 2.0) < 1e-9 and abs(scaled[2] - 0.3) < 1e-9, "weights over 1 should scale to 1, got {}".format(scaled))
    return failed


def test_price_band_compute_metric(my_predbat):
    """The blend: nominal-fed at first, real scenario costs when given, normalised like w10 + w90 > 1."""
    failed = 0
    state = _save(my_predbat, METRIC_STATE_ITEMS)
    try:
        my_predbat.metric_battery_value_scaling = 0.0
        my_predbat.carbon_enable = False
        my_predbat.metric_self_sufficiency = 0.0
        my_predbat.metric_battery_cycle = 0.0

        def metric(**kwargs):
            """compute_metric with nominal 100, pv10 200, pv90 50 and the given price-scenario arguments."""
            return my_predbat.compute_metric(0, 0, 0, 100.0, 200.0, 0, 0, 0, 0, 0, 0, 0, 0, soc90=0, cost90=50.0, **kwargs)[0]

        my_predbat.pv_metric10_weight = 0.1
        my_predbat.pv_metric90_weight = 0.2
        my_predbat.metric_price_high_weight = 0.3
        my_predbat.metric_price_low_weight = 0.1
        pv_only = 0.7 * 100.0 + 0.1 * 200.0 + 0.2 * 50.0
        # Fed with nominal values: under a total of 1.0 the price weights change nothing
        failed = _check(failed, abs(metric() - pv_only) < 1e-4, "nominal-fed blend should equal the PV blend, got {} expected {}".format(metric(), pv_only))
        # Real scenario costs
        expected = 0.3 * 100.0 + 0.1 * 200.0 + 0.2 * 50.0 + 0.3 * 160.0 + 0.1 * 80.0
        got = metric(soc_price_high=0, cost_price_high=160.0, soc_price_low=0, cost_price_low=80.0)
        failed = _check(failed, abs(got - expected) < 1e-4, "scenario blend is {}, expected {}".format(got, expected))

        # Normalisation: 0.6 + 0.2 + 0.6 + 0.6 = 2.0, so every weight halves and nominal gets none
        my_predbat.pv_metric10_weight = 0.6
        my_predbat.metric_price_high_weight = 0.6
        my_predbat.metric_price_low_weight = 0.6
        expected = 0.3 * 200.0 + 0.1 * 50.0 + 0.3 * 160.0 + 0.3 * 80.0
        got = metric(soc_price_high=0, cost_price_high=160.0, soc_price_low=0, cost_price_low=80.0)
        failed = _check(failed, abs(got - expected) < 1e-4, "normalised blend is {}, expected {}".format(got, expected))
        expected_nominal_fed = 0.3 * 200.0 + 0.1 * 50.0 + 0.6 * 100.0
        failed = _check(failed, abs(metric() - expected_nominal_fed) < 1e-4, "normalised nominal-fed blend is {}, expected {}".format(metric(), expected_nominal_fed))

        # Battery value is taken off each scenario the same way as the PV scenarios
        my_predbat.metric_battery_value_scaling = 1.0
        my_predbat.pv_metric10_weight = 0.0
        my_predbat.pv_metric90_weight = 0.0
        my_predbat.metric_price_high_weight = 0.5
        my_predbat.metric_price_low_weight = 0.0
        value_rate = my_predbat.battery_value_rate(my_predbat.minutes_now + 0)
        got = my_predbat.compute_metric(0, 2.0, 0, 100.0, 100.0, 0, 0, 0, 0, 0, 0, 0, 0, soc_price_high=4.0, cost_price_high=160.0)[0]
        expected = 0.5 * (100.0 - 2.0 * value_rate) + 0.5 * (160.0 - 4.0 * value_rate)
        failed = _check(failed, abs(got - expected) < 1e-3, "battery value per scenario: got {}, expected {}".format(got, expected))
    finally:
        _restore(my_predbat, state)
    return failed


def test_price_band_metric_parity(my_predbat):
    """With both price weights at 0 compute_metric gives exactly what main's compute_metric gives, over random inputs."""
    failed = 0
    state = _save(my_predbat, METRIC_STATE_ITEMS)
    rng = random.Random(6250)
    try:
        for trial in range(500):
            my_predbat.pv_metric10_weight = rng.choice([0.0, 0.15, 0.5, 0.8, 1.0])
            my_predbat.pv_metric90_weight = rng.choice([0.0, 0.15, 0.5, 0.8])
            my_predbat.metric_price_high_weight = 0.0
            my_predbat.metric_price_low_weight = 0.0
            my_predbat.metric_battery_value_scaling = rng.choice([0.0, 0.5, 1.0])
            my_predbat.iboost_value_scaling = rng.choice([0.0, 1.0])
            my_predbat.carbon_enable = rng.choice([False, True])
            my_predbat.carbon_metric = rng.uniform(0, 10)
            my_predbat.metric_self_sufficiency = rng.choice([0.0, 2.0])
            my_predbat.metric_battery_cycle = rng.choice([0.0, 1.0])
            positional = [
                rng.randint(0, 2000),
                rng.uniform(0, 10),
                rng.uniform(0, 10),
                rng.uniform(-200, 500),
                rng.uniform(-200, 500),
                rng.uniform(0, 5),
                rng.uniform(0, 5),
                rng.uniform(0, 20),
                rng.uniform(0, 5),
                rng.uniform(0, 5000),
                rng.uniform(0, 10),
                rng.uniform(0, 10),
                rng.uniform(0, 10),
            ]
            keywords = {}
            if rng.random() < 0.5:
                keywords = {"soc90": rng.uniform(0, 10), "cost90": rng.uniform(-200, 500), "final_iboost90": rng.uniform(0, 5)}
            reference = _compute_metric_main(my_predbat, *positional, **keywords)
            # Scenario costs passed or not, a zero weight must leave the metric alone
            new = my_predbat.compute_metric(*positional, **keywords)
            new_with_prices = my_predbat.compute_metric(*positional, soc_price_high=rng.uniform(0, 10), cost_price_high=rng.uniform(-200, 500), soc_price_low=rng.uniform(0, 10), cost_price_low=rng.uniform(-200, 500), **keywords)
            if new != reference or new_with_prices != reference:
                print("ERROR: trial {} metric {} / {} differs from main's {}".format(trial, new, new_with_prices, reference))
                failed += 1
                if failed > 5:
                    break
    finally:
        _restore(my_predbat, state)
    return failed


def test_price_band_plan_parity(my_predbat):
    """With both price weights at 0 the plan and its metric are identical to main's, band or no band in the rates."""
    failed = 0
    names = ("low_rates", "high_export_rates", "charge_window_best", "export_window_best", "charge_limit_best", "export_limits_best", "plan_valid", "rate_import_low", "rate_import_high", "rate_export_low", "rate_export_high")
    snapshot = _save(my_predbat, names + METRIC_STATE_ITEMS)
    saved_threads = my_predbat.args.get("threads")

    def plan():
        """Run calculate_plan and return what it chose and how it scored it."""
        my_predbat.plan_valid = False
        my_predbat.calculate_plan(recompute=True)
        # The chosen plan, then its metric and costs as the planner scores them
        return (
            [dict(window) for window in my_predbat.charge_window_best],
            list(my_predbat.charge_limit_best),
            [dict(window) for window in my_predbat.export_window_best],
            list(my_predbat.export_limits_best),
            my_predbat.run_prediction_metric(my_predbat.charge_limit_best, my_predbat.charge_window_best, my_predbat.export_window_best, my_predbat.export_limits_best, end_record=my_predbat.end_record),
        )

    try:
        reset_inverter(my_predbat)
        reset_rates(my_predbat, 10.0, 5.0)
        my_predbat.args["threads"] = 0
        my_predbat.metric_price_high_weight = 0.0
        my_predbat.metric_price_low_weight = 0.0
        # Give the optimiser a charge and an export window, with a price band on them
        for minute in range(my_predbat.minutes_now, my_predbat.minutes_now + 30):
            my_predbat.rate_import[minute] = 5.0
        for minute in range(my_predbat.minutes_now + 60, my_predbat.minutes_now + 90):
            my_predbat.rate_export[minute] = 20.0
        my_predbat.low_rates = [{"start": my_predbat.minutes_now, "end": my_predbat.minutes_now + 30, "average": 5.0}]
        my_predbat.high_export_rates = [{"start": my_predbat.minutes_now + 60, "end": my_predbat.minutes_now + 90, "average": 20.0}]

        my_predbat.rate_import_low = my_predbat.rate_import
        my_predbat.rate_import_high = my_predbat.rate_import
        my_predbat.rate_export_low = my_predbat.rate_export
        my_predbat.rate_export_high = my_predbat.rate_export
        result_new = plan()

        my_predbat.rate_import_low = {minute: rate - 3.0 for minute, rate in my_predbat.rate_import.items()}
        my_predbat.rate_import_high = {minute: rate + 9.0 for minute, rate in my_predbat.rate_import.items()}
        my_predbat.rate_export_low = {minute: rate - 2.0 for minute, rate in my_predbat.rate_export.items()}
        my_predbat.rate_export_high = {minute: rate + 4.0 for minute, rate in my_predbat.rate_export.items()}
        result_band = plan()

        # Main's compute_metric in place of the new one
        my_predbat.compute_metric = _compute_metric_main.__get__(my_predbat)
        try:
            result_main = plan()
        finally:
            del my_predbat.compute_metric

        if not result_new[0] and not result_new[2]:
            print("ERROR: the plan chose no charge or export window - the parity check would be vacuous")
            failed += 1
        failed = _check(failed, result_new[:4] == result_main[:4], "plan with price weights 0 differs from main's:\n{}\n{}".format(result_new[:4], result_main[:4]))
        failed = _check(failed, result_new[:4] == result_band[:4], "a price band in the rates changed the plan at weights 0")
        failed = _check(failed, result_new[4] == result_main[4] == result_band[4], "plan metric/cost differ: {} / {} / {}".format(result_new[4], result_main[4], result_band[4]))
    finally:
        _restore(my_predbat, snapshot)
        if saved_threads is None:
            my_predbat.args.pop("threads", None)
        else:
            my_predbat.args["threads"] = saved_threads
    return failed


def run_price_band_tests(my_predbat):
    """Run all price band tests, returning True if any failed."""
    print("**** Running price band tests ****")
    failed = 0
    failed += test_price_band_keys_and_config(my_predbat)
    failed += test_price_band_slot_helpers(my_predbat)
    failed += test_price_band_fetch_octopus_rates(my_predbat)
    failed += test_price_band_apply(my_predbat)
    failed += test_price_band_fetch_sensor_data(my_predbat)
    failed += test_price_band_blend_weights(my_predbat)
    failed += test_price_band_compute_metric(my_predbat)
    failed += test_price_band_metric_parity(my_predbat)
    failed += test_price_band_plan_parity(my_predbat)
    return bool(failed)
