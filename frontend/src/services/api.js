import axios from 'axios';
import { secureStorage } from './secureStorage';
import { getOrgSlug } from '../orgRoute';

const BACKEND_URL = process.env.REACT_APP_BACKEND_URL;
const api = axios.create({ baseURL: `${BACKEND_URL}/api` });

api.interceptors.request.use(config => {
  const token = secureStorage.getToken();
  if (token) config.headers.Authorization = `Bearer ${token}`;
  // Which organisation's address the visitor is on. The server needs this
  // before anyone has signed in — the shop, booking links, the sign-in screen
  // and its branding all belong to one organisation.
  const slug = getOrgSlug();
  if (slug) config.headers['X-Org-Slug'] = slug;
  return config;
});

// Handle 401 — but skip the auto-redirect for endpoints where a 401 is the
// EXPECTED response to bad credentials (login attempts, kiosk PIN, kiosk unlock).
// Otherwise a wrong PIN at the kiosk would kick the user back to the main
// login page instead of letting them re-try on the kiosk lock screen.
const LOGIN_PATHS_SKIP_REDIRECT = [
  '/auth/login',
  '/auth/pin-login',
  '/auth/pin-verify',
  '/auth/pos-login',
  '/auth/sales-portal-login',
  '/auth/2fa/verify',
  '/auth/password-reset',
  '/auth/forgot-password',
  '/auth/google-session',  // iter396 — invalid/expired Google session; AuthCallback shows the reason
  '/webauthn/authenticate/',  // iter396 — failed passkey assertion; LoginPage toasts the reason
  '/kiosk/unlock',
  '/kiosk/pin-checkin',  // public kiosk lookup — 401 here means bad PIN, NOT session expiry
  '/security/checkpoint/pair',  // bad pairing PIN — handled on the lock screen
  '/security/checkpoint/',  // device-scoped sessions use X-Checkpoint-Session, not Bearer
  '/public/shipments/',  // PIN-gated donor pages — 401 means bad PIN or expired edit token, never main-app session
];
api.interceptors.response.use(
  res => res,
  err => {
    if (err.response?.status === 401) {
      const url = (err.config?.url || '').toLowerCase();
      const isLoginPath = LOGIN_PATHS_SKIP_REDIRECT.some(p => url.includes(p));
      if (!isLoginPath) {
        secureStorage.removeToken();
        secureStorage.removeUser();
        window.location.href = `/${getOrgSlug()}/login`;
      }
    }
    return Promise.reject(err);
  }
);

export default api;

// ---- AUTH ----
export const authApi = {
  login: (identifier, password, totp_code, organization) => api.post('/auth/login', { identifier, password, totp_code, organization }),
  register: (data) => api.post('/auth/register', data),
  visitorRegister: (data) => api.post('/auth/visitor-register', data),
  me: () => api.get('/auth/me'),
  logout: () => api.post('/auth/logout'),
  forgotPassword: (email) => api.post('/auth/forgot-password', { email }),
  resetPassword: (token, new_password) => api.post('/auth/reset-password', { token, new_password }),
  // Session management
  sessions: () => api.get('/auth/sessions'),
  revokeSession: (jti) => api.delete(`/auth/sessions/${jti}`),
  revokeOtherSessions: () => api.post('/auth/sessions/revoke-others'),
  // PIN-based cashier / kiosk login
  pinLogin: (pin, store_id) => api.post('/auth/pin-login', { pin, store_id }),
  pinVerify: (pin, store_id) => api.post('/auth/pin-verify', { pin, store_id }),
};

// ---- MEMBERS ----
export const membersApi = {
  list: (params) => api.get('/members', { params }),
  get: (id) => api.get(`/members/${id}`),
  create: (data) => api.post('/members', data),
  update: (id, data) => api.put(`/members/${id}`, data),
  delete: (id) => api.delete(`/members/${id}`),
  documents: (id) => api.get(`/members/${id}/documents`),
  latestIdScan: (id) => api.get(`/members/${id}/documents/id-scan`),
  uploadDocument: (id, formData) => api.post(`/members/${id}/documents`, formData, { headers: { 'Content-Type': 'multipart/form-data' } }),
  // iter319: these three pointed at routes that don't exist (leftovers of the
  // iter246 finance/router reset), so download, archive and bulk export had
  // been silently failing. Repointed to the live endpoints.
  downloadDocument: (docId) => api.get(`/documents/${docId}/file`, { responseType: 'blob' }),
  archiveDocument: (docId) => api.delete(`/documents/${docId}`),
  bulkExport: (ids) => api.post('/admin/members/bulk-export', { ids }),
};

// ---- EVENTS ----
export const eventsApi = {
  list: (params) => api.get('/events', { params }),
  get: (id) => api.get(`/events/${id}`),
  create: (data, opts = {}) => api.post('/events', data, { params: opts.force ? { force: true } : undefined }),
  update: (id, data, opts = {}) => api.put(`/events/${id}`, data, { params: { ...(opts.force ? { force: true } : {}), ...(opts.scope ? { scope: opts.scope } : {}) } }),
  delete: (id, opts = {}) => api.delete(`/events/${id}`, { params: opts.scope ? { scope: opts.scope } : undefined }),
  share: (id, userIds) => api.put(`/events/${id}/share`, { user_ids: userIds }),
  duplicate: (id) => api.post(`/events/${id}/duplicate`),
  types: () => api.get('/event-types'),
  createType: (data) => api.post('/event-types', data),
  updateType: (id, data) => api.put(`/event-types/${id}`, data),
  deleteType: (id) => api.delete(`/event-types/${id}`),
  exportIcal: () => api.get('/events/export/ical', { responseType: 'blob' }),
  importIcal: (data) => api.post('/events/import/ical', data),
  bulkUpdate: (ids, updates) => api.put('/events/bulk-update', { ids, updates }),
  bulkDelete: (ids) => api.post('/events/bulk-delete', { ids }),
  bulkExport: (ids) => api.post('/events/bulk-export', { ids }),
};

// ---- TASKS ----
export const tasksApi = {
  list: (params) => api.get('/tasks', { params }),
  create: (data) => api.post('/tasks', data),
  update: (id, data) => api.put(`/tasks/${id}`, data),
  delete: (id) => api.delete(`/tasks/${id}`),
  importTrello: (data) => api.post('/tasks/import-trello', data),
  bulkUpdate: (ids, updates) => api.put('/tasks/bulk-update', { ids, updates }),
  bulkDelete: (ids) => api.post('/tasks/bulk-delete', { ids }),
  bulkArchive: (ids, archive) => api.post('/tasks/bulk-archive', { ids, archive }),
  snooze: (id, data) => api.post(`/tasks/${id}/snooze`, data || { days: 7 }),
  clearSnooze: (id) => api.post(`/tasks/${id}/snooze`, { clear: true }),
};

// ---- CHECK-INS ----
export const checkinsApi = {
  list: (params) => api.get('/checkins', { params }),
  create: (data) => api.post('/checkins', data),
  stats: () => api.get('/checkins/stats'),
  pinCheckin: (data) => api.post('/checkins/pin', data),
  checkout: (id) => api.post(`/checkins/${id}/checkout`),
  parentLookup: (data) => api.post('/checkins/parent-lookup', data),
  qrScan: (data) => api.post('/checkins/qr-scan', data),
};

// ---- VENUES ----
export const venuesApi = {
  list: (params) => api.get('/venues', { params }),
  create: (data) => api.post('/venues', data),
  update: (id, data) => api.put(`/venues/${id}`, data),
  delete: (id) => api.delete(`/venues/${id}`),
  availability: (id, params) => api.get(`/venues/${id}/availability`, { params }),
};

export const groupTypesApi = {
  list: () => api.get('/group-types'),
  create: (data) => api.post('/group-types', data),
  delete: (id) => api.delete(`/group-types/${id}`),
};

// ---- DASHBOARD ----
export const dashboardApi = {
  stats: (params) => api.get('/dashboard/stats', { params }),
  actionItems: (params) => api.get('/dashboard/action-items', { params }),
};

// ---- PUBLIC ----
export const publicApi = {
  events: (params) => api.get('/public/events', { params }),
  venues: (params) => api.get('/public/venues', { params }),
  resources: (params) => api.get('/public/resources', { params }),
  products: (params) => api.get('/public/products', { params }),
  createOrder: (data) => api.post('/public/orders', data),
  bookEvent: (data) => api.post('/public/bookings/event', data),
  bookSpace: (data) => api.post('/public/bookings/space', data),
  bookResource: (data) => api.post('/public/bookings/resource', data),
  checkStatus: (params) => api.get('/public/bookings/status', { params }),
};

// ---- SECURITY CHECKPOINT ----
// Two-API surfaces: admin (Bearer auth) and device (X-Checkpoint-Session header).
const _sess = () => {
  try { return localStorage.getItem('checkpoint_session') || ''; } catch { return ''; }
};
const _sessHeaders = () => ({ 'X-Checkpoint-Session': _sess() });
export const securityCheckpointApi = {
  // Admin / Director
  list: () => api.get('/security/checkpoints'),
  create: (data) => api.post('/security/checkpoints', data),
  update: (id, data) => api.put(`/security/checkpoints/${id}`, data),
  remove: (id) => api.delete(`/security/checkpoints/${id}`),
  rotatePin: (id) => api.post(`/security/checkpoints/${id}/rotate-pin`),
  events: (id, limit = 200) => api.get(`/security/checkpoints/${id}/events`, { params: { limit } }),
  oneTime: (id) => api.get(`/security/checkpoints/${id}/one-time`),
  // Device pairing (no auth)
  pair: (data) => api.post('/security/checkpoint/pair', data),
  unpair: () => api.post('/security/checkpoint/unpair', null, { headers: _sessHeaders() }),
  // Device session calls
  scan: (data) => api.post('/security/checkpoint/scan', data, { headers: _sessHeaders() }),
  state: () => api.get('/security/checkpoint/state', { headers: _sessHeaders() }),
  finish: () => api.post('/security/checkpoint/finish', {}, { headers: _sessHeaders() }),
  scanReceipt: (data) => api.post('/security/checkpoint/scan/receipt', data, { headers: _sessHeaders() }),
  grantOneTime: (formData) => api.post('/security/checkpoint/grant-one-time', formData, {
    headers: { ..._sessHeaders(), 'Content-Type': 'multipart/form-data' },
  }),
  ocrId: (formData) => api.post('/security/checkpoint/ocr-id', formData, {
    headers: { ..._sessHeaders(), 'Content-Type': 'multipart/form-data' },
  }),
  receiptOverride: (data) => api.post('/security/checkpoint/receipt-override', data, { headers: _sessHeaders() }),
  dashboardSnapshot: () => api.get('/security/dashboard/checkpoints'),
  visitorLog: (date, includeResidents = false) => api.get('/security/checkpoint/visitor-log', { params: { date, include_residents: includeResidents }, headers: _sessHeaders() }),
  visitorLogAdmin: (cpId, date, includeResidents = false) => api.get(`/security/checkpoints/${cpId}/visitor-log`, { params: { date, include_residents: includeResidents } }),
  residentsLog: (date) => api.get('/security/checkpoint/residents-log', { params: { date }, headers: _sessHeaders() }),
  residentsLogAdmin: (cpId, date) => api.get(`/security/checkpoints/${cpId}/residents-log`, { params: { date } }),
  lookup: (q) => api.post('/security/checkpoint/lookup', { q }, { headers: _sessHeaders() }),
  checkInBatch: (members) => api.post('/security/checkpoint/check-in-batch', { members }, { headers: _sessHeaders() }),
  openOneTime: () => api.get('/security/checkpoint/one-time/open', { headers: _sessHeaders() }),
  returnId: (grantId) => api.post(`/security/checkpoint/one-time/${grantId}/return-id`, null, { headers: _sessHeaders() }),
};

// ---- Security contractor companies (external firms whose personnel man the checkpoint) ----
export const securityCompaniesApi = {
  list: () => api.get('/security-companies'),
  create: (data) => api.post('/security-companies', data),
  update: (id, data) => api.put(`/security-companies/${id}`, data),
  remove: (id) => api.delete(`/security-companies/${id}`),
  uploadLogo: (id, formData) => api.post(`/security-companies/${id}/logo`, formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
  }),
};

// ---- Social-work case orphan repair ----
export const socialWorkOrphansApi = {
  list: () => api.get('/social-work/cases/orphans'),
  autoRepair: (threshold = 0.9) => api.post('/social-work/cases/orphans/auto-repair', { threshold }),
};

// ---- Custom IDs (admin-assigned badge numbers, social-worker child IDs) ----
export const childrenIdsApi = {
  assignSocialId: (childId, socialId) => api.post(`/children/${childId}/social-id`, { social_id: socialId || '' }),
};

// ---- OCR (staff auth — same Gemini pipeline used by the security checkpoint) ----
export const ocrApi = {
  id: (formData) => api.post('/ocr/id', formData, { headers: { 'Content-Type': 'multipart/form-data' } }),
};

// ---- KIOSK ----
export const kioskApi = {
  checkin: (data) => api.post('/kiosk/checkin', data),
  lookup: (identifier) => api.get('/kiosk/lookup', { params: { identifier } }),
  pinCheckin: (data) => api.post('/kiosk/pin-checkin', data),
  // Device management
  listDevices: () => api.get('/kiosk/devices'),
  registerDevice: (data) => api.post('/kiosk/devices', data),
  updateDevice: (id, data) => api.put(`/kiosk/devices/${id}`, data),
  deleteDevice: (id) => api.delete(`/kiosk/devices/${id}`),
  unlockDevice: (id, password) => api.post(`/kiosk/devices/${id}/unlock`, { password }),
};

// ---- FINANCIAL ----
// ⚠️ LEGACY. Every `/financial/*` method below is DEAD — that router lost its
// HTTP surface in the iter246 finance reset and the one balanced ledger now
// lives at `/api/finance/*` (see financeApi). Nothing in the app calls them;
// they are kept only so old branches still compile. DO NOT wire anything new
// to them — run `python3 /app/scripts/audit_api_paths.py` if unsure.
// `summary` is the exception: it was repointed to a live endpoint in iter317.
export const financialApi = {
  // iter317: was hitting a non-existent /financial/summary (silent 404 → the
  // dashboard's money cards always read 0). /reports/summary is the real one.
  summary: (params) => api.get('/reports/summary', { params: params || {} }),
  accounts: (params) => api.get('/financial/accounts', { params }),
  campusAccounts: (campusId) => api.get(`/financial/campus-accounts/${campusId}`),
  updateAccount: (id, data) => api.put(`/financial/campus-accounts/${id}`, data),
  transfers: (params) => api.get('/financial/transfers', { params }),
  createTransfer: (data) => api.post('/financial/transfers', data),
  budgets: (params) => api.get('/financial/budgets', { params }),
  createBudget: (data) => api.post('/financial/budgets', data),
  categories: () => api.get('/financial/categories'),
  createCategory: (data) => api.post('/financial/categories', data),
  deleteCategory: (id) => api.delete(`/financial/categories/${id}`),
  updateAssetValuation: (id, data) => api.put(`/financial/assets/${id}/valuation`, data),
  donations: (params) => api.get('/financial/donations', { params }),
  createDonation: (data) => api.post('/financial/donations', data),
  expenses: (params) => api.get('/financial/expenses', { params }),
  createExpense: (data) => api.post('/financial/expenses', data),
  distributeFunds: (data) => api.post('/financial/distribute-funds', data),
  pendingExpenses: () => api.get('/financial/expenses/pending'),
  approveExpense: (id, comment) => api.put(`/financial/expenses/${id}/approve`, { comment }),
  rejectExpense: (id, comment) => api.put(`/financial/expenses/${id}/reject`, { comment }),
  balanceSheet: (params) => api.get('/financial/balance-sheet', { params }),
  setReceiptUrl: (expenseId, data) => api.put(`/financial/expenses/${expenseId}/receipt-url`, data),
  deleteDonation: (id) => api.delete(`/financial/donations/${id}`),
  deleteExpense: (id) => api.delete(`/financial/expenses/${id}`),
  updateDonation: (id, data) => api.put(`/financial/donations/${id}`, data),
  updateExpense: (id, data) => api.put(`/financial/expenses/${id}`, data),
  // Bulk delete (admin) — atomic on the server
  bulkDeleteDonations: (ids) => api.post('/financial/donations/bulk-delete', { ids }),
  bulkDeleteExpenses: (ids) => api.post('/financial/expenses/bulk-delete', { ids }),
  bulkDeleteAssets: (ids) => api.post('/financial/assets/bulk-delete', { ids }),
  bulkDeleteBudgets: (ids) => api.post('/financial/budgets/bulk-delete', { ids }),
  // NUCLEAR — admin only. Wipes test transactions across finance collections.
  resetModule: (payload) => api.post('/financial/reset', payload),
  // Reconciliation: compare sub-location total vs chart cash account totals
  reconciliation: (locationId) => api.get('/financial/reconciliation', { params: { location_id: locationId } }),
  reconciliationAutoTag: (payload) => api.post('/financial/reconciliation/auto-tag', payload),
};

// ---- CHART ACCOUNTS (cash / bank / mobile money — assigned to users) ----
export const chartAccountsApi = {
  // iter318: repointed from the non-existent /financial/chart-accounts.
  list: (params) => api.get('/finance/chart-of-accounts', { params }),
  mine: () => api.get('/financial/chart-accounts/mine'),
  get: (id) => api.get(`/financial/chart-accounts/${id}`),
  create: (data) => api.post('/financial/chart-accounts', data),
  update: (id, data) => api.put(`/financial/chart-accounts/${id}`, data),
  setAssignees: (id, userIds) => api.put(`/financial/chart-accounts/${id}/assignees`, { user_ids: userIds }),
  remove: (id) => api.delete(`/financial/chart-accounts/${id}`),
  transactions: (id, limit) => api.get(`/financial/chart-accounts/${id}/transactions`, { params: { limit } }),
  transfer: (data) => api.post('/financial/chart-accounts/transfer', data),
  transfers: (limit) => api.get('/financial/chart-accounts/transfers/list', { params: { limit } }),
};

// ---- LEGACY FINANCIAL ASSETS + SPONSORSHIP (still under financialApi) ----
Object.assign(financialApi, {
  // Assets
  listAssets: (params) => api.get('/financial/assets', { params }),
  createAsset: (data) => api.post('/financial/assets', data),
  updateAsset: (id, data) => api.put(`/financial/assets/${id}`, data),
  deleteAsset: (id) => api.delete(`/financial/assets/${id}`),
  importExport: (data) => api.post('/financial/import', data),
  // Sponsorship
  listSponsors: (params) => api.get('/financial/sponsors', { params }),
  createSponsor: (data) => api.post('/financial/sponsors', data),
  getSponsor: (id) => api.get(`/financial/sponsors/${id}`),
  updateSponsor: (id, data) => api.put(`/financial/sponsors/${id}`, data),
  deleteSponsor: (id) => api.delete(`/financial/sponsors/${id}`),
});

// ---- SUB-LOCATION BUDGETS ----
export const sublocationsApi = {
  list: (params) => api.get('/sublocations', { params }),
  setBudget: (id, budget) => api.put(`/sublocations/${id}/budget`, { budget }),
};

// ---- DEPARTMENTS (cost-centre dimension) ----
export const departmentsApi = {
  list: (params) => api.get('/departments', { params }),
  create: (data) => api.post('/departments', data),
  update: (id, data) => api.put(`/departments/${id}`, data),
  delete: (id, opts = {}) => api.delete(`/departments/${id}`, { params: opts.hard ? { hard: true } : undefined }),
  usage: (id) => api.get(`/departments/${id}/usage`),
  reassign: (id, targetId) => api.post(`/departments/${id}/reassign`, { target_id: targetId }),
  pnl: (params) => api.get('/reports-department/pnl', { params }),
  entries: (id, params) => api.get(`/reports-department/${id}/entries`, { params }),
  bulkTagUsers: (userIds, departmentId, mode = 'add') => api.post('/admin/users/bulk-department', { user_ids: userIds, department_id: departmentId, mode }),
  legacyScan: () => api.get('/departments/legacy-scan'),
  migrateLegacy: (data) => api.post('/departments/migrate-legacy', data),
};

// ---- PRODUCTS & SALES ----
export const productsApi = {
  list: (params) => api.get('/products', { params }),
  create: (data) => api.post('/products', data),
  update: (id, data) => api.put(`/products/${id}`, data),
  delete: (id) => api.delete(`/products/${id}`),
};
export const salesApi = {  list: (params) => api.get('/sales', { params }),
  create: (data) => api.post('/sales', data),
  update: (id, data) => api.put(`/sales/${id}`, data),
  delete: (id) => api.delete(`/sales/${id}`),
  export: (params) => api.get('/sales/export', { params }),
  import: (data) => api.post('/sales/import', data),
  // Draft / parked sales
  drafts: (params) => api.get('/sales/drafts', { params }),
  saveDraft: (data) => api.post('/sales/drafts', data),
  deleteDraft: (id) => api.delete(`/sales/drafts/${id}`),
  lookupByReceipt: (receiptNumber) => api.get(`/sales/by-receipt/${encodeURIComponent(receiptNumber)}`),
  // Payment status (paid/pending) toggle for non-cash sales
  setPaymentStatus: (id, payment_status, payment_reference) => api.put(`/sales/${id}/payment-status`, { payment_status, payment_reference }),
  // Quick-undo last sale (60s window)
  undo: (id) => api.post(`/sales/${id}/undo`),
  // Return one line (or a few units of it) off a receipt
  refund: (id, data) => api.post(`/sales/${id}/refund`, data),
  exchange: (id, data) => api.post(`/sales/${id}/exchange`, data),
  refundReport: (params) => api.get('/sales/refund-report', { params }),
  stockTransfers: (params) => api.get('/stock-transfers', { params }),
  transferStock: (data) => api.post('/stock-transfers', data),
  // End-of-day takings for one till
  zReport: (params) => api.get('/sales/z-report', { params }),
};

// ---- STOCK LOSSES & LIFECYCLE (spoilage, deaths, donations, growing on) ----
export const stockApi = {
  losses: (params) => api.get('/stock-losses', { params }),
  recordLoss: (data) => api.post('/stock-losses', data),
  lossReport: (params) => api.get('/stock-losses/report', { params }),
  pendingDeductions: (params) => api.get('/stock-losses/pending-deductions', { params }),
  setRecovery: (id, data) => api.patch(`/stock-losses/${id}/recovery`, data),
  batches: (params) => api.get('/stock-batches', { params }),
  mortality: (params) => api.get('/stock-batches/mortality', { params }),
  createBatch: (data) => api.post('/stock-batches', data),
  updateBatch: (id, data) => api.patch(`/stock-batches/${id}`, data),
  compareBatches: (ids, weeks = 8) => api.get('/stock-batches/compare', { params: { ids: ids.join(','), weeks } }),
  matureBatch: (id, data) => api.post(`/stock-batches/${id}/mature`, data || {}),
  transformations: (params) => api.get('/stock-transformations', { params }),
  acknowledgeTransformation: (id) => api.patch(`/stock-transformations/${id}/acknowledge`),
};

// ---- KITCHEN / RESTAURANT SERVICE ----
export const kitchenApi = {
  orders: (params) => api.get('/kitchen/orders', { params }),
  createOrder: (data) => api.post('/kitchen/orders', data),
  addItems: (id, items) => api.post(`/kitchen/orders/${id}/items`, { items }),
  setOrderStatus: (id, status) => api.patch(`/kitchen/orders/${id}/status`, { status }),
  setItemStatus: (id, lineId, status) => api.patch(`/kitchen/orders/${id}/items/${lineId}/status`, { status }),
  settle: (id, saleId, tip = 0) => api.patch(`/kitchen/orders/${id}/settle`, { sale_id: saleId, tip }),
  cancel: (id) => api.delete(`/kitchen/orders/${id}`),
  servers: (params) => api.get('/kitchen/servers', { params }),
};

// ---- WALL SCREENS: kitchen board + customer-facing display (iter420) ----
// A screen is paired once by someone signed in to that store; the link it gets
// back is the credential, so no cook or customer needs a password.
export const screensApi = {
  list: (params) => api.get('/screens', { params }),
  pair: (data) => api.post('/screens', data),
  revoke: (id) => api.delete(`/screens/${id}`),
  pushSale: (data) => api.post('/screens/live-sale', data),
  // Public — used by the paired screen itself, no sign-in
  info: (token) => api.get(`/screens/${token}`),
  orders: (token) => api.get(`/screens/${token}/orders`),
  advanceItem: (token, orderId, lineId, status) =>
    api.patch(`/screens/${token}/orders/${orderId}/items/${lineId}`, status ? { status } : {}),
  advanceOrder: (token, orderId, status) =>
    api.patch(`/screens/${token}/orders/${orderId}`, status ? { status } : {}),
  sale: (token) => api.get(`/screens/${token}/sale`),
};

export const cashDropsApi = {
  list: (params) => api.get('/cash-drops', { params }),
  create: (data) => api.post('/cash-drops', data),
  balance: (locId) => api.get(`/cash-drops/balance/${locId}`),
};

// ---- CASHIER SHIFTS (open / close with variance report) ----
export const shiftsApi = {
  current: (params) => api.get('/shifts/current', { params }),
  list: (params) => api.get('/shifts', { params }),
  open: (data) => api.post('/shifts/open', data),
  close: (id, data) => api.post(`/shifts/${id}/close`, data),
};

// ---- INVOICES (editable, printable, convertible to sale) ----
export const invoicesApi = {
  list: (params) => api.get('/invoices', { params }),
  get: (id) => api.get(`/invoices/${id}`),
  create: (data, status = 'draft') => api.post('/invoices', data, { params: { status } }),
  update: (id, data) => api.put(`/invoices/${id}`, data),
  delete: (id) => api.delete(`/invoices/${id}`),
  convert: (id, overrides) => api.post(`/invoices/${id}/convert`, overrides || {}),
};

export const customersApi = {
  list: (params) => api.get('/customers', { params }),
  get: (id) => api.get(`/customers/${id}`),
  create: (data) => api.post('/customers', data),
  update: (id, data) => api.put(`/customers/${id}`, data),
  delete: (id) => api.delete(`/customers/${id}`),
  purchases: (id) => api.get(`/customers/${id}/purchases`),
};

// ---- FAMILIES ----
export const familiesApi = {
  list: (params) => api.get('/families', { params }),
  get: (id) => api.get(`/families/${id}`),
  create: (data) => api.post('/families', data),
  update: (id, data) => api.put(`/families/${id}`, data),
  delete: (id) => api.delete(`/families/${id}`),
  addGuardian: (familyId, data) => api.post(`/families/${familyId}/guardians`, data),
  updateGuardian: (familyId, guardianId, data) => api.put(`/families/${familyId}/guardians/${guardianId}`, data),
  removeGuardian: (familyId, guardianId) => api.delete(`/families/${familyId}/guardians/${guardianId}`),
  bulkUpdate: (ids, updates) => api.put('/families/bulk-update', { ids, updates }),
  bulkDelete: (ids) => api.post('/families/bulk-delete', { ids }),
  pendingApprovals: () => api.get('/families/pending-approvals'),
  decidePendingChild: (childId, action, reason = '') => api.post(`/families/pending-approvals/child/${childId}/decide`, { action, reason }),
  decidePendingGuardian: (familyId, guardianId, action, reason = '') => api.post(`/families/pending-approvals/guardian/${familyId}/${guardianId}/decide`, { action, reason }),
  audit: (familyId) => api.get(`/families/${familyId}/audit`),
  changeRequests: (status = 'pending') => api.get('/families/change-requests', { params: { status } }),
  decideChangeRequest: (id, action, reason = '') => api.post(`/families/change-requests/${id}/decide`, { action, reason }),
  duplicates: () => api.get('/people/duplicates'),
  mergeDuplicates: (keepId, dropIds) => api.post('/people/duplicates/merge', { keep_id: keepId, drop_ids: dropIds }),
  autoMergeDuplicates: () => api.post('/people/duplicates/auto-merge'),
};
export const childrenApi = {
  list: (params) => api.get('/children', { params }),
  create: (data) => api.post('/children', data),
  update: (id, data) => api.put(`/children/${id}`, data),
  delete: (id) => api.delete(`/children/${id}`),
  bulkUpdate: (ids, updates) => api.put('/children/bulk-update', { ids, updates }),
  bulkDelete: (ids) => api.post('/children/bulk-delete', { ids }),
  updateEducation: (id, data) => api.put(`/children/${id}/education`, data),
  addReportCard: (id, data) => api.post(`/children/${id}/report-card`, data),
  setResidency: (id, data) => api.put(`/children/${id}/residency`, data),
  getFullProfile: (id) => api.get(`/children/${id}/full-profile`),
};
export const guestsApi = {
  list: (params) => api.get('/guests', { params }),
  create: (data) => api.post('/guests', data),
  update: (id, data) => api.put(`/guests/${id}`, data),
  delete: (id) => api.delete(`/guests/${id}`),
  bulkUpdate: (ids, updates) => api.put('/guests/bulk-update', { ids, updates }),
  bulkDelete: (ids) => api.post('/guests/bulk-delete', { ids }),
};

// ---- LOCATIONS ----
export const locationsApi = {
  list: () => api.get('/locations'),
  create: (data) => api.post('/locations', data),
  update: (id, data) => api.put(`/locations/${id}`, data),
  delete: (id) => api.delete(`/locations/${id}`),
  getStaff: (id) => api.get(`/locations/${id}/staff`),
  assignStaff: (id, staff_ids) => api.put(`/locations/${id}/assign-staff`, { staff_ids }),
  setDirector: (id, director_id) => api.put(`/locations/${id}/director`, { director_id }),
};

export const exchangeApi = {
  getRate: (from, to) => api.get('/exchange-rate', { params: { from_currency: from, to_currency: to } }),
};

// ---- STORE SETTINGS ----
export const storeSettingsApi = {
  get: (locationId) => api.get(`/store-settings/${locationId}`),
  update: (locationId, data) => api.put(`/store-settings/${locationId}`, data),
  listAll: () => api.get('/store-settings'),
};

// ---- NOTIFICATIONS ----
export const notificationsApi = {
  list: () => api.get('/notifications'),
  unreadCount: () => api.get('/notifications/unread-count'),
  create: (data) => api.post('/notifications', data),
  markRead: (id) => api.put(`/notifications/${id}/read`),
  markAllRead: () => api.put('/notifications/read-all'),
  clearAll: () => api.delete('/notifications/clear-all'),
  delete: (id) => api.delete(`/notifications/${id}`),
  // Push notification features
  vapidKey: () => api.get('/notifications/vapid-key'),
  subscribe: (data) => api.post('/notifications/subscribe', data),
  unsubscribe: () => api.delete('/notifications/subscribe'),
};

// ---- SEARCH ----
export const searchApi = {
  query: (q) => api.get('/search', { params: { q } }),
};

// ---- AUDIT ----
export const auditApi = {
  list: (params) => api.get('/admin/audit', { params }),
};

// ---- PEOPLE STATS ----
export const peopleApi = {
  stats: () => api.get('/people/stats'),
};

// ---- EXPORT ----
export const exportApi = {
  members: () => `${BACKEND_URL}/api/export/members`,
  financial: () => `${BACKEND_URL}/api/export/financial`,
  events: () => `${BACKEND_URL}/api/export/events`,
  ical: () => `${BACKEND_URL}/api/events/export/ical`,
  icalImport: (data) => api.post('/events/import/ical', data),
  generateRecurring: (data) => api.post('/events/generate-recurring', data),
};

// ---- PUBLIC CALENDAR SHARE ----
export const publicCalendarApi = {
  shareLinks: () => api.get('/calendar/share-links'),
  listConfigs: () => api.get('/calendar/share-configs'),
  createConfig: (data) => api.post('/calendar/share-configs', data),
  deleteConfig: (id) => api.delete(`/calendar/share-configs/${id}`),
};

// Public holidays (US federal + Ugandan) — server-computed, non-auth
export const holidaysApi = {
  list: (params) => api.get('/holidays', { params }),
  policies: () => api.get('/holidays/policies'),
  setPolicy: (data) => api.put('/holidays/policies', data),
  resetPolicy: (key) => api.delete(`/holidays/policies/${encodeURIComponent(key)}`),
};

// ---- OUTREACH ----
export const outreachApi = {
  programs: (params) => api.get('/outreach/programs', { params }),
  getProgram: (id) => api.get(`/outreach/programs/${id}`),
  createProgram: (data) => api.post('/outreach/programs', data),
  updateProgram: (id, data) => api.put(`/outreach/programs/${id}`, data),
  deleteProgram: (id) => api.delete(`/outreach/programs/${id}`),
  duplicateProgram: (id) => api.post(`/outreach/programs/${id}/duplicate`),
  generateEvents: (id, data) => api.post(`/outreach/programs/${id}/generate-events`, data),
  refreshEvents: (id, data) => api.post(`/outreach/programs/${id}/refresh-events`, data || {}),
  generateRecurring: (data) => api.post('/events/generate-recurring', data),
  sessions: (params) => api.get('/outreach/sessions', { params }),
  createSession: (data) => api.post('/outreach/sessions', data),
  categories: () => api.get('/programme-categories'),
  createCategory: (data) => api.post('/programme-categories', data),
  updateCategory: (id, data) => api.put(`/programme-categories/${id}`, data),
  deleteCategory: (id) => api.delete(`/programme-categories/${id}`),
};

// ---- RESOURCES ----
export const resourcesApi = {
  list: () => api.get('/resources'),
  get: (id) => api.get(`/resources/${id}`),
  create: (data) => api.post('/resources', data),
  update: (id, data) => api.put(`/resources/${id}`, data),
  delete: (id) => api.delete(`/resources/${id}`),
  bookings: (params) => api.get('/resources/bookings', { params }),
  createBooking: (data) => api.post('/resources/bookings', data),
  deleteBooking: (id) => api.delete(`/resources/bookings/${id}`),
  types: () => api.get('/resource-types'),
  createType: (data) => api.post('/resource-types', data),
  updateType: (id, data) => api.put(`/resource-types/${id}`, data),
  deleteType: (id) => api.delete(`/resource-types/${id}`),
  // Serial / barcode
  generateSerial: (id) => api.post(`/resources/${id}/generate-serial`),
  lookupBySerial: (serial) => api.get(`/resources/by-serial/${encodeURIComponent(serial)}`),
  // Consumable stock tracking
  stock: (id) => api.get(`/resources/${id}/stock`),
  adjust: (id, data) => api.post(`/resources/${id}/adjust`, data),
  movements: (id, params) => api.get(`/resources/${id}/movements`, { params }),
  consumablesLookup: (q) => api.get('/resources/consumables/lookup', { params: { q } }),
  // Manual tracking sheets — printable per-month worksheet + upload for auto-decrement
  trackingSheetUrl: (id, month) => `${BACKEND_URL}/api/resources/${id}/tracking-sheet${month ? `?month=${encodeURIComponent(month)}` : ''}`,
  uploadTrackingSheet: (id, data) => api.post(`/resources/${id}/tracking-sheet/upload`, data),
  listTrackingSheets: (id) => api.get(`/resources/${id}/tracking-sheets`),
};

// ---- EVENT TICKETS (auto-issue to existing members / children) ----
export const eventTicketsApi = {
  issue: (eventId, data) => api.post(`/events/${eventId}/issue-tickets`, data),
  listAutoIssued: (eventId) => api.get(`/events/${eventId}/auto-issued`),
};

// ---- PURCHASE ORDERS ----
export const purchaseOrdersApi = {
  list: (params) => api.get('/purchase-orders', { params }),
  get: (id) => api.get(`/purchase-orders/${id}`),
  create: (data) => api.post('/purchase-orders', data),
  update: (id, data) => api.put(`/purchase-orders/${id}`, data),
  transition: (id, data) => api.post(`/purchase-orders/${id}/transition`, data),
  delete: (id) => api.delete(`/purchase-orders/${id}`),
};

// ---- ANNOUNCEMENTS ----
export const announcementsApi = {
  list: () => api.get('/announcements'),
  create: (data) => api.post('/announcements', data),
  delete: (id) => api.delete(`/announcements/${id}`),
  togglePin: (id) => api.put(`/announcements/${id}/pin`),
};

// ---- BADGES ----
export const badgesApi = {
  list: () => api.get('/badges'),
  create: (data) => api.post('/badges', data),
  delete: (id) => api.delete(`/badges/${id}`),
  issueTo: (memberId, badgeId) => api.post(`/members/${memberId}/issue-badge?badge_id=${badgeId}`),
  memberBadges: (memberId) => api.get(`/members/${memberId}/badges`),
  autoIssue: (subjectKind, subjectId) => api.post('/badges/auto-issue', { subject_kind: subjectKind, subject_id: subjectId }),
};

// ---- MEMBER APPROVALS ----
export const approvalsApi = {
  pending: () => api.get('/members/pending'),
  approve: (id) => api.put(`/members/${id}/approve`),
  reject: (id) => api.put(`/members/${id}/reject`),
  bulkImport: (data) => api.post('/members/bulk-import', { members_data: data }),
};

export const importApi = {
  childrenParents: (rows) => api.post('/import/children-parents', { rows }),
  staff: (rows) => api.post('/import/staff', { rows }),
};

// ---- ANALYTICS (Basic) ----
export const basicAnalyticsApi = {
  attendance: () => api.get('/analytics/attendance'),
  sales: () => api.get('/analytics/sales'),
  locations: () => api.get('/analytics/locations'),
};

// ---- FINANCIAL EXTRAS ----
export const financialExtrasApi = {
  cashflow: (months) => api.get('/financial/cashflow', { params: { months } }),
  getBalance: () => api.get('/financial/balance'),
  setBalance: (opening_balance) => api.put('/financial/balance', null, { params: { opening_balance } }),
  export: (params) => api.get('/financial/export', { params }),
  import: (data) => api.post('/financial/import', data),
};

// ---- PARENT ----
export const parentApi = {
  children: () => api.get('/parent/children'),
  dashboard: () => api.get('/parent/dashboard'),
};

// ---- APP SETTINGS ----
export const appSettingsApi = {
  get: () => api.get('/app-settings'),
  update: (data) => api.put('/app-settings', data),
};

export const chatApi = {
  conversations: () => api.get('/chat/conversations'),
  createConversation: (data) => api.post('/chat/conversations', data),
  deleteConversation: (convId) => api.delete(`/chat/conversations/${convId}`),
  updateGroupMembers: (convId, data) => api.put(`/chat/conversations/${convId}/members`, data),
  messages: (convId, params) => api.get(`/chat/conversations/${convId}/messages`, { params }),
  sendMessage: (convId, text, threadId = null) => api.post(`/chat/conversations/${convId}/messages`, { text, thread_id: threadId }),
  deleteMessage: (msgId) => api.delete(`/chat/messages/${msgId}`),
  aiAssistant: (message, session_id) => api.post('/chat/ai-assistant', { message, session_id }),
  users: () => api.get('/chat/users'),
};

export const bookingsApi = {
  list: (params) => api.get('/bookings', { params }),
  create: (data) => api.post('/bookings', data),
  update: (id, data) => api.put(`/bookings/${id}`, data),
  cancel: (id) => api.delete(`/bookings/${id}`),
};

// ---- ACCESS CONTROL ----
export const accessApi = {
  residents: (params) => api.get('/access/residents', { params }),
  assignResident: (data) => api.post('/access/residents', data),
  removeResident: (id) => api.delete(`/access/residents/${id}`),
  staffPasses: (params) => api.get('/access/staff-passes', { params }),
  assignStaffPass: (data) => api.post('/access/staff-passes', data),
  revokeStaffPass: (id) => api.delete(`/access/staff-passes/${id}`),
  guestRequests: (params) => api.get('/access/guest-requests', { params }),
  requestGuestVisit: (data) => api.post('/access/guest-requests', data),
  approveGuest: (id) => api.put(`/access/guest-requests/${id}/approve`),
  rejectGuest: (id) => api.put(`/access/guest-requests/${id}/reject`),
  scan: (data) => api.post('/access/scan', data),
  scanLog: (params) => api.get('/access/scan-log', { params }),
  guestPasses: (params) => api.get('/access/guest-passes', { params }),
  validateGuestPass: (passId) => api.get(`/access/guest-passes/${passId}/validate`),
  extendGuestPass: (passId, data) => api.put(`/access/guest-passes/${passId}/extend`, data),
  eligibleResidents: (locationId) => api.get(`/access/eligible-residents/${locationId}`),
  // API connections for door/access control systems
  listApiConnections: () => api.get('/access/api-connections'),
  createApiConnection: (data) => api.post('/access/api-connections', data),
  updateApiConnection: (id, data) => api.put(`/access/api-connections/${id}`, data),
  deleteApiConnection: (id) => api.delete(`/access/api-connections/${id}`),
  // Blocked public access-request hits (rate limits, bad links, junk input)
  rejectedRequests: (params) => api.get('/access/rejected-requests', { params }),
  clearRejectedRequests: () => api.delete('/access/rejected-requests'),
  // Shareable guest access links
  listGuestLinks: () => api.get('/access/guest-links'),
  createGuestLink: (data) => api.post('/access/guest-links', data),
  deleteGuestLink: (id) => api.delete(`/access/guest-links/${id}`),
};

// ---- REPORTS ----
// (consolidated in advanced reports below)

// ---- CSV FILE UPLOAD ----
export const csvUploadApi = {
  uploadMembers: (formData) => api.post('/import/csv/members', formData, { headers: { 'Content-Type': 'multipart/form-data' } }),
  uploadChildrenParents: (formData) => api.post('/import/csv/children-parents', formData, { headers: { 'Content-Type': 'multipart/form-data' } }),
  uploadStaff: (formData) => api.post('/import/csv/staff', formData, { headers: { 'Content-Type': 'multipart/form-data' } }),
};

// ---- PUSH NOTIFICATIONS ----
export const pushApi = {
  vapidKey: () => api.get('/push/vapid-key'),
  subscribe: (subscription) => api.post('/push/subscribe', { subscription }),
  unsubscribe: () => api.delete('/push/subscribe'),
};

// ---- OFFLINE SYNC ----
export const syncApi = {
  messages: (messages) => api.post('/sync/messages', { messages }),
};

// ---- BOARDS (Kanban) ----
export const boardsApi = {
  list: () => api.get('/boards'),
  get: (id) => api.get(`/boards/${id}`),
  create: (data) => api.post('/boards', data),
  update: (id, data) => api.put(`/boards/${id}`, data),
  delete: (id) => api.delete(`/boards/${id}`),
  // Lists
  addList: (boardId, data) => api.post(`/boards/${boardId}/lists`, data),
  updateList: (boardId, listId, data) => api.put(`/boards/${boardId}/lists/${listId}`, data),
  deleteList: (boardId, listId) => api.delete(`/boards/${boardId}/lists/${listId}`),
  archiveList: (boardId, listId) => api.post(`/boards/${boardId}/lists/${listId}/archive`),
  restoreList: (boardId, listId) => api.post(`/boards/${boardId}/lists/${listId}/restore`),
  archivedLists: (boardId) => api.get(`/boards/${boardId}/lists/archived`),
  reorderLists: (boardId, listIds) => api.post(`/boards/${boardId}/lists/reorder`, { list_ids: listIds }),
  // Trello import
  importTrello: (data) => api.post('/boards/import-trello', data),
  // Tasks (filtered)
  tasks: (boardId, listId) => {
    // iter344g — DO NOT pass list_id when the caller didn't provide one.
    // Axios serialises `null` as the literal string "null", which the
    // backend then uses as a filter (`list_id="null"`) — zero matches,
    // whole board renders empty. Only forward truthy values.
    const params = { board_id: boardId };
    if (listId) params.list_id = listId;
    return api.get('/tasks', { params });
  },
  moveTask: (taskId, data) => api.patch(`/tasks/${taskId}/move`, data),
};

// ---- TASKS EXTENDED ----
export const tasksExtApi = {
  archive: (id) => api.post(`/tasks/${id}/archive`),
  restore: (id) => api.post(`/tasks/${id}/restore`),
  archived: (boardId) => api.get('/tasks/archived', { params: { board_id: boardId } }),
  uploadAttachment: (taskId, formData) => api.post(`/tasks/${taskId}/attachments`, formData, { headers: { 'Content-Type': 'multipart/form-data' } }),
  deleteAttachment: (taskId, attId) => api.delete(`/tasks/${taskId}/attachments/${attId}`),
};
export const biometricApi = {
  register: (data) => api.post('/biometric/register', data),
  verify: (data) => api.post('/biometric/verify', data),
};

export const nfcApi = {
  register: (data) => api.post('/nfc/register', data),
  scan: (data) => api.post('/nfc/scan', data),
};

// ---- WEBAUTHN (Passkey/FIDO2) ----
export const webAuthnApi = {
  registerBegin: (body = {}) => api.post('/webauthn/register/begin', body),
  registerComplete: (data) => api.post('/webauthn/register/complete', data),
  authenticateBegin: (email, rpId = '') => api.post('/webauthn/authenticate/begin', { email, rpId }),
  authenticateComplete: (data) => api.post('/webauthn/authenticate/complete', data),
  listCredentials: () => api.get('/webauthn/credentials'),
  removeCredential: (id) => api.delete(`/webauthn/credentials/${id}`),
};

// ---- VENDORS (transactions integration) ----
export const vendorsApi = {
  list: (params) => api.get('/vendors', { params }),
  suggest: (q) => api.get('/vendors/suggest', { params: { q } }),
  get: (id) => api.get(`/vendors/${id}`),
  transactions: (id) => api.get(`/vendors/${id}/transactions`),
  create: (data) => api.post('/vendors', data),
  update: (id, data) => api.put(`/vendors/${id}`, data),
};


export const portalApi = {
  dashboard: () => api.get('/portal/dashboard'),
  profile: () => api.get('/portal/profile'),
  updateProfile: (data) => api.put('/portal/profile', data),
  tasks: (params) => api.get('/portal/tasks', { params }),
  updateTaskStatus: (id, status) => api.put(`/portal/tasks/${id}/status`, { status }),
  expenses: () => api.get('/portal/expenses'),
  createExpense: (data) => api.post('/portal/expenses', data),
  cashRequest: (data) => api.post('/portal/cash-request', data),
  events: () => api.get('/portal/events'),
  rsvpEvent: (id) => api.post(`/portal/events/${id}/rsvp`),
  checkins: () => api.get('/portal/checkins'),
  documents: () => api.get('/portal/documents'),
  sales: () => api.get('/portal/sales'),
  family: () => api.get('/portal/family'),
  createFamily: (data) => api.post('/portal/family', data || {}),
  updateFamily: (data) => api.put('/portal/family', data),
  addChild: (data) => api.post('/portal/family/children', data),
  addGuardian: (data) => api.post('/portal/family/guardians', data),
  updateGuardian: (id, data) => api.put(`/portal/family/guardians/${id}`, data),
  removeGuardian: (id) => api.delete(`/portal/family/guardians/${id}`),
  updateChild: (id, data) => api.put(`/portal/family/children/${id}`, data),
  myChangeRequests: () => api.get('/portal/family/change-requests'),
  statement: (month) => api.get('/portal/statement', { params: month ? { month } : {} }),
  tickets: () => api.get('/portal/tickets'),
  publicEvents: () => api.get('/public/events'),
};

// ---- ADMIN ----
export const adminApi = {
  users: (params) => api.get('/admin/users', { params }),
  userDirectory: (params) => api.get('/admin/users/directory', { params }),
  getUser: (id) => api.get(`/admin/users/${id}`),
  getUserFullProfile: (id) => api.get(`/admin/users/${id}/profile`),
  createUser: (data) => api.post('/admin/users', data),
  importUsers: (users) => api.post('/admin/users/import', { users }),
  updateUser: (id, data) => api.put(`/admin/users/${id}`, data),
  resetPassword: (id, new_password) => api.post(`/admin/users/${id}/reset-password`, { new_password }),
  deleteUser: (id) => api.delete(`/admin/users/${id}`),
  bulkUpdateUsers: (user_ids, updates) => api.post('/admin/users/bulk-update', { user_ids, updates }),
  bulkDeleteUsers: (user_ids) => api.post('/admin/users/bulk-delete', { user_ids }),
  bulkUpdateMembers: (member_ids, updates) => api.post('/admin/members/bulk-update', { member_ids, updates }),
  bulkDeleteMembers: (member_ids) => api.post('/admin/members/bulk-delete', { member_ids }),
  audit: (params) => api.get('/admin/audit', { params }),
  financeAccessUsers: () => api.get('/admin/finance-access/users'),
  setFinanceAccess: (user_id, finance_access, reason) => api.put(`/admin/finance-access/users/${user_id}`, { finance_access, reason }),
  deletedItems: (collection) => api.get('/admin/deleted-items', { params: collection ? { collection } : {} }),
  restoreItem: (id) => api.post(`/admin/deleted-items/${id}/restore`),
  permanentDelete: (id) => api.delete(`/admin/deleted-items/${id}`),
  bulkDeleteItems: (ids) => api.post('/admin/deleted-items/bulk-delete', { ids }),
  bulkRestoreItems: (ids) => api.post('/admin/deleted-items/bulk-restore', { ids }),
  globalSettings: () => api.get('/global-settings'),
  updateGlobalSettings: (data) => api.put('/global-settings', data),
  currencies: () => api.get('/currencies'),
};

// ---- DOCUMENTS ----
export const documentsApi = {
  idTypes: () => api.get('/documents/id-types'),
  list: (memberId) => api.get(`/members/${memberId}/documents`),
  upload: (memberId, formData) => api.post(`/members/${memberId}/documents`, formData, { headers: { 'Content-Type': 'multipart/form-data' } }),
  fileUrl: (docId) => `${BACKEND_URL}/api/documents/${docId}/file`,
  delete: (docId) => api.delete(`/documents/${docId}`),
  // Requests
  listRequests: (params) => api.get('/document-requests', { params }),
  createRequest: (data) => api.post('/document-requests', data),
  cancelRequest: (id) => api.delete(`/document-requests/${id}`),
};

// ---- LOCATION VENUES (Event Location Picker) ----
export const locationVenuesApi = {
  get: (locationId) => api.get(`/locations/${locationId}/venues`),
};

// ---- EMAIL ----
export const emailApi = {
  send: (data) => api.post('/email/send', data),
  log: (params) => api.get('/email/log', { params }),
  templates: () => api.get('/email/templates'),
};

// ---- ADVANCED REPORTS ----
export const reportsApi = {
  summary: (params) => api.get('/reports/summary', { params }),
  campusComparison: (params) => api.get('/reports/campus-comparison', { params }),
  pdf: (params) => api.get('/reports/pdf', { params, responseType: 'blob' }),
};

// ---- ANALYTICS ----
export const analyticsApi = {
  overview: (months) => api.get('/analytics/overview', { params: { months } }),
  trends: (months) => api.get('/analytics/trends', { params: { months } }),
  locationBreakdown: () => api.get('/analytics/location-breakdown'),
  memberGrowth: (months) => api.get('/analytics/member-growth', { params: { months } }),
  outreachImpact: () => api.get('/analytics/outreach-impact'),
};

// ---- REPORT BUILDER ----
export const reportBuilderApi = {
  list: () => api.get('/reports'),
  get: (id) => api.get(`/reports/${id}`),
  create: (data) => api.post('/reports', data),
  update: (id, data) => api.put(`/reports/${id}`, data),
  delete: (id) => api.delete(`/reports/${id}`),
  generate: (id) => api.post(`/reports/${id}/generate`),
  exportXlsx: (id) => `${BACKEND_URL}/api/reports/${id}/export/xlsx`,
};

// ---- VOLUNTEER SCHEDULING ----
export const volunteerApi = {
  shifts: (params) => api.get('/volunteer/shifts', { params }),
  createShift: (data) => api.post('/volunteer/shifts', data),
  updateShift: (id, data) => api.put(`/volunteer/shifts/${id}`, data),
  deleteShift: (id) => api.delete(`/volunteer/shifts/${id}`),
  assignVolunteer: (shiftId, data) => api.post(`/volunteer/shifts/${shiftId}/assign`, data),
  unassignVolunteer: (shiftId, memberId) => api.delete(`/volunteer/shifts/${shiftId}/assign/${memberId}`),
  myShifts: () => api.get('/volunteer/my-shifts'),
  availableStaff: () => api.get('/volunteer/available-staff'),
  roleDefaults: (eventType) => api.get('/volunteer/role-defaults', { params: { event_type: eventType } }),
  generateFromEvent: (data) => api.post('/volunteer/shifts/generate-from-event', data),
};

// ---- EMAIL TEMPLATES ----
export const emailTemplatesApi = {
  list: () => api.get('/email-templates'),
  create: (data) => api.post('/email-templates', data),
  update: (id, data) => api.put(`/email-templates/${id}`, data),
  delete: (id) => api.delete(`/email-templates/${id}`),
  send: (id, data) => api.post(`/email-templates/${id}/send`, data),
};

// ---- GOOGLE AUTH ----
export const googleAuthApi = {
  login: (token) => api.post('/auth/google', { token }),
};

// ---- 2FA ----
export const twoFactorApi = {
  setup: () => api.post('/auth/2fa/setup'),
  verify: (code) => api.post('/auth/2fa/verify', { code }),
  validate: (userId, code) => api.post('/auth/2fa/validate', { user_id: userId, code }),
  disable: () => api.delete('/auth/2fa'),
};

// ---- GDPR ----
export const gdprApi = {
  settings: () => api.get('/gdpr/settings'),
  updateSettings: (data) => api.put('/gdpr/settings', data),
  exportMyData: () => api.post('/gdpr/export-my-data'),
  anonymize: (userId) => api.post(`/gdpr/anonymize/${userId}`),
};

// ---- INVENTORY ALERTS ----
export const inventoryApi = {
  alerts: () => api.get('/inventory/alerts'),
};

// ---- ADMIN CONFIG ----
export const configApi = {
  getRoles: () => api.get('/config/roles'),
  updateRoles: (roles) => api.put('/config/roles', { roles }),
  getDocTypes: () => api.get('/config/document-types'),
  updateDocTypes: (types) => api.put('/config/document-types', { types }),
  getRestrictedSpaces: (campusId) => api.get('/restricted-spaces', { params: { campus_id: campusId } }),
  addStaffToRestricted: (spaceId, staffIds) => api.post(`/restricted-spaces/${spaceId}/staff`, { staff_ids: staffIds }),
  removeStaffFromRestricted: (spaceId, staffId) => api.delete(`/restricted-spaces/${spaceId}/staff/${staffId}`),
  addResidents: (spaceId, residentIds) => api.post(`/restricted-spaces/${spaceId}/residents`, { resident_ids: residentIds }),
  getResidents: (spaceId) => api.get(`/restricted-spaces/${spaceId}/residents`),
  getVolunteerAttendees: (eventId) => api.get(`/volunteer/event-attendees/${eventId}`),
};


// ---- FINANCIAL APIS ----
export const financialApisApi = {
  list: () => api.get('/financial-apis'),
  create: (data) => api.post('/financial-apis', data),
  update: (id, data) => api.put(`/financial-apis/${id}`, data),
  delete: (id) => api.delete(`/financial-apis/${id}`),
};

// ---- I18N ----
export const i18nApi = {
  getTranslations: (lang) => api.get(`/i18n/${lang}`),
  getAll: () => api.get('/i18n'),
};

// ---- WEBCAL ----
export const webcalApi = {
  feedUrl: (userId) => `${BACKEND_URL}/api/webcal/${userId}.ics`,
};

// ---- CALLING ----
export const callingApi = {
  // Extensions
  listExtensions: () => api.get('/calling/extensions'),
  createExtension: (data) => api.post('/calling/extensions', data),
  updateExtension: (ext, data) => api.put(`/calling/extensions/${ext}`, data),
  deleteExtension: (ext) => api.delete(`/calling/extensions/${ext}`),
  getUserExtension: (userId) => api.get(`/calling/extensions/user/${userId}`),
  
  // PBX Configuration
  listPbxConfigs: () => api.get('/calling/pbx-configs'),
  getSipCredentials: () => api.get('/calling/pbx-configs/sip-credentials'),
  createPbxConfig: (data) => api.post('/calling/pbx-configs', data),
  updatePbxConfig: (id, data) => api.put(`/calling/pbx-configs/${id}`, data),
  deletePbxConfig: (id) => api.delete(`/calling/pbx-configs/${id}`),
  testPbxConnection: (id) => api.post(`/calling/pbx-configs/${id}/test`),
  
  // Calls
  initiateCall: (data, userId) => api.post(`/calling/calls/initiate?user_id=${userId}`, data),
  callAction: (callId, data, userId) => api.post(`/calling/calls/${callId}/action?user_id=${userId}`, data),
  getActiveCalls: (userId) => api.get(`/calling/calls/active?user_id=${userId}`),
  startRecording: (callId) => api.post(`/calling/calls/${callId}/recording/start`),
  stopRecording: (callId) => api.post(`/calling/calls/${callId}/recording/stop`),
  
  // Call History
  getHistory: (userId, params = {}) => api.get(`/calling/history?user_id=${userId}`, { params }),
  getCallDetail: (callId) => api.get(`/calling/history/${callId}`),
  deleteCallRecord: (callId) => api.delete(`/calling/history/${callId}`),
  
  // Voicemail
  getVoicemails: (userId, unreadOnly = false) => api.get(`/calling/voicemail?user_id=${userId}&unread_only=${unreadOnly}`),
  markVoicemailRead: (id) => api.put(`/calling/voicemail/${id}/read`),
  deleteVoicemail: (id) => api.delete(`/calling/voicemail/${id}`),
  getUnreadVoicemailCount: (userId) => api.get(`/calling/voicemail/unread-count?user_id=${userId}`),
  
  // Recordings
  getRecordings: (userId, limit = 50) => api.get(`/calling/recordings?user_id=${userId}&limit=${limit}`),
  saveRecording: (callId, url) => api.post(`/calling/recordings/${callId}/save`, { recording_url: url }),
  
  // Status
  updateStatus: (userId, status) => api.put(`/calling/status?user_id=${userId}&status=${status}`),
  getUserStatus: (userId) => api.get(`/calling/status/${userId}`),
  
  // Missed Calls
  getMissedCalls: (userId) => api.get(`/calling/missed?user_id=${userId}`),
  getMissedCallCount: (userId) => api.get(`/calling/missed/count?user_id=${userId}`),
  markMissedCallsSeen: (userId) => api.put(`/calling/missed/mark-seen?user_id=${userId}`),
  
  // Contacts
  getCallableContacts: (userId) => api.get(`/calling/contacts?user_id=${userId}`),
  
  // ICE Servers
  getIceServers: () => api.get('/calling/ice-servers'),
  // Auto-Attendant
  getAutoAttendant: () => api.get('/calling/auto-attendant'),
  updateAutoAttendant: (data) => api.put('/calling/auto-attendant', data),
  // Call Queues
  listQueues: () => api.get('/calling/queues'),
  createQueue: (data) => api.post('/calling/queues', data),
  updateQueue: (id, data) => api.put(`/calling/queues/${id}`, data),
  deleteQueue: (id) => api.delete(`/calling/queues/${id}`),
  // Call Forwarding
  getForwarding: (userId) => api.get(`/calling/forwarding/${userId}`),
  updateForwarding: (userId, data) => api.put(`/calling/forwarding/${userId}`, data),
  // Outgoing Rules
  listOutgoingRules: () => api.get('/calling/outgoing-rules'),
  createOutgoingRule: (data) => api.post('/calling/outgoing-rules', data),
  deleteOutgoingRule: (id) => api.delete(`/calling/outgoing-rules/${id}`),
};

// ---- VOIP (JsSIP → Grandstream UCM) ----
// The primary calling surface for the app going forward. Everything else in
// callingApi above is legacy from the retired in-app Asterisk PBX and is kept
// only so old pages don't break at import time.
export const voipApi = {
  getTenantConfig: () => api.get('/voip/tenant/config'),
  updateTenantConfig: (data) => api.put('/voip/tenant/config', data),
  testConnection: () => api.post('/voip/tenant/test'),
  listUsersWithSip: () => api.get('/voip/users'),
  setUserSip: (userId, data) => api.put(`/voip/users/${userId}/sip`, data),
  clearUserSip: (userId) => api.delete(`/voip/users/${userId}/sip`),
  mySipConfig: () => api.get('/voip/me/sip-config'),
  myDirectory: () => api.get('/voip/me/directory'),
  myVoicemails: () => api.get('/voip/me/voicemails'),
  voicemailAudioUrl: (msgId) => `${BACKEND_URL}/api/voip/me/voicemails/${msgId}/audio`,
  markVoicemailRead: (msgId) => api.post(`/voip/me/voicemails/${msgId}/mark-read`),
  deleteVoicemail: (msgId) => api.delete(`/voip/me/voicemails/${msgId}`),
  myCallHistory: (limit = 50) => api.get(`/voip/me/call-history?limit=${limit}`),
  blf: () => api.get('/voip/blf'),
  logMissedCall: (data) => api.post('/voip/me/missed-calls', data),
  myMissedCalls: (params) => api.get('/voip/me/missed-calls', { params }),
  markMissedCallHandled: (id) => api.put(`/voip/me/missed-calls/${id}/handled`),
  unreadVoicemailCount: () => api.get('/voip/me/voicemails/unread-count'),
};

// ---- PRESENCE ----
export const presenceApi = {
  getStatus: (userId) => api.get(`/presence/status/${userId}`),
  getBulkStatus: (userIds) => api.get(`/presence/bulk?user_ids=${userIds.join(',')}`),
  heartbeat: (userId) => api.put(`/presence/heartbeat?user_id=${userId}`),
  setStatus: (userId, status, message = '') => api.put(`/presence/status?user_id=${userId}&status=${status}${message ? `&status_message=${message}` : ''}`),
  getOnlineUsers: () => api.get('/presence/online-users'),
};

// ---- CONFERENCES ----
export const conferencesApi = {
  list: (userId, includePast = false) => api.get(`/conferences?user_id=${userId}&include_past=${includePast}`),
  create: (data, userId) => api.post(`/conferences?user_id=${userId}`, data),
  get: (id) => api.get(`/conferences/${id}`),
  update: (id, data, userId) => api.put(`/conferences/${id}?user_id=${userId}`, data),
  delete: (id, userId) => api.delete(`/conferences/${id}?user_id=${userId}`),
  invite: (id, userIds, externalInvites, userId) => api.post(`/conferences/${id}/invite?user_id=${userId}`, { user_ids: userIds, external_invites: externalInvites }),
  join: (id, data, userId = null) => api.post(`/conferences/${id}/join${userId ? `?user_id=${userId}` : ''}`, data),
  leave: (id, userId) => api.post(`/conferences/${id}/leave?user_id=${userId}`),
  end: (id, userId) => api.post(`/conferences/${id}/end?user_id=${userId}`),
  getParticipants: (id) => api.get(`/conferences/${id}/participants`),
  startRecording: (id, userId) => api.post(`/conferences/${id}/recording/start?user_id=${userId}`),
  stopRecording: (id, userId) => api.post(`/conferences/${id}/recording/stop?user_id=${userId}`),
  createInstant: (title, userId) => api.post(`/conferences/instant?title=${encodeURIComponent(title)}&user_id=${userId}`),
  getAvailableSlots: (userIds, date, duration = 60) => api.get(`/conferences/schedule/available-slots?user_ids=${userIds.join(',')}&date=${date}&duration_minutes=${duration}`),
};

// ---- REACTIONS ----
export const reactionsApi = {
  getQuickReactions: () => api.get('/reactions/quick'),
  addReaction: (messageId, emoji, userId) => api.post(`/reactions/message/${messageId}?emoji=${encodeURIComponent(emoji)}&user_id=${userId}`),
  removeReaction: (messageId, emoji, userId) => api.delete(`/reactions/message/${messageId}?emoji=${encodeURIComponent(emoji)}&user_id=${userId}`),
  getMessageReactions: (messageId) => api.get(`/reactions/message/${messageId}`),
  getRecentReactions: (conversationId, limit = 10) => api.get(`/reactions/conversation/${conversationId}/recent?limit=${limit}`),
};

// ---- WAVE (Grandstream CloudUCM) — RETIRED ----
// The Wave iframe integration was replaced by the built-in JsSIP softphone
// (see voipApi above). Left here only so old imports don't crash; endpoints
// return 404 since the backend router was removed.
export const waveApi = {
  listServers: () => Promise.resolve({ data: [] }),
  addServer: () => Promise.reject(new Error('Wave integration retired — use VoIP admin instead.')),
  updateServer: () => Promise.reject(new Error('Wave integration retired.')),
  deleteServer: () => Promise.reject(new Error('Wave integration retired.')),
  getMyConfig: () => Promise.resolve({ data: null }),
  saveMyCredentials: () => Promise.reject(new Error('Wave integration retired.')),
};


// ---- SOCIAL WORK REVIEW FORMS (school progress + welfare home visits) ----
export const socialReviewsApi = {
  list: (childId, kind) => api.get(`/social-work/reviews/children/${childId}${kind ? `?kind=${kind}` : ''}`),
  get: (id) => api.get(`/social-work/reviews/${id}`),
  create: (childId, payload) => api.post(`/social-work/reviews/children/${childId}`, payload),
  update: (id, payload) => api.put(`/social-work/reviews/${id}`, payload),
  remove: (id) => api.delete(`/social-work/reviews/${id}`),
  templateUrl: (kind) => `${BACKEND_URL}/api/social-work/reviews/templates/${kind}.pdf`,
  uploadScan: (childId, file, kind, reviewDate) => {
    const fd = new FormData();
    fd.append('file', file);
    return api.post(
      `/social-work/reviews/children/${childId}/upload-scan?kind=${encodeURIComponent(kind)}${reviewDate ? `&review_date=${encodeURIComponent(reviewDate)}` : ''}`,
      fd,
      { headers: { 'Content-Type': 'multipart/form-data' } }
    );
  },
  uploadPhoto: (reviewId, file, caption = '') => {
    const fd = new FormData();
    fd.append('file', file);
    if (caption) fd.append('caption', caption);
    return api.post(`/social-work/reviews/${reviewId}/photos`, fd, {
      headers: { 'Content-Type': 'multipart/form-data' },
    });
  },
  deletePhoto: (reviewId, photoId) => api.delete(`/social-work/reviews/${reviewId}/photos/${photoId}`),
  complianceDue: (days = 90, locationId) =>
    api.get(`/social-work/reviews/compliance/due?days=${days}${locationId ? `&location_id=${encodeURIComponent(locationId)}` : ''}`),
};

