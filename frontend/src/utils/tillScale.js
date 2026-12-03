/**
 * tillScale.js — read the weight straight off the counter scale.
 *
 * Two ways in, matching the scales shops actually own:
 *   • serial    — USB or RS232 scales (CAS, ACLAS, Toledo, most Chinese price
 *                 computing scales). They stream ASCII lines continuously:
 *                 "ST,GS,   2.455kg", "+0002.455 kg", "W2.455".
 *   • bluetooth — BLE scales carrying the standard Weight Scale service (0x181D).
 *
 * Nothing here throws at the caller. `connect*` returns { ok, reason } and the
 * live reading arrives through onWeight(). A reading is only handed over when
 * the scale says it is stable, so a receipt never catches a wobbling pan.
 */
const CONFIG_KEY = '5812:till-scale';

const WEIGHT_SERVICE = 0x181d;
const WEIGHT_MEASUREMENT = 0x2a9d;

let port = null;             // Web Serial port
let reader = null;
let btChar = null;
let btDevice = null;
let reading = { kg: 0, stable: false, at: 0, raw: '' };
const listeners = new Set();

export function getScaleConfig() {
  try {
    return { connection: 'none', unit: 'kg', baud: 9600, ...JSON.parse(localStorage.getItem(CONFIG_KEY) || '{}') };
  } catch {
    return { connection: 'none', unit: 'kg', baud: 9600 };
  }
}

export function saveScaleConfig(patch) {
  const next = { ...getScaleConfig(), ...patch };
  localStorage.setItem(CONFIG_KEY, JSON.stringify(next));
  return next;
}

export function scaleCapabilities() {
  return {
    serial: typeof navigator !== 'undefined' && 'serial' in navigator,
    bluetooth: typeof navigator !== 'undefined' && 'bluetooth' in navigator,
  };
}

export function isScaleConnected() {
  return !!(reader || btChar);
}

/** Latest reading. `stable` is false while the pan is still settling. */
export function currentWeight() {
  return { ...reading };
}

export function onWeight(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

function _emit(next) {
  reading = { ...next, at: Date.now() };
  listeners.forEach(fn => { try { fn(reading); } catch { /* listener's problem */ } });
}

/**
 * Pull a weight out of whatever the scale streams. Handles the three common
 * shapes and treats "ST"/"S" as stable, "US"/"MOV" as still moving.
 */
export function parseScaleLine(line, unit = 'kg') {
  const text = String(line || '').trim();
  if (!text) return null;
  const match = text.match(/(-?\d+(?:\.\d+)?)\s*(kg|g|lb)?/i);
  if (!match) return null;
  let kg = parseFloat(match[1]);
  if (!Number.isFinite(kg)) return null;
  const foundUnit = (match[2] || unit).toLowerCase();
  if (foundUnit === 'g') kg = kg / 1000;
  if (foundUnit === 'lb') kg = kg * 0.45359237;
  const moving = /\b(US|MOV|UNSTABLE)\b/i.test(text);
  const steady = /\b(ST|STABLE)\b/i.test(text);
  return {
    kg: Math.round(kg * 1000) / 1000,
    // Scales that say nothing either way are taken at their word.
    stable: steady || !moving,
    raw: text,
  };
}

export async function connectSerialScale() {
  if (!scaleCapabilities().serial) {
    return { ok: false, reason: 'This browser cannot read a cabled scale — use Chrome on a computer, or a Bluetooth scale' };
  }
  try {
    const chosen = await navigator.serial.requestPort();
    const cfg = getScaleConfig();
    await chosen.open({ baudRate: Number(cfg.baud) || 9600 });
    port = chosen;
    saveScaleConfig({ connection: 'serial' });
    _pumpSerial();
    return { ok: true, name: 'Cabled scale' };
  } catch (e) {
    const msg = e?.message || String(e);
    if (/No port selected|cancel/i.test(msg)) return { ok: false, reason: 'No scale chosen' };
    if (/already open|in use/i.test(msg)) return { ok: false, reason: 'Another tab or program is holding that scale' };
    return { ok: false, reason: msg };
  }
}

async function _pumpSerial() {
  /* global TextDecoderStream */
  const decoder = new TextDecoderStream();
  port.readable.pipeTo(decoder.writable).catch(() => { /* closed */ });
  reader = decoder.readable.getReader();
  let buffer = '';
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += value;
      // Scales end a reading with CR, LF or both.
      const parts = buffer.split(/[\r\n]+/);
      buffer = parts.pop() || '';
      for (const line of parts) {
        const parsed = parseScaleLine(line, getScaleConfig().unit);
        if (parsed) _emit(parsed);
      }
      if (buffer.length > 200) buffer = '';
    }
  } catch { /* unplugged mid-read */ } finally {
    reader = null;
    _emit({ ...reading, stable: false });
  }
}

export async function connectBluetoothScale() {
  if (!scaleCapabilities().bluetooth) {
    return { ok: false, reason: 'This browser cannot use a Bluetooth scale' };
  }
  try {
    btDevice = await navigator.bluetooth.requestDevice({
      filters: [{ services: [WEIGHT_SERVICE] }],
      optionalServices: [WEIGHT_SERVICE],
    });
    const server = await btDevice.gatt.connect();
    const service = await server.getPrimaryService(WEIGHT_SERVICE);
    btChar = await service.getCharacteristic(WEIGHT_MEASUREMENT);
    await btChar.startNotifications();
    btChar.addEventListener('characteristicvaluechanged', _onBleWeight);
    btDevice.addEventListener('gattserverdisconnected', () => { btChar = null; });
    saveScaleConfig({ connection: 'bluetooth', scaleName: btDevice.name || 'Bluetooth scale' });
    return { ok: true, name: btDevice.name || 'Bluetooth scale' };
  } catch (e) {
    const msg = e?.message || String(e);
    if (/User cancelled|chooser/i.test(msg)) return { ok: false, reason: 'No scale chosen' };
    if (/NotFound|no services/i.test(msg)) {
      return { ok: false, reason: 'That scale does not publish its weight over Bluetooth — a cabled scale works' };
    }
    return { ok: false, reason: msg };
  }
}

function _onBleWeight(event) {
  // Weight Measurement: flags byte, then the weight as a 16-bit value.
  // Bit 0 of the flags picks the units: 0 = SI (0.005 kg steps), 1 = imperial.
  const view = event.target.value;
  const flags = view.getUint8(0);
  const raw = view.getUint16(1, true);
  const kg = (flags & 0x01) ? raw * 0.01 * 0.45359237 : raw * 0.005;
  _emit({ kg: Math.round(kg * 1000) / 1000, stable: true, raw: `ble:${raw}` });
}

export async function disconnectScale() {
  try { await reader?.cancel(); } catch { /* already gone */ }
  try { await port?.close(); } catch { /* already gone */ }
  try { btDevice?.gatt?.disconnect(); } catch { /* already gone */ }
  reader = null; port = null; btChar = null; btDevice = null;
  saveScaleConfig({ connection: 'none' });
  _emit({ kg: 0, stable: false, raw: '' });
}

/**
 * The weight to put on a line: the newest stable reading, provided it arrived in
 * the last few seconds — an older one belongs to the customer before.
 */
export function takeWeight({ maxAgeMs = 8000 } = {}) {
  if (!isScaleConnected()) return { ok: false, reason: 'No scale connected' };
  if (!reading.kg) return { ok: false, reason: 'The scale is reading zero — put the goods on the pan' };
  if (!reading.stable) return { ok: false, reason: 'The scale is still settling' };
  if (Date.now() - reading.at > maxAgeMs) return { ok: false, reason: 'No fresh reading from the scale' };
  return { ok: true, kg: reading.kg };
}
