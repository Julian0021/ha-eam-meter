# EAM Meter Readout for Home Assistant

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://github.com/custom-components/hacs)
![Version](https://img.shields.io/badge/version-1.0.0-blue.svg)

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
- A `sensor`, `number` or `input_number` entity with device class `energy` that reports the meter reading in kWh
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

To change the credentials, entity or delivery point later, open the menu of the integration entry and select **Reconfigure**.

## Usage

### Sensor

`sensor.eam_meter_last_readout` shows the last reading recorded in the portal, in kWh. The reading date is available in the `date` attribute. The sensor updates every six hours and after each submission.

### Service

`eam_meter.submit_readout` submits the current value of the configured entity, rounded to the nearest whole kWh and dated today. It takes no parameters. Afterwards, it checks the portal's history and reports an error if the reading was not recorded.

If the integration is set up more than once, the service submits only for the entry that was loaded last.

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
| The readout was sent, but does not appear in the portal's history | Check the history in the portal before submitting again. The portal may have rejected the reading or not processed it yet. |
| The configured delivery point or contract account was not found | Select the delivery point again with **Reconfigure**. |
| Readout value must be greater than the last submitted readout | Check that the configured entity reports the total meter reading, not consumption over a period. |
| A reading was already submitted this month | Wait until the next calendar month. Readings recorded outside Home Assistant also count. |
| Multiple meter registers found | The meter has more than one register and is not supported. |

To enable debug logging, add the following to `configuration.yaml` and restart Home Assistant:

```yaml
logger:
  logs:
    custom_components.eam_meter: debug
```

## Support

Report problems through [GitHub Issues](https://github.com/Julian0021/ha-eam-meter/issues). Remove credentials and personal data from any logs you include.

## Author

[@Julian0021](https://github.com/Julian0021)
