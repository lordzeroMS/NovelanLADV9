import assert from "node:assert/strict";
import { test } from "node:test";

// Provide the browser interfaces the card uses and capture the plotted points.
const elements = new Map();
globalThis.customElements = {
  define: (tag, ctor) => elements.set(tag, ctor),
  get: (tag) => elements.get(tag),
};
globalThis.window = { devicePixelRatio: 2 };
globalThis.getComputedStyle = () => ({ getPropertyValue: () => "" });
globalThis.ResizeObserver = class {
  constructor(callback) { this.resize = callback; }
  observe(canvas) { this.canvas = canvas; }
  disconnect() { this.canvas = null; }
};
globalThis.Option = class {
  constructor(text, value) { Object.assign(this, { text, value }); }
};

class Element extends EventTarget {
  children = [];
  attributes = {};
  setAttribute(name, value) { this.attributes[name] = value; }
  replaceChildren(...children) { this.children = children; }
  append(...children) { this.children.push(...children); }
}

class Canvas extends Element {
  size = { width: 456, height: 245 };
  lines = [];
  markers = [];
  bands = [];
  getBoundingClientRect() { return this.size; }
  getContext() {
    const canvas = this;
    let path;
    return {
      scale() {}, fillText() {}, setLineDash() {}, closePath() {},
      beginPath() { path = []; },
      moveTo(x, y) { path.push([x, y]); },
      lineTo(x, y) { path.push([x, y]); },
      stroke() { if (path.length > 2) canvas.lines.push(path); },
      fill() { if (path.length) canvas.bands.push(path); },
      arc(x, y) { canvas.markers.push([x, y]); },
    };
  }
}

globalThis.HTMLElement = class extends Element {
  attachShadow() {
    const nodes = new Map([["canvas", new Canvas()]]);
    const buttons = ["day", "night"].map(mode =>
      Object.assign(new Element(), { dataset: { mode } }));
    this.shadowRoot = {
      querySelector(key) {
        if (!this.innerHTML.includes(key.replace(/^\./, ""))) throw Error(key);
        if (!nodes.has(key)) nodes.set(key, new Element());
        return nodes.get(key);
      },
      querySelectorAll: key => key === "button" ? buttons : [],
    };
  }
};
globalThis.document = { createElement: tag => new (elements.get(tag) ?? Element)() };

await import("../custom_components/novelanladv9/heating-curve.js");
const Card = elements.get("novelan-heating-curve");
const id = "sensor.curve";
function hass(state = "2", overrides = {}, language = "en") {
  return { language, states: {
    other: { attributes: {} },
    [id]: { entity_id: id, state, attributes: {
      novelan_heating_curve: true, endpoint: 32, base: 20, correction: 1,
      night_setback: -4, outdoor_temperature: 0, return_target: 29, ...overrides,
    } },
  } };
}

test("the card plots the current point and moves the hysteresis band at night", () => {
  assert.equal(window.customCards[0].type, "novelan-heating-curve");
  assert.deepEqual(Card.getStubConfig(), { entity: "" });
  const card = new Card();
  const data = hass();
  card.setConfig(Card.getStubConfig(data));
  card.hass = data;
  card.isConnected = true;
  card.connectedCallback();
  const root = card.shadowRoot;
  const canvas = root.querySelector("canvas");
  assert.equal(card.getCardSize(), 5);
  assert.equal(canvas.width, 912);
  assert.equal(canvas.markers[0][0], 238);
  const [day, night] = canvas.lines;
  assert.equal(day.length, 41);
  assert.ok(day[0][1] < day.at(-1)[1]);
  assert.ok(night[0][1] > day[0][1]);
  assert.equal(day[20][1], canvas.markers[0][1]);
  assert.equal(root.querySelector("dl").children.length, 4);
  card.hass = data;
  assert.equal(canvas.bands.length, 1);
  const [dayButton, nightButton] = root.querySelectorAll("button");
  nightButton.dispatchEvent(new Event("click"));
  assert.equal(nightButton.attributes["aria-pressed"], "true");
  assert.equal(dayButton.attributes["aria-pressed"], "false");
  // Changing modes can rescale the vertical axis. Compare each band to its own line.
  const centerY = band => (band[0][1] + band.at(-1)[1]) / 2;
  assert.ok(Math.abs(centerY(canvas.bands[0]) - day[0][1]) < 0.001);
  assert.ok(Math.abs(centerY(canvas.bands[1]) - canvas.lines[3][0][1]) < 0.001);
  card._resize.resize();
  assert.equal(canvas.bands.length, 3);
  card.disconnectedCallback();
  assert.equal(card._resize.canvas, null);
});

test("incomplete or unavailable data hides the chart and invalid points stay off the plot", () => {
  const card = new Card();
  card.isConnected = true;
  card.setConfig({ entity: id });
  const root = card.shadowRoot;
  const canvas = root.querySelector("canvas");
  card.hass = hass("unavailable");
  assert.equal(root.querySelector(".chart").hidden, true);
  card.hass = hass("2", { base: null });
  assert.equal(root.querySelector(".unavailable").hidden, false);
  window.devicePixelRatio = 1;
  card.hass = hass("unknown", { outdoor_temperature: null, endpoint: 70 }, "de");
  assert.equal(root.querySelector("h2").textContent, "Heizkurve");
  assert.equal(root.querySelector(".point").hidden, true);
  assert.equal(canvas.bands.length, 0);
  card.hass = hass("2", { outdoor_temperature: 23 }, "de");
  assert.match(root.querySelector(".band").textContent, /±2,0 K/);
  assert.equal(canvas.markers.length, 0);
  canvas.size.width = 0;
  card.hass = hass();
  assert.equal(canvas.markers.length, 0);
});

test("editor offers only curve sensors and preserves other config on selection", () => {
  const editor = Card.getConfigElement();
  editor.setConfig({ entity: id, title: "Test" });
  const data = hass();
  data.states.second = { entity_id: "second", attributes: {
    novelan_heating_curve: true, friendly_name: "Another pump",
  } };
  editor.hass = data;
  const select = editor.shadowRoot.querySelector("select");
  assert.deepEqual(select.children.map(option => option.text), ["—", id, "Another pump"]);
  assert.equal(select.value, id);
  let result;
  editor.addEventListener("config-changed", event => { result = event.detail.config; });
  select.value = "second";
  select.dispatchEvent(new Event("change"));
  assert.deepEqual(result, { entity: "second", title: "Test" });
});
