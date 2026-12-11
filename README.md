### Novelan LADV9 Heat Pump Integration

This Home Assistant integration allows you to monitor and control your Novelan LADV9 Heat Pump using Home Assistant. You can configure the IP address of your heat pump through the Home Assistant UI and control the heating stages (1-4).

#### Features
- Monitor the current state of the heat pump.
- Control the heat pump

### Installation Instructions

1. **Download the Integration:**
   Clone or download the repository and place the `novelanladv9` folder in your `custom_components` directory.

2. **Install Required Packages:**
   Home Assistant installs the runtime libraries declared in the integration manifest. For local development, install the project dependencies:
   ```sh
   pip install -r requirements.txt
   ```

3. **Configure the Integration:**
   - Go to the Home Assistant UI.
   - Navigate to `Configuration` > `Integrations`.
   - Click on the `+ Add Integration` button.
   - Search for `Novelan LADV9` and follow the prompts to configure the IP address of your heat pump.

### Communication and upgrades

- **Luxtronik TCP** is the default for new and existing setups. It uses port `8889` by default. Some controllers use `8888`. For mapped readings and the heating and hot-water mode controls, TCP takes priority. WebSocket supplies readings and controls outside the TCP mapping and acts as a fallback if TCP is unavailable.
- **WebSocket** uses port `8214` for readings and controls. The integration also checks the controller clock over TCP when that port is reachable.
- Change the preferred protocol or TCP port under the integration's **Configure** options. Update the existing integration entry in place. The update reuses the existing entity IDs, sensor units and statistics metadata so Home Assistant can continue the same Recorder history. Keep the configured address the same during the update, since it is part of the existing unique IDs.
- **Clock warning.** If the controller clock differs from Home Assistant's by five minutes or more, check **Settings → System → Repairs**. Correct the time and time zone on the heat pump under **Service → Date and time**. The notice clears after a successful reading within the tolerance.

### Usage Examples

#### Monitoring the Heat Pump

Once the integration is set up, you can monitor the heat pump's current state through the Home Assistant UI. The sensor will display the current heating rate.

#### Controlling the Heat Pump

Select the heating or domestic hot-water operating mode in Home Assistant. The available modes depend on the heat pump.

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

### Tested Devices

This integration has been tested on the following devices:
- Novelan LADV9

### Integration with HACS

To integrate this custom component with HACS (Home Assistant Community Store):

1. **Add the Repository to HACS:**
   - Go to the HACS section in Home Assistant.
   - Click on the `+` button to add a new repository.
   - Select `Custom Repositories`.
   - Enter the URL of the repository and select the category as `Integration`.

2. **Install the Integration:**
   - After adding the repository, find the `Novelan LADV9` integration in the HACS store.
   - Click on `Install`.

3. **Configure the Integration:**
   - Follow the same configuration steps as mentioned above to set up the integration in Home Assistant.
