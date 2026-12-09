/**
 * Secure storage helper — tokens live in sessionStorage (cleared on tab close)
 * with a localStorage copy so a refresh keeps you signed in.
 *
 * Everything is kept **per organisation**: two organisations can be open in the
 * same browser at the same time without one signing the other out, which is what
 * a single shared key used to do. The key is the web name the page is running
 * under, so a tab on /lub and a tab on /uganda hold separate sessions.
 */
import { getOrgSlug } from '../orgRoute';

const BASE_TOKEN_KEY = '5812_token';
const BASE_USER_KEY = '5812_user';
const LEGACY_TOKEN_KEY = 'token';
const LEGACY_USER_KEY = '5812_auth_user';

const slug = () => getOrgSlug() || 'default';
const tokenKey = () => `${BASE_TOKEN_KEY}:${slug()}`;
const userKey = () => `${BASE_USER_KEY}:${slug()}`;

// Sessions saved before organisations had their own keys, so nobody is signed
// out by this change. Read once, then rewritten under the new key.
const legacyToken = () => localStorage.getItem(BASE_TOKEN_KEY) || localStorage.getItem(LEGACY_TOKEN_KEY);
const legacyUser = () => localStorage.getItem(BASE_USER_KEY) || localStorage.getItem(LEGACY_USER_KEY);

export const secureStorage = {
  getToken: () => sessionStorage.getItem(tokenKey()) || localStorage.getItem(tokenKey()) || legacyToken(),
  setToken: (token) => {
    sessionStorage.setItem(tokenKey(), token);
    localStorage.setItem(tokenKey(), token);
    // The old single key is kept in step for the few places that still read it
    // directly, and always points at the organisation in this tab.
    localStorage.setItem(LEGACY_TOKEN_KEY, token);
  },
  removeToken: () => {
    sessionStorage.removeItem(tokenKey());
    localStorage.removeItem(tokenKey());
    localStorage.removeItem(BASE_TOKEN_KEY);
    localStorage.removeItem(LEGACY_TOKEN_KEY);
  },

  getUser: () => {
    try {
      const raw = sessionStorage.getItem(userKey()) || localStorage.getItem(userKey()) || legacyUser();
      return raw ? JSON.parse(raw) : null;
    } catch { return null; }
  },
  setUser: (user) => {
    const raw = JSON.stringify(user);
    sessionStorage.setItem(userKey(), raw);
    localStorage.setItem(userKey(), raw);
    localStorage.setItem(LEGACY_USER_KEY, raw);
  },
  removeUser: () => {
    sessionStorage.removeItem(userKey());
    localStorage.removeItem(userKey());
    localStorage.removeItem(BASE_USER_KEY);
    localStorage.removeItem(LEGACY_USER_KEY);
  },

  // Non-sensitive preferences stay in localStorage (persist across sessions)
  getPref: (key) => localStorage.getItem(key),
  setPref: (key, val) => localStorage.setItem(key, val),
  removePref: (key) => localStorage.removeItem(key),

  // Clears the SESSION for THIS organisation only — another organisation open in
  // another tab stays signed in. Device-scoped preferences deliberately survive a
  // sign-out, because they describe the hardware in front of the person, not
  // the person: '5812:till-printer', '5812:device-role-pairings',
  // '5812_pos_store_id', '5812_pos_kiosk', '5812_kiosk_locked' and the per-user
  // 'nav-sections-*' map. Never replace this with localStorage.clear() — a till
  // would lose its printer and its store every time a cashier signs out.
  clearAll: () => {
    secureStorage.removeToken();
    secureStorage.removeUser();
  },
};
