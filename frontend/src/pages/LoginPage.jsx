import React, { useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';
import { useBranding } from '../context/BrandingContext';
import { secureStorage } from '../services/secureStorage';
import { Eye, EyeOff, Monitor, Users, Fingerprint } from 'lucide-react';
import { Button } from '../components/ui/button';
import { Input } from '../components/ui/input';
import { Label } from '../components/ui/label';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '../components/ui/card';
import { webAuthnApi } from '../services/api';
import { landingRouteFor } from '../components/RouteGuards';
import { goToOrg, getOrgSlug } from '../orgRoute';
import { toast } from 'sonner';

export default function LoginPage() {
  const { login, setUser, enterOrganization } = useAuth();
  const { branding, access } = useBranding();
  const navigate = useNavigate();
  const [identifier, setIdentifier] = useState('');
  const [password, setPassword] = useState('');
  const [totpCode, setTotpCode] = useState('');
  const [needs2FA, setNeeds2FA] = useState(false);
  const [showPassword, setShowPassword] = useState(false);
  const [loading, setLoading] = useState(false);
  const [passkeyLoading, setPasskeyLoading] = useState(false);
  const [orgChoices, setOrgChoices] = useState(null);
  const [orgReauth, setOrgReauth] = useState(false);

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!identifier || !password) { toast.error('Please fill in all fields'); return; }
    setLoading(true);
    try {
      const result = await login(identifier, password, totpCode || null);
      if (result.requires_2fa) { setNeeds2FA(true); toast.info('Enter your authenticator code'); setLoading(false); return; }
      if (result.requires_org_selection) {
        setOrgChoices(result.organizations);
        setOrgReauth(!!result.reauth_required);
        if (result.message) toast.info(result.message);
        setLoading(false);
        return;
      }
      navigate(landingRouteFor(result.user));
    } catch (err) {
      const detail = err.response?.data?.detail || err.message || 'Invalid credentials';
      if (detail.includes('pending')) toast.error('Account pending approval. Contact your administrator.');
      else toast.error(detail);
    } finally { setLoading(false); }
  };

  const handleEnterOrg = async (org) => {
    setLoading(true);
    try {
      // Same email in two organisations: the password has to be checked against
      // the organisation they picked, so sign in again with it named.
      if (orgReauth) {
        const result = await login(identifier, password, totpCode || null, org.id);
        if (org.slug && org.slug !== getOrgSlug()) {
          goToOrg(org.slug, landingRouteFor(result.user));
          return;
        }
        navigate(landingRouteFor(result.user));
        return;
      }
      const me = await enterOrganization(org.id);
      // That organisation has its own address; if it is not the one we are on,
      // open it there so every link afterwards stays inside it.
      if (org.slug && org.slug !== getOrgSlug()) {
        goToOrg(org.slug, landingRouteFor(me));
        return;
      }
      navigate(landingRouteFor(me));
    } catch (err) {
      toast.error(err.response?.data?.detail || 'Could not open that organisation');
    } finally { setLoading(false); }
  };

  const handlePasskeyLogin = async () => {
    if (!window.PublicKeyCredential) {
      toast.error('Passkeys not supported in this browser');
      return;
    }
    setPasskeyLoading(true);
    try {
      // 1. Get auth options from server
      const rpId = window.location.hostname;
      const optRes = await webAuthnApi.authenticateBegin(identifier.trim().toLowerCase() || '', rpId);
      const options = optRes.data;

      // 2. Convert base64url to ArrayBuffer
      const b64toAB = (b64) => {
        const bin = atob(b64.replace(/-/g,'+').replace(/_/g,'/'));
        return Uint8Array.from(bin, c => c.charCodeAt(0)).buffer;
      };
      const publicKey = {
        ...options,
        challenge: b64toAB(options.challenge),
        allowCredentials: (options.allowCredentials || []).map(c => ({ ...c, id: b64toAB(c.id) })),
      };

      // 3. Get assertion
      const assertion = await navigator.credentials.get({ publicKey });

      // 4. Convert to base64url
      const ABtoB64 = (buf) => btoa(String.fromCharCode(...new Uint8Array(buf))).replace(/\+/g,'-').replace(/\//g,'_').replace(/=/g,'');
      const assertionJSON = {
        id: assertion.id,
        rawId: ABtoB64(assertion.rawId),
        type: assertion.type,
        response: {
          clientDataJSON: ABtoB64(assertion.response.clientDataJSON),
          authenticatorData: ABtoB64(assertion.response.authenticatorData),
          signature: ABtoB64(assertion.response.signature),
          userHandle: assertion.response.userHandle ? ABtoB64(assertion.response.userHandle) : null,
        },
      };

      // 5. Complete authentication
      assertionJSON.rpId = rpId;
      assertionJSON.expectedOrigin = window.location.origin;
      const verifyRes = await webAuthnApi.authenticateComplete(assertionJSON);
      const { token, user } = verifyRes.data;
      secureStorage.setToken(token);
      setUser(user);
      toast.success(`Welcome back, ${user.name}!`);
      navigate(landingRouteFor(user));
    } catch (err) {
      if (err.name === 'NotAllowedError') {
        toast.info('Passkey authentication cancelled');
      } else {
        toast.error(err.response?.data?.detail || err.message || 'Passkey authentication failed');
      }
    } finally { setPasskeyLoading(false); }
  };

  // Each organisation styles its own sign-in page: a background image or colour,
  // its own headline and supporting line.
  const bg = (branding?.login_background || '').trim();
  const bgStyle = bg
    ? (/^https?:|^\/|^data:/.test(bg)
        ? { backgroundImage: `url(${bg})`, backgroundSize: 'cover', backgroundPosition: 'center' }
        : { background: bg })
    : undefined;

  return (
    <div
      className="min-h-screen flex items-center justify-center bg-background px-4 py-12"
      style={bgStyle}
      data-testid="login-page"
    >
      <div className="w-full max-w-md">
        <Card className="shadow-soft rounded-xl">
          <CardHeader className="text-center pb-4">
            <img
              src={branding?.logo_url || 'https://i0.wp.com/5812-global.org/wp-content/uploads/2021/12/rgb_global_h.png?w=800&ssl=1'}
              alt={branding?.app_name || '58:12 Global'}
              className="mx-auto h-16 w-auto object-contain mb-3"
              data-testid="login-logo"
              onError={(e) => { e.target.onerror = null; e.target.src = 'https://i0.wp.com/5812-global.org/wp-content/uploads/2021/12/rgb_global_h.png?w=800&ssl=1'; }}
            />
            <CardTitle className="text-2xl font-semibold font-heading" data-testid="login-app-name">{branding?.login_headline || branding?.app_name || '58:12 Global Connect'}</CardTitle>
            <CardDescription data-testid="login-subtitle">{branding?.login_subtitle || branding?.tagline || 'Sign in to access the management system'}</CardDescription>
          </CardHeader>

          <CardContent className="space-y-4">
            {access?.maintenance_mode && (
              <div className="rounded-lg border border-amber-300 bg-amber-50 p-3 text-amber-900" data-testid="login-maintenance-notice">
                <p className="text-xs leading-snug">
                  {access.maintenance_message || 'The system is down for maintenance. Please try again shortly.'}
                </p>
                <p className="text-[11px] opacity-80 mt-1">Administrators can still sign in.</p>
              </div>
            )}
            {orgChoices ? (
              <div className="space-y-3" data-testid="org-picker">
                <p className="text-sm text-muted-foreground">
                  {orgChoices.length
                    ? 'You oversee more than one organisation. Open one at a time — nothing is shared between them.'
                    : 'There is no organisation on this site yet. One is created automatically when the server starts — try signing in again in a moment.'}
                </p>
                {orgChoices.map(org => (
                  <button
                    key={org.id}
                    type="button"
                    disabled={loading || org.status === 'suspended'}
                    onClick={() => handleEnterOrg(org)}
                    data-testid={`org-choice-${org.slug}`}
                    className="w-full text-left px-4 py-3 rounded-lg border border-border hover:border-primary hover:bg-accent/40 transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    <span className="block font-medium">{org.name}</span>
                    <span className="block text-xs text-muted-foreground">
                      {org.status === 'suspended' ? 'Suspended' : org.slug}
                    </span>
                  </button>
                ))}
                {!orgChoices.length && (
                  <Button
                    type="button" variant="outline" className="w-full"
                    onClick={() => setOrgChoices(null)}
                    data-testid="org-picker-back"
                  >
                    Back to sign-in
                  </Button>
                )}
              </div>
            ) : (
            <>
            <form onSubmit={handleSubmit} className="space-y-4">
              <div className="space-y-2">
                <Label htmlFor="identifier">Email, Phone, or ID Number</Label>
                <Input id="identifier" type="text" placeholder="Email, phone, or national ID" value={identifier} onChange={e => setIdentifier(e.target.value)} required data-testid="login-identifier-input" />
              </div>

              <div className="space-y-2">
                <Label htmlFor="password">Password</Label>
                <div className="relative">
                  <Input id="password" type={showPassword ? 'text' : 'password'} placeholder="••••••••" value={password} onChange={e => setPassword(e.target.value)} required className="pr-10" data-testid="login-password-input" />
                  <button type="button" onClick={() => setShowPassword(!showPassword)} className="absolute right-3 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground">
                    {showPassword ? <EyeOff size={16} /> : <Eye size={16} />}
                  </button>
                </div>
              </div>

              <div className="text-right">
                <Link to="/reset-password" className="text-sm text-primary hover:underline">Forgot password?</Link>
              </div>

              {needs2FA && (
                <div className="space-y-2">
                  <Label htmlFor="totp">Authenticator Code</Label>
                  <Input id="totp" type="text" inputMode="numeric" maxLength={6} placeholder="6-digit code" value={totpCode} onChange={e => setTotpCode(e.target.value)} autoFocus className="text-center text-lg tracking-widest" data-testid="totp-input" />
                </div>
              )}

              <Button type="submit" className="w-full" disabled={loading} data-testid="login-submit-button">
                {loading ? 'Signing in...' : 'Sign In'}
              </Button>
            </form>

            <div className="relative">
              <div className="absolute inset-0 flex items-center"><span className="w-full border-t" /></div>
              <div className="relative flex justify-center text-xs uppercase"><span className="bg-background px-2 text-muted-foreground">Or</span></div>
            </div>

            <Button
              variant="outline"
              className="w-full gap-2"
              onClick={handlePasskeyLogin}
              disabled={passkeyLoading}
              data-testid="passkey-login-btn"
            >
              <Fingerprint size={16} />
              {passkeyLoading ? 'Authenticating...' : 'Sign in with Passkey'}
            </Button>
            <div className="relative my-2">
              <div className="absolute inset-0 flex items-center"><span className="w-full border-t border-border" /></div>
              <div className="relative flex justify-center text-xs uppercase"><span className="bg-card px-2 text-muted-foreground">Or</span></div>
            </div>

            {/* REMINDER: DO NOT HARDCODE THE URL, OR ADD ANY FALLBACKS OR REDIRECT URLS, THIS BREAKS THE AUTH */}
            <Button variant="outline" className="w-full gap-2" type="button" data-testid="google-signin-btn" onClick={() => {
              // Keep the organisation's web name in the return address: coming
              // back to the bare domain made the server look in the DEFAULT
              // organisation, where the person does not exist, and they were
              // handed a brand-new guest account instead of their own.
              const slug = getOrgSlug();
              const redirectUrl = window.location.origin + (slug ? `/${slug}` : '') + '/dashboard';
              window.location.href = `https://auth.emergentagent.com/?redirect=${encodeURIComponent(redirectUrl)}`;
            }}>
              <svg className="w-4 h-4" viewBox="0 0 24 24">
                <path fill="currentColor" d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92c-.26 1.37-1.04 2.53-2.21 3.31v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.09z"/>
                <path fill="currentColor" d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84C3.99 20.53 7.7 23 12 23z"/>
                <path fill="currentColor" d="M5.84 14.09c-.22-.66-.35-1.36-.35-2.09s.13-1.43.35-2.09V7.07H2.18C1.43 8.55 1 10.22 1 12s.43 3.45 1.18 4.93l2.85-2.22.81-.62z"/>
                <path fill="currentColor" d="M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.07l3.66 2.84c.87-2.6 3.3-4.53 6.16-4.53z"/>
              </svg>
              Sign in with Google
            </Button>

            <div className="relative my-2">
              <div className="absolute inset-0 flex items-center"><span className="w-full border-t border-border" /></div>
              <div className="relative flex justify-center text-xs uppercase"><span className="bg-card px-2 text-muted-foreground">Quick Access</span></div>
            </div>

            <Button variant="outline" className="w-full gap-2 border-primary/20 hover:bg-primary/5" type="button" onClick={() => navigate('/portal')}>
              <Users size={16} /> Guest & Parent Portal
            </Button>

            <p className="text-center text-sm text-muted-foreground mt-2">
              {access?.registration_open === false ? (
                <span data-testid="registration-closed-note">New account requests are closed — contact an administrator.</span>
              ) : (
                <>Need access?{' '}
                <Link to="/register" className="text-primary hover:underline font-medium">Request account</Link></>
              )}
            </p>

            <div className="pt-4 border-t border-border space-y-2">
              <Link to="/kiosk">
                <Button variant="ghost" className="w-full gap-2 text-muted-foreground">
                  <Monitor size={16} /> Open Check-in Kiosk
                </Button>
              </Link>
              <Link to="/public-bookings">
                <Button variant="ghost" className="w-full gap-2 text-muted-foreground">
                  Book Events &amp; Community Spaces
                </Button>
              </Link>
            </div>
            </>
            )}
          </CardContent>
        </Card>
        <p className="text-center text-xs text-muted-foreground mt-6">{branding?.app_name || '58:12 Global'}</p>
      </div>
    </div>
  );
}
