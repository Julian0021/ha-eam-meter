# EAM Meter Readout for Home Assistant

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://github.com/custom-components/hacs)
![Version](https://img.shields.io/badge/version-1.0.1-blue.svg)

A custom Home Assistant integration that submits electricity meter readings to the EAM customer portal ([eam.mein-portal.de](https://eam.mein-portal.de/swp/eam/main.do)) and displays the most recent reading recorded there.

This is an unofficial project and is not affiliated with or endorsed by EAM.

## Features

- Submits the current value of a Home Assistant energy entity as a meter reading
- Provides a sensor with the last recorded reading and its date
- Supports portal logins with several delivery points and contract accounts
- Verifies that the portal recorded each submitted reading
- Rejects readings that are not greater than the last recorded reading
- Prevents more than one submission per calendar month

## Requirements

- Home Assistant 2024.11 or later
- An EAM customer portal account
- A `sensor` or `number` entity with device class `energy`, or an `input_number` entity, that contains the total meter reading. It must have an energy unit such as kWh, Wh or MWh.
- At least one reading in the portal's history. If there is none yet, enter the first one on the portal.
- A meter with a single register; meters with multiple registers, such as dual-tariff meters, are not supported

## Installation

### HACS

1. Add `https://github.com/Julian0021/ha-eam-meter` to HACS as a custom repository of type **Integration**.
2. Install **EAM Meter Readout**.
3. Restart Home Assistant.

### Manual

1. Copy `custom_components/eam_meter` to the `custom_components` directory of your Home Assistant configuration.
2. Restart Home Assistant.

## Configuration

1. Go to **Settings** > **Devices & services** > **Add integration**.
2. Search for **EAM Meter Readout**.
3. Enter your EAM portal username and password.
4. Select the entity that contains your meter reading.
5. If your login has more than one delivery point, select the one that the entity measures.

To change the credentials, entity or delivery point later, open the menu of the integration entry and select **Reconfigure**. To track a different meter, add a new entry instead, as the sensor's statistics would otherwise combine both meters.

If the portal rejects the saved password, Home Assistant asks for the new one.

## Usage

### Sensor

`sensor.eam_meter_last_readout` shows the last reading recorded in the portal, in kWh. The reading date is available in the `date` attribute. The sensor updates every six hours and after each submission.

### Service

`eam_meter.submit_readout` submits the current value of the configured entity, converted to kWh, rounded down to a whole number and dated today.

Before submitting, it reads the current state from the portal. Nothing is sent if:

- the portal already has a reading of this meter for the current calendar month
- the value is not greater than the last recorded reading
- the entity is a sensor that has not reported a value for more than 24 hours

After a meter replacement, make sure that the entity shows the reading of the new meter. The first reading of a new meter cannot be compared with an earlier one.

After each submission, the integration checks the portal's history and reports an error if the reading cannot be confirmed.

If the integration is set up more than once, specify the entry with `config_entry_id`. You can select it under **Developer tools** > **Actions** and copy the ID from the YAML view.

### Example automation

The following automation submits a reading at 09:00 on the first day of each month:

```yaml
automation:
  - alias: "Submit EAM meter reading monthly"
    trigger:
      - platform: time
        at: "09:00:00"
    condition:
      - condition: template
        value_template: "{{ now().day == 1 }}"
    action:
      - service: eam_meter.submit_readout
```

## Troubleshooting

| Message | Resolution |
|---|---|
| Invalid username or password | Check your portal login. |
| Failed to connect to EAM portal | Check your internet connection and that the portal is available. The log contains the details. |
| The readout was sent, but could not be confirmed | Check the history in the portal before submitting again. The portal may have recorded the reading, rejected it or not processed it yet. |
| The portal currently does not accept a reading | A reading may already have been submitted today. |
| No contract account could be matched to this meter | Enter a first reading for the meter on the portal, then try again. |
| The configured delivery point or contract account was not found | Select the delivery point again with **Reconfigure**. |
| Readout value must be greater than the last submitted readout | Check that the configured entity reports the total meter reading, not consumption over a period. |
| A reading was already submitted this month | Wait until the next calendar month. Readings recorded outside Home Assistant also count. |
| The meter has more than one register | This type of meter is not supported. |
| No readings found in the portal's history | Enter a first reading on the portal. If there are readings, the portal may have changed or returned an error page. |

To enable debug logging, add the following to `configuration.yaml` and restart Home Assistant:

```yaml
logger:
  logs:
    custom_components.eam_meter: debug
```

## Development

The tests use a simulated portal and do not contact EAM:

```sh
pip install -r tests/requirements.txt
python -m pytest
```

## Support

Report problems through [GitHub Issues](https://github.com/Julian0021/ha-eam-meter/issues). Debug logs can contain meter readings and text from the portal. Remove credentials and personal data before sharing them.

## Author

[@Julian0021](https://github.com/Julian0021)
