"""Tests against a simulated portal. They never contact the real one."""
import asyncio
from datetime import datetime, timedelta
import email
import threading
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
import requests
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

import custom_components.eam_meter as integration

DOMAIN = "eam_meter"
A, B = "4000000001", "4000000002"
KEY = "ABCDEF1234567890"
START = datetime(2026, 12, 16, 12, 0, tzinfo=ZoneInfo("Europe/Berlin"))
OLD = {"username": "u", "password": "good", "entity_id": "sensor.grid"}
DATA_A = {**OLD, "delivery_point": A, "delivery_point_name": "Farm 2", "contract_account": "0020A"}
DATA_B = {**DATA_A, "entity_id": "sensor.b", "delivery_point": B, "contract_account": "0020B"}


class Portal:
    """Keeps the selected meter in the session, like the real portal."""

    def __init__(self):
        self.form, self.hist = "A", "B"
        self.keys = ["A", "B"]
        self.password = "good"
        self.record, self.stuck, self.down, self.lose_reply, self.close = True, False, False, False, True
        self.posts, self.calls, self.logins = [], [], 0
        self.on_post = None
        self.edit_history = None
        self.meters = {
            "A": {"value": "Town, Farm   2:::" + A, "account": "0020A", "number": "1AAA", "id": "abl_0011_001"},
            "B": {"value": "Town, Farm   1:::" + B, "account": "0020B", "number": "1BBB", "id": "abl_0022_001"},
        }
        self.rows = {
            "0020A": [("14.11.2026", "1AAA", "12.503 kWh"), ("11.03.2026", "1AAA", "11.621 kWh"), ("27.09.2021", "1OLD", "121.017,9 kWh")],
            "0020B": [("30.04.2026", "1BBB", "7.594 kWh")],
        }

    def send(self, request, **kwargs):
        self.calls.append((request.url, kwargs.get("timeout")))
        if self.down:
            raise requests.ConnectionError("down")
        message = email.message_from_bytes(
            b"Content-Type: " + request.headers["Content-Type"].encode() + b"\r\n\r\n" + request.body
        )
        fields = {
            part.get_param("name", header="content-disposition"): part.get_payload(decode=True).decode()
            for part in message.get_payload()
        }
        response = requests.Response()
        response.status_code, response.encoding = 200, "utf-8"
        response._content = self.page(fields).encode()
        if fields["oninputprocessing"] == "METER$SICHERN" and self.lose_reply:
            raise requests.ReadTimeout("read timed out")
        return response

    def page(self, fields):
        command = fields["oninputprocessing"]
        key = f'<input id="sessionkey" type="text" value="{KEY}">'
        if command == "LOGIN$LOGIN":
            self.logins += 1
            return key if fields["passwd"] == self.password else '<input id="user"><input id="passwd" type="password">'
        assert fields["sessionkey"] == KEY
        find = lambda name, value: next(k for k in self.keys if self.meters[k][name] == value)
        if command == "METER$CHANGE_SELECTED" and not self.stuck:
            self.form = find("value", fields["selected_read"])
        if command == "METERHISTORY$VKONT_CHANGE" and not self.stuck:
            self.hist = find("account", fields["vertragskonto"])
        if command == "METER$SICHERN":
            k = find("value", fields["selected_read"])
            m = self.meters[k]
            value, day = int(fields[m["id"] + "_ablesungV"]), fields[m["id"] + "_datum"]
            self.posts.append((k, value, day))
            if self.on_post:
                self.on_post()
            if self.record:
                day = datetime.fromisoformat(day).strftime("%d.%m.%Y")
                self.rows[m["account"]].insert(0, (day, m["number"], f"{value:,} kWh".replace(",", ".")))
        if "METERHISTORY" in command:
            options = "".join(
                f'<option value="{self.meters[k]["account"]}" {"selected" if k == self.hist else ""}>\r\n x</option>'
                f'<optgroup label="V"><option value="30{k}" >30 (Strom)</option></optgroup>'
                for k in self.keys
            )
            select = f'<select name="input" id="vertragskonto" size="1">{options}</select>' if len(self.keys) > 1 else ""
            rows = "".join(
                f'<tr>\r\n<td data-label=" Datum "> {d} </td><td data-label=" Zählernummer "> {n} (ET) </td>'
                f'<td data-label=" Zählerstand "> {v} </td></tr>'
                for d, n, v in self.rows[self.meters[self.hist]["account"]]
            )
            page = f"{key}{select}<table><tr><th>Datum</th></tr>{rows}</table>"
            return self.edit_history(page) if self.edit_history else page
        m = self.meters[self.form]
        options = "".join(
            f'<option value="{self.meters[k]["value"]}" {"selected" if k == self.form else ""} > {self.meters[k]["value"].split(":")[0]} </option>'
            for k in self.keys
        )
        today = dt_util.now().strftime("%d.%m.%Y")
        done = self.close and any(r[0] == today and r[1] == m["number"] for r in self.rows[m["account"]])
        inputs = "" if done else f'<input id="{m["id"]}_datum"><input id="{m["id"]}_ablesungV" size="06" maxlength="06">'
        if m.get("second"):
            inputs += '<input id="abl_0011_002_ablesungV" maxlength="06">'
        return (
            f'{key}<select id="selected_read" size="1">{options}</select>'
            f'<h3>Gerät: {m["number"]} | ET (Strom)</h3>{inputs}<script>var sk="{KEY}";</script>'
        )


@pytest.fixture(autouse=True)
async def environment(hass, enable_custom_integrations, freezer):
    await hass.config.async_set_time_zone("Europe/Berlin")
    freezer.move_to(START)


@pytest.fixture
def portal():
    fake = Portal()
    with (
        patch("requests.Session.send", lambda session, request, **kw: fake.send(request, **kw)),
        patch.object(integration, "CONFIRM_DELAYS", (0, 0)),
    ):
        yield fake


def meter(hass, value, unit="kWh", entity="sensor.grid"):
    hass.states.async_set(entity, value, {"unit_of_measurement": unit} if unit else {})


async def setup(hass, data=DATA_A, **kwargs):
    entry = MockConfigEntry(domain=DOMAIN, data=data, title="EAM Meter (u)", **kwargs)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def submit(hass, **data):
    await hass.services.async_call(DOMAIN, "submit_readout", data, blocking=True)
    await hass.async_block_till_done()


async def fails(hass, key, **data):
    with pytest.raises(HomeAssistantError) as err:
        await submit(hass, **data)
    assert err.value.translation_key == key, err.value


def sensor(hass):
    return hass.states.get("sensor.eam_meter_last_readout")


# --- Reading

async def test_entry_without_meter_uses_submission_meter(hass, portal):
    entry = await setup(hass, OLD)
    assert (entry.data["delivery_point"], entry.data["contract_account"]) == (A, "0020A")
    assert sensor(hass).state == "12503"
    assert sensor(hass).attributes["date"] == "14.11.2026"


async def test_other_meter_in_same_account_is_ignored(hass, portal):
    portal.rows["0020A"].insert(0, ("01.12.2026", "1BBB", "7.594 kWh"))
    await setup(hass)
    assert sensor(hass).state == "12503"
    meter(hass, "9000")
    await fails(hass, "readout_too_low")
    meter(hass, "12547")
    await submit(hass)
    assert [p[:2] for p in portal.posts] == [("A", 12547)]


async def test_same_day_uses_highest(hass, portal):
    portal.rows["0020A"].insert(0, ("14.11.2026", "1AAA", "12.400 kWh"))
    await setup(hass)
    assert sensor(hass).state == "12503"


@pytest.mark.parametrize("row", [("01.12.2026", "1AAA", "12 600 kWh"), ("", "1AAA", "5 kWh")])
async def test_unreadable_newest_row_blocks(hass, portal, row):
    entry = await setup(hass)
    portal.rows["0020A"].insert(0, row)
    await entry.runtime_data.async_refresh()
    assert sensor(hass).state == "unavailable"
    meter(hass, "12547")
    await fails(hass, "submit_failed")
    assert portal.posts == []


async def test_unreadable_old_row_is_skipped(hass, portal):
    portal.rows["0020A"].append(("01.01.2020", "1AAA", "?"))
    await setup(hass)
    assert sensor(hass).state == "12503"


async def test_portal_down_at_start_recovers(hass, portal, freezer):
    portal.down = True
    entry = await setup(hass)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    portal.down = False
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED
    assert sensor(hass).state == "12503"


# --- Values

@pytest.mark.parametrize(
    ("value", "unit", "sent"),
    [("12547.9", "kWh", 12547), ("12547300", "Wh", 12547), ("12.547", "MWh", 12547), ("12548", "kWh", 12548)],
)
async def test_units_and_rounding(hass, portal, value, unit, sent):
    await setup(hass)
    meter(hass, value, unit)
    await submit(hass)
    assert portal.posts == [("A", sent, "2026-12-16")]
    assert sensor(hass).state == str(sent)


@pytest.mark.parametrize(
    ("value", "unit", "key"),
    [
        ("12547", None, "invalid_unit"), ("12547", "m³", "invalid_unit"),
        ("inf", "kWh", "invalid_readout_value"), ("nan", "kWh", "invalid_readout_value"),
        ("unavailable", "kWh", "invalid_readout_value"), ("1234567", "kWh", "invalid_readout_value"),
        ("0.5", "kWh", "readout_must_be_positive"), ("12503", "kWh", "readout_too_low"),
    ],
)
async def test_bad_values_are_not_sent(hass, portal, value, unit, key):
    await setup(hass)
    meter(hass, value, unit)
    await fails(hass, key)
    assert portal.posts == []


async def test_stale_sensor_is_not_sent(hass, portal, freezer):
    await setup(hass)
    meter(hass, "12547")
    meter(hass, "12547", entity="input_number.manual")
    freezer.tick(timedelta(hours=25))
    await fails(hass, "stale_readout")
    assert portal.posts == []


# --- Checks and submission

async def test_submit_selects_meter(hass, portal):
    await setup(hass)
    portal.form = portal.hist = "B"
    meter(hass, "12547")
    await submit(hass)
    assert portal.posts == [("A", 12547, "2026-12-16")]
    await fails(hass, "already_submitted_this_month")


async def test_no_switch_no_submission(hass, portal):
    await setup(hass)
    portal.form, portal.stuck = "B", True
    meter(hass, "12547")
    await fails(hass, "submit_failed")
    assert portal.posts == []


async def test_checks_use_current_portal_state(hass, portal):
    await setup(hass)
    portal.rows["0020A"].insert(0, ("02.12.2026", "1AAA", "12.600 kWh"))
    meter(hass, "12700")
    await fails(hass, "already_submitted_this_month")
    assert portal.posts == []
    assert sensor(hass).state == "12600"


async def test_portal_down_no_submission(hass, portal):
    await setup(hass)
    portal.down = True
    meter(hass, "12547")
    await fails(hass, "submit_failed")
    assert portal.posts == []


async def test_parallel_calls_submit_once(hass, portal):
    portal.close = False
    await setup(hass)
    meter(hass, "12547")
    results = await asyncio.gather(submit(hass), submit(hass), return_exceptions=True)
    assert len(portal.posts) == 1
    assert [getattr(r, "translation_key", None) for r in results] == [None, "already_submitted_this_month"]


async def test_lost_reply_is_confirmed(hass, portal):
    await setup(hass)
    portal.lose_reply = True
    meter(hass, "12547")
    await submit(hass)
    assert sensor(hass).state == "12547"


@pytest.mark.parametrize("lose_reply", [False, True])
async def test_unrecorded_is_an_error(hass, portal, lose_reply):
    await setup(hass)
    portal.record, portal.lose_reply = False, lose_reply
    meter(hass, "12547")
    await fails(hass, "not_confirmed")
    assert sensor(hass).state == "12503"


async def test_midnight_before_confirmation(hass, portal, freezer):
    freezer.move_to(datetime(2026, 12, 16, 23, 59, 59, tzinfo=ZoneInfo("Europe/Berlin")))
    await setup(hass)
    meter(hass, "12547")
    portal.on_post = lambda: freezer.tick(timedelta(seconds=5))
    await submit(hass)
    assert portal.posts == [("A", 12547, "2026-12-16")]


async def test_uses_home_assistant_time_zone(hass, portal, freezer):
    freezer.move_to(datetime(2026, 12, 31, 23, 30, tzinfo=ZoneInfo("UTC")))
    await setup(hass)
    meter(hass, "12547")
    await submit(hass)
    assert portal.posts == [("A", 12547, "2027-01-01")]


async def test_form_closed(hass, portal):
    await setup(hass)
    portal.meters["A"]["id"] = "other"
    meter(hass, "12547")
    await fails(hass, "form_closed")


async def test_replaced_meter_starts_without_history(hass, portal):
    await setup(hass)
    portal.meters["A"].update(number="1NEW", id="abl_0033_001")
    meter(hass, "140")
    await submit(hass)
    assert portal.posts == [("A", 140, "2026-12-16")]
    assert sensor(hass).state == "140"


@pytest.mark.parametrize("single", [True, False])
@pytest.mark.parametrize(
    "edit",
    [
        lambda page: f'<input id="sessionkey" value="{KEY}"><h1>Error</h1>',
        lambda page: page.split("<table>")[0],
        lambda page: page.replace(" Zählerstand ", " Stand "),
        lambda page: page.replace(" Zählernummer ", " Gerät "),
        lambda page: page.replace(" (ET)", "&nbsp;(ET)"),
        lambda page: page.replace(" (ET)", "\u00a0(ET)"),
    ],
)
async def test_changed_history_page_never_skips_checks(hass, portal, edit, single):
    if single:
        portal.keys, portal.hist = ["A"], "A"
    await setup(hass, {**DATA_A, "contract_account": None} if single else DATA_A)
    portal.rows["0020A"].insert(0, ("02.12.2026", "1AAA", "12.600 kWh"))
    portal.edit_history = edit
    for value in ("9000", "12700"):
        meter(hass, value)
        with pytest.raises(HomeAssistantError):
            await submit(hass)
    assert portal.posts == []


@pytest.mark.parametrize("newest", ["0020A", "0020B"])
async def test_former_account_with_same_meter(hass, portal, newest):
    portal.rows = {"0020A": [("01.01.2025", "1AAA", "5.000 kWh")], "0020B": [("01.01.2025", "1AAA", "5.000 kWh")]}
    portal.rows[newest].insert(0, ("01.11.2026", "1AAA", "12.000 kWh"))
    entry = await setup(hass, OLD)
    assert entry.data["contract_account"] == newest
    assert sensor(hass).state == "12000"


async def test_ambiguous_account_is_refused(hass, portal):
    portal.rows["0020B"] = list(portal.rows["0020A"])
    assert (await setup(hass, OLD)).state is ConfigEntryState.SETUP_RETRY


async def test_cancelled_call_keeps_lock(hass, portal):
    portal.close = False
    await setup(hass)
    meter(hass, "12547")
    sending, finish = threading.Event(), threading.Event()

    def block():
        sending.set()
        finish.wait(5)

    portal.on_post = block
    first = hass.async_create_task(submit(hass))
    # The clock is frozen, so wait in threads instead of using asyncio.sleep()
    assert await hass.loop.run_in_executor(None, sending.wait, 10)
    first.cancel()
    second = hass.async_create_task(submit(hass))
    await hass.loop.run_in_executor(None, threading.Event().wait, 0.3)
    finish.set()
    with pytest.raises(HomeAssistantError) as err:
        await second
    assert err.value.translation_key == "already_submitted_this_month"
    assert len(portal.posts) == 1
    assert first.cancelled()


async def test_several_registers_only_block_submission(hass, portal):
    portal.meters["A"]["second"] = True
    await setup(hass)
    assert sensor(hass).state == "12503"
    meter(hass, "12547")
    await fails(hass, "multiple_registers")
    assert portal.posts == []


# --- Several entries

async def test_several_entries(hass, portal):
    a, b = await setup(hass), await setup(hass, DATA_B)
    meter(hass, "12547")
    meter(hass, "8000", entity="sensor.b")
    await fails(hass, "entry_required")
    await submit(hass, config_entry_id=b.entry_id)
    assert [p[:2] for p in portal.posts] == [("B", 8000)]
    await hass.config_entries.async_unload(a.entry_id)
    await fails(hass, "entry_not_loaded", config_entry_id=a.entry_id)
    await fails(hass, "entry_not_loaded", config_entry_id="unknown")
    await hass.config_entries.async_remove(a.entry_id)
    await fails(hass, "already_submitted_this_month")


# --- Config flow

async def start(hass):
    return await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})


async def test_flow_two_meters(hass, portal):
    step = hass.config_entries.flow.async_configure
    flow = (await start(hass))["flow_id"]
    assert (await step(flow, {**OLD, "password": "bad"}))["errors"] == {"base": "invalid_auth"}
    assert (await step(flow, OLD))["step_id"] == "meter"
    result = await step(flow, {"delivery_point": B})
    assert (result["type"], result["title"]) == ("create_entry", "EAM Meter (Town, Farm 1)")
    await hass.async_block_till_done()
    assert sensor(hass).state == "7594"
    flow = (await start(hass))["flow_id"]
    await step(flow, OLD)
    assert (await step(flow, {"delivery_point": B}))["reason"] == "already_configured"


async def test_flow_single_meter(hass, portal):
    portal.keys, portal.hist = ["A"], "A"
    result = await hass.config_entries.flow.async_configure((await start(hass))["flow_id"], OLD)
    assert result["type"] == "create_entry" and result["data"]["contract_account"] is None
    await hass.async_block_till_done()
    assert sensor(hass).state == "12503"


async def test_flow_meter_without_history(hass, portal):
    portal.rows["0020A"] = []
    flow = (await start(hass))["flow_id"]
    await hass.config_entries.flow.async_configure(flow, OLD)
    result = await hass.config_entries.flow.async_configure(flow, {"delivery_point": A})
    assert result["errors"] == {"base": "account_not_found"}


async def test_reconfigure(hass, portal):
    entry = await setup(hass)
    step = hass.config_entries.flow.async_configure
    flow = (await entry.start_reconfigure_flow(hass))["flow_id"]
    result = await step(flow, {"username": "other", "entity_id": "sensor.new"})
    assert result["errors"] == {"password": "password_required"}
    assert (await step(flow, {"username": "u", "entity_id": "sensor.new"}))["step_id"] == "meter"
    assert (await step(flow, {"delivery_point": B}))["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert entry.data == {**DATA_B, "entity_id": "sensor.new", "delivery_point_name": "Town, Farm 1"}
    assert sensor(hass).state == "7594"


@pytest.mark.parametrize("data", [OLD, DATA_A])
async def test_changed_password_asks_once(hass, portal, freezer, data):
    portal.password = "new"
    entry = await setup(hass, data)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    logins = portal.logins
    for _ in range(10):
        freezer.tick(timedelta(minutes=5))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert portal.logins == logins
    (flow,) = hass.config_entries.flow.async_progress()
    step = hass.config_entries.flow.async_configure
    assert (await step(flow["flow_id"], {"password": "bad"}))["errors"] == {"base": "invalid_auth"}
    assert (await step(flow["flow_id"], {"password": "new"}))["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED


async def test_password_rejected_on_submission(hass, portal):
    await setup(hass)
    portal.password = "new"
    meter(hass, "12547")
    await fails(hass, "invalid_auth")
    assert len(hass.config_entries.flow.async_progress()) == 1


# --- Requests and logs

async def test_timeouts_and_no_secrets(hass, portal, caplog):
    caplog.set_level("DEBUG")
    await setup(hass)
    meter(hass, "12547")
    await submit(hass)
    assert all("?" not in url and timeout == (10, 30) for url, timeout in portal.calls)
    messages = [r.getMessage() for r in caplog.records if r.name.startswith("custom_components.eam_meter")]
    assert any("portal reply" in m for m in messages)
    assert not [m for m in messages if KEY in m or "good" in m or "Town" in m]
