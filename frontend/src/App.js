import React, { Suspense, lazy } from 'react';
import { BrowserRouter, Routes, Route, Navigate, useLocation } from 'react-router-dom';
import { AuthProvider, useAuth } from './context/AuthContext';
import { WebSocketProvider } from './context/WebSocketContext';
import { I18nProvider } from './context/I18nContext';
import { BrandingProvider } from './context/BrandingContext';
import { Toaster } from './components/ui/sonner';
import OfflineBanner from './components/OfflineBanner';
import { resolveOrgRoute, getOrgSlug, goToOrg } from './orgRoute';
import './App.css';

import LoginPage from './pages/LoginPage';
import RegisterPage from './pages/RegisterPage';
import ResetPasswordPage from './pages/ResetPasswordPage';
import KioskPage from './pages/KioskPage';
import PublicBookingsPage from './pages/PublicBookingsPage';
import DashboardPage from './pages/DashboardPage';
import MembersPage from './pages/MembersPage';
// Lazy-load heavy pages — code-split per route so first load is small.
const UnifiedPeoplePage = lazy(() => import('./pages/UnifiedPeoplePage'));
const ProductsPage = lazy(() => import('./pages/ProductsPage'));
const KitchenPage = lazy(() => import('./pages/KitchenPage'));
const FinancePage = lazy(() => import('./pages/FinancePage'));
const DonorsPage = lazy(() => import('./pages/DonorsPage'));
const VendorsPage = lazy(() => import('./pages/VendorsPage'));
const SocialWorkPage = lazy(() => import('./pages/SocialWorkPage'));
import TasksPage from './pages/TasksPage';
import CalendarPage from './pages/CalendarPage';
import CheckInsPage from './pages/CheckInsPage';
import SettingsPage from './pages/SettingsPage';
import ApprovalsPage from './pages/ApprovalsPage';
import FundsPage from './pages/FundsPage';
const ShipmentsAdminPage = lazy(() => import('./pages/ShipmentsAdminPage'));
const PassengerPortalPage = lazy(() => import('./pages/PassengerPortalPage'));
const PublicCalendarPage = lazy(() => import('./pages/PublicCalendarPage'));
const VoipAdminPage = lazy(() => import('./pages/VoipAdminPage'));
const ShipmentDonorPage = lazy(() => import('./pages/ShipmentDonorPage'));
import SchoolPortalPage from './pages/SchoolPortalPage';
import SponsorPortalPage from './pages/SponsorPortalPage';
import BankPage from './pages/BankPage';
import PeoplePage from './pages/PeoplePage';
import AuditPage from './pages/AuditPage';
import LocationsPage from './pages/LocationsPage';
import AttendancePage from './pages/AttendancePage';
import SalesAnalyticsPage from './pages/SalesAnalyticsPage';
import LocationAnalyticsPage from './pages/LocationAnalyticsPage';
import CommsPage from './pages/CommsPage';
import OutreachPage from './pages/OutreachPage';
import ResourcesPage from './pages/ResourcesPage';
import TicketScannerPage from './pages/TicketScannerPage';
import AccessPage from './pages/AccessPage';
import ReportsPage from './pages/ReportsPage';
import AdminPage from './pages/AdminPage';
const OrganizationsPage = lazy(() => import('./pages/OrganizationsPage'));
import AppSettingsPage from './pages/AppSettingsPage';
import PurchaseOrdersPage from './pages/PurchaseOrdersPage';
import AuthCallback from './pages/AuthCallback';
import Layout from './components/Layout';
import PortalLayout from './components/PortalLayout';
import PortalDashboard from './pages/PortalDashboard';
import PortalTasks from './pages/PortalTasks';
import PortalExpenses from './pages/PortalExpenses';
import PortalEvents from './pages/PortalEvents';
import PortalProfile from './pages/PortalProfile';
import PortalDocuments from './pages/PortalDocuments';
import SharedBoardPage from './pages/SharedBoardPage';
import PortalSales from './pages/PortalSales';
import PortalFamily from './pages/PortalFamily';
import PortalTimeOff from './pages/PortalTimeOff';
import PortalTickets from './pages/PortalTickets';
import PortalStatement from './pages/PortalStatement';
import PortalBadge from './pages/PortalBadge';
// New Feature Pages
import AnalyticsPage from './pages/AnalyticsPage';
import ReportBuilderPage from './pages/ReportBuilderPage';
import VolunteerSchedulingPage from './pages/VolunteerSchedulingPage';
import EmailTemplatesPage from './pages/EmailTemplatesPage';
import FinancialApisPage from './pages/FinancialApisPage';
import GdprSettingsPage from './pages/GdprSettingsPage';
// Softphone (JsSIP → Grandstream UCM)
import { VoipProvider } from './context/VoipContext';
import SoftphonePanel from './components/voip/SoftphonePanel';
import WalletBadgePage from './pages/WalletBadgePage';
import ReceiptViewPage from './pages/ReceiptViewPage';
import ResourceViewPage from './pages/ResourceViewPage';
import PosKioskPage from './pages/PosKioskPage';
import ScreenPage from './pages/ScreenPage';
import PosKioskSetupPage from './pages/PosKioskSetupPage';
import QuoteAcceptPage from './pages/QuoteAcceptPage';
import AccountsReceivablePage from './pages/AccountsReceivablePage';
import BarcodeReissuePage from './pages/BarcodeReissuePage';
import ReconciliationReportsPage from './pages/ReconciliationReportsPage';
import CustomerStatementsPage from './pages/CustomerStatementsPage';
import HRPage from './pages/HRPage';
import LessonPlanningPage from './pages/LessonPlanningPage';
import SalesPortalPage from './pages/SalesPortalPage';
import SecurityCheckpointPage from './pages/SecurityCheckpointPage';
import { ErrorBoundary } from './components/ErrorBoundary';
import { StaffRoute, PortalRoute, StaffOnlyPortalRoute, SuperAdminRoute } from './components/RouteGuards';
import usePwaOfflinePrefetch from './hooks/usePwaOfflinePrefetch';

const KIOSK_ONLY_ROLES = new Set(['Security Contractor', 'security_contractor']);

const ProtectedRoute = ({ children }) => {
  const { user, loading } = useAuth();
  if (loading) return (
    <div className="min-h-screen flex items-center justify-center bg-background">
      <div className="animate-spin rounded-full h-8 w-8 border-2 border-primary border-t-transparent"></div>
    </div>
  );
  if (!user) return <Navigate to="/login" replace />;
  // Security Contractors are pinned to the checkpoint terminal — never the main app or portal.
  if (KIOSK_ONLY_ROLES.has(user.role)) return <Navigate to="/security-checkpoint" replace />;
  return children;
};

// iter 265 — Gate the floating softphone widget to authenticated app routes
// only. Public routes (public-bookings, marketplace, shared boards, badges,
// receipts, resources, kiosk, login, register) never show the phone pill.
function ConditionalSoftphone() {
  const location = useLocation();
  const path = location.pathname || '';
  const publicPrefixes = ['/public-bookings', '/marketplace', '/shared/', '/badge/', '/receipt/', '/resource/', '/kiosk', '/login', '/register', '/reset-password', '/screen/'];
  if (publicPrefixes.some(p => path === p || path.startsWith(p))) return null;
  return <SoftphonePanel />;
}

function AppRoutes() {
  const location = useLocation();
  const { user, signOutLocally } = useAuth();
  usePwaOfflinePrefetch();
  // A session belongs to one organisation. Landing on another organisation's
  // address used to throw you back to your own, so a second organisation could
  // never be opened in the same browser — and typing its address looked like it
  // bounced. Now this tab simply signs out of the organisation it is not in and
  // shows that organisation's sign-in page; sessions are kept per organisation,
  // so the other tab stays open.
  React.useEffect(() => {
    const mine = user?.organization_slug;
    if (mine && mine !== getOrgSlug()) signOutLocally();
  }, [user]);
  // Check URL fragment for session_id from Google Auth callback
  if (location.hash?.includes('session_id=')) {
    return <AuthCallback />;
  }
  return (
    <Suspense fallback={<div className="min-h-screen flex items-center justify-center bg-background"><div className="animate-spin rounded-full h-8 w-8 border-2 border-primary border-t-transparent" /></div>}>
      <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route path="/register" element={<RegisterPage />} />
      <Route path="/reset-password" element={<ResetPasswordPage />} />
      <Route path="/kiosk" element={<KioskPage />} />
      <Route path="/public-bookings" element={<PublicBookingsPage />} />
      <Route path="/marketplace" element={<PublicBookingsPage />} />
      <Route path="/tickets" element={<PublicBookingsPage />} />
      <Route path="/shared/:shareToken" element={<SharedBoardPage />} />
      <Route path="/badge/:token" element={<WalletBadgePage />} />
      <Route path="/receipt/:receiptNumber" element={<ReceiptViewPage />} />
      <Route path="/resource/:serial" element={<ResourceViewPage />} />
      <Route path="/quote/:quoteNumber/accept" element={<QuoteAcceptPage />} />
      <Route path="/school-portal/:portalToken" element={<SchoolPortalPage />} />
      <Route path="/sponsor-portal/:portalToken" element={<SponsorPortalPage />} />
      <Route path="/donate/shipment/:token" element={<ShipmentDonorPage />} />
      <Route path="/p/passenger/:token" element={<PassengerPortalPage />} />
      <Route path="/p/calendar/global/:token" element={<PublicCalendarPage />} />
      <Route path="/p/calendar/location/:locationId/:token" element={<PublicCalendarPage />} />
      <Route path="/p/calendar/user/:userToken" element={<PublicCalendarPage />} />
      <Route path="/pos/:storeId" element={<PosKioskPage />} />
      {/* A screen on the wall — paired once by the store, no sign-in (iter420) */}
      <Route path="/screen/:token" element={<ScreenPage />} />
      <Route path="/sales-portal" element={<SalesPortalPage />} />
      <Route path="/security-checkpoint" element={<SecurityCheckpointPage />} />
      <Route path="/" element={<ProtectedRoute><StaffRoute><Layout /></StaffRoute></ProtectedRoute>}>
        <Route index element={<Navigate to="/dashboard" replace />} />
        <Route path="dashboard" element={<DashboardPage />} />
        <Route path="members" element={<UnifiedPeoplePage />} />
        <Route path="events" element={<Navigate to="/calendar" replace />} />
        <Route path="tasks" element={<TasksPage />} />
        <Route path="boards" element={<TasksPage />} />
        <Route path="calendar" element={<CalendarPage />} />
        <Route path="check-ins" element={<CheckInsPage />} />
        <Route path="settings" element={<SettingsPage />} />
        {/* iter 246 — one unified Finance page (ledger, chart of accounts, reports) */}
        <Route path="finance" element={<FinancePage />} />
        <Route path="financial" element={<FinancePage />} />
        <Route path="accounting" element={<FinancePage />} />
        <Route path="donors" element={<DonorsPage />} />
        <Route path="vendors" element={<VendorsPage />} />
        <Route path="approvals" element={<ApprovalsPage />} />
        <Route path="purchase-orders" element={<PurchaseOrdersPage />} />
        <Route path="funds" element={<FundsPage />} />
        <Route path="shipments" element={<ShipmentsAdminPage />} />
        <Route path="social-work" element={<SocialWorkPage />} />
        <Route path="banking" element={<BankPage />} />
        <Route path="sales" element={<ProductsPage />} />
        <Route path="kitchen" element={<KitchenPage />} />
        <Route path="pos-setup" element={<PosKioskSetupPage />} />
        {/* accounts-receivable, reconciliation, customer-statements now redirect to unified finance */}
        <Route path="accounts-receivable" element={<FinancePage />} />
        <Route path="barcode-reissue" element={<BarcodeReissuePage />} />
        <Route path="reconciliation" element={<FinancePage />} />
        <Route path="customer-statements" element={<FinancePage />} />
        <Route path="profile" element={<div className="p-4 md:p-6 lg:p-8"><PortalProfile /></div>} />
        <Route path="people" element={<UnifiedPeoplePage />} />
        <Route path="audit" element={<AuditPage />} />
        <Route path="locations" element={<LocationsPage />} />
        <Route path="attendance" element={<AttendancePage />} />
        <Route path="sales-analytics" element={<SalesAnalyticsPage />} />
        <Route path="location-analytics" element={<LocationAnalyticsPage />} />
        <Route path="comms" element={<CommsPage />} />
        <Route path="voip" element={<VoipAdminPage />} />
        <Route path="organizations" element={<SuperAdminRoute><OrganizationsPage /></SuperAdminRoute>} />
        <Route path="outreach" element={<OutreachPage />} />
        <Route path="lesson-planning" element={<LessonPlanningPage />} />
        <Route path="resources" element={<ResourcesPage />} />
        <Route path="ticket-scanner" element={<TicketScannerPage />} />
        <Route path="access" element={<AccessPage />} />
        <Route path="reports" element={<ReportsPage />} />
        <Route path="admin" element={<AdminPage />} />
        <Route path="app-settings" element={<AppSettingsPage />} />
        {/* New Feature Routes */}
        <Route path="analytics" element={<AnalyticsPage />} />
        <Route path="report-builder" element={<ReportBuilderPage />} />
        <Route path="volunteer-scheduling" element={<VolunteerSchedulingPage />} />
        <Route path="email-templates" element={<EmailTemplatesPage />} />
        {/* financial-apis retired — finance is one page now */}
        <Route path="financial-apis" element={<FinancialApisPage />} />
        <Route path="hr" element={<HRPage />} />
        <Route path="gdpr" element={<GdprSettingsPage />} />
      </Route>
      {/* Staff/Member Self-Service Portal */}
      <Route path="/portal" element={<ProtectedRoute><PortalRoute><PortalLayout /></PortalRoute></ProtectedRoute>}>
        <Route index element={<PortalDashboard />} />
        <Route path="tasks" element={<StaffOnlyPortalRoute><PortalTasks /></StaffOnlyPortalRoute>} />
        <Route path="chat" element={<StaffOnlyPortalRoute><CommsPage /></StaffOnlyPortalRoute>} />
        <Route path="expenses" element={<StaffOnlyPortalRoute><PortalExpenses /></StaffOnlyPortalRoute>} />
        <Route path="events" element={<PortalEvents />} />
        <Route path="sales" element={<StaffOnlyPortalRoute><PortalSales /></StaffOnlyPortalRoute>} />
        <Route path="documents" element={<StaffOnlyPortalRoute><PortalDocuments /></StaffOnlyPortalRoute>} />
        <Route path="family" element={<PortalFamily />} />
        <Route path="statement" element={<PortalStatement />} />
        <Route path="badge" element={<PortalBadge />} />
        <Route path="tickets" element={<PortalTickets />} />
        <Route path="time-off" element={<StaffOnlyPortalRoute><PortalTimeOff /></StaffOnlyPortalRoute>} />
        <Route path="profile" element={<PortalProfile />} />
      </Route>
      <Route path="*" element={<Navigate to="/login" replace />} />
      </Routes>
    </Suspense>
  );
}

function App() {
  // The organisation's web name sits at the front of every address
  // (5812uganda.org/lub/members), so it has to be resolved before the router
  // mounts — it becomes the router's basename, which is why every link inside
  // the app can stay written as /members.
  const [slug, setSlug] = React.useState(null);
  const [routeError, setRouteError] = React.useState(null);

  React.useEffect(() => {
    resolveOrgRoute()
      .then((s) => { if (s) setSlug(s); })
      .catch((e) => setRouteError(e.message || 'Could not reach the server'));
  }, []);

  if (routeError) {
    return (
      <div className="min-h-screen flex items-center justify-center p-6 text-center">
        <div>
          <p className="text-lg font-medium">{routeError}</p>
          <p className="text-sm text-muted-foreground mt-2">
            Check the address, or try again in a moment.
          </p>
        </div>
      </div>
    );
  }
  if (!slug) {
    return <div className="min-h-screen" aria-busy="true" />;
  }

  return (
    <ErrorBoundary>
      <I18nProvider>
        <BrandingProvider>
        <AuthProvider>
          <WebSocketProvider>
            <VoipProvider>
              <BrowserRouter basename={`/${slug}`}>
                <OfflineBanner />
                <ErrorBoundary>
                  <AppRoutes />
                </ErrorBoundary>
                <ConditionalSoftphone />
                <Toaster position="top-right" />
              </BrowserRouter>
            </VoipProvider>
          </WebSocketProvider>
        </AuthProvider>
        </BrandingProvider>
      </I18nProvider>
    </ErrorBoundary>
  );
}

export default App;
