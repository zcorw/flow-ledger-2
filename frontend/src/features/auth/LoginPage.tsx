import EmailOutlined from '@mui/icons-material/EmailOutlined';
import LockOutlined from '@mui/icons-material/LockOutlined';
import ShieldOutlined from '@mui/icons-material/ShieldOutlined';
import { zodResolver } from '@hookform/resolvers/zod';
import {
  Alert,
  Box,
  Button,
  CircularProgress,
  Divider,
  InputAdornment,
  Stack,
  TextField,
  Typography,
} from '@mui/material';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Navigate, useLocation, useNavigate } from 'react-router-dom';
import { useForm } from 'react-hook-form';
import { ApiClientError } from '../../api/client';
import { getAuthConfig, getOidcLoginUrl, getSetupStatus, login } from './api';
import { AuthLayout } from './AuthLayout';
import { loginSchema, type LoginFormValues } from './schemas';
import { safeReturnPath } from './returnPath';

const OIDC_ERROR_MESSAGES: Record<string, string> = {
  access_denied: '你已取消单点登录授权。',
  unmapped: '该身份尚未绑定到知产本地账户，请先在混合模式下使用管理员密码登录后完成绑定。',
  invalid_state: '单点登录状态校验已失效或过期，请重新发起登录。',
  provider_unavailable: '身份提供方暂不可用，请稍后重试。',
  oidc_disabled: '当前环境未启用单点登录。',
  callback_failed: '单点登录回调验证失败，请稍后重试。',
};

export function LoginPage() {
  const navigate = useNavigate();
  const location = useLocation();
  const returnTo = safeReturnPath((location.state as { returnTo?: unknown } | null)?.returnTo);
  const queryClient = useQueryClient();
  const setupStatus = useQuery({ queryKey: ['setup-status'], queryFn: getSetupStatus, retry: 1 });
  const authConfig = useQuery({
    queryKey: ['auth', 'config'],
    queryFn: getAuthConfig,
    retry: 1,
    staleTime: 60_000,
  });
  const form = useForm<LoginFormValues>({
    resolver: zodResolver(loginSchema),
    defaultValues: { email: '', password: '' },
  });
  const mutation = useMutation({
    mutationFn: login,
    onSuccess: async (user) => {
      queryClient.setQueryData(['auth', 'me'], user);
      await navigate(returnTo, { replace: true });
    },
  });

  if (setupStatus.data?.requires_setup) return <Navigate to="/setup" replace />;

  const oidcErrorCode = new URLSearchParams(location.search).get('oidcError');
  const oidcErrorMessage = oidcErrorCode
    ? (OIDC_ERROR_MESSAGES[oidcErrorCode] ?? OIDC_ERROR_MESSAGES.callback_failed)
    : undefined;
  const errorMessage = mutation.error instanceof ApiClientError ? mutation.error.message : undefined;
  const oidcEnabled = Boolean(authConfig.data?.oidcEnabled);
  const passwordLoginEnabled = authConfig.data ? authConfig.data.passwordLoginEnabled : true;
  const providerName = authConfig.data?.oidcProviderName || 'Pocket ID';

  return (
    <AuthLayout>
      <Typography variant="overline" sx={{ color: 'primary.main', fontWeight: 700 }}>欢迎回来</Typography>
      <Typography component="h1" variant="h4" sx={{ mt: 1, fontSize: 30 }}>登录知产</Typography>
      <Typography sx={{ mt: 1, color: 'text.secondary', fontSize: 14 }}>继续查看和维护你的资产快照。</Typography>
      <Stack spacing={2} sx={{ mt: 4 }}>
        {oidcErrorMessage && <Alert severity="error">{oidcErrorMessage}</Alert>}
        {oidcEnabled && (
          <Button
            component="a"
            href={getOidcLoginUrl(returnTo)}
            variant="contained"
            size="large"
            fullWidth
            startIcon={<ShieldOutlined />}
            sx={{ minHeight: 46 }}
          >
            使用 {providerName} 登录（Passkey）
          </Button>
        )}
        {oidcEnabled && passwordLoginEnabled && (
          <Divider sx={{ fontSize: 12, color: 'text.secondary' }}>或使用本地账号密码</Divider>
        )}
        {passwordLoginEnabled && (
          <Box component="form" onSubmit={form.handleSubmit((values) => mutation.mutate(values))} noValidate>
            <Stack spacing={2}>
              {errorMessage && <Alert severity="error">{errorMessage}</Alert>}
              <TextField
                label="邮箱地址"
                autoComplete="email"
                autoFocus={!oidcEnabled}
                error={Boolean(form.formState.errors.email)}
                helperText={form.formState.errors.email?.message}
                {...form.register('email')}
                slotProps={{ input: { startAdornment: <InputAdornment position="start"><EmailOutlined fontSize="small" /></InputAdornment> } }}
              />
              <TextField
                label="密码"
                type="password"
                autoComplete="current-password"
                error={Boolean(form.formState.errors.password)}
                helperText={form.formState.errors.password?.message}
                {...form.register('password')}
                slotProps={{ input: { startAdornment: <InputAdornment position="start"><LockOutlined fontSize="small" /></InputAdornment> } }}
              />
              <Button
                type="submit"
                variant={oidcEnabled ? 'outlined' : 'contained'}
                size="large"
                disabled={mutation.isPending}
                sx={{ minHeight: 46 }}
              >
                {mutation.isPending ? <CircularProgress aria-label="正在登录" size={22} color="inherit" /> : '登录'}
              </Button>
            </Stack>
          </Box>
        )}
      </Stack>
      <Stack direction="row" spacing={1.25} sx={{ mt: 3, p: 1.5, bgcolor: 'background.default', borderRadius: 2, alignItems: 'center' }}>
        <ShieldOutlined color="primary" fontSize="small" />
        <Box><Typography sx={{ fontSize: 12, fontWeight: 650 }}>私有单用户系统</Typography><Typography sx={{ fontSize: 11, color: 'text.secondary' }}>系统不开放公开注册</Typography></Box>
      </Stack>
    </AuthLayout>
  );
}
