import React, { useState, useEffect, useRef } from 'react';
import { Link } from 'react-router-dom';
import useConfirm from '../hooks/useConfirm';
import { PriceChangeLogDialog } from '../components/PriceChangeLogDialog';
import { ShoppingCart, Plus, Trash2, Edit2, Package, Receipt, RefreshCw, Minus, X, Search, MapPin, Settings, Download, Upload, Printer, Barcode, History } from 'lucide-react';
import { Card, CardContent, CardHeader, CardTitle } from '../components/ui/card';
import { Button } from '../components/ui/button';
import { Badge } from '../components/ui/badge';
import { Input } from '../components/ui/input';
import { Label } from '../components/ui/label';
import { Textarea } from '../components/ui/textarea';
import { Switch } from '../components/ui/switch';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '../components/ui/tabs';
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription } from '../components/ui/dialog';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '../components/ui/select';
import { productsApi, salesApi, locationsApi, storeSettingsApi, chartAccountsApi } from '../services/api';
import api from '../services/api';
import { useAuth } from '../context/AuthContext';
import { toast } from 'sonner';
import { BulkActionBar, exportToCSV, SelectCheckbox } from '../components/BulkActions';
import VariantBarcodePrint from '../components/VariantBarcodePrint';
import ActivityFeed from '../components/ActivityFeed';
import VariantPickerDialog from '../components/VariantPickerDialog';
import ReceiptComponent from '../components/Receipt';
import InvoicesTab from '../components/sales/InvoicesTab';
import { ProductGalleryEditor } from '../components/ProductGalleryEditor';
import BarcodeScanDialog from '../components/BarcodeScanDialog';
import DeviceDiagnosticsDialog from '../components/DeviceDiagnosticsDialog';
import PeripheralPermissionBanner from '../components/PeripheralPermissionBanner';
import { calcLine, calcCart, pickTierDiscount } from '../utils/cartCalc';
import { CrossCampusMoveDialog } from '../components/CrossCampusMoveDialog';
import { ArrowRightLeft, Store, FileText, RotateCcw, PackageX, Truck, ChefHat, Utensils } from 'lucide-react';
import PinNumpad from '../components/PinNumpad';
import useIdleTimeout, { enterKioskFullscreen } from '../utils/kioskMode';
import { authApi, cashDropsApi, shiftsApi, stockApi, kitchenApi } from '../services/api';
import ChangeCalculator from '../components/ChangeCalculator';
import { COUNTRY_TO_CURRENCY } from '../utils/cashDenominations';
import { SOUNDS, haptic, isWebSerialSupported, requestSerialPort, kickCashDrawer, describePeripheralSupport } from '../utils/posPeripherals';
import TillPrinterDialog from '../components/pos/TillPrinterDialog';
import { TillPrinterCheck } from '../components/pos/TillPrinterCheck';
import { TillScaleButton } from '../components/pos/TillScaleButton';
import { takeWeight } from '../utils/tillScale';
import { RefundDialog } from '../components/pos/RefundDialog';
import { OpenTabsDialog } from '../components/pos/OpenTabsDialog';
import { TablePlan } from '../components/pos/TablePlan';
import { ReturnsReportDialog } from '../components/pos/ReturnsReportDialog';
import { RecordLossDialog } from '../components/pos/RecordLossDialog';
import { LossReportDialog } from '../components/pos/LossReportDialog';
import { GrowingBatchesPanel } from '../components/pos/GrowingBatchesPanel';
import { TransferStockDialog } from '../components/pos/TransferStockDialog';
import { ServerSignInDialog } from '../components/pos/ServerSignInDialog';
import { ServersReportDialog } from '../components/pos/ServersReportDialog';
import { ScreensSettings } from '../components/pos/ScreensSettings';
import { screensApi } from '../services/api';
import { getTillConfig, isReady as isTillReady, openDrawer as openTillDrawer, printRefundSlip, printZReport, printSlipFallback, refundSlipText, zReportText, printQuoteSlip, quoteSlipText, printLossSlip, lossSlipText, printKitchenTicket, kitchenTicketText, paperFor, columnsFor } from '../utils/tillPrinter';
import { queueOfflineSale, syncOfflineSales, offlineQueueCount, onConnectivityChange } from '../utils/offlinePos';

const fmt = (n, currency = 'UGX') => `${currency} ${(n || 0).toLocaleString()}`;

const stockColor = (stock, reorder) => {
  if (stock === 0) return 'bg-red-100 text-red-700 border-red-200';
  if (stock <= (reorder || 5)) return 'bg-amber-100 text-amber-700 border-amber-200';
  return 'bg-green-100 text-green-700 border-green-200';
};

const stockLabel = (stock, reorder) => {
  if (stock === 0) return 'Out of stock';
  if (stock <= (reorder || 5)) return 'Low stock';
  return `${stock} in stock`;
};

const emptyProduct = { name: '', price: '', currency: 'UGX', stock: '', category: '', sku: '', reorder_level: '5', location_id: '', is_exit_restricted: false, sell_online: false, images: [], is_universal: false, store_ids: [], store_stock: {}, store_prices: {}, grows_into_product_id: '', grow_after_days: '', is_kitchen_item: false, prep_station: '', is_produce: false, price_editable: false, sold_by_weight: false, unit_of_measure: 'kg' };

// A shared product is one catalogue entry several stores sell. Name, SKU and
// the base price travel with it; stock is counted per store, and a store may
// charge its own price.
const isShared = (p) => !!(p?.is_universal || (p?.store_ids || []).length);
const storeStock = (p, storeId) => (isShared(p)
  ? Number((p.store_stock || {})[storeId] || 0)
  : Number(p?.stock || 0));
const storePrice = (p, storeId) => {
  const override = (p?.store_prices || {})[storeId];
  return override === undefined || override === null || override === ''
    ? Number(p?.price || 0)
    : Number(override);
};

const SharedStoresEditor = ({ form, locations, onChange }) => {
  const universal = !!form.is_universal;
  const picked = form.store_ids || [];
  const servedStores = universal ? locations.map(l => l.id) : picked;
  const blocked = !!form.has_variants;
  const toggleStore = (id) => onChange({
    store_ids: picked.includes(id) ? picked.filter(x => x !== id) : [...picked, id],
  });
  const setCell = (group, id, value) => onChange({ [group]: { ...(form[group] || {}), [id]: value } });
  return (
    <div className="rounded-lg border p-3 space-y-2" data-testid="shared-stores-editor">
      <Label className="text-xs">Sold at</Label>
      {blocked ? (
        <p className="text-[11px] text-amber-600" data-testid="shared-blocked-note">
          Products with variants stay with one store for now — each variant would need its own count per store.
        </p>
      ) : (
        <>
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={universal} data-testid="product-universal"
              onChange={e => onChange({ is_universal: e.target.checked, store_ids: e.target.checked ? [] : picked })} />
            Available at all stores
          </label>
          {!universal && (
            <div className="flex flex-wrap gap-1">
              {locations.map(l => (
                <button key={l.id} type="button" data-testid={`product-store-${l.id}`}
                  onClick={() => toggleStore(l.id)}
                  className={`px-2 py-0.5 rounded text-[11px] border transition-colors ${picked.includes(l.id) ? 'bg-primary text-primary-foreground border-primary' : 'border-border text-muted-foreground hover:border-primary/50'}`}>
                  {l.name}
                </button>
              ))}
            </div>
          )}
          {servedStores.length > 0 && (
            <div className="space-y-1 pt-1">
              <p className="text-[10px] text-muted-foreground">Each store counts its own stock. Leave a price blank to use the main price.</p>
              {servedStores.map(id => (
                <div key={id} className="flex items-center gap-2">
                  <span className="text-[11px] flex-1 truncate">{locations.find(l => l.id === id)?.name || id}</span>
                  <Input className="h-7 w-20 text-xs" type="number" placeholder="stock"
                    value={(form.store_stock || {})[id] ?? ''} data-testid={`product-store-stock-${id}`}
                    onChange={e => setCell('store_stock', id, e.target.value === '' ? '' : parseInt(e.target.value, 10) || 0)} />
                  <Input className="h-7 w-24 text-xs" type="number" placeholder="price"
                    value={(form.store_prices || {})[id] ?? ''} data-testid={`product-store-price-${id}`}
                    onChange={e => setCell('store_prices', id, e.target.value === '' ? '' : parseFloat(e.target.value) || 0)} />
                </div>
              ))}
            </div>
          )}
          {!universal && picked.length === 0 && (
            <p className="text-[11px] text-muted-foreground">Nothing ticked — this product stays with its own store above.</p>
          )}
        </>
      )}
    </div>
  );
};

export default function ProductsPage() {
  const { user } = useAuth();
  const { confirm, ConfirmDialog } = useConfirm();
  const [products, setProducts] = useState([]);
  const [selectedIds, setSelectedIds] = useState(new Set());
  const [sales, setSales] = useState([]);
  const [locations, setLocations] = useState([]);
  // Cross-campus move dialog (admin-only)
  const [moveProduct, setMoveProduct] = useState(null);
  const [loading, setLoading] = useState(true);
  const [cart, setCart] = useState([]);
  const [customerName, setCustomerName] = useState('Walk-in Customer');
  const [selectedCustomerId, setSelectedCustomerId] = useState(null);
  const [activePricelist, setActivePricelist] = useState(null); // { id, name, discount_pct }
  const [showPriceLog, setShowPriceLog] = useState(false);
  const [showPickCustomer, setShowPickCustomer] = useState(false);
  const [pickCustQuery, setPickCustQuery] = useState('');
  const [pickCustResults, setPickCustResults] = useState([]);
  const [paymentMethod, setPaymentMethod] = useState('cash');
  const [checkoutLoading, setCheckoutLoading] = useState(false);
  const [showProductModal, setShowProductModal] = useState(false);
  const [editingProduct, setEditingProduct] = useState(null);
  const [saving, setSaving] = useState(false);
  const [productForm, setProductForm] = useState(emptyProduct);
  const [productSearch, setProductSearch] = useState('');
  const [lastReceipt, setLastReceipt] = useState(null);
  const [showDiagnostics, setShowDiagnostics] = useState(false);
  const [lastStoreSettings, setLastStoreSettings] = useState(null);
  const [showReceipt, setShowReceipt] = useState(false);
  const [customers, setCustomers] = useState([]);
  const [locationFilter, setLocationFilter] = useState('all');
  // Store settings
  const [showStoreSettings, setShowStoreSettings] = useState(false);
  const [storeSettingsLoc, setStoreSettingsLoc] = useState('');
  const [storeSettings, setStoreSettings] = useState({});
  const [storeChartAccounts, setStoreChartAccounts] = useState([]);
  const [savingStore, setSavingStore] = useState(false);
  // Import/Export
  const [showImportExport, setShowImportExport] = useState(false);
  const [importData, setImportData] = useState('');
  const [importingData, setImportingData] = useState(false);
  // Variant barcode printing
  const [barcodePrintProduct, setBarcodePrintProduct] = useState(null);
  const [bulkBarcodeProducts, setBulkBarcodeProducts] = useState(null);
  // Customer profile drawer (receipt history)
  const [customerProfile, setCustomerProfile] = useState(null);
  // Variant picker (when clicking a product with variants on POS)
  const [variantPickerProduct, setVariantPickerProduct] = useState(null);
  // Active tab (controlled — needed for USB scanner focus capture scope)
  const [activeTab, setActiveTab] = useState('pos');
  // Sale Counter location: bound at kiosk-config time (NOT picked per-sale).
  // A locked kiosk keeps its own pinned store; everyone else follows the campus
  // switcher (iter415 — switching campus used to leave the till still ringing
  // up against the old store), then the last store used on this device, then
  // their main location.
  const [saleLocationId, setSaleLocationId] = useState(() =>
    (localStorage.getItem('5812_pos_kiosk') === 'true' && localStorage.getItem('5812_pos_store_id'))
    || user?.active_campus_id
    || localStorage.getItem('5812_pos_store_id')
    || user?.location_id
    || ''
  );
  // Receipt paper size (set before completing sale)
  const [receiptPaperSize, setReceiptPaperSize] = useState('auto');
  // Persist the POS store binding so the kiosk stays locked to its store across refreshes
  useEffect(() => {
    if (saleLocationId) localStorage.setItem('5812_pos_store_id', saleLocationId);
  }, [saleLocationId]);
  // Follow the campus switcher: picking another campus moves the till to that
  // store's products, history and takings. A locked kiosk never moves.
  useEffect(() => {
    if (localStorage.getItem('5812_pos_kiosk') === 'true') return;
    const active = user?.active_campus_id;
    if (active && active !== saleLocationId) setSaleLocationId(active);
  }, [user?.active_campus_id]);  // eslint-disable-line react-hooks/exhaustive-deps
  // Friendly label for the bound store. The LOCATION's own name leads, because
  // a shop's trading name in Store Settings can be anything (every store here
  // was named "Zimba Farm", which made the switcher look broken — iter416).
  const posBoundStoreLabel = (() => {
    if (!saleLocationId) return 'No store assigned — set in Store Settings';
    const loc = (locations || []).find(l => l.id === saleLocationId);
    const trading = storeSettings.location_id === saleLocationId ? storeSettings.store_name : '';
    if (loc?.name && trading && trading !== loc.name) return `${loc.name} · ${trading}`;
    return loc?.name || trading || saleLocationId;
  })();
  // Whether this device is a dedicated POS kiosk (URL was /pos/:storeId)
  const isPosKiosk = typeof window !== 'undefined' && localStorage.getItem('5812_pos_kiosk') === 'true';

  // Cashier shift — independent of platform login. Set by PIN, cleared on idle/switch.
  const [activeCashier, setActiveCashier] = useState(null); // { id, name, role }
  const [pinError, setPinError] = useState('');
  const [pinSubmitting, setPinSubmitting] = useState(false);

  // Idle auto-return: 3 min of inactivity → clear cashier so PIN is required again
  useIdleTimeout(
    () => { if (isPosKiosk && activeCashier) setActiveCashier(null); },
    180000,
    isPosKiosk && !!activeCashier
  );

  // Fullscreen + wake-lock on first interaction (browsers require user gesture for these)
  useEffect(() => {
    if (!isPosKiosk) return undefined;
    let cleanup = null;
    const onFirstInteract = async () => {
      cleanup = await enterKioskFullscreen();
      window.removeEventListener('click', onFirstInteract);
      window.removeEventListener('touchstart', onFirstInteract);
    };
    window.addEventListener('click', onFirstInteract, { once: true });
    window.addEventListener('touchstart', onFirstInteract, { once: true });
    return () => {
      window.removeEventListener('click', onFirstInteract);
      window.removeEventListener('touchstart', onFirstInteract);
      if (cleanup) cleanup();
    };
  }, [isPosKiosk]);

  const handlePinLogin = async (pin) => {
    setPinError('');
    setPinSubmitting(true);
    try {
      const res = await authApi.pinLogin(pin, saleLocationId);
      setActiveCashier(res.data.user);
      toast.success(`Welcome, ${res.data.user.name}`);
    } catch (e) {
      setPinError(e.response?.data?.detail || 'Invalid PIN');
    } finally { setPinSubmitting(false); }
  };
  // Editing a completed sale (admin/director)
  const [editingSale, setEditingSale] = useState(null);
  const [editSaleForm, setEditSaleForm] = useState({ cashier: '', location_id: '', customer_name: '' });
  useEffect(() => {
    if (editingSale) {
      setEditSaleForm({
        cashier: editingSale.cashier || '',
        location_id: editingSale.location_id || '',
        customer_name: editingSale.customer_name || '',
      });
    }
  }, [editingSale]);

  const isAdmin = ['admin', 'system_admin', 'Executive Director', 'Adviser', 'Director', 'Manager'].includes(user?.role);
  // Admin/Director/Manager can issue & edit product barcodes manually
  const canIssueProductBarcodes = ['admin', 'system_admin', 'Executive Director', 'Adviser', 'Director', 'Manager', 'Leader', 'Coordinator'].includes(user?.role);

  // Bumped on every refresh so child panels (growing batches) reload with it.
  const [dataVersion, setDataVersion] = useState(0);
  const fetchAll = async () => {
    setLoading(true);
    setDataVersion(v => v + 1);
    try {
      // Promise.allSettled — sales endpoint can 403 for non-finance users
      // (POS page is still useful without the historical sales feed).
      const results = await Promise.allSettled([
        productsApi.list(saleLocationId ? { location_id: saleLocationId } : undefined),
        salesApi.list({ limit: 200, ...(saleLocationId ? { location_id: saleLocationId } : {}) }),
        locationsApi.list(),
      ]);
      const data = (i, fb = []) => results[i].status === 'fulfilled' ? (results[i].value?.data ?? fb) : fb;
      setProducts(data(0, []));
      const salesData = data(1, []);
      setSales(salesData);
      setLocations(data(2, []));
      // Aggregate customers from sales — keep receipts per customer for the profile drawer
      const custMap = {};
      salesData.forEach(s => {
        const name = s.customer_name || 'Walk-in Customer';
        const phone = s.customer_phone || '';
        if (!custMap[name]) custMap[name] = { id: s.customer_id || null, name, phone, total_spent: 0, transactions: 0, last_purchase: s.created_at, receipts: [] };
        // First sale wins the id; later sales fill in if it was missing
        if (!custMap[name].id && s.customer_id) custMap[name].id = s.customer_id;
        custMap[name].total_spent += s.total || 0;
        custMap[name].transactions += 1;
        if (s.created_at > (custMap[name].last_purchase || '')) custMap[name].last_purchase = s.created_at;
        if (!custMap[name].phone && phone) custMap[name].phone = phone;
        custMap[name].receipts.push({
          receipt_number: s.receipt_number || s.id,
          total: s.total || 0,
          date: s.created_at,
          payment_method: s.payment_method,
          payment_status: s.payment_status || 'paid',
          cashier: s.cashier,
          items_count: (s.items || []).length,
          items: s.items || [],
        });
      });
      setCustomers(Object.values(custMap).sort((a, b) => b.total_spent - a.total_spent));
    } catch { toast.error('Failed to load data'); }
    finally { setLoading(false); }
  };

  useEffect(() => { fetchAll(); }, [saleLocationId]);  // eslint-disable-line react-hooks/exhaustive-deps

  const filteredProducts = products.filter(p => {
    const matchSearch = p.name?.toLowerCase().includes(productSearch.toLowerCase());
    const matchLoc = locationFilter === 'all'
      || p.location_id === locationFilter
      || !p.location_id
      || !!p.is_universal
      || (p.store_ids || []).includes(locationFilter);
    return matchSearch && matchLoc;
  });

  const activeCurrency = (() => {
    if (locationFilter && locationFilter !== 'all') {
      const loc = locations.find(l => l.id === locationFilter);
      return loc?.currency || 'UGX';
    }
    return 'UGX';
  })();

  // Cart operations
  const addToCart = async (product, variant = null) => {
    let effectivePrice = variant?.price ?? storePrice(product, saleLocationId);
    let priceSource = 'base';
    // Apply customer pricelist if a registered customer is selected
    if (selectedCustomerId) {
      try {
        const r = await api.get('/pricelists/resolve', { params: { customer_id: selectedCustomerId, product_id: product.id, variant_id: variant?.id || undefined } });
        if (r.data && typeof r.data.price === 'number') {
          effectivePrice = r.data.price;
          priceSource = r.data.source || 'pricelist';
        }
      } catch { /* fall back to base price */ }
    }
    const effectiveStock = variant ? (variant.stock || 0) : storeStock(product, saleLocationId);
    if (effectiveStock <= 0) { toast.error(`${product.name}${variant ? ` (${variant.name})` : ''} is out of stock`); return; }
    const base = variant ? `${product.id}:${variant.id}` : product.id;
    const editable = product.price_editable === true;
    const weighed = product.sold_by_weight === true;
    const lineUid = weighed ? `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 5)}` : null;
    const key = weighed ? `${base}#${lineUid}` : (editable ? `${base}@${Number(effectivePrice || 0)}` : base);
    setCart(prev => {
      const existing = prev.find(i => _cartKey(i) === key);
      if (existing) {
        if (existing.qty >= effectiveStock) { toast.error('Not enough stock'); return prev; }
        return prev.map(i => _cartKey(i) === key ? { ...i, qty: i.qty + 1 } : i);
      }
      const packCost = Number(variant?.packaging_cost || 0);
      return [...prev, {
        product_id: product.id,
        price_editable: editable,
        weighed,
        line_uid: lineUid,
        unit_of_measure: weighed ? (product.unit_of_measure || 'kg') : null,
        list_price: Number(effectivePrice || 0),
        name: product.name + (variant ? ` — ${variant.name}` : ''),
        variant_id: variant?.id || null,
        variant_name: variant?.name || null,
        unit_price: effectivePrice,
        qty: weighed ? 0 : 1,   // a weighing starts empty — the till refuses 0
        units_per_pack: Number(variant?.units_per_pack || 1),
        packaging_cost: packCost,
        packaging_label: variant?.packaging_label || '',
        include_packaging: packCost > 0,  // default include if there's a cost
        price_source: priceSource,
      }];
    });
    toast.success(`Added ${product.name}${variant ? ` (${variant.name})` : ''}${priceSource !== 'base' ? ` · ${priceSource === 'pricelist_override' ? 'custom price' : 'discount'} applied` : ''}`);
  };

  const togglePackaging = (item) => {
    const key = _cartKey(item);
    setCart(prev => prev.map(i => _cartKey(i) === key ? { ...i, include_packaging: !i.include_packaging } : i));
  };

  // Barcode scan dialog
  const [scanOpen, setScanOpen] = useState(false);

  const handleBarcodeScan = (scanned) => {
    const code = (scanned || '').trim();
    if (!code) return;
    // 1) Match against variant barcodes
    for (const p of products) {
      for (const v of (p.variants || [])) {
        if ((v.barcode || v.id) === code || v.sku === code) {
          SOUNDS.scanSuccess();
          haptic(20);
          addToCart(p, v);
          return;
        }
      }
    }
    // 2) Match against product-level barcode / id / sku
    const prod = products.find(p => p.barcode === code || p.id === code || p.sku === code);
    if (prod) {
      SOUNDS.scanSuccess();
      haptic(20);
      addToCart(prod);
      return;
    }
    // 3) Resource serials start with 5812- — open the public resource page in a new tab
    if (/^5812-/i.test(code)) {
      SOUNDS.scanSuccess();
      window.open(`/resource/${encodeURIComponent(code)}`, '_blank');
      toast.info('Resource lookup opened in new tab');
      return;
    }
    SOUNDS.scanFail();
    haptic([60, 30, 60]);
    toast.error(`Unknown code: ${code}`);
  };

  // Desktop USB scanner focus capture: buffer rapid keystrokes ending with Enter, route to scan handler.
  // Active only on the POS tab; ignored when typing into inputs/textareas.
  useEffect(() => {
    if (activeTab !== 'pos') return;
    let buffer = '';
    let lastKeyTime = 0;
    const SCAN_THRESHOLD_MS = 30;        // human typing > 50ms; USB scanners < 20ms between keys
    const MIN_SCAN_LENGTH = 4;
    const onKeyDown = (e) => {
      // Skip when user is in a text input
      const t = e.target;
      if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return;
      const now = Date.now();
      if (e.key === 'Enter') {
        if (buffer.length >= MIN_SCAN_LENGTH) {
          handleBarcodeScan(buffer);
          buffer = '';
          e.preventDefault();
          e.stopPropagation();
        }
        return;
      }
      // Reset buffer if user typed slowly (probably human)
      if (now - lastKeyTime > 250) buffer = '';
      lastKeyTime = now;
      // Only collect printable chars
      if (e.key.length === 1) buffer += e.key;
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeTab, products]);

  // A till-priced item can sit on the receipt several times at different
  // prices, so its price is part of what makes the line unique.
  const _cartKey = (i) => {
    const base = i.variant_id ? `${i.product_id}:${i.variant_id}` : i.product_id;
    if (i.line_uid) return `${base}#${i.line_uid}`;   // weighed: each weighing stands alone
    return i.price_editable ? `${base}@${Number(i.unit_price || 0)}` : base;
  };

  const setTillPrice = (item, raw) => {
    const price = Math.max(0, Number(raw) || 0);
    const key = _cartKey(item);
    if (price === Number(item.unit_price)) return;
    setCart(prev => {
      const line = prev.find(i => _cartKey(i) === key);
      if (!line) return prev;
      const repriced = { ...line, unit_price: price };
      // If another line already sells it at this price, fold into that one.
      const twin = prev.find(i => _cartKey(i) !== key && _cartKey(i) === _cartKey(repriced));
      if (twin) {
        return prev
          .filter(i => _cartKey(i) !== key)
          .map(i => _cartKey(i) === _cartKey(twin) ? { ...i, qty: i.qty + line.qty } : i);
      }
      return prev.map(i => _cartKey(i) === key ? repriced : i);
    });
  };

  const updateQty = (item, delta) => {
    const key = _cartKey(item);
    setCart(prev => prev.map(i => _cartKey(i) === key ? { ...i, qty: Math.max(0, i.qty + delta) } : i).filter(i => i.qty > 0));
  };

  const removeFromCart = (item) => {
    const key = _cartKey(item);
    setCart(prev => prev.filter(i => _cartKey(i) !== key));
  };

  // Cart totals — applies per-product tier discounts + packaging cost
  const productsById = Object.fromEntries((products || []).map(p => [p.id, p]));
  const cartTotals = calcCart(cart, productsById);
  const cartTotal = cartTotals.total;

  // Parked / draft sales
  const [drafts, setDrafts] = useState([]);
  const [showDrafts, setShowDrafts] = useState(false);
  const fetchDrafts = async () => {
    try { const res = await salesApi.drafts(saleLocationId ? { location_id: saleLocationId } : undefined); setDrafts(res.data || []); }
    catch (e) { console.warn(e.message || e); }
  };
  useEffect(() => { fetchDrafts(); }, [saleLocationId]);  // eslint-disable-line react-hooks/exhaustive-deps

  const parkSale = async () => {
    if (cart.length === 0) { toast.error('Cart is empty — nothing to park'); return; }
    try {
      const payload = { items: cart, customer_name: customerName, payment_method: paymentMethod, total: cartTotal };
      if (locationFilter !== 'all') payload.location_id = locationFilter;
      await salesApi.saveDraft(payload);
      toast.success('Sale parked — reopen later from "Parked Sales"');
      setCart([]); setCustomerName('Walk-in Customer');
      fetchDrafts();
    } catch { toast.error('Failed to park sale'); }
  };

  const reopenDraft = (d) => {
    setCart(d.items || []);
    setCustomerName(d.customer_name || 'Walk-in Customer');
    setPaymentMethod(d.payment_method || 'cash');
    toast.info(`Reopened sale parked by ${d.parked_by_name || 'someone'}`);
    setShowDrafts(false);
  };

  const discardDraft = async (id) => {
    if (!await confirm({ title: 'Discard parked sale?', message: 'This parked cart will be lost.', destructive: true, confirmLabel: 'Discard' })) return;
    try { await salesApi.deleteDraft(id); fetchDrafts(); toast.success('Discarded'); }
    catch { toast.error('Failed'); }
  };

  // Change calculator (cash sales)
  const [changeOpen, setChangeOpen] = useState(false);
  // Peripheral status
  const [drawerConnected, setDrawerConnected] = useState(false);
  const [showTillPrinter, setShowTillPrinter] = useState(false);
  const [tillPrinterReady, setTillPrinterReady] = useState(false);
  useEffect(() => { isTillReady().then(setTillPrinterReady); }, []);
  const [zReport, setZReport] = useState(null);
  const [zLoading, setZLoading] = useState(false);

  // The customer's paper trail for money given back (iter414). Straight to the
  // thermal roll when the till has one, otherwise the print dialog.
  const printRefundFor = async (sale) => {
    const settings = lastStoreSettings || storeSettings || {};
    const extra = { voidedBy: user?.name || '', reason: 'Voided at the till' };
    const res = await printRefundSlip(sale, settings, extra);
    if (res.printed) { toast.success('Sale voided — refund slip printed, stock restored'); return; }
    toast.success('Sale voided — stock restored');
    printSlipFallback(`Refund ${sale.receipt_number || ''}`, refundSlipText(sale, {
      storeName: settings.store_name || '58:12 Global Connect',
      currency: settings.currency || 'UGX',
      columns: columnsFor(paperFor(getTillConfig(), settings)), ...extra,
    }), paperFor(getTillConfig(), settings));
  };

  // Part refund: just the lines coming back, with their own slip.
  const [refundSale, setRefundSale] = useState(null);
  const printPartRefund = async (sale, lines, amount, reason) => {
    const settings = lastStoreSettings || storeSettings || {};
    const slip = {
      receipt_number: sale.receipt_number || sale.id,
      created_at: sale.created_at,
      customer_name: sale.customer_name,
      payment_method: sale.payment_method,
      items: lines,
      total: amount,
    };
    const extra = { voidedBy: user?.name || '', reason: reason || 'Items returned', partial: true };
    const res = await printRefundSlip(slip, settings, extra);
    if (!res.printed) {
      printSlipFallback(`Refund ${slip.receipt_number}`, refundSlipText(slip, {
        storeName: settings.store_name || '58:12 Global Connect',
        currency: settings.currency || 'UGX',
        columns: columnsFor(paperFor(getTillConfig(), settings)), ...extra,
      }), paperFor(getTillConfig(), settings));
    }
  };

  // Cart lines with the price actually being charged, ready for a quote, an
  // exchange or a receipt (cart rows hold `unit_price`, not `price`).
  const cartLines = () => cart.map(item => {
    const calc = calcLine(item, cart, productsById[item.product_id] || null);
    return {
      ...item,
      name: item.name,
      qty: item.qty,
      price: item.unit_price ?? item.price,
      line_total: calc.line_total,
      units_per_pack: item.units_per_pack || 1,
    };
  });

  // "What would this cost?" — the basket, priced up, watermarked so it can
  // never pass as a receipt. Nothing is saved, nothing leaves the shelf.
  const printQuote = async () => {
    if (!cart.length) return;
    const settings = storeSettings || {};
    const items = cartLines().map(l => ({ name: l.name, qty: l.qty, price: l.price, line_total: l.line_total }));
    const quote = {
      quote_number: `QUOTE-${new Date().toISOString().slice(0, 10).replace(/-/g, '')}-${Date.now().toString().slice(-4)}`,
      created_at: new Date().toISOString(),
      customer_name: customerName && customerName !== 'Walk-in Customer' ? customerName : '',
      store_label: locations.find(l => l.id === saleLocationId)?.name || '',
      items,
      subtotal: cartTotals.subtotal,
      discount: cartTotals.discount_total,
      total: cartTotals.total,
    };
    const extra = { preparedBy: activeCashier?.name || user?.name || '', validDays: 7 };
    const res = await printQuoteSlip(quote, settings, extra);
    if (res.printed) { toast.success('Quote printed — marked NOT A RECEIPT'); return; }
    printSlipFallback(quote.quote_number, quoteSlipText(quote, {
      storeName: settings.store_name || '58:12 Global Connect',
      currency: settings.currency || activeCurrency || 'UGX',
      columns: columnsFor(paperFor(getTillConfig(), settings)), ...extra,
    }), paperFor(getTillConfig(), settings));
  };

  // What keeps coming back — by product and by reason.
  const [returnsReport, setReturnsReport] = useState(null);
  const [returnsRange, setReturnsRange] = useState(() => {
    const end = new Date();
    const start = new Date(Date.now() - 29 * 86400000);
    return { start: start.toISOString().slice(0, 10), end: end.toISOString().slice(0, 10) };
  });
  const [returnsLoading, setReturnsLoading] = useState(false);
  const [showReturns, setShowReturns] = useState(false);
  const [transferProduct, setTransferProduct] = useState(null);
  const [lossProduct, setLossProduct] = useState(null);
  const [showLossReport, setShowLossReport] = useState(false);
  const [lossReport, setLossReport] = useState(null);
  const [lossLoading, setLossLoading] = useState(false);
  const [lossRange, setLossRange] = useState(() => {
    const d = (t) => new Date(Date.now() - t * 86400000).toLocaleDateString('en-CA');
    return { start: d(29), end: d(0) };
  });
  const openLossReport = async (range = lossRange) => {
    setLossLoading(true);
    try {
      const r = await stockApi.lossReport({ ...range, location_id: saleLocationId || undefined });
      setLossReport(r.data);
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Could not build the losses report');
    } finally { setLossLoading(false); }
  };
  // Every write-off prints — a donation as a receipt with its value, anything
  // else as a loss record with a signature line.
  const printLoss = async (loss) => {
    const settings = storeSettings || {};
    const storeLabel = locations.find(l => l.id === (loss.location_id || saleLocationId))?.name || '';
    const res = await printLossSlip(loss, settings, { storeLabel });
    if (res.printed) return;
    printSlipFallback(loss.slip_number || 'Stock loss', lossSlipText(loss, {
      storeName: settings.store_name || '58:12 Global Connect',
      currency: settings.currency || activeCurrency || 'UGX',
      columns: columnsFor(paperFor(getTillConfig(), settings)), storeLabel,
    }), paperFor(getTillConfig(), settings));
  };
  const openReturnsReport = async (range = returnsRange) => {
    setReturnsLoading(true);
    try {
      const r = await salesApi.refundReport({ ...range, location_id: saleLocationId || undefined });
      setReturnsReport(r.data);
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Could not build the returns report');
    } finally { setReturnsLoading(false); }
  };

  // ---- restaurant service: tables, tabs and tickets to the cooks (iter418) ----
  const [tableLabel, setTableLabel] = useState('');
  const [orderType, setOrderType] = useState('dine_in');
  const [activeTabId, setActiveTabId] = useState(null);
  const [showTabs, setShowTabs] = useState(false);
  const [sendingKitchen, setSendingKitchen] = useState(false);
  // ---- who is serving this table (iter420) ----
  // A waiter signs on with their own PIN, so the tab and any tip belong to the
  // person who carried the plates, not to whoever opened the till this morning.
  const [activeServer, setActiveServer] = useState(() => {
    try { return JSON.parse(localStorage.getItem('5812_pos_server') || 'null'); } catch { return null; }
  });
  const [showServerSignIn, setShowServerSignIn] = useState(false);
  const [showServersReport, setShowServersReport] = useState(false);
  const [tabTip, setTabTip] = useState('');
  const [hasCustomerScreen, setHasCustomerScreen] = useState(false);
  useEffect(() => {
    if (activeServer) localStorage.setItem('5812_pos_server', JSON.stringify(activeServer));
    else localStorage.removeItem('5812_pos_server');
  }, [activeServer]);
  const serving = activeServer || activeCashier || (user ? { id: user.id, name: user.name } : null);

  // ---- the customer's own screen (iter420) ----
  // Only mirrors the basket when a display is actually paired to this store,
  // so a shop without one never pays for the traffic.
  const paidHoldRef = useRef(0);
  useEffect(() => {
    if (!saleLocationId) { setHasCustomerScreen(false); return; }
    screensApi.list({ location_id: saleLocationId })
      .then(r => setHasCustomerScreen((r.data || []).some(s => s.kind === 'sales')))
      .catch(() => setHasCustomerScreen(false));
  }, [saleLocationId]);

  const pushDisplay = (patch = {}) => {
    if (!hasCustomerScreen || !saleLocationId) return Promise.resolve();
    return screensApi.pushSale({
      location_id: saleLocationId,
      lines: cartLines().map(l => ({ name: l.name, qty: l.qty, price: l.price, line_total: l.line_total })),
      subtotal: cartTotals.subtotal,
      discount: cartTotals.discount_total,
      total: cartTotals.total,
      currency: storeSettings?.currency || activeCurrency || 'UGX',
      state: cart.length ? 'selling' : 'idle',
      customer_name: customerName === 'Walk-in Customer' ? '' : customerName,
      store_name: storeSettings?.store_name || '',
      cashier: serving?.name || '',
      ...patch,
    }).catch(() => {});
  };

  useEffect(() => {
    if (!hasCustomerScreen || !saleLocationId) return undefined;
    const t = setTimeout(() => {
      // A finished sale holds its "thank you" on screen for a few seconds
      // before the next basket takes over.
      if (Date.now() < paidHoldRef.current) return;
      pushDisplay();
    }, 400);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cart, customerName, hasCustomerScreen, saleLocationId]);
  // Lines a cook has to make: either the product says so, or the store runs as
  // a restaurant and everything in the basket is served.
  const kitchenLines = () => cartLines().filter(l => {
    const p = productsById[l.product_id];
    return p?.is_kitchen_item || (storeSettings?.restaurant_mode && !!p);
  });
  const isRestaurant = !!storeSettings?.restaurant_mode || kitchenLines().length > 0;

  const printTicket = async (order, extra = {}) => {
    const settings = storeSettings || {};
    const res = await printKitchenTicket(order, settings, {
      storeLabel: locations.find(l => l.id === saleLocationId)?.name || '', ...extra,
    });
    if (res.printed) return res;
    printSlipFallback(order.ticket_number || 'Kitchen ticket',
      kitchenTicketText(order, { columns: columnsFor(paperFor(getTillConfig(), settings)), storeLabel: settings.store_name || '', ...extra }),
      paperFor(getTillConfig(), settings));
    return res;
  };

  // Lines the cook has not seen. A tab brought back to the till arrives with
  // its dishes already made, so re-sending them would cook the meal twice
  // (iter418 fix).
  const unsentKitchenLines = () => kitchenLines().filter(l => !l.sent_line_id);

  const sendToKitchen = async ({ saleId = null, silent = false } = {}) => {
    const lines = saleId ? kitchenLines() : unsentKitchenLines();
    if (!lines.length) {
      if (!silent) toast.error(activeTabId ? 'The kitchen already has all of these' : 'Nothing in the basket for the kitchen');
      return;
    }
    const items = lines.map(l => ({
      product_id: l.product_id, name: l.name, qty: l.qty, price: l.price,
      notes: l.kitchen_notes || '', station: productsById[l.product_id]?.prep_station || null,
    }));
    setSendingKitchen(true);
    try {
      if (activeTabId && !saleId) {
        const r = await kitchenApi.addItems(activeTabId, items);
        toast.success(r.data?.message || 'Sent to the kitchen');
        await printTicket(r.data.order, { onlyItems: r.data.added });
      } else {
        const r = await kitchenApi.createOrder({
          items, location_id: saleLocationId || undefined,
          table_label: tableLabel.trim() || null, order_type: orderType,
          customer_name: customerName !== 'Walk-in Customer' ? customerName : null,
          sale_id: saleId,
          server_id: serving?.id || null,
          server_name: serving?.name || null,
        });
        if (!silent) toast.success(r.data?.message || 'Sent to the kitchen');
        await printTicket(r.data.order);
        // A fresh ticket is now the table's own open tab. The till moves on to
        // the next customer; the tab is picked up again from Tabs when they pay.
        if (!saleId) { setActiveTabId(null); setTableLabel(''); }
      }
      if (!saleId) setCart([]);
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Could not send it to the kitchen');
    } finally { setSendingKitchen(false); }
  };

  const pickUpTab = async (tab) => {
    if (cart.length && !await confirm({
      title: 'Clear the basket?',
      message: 'This table\u2019s order replaces what is in the basket now.',
      confirmLabel: 'Bring it to the till',
    })) return;
    setActiveTabId(tab.id);
    setTableLabel(tab.table_label || '');
    setOrderType(tab.order_type || 'dine_in');
    // The tab already knows who served it — the till follows the table, not
    // whoever happens to be standing at the screen (iter420).
    if (tab.server_id || tab.server_name) {
      setActiveServer({ id: tab.server_id || '', name: tab.server_name || '' });
    }
    setCart((tab.items || []).filter(i => !i.cancelled).map(i => ({
      product_id: i.product_id, name: i.name, qty: i.qty,
      unit_price: i.price, price: i.price, units_per_pack: 1,
      kitchen_notes: i.notes || '',
      sent_line_id: i.line_id,            // already cooked — never send it again
    })));
    toast.success(`${tab.table_label ? `Table ${tab.table_label}` : 'Takeaway'} brought to the till — take the payment`);
  };

  const openZReport = async () => {
    setZLoading(true);
    try {
      const r = await salesApi.zReport({ location_id: saleLocationId || undefined });
      setZReport(r.data);
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Could not build the Z-report');
    } finally { setZLoading(false); }
  };

  const printZ = async () => {
    if (!zReport) return;
    const settings = storeSettings || {};
    const res = await printZReport(zReport, settings);
    if (res.printed) { toast.success('Z-report printed'); return; }
    printSlipFallback(`Z-Report ${zReport.date}`, zReportText(zReport, {
      storeName: settings.store_name || '58:12 Global Connect',
      currency: settings.currency || 'UGX',
      columns: columnsFor(paperFor(getTillConfig(), settings)),
    }), paperFor(getTillConfig(), settings));
  };
  // Cash drop dialog
  const [cashDropOpen, setCashDropOpen] = useState(false);
  const [cashDropForm, setCashDropForm] = useState({ amount: '', destination: 'safe', destination_account_id: '', notes: '' });
  // Cashier shift
  const [currentShift, setCurrentShift] = useState(null);
  const [openShiftDlg, setOpenShiftDlg] = useState(false);
  const [closeShiftDlg, setCloseShiftDlg] = useState(false);
  const [shiftForm, setShiftForm] = useState({ opening_cash: '', closing_cash: '', notes: '' });
  const [shiftResult, setShiftResult] = useState(null);

  // Offline POS — IndexedDB queue for cash sales when network is down
  const [isOnline, setIsOnline] = useState(typeof navigator !== 'undefined' ? navigator.onLine : true);
  const [pendingOfflineCount, setPendingOfflineCount] = useState(0);
  const refreshOfflineCount = async () => {
    try { setPendingOfflineCount(await offlineQueueCount()); } catch (e) { /* ignore */ }
  };
  useEffect(() => {
    refreshOfflineCount();
    const cleanup = onConnectivityChange(
      async () => {
        setIsOnline(true);
        toast.success('Back online — syncing offline sales...');
        try {
          const res = await syncOfflineSales(salesApi);
          if (res.succeeded > 0) toast.success(`Synced ${res.succeeded} offline sale${res.succeeded === 1 ? '' : 's'}`);
          if (res.failed > 0) toast.error(`${res.failed} sales failed to sync — will retry`);
          refreshOfflineCount();
          fetchAll();
        } catch (e) { /* ignore */ }
      },
      () => {
        setIsOnline(false);
        toast.warning('Offline — cash sales only until reconnect');
      }
    );
    return cleanup;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Fetch current shift when location or cashier changes
  useEffect(() => {
    if (!saleLocationId) return;
    shiftsApi.current({ location_id: saleLocationId })
      .then(r => setCurrentShift(r.data || null))
      .catch(() => setCurrentShift(null));
  }, [saleLocationId, activeCashier]);

  // Resolve country / currency for change breakdown
  const activeLocation = (locations || []).find(l => l.id === saleLocationId);
  const activeCurrency2 = activeLocation?.currency || COUNTRY_TO_CURRENCY[activeLocation?.country] || 'UGX';

  const handleCheckout = async () => {
    if (cart.length === 0) { toast.error('Cart is empty'); SOUNDS.saleError(); return; }
    // For cash payments, open the change calculator first
    if (paymentMethod === 'cash') {
      setChangeOpen(true);
      return;
    }
    await actuallyCheckout();
  };

  const actuallyCheckout = async (cashInfo = null) => {
    // Offline guard — only cash sales allowed when network is down
    if (!isOnline) {
      if (paymentMethod !== 'cash') {
        toast.error('You are offline. Only CASH sales can be processed until reconnect.');
        SOUNDS.saleError();
        return;
      }
    }
    setCheckoutLoading(true);
    try {
      // Enrich cart items with computed line totals (so receipt + sale record match what was charged)
      const enrichedItems = cart.map(item => {
        const product = productsById[item.product_id] || null;
        const calc = calcLine(item, cart, product);
        return {
          ...item,
          subtotal: calc.subtotal,
          packaging_applied: item.include_packaging !== false ? calc.packaging_total : 0,
          discount_pct: calc.discount_pct,
          discount_amount: calc.discount_amount,
          line_total: calc.line_total,
          price_edited: item.price_editable === true && Number(item.unit_price) !== Number(item.list_price),
          price_adjust_pct: (item.price_editable && Number(item.list_price) > 0)
            ? Math.round(((item.unit_price - item.list_price) / item.list_price) * 1000) / 10
            : 0,
        };
      });
      const payload = {
        items: enrichedItems,
        customer_name: customerName,
        payment_method: paymentMethod,
        total: cartTotals.total,
        subtotal: cartTotals.subtotal,
        packaging_total: cartTotals.packaging_total,
        discount: cartTotals.discount_total,
      };
      // Active cashier (PIN-authed shift) → recorded on the sale's receipt
      if (activeCashier) {
        payload.cashier = activeCashier.name;
        payload.cashier_id = activeCashier.id;
      }
      // Cash details if provided
      if (cashInfo) {
        payload.amount_given = cashInfo.amount_given;
        payload.change_due = cashInfo.change_due;
      }
      // Sale gets tagged with the explicit Sale Counter location (the actual store/sub-location)
      if (saleLocationId) {
        payload.location_id = saleLocationId;
      } else if (locationFilter !== 'all') {
        payload.location_id = locationFilter;
      }

      // OFFLINE PATH: queue locally and return a synthetic receipt
      if (!isOnline) {
        const queued = await queueOfflineSale(payload);
        const receipt = {
          ...payload,
          id: queued.temp_id,
          receipt_number: queued.temp_id,
          cashier: activeCashier?.name || user?.name || 'Cashier',
          created_at: queued.created_at,
          offline: true,
        };
        const receiptStoreSettings = receiptPaperSize !== 'auto' ? { ...storeSettings, receipt_paper_size: receiptPaperSize } : storeSettings;
        setLastReceipt(receipt); setLastStoreSettings(receiptStoreSettings); setShowReceipt(true);
        setCart([]); setCustomerName('Walk-in Customer');
        SOUNDS.saleComplete(); haptic([30, 50, 30]);
        if (drawerConnected) { kickCashDrawer().catch(() => {}); }
        else if (getTillConfig().openDrawerOnCash) { openTillDrawer().catch(() => {}); }
        toast.success(`Sale queued offline (${queued.temp_id}) — will sync when online`);
        refreshOfflineCount();
        return;
      }

      const res = await salesApi.create(payload);
      // A tab being settled: tie the ticket to the sale that paid it, and send
      // any late items the cook has not seen yet (iter418).
      if (activeTabId) {
        const tip = parseFloat(tabTip) || 0;
        try { await kitchenApi.settle(activeTabId, res.data.id, tip); } catch { /* the sale stands either way */ }
        if (tip > 0) toast.success(`${fmt(tip, storeSettings?.currency || activeCurrency)} tip recorded for ${serving?.name || 'the waiter'}`);
        setActiveTabId(null); setTableLabel(''); setTabTip('');
      } else if (kitchenLines().length && (storeSettings?.restaurant_mode || true)) {
        // Paid first, then cooked — the kitchen still needs its ticket.
        try { await sendToKitchen({ saleId: res.data.id, silent: true }); } catch { /* ticket can be reprinted */ }
      }
      // Auto-set paper size override on receipt if user picked one (otherwise use store default)
      const receiptStoreSettings = receiptPaperSize !== 'auto' ? { ...storeSettings, receipt_paper_size: receiptPaperSize } : storeSettings;
      // The customer's screen says thank you, with their change, before the
      // next basket takes it over (iter420).
      paidHoldRef.current = Date.now() + 20000;
      pushDisplay({
        state: 'paid', total: cartTotals.total,
        change_due: cashInfo?.change_due ?? null,
        receipt_number: res.data.receipt_number || res.data.id || '',
      });
      setLastReceipt(res.data); setLastStoreSettings(receiptStoreSettings); setShowReceipt(true); setCart([]); setCustomerName('Walk-in Customer');
      SOUNDS.saleComplete();
      haptic([30, 50, 30]);
      // Kick the cash drawer if connected (cash sales only). Either the drawer
      // has its own cable, or it hangs off the till printer's round port.
      if (paymentMethod === 'cash') {
        if (drawerConnected) kickCashDrawer().catch(() => {});
        else if (getTillConfig().openDrawerOnCash) openTillDrawer().catch(() => {});
      }
      toast.success(`Sale recorded! Receipt: ${res.data.receipt_number || res.data.id}`);
      // Auto-print: the receipt panel does it — straight to the till printer
      // when one is set up, otherwise the browser print dialog. (It used to call
      // window.print() here, which printed the whole POS page.)
      fetchAll();
    } catch (e) {
      SOUNDS.saleError();
      toast.error(e.response?.data?.detail || 'Checkout failed');
    } finally { setCheckoutLoading(false); }
  };

  // Product CRUD
  const openAddProduct = () => { setEditingProduct(null); setProductForm({ ...emptyProduct, location_id: locationFilter !== 'all' ? locationFilter : '' }); setShowProductModal(true); };
  const openEditProduct = (p) => {
    setEditingProduct(p);
    setProductForm({ name: p.name, price: String(p.price || 0), currency: p.currency || 'UGX', stock: String(p.stock || 0), category: p.category || '', sku: p.sku || '', reorder_level: String(p.reorder_level || 5), location_id: p.location_id || '', has_variants: p.has_variants || false, product_type: p.product_type || '', variants: p.variants || [], qty_discount_tiers: p.qty_discount_tiers || [], max_discount_pct: p.max_discount_pct ?? 20, is_exit_restricted: !!p.is_exit_restricted, sell_online: !!p.sell_online, images: p.images || [], is_universal: !!p.is_universal, store_ids: p.store_ids || [], store_stock: p.store_stock || {}, store_prices: p.store_prices || {}, grows_into_product_id: p.grows_into_product_id || '', grow_after_days: p.grow_after_days ? String(p.grow_after_days) : '', is_kitchen_item: !!p.is_kitchen_item, prep_station: p.prep_station || '', is_produce: !!p.is_produce, price_editable: !!p.price_editable, sold_by_weight: !!p.sold_by_weight, unit_of_measure: p.unit_of_measure || 'kg' });
    setShowProductModal(true);
  };

  const handleSaveProduct = async (e) => {
    e.preventDefault(); setSaving(true);
    try {
      const data = { ...productForm, price: parseFloat(productForm.price), stock: parseFloat(productForm.stock) || 0, reorder_level: parseInt(productForm.reorder_level) || 5,
        is_produce: !!productForm.is_produce,
        price_editable: !!productForm.price_editable,
        sold_by_weight: !!productForm.sold_by_weight,
        unit_of_measure: productForm.unit_of_measure || 'kg',
        grows_into_product_id: productForm.is_produce ? null : (productForm.grows_into_product_id || null),
        grow_after_days: productForm.grow_after_days ? parseInt(productForm.grow_after_days) : null,
        is_kitchen_item: !!productForm.is_kitchen_item,
        prep_station: productForm.prep_station || null };
      // Blank cells mean "no override" / "nothing here yet" — don't send them.
      data.store_stock = Object.fromEntries(
        Object.entries(productForm.store_stock || {}).filter(([, v]) => v !== '' && v !== null)
          .map(([k, v]) => [k, parseInt(v, 10) || 0]));
      data.store_prices = Object.fromEntries(
        Object.entries(productForm.store_prices || {}).filter(([, v]) => v !== '' && v !== null)
          .map(([k, v]) => [k, parseFloat(v) || 0]));
      if (editingProduct) {
        const res = await productsApi.update(editingProduct.id, data);
        setProducts(prev => prev.map(p => p.id === editingProduct.id ? res.data : p));
        toast.success('Product updated!');
      } else {
        const res = await productsApi.create(data);
        setProducts(prev => [...prev, res.data]);
        toast.success('Product added!');
      }
      setShowProductModal(false);
    } catch (err) {
      // Surface the real backend reason so the user knows WHY it failed
      let msg = err.response?.data?.detail;
      if (Array.isArray(msg)) {
        // Pydantic validation errors → join field path + msg
        msg = msg.map(e => `${(e.loc || []).join('.')}: ${e.msg}`).join('; ');
      } else if (typeof msg === 'object' && msg !== null) {
        msg = JSON.stringify(msg);
      }
      toast.error(`Failed to save: ${msg || err.message || 'unknown error'}`);
      console.error('Product save error:', err.response?.data || err);
    }
    finally { setSaving(false); }
  };

  const deleteProduct = async (id) => {
    if (!await confirm({ title: 'Delete product?', message: 'This product will be removed permanently.', destructive: true, confirmLabel: 'Delete' })) return;
    await productsApi.delete(id);
    setProducts(prev => prev.filter(p => p.id !== id));
    toast.success('Product deleted');
  };

  // Store settings
  const openStoreSettings = async (locId) => {
    setStoreSettingsLoc(locId);
    try {
      const res = await storeSettingsApi.get(locId);
      setStoreSettings(res.data || {});
    } catch { setStoreSettings({}); }
    // Load chart accounts so the default-account pickers populate
    chartAccountsApi.list().then(r => setStoreChartAccounts(r.data || [])).catch(() => setStoreChartAccounts([]));
    setShowStoreSettings(true);
  };

  // When the Sale Counter location changes on POS, auto-load that store's settings
  // so the receipt header/footer/paper-size match the actual selling location.
  useEffect(() => {
    if (!saleLocationId) return;
    storeSettingsApi.get(saleLocationId)
      .then(res => setStoreSettings(res.data || {}))
      .catch(() => setStoreSettings({}));
  }, [saleLocationId]);

  const saveStoreSettings = async () => {
    setSavingStore(true);
    try {
      await storeSettingsApi.update(storeSettingsLoc, storeSettings);
      toast.success('Store settings saved');
      setShowStoreSettings(false);
    } catch { toast.error('Failed to save store settings'); }
    finally { setSavingStore(false); }
  };

  // Import/Export
  const handleExport = async () => {
    try {
      const params = {};
      if (locationFilter !== 'all') params.location_id = locationFilter;
      const res = await salesApi.export(params);
      const blob = new Blob([JSON.stringify(res.data, null, 2)], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a'); a.href = url; a.download = `sales_export_${new Date().toISOString().slice(0,10)}.json`; a.click();
      toast.success(`Exported ${res.data.count} sales`);
    } catch { toast.error('Export failed'); }
  };

  const handleImport = async () => {
    if (!importData.trim()) return;
    setImportingData(true);
    try {
      const parsed = JSON.parse(importData);
      const salesArr = Array.isArray(parsed) ? parsed : parsed.sales || [];
      const res = await salesApi.import({ sales: salesArr });
      toast.success(`Imported ${res.data.imported} sales`);
      setShowImportExport(false); setImportData(''); fetchAll();
    } catch (err) { toast.error(err.message || 'Import failed - check JSON format'); }
    finally { setImportingData(false); }
  };

  const locName = (id) => locations.find(l => l.id === id)?.name || '';

  // Available payment methods based on store settings or defaults
  const getPaymentMethods = () => {
    if (locationFilter !== 'all' && storeSettings?.payment_methods?.length) {
      return storeSettings.payment_methods;
    }
    return ['cash', 'mobile_money', 'card'];
  };

  // PIN gate for dedicated POS kiosks — block all UI until cashier authenticates
  if (isPosKiosk && !activeCashier) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-gradient-to-b from-background to-secondary/30 p-4" data-testid="pos-kiosk-pin-gate">
        <div className="w-full max-w-sm bg-card rounded-xl shadow-lg p-6 space-y-5 border border-border">
          <div className="text-center">
            <p className="text-xs uppercase tracking-wider text-muted-foreground">{posBoundStoreLabel}</p>
          </div>
          <PinNumpad
            title="Cashier sign-in"
            subtitle="Enter your 4-6 digit PIN"
            onSubmit={handlePinLogin}
            error={pinError}
            loading={pinSubmitting}
          />
          <p className="text-[10px] text-muted-foreground text-center">PIN auto-clears after 3 minutes of no activity.</p>
        </div>
      </div>
    );
  }

  return (
    <div className="p-4 sm:p-6 space-y-5">
      <div className="flex items-center justify-between flex-wrap gap-3">
        <div>
          <h1 className="text-xl sm:text-2xl font-semibold font-heading" data-testid="sales-page-title">Sales & Products</h1>
          <p className="text-sm text-muted-foreground mt-0.5">{products.length} products &middot; {sales.length} sales recorded</p>
        </div>
        <div className="flex items-center gap-2 flex-wrap">
          {/* Active cashier badge + Switch Cashier (kiosk mode) */}
          {isPosKiosk && activeCashier && (
            <div className="flex items-center gap-2 px-3 py-1.5 rounded-lg bg-primary/10 border border-primary/20">
              <span className="text-xs font-medium">Cashier: <span className="font-bold">{activeCashier.name}</span></span>
              <Button variant="ghost" size="sm" className="h-7 text-[10px]" onClick={() => setActiveCashier(null)} data-testid="switch-cashier-btn">Switch</Button>
            </div>
          )}
          {isAdmin && (
            <Button variant="outline" size="sm" className="h-8 text-xs gap-1" onClick={() => openStoreSettings(saleLocationId || user?.location_id || '')} data-testid="store-settings-btn">
              <Settings size={12} /> Store
            </Button>
          )}
          <Button variant="outline" size="sm" className="h-8 text-xs gap-1" onClick={() => setShowImportExport(true)} data-testid="import-export-btn">
            <Download size={12} /> Import/Export
          </Button>
          {/* Peripheral: Cash Drawer connect */}
          {isWebSerialSupported() && (
            <Button variant="outline" size="sm" className={`h-8 text-xs gap-1 ${drawerConnected ? 'border-green-300 text-green-700' : ''}`} data-testid="connect-drawer-btn"
              onClick={async () => {
                try {
                  await requestSerialPort();
                  setDrawerConnected(true);
                  toast.success('Cash drawer / printer connected');
                  SOUNDS.drawerOpen();
                } catch (e) { toast.error(e.message || 'Connection cancelled'); }
              }} title="Connect cash drawer (via thermal printer's RJ12 jack)">
              <span className={`w-1.5 h-1.5 rounded-full ${drawerConnected ? 'bg-green-500' : 'bg-muted-foreground'}`} />
              {drawerConnected ? 'Drawer Connected' : 'Connect Drawer'}
            </Button>
          )}
          {/* End-of-day takings for this till */}
          <Button
            variant="outline" size="sm" className="h-8 text-xs gap-1"
            onClick={openZReport} disabled={zLoading}
            data-testid="z-report-btn"
            title="End-of-day takings for this till"
          >
            <FileText size={12} /> {zLoading ? 'Building…' : 'Z-Report'}
          </Button>
          {/* What keeps coming back */}
          <Button
            variant="outline" size="sm" className="h-8 text-xs gap-1"
            onClick={() => { setShowReturns(true); openReturnsReport(); }}
            data-testid="returns-report-btn"
            title="Returns by product and by reason"
          >
            <PackageX size={12} /> Returns
          </Button>
          {/* What is being written off */}
          <Button
            variant="outline" size="sm" className="h-8 text-xs gap-1"
            onClick={() => { setShowLossReport(true); openLossReport(); }}
            data-testid="loss-report-btn"
            title="Spoilage, deaths, theft and donations"
          >
            <PackageX size={12} /> Losses
          </Button>
          {/* Till printer — straight to the roll, no browser dialog */}
          <Button
            variant="outline" size="sm"
            className={`h-8 text-xs gap-1 ${tillPrinterReady ? 'border-green-300 text-green-700' : ''}`}
            onClick={() => setShowTillPrinter(true)}
            data-testid="till-printer-btn"
            title="Set up the receipt printer for this till"
          >
            <span className={`w-1.5 h-1.5 rounded-full ${tillPrinterReady ? 'bg-green-500' : 'bg-muted-foreground'}`} />
            <Printer size={12} /> {tillPrinterReady ? 'Printer Ready' : 'Printer'}
          </Button>
          <TillPrinterCheck storeSettings={storeSettings || {}} />
          <TillScaleButton />
          {/* Peripheral support diagnostics — shows what works in current browser */}
          <PeripheralDiagnostics />
          {/* Offline status indicator */}
          {!isOnline && (
            <div className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-md bg-amber-50 border border-amber-300 text-xs text-amber-800" data-testid="offline-indicator">
              <span className="w-1.5 h-1.5 rounded-full bg-amber-500 animate-pulse" />
              Offline — cash only
              {pendingOfflineCount > 0 && <span className="font-bold ml-1">({pendingOfflineCount} queued)</span>}
            </div>
          )}
          {isOnline && pendingOfflineCount > 0 && (
            <Button variant="outline" size="sm" className="h-8 text-xs gap-1 border-blue-300 text-blue-700" data-testid="sync-now-btn" onClick={async () => {
              const res = await syncOfflineSales(salesApi);
              toast.success(`Synced ${res.succeeded}, ${res.failed} failed`);
              refreshOfflineCount();
              fetchAll();
            }}>Sync {pendingOfflineCount} queued</Button>
          )}
          {/* Cash Drop button */}
          <Button variant="outline" size="sm" className="h-8 text-xs gap-1" data-testid="cash-drop-btn" onClick={() => setCashDropOpen(true)}>
            <Download size={12} /> Drop Cash
          </Button>
          {/* Cashier Shift status / open / close */}
          {currentShift ? (
            <Button variant="outline" size="sm" className="h-8 text-xs gap-1 border-green-300 text-green-700" data-testid="close-shift-btn" onClick={() => { setShiftForm({...shiftForm, closing_cash: ''}); setCloseShiftDlg(true); }}>
              <span className="w-1.5 h-1.5 rounded-full bg-green-500" /> Shift Open · End Shift
            </Button>
          ) : (
            <Button variant="outline" size="sm" className="h-8 text-xs gap-1" data-testid="open-shift-btn" onClick={() => { setShiftForm({opening_cash: '', closing_cash: '', notes: ''}); setOpenShiftDlg(true); }}>
              <span className="w-1.5 h-1.5 rounded-full bg-muted-foreground" /> Open Shift
            </Button>
          )}
          <Button variant="outline" size="icon" className="h-8 w-8" onClick={fetchAll} data-testid="sales-refresh"><RefreshCw size={14} /></Button>
        </div>
      </div>

      <Tabs value={isPosKiosk ? 'pos' : activeTab} onValueChange={setActiveTab}>
        {!isPosKiosk && (
          <TabsList className="w-full flex overflow-x-auto no-scrollbar md:inline-flex md:w-auto [mask-image:linear-gradient(to_right,black_85%,transparent)] md:[mask-image:none]">
            <TabsTrigger value="pos" className="shrink-0" data-testid="tab-pos">Point of Sale</TabsTrigger>
            <TabsTrigger value="products" className="shrink-0" data-testid="tab-products">Products</TabsTrigger>
            <TabsTrigger value="invoices" className="shrink-0" data-testid="tab-invoices">Invoices</TabsTrigger>
            <TabsTrigger value="history" className="shrink-0" data-testid="tab-history">Sales History</TabsTrigger>
            <TabsTrigger value="customers" className="shrink-0" data-testid="tab-customers">Customers</TabsTrigger>
          </TabsList>
        )}

        {/* POS TAB */}
        <TabsContent value="pos" className="mt-4">
          {isRestaurant && (
            <div className="mb-3">
              <TablePlan
                locationId={saleLocationId}
                tableLabels={String(storeSettings?.restaurant_tables || '')
                  .split(',').map(s => s.trim()).filter(Boolean)}
                currency={storeSettings?.currency || activeCurrency || 'UGX'}
                onPickUp={pickUpTab}
              />
            </div>
          )}
          <div className="mb-3 space-y-2">
            <PeripheralPermissionBanner needs={['camera', 'scanner']} context="the POS terminal" testid="pos-perm-banner" />
            <div className="flex gap-2">
              <Button onClick={() => setScanOpen(true)} variant="outline" size="sm" data-testid="pos-camera-scan-btn" className="gap-1">
                📷 Camera Scan
              </Button>
              <Button onClick={() => setShowDiagnostics(true)} variant="outline" size="sm" data-testid="pos-diagnostics-btn" className="gap-1">
                🔧 Diagnostics
              </Button>
            </div>
          </div>
          <div className="grid lg:grid-cols-3 gap-5 h-[calc(100vh-320px)] min-h-[500px]">
            <div className="lg:col-span-2 flex flex-col gap-4">
              <div className="flex gap-2">
                <div className="relative flex-1">
                  <Search size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-muted-foreground" />
                  <Input className="pl-9" placeholder="Search products..." value={productSearch} onChange={e => setProductSearch(e.target.value)} data-testid="pos-search" />
                </div>
                <Button variant="outline" size="default" className="gap-1.5" onClick={() => setScanOpen(true)} data-testid="pos-scan-btn" title="Scan barcode (camera or USB scanner)">
                  <Barcode size={14} /> Scan
                </Button>
              </div>
              <div className="overflow-y-auto flex-1">
                {loading ? (
                  <div className="grid sm:grid-cols-2 xl:grid-cols-3 gap-3">{[1,2,3,4,5,6].map(i => <div key={i} className="h-32 bg-muted animate-pulse rounded-xl" />)}</div>
                ) : (
                  <div>
                    {selectedIds.size > 0 && <div className="mb-3"><BulkActionBar selectedIds={selectedIds} onClear={() => setSelectedIds(new Set())} onBulkPrintBarcodes={() => setBulkBarcodeProducts(filteredProducts.filter(p => selectedIds.has(p.id) && p.has_variants && (p.variants || []).length > 0))} onBulkExport={() => { exportToCSV(filteredProducts.filter(p => selectedIds.has(p.id)), 'products-export.csv'); }} onBulkDelete={async () => { if (!await confirm({ title: `Delete ${selectedIds.size} products?`, message: 'This cannot be undone.', destructive: true, confirmLabel: 'Delete all' })) return; for (const id of selectedIds) { try { await productsApi.delete(id); } catch { /* ignore individual failures */ } } setSelectedIds(new Set()); fetchAll(); toast.success('Deleted'); }} /></div>}
                  <div className="grid sm:grid-cols-2 xl:grid-cols-3 gap-3">
                    {filteredProducts.map(p => (
                      <div key={p.id} className={`relative ${selectedIds.has(p.id) ? 'ring-2 ring-primary/40 rounded-xl' : ''}`}>
                        <div className="absolute top-2 left-2 z-10"><input type="checkbox" className="accent-primary" checked={selectedIds.has(p.id)} onChange={() => setSelectedIds(prev => { const n = new Set(prev); n.has(p.id) ? n.delete(p.id) : n.add(p.id); return n; })} onClick={e => e.stopPropagation()} /></div>
                      <button data-testid={`product-card-${p.id}`} onClick={() => {
                        if (p.has_variants && (p.variants || []).length > 0) {
                          setVariantPickerProduct(p);
                        } else {
                          addToCart(p);
                        }
                      }} disabled={(p.has_variants ? (p.variants || []).reduce((s, v) => s + (v.stock || 0), 0) : storeStock(p, saleLocationId)) === 0}
                        className={`text-left p-4 rounded-xl border-2 transition-all hover:shadow-soft-lg active:scale-[0.98] ${(p.has_variants ? (p.variants || []).reduce((s, v) => s + (v.stock || 0), 0) : storeStock(p, saleLocationId)) === 0 ? 'opacity-50 cursor-not-allowed border-border bg-secondary/30' : 'cursor-pointer border-border hover:border-primary bg-card hover:bg-primary/5'}`}>
                        <div className="flex items-start justify-between mb-2">
                          <div className="p-2 rounded-lg bg-secondary"><Package size={16} className="text-muted-foreground" /></div>
                          <span className={`text-xs px-2 py-0.5 rounded-full border font-medium ${stockColor(p.has_variants ? (p.variants || []).reduce((s, v) => s + (v.stock || 0), 0) : storeStock(p, saleLocationId), p.reorder_level)}`}>{stockLabel(p.has_variants ? (p.variants || []).reduce((s, v) => s + (v.stock || 0), 0) : storeStock(p, saleLocationId), p.reorder_level)}</span>
                        </div>
                        <p className="font-semibold text-sm leading-tight">{p.name}</p>
                        <div className="flex items-center gap-1.5 mt-0.5">
                          {p.category && <span className="text-xs text-muted-foreground">{p.category}</span>}
                          {p.has_variants && <span className="text-[10px] px-1.5 py-0.5 rounded bg-purple-100 text-purple-700">{(p.variants || []).length} variants</span>}
                          {isShared(p)
                            ? <span className="text-[10px] px-1.5 py-0.5 rounded bg-primary/10 text-primary"><Store size={8} className="inline mr-0.5" />shared</span>
                            : p.location_id && <span className="text-[10px] px-1.5 py-0.5 rounded bg-secondary text-muted-foreground"><MapPin size={8} className="inline mr-0.5" />{locName(p.location_id)}</span>}
                        </div>
                        <p className="text-primary font-bold mt-2 text-sm">{p.has_variants && (p.variants || []).length > 0 ? `From ${fmt(Math.min(...(p.variants || []).map(v => v.price || Infinity)), p.currency || activeCurrency)}` : fmt(storePrice(p, saleLocationId), p.currency || activeCurrency)}</p>
                      </button>
                      </div>
                    ))}
                    {filteredProducts.length === 0 && <div className="col-span-3 text-center py-12 text-sm text-muted-foreground">No products found.</div>}
                  </div>
                  </div>
                )}
              </div>
            </div>

            {/* Cart */}
            <div className="flex flex-col bg-card border border-border rounded-xl overflow-hidden">
              <div className="flex items-center gap-2 px-4 py-3 border-b border-border bg-secondary/30">
                <ShoppingCart size={15} className="text-primary" />
                <span className="font-semibold text-sm">Cart</span>
                <span className="ml-auto text-xs text-muted-foreground">{cart.length} items</span>
              </div>
              <div className="flex-1 overflow-y-auto p-3 space-y-2">
                {cart.length === 0 ? (
                  <div className="text-center py-8 text-xs text-muted-foreground"><ShoppingCart size={24} className="mx-auto mb-2 opacity-30" />Tap products to add them</div>
                ) : cart.map(item => {
                  const product = productsById[item.product_id] || null;
                  const lineCalc = calcLine(item, cart, product);
                  return (
                  <div key={_cartKey(item)} className="flex flex-col gap-1.5 p-2.5 rounded-lg bg-secondary/40 hover:bg-secondary/60 transition-colors">
                    {(product?.is_kitchen_item || storeSettings?.restaurant_mode) && (
                      <Input
                        value={item.kitchen_notes || ''}
                        placeholder="No onions, well done…"
                        className="h-7 text-[11px] order-last"
                        data-testid={`kitchen-note-${item.product_id}`}
                        onChange={(e) => {
                          const key = _cartKey(item);
                          const v = e.target.value;
                          setCart(prev => prev.map(i => _cartKey(i) === key ? { ...i, kitchen_notes: v } : i));
                        }}
                      />
                    )}
                    <div className="flex items-center gap-2">
                      <div className="flex-1 min-w-0">
                        <p className="text-xs font-medium truncate">{item.name}</p>
                        <p className="text-[10px] text-muted-foreground">
                          {fmt(item.unit_price, activeCurrency)} {item.weighed ? `per ${item.unit_of_measure || 'kg'}` : 'each'}
                          {item.units_per_pack > 1 && <span className="ml-1 opacity-70">· {item.units_per_pack} units/pack</span>}
                          {lineCalc.discount_pct > 0 && <span className="ml-1 px-1 rounded bg-green-100 text-green-700 font-semibold">-{lineCalc.discount_pct}%</span>}
                        </p>
                      </div>
                      {item.weighed ? (
                      <div className="flex items-center gap-1">
                        <input
                          type="number" min="0" step="any" value={item.qty}
                          onChange={(e) => {
                            const w = Math.max(0, parseFloat(e.target.value) || 0);
                            const key = _cartKey(item);
                            setCart(prev => prev.map(i => _cartKey(i) === key ? { ...i, qty: w } : i));
                          }}
                          className="h-5 w-16 text-xs font-semibold text-center bg-background border border-border rounded outline-none focus:ring-1 focus:ring-primary [appearance:textfield] [&::-webkit-inner-spin-button]:appearance-none"
                          data-testid={`cart-weight-input-${_cartKey(item)}`}
                          aria-label="Weight"
                          autoFocus
                        />
                        <span className="text-[10px] text-muted-foreground">{item.unit_of_measure || 'kg'}</span>
                        <button
                          className="h-5 px-1 rounded bg-secondary hover:bg-border text-[9px] font-medium"
                          title="Take the weight off the scale"
                          data-testid={`cart-scale-${_cartKey(item)}`}
                          onClick={() => {
                            const r = takeWeight();
                            if (!r.ok) { toast.error(r.reason); return; }
                            const key = _cartKey(item);
                            setCart(prev => prev.map(i => _cartKey(i) === key ? { ...i, qty: r.kg } : i));
                          }}
                        >SCALE</button>
                      </div>
                      ) : (
                      <div className="flex items-center gap-1">
                        <button className="h-5 w-5 rounded bg-secondary flex items-center justify-center hover:bg-border" onClick={() => updateQty(item, -1)} aria-label="Decrease quantity"><Minus size={10} /></button>
                        <input
                          type="number"
                          min={1}
                          step={1}
                          value={item.qty}
                          onChange={(e) => {
                            const raw = parseInt(e.target.value, 10);
                            const n = Number.isFinite(raw) ? raw : 1;
                            const key = _cartKey(item);
                            setCart(prev => prev.map(i => _cartKey(i) === key ? { ...i, qty: Math.max(1, n) } : i));
                          }}
                          onBlur={(e) => {
                            if (!e.target.value || parseInt(e.target.value, 10) < 1) {
                              const key = _cartKey(item);
                              setCart(prev => prev.map(i => _cartKey(i) === key ? { ...i, qty: 1 } : i));
                            }
                          }}
                          className="h-5 w-10 text-xs font-semibold text-center bg-background border border-border rounded outline-none focus:ring-1 focus:ring-primary [appearance:textfield] [&::-webkit-inner-spin-button]:appearance-none [&::-webkit-outer-spin-button]:appearance-none"
                          data-testid={`cart-qty-input-${_cartKey(item)}`}
                          aria-label="Quantity"
                        />
                        <button className="h-5 w-5 rounded bg-secondary flex items-center justify-center hover:bg-border" onClick={() => updateQty(item, 1)} aria-label="Increase quantity"><Plus size={10} /></button>
                      </div>
                      )}
                      {item.price_editable && (
                        <div className="flex items-center gap-1">
                          <span className="text-[9px] text-muted-foreground">@</span>
                          <input
                            type="number" min="0" step="any" defaultValue={item.unit_price}
                            onBlur={(e) => setTillPrice(item, e.target.value)}
                            onKeyDown={(e) => { if (e.key === 'Enter') e.target.blur(); }}
                            className="h-5 w-16 text-xs text-right bg-background border border-border rounded outline-none focus:ring-1 focus:ring-primary [appearance:textfield] [&::-webkit-inner-spin-button]:appearance-none"
                            data-testid={`cart-price-input-${_cartKey(item)}`}
                            aria-label="Price at the till"
                          />
                        </div>
                      )}
                      <span className="text-xs font-bold text-primary min-w-[60px] text-right">{fmt(lineCalc.line_total, activeCurrency)}</span>
                      <button className="text-muted-foreground hover:text-destructive" onClick={() => removeFromCart(item)}><X size={12} /></button>
                    </div>
                    {item.price_editable && Number(item.list_price) > 0 && Number(item.unit_price) !== Number(item.list_price) && (
                      <p className={`text-[10px] pl-1 ${Number(item.unit_price) < Number(item.list_price) ? 'text-emerald-600' : 'text-amber-600'}`}
                         data-testid={`cart-price-change-${_cartKey(item)}`}>
                        {Number(item.unit_price) < Number(item.list_price) ? '−' : '+'}
                        {Math.abs(Math.round(((item.unit_price - item.list_price) / item.list_price) * 1000) / 10)}%
                        {Number(item.unit_price) < Number(item.list_price) ? ' off ' : ' on '}
                        the {fmt(item.list_price, activeCurrency)} list price
                      </p>
                    )}
                    {item.packaging_cost > 0 && (
                      <label className="flex items-center gap-1.5 text-[10px] cursor-pointer pl-1" data-testid={`packaging-toggle-${_cartKey(item)}`}>
                        <input type="checkbox" className="accent-primary" checked={item.include_packaging !== false} onChange={() => togglePackaging(item)} />
                        <span>{item.packaging_label || 'Packaging'} (+{fmt(item.packaging_cost, activeCurrency)} × {item.qty})</span>
                        {item.include_packaging !== false && <span className="ml-auto text-muted-foreground">+{fmt(lineCalc.packaging_total, activeCurrency)}</span>}
                      </label>
                    )}
                    {canIssueProductBarcodes && (
                      <div className="flex items-center gap-1.5 text-[10px] pl-1">
                        <span className="text-muted-foreground">Override discount %</span>
                        <input
                          type="number"
                          min={0}
                          max={100}
                          value={item.manual_discount_pct || 0}
                          onChange={(e) => {
                            const pct = Math.min(100, Math.max(0, parseFloat(e.target.value) || 0));
                            setCart(prev => prev.map(i => _cartKey(i) === _cartKey(item) ? { ...i, manual_discount_pct: pct } : i));
                          }}
                          className="h-6 w-14 px-1 text-[10px] rounded border border-border bg-background text-center"
                          data-testid={`manual-discount-${_cartKey(item)}`}
                        />
                        {lineCalc.manual_pct > 0 && lineCalc.manual_pct > lineCalc.tier_pct && (
                          <span className="text-[9px] text-blue-600">cashier override</span>
                        )}
                        {lineCalc.tier_pct > 0 && lineCalc.discount_pct === lineCalc.tier_pct && (
                          <span className="text-[9px] text-green-600">tier {lineCalc.tier_pct}%</span>
                        )}
                      </div>
                    )}
                  </div>
                  );
                })}
              </div>
              {cart.length > 0 && (cartTotals.discount_total > 0 || cartTotals.packaging_total > 0) && (
                <div className="px-4 py-2 border-t border-border text-xs space-y-0.5 bg-muted/30">
                  <div className="flex justify-between"><span className="text-muted-foreground">Subtotal</span><span>{fmt(cartTotals.subtotal, activeCurrency)}</span></div>
                  {cartTotals.packaging_total > 0 && (
                    <div className="flex justify-between"><span className="text-muted-foreground">Packaging</span><span>+{fmt(cartTotals.packaging_total, activeCurrency)}</span></div>
                  )}
                  {cartTotals.discount_total > 0 && (
                    <div className="flex justify-between text-green-700"><span>Bulk discount</span><span>-{fmt(cartTotals.discount_total, activeCurrency)}</span></div>
                  )}
                </div>
              )}
              <div className="p-4 border-t border-border space-y-3 bg-card">
                <div className="space-y-2">
                  <div className="flex gap-1.5">
                    <Input placeholder="Customer name" value={customerName} onChange={e => { setCustomerName(e.target.value); if (selectedCustomerId) { setSelectedCustomerId(null); setActivePricelist(null); } }} className="text-sm h-8 flex-1" data-testid="customer-name-input" />
                    <Button size="sm" variant="outline" className="h-8 px-2 text-xs" data-testid="pos-pick-customer-btn" onClick={() => setShowPickCustomer(true)} title="Pick registered customer for pricelist">👤</Button>
                  </div>
                  {activePricelist && (
                    <div className="flex items-center justify-between gap-1.5 px-2 py-1 rounded bg-emerald-50 dark:bg-emerald-950/30 border border-emerald-200 dark:border-emerald-900/40 text-[10px]" data-testid="active-pricelist-banner">
                      <span className="text-emerald-700 dark:text-emerald-300">Pricelist: <strong>{activePricelist.name}</strong>{activePricelist.discount_pct ? ` · -${activePricelist.discount_pct}%` : ''}</span>
                      <button onClick={() => { setSelectedCustomerId(null); setActivePricelist(null); }} className="text-emerald-700 hover:text-emerald-900 text-xs">×</button>
                    </div>
                  )}
                  <Select value={paymentMethod} onValueChange={setPaymentMethod}>
                    <SelectTrigger className="h-8 text-sm" data-testid="payment-method-select"><SelectValue /></SelectTrigger>
                    <SelectContent>
                      {getPaymentMethods().map(m => <SelectItem key={m} value={m}>{m.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase())}</SelectItem>)}
                    </SelectContent>
                  </Select>
                  {/* Sale store is set by admin in Store Settings — not picked per-sale.
                      Show the bound store name + a small "change" button (admin/director only). */}
                  <div className="flex items-center gap-2 px-2.5 py-1.5 rounded-md border border-border bg-muted/30 text-xs">
                    <MapPin size={12} className="text-muted-foreground shrink-0" />
                    <span className="flex-1 truncate" data-testid="pos-bound-store">{posBoundStoreLabel}</span>
                    {canIssueProductBarcodes && !isPosKiosk && (
                      <button type="button" onClick={() => openStoreSettings(saleLocationId || user?.location_id || '')} className="text-[10px] text-primary hover:underline" data-testid="pos-change-store-btn">change</button>
                    )}
                  </div>
                  {/* Receipt paper size — chosen before completing sale */}
                  <Select value={receiptPaperSize} onValueChange={setReceiptPaperSize}>
                    <SelectTrigger className="h-8 text-xs" data-testid="receipt-paper-size-pre"><SelectValue /></SelectTrigger>
                    <SelectContent>
                      <SelectItem value="auto">Auto-detect paper size</SelectItem>
                      <SelectItem value="58mm">58mm thermal</SelectItem>
                      <SelectItem value="80mm">80mm thermal</SelectItem>
                      <SelectItem value="A5">A5</SelectItem>
                      <SelectItem value="A4">A4</SelectItem>
                    </SelectContent>
                  </Select>
                </div>
                {isRestaurant && (
                  <div className="rounded-lg border border-amber-300/60 bg-amber-50/50 dark:bg-amber-950/20 p-2.5 space-y-2"
                       data-testid="restaurant-panel">
                    <div className="flex items-center gap-2">
                      <div className="min-w-0 flex-1">
                        <p className="text-[10px] uppercase tracking-wide text-muted-foreground">Serving</p>
                        <p className="text-xs font-semibold truncate" data-testid="active-server-name">
                          {serving?.name || 'Nobody signed on'}
                        </p>
                      </div>
                      <Button size="sm" variant="outline" className="h-7 text-[11px] px-2"
                        onClick={() => setShowServerSignIn(true)} data-testid="server-signin-btn">
                        {activeServer ? 'Switch' : 'Sign on'}
                      </Button>
                      {activeServer && (
                        <Button size="sm" variant="ghost" className="h-7 text-[11px] px-2"
                          onClick={() => { setActiveServer(null); toast.success('Signed off the till'); }}
                          data-testid="server-signoff-btn">Off</Button>
                      )}
                    </div>
                    <div className="flex items-center gap-2">
                      <Input value={tableLabel} onChange={(e) => setTableLabel(e.target.value)}
                        placeholder="Table no." className="h-8 text-xs" data-testid="table-label-input" />
                      <Select value={orderType} onValueChange={setOrderType}>
                        <SelectTrigger className="h-8 text-xs w-32" data-testid="order-type-select"><SelectValue /></SelectTrigger>
                        <SelectContent>
                          <SelectItem value="dine_in">Dine in</SelectItem>
                          <SelectItem value="takeaway">Takeaway</SelectItem>
                        </SelectContent>
                      </Select>
                    </div>
                    {activeTabId && (
                      <>
                        <p className="text-[11px] text-amber-700 dark:text-amber-400" data-testid="active-tab-note">
                          Working on an open tab — finishing the sale will settle it.
                        </p>
                        <div className="flex items-center gap-2">
                          <Label className="text-[10px] uppercase tracking-wide text-muted-foreground shrink-0">
                            Tip for {serving?.name || 'the waiter'}
                          </Label>
                          <Input value={tabTip} onChange={(e) => setTabTip(e.target.value)} type="number" min="0"
                            placeholder="0" className="h-8 text-xs" data-testid="tab-tip-input" />
                        </div>
                      </>
                    )}
                    <div className="flex gap-2">
                      <Button size="sm" className="flex-1 gap-1 text-xs" disabled={cart.length === 0 || sendingKitchen}
                        onClick={() => sendToKitchen()} data-testid="send-to-kitchen-btn">
                        <ChefHat size={13} /> {sendingKitchen ? 'Sending…' : (activeTabId ? 'Send more' : 'Send to kitchen')}
                      </Button>
                      <Button size="sm" variant="outline" className="gap-1 text-xs"
                        onClick={() => setShowTabs(true)} data-testid="open-tabs-btn">
                        <Utensils size={13} /> Tabs
                      </Button>
                      <Button size="sm" variant="outline" className="gap-1 text-xs"
                        onClick={() => setShowServersReport(true)} data-testid="servers-report-btn">
                        Waiters
                      </Button>
                    </div>
                  </div>
                )}
                <div className="flex items-center justify-between text-sm">
                  <span className="text-muted-foreground">Total</span>
                  <span className="font-bold text-lg text-primary">{fmt(cartTotal, activeCurrency)}</span>
                </div>
                <Button className="w-full gap-2" disabled={cart.length === 0 || checkoutLoading} onClick={handleCheckout} data-testid="checkout-btn">
                  <Receipt size={15} />{checkoutLoading ? 'Processing...' : 'Complete Sale'}
                </Button>
                <div className="flex gap-2">
                  <Button variant="outline" size="sm" className="flex-1 gap-1 text-xs" disabled={cart.length === 0} onClick={parkSale} data-testid="park-sale-btn">
                    Park Sale
                  </Button>
                  <Button variant="outline" size="sm" className="flex-1 gap-1 text-xs" onClick={() => setShowDrafts(true)} data-testid="open-parked-sales-btn">
                    Parked ({drafts.length})
                  </Button>
                </div>
                <Button variant="ghost" size="sm" className="w-full gap-1.5 text-xs text-muted-foreground"
                  disabled={cart.length === 0} onClick={printQuote} data-testid="print-quote-btn">
                  <FileText size={13} /> Price it up (not a receipt)
                </Button>
              </div>
            </div>
          </div>
        </TabsContent>

        {/* PRODUCTS TAB */}
        <TabsContent value="products" className="mt-4">
          <div className="mb-3">
            <GrowingBatchesPanel
              refreshKey={products.length ? `${products.length}:${dataVersion}` : dataVersion}
              products={products}
              locationId={saleLocationId}
              currency={storeSettings?.currency || activeCurrency || 'UGX'}
              onChanged={fetchAll}
            />
          </div>
          <div className="flex justify-end gap-2 mb-3">
            {canIssueProductBarcodes && (
              <Button size="sm" variant="outline" className="gap-2" onClick={() => setShowPriceLog(true)} data-testid="price-log-btn">
                <History size={14} /> Price changes
              </Button>
            )}
            <Button size="sm" className="gap-2" onClick={openAddProduct} data-testid="add-product-btn"><Plus size={14} /> Add Product</Button>
            <PriceChangeLogDialog open={showPriceLog} onOpenChange={setShowPriceLog} locationId={saleLocationId} />
          </div>
          {loading ? (
            <div className="grid sm:grid-cols-2 lg:grid-cols-3 gap-4">{[1,2,3].map(i => <div key={i} className="h-32 bg-muted animate-pulse rounded-xl" />)}</div>
          ) : (
            <div className="grid sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-4">
              {filteredProducts.map(p => (
                <Card key={p.id} className="shadow-soft rounded-xl" data-testid="product-item">
                  <CardContent className="p-4">
                    <div className="flex items-start justify-between mb-2">
                      <p className="font-semibold text-sm leading-tight flex-1">{p.name}</p>
                      <div className="flex gap-1 ml-2">
                        <Button variant="ghost" size="icon" className="h-6 w-6" onClick={() => openEditProduct(p)} data-testid="edit-product-btn"><Edit2 size={11} /></Button>
                        {!p.has_variants && locations.length > 1 && (
                          <Button variant="ghost" size="icon" className="h-6 w-6" onClick={() => setTransferProduct(p)}
                            data-testid={`transfer-stock-${p.id}`} title="Send stock to another store">
                            <Truck size={11} />
                          </Button>
                        )}
                        <Button variant="ghost" size="icon" className="h-6 w-6 text-destructive/80" onClick={() => setLossProduct(p)}
                          data-testid={`write-off-${p.id}`} title="Write off — spoiled, died, donated…">
                          <PackageX size={11} />
                        </Button>
                        {(user?.role === 'admin' || user?.role === 'system_admin') && (
                          <Button variant="ghost" size="icon" className="h-6 w-6" onClick={() => setMoveProduct(p)} data-testid="move-product-btn" title="Move to another campus">
                            <ArrowRightLeft size={11} />
                          </Button>
                        )}
                        {p.has_variants && (p.variants || []).length > 0 && (
                          <Button variant="ghost" size="icon" className="h-6 w-6" onClick={() => setBarcodePrintProduct(p)} data-testid="print-variant-barcodes-btn" title="Print variant barcodes"><Printer size={11} /></Button>
                        )}
                        <Button variant="ghost" size="icon" className="h-6 w-6 text-muted-foreground hover:text-destructive" onClick={() => deleteProduct(p.id)} data-testid="delete-product-btn"><Trash2 size={11} /></Button>
                      </div>
                    </div>
                    {p.category && <p className="text-xs text-muted-foreground mb-1">{p.category}</p>}
                    {isShared(p)
                      ? <p className="text-[10px] text-primary mb-1 flex items-center gap-1" data-testid={`product-shared-${p.id}`}><Store size={9} />{p.is_universal ? 'All stores' : `${(p.store_ids || []).length} stores`}</p>
                      : p.location_id && <p className="text-[10px] text-muted-foreground mb-1 flex items-center gap-1"><MapPin size={9} />{locName(p.location_id)}</p>}
                    <p className="text-primary font-bold text-sm">{p.has_variants && (p.variants || []).length > 0
                      ? (() => {
                          const prices = (p.variants || []).map(v => Number(v.price) || 0).filter(n => n > 0);
                          if (!prices.length) return fmt(0, p.currency || 'UGX');
                          const low = Math.min(...prices), high = Math.max(...prices);
                          return low === high ? fmt(low, p.currency || 'UGX') : `${fmt(low, p.currency || 'UGX')} – ${fmt(high, p.currency || 'UGX')}`;
                        })()
                      : fmt(locationFilter !== 'all' ? storePrice(p, locationFilter) : p.price, p.currency || 'UGX')}</p>
                    <div className="mt-2">
                      {(() => {
                        // With one store picked, show that store's own count;
                        // on "all stores" a shared product shows the chain total.
                        const shown = locationFilter !== 'all' ? storeStock(p, locationFilter) : (p.stock || 0);
                        return <span className={`text-xs px-2 py-0.5 rounded-full border font-medium ${stockColor(shown, p.reorder_level)}`} data-testid={`product-stock-${p.id}`}>{stockLabel(shown, p.reorder_level)}</span>;
                      })()}
                    </div>
                    {p.sku && <p className="text-xs text-muted-foreground mt-1.5 font-mono">SKU: {p.sku}</p>}
                  </CardContent>
                </Card>
              ))}
              {filteredProducts.length === 0 && <div className="col-span-4 text-center py-16 text-sm text-muted-foreground">No products added yet.</div>}
            </div>
          )}
        </TabsContent>

        {/* INVOICES TAB */}
        <TabsContent value="invoices" className="mt-4">
          <InvoicesTab products={products} onConverted={() => fetchAll()} />
        </TabsContent>

        {/* HISTORY TAB */}
        <TabsContent value="history" className="mt-4">
          <Card className="shadow-soft rounded-xl">
            <CardContent className="p-5">
              {loading ? (
                <div className="space-y-3">{[1,2,3].map(i => <div key={i} className="h-12 bg-muted animate-pulse rounded" />)}</div>
              ) : sales.length > 0 ? (
                <div className="overflow-x-auto">
                  <table className="w-full text-sm">
                    <thead><tr className="text-left border-b border-border">
                      <th className="pb-2 font-medium text-muted-foreground">Invoice</th>
                      <th className="pb-2 font-medium text-muted-foreground">Customer</th>
                      <th className="pb-2 font-medium text-muted-foreground">Items</th>
                      <th className="pb-2 font-medium text-muted-foreground">Total</th>
                      <th className="pb-2 font-medium text-muted-foreground">Payment</th>
                      <th className="pb-2 font-medium text-muted-foreground">Status</th>
                      <th className="pb-2 font-medium text-muted-foreground">Location</th>
                      <th className="pb-2 font-medium text-muted-foreground">Date</th>
                      <th className="pb-2 font-medium text-muted-foreground">Cashier</th>
                      {isAdmin && <th className="pb-2 w-8"></th>}
                      <th className="pb-2 w-8"></th>
                    </tr></thead>
                    <tbody className="divide-y divide-border">
                      {sales.map(sale => {
                        const status = sale.payment_status || (sale.payment_method === 'cash' ? 'paid' : 'paid');
                        const isPending = status === 'pending';
                        return (
                        <tr key={sale.id} className={`hover:bg-accent/30 transition-colors ${isPending ? 'bg-amber-50/40 dark:bg-amber-950/10' : ''}`} data-testid="sale-row">
                          <td className="py-3 font-mono text-xs text-primary font-semibold">{sale.receipt_number || sale.id}</td>
                          <td className="py-3">{sale.customer_name || '--'}</td>
                          <td className="py-3 text-muted-foreground">{(sale.items || []).length} items</td>
                          <td className="py-3 font-bold text-primary">
                            {fmt(sale.total)}
                            {!!sale.refunded_total && (
                              <span className="block text-[10px] font-medium text-amber-600" data-testid={`sale-refunded-${sale.id}`}>
                                −{fmt(sale.refunded_total)} refunded
                              </span>
                            )}
                          </td>
                          <td className="py-3"><Badge variant="outline" className="text-xs capitalize">{sale.payment_method}</Badge></td>
                          <td className="py-3">
                            {isPending ? (
                              <div className="flex flex-col gap-1 items-start">
                                {sale.online_payment_status === 'paid' && (
                                  <Badge className="bg-violet-100 text-violet-700 hover:bg-violet-200 text-[10px]" data-testid={`paid-online-${sale.id}`}>
                                    Paid online — awaiting confirmation
                                  </Badge>
                                )}
                                <Button size="sm" variant="outline" className="h-7 text-xs gap-1 border-amber-300 text-amber-700 hover:bg-amber-50" data-testid={`mark-paid-${sale.id}`} onClick={async (e) => {
                                  e.stopPropagation();
                                  const ref = sale.online_payment_status === 'paid'
                                    ? (sale.payment_reference || '')
                                    : (window.prompt('Payment reference (transaction ID, optional):') || '');
                                  try {
                                    await salesApi.setPaymentStatus(sale.id, 'paid', ref);
                                    setSales(prev => prev.map(s => s.id === sale.id ? { ...s, payment_status: 'paid', payment_reference: ref || s.payment_reference } : s));
                                    toast.success('Marked as paid');
                                  } catch (err) { toast.error(err.response?.data?.detail || 'Failed'); }
                                }}>{sale.online_payment_status === 'paid' ? 'Confirm' : 'Mark as Paid'}</Button>
                              </div>
                            ) : (
                              <Badge className="bg-green-100 text-green-700 hover:bg-green-200 text-xs">Paid</Badge>
                            )}
                          </td>
                          <td className="py-3 text-xs text-muted-foreground">{sale.location_id ? locName(sale.location_id) : '--'}</td>
                          <td className="py-3 text-muted-foreground text-xs">{sale.created_at?.slice(0, 16).replace('T', ' ')}</td>
                          <td className="py-3 text-muted-foreground">{sale.cashier || '--'}</td>
                          {isAdmin && <td className="py-3 flex gap-1 flex-wrap">
                            <Button size="sm" variant="ghost" className="h-6 px-2 text-xs gap-1" data-testid={`reprint-${sale.id}`} onClick={() => { setLastReceipt(sale); setLastStoreSettings(null); setShowReceipt(true); }} title="Reprint receipt">
                              <Receipt size={11} />
                            </Button>
                            <Button size="sm" variant="ghost" className="h-6 px-2 text-xs gap-1 text-blue-600" data-testid={`edit-sale-${sale.id}`} onClick={() => setEditingSale(sale)} title="Edit (cashier / location)">
                              <Edit2 size={11} />
                            </Button>
                            {!isPending && (
                              <Button size="sm" variant="ghost" className="h-6 text-xs text-amber-600" data-testid={`mark-pending-${sale.id}`} onClick={async () => {
                                if (!await confirm({ title: 'Revert sale to pending?', message: 'Marks this sale as unpaid again.', confirmLabel: 'Revert' })) return;
                                try {
                                  await salesApi.setPaymentStatus(sale.id, 'pending');
                                  setSales(prev => prev.map(s => s.id === sale.id ? { ...s, payment_status: 'pending' } : s));
                                  toast.success('Reverted to pending');
                                } catch (err) { toast.error(err.response?.data?.detail || 'Failed'); }
                              }}>↺</Button>
                            )}
                            <Button size="sm" variant="ghost" className="h-6 px-2 text-xs gap-1 text-amber-600" data-testid={`void-sale-${sale.id}`} title="Void and print a refund slip" disabled={sale.voided} onClick={async () => {
                              if (sale.voided) return;
                              if (!await confirm({ title: 'Void this sale?', message: 'The items go back into stock, the takings come out of the books, and a refund slip prints for the customer.', destructive: true, confirmLabel: 'Void & refund' })) return;
                              try {
                                await salesApi.undo(sale.id);
                                setSales(prev => prev.map(s => s.id === sale.id ? { ...s, voided: true } : s));
                                await printRefundFor(sale);
                                fetchAll();
                              } catch (err) { toast.error(err.response?.data?.detail || 'Failed'); }
                            }}>
                              ↶
                            </Button>
                            <Button size="sm" variant="ghost" className="h-6 text-xs text-destructive" onClick={async () => { if (!await confirm({ title: 'Delete sale?', message: 'The items go back into stock, the takings come out of the books, and any booking it sold is released. The receipt cannot be brought back.', destructive: true, confirmLabel: 'Delete' })) return; try { const r = await salesApi.delete(sale.id); setSales(prev => prev.filter(s => s.id !== sale.id)); toast.success(r.data?.message || 'Sale deleted'); fetchAll(); } catch (err) { toast.error(err.response?.data?.detail || 'Failed'); } }} data-testid={`delete-sale-${sale.id}`}>Del</Button>
                          </td>}
                          <td className="py-3">
                            <Button size="sm" variant="ghost" className="h-6 px-2 text-xs gap-1 text-amber-700" title="Return one line off this receipt"
                              data-testid={`refund-sale-${sale.id}`} disabled={sale.voided || sale.fully_refunded}
                              onClick={() => setRefundSale(sale)}>
                              <RotateCcw size={11} />
                            </Button>
                          </td>
                        </tr>);
                      })}
                    </tbody>
                  </table>
                </div>
              ) : <p className="text-sm text-muted-foreground text-center py-12">No sales recorded yet.</p>}
            </CardContent>
          </Card>
        </TabsContent>

        {/* CUSTOMERS TAB */}
        <TabsContent value="customers" className="mt-4">
          <Card className="shadow-soft rounded-xl">
            <CardHeader className="py-4 px-5"><CardTitle className="text-base font-semibold">Customer Directory</CardTitle></CardHeader>
            <CardContent className="px-5 pb-5">
              {loading ? (
                <div className="space-y-3">{[1,2,3].map(i => <div key={i} className="h-12 bg-muted animate-pulse rounded" />)}</div>
              ) : customers.length > 0 ? (
                <div className="overflow-x-auto">
                  <table className="w-full text-sm">
                    <thead><tr className="text-left border-b border-border">
                      <th className="pb-2 font-medium text-muted-foreground">Customer</th>
                      <th className="pb-2 font-medium text-muted-foreground">Total Spent</th>
                      <th className="pb-2 font-medium text-muted-foreground">Transactions</th>
                      <th className="pb-2 font-medium text-muted-foreground">Last Purchase</th>
                      <th className="pb-2 font-medium text-muted-foreground"></th>
                    </tr></thead>
                    <tbody className="divide-y divide-border">
                      {customers.map((c, i) => (
                        <tr key={c.email || c.name || i} className="hover:bg-accent/30 transition-colors cursor-pointer" data-testid="customer-row" onClick={() => setCustomerProfile(c)}>
                          <td className="py-3 font-medium">{c.name}{c.phone && <span className="block text-[10px] text-muted-foreground">{c.phone}</span>}</td>
                          <td className="py-3 text-primary font-semibold">{fmt(c.total_spent)}</td>
                          <td className="py-3 text-muted-foreground">{c.transactions}</td>
                          <td className="py-3 text-muted-foreground text-xs">{c.last_purchase?.slice(0, 10)}</td>
                          <td className="py-3 text-xs text-primary">View →</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : <p className="text-sm text-muted-foreground text-center py-12">No customer data yet.</p>}
            </CardContent>
          </Card>
        </TabsContent>
      </Tabs>

      {/* Add/Edit Product Modal */}
      <Dialog open={showProductModal} onOpenChange={setShowProductModal}>
        <DialogContent className="max-w-md max-h-[85vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>{editingProduct ? 'Edit Product' : 'Add Product'}</DialogTitle>
            {!editingProduct && (() => {
              // iter-loc-placeholder: reflect where the product will land —
              // uses the form's picked location first, then the store filter,
              // then the user's main location. Matches backend default.
              const targetId = productForm.location_id || (locationFilter !== 'all' ? locationFilter : (user?.location_id || ''));
              const targetLoc = locations.find(l => l.id === targetId);
              return (
                <div className="inline-flex items-center gap-1.5 mt-1 px-2 py-0.5 rounded-full bg-primary/10 border border-primary/20 text-[11px] text-primary w-fit" data-testid="product-create-target-badge">
                  <span className="opacity-70">Creating in:</span>
                  <span className="font-medium">{targetLoc ? targetLoc.name : 'No location (global)'}</span>
                </div>
              );
            })()}
          </DialogHeader>
          <form onSubmit={handleSaveProduct} className="space-y-4 mt-2">
            <div className="space-y-2"><Label>Product Name *</Label>
              <Input placeholder="Product name" value={productForm.name} onChange={e => setProductForm({...productForm, name: e.target.value})} required data-testid="product-name-input" />
            </div>
            {/* An item kept as variants has no price or count of its own —
                both come from the variants, and a second set of boxes here is
                exactly where the confusion starts (iter424). */}
            {productForm.has_variants ? (
              <div className="grid grid-cols-2 gap-3" data-testid="variant-totals">
                <div className="space-y-1">
                  <Label className="text-xs">Price</Label>
                  <p className="text-sm font-semibold" data-testid="variant-price-range">
                    {(productForm.variants || []).length
                      ? (() => {
                        const prices = (productForm.variants || []).map(v => Number(v.price) || 0);
                        const low = Math.min(...prices); const high = Math.max(...prices);
                        return low === high ? fmt(low, productForm.currency) : `${fmt(low, productForm.currency)} – ${fmt(high, productForm.currency)}`;
                      })()
                      : 'Set per variant below'}
                  </p>
                  <p className="text-[11px] text-muted-foreground">Each variant carries its own price.</p>
                </div>
                <div className="space-y-1">
                  <Label className="text-xs">Stock</Label>
                  <p className="text-sm font-semibold" data-testid="variant-stock-total">
                    {(productForm.variants || []).reduce((t, v) => t + (Number(v.stock) || 0), 0)} in total
                  </p>
                  <p className="text-[11px] text-muted-foreground">Added up from the variants below.</p>
                </div>
              </div>
            ) : (
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-2"><Label>Price *</Label>
                <Input type="number" placeholder="0" value={productForm.price} onChange={e => setProductForm({...productForm, price: e.target.value})} required data-testid="product-price-input" />
              </div>
              <div className="space-y-2"><Label>Stock</Label>
                <Input type="number" placeholder="0" value={productForm.stock} onChange={e => setProductForm({...productForm, stock: e.target.value})} data-testid="product-stock-input" />
              </div>
            </div>
            )}
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-2"><Label>Category</Label>
                <Input placeholder="e.g. Farm, Merchandise" value={productForm.category} onChange={e => setProductForm({...productForm, category: e.target.value})} />
              </div>
              <div className="space-y-2"><Label>Currency</Label>
                <Select value={productForm.currency || 'UGX'} onValueChange={v => setProductForm({...productForm, currency: v})}>
                  <SelectTrigger><SelectValue /></SelectTrigger>
                  <SelectContent>{['UGX','USD','KES','EUR','GBP'].map(c => <SelectItem key={c} value={c}>{c}</SelectItem>)}</SelectContent>
                </Select>
              </div>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-2"><Label>Location</Label>
                <Select value={productForm.location_id || 'none'} onValueChange={v => setProductForm({...productForm, location_id: v === 'none' ? '' : v})}>
                  <SelectTrigger data-testid="product-location-select"><SelectValue placeholder="Select location" /></SelectTrigger>
                  <SelectContent>
                    <SelectItem value="none">No Location</SelectItem>
                    {locations.map(l => <SelectItem key={l.id} value={l.id}>{l.name}</SelectItem>)}
                  </SelectContent>
                </Select>
              </div>
              <div className="space-y-2"><Label>Reorder Level</Label>
                <Input type="number" placeholder="5" value={productForm.reorder_level} onChange={e => setProductForm({...productForm, reorder_level: e.target.value})} />
              </div>
            </div>
            <div className="space-y-2"><Label>SKU</Label>
              <Input placeholder="Product SKU (optional)" value={productForm.sku} onChange={e => setProductForm({...productForm, sku: e.target.value})} />
            </div>
            {/* Restaurant: cooked to order, so it goes to the kitchen on a ticket */}
            <div className="rounded-lg border border-border p-3 space-y-2">
              <label className="flex items-start gap-2 cursor-pointer">
                <input type="checkbox" className="mt-1 accent-primary" checked={!!productForm.is_kitchen_item}
                  onChange={e => setProductForm({ ...productForm, is_kitchen_item: e.target.checked })}
                  data-testid="is-kitchen-item-checkbox" />
                <span>
                  <span className="text-sm font-medium">Kitchen item — cooked to order</span>
                  <span className="block text-[11px] text-muted-foreground">
                    Selling it sends a ticket to the cooks and opens a tab on the table.
                  </span>
                </span>
              </label>
              {productForm.is_kitchen_item && (
                <div className="space-y-1">
                  <Label className="text-xs">Station (optional)</Label>
                  <Input placeholder="Kitchen, Grill, Bar…" value={productForm.prep_station}
                    onChange={e => setProductForm({ ...productForm, prep_station: e.target.value })}
                    data-testid="prep-station-input" />
                </div>
              )}
            </div>
            {/* Livestock & produce: stages of one item, kept as variants (iter424) */}
            <div className="rounded-lg border border-border p-3 space-y-2" data-testid="produce-block">
              <label className="flex items-center gap-2 text-xs cursor-pointer font-medium">
                <input type="checkbox" className="accent-primary" data-testid="is-produce-checkbox"
                  checked={!!productForm.is_produce}
                  onChange={e => setProductForm({ ...productForm, is_produce: e.target.checked,
                    has_variants: e.target.checked ? true : productForm.has_variants })} />
                This is produce or livestock that grows through stages
              </label>
              {productForm.is_produce ? (
                <p className="text-[11px] text-muted-foreground" data-testid="produce-help">
                  Add each stage as a variant below — Day-old chicks, 4 Week Broilers — in order, each
                  with its own price and its own days. Stock comes in as dated batches against a stage,
                  and when the days are up the batch moves to the next stage by itself, at that stage's
                  price. One item, one history.
                </p>
              ) : (
              <>
              <Label className="text-xs uppercase text-muted-foreground">Grows into another item (older way)</Label>
              <div className="grid grid-cols-2 gap-3">
                <div className="space-y-1">
                  <Label className="text-xs">Becomes</Label>
                  <Select value={productForm.grows_into_product_id || 'none'}
                    onValueChange={v => setProductForm({ ...productForm, grows_into_product_id: v === 'none' ? '' : v })}>
                    <SelectTrigger data-testid="grows-into-select"><SelectValue placeholder="Nothing — it stays as it is" /></SelectTrigger>
                    <SelectContent>
                      <SelectItem value="none">Nothing — it stays as it is</SelectItem>
                      {products.filter(p => p.id !== editingProduct?.id).map(p => (
                        <SelectItem key={p.id} value={p.id}>{p.name}</SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
                <div className="space-y-1">
                  <Label className="text-xs">After how many days</Label>
                  <Input type="number" min="1" placeholder="28" value={productForm.grow_after_days}
                    onChange={e => setProductForm({ ...productForm, grow_after_days: e.target.value })}
                    data-testid="grow-after-days-input" />
                </div>
              </div>
              <p className="text-[11px] text-muted-foreground">
                Each intake starts its own batch. When the days are up the count moves onto the grown
                product by itself. Kept for items already set up this way — new produce should use
                stages above.
              </p>
              </>
              )}
            </div>
            <SharedStoresEditor
              form={productForm}
              locations={locations}
              onChange={patch => setProductForm(f => ({ ...f, ...patch }))}
            />
            <ProductGalleryEditor
              productId={editingProduct?.id}
              images={productForm.images || []}
              onChange={imgs => {
                setProductForm(f => ({ ...f, images: imgs }));
                setProducts(prev => prev.map(p => (p.id === editingProduct?.id ? { ...p, images: imgs, image_url: imgs[0] || '' } : p)));
              }}
            />
            <div className="p-2 rounded border bg-sky-50 dark:bg-sky-950/20 border-sky-200 dark:border-sky-900/40 space-y-2" data-testid="product-sold-by-weight-row">
              <label className="flex items-start gap-2 text-xs cursor-pointer">
                <input type="checkbox" className="mt-0.5 accent-primary" data-testid="sold-by-weight-checkbox"
                  checked={!!productForm.sold_by_weight}
                  onChange={e => setProductForm({ ...productForm, sold_by_weight: e.target.checked })} />
                <span>
                  <strong>Sold by weight or measure</strong>
                  <span className="block text-[11px] text-muted-foreground">
                    The price above is per unit. At the till the cashier types the weight and the
                    line works itself out — 2.4 × {fmt(Number(productForm.price) || 0, productForm.currency)}.
                  </span>
                </span>
              </label>
              {productForm.sold_by_weight && (
                <div className="flex items-center gap-2 pl-6">
                  <span className="text-[11px] text-muted-foreground">Priced per</span>
                  <select className="h-7 text-xs rounded border border-border bg-background px-2"
                    value={productForm.unit_of_measure || 'kg'}
                    onChange={e => setProductForm({ ...productForm, unit_of_measure: e.target.value })}
                    data-testid="unit-of-measure-select">
                    <option value="kg">kilo (kg)</option>
                    <option value="g">gram (g)</option>
                    <option value="litre">litre</option>
                    <option value="bunch">bunch</option>
                    <option value="piece">piece</option>
                  </select>
                </div>
              )}
            </div>
            <label className="flex items-start gap-2 text-xs cursor-pointer p-2 rounded border bg-emerald-50 dark:bg-emerald-950/20 border-emerald-200 dark:border-emerald-900/40" data-testid="product-price-editable-row">
              <input type="checkbox" className="mt-0.5 accent-primary" data-testid="price-editable-checkbox"
                checked={!!productForm.price_editable}
                onChange={e => setProductForm({ ...productForm, price_editable: e.target.checked })} />
              <span>
                <strong>The cashier can set this price at the till</strong>
                <span className="block text-[11px] text-muted-foreground" data-testid="price-editable-help">
                  For things weighed or haggled over — meat, matooke, milk. The till price can go up or
                  down, the same item can appear on one receipt at two prices, and each line prints the
                  percentage off (or on) the {fmt(Number(productForm.price) || 0, productForm.currency)} list price.
                </span>
              </span>
            </label>
            {/* iter319: opt-in publishing to the public shop. Off by default —
                nothing reaches the public page unless someone ticks it. */}
            <label className="flex items-start gap-2 text-xs cursor-pointer p-2 rounded border bg-blue-50 dark:bg-blue-950/20 border-blue-200 dark:border-blue-900/40" data-testid="product-sell-online-row">
              <input
                type="checkbox"
                className="accent-blue-600 mt-0.5"
                checked={!!productForm.sell_online}
                onChange={e => setProductForm({ ...productForm, sell_online: e.target.checked })}
                data-testid="product-sell-online-checkbox"
              />
              <span>
                <strong>Sell this online</strong>
                <span className="block text-[10px] text-muted-foreground">Shows on the public Shop tab while stock lasts. Orders arrive as pending sales for you to confirm payment — nothing posts to the ledger until you do.</span>
              </span>
            </label>
            {/* Exit-restriction flag — used by the Security Checkpoint receipt exit-scan */}
            <label className="flex items-start gap-2 text-xs cursor-pointer p-2 rounded border bg-amber-50 dark:bg-amber-950/20 border-amber-200 dark:border-amber-900/40" data-testid="product-exit-restricted-row">
              <input
                type="checkbox"
                className="accent-amber-600 mt-0.5"
                checked={!!productForm.is_exit_restricted}
                onChange={e => setProductForm({ ...productForm, is_exit_restricted: e.target.checked })}
                data-testid="product-exit-restricted-checkbox"
              />
              <span>
                <strong>Flag as exit-restricted</strong>
                <span className="block text-[10px] text-muted-foreground">When a security checkpoint scans a receipt containing this item, the exit is denied until a supervisor approves. Use for high-value or controlled goods.</span>
              </span>
            </label>
            {/* Variants Section */}
            <div className="border-t pt-3 space-y-2">
              <div className="flex items-center justify-between">
                <Label className="text-sm font-semibold">Variants</Label>
                <div className="flex items-center gap-3">
                  {editingProduct && (productForm.variants || []).length > 0 && (
                    <Button type="button" size="sm" variant="outline" className="h-7 text-xs gap-1" onClick={() => setBarcodePrintProduct({ ...editingProduct, ...productForm, price: Number(productForm.price) || 0 })} data-testid="print-variant-barcodes-dialog-btn">
                      <Printer size={12} /> Print barcodes
                    </Button>
                  )}
                  <label className="flex items-center gap-2 text-xs cursor-pointer"><input type="checkbox" className="accent-primary" checked={productForm.has_variants || false} onChange={e => setProductForm({...productForm, has_variants: e.target.checked, price: e.target.checked ? 0 : productForm.price})} /> Has variants</label>
                </div>
              </div>
              {productForm.has_variants && (
                <div className="space-y-2">
                  {(productForm.variants || []).map((v, i) => (
                    <div key={v.id || i} className="grid grid-cols-[1fr_70px_70px_1.5fr_24px] gap-2 items-center p-2 rounded bg-muted/50 text-xs">
                      <Input className="h-7 text-xs" value={v.name || ''} placeholder="Variant name"
                        onChange={e => setProductForm(prev => ({ ...prev, variants: prev.variants.map((x, j) => j === i ? { ...x, name: e.target.value, value: e.target.value } : x) }))} />
                      <Input className="h-7 text-xs" type="number" min={0} value={v.price || 0} placeholder="Price"
                        onChange={e => setProductForm(prev => ({ ...prev, variants: prev.variants.map((x, j) => j === i ? { ...x, price: parseFloat(e.target.value) || 0 } : x) }))}
                        data-testid={`variant-price-${i}`} />
                      <Input className="h-7 text-xs" type="number" min={0} value={v.stock || 0} placeholder="Qty"
                        onChange={e => setProductForm(prev => ({ ...prev, variants: prev.variants.map((x, j) => j === i ? { ...x, stock: parseInt(e.target.value) || 0 } : x) }))}
                        data-testid={`variant-qty-${i}`} />
                      {canIssueProductBarcodes ? (
                        <Input className="h-7 text-[10px] font-mono" value={v.barcode || ''} placeholder="Auto-generated on save"
                          onChange={e => setProductForm(prev => ({ ...prev, variants: prev.variants.map((x, j) => j === i ? { ...x, barcode: e.target.value, barcode_auto_generated: false } : x) }))}
                          data-testid={`variant-barcode-${i}`} />
                      ) : (
                        <span className="font-mono text-[10px] truncate" title={v.barcode}>{v.barcode || 'Pending'}</span>
                      )}
                      <button type="button" className="text-destructive text-sm" onClick={() => setProductForm(prev => ({...prev, variants: (prev.variants || []).filter((_, j) => j !== i)}))}>×</button>
                      {/* Produce stages: how long this stage runs, and what it
                          becomes. Blank means it does not grow on (iter424). */}
                      {productForm.is_produce && (
                        <div className="col-span-5 grid grid-cols-2 gap-2 -mt-1">
                          <div>
                            <Label className="text-[10px]">Days at this stage</Label>
                            <Input className="h-7 text-xs" type="number" min={0} placeholder="28"
                              value={v.grow_after_days || ''}
                              onChange={e => setProductForm(prev => ({ ...prev, variants: prev.variants.map((x, j) => j === i ? { ...x, grow_after_days: parseInt(e.target.value) || null } : x) }))}
                              data-testid={`variant-grow-days-${i}`} />
                          </div>
                          <div>
                            <Label className="text-[10px]">Then becomes</Label>
                            <select className="h-7 w-full text-xs rounded border border-input bg-background px-2"
                              value={v.grows_into_variant_id || ''}
                              onChange={e => setProductForm(prev => ({ ...prev, variants: prev.variants.map((x, j) => j === i ? { ...x, grows_into_variant_id: e.target.value || null } : x) }))}
                              data-testid={`variant-grows-into-${i}`}>
                              <option value="">The next stage below</option>
                              {(productForm.variants || []).filter(o => (o.id || '') !== (v.id || '')).map((o, k) => (
                                <option key={o.id || k} value={o.id || ''}>{o.name}</option>
                              ))}
                            </select>
                          </div>
                        </div>
                      )}
                      {/* Pack & packaging row — collapsed by default */}
                      <details className="col-span-5 -mt-1">
                        <summary className="text-[10px] text-muted-foreground cursor-pointer">Pack size & packaging cost</summary>
                        <div className="grid grid-cols-3 gap-2 mt-1.5">
                          <div>
                            <Label className="text-[10px]">Units / pack</Label>
                            <Input className="h-7 text-xs" type="number" min={1} value={v.units_per_pack || 1}
                              onChange={e => setProductForm(prev => ({ ...prev, variants: prev.variants.map((x, j) => j === i ? { ...x, units_per_pack: parseInt(e.target.value) || 1 } : x) }))}
                              data-testid={`variant-units-per-pack-${i}`} />
                            <p className="text-[9px] text-muted-foreground">e.g. tray of 30 → 30</p>
                          </div>
                          <div>
                            <Label className="text-[10px]">Packaging cost</Label>
                            <Input className="h-7 text-xs" type="number" min={0} value={v.packaging_cost || 0}
                              onChange={e => setProductForm(prev => ({ ...prev, variants: prev.variants.map((x, j) => j === i ? { ...x, packaging_cost: parseFloat(e.target.value) || 0 } : x) }))}
                              data-testid={`variant-packaging-cost-${i}`} />
                            <p className="text-[9px] text-muted-foreground">added if buyer doesn't bring own</p>
                          </div>
                          <div>
                            <Label className="text-[10px]">Packaging label</Label>
                            <Input className="h-7 text-xs" value={v.packaging_label || ''} placeholder="e.g. Plastic tray"
                              onChange={e => setProductForm(prev => ({ ...prev, variants: prev.variants.map((x, j) => j === i ? { ...x, packaging_label: e.target.value } : x) }))} />
                          </div>
                        </div>
                      </details>
                    </div>
                  ))}
                  <div className="grid grid-cols-[1fr_70px_70px_1.5fr_60px] gap-1">
                    <Input className="h-7 text-xs" placeholder="Name (e.g. Large)" id="_vname" />
                    <Input className="h-7 text-xs" type="number" placeholder="Price" id="_vprice" />
                    <Input className="h-7 text-xs" type="number" placeholder="Qty" id="_vqty" />
                    <Input className="h-7 text-[10px] font-mono" placeholder={canIssueProductBarcodes ? 'Barcode (optional)' : 'auto'} id="_vbarcode" disabled={!canIssueProductBarcodes} />
                    <Button type="button" size="sm" className="h-7 text-xs" onClick={() => {
                      const n = document.getElementById('_vname')?.value;
                      const p = parseFloat(document.getElementById('_vprice')?.value) || 0;
                      const q = parseInt(document.getElementById('_vqty')?.value) || 0;
                      const b = canIssueProductBarcodes ? (document.getElementById('_vbarcode')?.value || '').trim() : '';
                      if (!n) return;
                      setProductForm(prev => ({...prev, variants: [...(prev.variants || []), {id: `var_${Date.now()}`, name: n, value: n, price: p, stock: q, barcode: b, barcode_auto_generated: !b, units_per_pack: 1, packaging_cost: 0, packaging_label: ''}]}));
                      ['_vname','_vprice','_vqty','_vbarcode'].forEach(id => { const el = document.getElementById(id); if (el) el.value = ''; });
                    }}>+ Add</Button>
                  </div>
                  <p className="text-[10px] text-muted-foreground">
                    Total stock = sum of (variant qty × units/pack). Empty barcodes auto-generate as <span className="font-mono">5812-{`{COUNTRY}{ABBR}-{DDMMYY}-V{NN}-{NNNN}`}</span> on save.
                    {!canIssueProductBarcodes && <span className="block text-amber-700">Only admins, directors, and managers can edit barcodes manually.</span>}
                  </p>
                </div>
              )}
            </div>
            {/* Bulk discount tiers */}
            {productForm.has_variants && (
              <div className="border-t pt-3 space-y-2">
                <Label className="text-sm font-semibold">Bulk Discount Tiers (optional)</Label>
                <p className="text-[10px] text-muted-foreground">Auto-applied at POS based on total quantity of this product. Capped at the max %.</p>
                {(productForm.qty_discount_tiers || []).map((t, i) => (
                  <div key={i} className="grid grid-cols-[1fr_1fr_24px] gap-2 items-center">
                    <div>
                      <Label className="text-[10px]">Min qty</Label>
                      <Input className="h-7 text-xs" type="number" min={1} value={t.min_qty || 0}
                        onChange={e => setProductForm(prev => ({ ...prev, qty_discount_tiers: (prev.qty_discount_tiers || []).map((x, j) => j === i ? { ...x, min_qty: parseInt(e.target.value) || 0 } : x) }))}
                        data-testid={`tier-min-qty-${i}`} />
                    </div>
                    <div>
                      <Label className="text-[10px]">Discount %</Label>
                      <Input className="h-7 text-xs" type="number" min={0} max={100} value={t.discount_pct || 0}
                        onChange={e => setProductForm(prev => ({ ...prev, qty_discount_tiers: (prev.qty_discount_tiers || []).map((x, j) => j === i ? { ...x, discount_pct: parseFloat(e.target.value) || 0 } : x) }))}
                        data-testid={`tier-discount-pct-${i}`} />
                    </div>
                    <button type="button" className="text-destructive self-end text-sm h-7" onClick={() => setProductForm(prev => ({ ...prev, qty_discount_tiers: (prev.qty_discount_tiers || []).filter((_, j) => j !== i) }))}>×</button>
                  </div>
                ))}
                <div className="flex gap-2 items-end">
                  <Button type="button" size="sm" variant="outline" className="h-7 text-xs gap-1" onClick={() => setProductForm(prev => ({ ...prev, qty_discount_tiers: [...(prev.qty_discount_tiers || []), { min_qty: 5, discount_pct: 5 }] }))} data-testid="add-tier-btn">
                    <Plus size={11} /> Add tier
                  </Button>
                  <div className="ml-auto flex items-center gap-2">
                    <Label className="text-[10px]">Max discount %</Label>
                    <Input className="h-7 text-xs w-20" type="number" min={0} max={100} value={productForm.max_discount_pct ?? 20}
                      onChange={e => setProductForm({ ...productForm, max_discount_pct: parseFloat(e.target.value) || 0 })}
                      data-testid="max-discount-pct-input" />
                  </div>
                </div>
              </div>
            )}
            <div className="flex gap-3 pt-2">
              <Button type="button" variant="outline" className="flex-1" onClick={() => setShowProductModal(false)}>Cancel</Button>
              <Button type="submit" className="flex-1" disabled={saving} data-testid="save-product-btn">{saving ? 'Saving...' : editingProduct ? 'Update' : 'Add Product'}</Button>
            </div>
          </form>
        </DialogContent>
      </Dialog>

      {/* Z-Report — what this till took today */}
      <Dialog open={!!zReport} onOpenChange={(v) => { if (!v) setZReport(null); }}>
        <DialogContent className="max-w-md" data-testid="z-report-dialog">
          <DialogHeader>
            <DialogTitle className="text-base">Z-Report — {zReport?.date}</DialogTitle>
          </DialogHeader>
          {zReport && (
            <div className="text-sm space-y-1.5 font-mono">
              {zReport.store_name && <p className="text-xs text-muted-foreground font-sans">{zReport.store_name}</p>}
              <div className="flex justify-between"><span>Sales</span><span data-testid="z-sales-count">{zReport.sales_count}</span></div>
              <div className="flex justify-between"><span>Items sold</span><span>{zReport.items_sold}</span></div>
              <div className="flex justify-between"><span>Gross takings</span><span>{fmt(zReport.gross, storeSettings?.currency)}</span></div>
              {!!zReport.discounts && <div className="flex justify-between text-muted-foreground"><span>Discounts</span><span>-{fmt(zReport.discounts, storeSettings?.currency)}</span></div>}
              {!!zReport.tax && <div className="flex justify-between text-muted-foreground"><span>Tax</span><span>{fmt(zReport.tax, storeSettings?.currency)}</span></div>}
              {!!zReport.refunds_count && (
                <div className="flex justify-between text-amber-600" data-testid="z-refunds">
                  <span>Part refunds ({zReport.refunds_count})</span><span>-{fmt(zReport.refunds_total, storeSettings?.currency)}</span>
                </div>
              )}
              <div className="flex justify-between font-bold border-t border-border pt-1.5"><span>Net takings</span><span data-testid="z-net">{fmt(zReport.net, storeSettings?.currency)}</span></div>
              <div className="pt-2 border-t border-border">
                <p className="text-[11px] uppercase text-muted-foreground font-sans mb-1">By payment method</p>
                {(zReport.by_method || []).length === 0 && <p className="text-xs text-muted-foreground">Nothing rung up yet today</p>}
                {(zReport.by_method || []).map(m => (
                  <div key={m.method} className="flex justify-between text-xs"><span>{m.method} ({m.count})</span><span>{fmt(m.total, storeSettings?.currency)}</span></div>
                ))}
              </div>
              {!!zReport.voided_count && (
                <div className="flex justify-between text-xs text-amber-700 pt-1.5 border-t border-border">
                  <span>Voided / refunded ({zReport.voided_count})</span><span>{fmt(zReport.voided_total, storeSettings?.currency)}</span>
                </div>
              )}
              {!!zReport.drawer?.shifts && (
                <div className="pt-2 border-t border-border">
                  <p className="text-[11px] uppercase text-muted-foreground font-sans mb-1">Cash drawer</p>
                  <div className="flex justify-between text-xs"><span>Expected</span><span>{fmt(zReport.drawer.expected_cash, storeSettings?.currency)}</span></div>
                  <div className="flex justify-between text-xs"><span>Counted</span><span>{fmt(zReport.drawer.counted_cash, storeSettings?.currency)}</span></div>
                  <div className={`flex justify-between text-xs font-bold ${zReport.drawer.variance < 0 ? 'text-destructive' : ''}`}><span>Over / short</span><span>{fmt(zReport.drawer.variance, storeSettings?.currency)}</span></div>
                </div>
              )}
              <Button onClick={printZ} className="w-full mt-3 gap-2" data-testid="z-report-print-btn">
                <Printer size={14} /> {tillPrinterReady ? 'Print on the till printer' : 'Print'}
              </Button>
            </div>
          )}
        </DialogContent>
      </Dialog>

      {/* Receipt Modal */}
      <RefundDialog
        sale={refundSale}
        open={!!refundSale}
        onOpenChange={(v) => { if (!v) setRefundSale(null); }}
        currency={storeSettings?.currency || 'UGX'}
        cart={cart.length ? cartLines() : []}
        cartTotal={cartTotals.total}
        onExchanged={async (res, lines, amount, reason) => {
          const sale = refundSale;
          toast.success(res?.message || 'Exchanged');
          await printPartRefund(sale, lines, amount, reason || 'Exchanged');
          setCart([]);
          setLastReceipt(res?.sale || null);
          setShowReceipt(true);
          fetchAll();
        }}
        onDone={async (res, lines, amount, reason) => {
          const sale = refundSale;
          toast.success(res?.message || 'Refunded — stock restored');
          setSales(prev => prev.map(s => s.id === sale.id ? { ...s, ...(res?.sale || {}) } : s));
          await printPartRefund(sale, lines, amount, reason);
          fetchAll();
        }}
      />
      <ReturnsReportDialog
        report={returnsReport}
        range={returnsRange}
        setRange={setReturnsRange}
        loading={returnsLoading}
        open={showReturns}
        onOpenChange={setShowReturns}
        onRefresh={openReturnsReport}
        currency={storeSettings?.currency || activeCurrency || 'UGX'}
      />
      <RecordLossDialog
        product={lossProduct}
        locationId={saleLocationId}
        open={!!lossProduct}
        onOpenChange={(v) => { if (!v) setLossProduct(null); }}
        currency={storeSettings?.currency || activeCurrency || 'UGX'}
        onDone={async (loss) => { await printLoss(loss); fetchAll(); }}
      />
      <LossReportDialog
        report={lossReport}
        range={lossRange}
        setRange={setLossRange}
        loading={lossLoading}
        open={showLossReport}
        onOpenChange={setShowLossReport}
        onRefresh={openLossReport}
        currency={storeSettings?.currency || activeCurrency || 'UGX'}
      />
      <OpenTabsDialog
        open={showTabs}
        onOpenChange={setShowTabs}
        locationId={saleLocationId}
        currency={storeSettings?.currency || activeCurrency || 'UGX'}
        onPickUp={pickUpTab}
      />
      <ServerSignInDialog
        open={showServerSignIn}
        onOpenChange={setShowServerSignIn}
        storeId={saleLocationId}
        onSignedIn={(u) => { setActiveServer({ id: u.id, name: u.name }); toast.success(`${u.name} is on the floor`); }}
      />
      <ServersReportDialog
        open={showServersReport}
        onOpenChange={setShowServersReport}
        locationId={saleLocationId}
        currency={storeSettings?.currency || activeCurrency || 'UGX'}
      />
      <TransferStockDialog
        product={transferProduct}
        locations={locations}
        fromLocationId={saleLocationId}
        open={!!transferProduct}
        onOpenChange={(v) => { if (!v) setTransferProduct(null); }}
        onDone={() => fetchAll()}
      />
      <TillPrinterDialog open={showTillPrinter} storeSettings={storeSettings || {}} onOpenChange={(v) => { setShowTillPrinter(v); if (!v) isTillReady().then(setTillPrinterReady); }} />
      <Dialog open={showReceipt} onOpenChange={setShowReceipt}>
        <DialogContent className="max-w-md max-h-[90vh] overflow-y-auto">
          <DialogHeader><DialogTitle className="flex items-center gap-2"><Receipt size={16} /> Receipt {lastReceipt?.receipt_number || ''}</DialogTitle></DialogHeader>
          {lastReceipt && <ReceiptComponent sale={lastReceipt} storeSettings={lastStoreSettings || storeSettings || {}} autoPrint={!!storeSettings?.auto_print_receipt} />}
          {/* 60-second Undo button — quick revert of an oops sale */}
          {lastReceipt && !lastReceipt.voided && (() => {
            const created = new Date(lastReceipt.created_at).getTime();
            const ageS = (Date.now() - created) / 1000;
            return ageS <= 60 ? (
              <Button variant="outline" className="w-full mt-2 border-amber-300 text-amber-700 hover:bg-amber-50 gap-1.5" data-testid="undo-sale-btn" onClick={async () => {
                if (!await confirm({ title: 'Void last sale?', message: 'Restore stock and remove this receipt. Cannot be undone after 60s.', destructive: true, confirmLabel: 'Void' })) return;
                try {
                  await salesApi.undo(lastReceipt.id);
                  setLastReceipt({ ...lastReceipt, voided: true });
                  setSales(prev => prev.map(s => s.id === lastReceipt.id ? { ...s, voided: true } : s));
                  await printRefundFor(lastReceipt);
                  setShowReceipt(false);
                  fetchAll();
                } catch (e) { toast.error(e.response?.data?.detail || 'Failed'); }
              }}>↶ Undo this sale ({Math.max(0, Math.ceil(60 - ageS))}s left)</Button>
            ) : null;
          })()}
          {lastReceipt && !lastReceipt.voided && !lastReceipt.fully_refunded && (
            <Button variant="outline" className="w-full mt-2 gap-1.5" data-testid="receipt-refund-btn"
              onClick={() => { setShowReceipt(false); setRefundSale(lastReceipt); }}>
              <RotateCcw size={13} /> Return an item off this receipt
            </Button>
          )}
        </DialogContent>
      </Dialog>

      {/* Store Settings Modal */}
      <Dialog open={showStoreSettings} onOpenChange={(v) => {
        setShowStoreSettings(v);
        // The dialog borrows the POS's settings state to edit another store's
        // config; put the till's own store back when it closes (iter418 fix).
        if (!v && saleLocationId && storeSettingsLoc !== saleLocationId) {
          storeSettingsApi.get(saleLocationId).then(r => setStoreSettings(r.data || {})).catch(() => {});
        }
      }}>
        <DialogContent className="max-w-md max-h-[85vh] overflow-y-auto">
          <DialogHeader><DialogTitle className="flex items-center justify-between gap-2"><span className="flex items-center gap-2"><Settings size={16} /> Store Settings</span>
            <div className="flex gap-2 text-xs flex-wrap">
              <Link to="/pos-setup" className="text-primary hover:underline" data-testid="pos-setup-link">POS Kiosk Setup →</Link>
              <Link to="/accounts-receivable" className="text-primary hover:underline" data-testid="ar-link">Accounts Receivable →</Link>
              <Link to="/customer-statements" className="text-primary hover:underline" data-testid="statements-link">Statements →</Link>
              <Link to="/reconciliation" className="text-primary hover:underline" data-testid="reconciliation-link">Reconciliation →</Link>
              <Link to="/barcode-reissue" className="text-primary hover:underline" data-testid="reissue-link">Re-issue Barcodes →</Link>
            </div>
          </DialogTitle></DialogHeader>
          <div className="space-y-4 mt-2">
            <div className="space-y-2 pb-2 border-b border-border">
              <Label>Configuring store</Label>
              <Select value={storeSettingsLoc || ''} onValueChange={async (v) => {
                setStoreSettingsLoc(v);
                try {
                  const res = await storeSettingsApi.get(v);
                  setStoreSettings(res.data || {});
                } catch { setStoreSettings({}); }
              }}>
                <SelectTrigger data-testid="store-settings-location-select"><SelectValue placeholder="Pick a campus or sub-location" /></SelectTrigger>
                <SelectContent>
                  {locations.filter(l => l.marketplace_enabled !== false).map(l => <SelectItem key={l.id} value={l.id}>{l.type === 'sub-location' ? `   ↳ ${l.name}` : l.name}{l.country ? ` (${l.country})` : ''}</SelectItem>)}
                </SelectContent>
              </Select>
              <p className="text-[10px] text-muted-foreground">Each campus or sub-location has its own store settings. The receipt header uses the store name set here for the sale's location.</p>
            </div>
            <div className="space-y-2"><Label>Store Name</Label>
              <Input placeholder="Store display name" value={storeSettings.store_name || ''} onChange={e => setStoreSettings({...storeSettings, store_name: e.target.value})} data-testid="store-name-input" />
            </div>
            <div className="space-y-2">
              <Label>Payment Methods</Label>
              <div className="flex flex-wrap gap-2">
                {['cash', 'mobile_money', 'card', 'bank_transfer', 'cheque'].map(m => (
                  <label key={m} className="flex items-center gap-1.5 text-xs cursor-pointer">
                    <input type="checkbox" checked={(storeSettings.payment_methods || []).includes(m)}
                      onChange={e => {
                        const methods = storeSettings.payment_methods || [];
                        setStoreSettings({...storeSettings, payment_methods: e.target.checked ? [...methods, m] : methods.filter(x => x !== m)});
                      }} className="rounded border-border" />
                    {m.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase())}
                  </label>
                ))}
              </div>
            </div>
            <div className="space-y-2"><Label>Mobile Money Providers (comma-separated)</Label>
              <Input placeholder="MTN, Airtel, ..." value={(storeSettings.mobile_money_providers || []).join(', ')} onChange={e => setStoreSettings({...storeSettings, mobile_money_providers: e.target.value.split(',').map(s => s.trim()).filter(Boolean)})} />
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-2"><Label>Tax Rate (%)</Label>
                <Input type="number" step="0.01" value={storeSettings.tax_rate || 0} onChange={e => setStoreSettings({...storeSettings, tax_rate: parseFloat(e.target.value) || 0})} />
              </div>
              <div className="space-y-2"><Label>Currency</Label>
                <Select value={storeSettings.currency || 'UGX'} onValueChange={v => setStoreSettings({...storeSettings, currency: v})}>
                  <SelectTrigger><SelectValue /></SelectTrigger>
                  <SelectContent>{['UGX','USD','KES','EUR','GBP'].map(c => <SelectItem key={c} value={c}>{c}</SelectItem>)}</SelectContent>
                </Select>
              </div>
            </div>
            <div className="space-y-2"><Label>Receipt Footer</Label>
              <Input placeholder="Thank you for shopping!" value={storeSettings.receipt_footer || ''} onChange={e => setStoreSettings({...storeSettings, receipt_footer: e.target.value})} />
            </div>

            {/* DEFAULT CASH ACCOUNTS — auto-tag POS sales to real chart accounts */}
            <div className="p-3 rounded-lg border border-emerald-200 dark:border-emerald-900/40 bg-emerald-50/40 dark:bg-emerald-950/20 space-y-2" data-testid="default-cash-accounts-block">
              <p className="text-xs font-semibold flex items-center gap-2">💰 Default Cash Accounts (auto-tag POS deposits)</p>
              <p className="text-[11px] text-muted-foreground">Sales completed at this store are auto-tagged to the matching chart account so the balance updates without cashiers having to pick manually.</p>
              {(() => {
                if (!storeChartAccounts || storeChartAccounts.length === 0) {
                  return <p className="text-[11px] text-amber-700">No chart accounts yet. Create one under Accounting → Cash Accounts first.</p>;
                }
                const opts = storeChartAccounts.map(a => <SelectItem key={a.id} value={a.id}>{a.name} · {a.currency}</SelectItem>);
                return (
                  <div className="grid grid-cols-3 gap-2">
                    <div className="space-y-1">
                      <Label className="text-[10px]">Cash sales</Label>
                      <Select value={storeSettings.default_cash_account_id || '_none'} onValueChange={v => setStoreSettings({...storeSettings, default_cash_account_id: v === '_none' ? '' : v})}>
                        <SelectTrigger className="h-8 text-xs" data-testid="default-cash-account-select"><SelectValue placeholder="—" /></SelectTrigger>
                        <SelectContent><SelectItem value="_none">— None —</SelectItem>{opts}</SelectContent>
                      </Select>
                    </div>
                    <div className="space-y-1">
                      <Label className="text-[10px]">Card / Bank sales</Label>
                      <Select value={storeSettings.default_bank_account_id || '_none'} onValueChange={v => setStoreSettings({...storeSettings, default_bank_account_id: v === '_none' ? '' : v})}>
                        <SelectTrigger className="h-8 text-xs" data-testid="default-bank-account-select"><SelectValue placeholder="—" /></SelectTrigger>
                        <SelectContent><SelectItem value="_none">— None —</SelectItem>{opts}</SelectContent>
                      </Select>
                    </div>
                    <div className="space-y-1">
                      <Label className="text-[10px]">Mobile-money sales</Label>
                      <Select value={storeSettings.default_momo_account_id || '_none'} onValueChange={v => setStoreSettings({...storeSettings, default_momo_account_id: v === '_none' ? '' : v})}>
                        <SelectTrigger className="h-8 text-xs" data-testid="default-momo-account-select"><SelectValue placeholder="—" /></SelectTrigger>
                        <SelectContent><SelectItem value="_none">— None —</SelectItem>{opts}</SelectContent>
                      </Select>
                    </div>
                  </div>
                );
              })()}
            </div>
            <div className="grid grid-cols-2 gap-3 p-3 bg-muted/30 rounded-lg">
              <div className="space-y-2"><Label className="text-xs">Receipt Paper Size</Label>
                <Select value={storeSettings.receipt_paper_size || '80mm'} onValueChange={v => setStoreSettings({...storeSettings, receipt_paper_size: v})}>
                  <SelectTrigger data-testid="receipt-paper-size-select"><SelectValue /></SelectTrigger>
                  <SelectContent>
                    <SelectItem value="58mm">58mm (Thermal POS)</SelectItem>
                    <SelectItem value="80mm">80mm (Standard POS)</SelectItem>
                    <SelectItem value="A5">A5 (Half-letter)</SelectItem>
                    <SelectItem value="A4">A4 (Full page)</SelectItem>
                  </SelectContent>
                </Select>
                <p className="text-[10px] text-muted-foreground">
                  The width of the roll or sheet receipts are laid out for.
                </p>
                {['A4', 'A5'].includes(storeSettings.receipt_paper_size) && (
                  <p className="text-[10px] text-amber-700 bg-amber-50 border border-amber-200 rounded p-1.5" data-testid="paper-size-warning">
                    This shop is set to a full sheet. On a till roll that prints tiny and squashed —
                    pick 80mm or 58mm to match the paper actually in the printer.
                  </p>
                )}
              </div>
              <div className="space-y-2 pt-1">
                <label className="flex items-center gap-2 text-xs cursor-pointer">
                  <input type="checkbox" checked={storeSettings.receipt_show_logo !== false} onChange={e => setStoreSettings({...storeSettings, receipt_show_logo: e.target.checked})} />
                  Show 58:12 logo
                </label>
                <label className="flex items-center gap-2 text-xs cursor-pointer">
                  <input type="checkbox" checked={storeSettings.receipt_show_qr !== false} onChange={e => setStoreSettings({...storeSettings, receipt_show_qr: e.target.checked})} />
                  Show tracking QR code
                </label>
              </div>
            </div>

            {/* RESTAURANT — tables, tabs and tickets to the cooks. Only the
                people who actually work at this store see the setup (iter420). */}
            {storeSettings.can_manage_restaurant === false ? (
              <div className="p-3 rounded-lg border border-border bg-muted/40 space-y-1" data-testid="restaurant-settings-locked">
                <p className="text-xs font-semibold flex items-center gap-2"><ChefHat size={13} /> Restaurant service</p>
                <p className="text-[11px] text-muted-foreground">
                  Only someone signed in to this store can set up its kitchen. Ask the manager who works here.
                </p>
              </div>
            ) : (
            <div className="p-3 rounded-lg border border-amber-200 dark:border-amber-900/40 bg-amber-50/40 dark:bg-amber-950/20 space-y-2" data-testid="restaurant-settings-block">
              <p className="text-xs font-semibold flex items-center gap-2">
                <ChefHat size={13} /> Restaurant service
              </p>
              <label className="flex items-center gap-2 text-xs cursor-pointer">
                <input type="checkbox" checked={!!storeSettings.restaurant_mode}
                  onChange={e => setStoreSettings({ ...storeSettings, restaurant_mode: e.target.checked })}
                  data-testid="restaurant-mode-checkbox" />
                This store serves food — show tables and open tabs at the till
              </label>
              <p className="text-[10px] text-muted-foreground">
                Individual dishes can also be marked "kitchen item" on the product, so a shop
                that sells one hot item still sends that item to a cook.
              </p>
              {!!storeSettings.restaurant_mode && (
                <div className="space-y-1">
                  <Label className="text-xs">Tables in the room</Label>
                  <Input value={storeSettings.restaurant_tables || ''}
                    onChange={e => setStoreSettings({ ...storeSettings, restaurant_tables: e.target.value })}
                    placeholder="1, 2, 3, 4, 5, 6, Terrace, Bar"
                    data-testid="restaurant-tables-input" />
                  <p className="text-[10px] text-muted-foreground">
                    Separated by commas. These show as the room plan at the till, empty ones included.
                  </p>
                </div>
              )}
            </div>
            )}

            {/* SCREENS — the kitchen board and the customer-facing display */}
            <ScreensSettings locationId={storeSettingsLoc}
                             canManage={storeSettings.can_manage_restaurant !== false} />

            {/* PERIPHERALS — auto-print receipts on sale completion, badge size when issuing kiosk badges. */}
            <div className="p-3 rounded-lg border border-blue-200 dark:border-blue-900/40 bg-blue-50/40 dark:bg-blue-950/20 space-y-2" data-testid="peripheral-settings-block">
              <p className="text-xs font-semibold flex items-center gap-2">🖨️ Peripherals (auto-print + auto-badge)</p>
              <label className="flex items-center gap-2 text-xs cursor-pointer">
                <input type="checkbox" checked={!!storeSettings.auto_print_receipt} onChange={e => setStoreSettings({...storeSettings, auto_print_receipt: e.target.checked})} data-testid="auto-print-receipt-checkbox" />
                Auto-print receipt the moment a POS sale completes
              </label>
              <label className="flex items-center gap-2 text-xs cursor-pointer">
                <input type="checkbox" checked={!!storeSettings.auto_issue_badge} onChange={e => setStoreSettings({...storeSettings, auto_issue_badge: e.target.checked})} data-testid="auto-issue-badge-checkbox" />
                Auto-issue + print kiosk / check-in badges for visitors without one
              </label>
              <div className="grid grid-cols-2 gap-2">
                <div className="space-y-1">
                  <Label className="text-[10px] uppercase">Badge label size</Label>
                  <Select value={storeSettings.badge_label_size || 'business_card'} onValueChange={v => setStoreSettings({...storeSettings, badge_label_size: v})}>
                    <SelectTrigger data-testid="badge-label-size-select" className="h-8"><SelectValue /></SelectTrigger>
                    <SelectContent>
                      <SelectItem value="business_card">Business card (85×54mm)</SelectItem>
                      <SelectItem value="lanyard">Lanyard (54×86mm portrait)</SelectItem>
                      <SelectItem value="adhesive_label">Adhesive label (62×29mm)</SelectItem>
                      <SelectItem value="A6">A6 paper</SelectItem>
                    </SelectContent>
                  </Select>
                </div>
                <div className="space-y-1">
                  <Label className="text-[10px] uppercase">Receipt printer</Label>
                  <Button
                    type="button" variant="outline" size="sm"
                    className="h-8 w-full text-xs gap-1.5 justify-start"
                    onClick={() => setShowTillPrinter(true)}
                    data-testid="store-settings-printer-btn"
                  >
                    <span className={`w-1.5 h-1.5 rounded-full ${tillPrinterReady ? 'bg-green-500' : 'bg-muted-foreground'}`} />
                    {tillPrinterReady ? 'Printing straight to the roll' : 'Set up this till\u2019s printer'}
                  </Button>
                </div>
              </div>
              <p className="text-[10px] text-muted-foreground italic">
                The printer is set per till, on the computer itself — a till with one set up prints with
                no dialog at all; anywhere else the usual Print window opens.
              </p>
            </div>
            <div className="space-y-2">
              <Label>API Integrations (JSON)</Label>
              <Textarea rows={3} placeholder='[{"name": "MoMo API", "url": "https://...", "key": "..."}]'
                value={JSON.stringify(storeSettings.api_integrations || [], null, 2)}
                onChange={e => { try { setStoreSettings({...storeSettings, api_integrations: JSON.parse(e.target.value)}); } catch (e) { console.warn(e.message || e); } }}
              />
              <p className="text-xs text-muted-foreground">External payment API configurations for this location</p>
            </div>
            <div className="flex gap-3 pt-2">
              <Button type="button" variant="outline" className="flex-1" onClick={() => setShowStoreSettings(false)}>Cancel</Button>
              <Button className="flex-1" onClick={saveStoreSettings} disabled={savingStore} data-testid="save-store-settings-btn">{savingStore ? 'Saving...' : 'Save Settings'}</Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      {/* Import/Export Modal */}
      <Dialog open={showImportExport} onOpenChange={setShowImportExport}>
        <DialogContent className="max-w-md max-h-[85vh] overflow-y-auto">
          <DialogHeader><DialogTitle>Sales Import / Export</DialogTitle></DialogHeader>
          <div className="space-y-4 mt-2">
            <div className="space-y-2">
              <Button className="w-full gap-2" variant="outline" onClick={handleExport} data-testid="export-sales-btn">
                <Download size={14} /> Export Sales (JSON)
              </Button>
              <p className="text-xs text-muted-foreground">Downloads all sales{locationFilter !== 'all' ? ` for ${locName(locationFilter)}` : ''} as JSON</p>
            </div>
            <div className="border-t border-border pt-4 space-y-2">
              <Label>Import Sales Data (JSON)</Label>
              <Textarea rows={5} placeholder='[{"items": [...], "total": 50000, "customer_name": "John", "payment_method": "cash"}]'
                value={importData} onChange={e => setImportData(e.target.value)} data-testid="import-sales-input" />
              <Button className="w-full gap-2" onClick={handleImport} disabled={importingData || !importData.trim()} data-testid="import-sales-btn">
                <Upload size={14} /> {importingData ? 'Importing...' : 'Import Sales'}
              </Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      {/* Variant Barcode Print Dialog (single product) */}
      <VariantBarcodePrint
        open={!!barcodePrintProduct}
        onOpenChange={(open) => { if (!open) setBarcodePrintProduct(null); }}
        product={barcodePrintProduct}
        currency={barcodePrintProduct?.currency || 'UGX'}
        onProductUpdated={async () => {
          // Pull the freshly-regenerated barcodes back into state so the in-dialog
          // preview & next print reflect the new barcodes immediately.
          try {
            const r = await productsApi.list();
            setProducts(r.data || []);
            const id = barcodePrintProduct?.id;
            const fresh = (r.data || []).find(p => p.id === id);
            if (fresh) setBarcodePrintProduct(fresh);
          } catch { /* ignore */ }
        }}
      />

      {/* Bulk Barcode Print Dialog — every variant across selected products */}
      <VariantBarcodePrint
        open={!!bulkBarcodeProducts && bulkBarcodeProducts.length > 0}
        onOpenChange={(open) => { if (!open) setBulkBarcodeProducts(null); }}
        products={bulkBarcodeProducts || []}
        currency={bulkBarcodeProducts?.[0]?.currency || 'UGX'}
      />

      {/* POS Barcode Scan Dialog */}
      <BarcodeScanDialog
        open={scanOpen}
        onOpenChange={setScanOpen}
        onScan={handleBarcodeScan}
        title="Scan product barcode"
      />

      {/* DEVICE DIAGNOSTICS — full hardware/runtime overview */}
      <DeviceDiagnosticsDialog open={showDiagnostics} onClose={() => setShowDiagnostics(false)} />
      {/* Change Calculator (cash sales) */}
      <ChangeCalculator
        open={changeOpen}
        onOpenChange={setChangeOpen}
        total={cartTotals.total}
        currency={activeCurrency2 || activeCurrency}
        onAccept={(cashInfo) => actuallyCheckout(cashInfo)}
      />

      {/* Open Shift Dialog */}
      <Dialog open={openShiftDlg} onOpenChange={setOpenShiftDlg}>
        <DialogContent className="max-w-sm">
          <DialogHeader><DialogTitle>Open Shift</DialogTitle></DialogHeader>
          <div className="space-y-3">
            <p className="text-xs text-muted-foreground">Count the cash in the drawer right now and enter the starting amount. This becomes your shift's "opening cash".</p>
            <div className="space-y-1">
              <Label className="text-xs">Opening cash ({activeCurrency2 || 'UGX'})</Label>
              <Input type="number" min={0} value={shiftForm.opening_cash} onChange={e => setShiftForm({...shiftForm, opening_cash: e.target.value})} className="h-12 text-xl text-center" autoFocus data-testid="open-shift-cash" />
            </div>
            <div className="space-y-1">
              <Label className="text-xs">Notes (optional)</Label>
              <Input value={shiftForm.notes} onChange={e => setShiftForm({...shiftForm, notes: e.target.value})} placeholder="e.g. morning shift" />
            </div>
            <div className="flex gap-2 pt-1">
              <Button variant="outline" className="flex-1" onClick={() => setOpenShiftDlg(false)}>Cancel</Button>
              <Button className="flex-1" data-testid="open-shift-save" disabled={!shiftForm.opening_cash} onClick={async () => {
                try {
                  const res = await shiftsApi.open({ opening_cash: parseFloat(shiftForm.opening_cash), location_id: saleLocationId, currency: activeCurrency2 || 'UGX', notes: shiftForm.notes });
                  setCurrentShift(res.data);
                  toast.success('Shift opened');
                  setOpenShiftDlg(false);
                } catch (e) { toast.error(e.response?.data?.detail || 'Failed'); }
              }}>Open Shift</Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      {/* Close Shift Dialog */}
      <Dialog open={closeShiftDlg} onOpenChange={(o) => { if (!o) { setCloseShiftDlg(false); setShiftResult(null); } }}>
        <DialogContent className="max-w-md">
          <DialogHeader><DialogTitle>{shiftResult ? 'Shift Closed' : 'Close Shift'}</DialogTitle></DialogHeader>
          {!shiftResult ? (
            <div className="space-y-3">
              <p className="text-xs text-muted-foreground">Count the cash in the drawer NOW and enter the closing total. We'll compare to expected cash + report any variance.</p>
              <div className="space-y-1">
                <Label className="text-xs">Closing cash ({currentShift?.currency || activeCurrency2 || 'UGX'})</Label>
                <Input type="number" min={0} value={shiftForm.closing_cash} onChange={e => setShiftForm({...shiftForm, closing_cash: e.target.value})} className="h-12 text-xl text-center" autoFocus data-testid="close-shift-cash" />
              </div>
              <div className="space-y-1">
                <Label className="text-xs">Variance notes (optional)</Label>
                <Input value={shiftForm.notes} onChange={e => setShiftForm({...shiftForm, notes: e.target.value})} placeholder="e.g. customer overpaid, kept tip" />
              </div>
              <div className="flex gap-2 pt-1">
                <Button variant="outline" className="flex-1" onClick={() => setCloseShiftDlg(false)}>Cancel</Button>
                <Button className="flex-1" data-testid="close-shift-save" disabled={!shiftForm.closing_cash || !currentShift} onClick={async () => {
                  try {
                    const res = await shiftsApi.close(currentShift.id, { closing_cash: parseFloat(shiftForm.closing_cash), variance_notes: shiftForm.notes });
                    setShiftResult(res.data);
                  } catch (e) { toast.error(e.response?.data?.detail || 'Failed'); }
                }}>Close Shift</Button>
              </div>
            </div>
          ) : (
            <div className="space-y-3" data-testid="shift-variance-report">
              <div className="space-y-1.5 text-sm bg-muted/30 rounded-lg p-3">
                <div className="flex justify-between"><span className="text-muted-foreground">Opening cash</span><span>{shiftResult.opening_cash?.toLocaleString()}</span></div>
                <div className="flex justify-between"><span className="text-muted-foreground">+ Cash sales ({shiftResult.cash_sales_count})</span><span>+{shiftResult.cash_sales_total?.toLocaleString()}</span></div>
                <div className="flex justify-between"><span className="text-muted-foreground">− Cash drops</span><span>-{shiftResult.cash_drops_total?.toLocaleString()}</span></div>
                <div className="flex justify-between border-t pt-1.5 font-semibold"><span>Expected cash</span><span>{shiftResult.expected_cash?.toLocaleString()}</span></div>
                <div className="flex justify-between"><span>Counted cash</span><span>{shiftResult.closing_cash?.toLocaleString()}</span></div>
                <div className={`flex justify-between border-t pt-1.5 font-bold text-base ${Math.abs(shiftResult.variance) < 1 ? 'text-green-700' : shiftResult.variance > 0 ? 'text-amber-700' : 'text-red-700'}`}>
                  <span>Variance</span>
                  <span>{shiftResult.variance > 0 ? '+' : ''}{shiftResult.variance?.toLocaleString()}</span>
                </div>
              </div>
              <p className="text-[11px] text-muted-foreground">{Math.abs(shiftResult.variance) < 1 ? '✓ Balanced — no discrepancy' : shiftResult.variance > 0 ? '↑ Over: drawer has more than expected' : '↓ Short: missing cash'}</p>
              <Button className="w-full" onClick={() => { setCurrentShift(null); setShiftResult(null); setCloseShiftDlg(false); }}>Done</Button>
            </div>
          )}
        </DialogContent>
      </Dialog>

      {/* Cash Drop dialog */}
      <Dialog open={cashDropOpen} onOpenChange={setCashDropOpen}>
        <DialogContent className="max-w-md">
          <DialogHeader><DialogTitle>Drop Cash to Safe / Bank</DialogTitle></DialogHeader>
          <div className="space-y-3">
            <p className="text-xs text-muted-foreground">Records a transfer of cash out of this POS drawer (e.g. to the safe, the bank, or a finance account).</p>
            <div className="space-y-1">
              <Label className="text-xs">Amount</Label>
              <Input type="number" min={0} value={cashDropForm.amount} onChange={e => setCashDropForm({...cashDropForm, amount: e.target.value})} className="h-12 text-xl text-center" data-testid="cash-drop-amount" />
            </div>
            <div className="space-y-1">
              <Label className="text-xs">Destination</Label>
              <Select value={cashDropForm.destination} onValueChange={v => setCashDropForm({...cashDropForm, destination: v})}>
                <SelectTrigger data-testid="cash-drop-destination"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="safe">On-site Safe</SelectItem>
                  <SelectItem value="bank">Bank Deposit</SelectItem>
                  <SelectItem value="finance">Central Finance Account</SelectItem>
                  <SelectItem value="other">Other</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1">
              <Label className="text-xs">Notes (optional)</Label>
              <Input placeholder="e.g. Slip #1234, deposited Mon 9am" value={cashDropForm.notes} onChange={e => setCashDropForm({...cashDropForm, notes: e.target.value})} />
            </div>
            <div className="flex gap-2 pt-1">
              <Button variant="outline" className="flex-1" onClick={() => setCashDropOpen(false)}>Cancel</Button>
              <Button className="flex-1" data-testid="cash-drop-save" disabled={!cashDropForm.amount} onClick={async () => {
                try {
                  await cashDropsApi.create({
                    amount: parseFloat(cashDropForm.amount),
                    currency: activeCurrency2 || activeCurrency,
                    location_id: saleLocationId,
                    destination: cashDropForm.destination,
                    notes: cashDropForm.notes,
                  });
                  toast.success(`Recorded cash drop: ${activeCurrency2} ${cashDropForm.amount}`);
                  setCashDropOpen(false);
                  setCashDropForm({ amount: '', destination: 'safe', destination_account_id: '', notes: '' });
                } catch (e) { toast.error(e.response?.data?.detail || 'Failed'); }
              }}>Record</Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>
      <VariantPickerDialog
        product={variantPickerProduct}
        open={!!variantPickerProduct}
        onOpenChange={(o) => { if (!o) setVariantPickerProduct(null); }}
        onPick={(variant) => addToCart(variantPickerProduct, variant)}
        currency={variantPickerProduct?.currency || activeCurrency}
      />

      {/* Edit Completed Sale (admin/director) */}
      <Dialog open={!!editingSale} onOpenChange={(o) => { if (!o) setEditingSale(null); }}>
        <DialogContent className="max-w-md">
          <DialogHeader><DialogTitle>Edit Sale {editingSale?.receipt_number || editingSale?.id}</DialogTitle></DialogHeader>
          <div className="space-y-3">
            <p className="text-xs text-muted-foreground">Director / admin only — edits are audit-logged.</p>
            <div className="space-y-1.5">
              <Label className="text-xs">Salesperson / Cashier</Label>
              <Input value={editSaleForm.cashier} onChange={e => setEditSaleForm({ ...editSaleForm, cashier: e.target.value })} data-testid="edit-sale-cashier" />
            </div>
            <div className="space-y-1.5">
              <Label className="text-xs">Sale Location / Store</Label>
              <Select value={editSaleForm.location_id || ''} onValueChange={v => setEditSaleForm({ ...editSaleForm, location_id: v })}>
                <SelectTrigger data-testid="edit-sale-location"><SelectValue placeholder="Select store" /></SelectTrigger>
                <SelectContent>
                  {locations.filter(l => l.marketplace_enabled !== false).map(l => <SelectItem key={l.id} value={l.id}>{l.name}{l.country ? ` (${l.country})` : ''}</SelectItem>)}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1.5">
              <Label className="text-xs">Customer Name</Label>
              <Input value={editSaleForm.customer_name} onChange={e => setEditSaleForm({ ...editSaleForm, customer_name: e.target.value })} />
            </div>
            <div className="flex gap-2 pt-2">
              <Button variant="outline" className="flex-1" onClick={() => setEditingSale(null)}>Cancel</Button>
              <Button className="flex-1" data-testid="edit-sale-save" onClick={async () => {
                try {
                  const res = await salesApi.update(editingSale.id, editSaleForm);
                  setSales(prev => prev.map(s => s.id === editingSale.id ? res.data : s));
                  toast.success('Sale updated');
                  setEditingSale(null);
                } catch (e) { toast.error(e.response?.data?.detail || 'Failed'); }
              }}>Save Changes</Button>
            </div>
          </div>
        </DialogContent>
      </Dialog>

      {/* Parked Sales Dialog */}
      <Dialog open={showDrafts} onOpenChange={setShowDrafts}>
        <DialogContent className="max-w-md max-h-[85vh] overflow-y-auto">
          <DialogHeader><DialogTitle>Parked Sales</DialogTitle></DialogHeader>
          {drafts.length === 0 ? (
            <p className="text-sm text-muted-foreground text-center py-8">No parked sales</p>
          ) : (
            <div className="space-y-2">
              {drafts.map(d => (
                <div key={d.id} className="flex items-center justify-between p-3 rounded-lg border border-border" data-testid={`draft-${d.id}`}>
                  <div className="flex-1 min-w-0">
                    <p className="text-sm font-medium">{d.customer_name || 'Walk-in'}</p>
                    <p className="text-xs text-muted-foreground">{(d.items || []).length} items · {fmt(d.total, activeCurrency)} · by {d.parked_by_name || 'Unknown'}</p>
                    <p className="text-[10px] text-muted-foreground">{new Date(d.created_at).toLocaleString()}</p>
                  </div>
                  <div className="flex gap-1">
                    <Button size="sm" variant="outline" className="h-7 text-xs" onClick={() => reopenDraft(d)} data-testid={`reopen-draft-${d.id}`}>Reopen</Button>
                    <Button size="sm" variant="ghost" className="h-7 text-destructive" onClick={() => discardDraft(d.id)}><Trash2 size={13} /></Button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </DialogContent>
      </Dialog>

      {/* Customer Profile Drawer with Receipt History */}
      <Dialog open={!!customerProfile} onOpenChange={(open) => { if (!open) setCustomerProfile(null); }}>
        <DialogContent className="max-w-2xl max-h-[90vh] overflow-y-auto" data-testid="customer-profile-dialog">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">{customerProfile?.name}</DialogTitle>
            <DialogDescription className="sr-only">Customer profile with receipt history and activity trail.</DialogDescription>
          </DialogHeader>
          {customerProfile && (
            <div className="space-y-4">
              <div className="grid grid-cols-3 gap-3">
                <div className="bg-primary/5 rounded-lg p-3 text-center">
                  <p className="text-xs text-muted-foreground">Total Spent</p>
                  <p className="text-lg font-bold text-primary">{fmt(customerProfile.total_spent, activeCurrency)}</p>
                </div>
                <div className="bg-secondary/40 rounded-lg p-3 text-center">
                  <p className="text-xs text-muted-foreground">Transactions</p>
                  <p className="text-lg font-bold">{customerProfile.transactions}</p>
                </div>
                <div className="bg-secondary/40 rounded-lg p-3 text-center">
                  <p className="text-xs text-muted-foreground">Last Visit</p>
                  <p className="text-sm font-bold">{customerProfile.last_purchase?.slice(0, 10) || '—'}</p>
                </div>
              </div>
              {customerProfile.phone && (
                <p className="text-xs text-muted-foreground">📞 {customerProfile.phone}</p>
              )}
              <div>
                <p className="text-sm font-semibold mb-2">Receipt History</p>
                <div className="space-y-2 max-h-96 overflow-y-auto">
                  {customerProfile.receipts.sort((a, b) => (b.date || '').localeCompare(a.date || '')).map((r, i) => (
                    <div key={r.receipt_number || i} className="flex items-center justify-between p-2.5 rounded-lg border border-border hover:bg-accent/30" data-testid={`customer-receipt-${i}`}>
                      <div className="min-w-0 flex-1">
                        <p className="text-xs font-mono font-medium">{r.receipt_number}</p>
                        <p className="text-[10px] text-muted-foreground">
                          {r.date?.slice(0, 16).replace('T', ' ')} · {r.cashier} · {r.items_count} item{r.items_count === 1 ? '' : 's'} · <span className="capitalize">{r.payment_method}</span>
                          {r.payment_status === 'pending' && <span className="ml-1 text-amber-600 font-semibold">· UNPAID</span>}
                        </p>
                      </div>
                      <div className="flex items-center gap-2">
                        <span className="text-sm font-semibold text-primary">{fmt(r.total, activeCurrency)}</span>
                        <Button size="sm" variant="ghost" className="h-7 px-2 text-xs" onClick={() => { window.open(`/receipt/${encodeURIComponent(r.receipt_number)}`, '_blank'); }} title="View receipt">
                          View
                        </Button>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
              {customerProfile.id && (
                <div className="pt-2 border-t">
                  <ActivityFeed subjectKind="customer" subjectId={customerProfile.id} showAddNote={true} showDownload={true} />
                </div>
              )}
            </div>
          )}
        </DialogContent>
      </Dialog>

      {/* Pick Registered Customer (Pricelist) Dialog */}
      <Dialog open={showPickCustomer} onOpenChange={(o) => { setShowPickCustomer(o); if (!o) { setPickCustQuery(''); setPickCustResults([]); } }}>
        <DialogContent className="max-w-md">
          <DialogHeader><DialogTitle>Pick Registered Customer</DialogTitle></DialogHeader>
          <div className="space-y-3 mt-2">
            <p className="text-xs text-muted-foreground">Pick a registered customer to apply their pricelist & track loyalty.</p>
            <Input
              placeholder="Search by name, phone, or email..."
              value={pickCustQuery}
              autoFocus
              data-testid="pos-pick-customer-search"
              onChange={async e => {
                const q = e.target.value;
                setPickCustQuery(q);
                if (q.trim().length < 2) { setPickCustResults([]); return; }
                try {
                  const r = await api.get('/customers', { params: { search: q } });
                  setPickCustResults((r.data || []).slice(0, 12));
                } catch { /* ignore */ }
              }}
            />
            <div className="max-h-72 overflow-y-auto space-y-1">
              {pickCustResults.length === 0 ? (
                <p className="text-xs text-muted-foreground text-center py-4">{pickCustQuery.length < 2 ? 'Start typing to search...' : 'No matches'}</p>
              ) : pickCustResults.map(c => (
                <button
                  key={c.id}
                  type="button"
                  data-testid={`pos-pick-customer-${c.id}`}
                  className="w-full text-left p-2 rounded-md border border-border hover:border-primary hover:bg-muted/50 transition"
                  onClick={async () => {
                    setSelectedCustomerId(c.id);
                    setCustomerName(c.name || 'Customer');
                    // Try to resolve their pricelist (resolve against a dummy product to detect blanket discount)
                    try {
                      const plList = await api.get('/pricelists');
                      const pl = (plList.data || []).find(p => (p.customer_ids || []).includes(c.id) || p.customer_id === c.id);
                      if (pl && (pl.discount_pct || (pl.product_prices || []).length)) {
                        setActivePricelist({ id: pl.id, name: pl.name, discount_pct: pl.discount_pct });
                        toast.success(`Pricelist: ${pl.name}${pl.discount_pct ? ` (-${pl.discount_pct}%)` : ''}`);
                      } else {
                        setActivePricelist(null);
                      }
                    } catch { /* ignore */ }
                    setShowPickCustomer(false);
                    setPickCustQuery(''); setPickCustResults([]);
                  }}
                >
                  <p className="text-sm font-medium">{c.name}</p>
                  <p className="text-[10px] text-muted-foreground">
                    {c.phone || ''} {c.email ? ` · ${c.email}` : ''}
                  </p>
                </button>
              ))}
            </div>
          </div>
        </DialogContent>
      </Dialog>
      <ConfirmDialog />
    </div>
  );
}

// ============== PERIPHERAL DIAGNOSTICS ==============
function PeripheralDiagnostics() {
  const [open, setOpen] = useState(false);
  const info = describePeripheralSupport();
  const totalSupported = info.supported.length;
  return (
    <>
      <Button
        variant="outline"
        size="sm"
        className="h-8 text-xs gap-1"
        onClick={() => setOpen(true)}
        data-testid="peripheral-diagnostics-btn"
        title="Show which POS peripherals work in this browser"
      >
        <span className={`w-1.5 h-1.5 rounded-full ${totalSupported >= 3 ? 'bg-emerald-500' : 'bg-amber-500'}`} />
        Peripherals ({totalSupported})
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-w-md" data-testid="peripheral-diagnostics-dialog">
          <DialogHeader>
            <DialogTitle>Peripheral Support</DialogTitle>
          </DialogHeader>
          <div className="space-y-3 mt-2 text-xs">
            <p className="text-muted-foreground">What works on this browser ({info.isMobile ? (info.isAndroid ? 'Android' : 'iOS / mobile') : 'desktop'})</p>
            <div>
              <p className="font-semibold text-emerald-700 uppercase text-[10px] mb-1">✓ Supported ({info.supported.length})</p>
              <ul className="space-y-1">
                {info.supported.map((s, i) => <li key={i} className="flex items-start gap-1.5"><span className="text-emerald-600 mt-0.5">●</span><span>{s}</span></li>)}
              </ul>
            </div>
            {info.unsupported.length > 0 && (
              <div>
                <p className="font-semibold text-muted-foreground uppercase text-[10px] mb-1">✗ Not in this browser</p>
                <ul className="space-y-1">
                  {info.unsupported.map((s, i) => <li key={i} className="flex items-start gap-1.5 text-muted-foreground"><span className="mt-0.5">○</span><span>{s}</span></li>)}
                </ul>
              </div>
            )}
            <div className="text-[10px] text-muted-foreground border-t pt-2">
              <strong>Tip:</strong> USB barcode scanners that emulate keyboards work in EVERY browser — just plug them in and scan; the POS auto-captures rapid keystrokes ending in Enter, regardless of operating system.
            </div>
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
}
