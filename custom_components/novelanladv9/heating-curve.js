const CARD_TYPE = "novelan-heating-curve";
const EDITOR_TYPE = `${CARD_TYPE}-editor`;
const CURVE_ENTITY = "novelan_heating_curve";
const OUTDOOR_MIN = -20;
const OUTDOOR_MAX = 20;

const COPY = {
  de: {
    title: "Heizkurve",
    outdoor: "Außentemperatur",
    target: "Rücklauf-Soll",
    day: "Tag",
    night: "Nacht",
    hysteresis: "Hysterese HR",
    endpoint: "Endpunkt",
    base: "Parallelverschiebung",
    correction: "Heizkorrektur",
    setback: "Nachtabsenkung",
    point: "Aktueller Reglerwert",
    model: "Berechnete Heizkurve",
    unavailable: "Heizkurvendaten fehlen. Prüfe die Luxtronik-TCP-Verbindung.",
    source: "Wärmepumpe",
  },
  en: {
    title: "Heating curve",
    outdoor: "Outdoor temperature",
    target: "Return temperature target",
    day: "Day",
    night: "Night",
    hysteresis: "Heating hysteresis",
    endpoint: "Endpoint",
    base: "Curve offset",
    correction: "Heating correction",
    setback: "Night setback",
    point: "Current controller reading",
    model: "Calculated heating curve",
    unavailable: "Heating curve data is unavailable. Check the Luxtronik TCP connection.",
    source: "Heat pump",
  },
};

function language(hass) {
  return (hass?.language || "en").startsWith("de") ? "de" : "en";
}

function availableCurves(hass) {
  return Object.values(hass?.states ?? {}).filter(
    (state) => state.attributes[CURVE_ENTITY] === true,
  );
}

function temperature(value) {
  return Number.isFinite(value) ? value : null;
}

function readCurve(state) {
  if (!state || state.state === "unavailable") return null;
  const { endpoint, base, correction, night_setback, outdoor_temperature, return_target } =
    state.attributes;
  if (![endpoint, base, correction, night_setback].every(Number.isFinite)) return null;

  const hysteresis = Number(state.state);
  return {
    endpoint,
    base,
    correction,
    setback: night_setback,
    hysteresis: Number.isFinite(hysteresis) && hysteresis > 0 ? hysteresis : null,
    outside: temperature(outdoor_temperature),
    target: temperature(return_target),
  };
}

function dayTarget(settings, outside) {
  // The neutral curve uses the -20°C and +20°C reference temperatures.
  const coldFraction = 2 * (20 - outside) / (60 - outside);
  return settings.base + (settings.endpoint - 20) * coldFraction + settings.correction;
}

function plotCurve(canvas, settings, bandMode, copy, format, host) {
  const { width, height } = canvas.getBoundingClientRect();
  if (!width || !height) return;
  const ratio = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  const ctx = canvas.getContext("2d");
  ctx.scale(ratio, ratio);

  const theme = getComputedStyle(host);
  const ink = theme.getPropertyValue("--primary-text-color").trim() || "#182b35";
  const muted = theme.getPropertyValue("--secondary-text-color").trim() || "#52636c";
  const grid = theme.getPropertyValue("--divider-color").trim() || "rgba(120,140,151,.27)";
  const dayColor = theme.getPropertyValue("--novelan-curve-day").trim() || "#14868d";
  const nightColor = theme.getPropertyValue("--novelan-curve-night").trim() || "#be7529";
  const band = settings.hysteresis ?? 0;
  const domain = Array.from({ length: 41 }, (_, index) => OUTDOOR_MIN + index);
  const day = domain.map((outside) => dayTarget(settings, outside));
  const night = day.map((target) => target + settings.setback);
  const center = bandMode === "night" ? night : day;
  const visiblePoint = settings.outside !== null && settings.target !== null &&
    settings.outside >= OUTDOOR_MIN && settings.outside <= OUTDOOR_MAX;
  const extent = [...day, ...night, ...center.map((value) => value + band),
    ...center.map((value) => value - band)];
  if (visiblePoint) extent.push(settings.target);
  const bottomValue = Math.floor((Math.min(...extent) - 1) / 5) * 5;
  const topValue = Math.ceil((Math.max(...extent) + 1) / 5) * 5;
  const step = topValue - bottomValue > 35 ? 10 : 5;
  const left = 38;
  const right = width - 18;
  const top = 27;
  const bottom = height - 46;
  const x = (outside) => left + (outside - OUTDOOR_MIN) / (OUTDOOR_MAX - OUTDOOR_MIN) * (right - left);
  const y = (target) => bottom - (target - bottomValue) / (topValue - bottomValue) * (bottom - top);

  ctx.font = "12px system-ui, sans-serif";
  ctx.textBaseline = "middle";
  ctx.fillStyle = muted;
  ctx.fillText(`${copy.target} (°C)`, left, 10);
  ctx.strokeStyle = grid;
  ctx.textAlign = "right";
  for (let value = bottomValue; value <= topValue; value += step) {
    ctx.beginPath();
    ctx.moveTo(left, y(value));
    ctx.lineTo(right, y(value));
    ctx.stroke();
    ctx.fillText(format(value, 0), left - 8, y(value));
  }
  ctx.textAlign = "center";
  for (let value = OUTDOOR_MIN; value <= OUTDOOR_MAX; value += 10) {
    ctx.beginPath();
    ctx.moveTo(x(value), top);
    ctx.lineTo(x(value), bottom);
    ctx.stroke();
    ctx.fillText(format(value, 0), x(value), bottom + 13);
  }
  ctx.fillText(`${copy.outdoor} (°C)`, (left + right) / 2, height - 8);

  const drawLine = (values, color, dash) => {
    ctx.beginPath();
    values.forEach((value, index) => {
      if (index === 0) ctx.moveTo(x(domain[index]), y(value));
      else ctx.lineTo(x(domain[index]), y(value));
    });
    ctx.lineWidth = 2.5;
    ctx.strokeStyle = color;
    ctx.setLineDash(dash);
    ctx.stroke();
    ctx.setLineDash([]);
  };

  if (band > 0) {
    ctx.beginPath();
    center.forEach((value, index) => ctx.lineTo(x(domain[index]), y(value + band)));
    for (let index = center.length - 1; index >= 0; index--) {
      ctx.lineTo(x(domain[index]), y(center[index] - band));
    }
    ctx.closePath();
    ctx.fillStyle = bandMode === "night" ? nightColor : dayColor;
    ctx.globalAlpha = 0.18;
    ctx.fill();
    ctx.globalAlpha = 1;
  }
  drawLine(day, dayColor, []);
  drawLine(night, nightColor, [6, 4]);

  if (visiblePoint) {
    const markerX = x(settings.outside);
    ctx.beginPath();
    ctx.strokeStyle = muted;
    ctx.setLineDash([3, 4]);
    ctx.lineWidth = 1;
    ctx.moveTo(markerX, top);
    ctx.lineTo(markerX, bottom);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = ink;
    ctx.beginPath();
    ctx.arc(markerX, y(settings.target), 4.5, 0, 2 * Math.PI);
    ctx.fill();
  }
}

class NovelanHeatingCurveCard extends HTMLElement {
  static getStubConfig(hass) {
    return { entity: availableCurves(hass)[0]?.entity_id ?? "" };
  }

  static getConfigElement() {
    return document.createElement(EDITOR_TYPE);
  }

  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._bandMode = "day";
    this.shadowRoot.innerHTML = `
      <style>
        :host { --novelan-curve-day: #14868d; --novelan-curve-night: #be7529; }
        .card { padding: 18px 16px 16px; }
        h2 { font-size: 1.28rem; margin: 0 0 3px; font-weight: 650; }
        .muted, dt { color: var(--secondary-text-color, #52636c); }
        .subtitle, .point, .unavailable { margin: 0; font-size: .88rem; }
        .unavailable { padding: 14px 0 2px; }
        canvas { display: block; width: 100%; height: 245px; margin: 14px 0 4px; }
        .legend { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
        button { cursor: pointer; border: 1px solid var(--divider-color, #d6e0e3);
          border-radius: 999px; background: transparent; color: inherit;
          padding: 5px 10px; min-height: 32px; font: inherit; }
        button[aria-pressed="true"] { background: var(--secondary-background-color, #eaf3f3);
          border-color: var(--secondary-text-color, #52636c); }
        button::before { content: ""; display: inline-block; vertical-align: middle;
          width: 13px; margin-right: 6px; border-top: 2px solid var(--novelan-curve-day); }
        button[data-mode="night"]::before { border-top: 2px dashed var(--novelan-curve-night); }
        .band { font-size: .83rem; margin-inline-start: 4px; }
        .point { margin-top: 12px; }
        dl { margin: 14px 0 0; padding: 12px 0 0; border-top: 1px solid var(--divider-color, #d6e0e3);
          display: grid; grid-template-columns: repeat(auto-fit, minmax(116px, 1fr)); gap: 10px; }
        dt { font-size: .78rem; }
        dd { font-weight: 600; margin: 2px 0 0; }
      </style>
      <ha-card>
        <div class="card">
          <h2></h2>
          <p class="subtitle muted"></p>
          <p class="unavailable" hidden></p>
          <div class="chart" hidden>
            <canvas role="img"></canvas>
            <div class="legend">
              <button type="button" data-mode="day"></button>
              <button type="button" data-mode="night"></button>
              <span class="band muted"></span>
            </div>
            <p class="point"></p>
            <dl></dl>
          </div>
        </div>
      </ha-card>`;
    this._canvas = this.shadowRoot.querySelector("canvas");
    this._buttons = [...this.shadowRoot.querySelectorAll("button")];
    this._resize = new ResizeObserver(() => this._draw());
    for (const button of this._buttons) {
      button.addEventListener("click", () => {
        this._bandMode = button.dataset.mode;
        this._render();
      });
    }
  }

  connectedCallback() {
    this._resize.observe(this._canvas);
    this._render();
  }

  disconnectedCallback() {
    this._resize.disconnect();
  }

  setConfig(config) {
    this._config = config;
    this._state = this._hass?.states[config.entity];
    this._render();
  }

  set hass(hass) {
    const state = hass.states[this._config?.entity];
    const changed = state !== this._state || language(hass) !== language(this._hass) ||
      hass.themes !== this._hass?.themes;
    this._hass = hass;
    this._state = state;
    if (changed) this._render();
  }

  getCardSize() {
    return 5;
  }

  _format(value, digits = 1) {
    return value.toLocaleString(language(this._hass), {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    });
  }

  _draw() {
    if (!this._settings || !this.isConnected) return;
    plotCurve(this._canvas, this._settings, this._bandMode, COPY[language(this._hass)],
      (value, digits) => this._format(value, digits), this);
  }

  _render() {
    const copy = COPY[language(this._hass)];
    const settings = this._settings = readCurve(this._state);
    const root = this.shadowRoot;
    root.querySelector("h2").textContent = copy.title;
    root.querySelector(".subtitle").textContent = copy.model;
    const unavailable = root.querySelector(".unavailable");
    unavailable.hidden = settings !== null;
    unavailable.textContent = copy.unavailable;
    root.querySelector(".chart").hidden = settings === null;
    if (!settings) return;

    for (const button of this._buttons) {
      button.textContent = copy[button.dataset.mode];
      button.setAttribute("aria-pressed", String(button.dataset.mode === this._bandMode));
    }
    const band = root.querySelector(".band");
    band.textContent = settings.hysteresis === null
      ? `${copy.hysteresis} · —`
      : `${copy.hysteresis} · ±${this._format(settings.hysteresis)} K`;
    const point = root.querySelector(".point");
    point.hidden = settings.outside === null || settings.target === null;
    point.textContent = point.hidden ? "" :
      `${copy.point} · ${this._format(settings.outside)} °C → ${this._format(settings.target)} °C`;
    this._canvas.setAttribute("aria-label", `${copy.model}. ${copy.outdoor} → ${copy.target}. ${band.textContent}. ${point.textContent}`);
    const details = root.querySelector("dl");
    details.replaceChildren();
    for (const [key, unit] of [
      ["endpoint", "°C"], ["base", "°C"], ["correction", "K"], ["setback", "K"],
    ]) {
      const row = document.createElement("div");
      const title = document.createElement("dt");
      title.textContent = copy[key];
      const value = document.createElement("dd");
      value.textContent = `${this._format(settings[key])} ${unit}`;
      row.append(title, value);
      details.append(row);
    }
    this._draw();
  }
}

class NovelanHeatingCurveEditor extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this.shadowRoot.innerHTML = `
      <style>
        label { display: grid; gap: 8px; padding: 8px 0; }
        select { font: inherit; color: inherit; padding: 10px 6px;
          background: var(--card-background-color, white); }
      </style>
      <label><span></span><select></select></label>`;
    this._select = this.shadowRoot.querySelector("select");
    this._select.addEventListener("change", () => {
      this.dispatchEvent(new CustomEvent("config-changed", {
        detail: { config: { ...this._config, entity: this._select.value } },
        bubbles: true,
        composed: true,
      }));
    });
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  setConfig(config) {
    this._config = config;
    this._render();
  }

  _render() {
    const strings = COPY[language(this._hass)];
    const entities = availableCurves(this._hass);
    const options = entities.map(({ entity_id, attributes }) =>
      new Option(attributes.friendly_name ?? entity_id, entity_id));
    this.shadowRoot.querySelector("span").textContent = strings.source;
    this._select.replaceChildren(new Option("—", ""), ...options);
    this._select.value = this._config?.entity ?? "";
  }
}

if (!customElements.get(CARD_TYPE)) {
  customElements.define(CARD_TYPE, NovelanHeatingCurveCard);
  customElements.define(EDITOR_TYPE, NovelanHeatingCurveEditor);
  (window.customCards ??= []).push({
    type: CARD_TYPE,
    name: "Novelan Heizkurve / Heating curve",
    description: "Heating curve, current target and heating hysteresis",
  });
}
