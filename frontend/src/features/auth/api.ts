import { API_BASE_URL, apiRequest } from '../../api/client';

export type User = {
  id: string;
  email: string;
  display_name: string;
  is_admin: boolean;
  oidc_bound?: boolean;
  oidc_issuer?: string | null;
};

export type AuthConfig = {
  authMode: 'local' | 'hybrid' | 'oidc';
  passwordLoginEnabled: boolean;
  oidcEnabled: boolean;
  oidcProviderName: string;
};

export type LoginInput = { email: string; password: string };
export type UpdateProfileInput = { displayName: string };
export type ChangePasswordInput = { currentPassword: string; newPassword: string };
export type BootstrapInput = {
  bootstrapToken: string;
  email: string;
  displayName: string;
  password: string;
};

export const getSetupStatus = () => apiRequest<{ requires_setup: boolean }>('/setup/status');
export const getAuthConfig = () => apiRequest<AuthConfig>('/auth/config');
export const getOidcLoginUrl = (returnTo = '/') =>
  `${API_BASE_URL}/auth/oidc/login?returnTo=${encodeURIComponent(returnTo)}`;
export const startOidcBind = (returnTo = '/settings') =>
  apiRequest<{ authorizationUrl: string }>('/auth/oidc/bind', {
    method: 'POST',
    body: JSON.stringify({ returnTo }),
  });
export const unbindOidc = () => apiRequest<User>('/auth/oidc/binding', { method: 'DELETE' });
export const revokeAllSessions = () =>
  apiRequest<void>('/auth/sessions/revoke-all', { method: 'POST' });
export const getMe = () => apiRequest<User>('/auth/me');
export const updateProfile = (input: UpdateProfileInput) =>
  apiRequest<User>('/auth/profile', { method: 'PATCH', body: JSON.stringify(input) });
export const changePassword = (input: ChangePasswordInput) =>
  apiRequest<User>('/auth/change-password', { method: 'POST', body: JSON.stringify(input) });
export const login = (input: LoginInput) =>
  apiRequest<User>('/auth/login', { method: 'POST', body: JSON.stringify(input) });
export const bootstrap = (input: BootstrapInput) =>
  apiRequest<User>('/setup/bootstrap', { method: 'POST', body: JSON.stringify(input) });
export const logout = () => apiRequest<void>('/auth/logout', { method: 'POST' });
