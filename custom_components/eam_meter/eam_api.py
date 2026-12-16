"""EAM API functions."""
import logging
import requests
import re
from datetime import date, datetime
from html import unescape
from typing import NamedTuple

_LOGGER = logging.getLogger(__name__)


# Seconds to wait for a connection and for a response
TIMEOUT = (10, 30)


class EamAuthError(ValueError):
    """The portal rejected the username or password."""


class EamAccountNotFoundError(ValueError):
    """No contract account could be matched to the meter."""


class EamFormClosedError(ValueError):
    """The portal currently offers no field for a reading."""


class EamUncertainError(Exception):
    """A reading was sent, but the portal's response was lost or an error."""


class Readout(NamedTuple):
    """A reading recorded by the portal."""

    date: date
    value: int


class MeterForm(NamedTuple):
    """The reading form of a delivery point."""

    selected_read: str
    meters: frozenset[str]
    # Meter-specific parts of the input ids, "abl_<device id>_<register>"
    field_prefixes: tuple[str, ...]
    max_digits: int | None


class DeliveryPoint(NamedTuple):
    """A delivery point offered by the meter reading form."""

    id: str
    label: str


class _Option(NamedTuple):
    value: str
    label: str
    selected: bool


def _log_response(step: str, response: requests.Response) -> None:
    """Log a page summary, without the URL or body as they hold private data."""
    text = response.text
    headings = [
        " ".join(re.sub(r'<[^>]+>', ' ', heading).split())
        for heading in re.findall(r'<h[12]\b[^>]*>(.*?)</h[12]>', text, re.DOTALL)
    ]
    _LOGGER.debug(
        "%s: HTTP %s, %s, %d characters, login form: %s, session key: %s, headings: %s",
        step,
        response.status_code,
        response.headers.get("Content-Type"),
        len(text),
        bool(re.search(r'<input[^>]*id=["\']passwd["\']', text)),
        bool(re.search(r'<input[^>]*id=["\']sessionkey["\']', text)),
        headings[:5],
    )


def _visible_text(html: str) -> str:
    """Return the visible text of a portal page."""
    html = re.sub(
        r'<(script|style)\b.*?</\1>|<!--.*?-->',
        ' ',
        html,
        flags=re.DOTALL | re.IGNORECASE,
    )
    return " ".join(unescape(re.sub(r'<[^>]*>', ' ', html)).split())


def _log_reply(html: str, session_key: str) -> None:
    """Log the reply to a submission, which says why a reading was rejected."""
    if not _LOGGER.isEnabledFor(logging.DEBUG):
        return
    # The dropdown only holds the addresses of the delivery points
    page = re.sub(r'<select\b.*?</select>', ' ', html, flags=re.DOTALL)
    page = page.replace(session_key, "<redacted>")
    scripts = re.findall(r'<script\b[^>]*>(.*?)</script>', page, re.DOTALL | re.IGNORECASE)
    _LOGGER.debug("Submit readout: portal reply: %s", _visible_text(page)[:10000])
    _LOGGER.debug(
        "Submit readout: reply scripts: %s", " ".join(" ".join(scripts).split())[:5000]
    )


def get_session_key(url: str, user: str, pwd: str) -> str:
    """
    Login to the service and extract the session key from the HTML response.

    Args:
        url: The login endpoint URL
        user: Username
        pwd: Password

    Returns:
        Session key extracted from the HTML response

    Raises:
        ValueError: If session key is not found
        requests.RequestException: If the HTTP request fails
    """
    # Sent as form data so the credentials do not end up in the URL
    files = {
        "oninputprocessing": (None, "LOGIN$LOGIN"),
        "p": (None, "EAM"),
        "timeout": (None, "86400000"),
        "user": (None, user),
        "passwd": (None, pwd),
    }

    response = requests.post(url, files=files, timeout=TIMEOUT)
    _log_response("Login", response)
    response.raise_for_status()

    pattern = r'<input[^>]*id=["\']sessionkey["\'][^>]*value=["\']([A-F0-9]+)["\']'
    match = re.search(pattern, response.text, re.IGNORECASE)

    if not match:
        if re.search(r'<input[^>]*id=["\']passwd["\']', response.text):
            raise EamAuthError("The portal rejected the username or password")
        raise ValueError("Session key not found in response")

    return match.group(1)


def _request_page(
    step: str, session_key: str, main_url: str, command: str, **fields: str
) -> str:
    """Send a portal command and return the resulting page."""
    files = {
        "oninputprocessing": (None, command),
        "p": (None, "EAM"),
        "sessionkey": (None, session_key),
        **{name: (None, value) for name, value in fields.items()},
    }
    response = requests.post(main_url, files=files, timeout=TIMEOUT)
    _log_response(step, response)
    response.raise_for_status()
    return response.text


def _parse_options(html: str, select_id: str) -> list[_Option]:
    """Return the options of a dropdown, or an empty list if there is none."""
    select = re.search(
        rf'<select\b[^>]*\bid="{select_id}"[^>]*>(.*?)</select>', html, re.DOTALL
    )
    if not select:
        return []

    # Grouped options are the contracts within an account, not separate accounts
    content = re.sub(r'<optgroup\b.*?</optgroup>', '', select.group(1), flags=re.DOTALL)
    options = []
    for attributes, label in re.findall(
        r'<option\b([^>]*)>(.*?)</option>', content, re.DOTALL
    ):
        value = re.search(r'\bvalue="([^"]*)"', attributes)
        if value:
            options.append(
                _Option(
                    unescape(value.group(1)),
                    " ".join(unescape(label).split()),
                    bool(re.search(r'\bselected\b', re.sub(r'"[^"]*"', '', attributes))),
                )
            )
    return options


def _selected(options: list[_Option]) -> _Option | None:
    """Return the selected option. A single option counts as selected."""
    if len(options) == 1:
        return options[0]
    return next((option for option in options if option.selected), None)


def _delivery_point_id(option: _Option) -> str:
    """Return the portal's ID from a value like "<address>:::<id>"."""
    return option.value.rsplit(":::", 1)[-1]


def _open_meter_form(
    session_key: str, main_url: str, delivery_point: str | None
) -> tuple[str, _Option]:
    """Open the reading form for a delivery point, or for the preselected one."""
    html = _request_page("Meter form", session_key, main_url, "menu$METER")
    options = _parse_options(html, "selected_read")
    selected = _selected(options)

    if delivery_point is not None and (
        selected is None or _delivery_point_id(selected) != delivery_point
    ):
        target = next(
            (o for o in options if _delivery_point_id(o) == delivery_point), None
        )
        if target is None:
            raise ValueError("The configured delivery point was not found in the portal")

        html = _request_page(
            "Meter form selection",
            session_key,
            main_url,
            "METER$CHANGE_SELECTED",
            timeout="1800000",
            selected_read=target.value,
        )
        selected = _selected(_parse_options(html, "selected_read"))
        if selected is None or _delivery_point_id(selected) != delivery_point:
            raise ValueError("The portal did not switch to the configured delivery point")

    if selected is None:
        raise ValueError("Selected read value not found")

    return html, selected


def get_delivery_points(session_key: str, main_url: str) -> list[DeliveryPoint]:
    """Return all delivery points for which the portal accepts readings."""
    html = _request_page("Meter form", session_key, main_url, "menu$METER")
    points = [
        DeliveryPoint(_delivery_point_id(option), option.label)
        for option in _parse_options(html, "selected_read")
    ]
    if not points:
        raise ValueError("No delivery points found")
    return points


def _open_history(session_key: str, main_url: str, contract_account: str | None) -> str:
    """Open the history for a contract account, or for the only one."""
    html = _request_page("Meter history", session_key, main_url, "menu$METERHISTORY")
    options = _parse_options(html, "vertragskonto")

    if contract_account is None:
        # The portal only shows the dropdown if there is a choice
        if len(options) > 1:
            raise ValueError("Multiple contract accounts found, reconfigure the integration")
        return html

    selected = _selected(options)
    if selected is not None and selected.value == contract_account:
        return html

    if contract_account not in [option.value for option in options]:
        raise ValueError("The configured contract account was not found in the portal")

    html = _request_page(
        "Meter history selection",
        session_key,
        main_url,
        "METERHISTORY$VKONT_CHANGE",
        timeout="1800000",
        vertragskonto=contract_account,
    )
    selected = _selected(_parse_options(html, "vertragskonto"))
    if selected is None or selected.value != contract_account:
        raise ValueError("The portal did not switch to the configured contract account")
    return html


def _parse_rows(html: str) -> list[dict[str, str]]:
    """Return the history rows as dictionaries of cell label to text."""
    rows = []
    for row in re.findall(r'<tr\b[^>]*>(.*?)</tr>', html, re.DOTALL):
        cells = {
            label.strip(): content.strip()
            for label, content in re.findall(
                r'<td\b[^>]*data-label="([^"]*)"[^>]*>(.*?)</td>', row, re.DOTALL
            )
        }
        if "Zählerstand" in cells:
            rows.append(cells)
    return rows


def _row_meter(row: dict[str, str]) -> str:
    """Return the meter number of a history row like "<number> (ET)"."""
    meter = unescape(row.get("Zählernummer", "")).split()
    if not meter:
        raise ValueError("Meter number not found in the history")
    return meter[0]


def _parse_meters(html: str) -> frozenset[str]:
    """Return the numbers of the meters shown in the reading form."""
    meters = frozenset(re.findall(r'Gerät:\s*([^\s|<]+)', html))
    if not meters:
        raise ValueError("Meter number not found in the reading form")
    return meters


def _parse_readouts(
    rows: list[dict[str, str]], meters: frozenset[str]
) -> tuple[list[Readout], list[date | None]]:
    """
    Read the history rows of the given meters.

    The history also lists replaced meters and may list other delivery points.

    Returns:
        Tuple of (readings, dates of unreadable rows). A date is None if it
        could not be read either.
    """
    readouts = []
    unreadable: list[date | None] = []
    for row in rows:
        if _row_meter(row) not in meters:
            continue

        value_text = row["Zählerstand"]
        date_text = row.get("Datum", "")
        _LOGGER.debug("Meter history: row with date %r, value %r", date_text, value_text)
        try:
            readout_date = datetime.strptime(date_text, "%d.%m.%Y").date()
        except ValueError:
            _LOGGER.warning("Unexpected readout date: %r", date_text)
            unreadable.append(None)
            continue

        # Decimals are dropped, as the portal only accepts whole kWh
        value = re.fullmatch(r'(\d{1,3}(?:\.\d{3})+|\d+)(?:,\d+)?\s*kWh', value_text)
        if not value:
            _LOGGER.warning("Unexpected readout value: %r", value_text)
            unreadable.append(readout_date)
            continue

        readouts.append(Readout(readout_date, int(value.group(1).replace('.', ''))))

    _LOGGER.debug("Meter history: %d readouts", len(readouts))
    return readouts, unreadable


def resolve_delivery_point(
    session_key: str, main_url: str, delivery_point: str | None
) -> tuple[DeliveryPoint, str | None]:
    """
    Find the contract account that belongs to a delivery point.

    The form and the history use different IDs and may preselect different
    meters, so both are matched by the meter number shown on each page.

    Args:
        session_key: The session key from login
        main_url: The main URL
        delivery_point: The delivery point ID, or None for the preselected one

    Returns:
        Tuple of (delivery point, contract account). The contract account is
        None if the portal login has only one.

    Raises:
        EamAccountNotFoundError: If no contract account has readings of the meter
        ValueError: If a page has an unexpected format
        requests.RequestException: If the HTTP request fails
    """
    html, selected = _open_meter_form(session_key, main_url, delivery_point)
    point = DeliveryPoint(_delivery_point_id(selected), selected.label)
    meters = _parse_meters(html)

    html = _request_page("Meter history", session_key, main_url, "menu$METERHISTORY")
    accounts = _parse_options(html, "vertragskonto")
    if not accounts:
        return point, None

    # A former contract account may still list the meter, so use the latest one
    candidates = []
    for account in accounts:
        rows = _parse_rows(_open_history(session_key, main_url, account.value))
        readouts, _ = _parse_readouts(rows, meters)
        if readouts:
            candidates.append((max(readouts).date, account.value))

    if not candidates:
        raise EamAccountNotFoundError("No contract account found for the selected meter")
    candidates.sort(reverse=True)
    if len(candidates) > 1 and candidates[0][0] == candidates[1][0]:
        raise ValueError("Several contract accounts match the selected meter")
    return point, candidates[0][1]


def get_meter_form(
    session_key: str, main_url: str, delivery_point: str
) -> MeterForm:
    """
    Open the reading form of the configured delivery point.

    Raises:
        ValueError: If the delivery point or the meter number is not found
        requests.RequestException: If the HTTP request fails
    """
    html, selected = _open_meter_form(session_key, main_url, delivery_point)
    meters = _parse_meters(html)

    # The portal identifies the reading inputs by id; they have no name attribute
    prefixes = tuple(sorted(set(re.findall(r'id="(abl_\d+_\d+)_ablesungV"', html))))
    digits = [
        int(value)
        for field in re.findall(r'<input\b[^>]*\bid="abl_\d+_\d+_ablesungV"[^>]*>', html)
        for value in re.findall(r'\bmaxlength="(\d+)"', field)
    ]
    return MeterForm(selected.value, meters, prefixes, min(digits, default=None))


def get_readouts(
    session_key: str,
    main_url: str,
    contract_account: str | None,
    meters: frozenset[str],
) -> tuple[list[Readout], list[date | None]]:
    """Get the recorded readings of the given meters, see _parse_readouts."""
    rows = _parse_rows(_open_history(session_key, main_url, contract_account))
    if not rows:
        # This may also be an error page, so never treat it as "no readings yet"
        raise ValueError("No readings found in the portal's history")
    return _parse_readouts(rows, meters)


def get_last_readout(
    session_key: str,
    main_url: str,
    contract_account: str | None,
    meters: frozenset[str],
) -> Readout | None:
    """
    Get the newest reading, or None if only other meters have readings.

    None is expected after a meter was replaced.

    Raises:
        ValueError: If a row that may be the newest one cannot be read
        requests.RequestException: If the HTTP request fails
    """
    readouts, unreadable = get_readouts(session_key, main_url, contract_account, meters)
    # Readings only increase, so the highest one of a day is the newest
    newest = max(readouts, default=None)
    if any(day is None or newest is None or day >= newest.date for day in unreadable):
        raise ValueError("The newest readout has an unexpected format")
    return newest


def fetch_state(
    username: str,
    password: str,
    main_url: str,
    delivery_point: str,
    contract_account: str | None,
) -> tuple[str, MeterForm, Readout | None]:
    """Log in and return the session key, the reading form and the newest reading."""
    session_key = get_session_key(main_url, username, password)
    form = get_meter_form(session_key, main_url, delivery_point)
    return (
        session_key,
        form,
        get_last_readout(session_key, main_url, contract_account, form.meters),
    )


def submit_readout(
    session_key: str,
    main_url: str,
    delivery_point: str,
    expected: MeterForm,
    readout_kwh: int,
    readout_date: date,
) -> None:
    """
    Send a reading. This does not show whether the portal recorded it.

    Raises:
        EamUncertainError: If the reading was sent, but the response is missing
            or an error. The portal may have recorded it.
        EamFormClosedError: If the portal offers no field for a reading
        ValueError: If the form changed. Nothing was sent.
        requests.RequestException: If opening the form fails. Nothing was sent.
    """
    # The history was opened since, so bring the session back to the form
    form = get_meter_form(session_key, main_url, delivery_point)
    if not form.field_prefixes:
        raise EamFormClosedError("The portal offers no field for a reading")
    if form != expected:
        raise ValueError("The reading form changed during the submission")
    if len(form.field_prefixes) > 1:
        raise ValueError("Multiple meter registers found, only one is supported")
    prefix = form.field_prefixes[0]

    files = {
        'oninputprocessing': (None, 'METER$SICHERN'),
        'p': (None, 'EAM'),
        'sessionkey': (None, session_key),
        'timeout': (None, '1800000'),
        f'{prefix}_datum': (None, readout_date.isoformat()),
        f'{prefix}_ablesungV': (None, str(readout_kwh)),
        'selected_read': (None, form.selected_read),
    }
    try:
        response = requests.post(main_url, files=files, timeout=TIMEOUT)
        _log_response("Submit readout", response)
        _log_reply(response.text, session_key)
        response.raise_for_status()
    except requests.RequestException as err:
        raise EamUncertainError(str(err)) from err


def is_recorded(
    username: str,
    password: str,
    main_url: str,
    contract_account: str | None,
    meters: frozenset[str],
    readout: Readout,
) -> bool:
    """Log in again and return whether the history contains a reading."""
    session_key = get_session_key(main_url, username, password)
    return readout in get_readouts(session_key, main_url, contract_account, meters)[0]
