import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { getAuthConfig, getSetupStatus, type AuthConfig } from './api';
import { LoginPage } from './LoginPage';

vi.mock('./api', async () => {
  const actual = await vi.importActual<typeof import('./api')>('./api');
  return {
    ...actual,
    getSetupStatus: vi.fn(),
    getAuthConfig: vi.fn(),
  };
});

const clients: QueryClient[] = [];

function renderLogin(initialEntry: string | { pathname: string; search?: string; state?: unknown } = '/login') {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  clients.push(client);
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[initialEntry]}>
        <LoginPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.mocked(getSetupStatus).mockResolvedValue({ requires_setup: false });
});

afterEach(() => {
  cleanup();
  clients.splice(0).forEach((client) => client.clear());
  vi.clearAllMocks();
});

describe('LoginPage OIDC modes', () => {
  it('renders only password form in local mode', async () => {
    const config: AuthConfig = {
      authMode: 'local',
      passwordLoginEnabled: true,
      oidcEnabled: false,
      oidcProviderName: 'Pocket ID',
    };
    vi.mocked(getAuthConfig).mockResolvedValue(config);

    renderLogin('/login');

    expect(await screen.findByLabelText('邮箱地址')).toBeTruthy();
    expect(screen.queryByRole('link', { name: /Pocket ID/ })).toBeNull();
  });

  it('renders both SSO button with encoded returnTo and password form in hybrid mode', async () => {
    vi.mocked(getAuthConfig).mockResolvedValue({
      authMode: 'hybrid',
      passwordLoginEnabled: true,
      oidcEnabled: true,
      oidcProviderName: 'Pocket ID',
    });

    renderLogin({ pathname: '/login', state: { returnTo: '/expenses?month=2026-12' } });

    const ssoButton = await screen.findByRole('link', { name: '使用 Pocket ID 登录（Passkey）' });
    expect(ssoButton.getAttribute('href')).toContain(
      '/auth/oidc/login?returnTo=%2Fexpenses%3Fmonth%3D2026-12',
    );
    expect(screen.getByLabelText('邮箱地址')).toBeTruthy();
  });

  it('hides password form in pure oidc mode and renders safe oidcError messages', async () => {
    vi.mocked(getAuthConfig).mockResolvedValue({
      authMode: 'oidc',
      passwordLoginEnabled: false,
      oidcEnabled: true,
      oidcProviderName: 'Pocket ID',
    });

    renderLogin('/login?oidcError=unmapped');

    expect(
      await screen.findByText(/该身份尚未绑定到知产本地账户/),
    ).toBeTruthy();
    expect(await screen.findByRole('link', { name: '使用 Pocket ID 登录（Passkey）' })).toBeTruthy();
    expect(screen.queryByLabelText('邮箱地址')).toBeNull();
  });
});
