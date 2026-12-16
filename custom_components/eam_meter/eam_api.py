"""EAM API functions."""
import logging
import requests
import re
from datetime import date, datetime
from html import unescape
from typing import NamedTuple

_LOGGER = logging.getLogger(__name__)


class EamAuthError(ValueError):
    """The portal rejected the username or password."""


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


def _inline_scripts(html: str) -> str:
    """Return the inline scripts of a portal page with session keys masked."""
    scripts = re.findall(r'<script\b[^>]*>(.*?)</script>', html, re.DOTALL | re.IGNORECASE)
    text = " ".join(" ".join(scripts).split())
    return re.sub(r'[A-Fa-f0-9]{24,}', '<redacted>', text)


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

    response = requests.post(url, files=files)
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
    response = requests.post(main_url, files=files)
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
        ValueError: If no matching contract account is found
        requests.RequestException: If the HTTP request fails
    """
    html, selected = _open_meter_form(session_key, main_url, delivery_point)
    point = DeliveryPoint(_delivery_point_id(selected), selected.label)
    meters = set(re.findall(r'Gerät:\s*([^\s|<]+)', html))

    html = _request_page("Meter history", session_key, main_url, "menu$METERHISTORY")
    accounts = _parse_options(html, "vertragskonto")
    if not accounts:
        return point, None
    if not meters:
        raise ValueError("Meter number not found in the reading form")

    for account in accounts:
        html = _open_history(session_key, main_url, account.value)
        numbers = {row.get("Zählernummer", "").split(" ")[0] for row in _parse_rows(html)}
        if meters & numbers:
            return point, account.value

    raise ValueError("No contract account found for the selected meter")


def get_meter_form(
    session_key: str, main_url: str, delivery_point: str
) -> tuple[str, str]:
    """
    Get the form values needed to submit a reading.

    Args:
        session_key: The session key from login
        main_url: The main URL
        delivery_point: The configured delivery point ID

    Returns:
        Tuple of (selected_read, field_prefix), where field_prefix is the
        meter-specific part of the input ids, e.g. "abl_<device id>_<register>"

    Raises:
        ValueError: If the delivery point or a single meter register is not found
        requests.RequestException: If the HTTP request fails
    """
    html, selected = _open_meter_form(session_key, main_url, delivery_point)

    # The portal identifies the reading inputs by id; they have no name attribute
    prefixes = set(re.findall(r'id=["\'](abl_\d+_\d+)_ablesungV["\']', html))

    if not prefixes:
        raise ValueError("Meter reading field not found")

    if len(prefixes) > 1:
        raise ValueError("Multiple meter registers found, only one is supported")

    return selected.value, prefixes.pop()


def post_readout(
    session_key: str,
    selected_read: str,
    field_prefix: str,
    readout_kwh: int,
    main_url: str,
) -> bool:
    """
    Post meter readout to the EAM portal.
    
    Args:
        session_key: The session key from login
        selected_read: The selected read value from the meter form
        field_prefix: The meter-specific input id prefix from the meter form
        readout_kwh: The meter reading in kWh
        main_url: The main URL
    
    Returns:
        True if successful, False otherwise
    
    Raises:
        ValueError: If readout is invalid
        requests.RequestException: If the HTTP request fails
    """
    if readout_kwh < 0:
        raise ValueError("Readout must be a non-negative integer value")

    if not selected_read:
        raise ValueError("Selected read value is required")

    if not field_prefix:
        raise ValueError("Field prefix is required")
    
    today = date.today().isoformat()
    
    files = {
        'oninputprocessing': (None, 'METER$SICHERN'),
        'p': (None, 'EAM'),
        'sessionkey': (None, session_key),
        'timeout': (None, '1800000'),
        f'{field_prefix}_datum': (None, today),
        f'{field_prefix}_ablesungV': (None, str(readout_kwh)),
        'selected_read': (None, selected_read)
    }
    
    response = requests.post(main_url, files=files)
    _log_response("Submit readout", response)
    # HTTP 200 does not mean the reading was accepted; the page text says why
    _LOGGER.debug("Submit readout: portal reply: %s", _visible_text(response.text)[:10000])
    _LOGGER.debug("Submit readout: reply scripts: %s", _inline_scripts(response.text)[:5000])
    response.raise_for_status()

    return response.status_code == 200


def get_last_readout(
    session_key: str, main_url: str, contract_account: str | None
) -> tuple[int, str]:
    """
    Get the last submitted readout from the EAM portal.
    
    Args:
        session_key: The session key from login
        main_url: The main URL
        contract_account: The configured contract account, or None if there is only one

    Returns:
        Tuple of (value: int, date: str) where date is in DD.MM.YYYY format

    Raises:
        ValueError: If the newest readout is missing or has an unexpected format
        requests.RequestException: If the HTTP request fails
    """
    rows = _parse_rows(_open_history(session_key, main_url, contract_account))

    # The page has one table per meter, so compare the dates of all rows instead
    # of relying on their order. Value and date always come from the same row.
    readouts = []
    for cells in rows:
        value_text = cells["Zählerstand"]
        date_text = cells.get("Datum", "")
        _LOGGER.debug("Meter history: row with date %r, value %r", date_text, value_text)
        try:
            readout_date = datetime.strptime(date_text, "%d.%m.%Y")
        except ValueError as err:
            raise ValueError(f"Unexpected last readout date: {date_text!r}") from err
        readouts.append((readout_date, value_text))

    _LOGGER.debug("Meter history: %d readouts", len(readouts))
    if not readouts:
        raise ValueError("Last readout not found")

    # On equal dates, max() keeps the row listed first
    readout_date, value_text = max(readouts, key=lambda readout: readout[0])

    # Decimals are dropped, as the portal only accepts whole kWh
    kWh_match = re.fullmatch(r'(\d{1,3}(?:\.\d{3})+|\d+)(?:,\d+)?\s*kWh', value_text)
    if not kWh_match:
        raise ValueError(f"Unexpected last readout value: {value_text!r}")

    kWh_value = int(kWh_match.group(1).replace('.', ''))
    date_str = readout_date.strftime("%d.%m.%Y")
    _LOGGER.debug("Meter history: newest readout is %d kWh on %s", kWh_value, date_str)

    return (kWh_value, date_str)
