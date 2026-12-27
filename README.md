# Novelan LADV9 Heat Pump

This Home Assistant integration reads a Novelan LADV9 heat pump over the local network. The integration polls sensor readings once a minute and exposes the operating modes that the controller offers for heating and hot water.

## Installation

Use either HACS or a manual installation.

- **HACS** — Open the custom repositories menu in HACS, add this repository as an integration, then download **Novelan LADV9 Heat Pump**.
- **Manual** — Copy the entire `custom_components/novelanladv9` folder into your Home Assistant configuration directory under `custom_components/`. Verify that `custom_components/novelanladv9/manifest.json` exists.

Restart Home Assistant. Under **Settings → Devices & services → Add integration**, search for **Novelan LADV9 Heat Pump**. Enter the controller's IP address or hostname and PIN. Home Assistant installs the dependencies listed in the manifest.

## Communication and upgrades

- **Luxtronik TCP** is the default for new and existing setups. It uses port `8889` by default. Some controllers use `8888`. For mapped readings and the heating and hot-water mode controls, TCP takes priority. WebSocket supplies readings and controls outside the TCP mapping and acts as a fallback if TCP is unavailable.
- **WebSocket** uses port `8214` for readings and controls. The integration also checks the controller clock over TCP when that port is reachable.
- Change the address, PIN, preferred protocol or TCP port under the integration's **Configure** options. Update the existing integration entry in place. The update reuses the existing entity IDs, sensor units and statistics metadata so Home Assistant can continue the same Recorder history. Keep the configured address the same during the update, since it is part of the existing unique IDs.
- **Clock warning.** If the controller clock differs from Home Assistant's by five minutes or more, check **Settings → System → Repairs**. Correct the time and time zone on the heat pump under **Service → Date and time**. The notice clears after a successful reading within the tolerance.

### Usage Examples

#### Monitoring the Heat Pump

Once the integration is set up, you can monitor the heat pump's current state through the Home Assistant UI. The sensor will display the current heating rate.

#### Controlling the Heat Pump

Select the heating or domestic hot-water operating mode in Home Assistant. The integration checks the controller’s response before displaying the new mode. The available modes depend on the heat pump.

With **Luxtronik TCP** selected, open your Novelan LADV9 device under **Settings → Devices & services** to edit these values in steps of 0.5 °C or 0.5 K:

- **Hot water target temperature** is the temperature you request for the domestic hot-water tank. The controller can use a lower effective target based on what the heat pump can reach. [Novelan WPR-Net manual, p. 24](https://www.novelan.com/download/18.682db7e519782568f99387e/1752826608210/Betriebsanleitung_Regler_WPR-Net_Teil_1.pdf#page=24)
- **Heating correction** raises or lowers the return temperature target calculated from the heating curve. A correction of 0 K leaves that target as calculated.
- **Heating curve endpoint** sets the reference return temperature at −20 °C outdoors. **Heating curve offset** is the warm-weather reference value at +20 °C outdoors. A value of 20 °C is neutral. [Novelan WPR-Net manual, pp. 19–20](https://www.novelan.com/download/18.682db7e519782568f99387e/1752826723184/Betriebsanleitung_Regler_WPR-Net_Teil_1.pdf#page=19)
- **Night setback** changes the return temperature target during setback periods. A value of −4 K lowers it by 4 °C. [Novelan WPR-Net manual, p. 20](https://www.novelan.com/download/18.682db7e519782568f99387e/1752826723184/Betriebsanleitung_Regler_WPR-Net_Teil_1.pdf#page=20)

The integration reads back each change from the heat pump before updating the displayed setting. You can also use these entities in dashboards and automations with the `number.set_value` action. [Home Assistant Number documentation](https://www.home-assistant.io/integrations/number/)

#### Heating curve dashboard card

With **Luxtronik TCP** selected, restart Home Assistant after installing the update and reload the dashboard. Edit a dashboard, choose **Add card**, switch to **By card**, and select **Novelan Heizkurve / Heating curve**. If you have more than one heat pump, choose its heating hysteresis sensor in the card editor. The YAML card type is `custom:novelan-heating-curve` and its `entity` is the integration's **Heating hysteresis** sensor.

The integration registers the JavaScript module in Home Assistant's default dashboard resource storage. If you manage dashboard resources in YAML, add `/novelanladv9/heating-curve.js` with `type: module` to `lovelace.resources` in `configuration.yaml`, then reload dashboard resources and refresh the browser. [Home Assistant dashboard resources](https://contributors.home-assistant.io/frontend/custom-ui/resources/)

The card redraws the day and night curves when the confirmed settings change. Select **Day** or **Night** to display the heating hysteresis band around that curve. With a setting of 2 K, the band extends 2 °C above and below the curve. The card reads the hysteresis from the controller. [Novelan WPR-Net manual, p. 24](https://www.novelan.com/download/18.682db7e519782568f993875/1752826607697/Betriebsanleitung_Regler_WPR-Net_2.1_Teil_2.pdf#page=24)

The curves are approximations based on the configured endpoint, offset, heating correction and night setback. The dot shows the controller's actual target at the current outdoor temperature. Operating limits, schedules and the active operating mode can affect that target. The dot is shown when the outdoor temperature is within the chart's −20 to +20 °C range. [Novelan WPR-Net manual, pp. 19–20](https://www.novelan.com/download/18.682db7e519782568f99387e/1752826723184/Betriebsanleitung_Regler_WPR-Net_Teil_1.pdf#page=19)

#### Hysteresis (Hysterese HR and Hysterese WW)

Hysteresis is a temperature gap that lets the temperature move a little before the controller calls for heat again. A gap of **2 K** is a difference of **2 °C**.

- **Heating hysteresis (HR, parameter `88`)** sets the switching band around the target return temperature. The heating curve sets that target from the outdoor temperature.
- **Hot-water hysteresis (WW, parameter `74`)** sets how far the tank may cool below the effective target before reheating is requested. For example, with an effective target of **50 °C** and a hysteresis of **2 K**, reheating is requested around **48 °C** when the operating mode and time schedule permit it.

Adjust hysteresis at the controller under **Service → Settings → Temperatures**, where available for your access level. [Novelan WPR-Net manual, p. 24](https://www.novelan.com/download/18.3bfdb88519994b0a9e437a4/1760599682354/Betriebsanleitung_WPR-NET-2-1.pdf#page=24)

## Development and testing

Use Python 3.14.2 or newer for the current Home Assistant release. Run these commands from the repository root in an isolated environment.

```sh
python3.14 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-test.txt
python -m pip check
python -m compileall -q custom_components tools
python -m pytest -q
```

The tests simulate the heat pump. They exercise Home Assistant setup, entity registration, service calls, options reload and unload without contacting a device. Pytest measures statements and branches across `custom_components/` and `tools/` and fails below 96% combined coverage. CI runs the suite on current Home Assistant and the minimum version declared in `hacs.json`.

Use Node.js 22.18 or newer to test the dashboard card. The test runner checks at least 96% coverage for lines, functions and branches in the integration's JavaScript.

```sh
node --test --experimental-test-coverage --test-coverage-include='custom_components/**/*.js' --test-coverage-lines=96 --test-coverage-functions=96 --test-coverage-branches=96 tests/heating-curve.test.mjs
```

Run diagnostic scripts as modules, e.g. `python -m tools.novelan_probe --help`. The control test script writes to a real device when given connection details. The demo log parser supports the fixed layout through DTA 9002 and rejects newer variable-header files.
