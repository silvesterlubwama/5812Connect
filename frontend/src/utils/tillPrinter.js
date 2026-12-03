/**
 * tillPrinter.js — send a receipt straight to the thermal printer, no browser
 * print dialog (iter411).
 *
 * Three ways in, because tills differ:
 *   • usb       — Web Serial (desktop Chrome/Edge) or WebUSB (Android Chrome)
 *   • bluetooth — Web Bluetooth GATT, the usual thermal-printer write services
 *   • network   — the printer's own IP on port 9100; browsers cannot open a raw
 *                 socket, so the bytes go via the server (/api/pos/print-raw)
 *
 * Nothing here throws at the caller: every path returns
 * { printed, transport, reason } so the POS can fall back to the print dialog.
 * On iPhone/iPad none of these exist — capabilities() says so and the caller
 * keeps using the dialog.
 */
import api from '../services/api';
import { printHtmlDocument } from './printHtml';
import { pairDeviceForRole, getDeviceForRole } from './deviceRoles';

const CONFIG_KEY = '5812:till-printer';

// ---------------------------------------------------------------- ESC/POS
const ESC = 0x1b;
const GS = 0x1d;
const enc = new TextEncoder();

function bytes(...parts) {
  const chunks = parts.map(p => (typeof p === 'string' ? enc.encode(p) : Uint8Array.from(p)));
  const total = chunks.reduce((n, c) => n + c.length, 0);
  const out = new Uint8Array(total);
  let at = 0;
  chunks.forEach(c => { out.set(c, at); at += c.length; });
  return out;
}

const INIT = [ESC, 0x40];
const ALIGN_LEFT = [ESC, 0x61, 0x00];
const ALIGN_CENTER = [ESC, 0x61, 0x01];
const BOLD_ON = [ESC, 0x45, 0x01];
const BOLD_OFF = [ESC, 0x45, 0x00];
const DOUBLE_ON = [GS, 0x21, 0x11];
const DOUBLE_OFF = [GS, 0x21, 0x00];
// GS V 1 cuts where the paper happens to be — but the blade sits about 2cm
// ABOVE the print head, so the last lines were still under the head and came
// out uncut on the next receipt. GS V 66 n feeds n lines THEN cuts, which is
// what every thermal printer expects (iter424).
const cutBytes = () => {
  const cfg = getTillConfig();
  if (cfg.cutMode === 'none') return [];
  const feed = Math.max(0, Math.min(Number(cfg.cutFeedLines ?? 4), 10));
  return [GS, 0x56, cfg.cutMode === 'full' ? 0x41 : 0x42, feed];
};
const DRAWER_KICK = [ESC, 0x70, 0x00, 0x32, 0xc8];   // ESC p 0 25 250

/** Native ESC/POS QR (GS ( k). Printers that don't know it ignore it. */
function qrBytes(text) {
  const data = enc.encode(text);
  const len = data.length + 3;
  return bytes(
    [GS, 0x28, 0x6b, 0x04, 0x00, 0x31, 0x41, 0x32, 0x00],       // model 2
    [GS, 0x28, 0x6b, 0x03, 0x00, 0x31, 0x43, 0x06],             // module size 6
    [GS, 0x28, 0x6b, 0x03, 0x00, 0x31, 0x45, 0x31],             // error correction M
    [GS, 0x28, 0x6b, len & 0xff, (len >> 8) & 0xff, 0x31, 0x50, 0x30], data,
    [GS, 0x28, 0x6b, 0x03, 0x00, 0x31, 0x51, 0x30],             // print
  );
}

/** "Item            2  4,000" — right-aligned amount on a fixed-width roll. */
function row(left, right, width) {
  const l = String(left ?? '');
  const r = String(right ?? '');
  if (l.length + r.length + 1 > width) {
    return `${l.slice(0, Math.max(0, width - r.length - 1))} ${r}\n`;
  }
  return `${l}${' '.repeat(width - l.length - r.length)}${r}\n`;
}

const money = (n, currency) => `${currency} ${Number(n || 0).toLocaleString()}`;

/**
 * Turn a sale into ESC/POS bytes.
 * @param {object} sale  the saved sale (receipt_number, items, total…)
 * @param {object} opts  { storeName, currency, columns, footer, showQr, trackingUrl }
 */
export function buildReceiptBytes(sale, opts = {}) {
  const {
    storeName = '58:12 Global Connect',
    currency = 'UGX',
    columns = 48,
    footer = 'Thank you for your purchase!',
    showQr = true,
    trackingUrl = '',
  } = opts;
  const items = sale.items || sale.line_items || [];
  const parts = [bytes(INIT, ALIGN_CENTER, BOLD_ON, DOUBLE_ON, `${storeName}\n`, DOUBLE_OFF, BOLD_OFF)];
  const push = (...p) => parts.push(bytes(...p));

  if (sale.receipt_number) push(`${sale.receipt_number}\n`);
  push(ALIGN_LEFT, '-'.repeat(columns) + '\n');
  const when = (sale.created_at || new Date().toISOString()).slice(0, 19).replace('T', ' ');
  push(row('Date', when, columns));
  if (sale.cashier) push(row('Served by', String(sale.cashier).slice(0, 20), columns));
  if (sale.customer_name) push(row('Customer', String(sale.customer_name).slice(0, 20), columns));
  push('-'.repeat(columns) + '\n');

  items.forEach(it => {
    const name = String(it.product_name || it.name || 'Item');
    const qty = it.qty ?? it.quantity ?? 1;
    const line = it.line_total ?? (Number(it.price || 0) * qty);
    push(`${name.slice(0, columns)}\n`);
    const unit = Number(it.unit_price ?? it.price ?? 0);
    const uom = it.weighed ? ` ${it.unit_of_measure || 'kg'}` : '';
    push(row(`  ${qty}${uom} x ${unit.toLocaleString()}`, Number(line).toLocaleString(), columns));
    // A price set at the till prints as what it did to the list price, so the
    // customer and whoever checks the till can both see it.
    const pct = Number(it.price_adjust_pct || 0);
    if (pct) push(row(`   ${pct < 0 ? 'Discount' : 'Mark-up'} ${Math.abs(pct)}%`,
                      `was ${Number(it.list_price || 0).toLocaleString()}`, columns));
  });

  push('-'.repeat(columns) + '\n');
  if (sale.subtotal != null) push(row('Subtotal', money(sale.subtotal, currency), columns));
  if (sale.discount) push(row('Discount', `-${money(sale.discount, currency)}`, columns));
  if (sale.tax) push(row('Tax', money(sale.tax, currency), columns));
  push(BOLD_ON, DOUBLE_ON, row('TOTAL', money(sale.total, currency), Math.floor(columns / 2)), DOUBLE_OFF, BOLD_OFF);
  if (sale.payment_method) push(row('Paid by', String(sale.payment_method).toUpperCase(), columns));
  if (sale.exchange_of) {
    push('-'.repeat(columns) + '\n');
    push(row('Exchange for', String(sale.exchange_of).slice(0, 22), columns));
    push(row('Credit given', money(sale.exchange_credit, currency), columns));
    const diff = Number(sale.exchange_difference || 0);
    push(row(diff >= 0 ? 'Paid now' : 'Given back', money(Math.abs(diff), currency), columns));
  }
  if (sale.amount_tendered) push(row('Cash', money(sale.amount_tendered, currency), columns));
  if (sale.change_due) push(row('Change', money(sale.change_due, currency), columns));

  push('\n', ALIGN_CENTER);
  if (showQr && trackingUrl) {
    parts.push(qrBytes(trackingUrl));
    push('Scan to verify\n');
  }
  push(`${footer}\n`, '\n', cutBytes());
  return bytes(...parts.map(p => p));
}

// ---------------------------------------------------------------- config
const DEFAULTS = {
  connection: 'none',          // none | usb | bluetooth | rawbt | network
  paper: 'auto',               // auto → follow the shop's own setting; 80mm → 48 cols, 58mm → 32
  baudRate: 9600,              // serial printers vary; the wrong speed prints nothing (iter421)
  cutMode: 'partial',          // partial | full | none
  cutFeedLines: 4,             // lines fed past the blade before cutting (iter424)
  openDrawerOnCash: true,
  network: { host: '', port: 9100 },
  // A restaurant's kitchen printer, if it has its own. Empty means the kitchen
  // ticket comes off the counter roll (iter418).
  kitchenNetwork: { host: '', port: 9100 },
  kitchenPaper: '80mm',
  bluetoothName: '',
};

export function getTillConfig() {
  try {
    return { ...DEFAULTS, ...JSON.parse(localStorage.getItem(CONFIG_KEY) || '{}') };
  } catch { return { ...DEFAULTS }; }
}

export function saveTillConfig(patch) {
  const next = { ...getTillConfig(), ...patch };
  try { localStorage.setItem(CONFIG_KEY, JSON.stringify(next)); } catch { /* private mode */ }
  return next;
}

export const columnsFor = (paper) => (paper === '58mm' ? 32 : 48);

/**
 * Which roll this till is actually printing on. One chain runs both widths, so
 * "auto" follows whatever that shop set in Store settings rather than making
 * every till be configured by hand (iter421).
 *
 * Thermal slips can only be 58 or 80mm, so a shop set to a full sheet is read
 * as 80mm here — `storePaper()` tells the truth about what was actually saved,
 * which is what the setup screen shows.
 */
export function paperFor(cfg = getTillConfig(), storeSettings = {}) {
  if (cfg.paper && cfg.paper !== 'auto') return cfg.paper;
  const fromStore = storeSettings.receipt_paper_size;
  return (fromStore === '58mm' || fromStore === '80mm') ? fromStore : '80mm';
}

/** What the shop actually has saved — 'A4' and 'A5' included. */
export const storePaper = (storeSettings = {}) => storeSettings.receipt_paper_size || '';

/** What this particular browser can actually do. */
export function capabilities() {
  const nav = typeof navigator === 'undefined' ? {} : navigator;
  return {
    usbSerial: !!nav.serial,
    usbRaw: !!nav.usb,
    bluetooth: !!nav.bluetooth,
    network: true,                        // goes through the server
    anyDirect: !!(nav.serial || nav.usb || nav.bluetooth),
  };
}

/** True when the configured connection is ready to receive bytes right now. */
export async function isReady() {
  const cfg = getTillConfig();
  if (cfg.connection === 'network') return !!cfg.network?.host;
  if (cfg.connection === 'bluetooth') return !!btChar || !!cfg.bluetoothName;
  if (cfg.connection === 'rawbt') return true;
  if (cfg.connection === 'usb') return !!(await getDeviceForRole('receipt_printer'));
  return false;
}

// ---------------------------------------------------------------- transports
async function sendUsb(payload) {
  const device = await getDeviceForRole('receipt_printer');
  if (!device) return { printed: false, transport: 'usb', reason: 'No printer paired on this computer' };
  const { baudRate = 9600 } = getTillConfig();

  if (device.writable !== undefined || 'getInfo' in device) {
    // Web Serial port
    try {
      try {
        await device.open({ baudRate: Number(baudRate) || 9600, dataBits: 8, stopBits: 1, parity: 'none', flowControl: 'none' });
      } catch (e) {
        if (!/already open/i.test(String(e?.message || e))) throw e;
      }
      const writer = device.writable.getWriter();
      try {
        await writer.write(payload);
        // write() resolves once the stream ACCEPTS the bytes, not once they
        // have gone down the wire. Releasing the lock here used to cut the
        // receipt off — often before a single character printed (iter421).
        await writer.ready;
      } finally {
        writer.releaseLock();
      }
      return { printed: true, transport: `usb-serial @ ${Number(baudRate) || 9600}` };
    } catch (e) {
      return { printed: false, transport: 'usb-serial', reason: e?.message || String(e) };
    }
  }

  // WebUSB printer (Android Chrome and desktop alike)
  let claimed = null;
  try {
    await device.open();
    if (device.configuration === null) await device.selectConfiguration(1);
    // Interface 0 is not always the printer: composite devices put a vendor or
    // HID interface first, and claiming it silently swallows the job (iter421).
    const ifaces = device.configuration.interfaces || [];
    const withOut = ifaces
      .map(i => ({ iface: i, out: (i.alternate?.endpoints || []).find(e => e.direction === 'out') }))
      .filter(x => !!x.out);
    const pick = withOut.find(x => x.iface.alternate.interfaceClass === 7) || withOut[0];
    if (!pick) return { printed: false, transport: 'usb', reason: 'This USB device has no printer channel — is it the right device?' };
    await device.claimInterface(pick.iface.interfaceNumber);
    claimed = pick.iface.interfaceNumber;
    if (pick.iface.alternate.alternateSetting) {
      try { await device.selectAlternateInterface(claimed, pick.iface.alternate.alternateSetting); } catch { /* most printers have one */ }
    }
    // Cheap printers stall on one big transfer; feed it the roll in slices.
    for (let at = 0; at < payload.length; at += 4096) {
      await device.transferOut(pick.out.endpointNumber, payload.slice(at, at + 4096));
    }
    return { printed: true, transport: 'usb' };
  } catch (e) {
    const msg = String(e?.message || e);
    return {
      printed: false,
      transport: 'usb',
      reason: /access denied|claim/i.test(msg)
        ? 'Windows or the printer driver is holding this printer — close any printer software, or choose "This computer\'s printer" instead'
        : msg,
    };
  } finally {
    if (claimed !== null) { try { await device.releaseInterface(claimed); } catch { /* ignore */ } }
  }
}

// Thermal printers expose one of these write services over BLE.
const BT_SERVICES = [
  0xffe0,
  0x18f0,
  '000018f0-0000-1000-8000-00805f9b34fb',
  '49535343-fe7d-4ae5-8fa9-9fafd205e455',
  'e7810a71-73ae-499d-8c15-faa9aef0c3f2',
];
let btChar = null;      // cached GATT characteristic for this session
let btDevice = null;    // the device itself, so a drop can be reconnected

/**
 * Android hands a printer back as "paired" in its own settings, but the browser
 * never sees that pairing — the page has to be introduced to the printer itself,
 * and only while the cashier is actually tapping something. So the link is kept
 * open for the whole shift instead of being rebuilt per receipt.
 */
export async function connectBluetooth() {
  if (!navigator.bluetooth) return { ok: false, reason: 'This browser cannot use Bluetooth printers' };
  try {
    let device;
    try {
      device = await navigator.bluetooth.requestDevice({
        filters: BT_SERVICES.map(s => ({ services: [s] })),
        optionalServices: BT_SERVICES,
      });
    } catch (e) {
      // Plenty of pocket printers advertise nothing we can filter on. Fall back
      // to showing every device so the cashier can pick theirs by name.
      if (String(e?.name) === 'NotFoundError') {
        device = await navigator.bluetooth.requestDevice({
          acceptAllDevices: true, optionalServices: BT_SERVICES,
        });
      } else throw e;
    }
    btChar = await _btCharacteristic(device);
    _watchDevice(device);
    saveTillConfig({ connection: 'bluetooth', bluetoothName: device.name || 'Bluetooth printer' });
    return { ok: true, name: device.name || 'Bluetooth printer' };
  } catch (e) {
    return { ok: false, reason: _btReason(e) };
  }
}

function _btReason(e) {
  const msg = e?.message || String(e);
  if (/User cancelled|chooser/i.test(msg)) return 'No printer chosen';
  if (/No writable service/i.test(msg)) {
    return 'That printer does not accept receipts over this kind of Bluetooth — use the RawBT option';
  }
  if (/GATT|connect/i.test(msg)) return 'The printer dropped the connection — switch it off and on, then tap Connect';
  return msg;
}

function _watchDevice(device) {
  btDevice = device;
  device.removeEventListener?.('gattserverdisconnected', _onBtDrop);
  device.addEventListener?.('gattserverdisconnected', _onBtDrop);
}

function _onBtDrop() {
  btChar = null;
  // Printers sleep between sales; come straight back so the next receipt is not
  // the one that discovers the link is gone.
  setTimeout(async () => {
    try {
      if (btDevice && !btDevice.gatt?.connected) {
        btChar = await _btCharacteristic(btDevice);
        flushPrintQueue({ silent: true });
      }
    } catch { /* the next print will report it */ }
  }, 1200);
}

/** Is there a live link right now? Used to warn before the sale, not after. */
export function bluetoothLinkState() {
  const cfg = getTillConfig();
  if (cfg.connection !== 'bluetooth') return 'n/a';
  if (btChar && btDevice?.gatt?.connected) return 'connected';
  return btDevice ? 'sleeping' : 'not-connected';
}

async function _btCharacteristic(device) {
  const server = await device.gatt.connect();
  for (const svc of BT_SERVICES) {
    try {
      const service = await server.getPrimaryService(svc);
      const chars = await service.getCharacteristics();
      const writable = chars.find(c => c.properties.write || c.properties.writeWithoutResponse);
      if (writable) return writable;
    } catch { /* try the next service */ }
  }
  throw new Error('No writable service on this printer');
}

async function sendBluetooth(payload) {
  try {
    if (!btChar || !btChar.service?.device?.gatt?.connected) {
      // The device we were introduced to earlier in this session comes first;
      // only then ask the browser what it still remembers.
      let device = btDevice;
      if (!device && navigator.bluetooth?.getDevices) {
        const known = await navigator.bluetooth.getDevices().catch(() => []);
        const cfg = getTillConfig();
        device = known.find(d => d.name === cfg.bluetoothName) || known[0];
      }
      if (!device) {
        return { printed: false, transport: 'bluetooth', needsPairing: true,
                 reason: 'The printer is paired with Android, but this page has not been introduced to it yet — tap Connect printer once' };
      }
      btChar = await _btCharacteristic(device);
      _watchDevice(device);
    }
    // BLE writes cap out around 20 bytes per packet on cheap printers.
    for (let i = 0; i < payload.length; i += 180) {
      const chunk = payload.slice(i, i + 180);
      if (btChar.properties.writeWithoutResponse) await btChar.writeValueWithoutResponse(chunk);
      else await btChar.writeValue(chunk);
    }
    return { printed: true, transport: 'bluetooth' };
  } catch (e) {
    btChar = null;
    return { printed: false, transport: 'bluetooth', reason: _btReason(e) };
  }
}

/**
 * Most cheap 58mm pocket printers speak old-style Bluetooth, which no browser can
 * reach — those are the ones that pair fine in Android settings and then do
 * nothing. RawBT is a free Android app that owns the printer and takes the
 * receipt from us as ESC/POS, so the paper comes out of exactly the printer
 * Android is already paired with.
 */
async function sendRawBt(payload) {
  try {
    let binary = '';
    for (const b of payload) binary += String.fromCharCode(b);
    const data = btoa(binary);
    const url = `rawbt:base64,${data}`;
    const before = Date.now();
    window.location.href = url;
    // If no app answers the rawbt: link the page simply stays put.
    await new Promise(r => setTimeout(r, 1200));
    if (document.hidden || Date.now() - before > 3000) {
      return { printed: true, transport: 'rawbt' };
    }
    return { printed: true, transport: 'rawbt', unconfirmed: true };
  } catch (e) {
    return { printed: false, transport: 'rawbt',
             reason: 'Could not hand the receipt to RawBT — install RawBT from the Play Store and set your printer in it' };
  }
}

async function sendNetwork(payload, storeSettings = {}, title = 'Receipt') {
  const { network } = getTillConfig();
  return sendNetworkTo(network?.host, network?.port, payload, storeSettings, title);
}

/** Raw bytes to a named printer on the shop network (counter or kitchen). */
const netCooldown = new Map();          // host:port → { strikes, until } — per tab, cleared by a reload

/**
 * Hand the receipt to the shop's own print helper (iter422).
 *
 * A printer with its own IP sits on the shop's network, which a server in the
 * cloud cannot see. The helper runs at the shop, collects the job and walks it
 * to the printer. If no helper is alive the server says so straight away and
 * the till goes back to trying the socket itself.
 */
async function sendViaHelper(locationId, host, port, payload, title) {
  let binary = '';
  payload.forEach(b => { binary += String.fromCharCode(b); });
  let jobId;
  try {
    const r = await api.post('/print-jobs', {
      location_id: locationId, host, port: Number(port) || 9100,
      data_b64: btoa(binary), title: title || 'Receipt',
    });
    jobId = r.data?.job_id;
  } catch (e) {
    if (e.response?.status === 409) return { helper: false, reason: e.response?.data?.detail };
    return { helper: false, reason: 'Could not reach 58:12 to queue the receipt' };
  }
  // Wait for the paper, but not for ever: a till cannot stand still.
  for (let i = 0; i < 7; i += 1) {
    await new Promise(r => setTimeout(r, i === 0 ? 800 : 1200));
    try {
      const s = await api.get(`/print-jobs/${jobId}`);
      if (s.data?.status === 'printed') return { helper: true, printed: true };
      if (s.data?.status === 'failed') {
        return { helper: true, printed: false, reason: s.data?.error || 'The printer did not answer the helper' };
      }
    } catch { /* keep waiting */ }
  }
  // Still in the queue: the helper has it, so do NOT print it a second time.
  return { helper: true, printed: true, slow: true };
}

async function sendNetworkTo(host, port, payload, storeSettings = {}, title = 'Receipt') {
  if (!host) return { printed: false, transport: 'network', reason: 'No printer address set' };
  const network = { host, port };
  const where = `${network.host}:${Number(network.port) || 9100}`;

  const locationId = storeSettings.location_id;
  if (locationId) {
    const viaHelper = await sendViaHelper(locationId, network.host, network.port, payload, title);
    if (viaHelper.helper) {
      netCooldown.delete(where);
      return {
        printed: viaHelper.printed,
        transport: viaHelper.slow ? 'the shop print helper (still printing)' : 'the shop print helper',
        reason: viaHelper.reason,
      };
    }
    // No helper at this shop — fall through and try the socket from the server.
  }

  // Two strikes, not one: a single network blip should not send every receipt
  // to the browser for the next two minutes (iter421).
  const until = netCooldown.get(where)?.until || 0;
  if (Date.now() < until) {
    return { printed: false, transport: 'network', reason: `Still cannot reach the printer at ${where} — printing here instead` };
  }
  let binary = '';
  payload.forEach(b => { binary += String.fromCharCode(b); });
  try {
    const r = await api.post('/pos/print-raw', {
      host: network.host,
      port: Number(network.port) || 9100,
      data_b64: btoa(binary),
    });
    netCooldown.delete(where);
    return { printed: !!r.data?.sent, transport: 'network', reason: r.data?.sent ? undefined : 'Printer did not accept the job' };
  } catch (e) {
    // Only trust the server's wording for a rejected job (400/413). A 502/504
    // can come from the proxy in front of the server, whose text is about
    // itself ("the origin web server did not respond"), not about the printer.
    const status = e.response?.status;
    const detail = e.response?.data?.detail;
    let reason;
    if ((status === 400 || status === 413) && typeof detail === 'string') reason = detail;
    else if (status === 504) reason = `The printer at ${where} did not answer — if it is on the shop's own network, the app server cannot see it; set this till to "This computer's printer" instead`;
    else reason = `Could not reach the printer at ${where}`;
    if (status !== 400 && status !== 413) {
      // Each five-second timeout holds the till up, so after the second one in
      // a row stop trying for a couple of minutes and print here instead.
      const strikes = (netCooldown.get(where)?.strikes || 0) + 1;
      netCooldown.set(where, { strikes, until: strikes >= 2 ? Date.now() + 120000 : 0 });
    }
    return { printed: false, transport: 'network', reason };
  }
}

/** A hand-pressed test must always really try, cooldown or not. */
export function clearPrinterCooldown() { netCooldown.clear(); }

/** Route raw bytes to whichever printer this till is set up with. */
export async function sendBytes(payload, storeSettings = {}, title = 'Receipt', opts = {}) {
  const res = await _sendBytesOnce(payload, storeSettings, title);
  // A receipt that could not go out is kept, not lost: it goes to the back of
  // the queue and leaves with the next successful print or reconnect.
  if (!res.printed && res.transport !== 'none' && opts.queue !== false) {
    _enqueue(payload, title, res.reason);
    res.queued = true;
  }
  if (res.printed) flushPrintQueue({ silent: true });
  return res;
}

async function _sendBytesOnce(payload, storeSettings = {}, title = 'Receipt') {
  const cfg = getTillConfig();
  if (cfg.connection === 'usb') return sendUsb(payload);
  if (cfg.connection === 'bluetooth') return sendBluetooth(payload);
  if (cfg.connection === 'rawbt') return sendRawBt(payload);
  // storeSettings carries the store id, which is how the shop's own print
  // helper is found (iter422).
  if (cfg.connection === 'network') return sendNetwork(payload, storeSettings, title);
  return { printed: false, transport: 'none', reason: 'No till printer set up' };
}

// ------------------------------------------------------------- print queue
const QUEUE_KEY = '5812:till-print-queue';
const QUEUE_MAX = 25;
let flushing = false;
const queueListeners = new Set();

function _readQueue() {
  try { return JSON.parse(localStorage.getItem(QUEUE_KEY) || '[]'); } catch { return []; }
}

function _writeQueue(rows) {
  localStorage.setItem(QUEUE_KEY, JSON.stringify(rows.slice(-QUEUE_MAX)));
  queueListeners.forEach(fn => { try { fn(rows.length); } catch { /* listener's problem */ } });
}

function _enqueue(payload, title, reason) {
  let binary = '';
  for (const b of payload) binary += String.fromCharCode(b);
  const rows = _readQueue();
  rows.push({ id: `pq_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
              title, reason, at: new Date().toISOString(), data: btoa(binary) });
  _writeQueue(rows);
}

/** How many receipts are waiting, and what they are. */
export function printQueue() {
  return _readQueue().map(({ data, ...meta }) => meta);
}

export function onPrintQueueChange(fn) {
  queueListeners.add(fn);
  return () => queueListeners.delete(fn);
}

export function clearPrintQueue() {
  _writeQueue([]);
}

/**
 * Try the waiting receipts, oldest first. Stops at the first one that still
 * fails, so the order a customer was served in is the order the paper comes out.
 */
export async function flushPrintQueue({ silent = false } = {}) {
  if (flushing) return { sent: 0, left: _readQueue().length, busy: true };
  const rows = _readQueue();
  if (!rows.length) return { sent: 0, left: 0 };
  flushing = true;
  let sent = 0, reason = '';
  try {
    while (rows.length) {
      const row = rows[0];
      const binary = atob(row.data);
      const payload = new Uint8Array(binary.length);
      for (let i = 0; i < binary.length; i++) payload[i] = binary.charCodeAt(i);
      const res = await _sendBytesOnce(payload, {}, row.title || 'Receipt');
      if (!res.printed) { reason = res.reason || 'Printer not available'; break; }
      rows.shift();
      sent += 1;
      _writeQueue(rows);
    }
  } finally {
    flushing = false;
    _writeQueue(rows);
  }
  return { sent, left: rows.length, reason, silent };
}

export async function connectUsb() {
  const caps = capabilities();
  const transport = caps.usbSerial ? 'serial' : (caps.usbRaw ? 'usb' : null);
  if (!transport) return { ok: false, reason: 'This browser cannot talk to a USB printer' };
  try {
    const res = await pairDeviceForRole('receipt_printer', transport);
    if (!res) return { ok: false, reason: 'No printer chosen' };
    saveTillConfig({ connection: 'usb' });
    return { ok: true, name: res.label || res.name || 'USB printer' };
  } catch (e) {
    return { ok: false, reason: /cancel|no port|no device/i.test(String(e?.message)) ? 'No printer chosen' : (e?.message || String(e)) };
  }
}

/**
 * Print a sale. Returns printed:false (with a reason) when the caller should
 * fall back to the browser print dialog.
 */
export async function printSaleReceipt(sale, storeSettings = {}, extra = {}) {
  const cfg = getTillConfig();
  if (cfg.connection === 'none') return { printed: false, transport: 'none', reason: 'No till printer set up' };
  const payload = buildReceiptBytes(sale, {
    storeName: storeSettings.store_name || extra.storeName || '58:12 Global Connect',
    currency: storeSettings.currency || 'UGX',
    columns: columnsFor(paperFor(cfg, storeSettings)),
    footer: storeSettings.receipt_footer || 'Thank you for your purchase!',
    showQr: storeSettings.receipt_show_qr !== false,
    trackingUrl: extra.trackingUrl || (sale.receipt_number ? `${window.location.origin}/receipt/${sale.receipt_number}` : ''),
  });
  return sendBytes(payload, storeSettings, `Receipt ${sale.receipt_number || ''}`.trim());
}

/** ESC/POS drawer pulse down the same cable as the receipt. */
export async function openDrawer() {
  return sendBytes(bytes(DRAWER_KICK));
}

/**
 * Refund / void slip — the customer's paper trail for money given back
 * (iter414). Deliberately says REFUND in big letters and carries the original
 * receipt number so it can never be mistaken for a sale.
 */
export function buildRefundBytes(sale, opts = {}) {
  const {
    storeName = '58:12 Global Connect', currency = 'UGX', columns = 48,
    voidedBy = '', reason = '', showQr = true, trackingUrl = '', partial = false,
  } = opts;
  const items = sale.items || sale.line_items || [];
  const parts = [bytes(
    INIT, ALIGN_CENTER, BOLD_ON, DOUBLE_ON, partial ? 'PART REFUND\n' : 'REFUND\n', DOUBLE_OFF,
    `${storeName}\n`, BOLD_OFF,
  )];
  const push = (...p) => parts.push(bytes(...p));

  push(ALIGN_LEFT, '='.repeat(columns) + '\n');
  if (sale.receipt_number) push(row('Original receipt', sale.receipt_number, columns));
  if (sale.created_at) push(row('Sold on', String(sale.created_at).slice(0, 16).replace('T', ' '), columns));
  push(row('Refunded', new Date().toISOString().slice(0, 16).replace('T', ' '), columns));
  if (voidedBy) push(row('Authorised by', String(voidedBy).slice(0, 22), columns));
  if (sale.customer_name) push(row('Customer', String(sale.customer_name).slice(0, 22), columns));
  push('='.repeat(columns) + '\n', 'ITEMS RETURNED\n');

  items.forEach(it => {
    const qty = it.qty ?? it.quantity ?? 1;
    const line = it.line_total ?? (Number(it.price || 0) * qty);
    push(`${String(it.product_name || it.name || 'Item').slice(0, columns)}\n`);
    push(row(`  ${qty} x ${Number(it.price || 0).toLocaleString()}`, Number(line).toLocaleString(), columns));
  });

  push('-'.repeat(columns) + '\n');
  push(BOLD_ON, DOUBLE_ON, row('REFUNDED', money(sale.total, currency), Math.floor(columns / 2)), DOUBLE_OFF, BOLD_OFF);
  if (sale.payment_method) push(row('Paid originally by', String(sale.payment_method).toUpperCase(), columns));
  if (reason) push(`\nReason: ${reason}\n`);
  push('\n', ALIGN_CENTER);
  if (showQr && trackingUrl) { parts.push(qrBytes(trackingUrl)); push('Scan to verify\n'); }
  push('Stock returned. No further payment is due.\n',
       ...(partial ? ['The rest of this receipt still stands.\n'] : []), '\n', cutBytes());
  return bytes(...parts);
}

/** End-of-day takings slip for one till. */
export function buildZReportBytes(report, opts = {}) {
  const { storeName = '58:12 Global Connect', currency = 'UGX', columns = 48 } = opts;
  const parts = [bytes(
    INIT, ALIGN_CENTER, BOLD_ON, DOUBLE_ON, 'Z-REPORT\n', DOUBLE_OFF,
    `${storeName}\n`, BOLD_OFF,
  )];
  const push = (...p) => parts.push(bytes(...p));
  push(`${report.store_name || ''}\n`, ALIGN_LEFT, '='.repeat(columns) + '\n');
  push(row('Date', report.date, columns));
  push(row('Printed', new Date().toLocaleString(), columns));
  if (report.generated_by) push(row('By', String(report.generated_by).slice(0, 22), columns));
  push('='.repeat(columns) + '\n');
  push(row('Sales', String(report.sales_count), columns));
  push(row('Items sold', String(report.items_sold), columns));
  push(row('Gross takings', money(report.gross, currency), columns));
  if (report.discounts) push(row('Discounts', `-${money(report.discounts, currency)}`, columns));
  if (report.tax) push(row('Tax', money(report.tax, currency), columns));
  push(BOLD_ON, row('NET TAKINGS', money(report.net, currency), columns), BOLD_OFF);
  push(row('Average sale', money(report.average_sale, currency), columns));
  push('-'.repeat(columns) + '\n', 'BY PAYMENT METHOD\n');
  (report.by_method || []).forEach(m => push(row(`  ${m.method} (${m.count})`, money(m.total, currency), columns)));
  if ((report.by_cashier || []).length) {
    push('-'.repeat(columns) + '\n', 'BY CASHIER\n');
    report.by_cashier.forEach(c => push(row(`  ${String(c.cashier).slice(0, 20)} (${c.count})`, money(c.total, currency), columns)));
  }
  if (report.voided_count) {
    push('-'.repeat(columns) + '\n');
    push(row(`Voided / refunded (${report.voided_count})`, money(report.voided_total, currency), columns));
  }
  if (report.refunds_count) {
    push('-'.repeat(columns) + '\n');
    push(row(`Part refunds (${report.refunds_count})`, `-${money(report.refunds_total, currency)}`, columns));
  }
  const d = report.drawer || {};
  if (d.shifts) {
    push('-'.repeat(columns) + '\n', 'CASH DRAWER\n');
    push(row('  Opening float', money(d.opening_cash, currency), columns));
    push(row('  Cash drops', money(d.cash_drops, currency), columns));
    push(row('  Expected', money(d.expected_cash, currency), columns));
    push(row('  Counted', money(d.counted_cash, currency), columns));
    push(BOLD_ON, row('  Over / short', money(d.variance, currency), columns), BOLD_OFF);
  }
  push('-'.repeat(columns) + '\n');
  if (report.first_receipt) push(row('First receipt', report.first_receipt, columns));
  if (report.last_receipt) push(row('Last receipt', report.last_receipt, columns));
  push('\n', ALIGN_CENTER, 'End of day\n', '\n', cutBytes());
  return bytes(...parts);
}

/**
 * A price-it-up slip: what a basket WOULD cost. Watermarked so it can never be
 * mistaken for a receipt — the band repeats at the top, between the totals and
 * at the foot, because a customer only ever reads one end of the roll.
 */
export function buildQuoteBytes(quote, opts = {}) {
  const {
    storeName = '58:12 Global Connect', currency = 'UGX', columns = 48,
    validDays = 7, preparedBy = '', note = '',
  } = opts;
  const items = quote.items || [];
  const band = `*** ${'NOT A RECEIPT'} ***`;
  const centred = (s) => `${' '.repeat(Math.max(0, Math.floor((columns - s.length) / 2)))}${s}\n`;
  const parts = [bytes(INIT, ALIGN_CENTER, BOLD_ON, DOUBLE_ON, `${storeName}\n`, DOUBLE_OFF,
                       'PRICE QUOTE\n', BOLD_OFF)];
  const push = (...p) => parts.push(bytes(...p));

  push(BOLD_ON, `${band}\n`, BOLD_OFF);
  if (quote.quote_number) push(`${quote.quote_number}\n`);
  push(ALIGN_LEFT, '-'.repeat(columns) + '\n');
  push(row('Prepared', (quote.created_at || new Date().toISOString()).slice(0, 19).replace('T', ' '), columns));
  if (preparedBy) push(row('By', String(preparedBy).slice(0, 20), columns));
  if (quote.customer_name) push(row('For', String(quote.customer_name).slice(0, 20), columns));
  if (quote.store_label) push(row('At', String(quote.store_label).slice(0, 20), columns));
  push('-'.repeat(columns) + '\n');

  items.forEach(it => {
    const name = String(it.product_name || it.name || 'Item');
    const qty = it.qty ?? it.quantity ?? 1;
    const line = it.line_total ?? (Number(it.price || 0) * qty);
    push(`${name.slice(0, columns)}\n`);
    push(row(`  ${qty} x ${Number(it.price || 0).toLocaleString()}`, Number(line).toLocaleString(), columns));
  });

  push('-'.repeat(columns) + '\n');
  if (quote.subtotal != null) push(row('Subtotal', money(quote.subtotal, currency), columns));
  if (quote.discount) push(row('Discount', `-${money(quote.discount, currency)}`, columns));
  if (quote.tax) push(row('Tax', money(quote.tax, currency), columns));
  push(BOLD_ON, DOUBLE_ON, row('WOULD COST', money(quote.total, currency), Math.floor(columns / 2)),
       DOUBLE_OFF, BOLD_OFF);
  push(ALIGN_CENTER, BOLD_ON, `${band}\n`, BOLD_OFF, ALIGN_LEFT);
  push('-'.repeat(columns) + '\n');
  push(`Nothing has been paid and nothing has\nbeen set aside. Prices hold for ${validDays} day(s),\nsubject to stock.\n`);
  if (note) push(`${note}\n`);

  push('\n', ALIGN_CENTER, BOLD_ON, DOUBLE_ON, 'NOT A RECEIPT\n', DOUBLE_OFF, BOLD_OFF);
  push(centred('Keep this for reference only'), '\n', cutBytes());
  return bytes(...parts);
}

export async function printQuoteSlip(quote, storeSettings = {}, extra = {}) {
  const cfg = getTillConfig();
  if (cfg.connection === 'none') return { printed: false, transport: 'none', reason: 'No till printer set up' };
  return sendBytes(buildQuoteBytes(quote, {
    storeName: storeSettings.store_name || '58:12 Global Connect',
    currency: storeSettings.currency || 'UGX',
    columns: columnsFor(paperFor(cfg, storeSettings)),
    preparedBy: extra.preparedBy || '',
    validDays: extra.validDays || 7,
    note: extra.note || '',
  }), storeSettings, quote.quote_number || 'Quote');
}

export async function printRefundSlip(sale, storeSettings = {}, extra = {}) {
  const cfg = getTillConfig();
  if (cfg.connection === 'none') return { printed: false, transport: 'none', reason: 'No till printer set up' };
  return sendBytes(buildRefundBytes(sale, {
    storeName: storeSettings.store_name || '58:12 Global Connect',
    currency: storeSettings.currency || 'UGX',
    columns: columnsFor(paperFor(cfg, storeSettings)),
    showQr: storeSettings.receipt_show_qr !== false,
    trackingUrl: extra.trackingUrl || (sale.receipt_number ? `${window.location.origin}/receipt/${sale.receipt_number}` : ''),
    voidedBy: extra.voidedBy || '',
    reason: extra.reason || '',
    partial: !!extra.partial,
  }), storeSettings, `Refund ${sale.receipt_number || ''}`.trim());
}

export async function printZReport(report, storeSettings = {}) {
  const cfg = getTillConfig();
  if (cfg.connection === 'none') return { printed: false, transport: 'none', reason: 'No till printer set up' };
  return sendBytes(buildZReportBytes(report, {
    storeName: storeSettings.store_name || '58:12 Global Connect',
    currency: storeSettings.currency || 'UGX',
    columns: columnsFor(paperFor(cfg, storeSettings)),
  }), storeSettings, `Z-Report ${report.date || ''}`.trim());
}

/**
 * No thermal printer on this device (or it refused): put the same slip through
 * the browser's print dialog so the customer still gets paper.
 */
export function printSlipFallback(title, textLines, paper = '80mm') {
  const esc = (s) => String(s).replace(/[&<>]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' }[c]));
  // Margin on the body, not the page: a @page margin on top of a fixed body
  // width pushed the right-hand column off the roll (iter421).
  printHtmlDocument(`<!doctype html><html><head><meta charset="utf-8"/><title>${esc(title)}</title>
    <style>
      @page { size: ${paper === '58mm' ? '58mm' : '80mm'} auto; margin: 0; }
      html, body { margin: 0; padding: 0; }
      body { font-family: 'Courier New', Courier, monospace; font-size: 12px; line-height: 1.35; padding: 2mm 3mm; color: #000; }
      pre { margin: 0; white-space: pre-wrap; word-break: break-word; font: inherit; }
    </style></head>
    <body><pre>${esc(textLines.join('\n'))}</pre></body></html>`);
}

/** The same two slips as plain text, for the fallback above. */
export function refundSlipText(sale, opts = {}) {
  return _decode(buildRefundBytes(sale, { ...opts, showQr: false }));
}
export function zReportText(report, opts = {}) {
  return _decode(buildZReportBytes(report, opts));
}
/**
 * Stock written off: spoiled, dead, stolen, eaten or donated. The farm keeps
 * the slip, so a write-off always has paper behind it. A donation prints as a
 * receipt with the value on it; everything else prints as a loss record with a
 * signature line (iter417).
 */
export function buildLossSlipBytes(loss, opts = {}) {
  const {
    storeName = '58:12 Global Connect', currency = 'UGX', columns = 48, storeLabel = '',
  } = opts;
  const donation = loss.reason === 'donated';
  const parts = [bytes(
    INIT, ALIGN_CENTER, BOLD_ON, `${storeName}\n`,
    DOUBLE_ON, donation ? 'DONATION\nRECEIPT\n' : 'STOCK LOSS\n', DOUBLE_OFF, BOLD_OFF,
  )];
  const push = (...p) => parts.push(bytes(...p));

  if (loss.slip_number) push(`${loss.slip_number}\n`);
  push(ALIGN_LEFT, '-'.repeat(columns) + '\n');
  push(row('When', String(loss.created_at || '').slice(0, 19).replace('T', ' '), columns));
  if (storeLabel) push(row('Store', storeLabel.slice(0, 22), columns));
  push(row('Recorded by', String(loss.created_by_name || '').slice(0, 20), columns));
  push('-'.repeat(columns) + '\n');

  push(`${String(loss.product_name || 'Item').slice(0, columns)}\n`);
  push(row(`  ${loss.qty} x ${Number(loss.unit_value || 0).toLocaleString()}`,
           money(loss.value, currency), columns));
  push('-'.repeat(columns) + '\n');
  push(row('Reason', String(loss.reason_label || loss.reason || '').slice(0, 24), columns));
  if (donation) push(row('Donated to', String(loss.donated_to || '').slice(0, 22), columns));
  if (loss.employee_name) push(row('Charged to', String(loss.employee_name).slice(0, 22), columns));
  if (loss.note) push(`Note: ${String(loss.note).slice(0, columns * 2)}\n`);
  push(BOLD_ON, row(donation ? 'VALUE DONATED' : 'VALUE LOST', money(loss.value, currency), columns), BOLD_OFF);

  push('\n');
  if (donation) {
    push('Received with thanks. No payment was\nmade or is due for these goods.\n');
  } else if (loss.recoverable) {
    push('This loss is charged to the named staff\nmember and will be deducted from pay.\n');
  } else {
    push('These goods left stock without a sale.\n');
  }
  push('\n');
  push(`Signed: ${'_'.repeat(Math.max(8, columns - 10))}\n`);
  push(`Witness: ${'_'.repeat(Math.max(8, columns - 11))}\n`);
  push('\n', cutBytes());
  return bytes(...parts);
}

export async function printLossSlip(loss, storeSettings = {}, extra = {}) {
  const cfg = getTillConfig();
  if (cfg.connection === 'none') return { printed: false, transport: 'none', reason: 'No till printer set up' };
  return sendBytes(buildLossSlipBytes(loss, {
    storeName: storeSettings.store_name || '58:12 Global Connect',
    currency: storeSettings.currency || 'UGX',
    columns: columnsFor(paperFor(cfg, storeSettings)),
    storeLabel: extra.storeLabel || '',
  }), storeSettings, loss.slip_number || 'Stock loss');
}

export function lossSlipText(loss, opts = {}) {
  return _decode(buildLossSlipBytes(loss, opts));
}

/**
 * The cooks' copy: big, no prices, with the table and every special request.
 * Printed on the kitchen printer when one is set, otherwise the same roll as
 * the receipts (iter418).
 */
export function buildKitchenTicketBytes(order, opts = {}) {
  const { columns = 48, storeLabel = '', reprint = false, onlyItems = null } = opts;
  const items = onlyItems || (order.items || []).filter(i => !i.cancelled);
  const parts = [bytes(INIT, ALIGN_CENTER, BOLD_ON, DOUBLE_ON,
                       order.order_type === 'takeaway' ? 'TAKEAWAY\n' : 'KITCHEN\n', DOUBLE_OFF)];
  const push = (...p) => parts.push(bytes(...p));

  if (order.table_label) push(DOUBLE_ON, `TABLE ${String(order.table_label).toUpperCase()}\n`, DOUBLE_OFF);
  push(`${order.ticket_number || ''}\n`, BOLD_OFF);
  if (reprint) push('** REPRINT **\n');
  push(ALIGN_LEFT, '-'.repeat(columns) + '\n');
  push(row('Time', String(order.created_at || new Date().toISOString()).slice(11, 19), columns));
  if (order.server_name) push(row('Server', String(order.server_name).slice(0, 20), columns));
  if (storeLabel) push(row('Store', String(storeLabel).slice(0, 22), columns));
  if (order.customer_name) push(row('For', String(order.customer_name).slice(0, 20), columns));
  push('='.repeat(columns) + '\n');

  items.forEach(it => {
    push(BOLD_ON, DOUBLE_ON, `${it.qty} x ${String(it.name).slice(0, Math.floor(columns / 2) - 5)}\n`,
         DOUBLE_OFF, BOLD_OFF);
    if (it.station) push(`   [${String(it.station).slice(0, 20)}]\n`);
    if (it.notes) push(BOLD_ON, `   >> ${String(it.notes).slice(0, columns - 6)}\n`, BOLD_OFF);
  });

  push('='.repeat(columns) + '\n');
  if (order.note) push(`Order note: ${String(order.note).slice(0, columns * 2)}\n`);
  push('No prices on this ticket.\n');
  push('\n', cutBytes());
  return bytes(...parts);
}

/** Kitchen printer if one is set up, otherwise the receipt roll. */
export async function printKitchenTicket(order, storeSettings = {}, extra = {}) {
  const cfg = getTillConfig();
  const payload = buildKitchenTicketBytes(order, {
    columns: columnsFor(cfg.kitchenNetwork?.host ? (cfg.kitchenPaper || paperFor(cfg, storeSettings)) : paperFor(cfg, storeSettings)),
    storeLabel: extra.storeLabel || storeSettings.store_name || '',
    reprint: !!extra.reprint,
    onlyItems: extra.onlyItems || null,
  });
  if (cfg.kitchenNetwork?.host) {
    const res = await sendNetworkTo(cfg.kitchenNetwork.host, cfg.kitchenNetwork.port, payload,
      storeSettings, order.ticket_number || 'Kitchen ticket');
    if (res.printed) return { ...res, where: 'kitchen' };
    // The kitchen printer is off or unplugged — the food still has to get
    // cooked, so fall through to the counter roll rather than lose the ticket.
  }
  if (cfg.connection === 'none') return { printed: false, transport: 'none', reason: 'No till printer set up' };
  const res = await sendBytes(payload, storeSettings, order.ticket_number || 'Kitchen ticket');
  return { ...res, where: 'counter' };
}

export function kitchenTicketText(order, opts = {}) {
  return _decode(buildKitchenTicketBytes(order, opts));
}

export function quoteSlipText(quote, opts = {}) {
  return _decode(buildQuoteBytes(quote, opts));
}

/** Strip the ESC/POS control bytes back out so the text can be shown or printed. */
function _decode(payload) {
  const text = new TextDecoder().decode(payload);
  /* eslint-disable no-control-regex */
  return text
    .replace(/\x1b@/g, '')
    .replace(/\x1b[aE!][\s\S]/g, '')     // ESC a n / ESC E n / ESC ! n
    .replace(/\x1d[!V][\s\S]/g, '')      // GS ! n / GS V n
    .replace(/\x1bp[\s\S]{3}/g, '')      // drawer kick
    .replace(/[\x00-\x09\x0b-\x1f]/g, '')
    .split('\n');
  /* eslint-enable no-control-regex */
}

/**
 * A test slip through the browser's print window, for tills whose printer is
 * installed in Windows rather than spoken to directly (iter421). Same column
 * layout as the real receipt, so what you see here is what a sale will do.
 */
export function testPrintViaBrowser(storeSettings = {}) {
  const paper = paperFor(getTillConfig(), storeSettings);
  const cols = columnsFor(paper);
  const centre = (s) => String(s).padStart(Math.floor((cols + String(s).length) / 2));
  // Wrapped to the roll, because a slip that proves nothing runs off the edge
  // must not run off the edge itself (iter421).
  const wrap = (text) => {
    const out = [];
    let line = '';
    text.split(' ').forEach(word => {
      if ((line + ' ' + word).trim().length > cols) { out.push(line.trim()); line = word; }
      else line = `${line} ${word}`.trim();
    });
    if (line) out.push(line.trim());
    return out;
  };
  const lines = [
    centre('TEST RECEIPT'),
    centre((storeSettings.store_name || '58:12 Global Connect').slice(0, cols)),
    '-'.repeat(cols),
    row('Paper', `${paper} (${cols} chars)`, cols).trimEnd(),
    row('Printed', new Date().toLocaleString(), cols).trimEnd(),
    '-'.repeat(cols),
    'Sample item name',
    row('  2 x 15,000', '30,000', cols).trimEnd(),
    'Another, with a long name here',
    row('  10 x 1,250', '12,500', cols).trimEnd(),
    '-'.repeat(cols),
    row('TOTAL', 'UGX 42,500', cols).trimEnd(),
    '',
    ...wrap('If the columns line up and nothing runs off the edge, receipts will print correctly on this roll.'),
  ];
  printSlipFallback('Test receipt', lines, paper);
  return { printed: true, transport: 'browser' };
}

export async function testPrint(storeSettings = {}) {
  const cfg = getTillConfig();
  clearPrinterCooldown();
  const paper = paperFor(cfg, storeSettings);
  const cols = columnsFor(paper);
  const payload = bytes(
    INIT, ALIGN_CENTER, BOLD_ON, DOUBLE_ON, 'TEST RECEIPT\n', DOUBLE_OFF, BOLD_OFF,
    '58:12 Global Connect\n', ALIGN_LEFT, '-'.repeat(cols) + '\n',
    row('Paper', `${paper} (${cols} chars)`, cols), row('Connection', cfg.connection, cols),
    ...(cfg.connection === 'usb' ? [row('Speed', `${cfg.baudRate || 9600} baud`, cols)] : []),
    ...(cfg.connection === 'network' ? [row('Address', `${cfg.network?.host || '—'}:${cfg.network?.port || 9100}`, cols)] : []),
    row('Printed', new Date().toLocaleString(), cols),
    '-'.repeat(cols) + '\n', ALIGN_CENTER, 'If you can read this,\nthe till printer works.\n',
    '\n', ALIGN_LEFT,
    // Proves the columns line up at this width — the thing a squashed receipt
    // gets wrong (iter421).
    'Sample item name\n', row('  2 x 15,000', '30,000', cols),
    'Another, with a long name here\n', row('  10 x 1,250', '12,500', cols),
    '-'.repeat(cols) + '\n',
    BOLD_ON, DOUBLE_ON, row('TOTAL', 'UGX 42,500', Math.floor(cols / 2)), DOUBLE_OFF, BOLD_OFF,
    '\n', cutBytes(),
  );
  // A test never joins the queue: a printer that is off must say so now.
  return sendBytes(payload, storeSettings, 'Test receipt', { queue: false });
}
