import LockResetOutlined from '@mui/icons-material/LockResetOutlined';
import LogoutOutlined from '@mui/icons-material/LogoutOutlined';
import SaveOutlined from '@mui/icons-material/SaveOutlined';
import ShieldOutlined from '@mui/icons-material/ShieldOutlined';
import { zodResolver } from '@hookform/resolvers/zod';
import {
  Alert,
  Avatar,
  Box,
  Button,
  Chip,
  CircularProgress,
  Paper,
  Snackbar,
  Stack,
  TextField,
  Typography,
} from '@mui/material';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { useForm } from 'react-hook-form';
import { useLocation, useNavigate } from 'react-router-dom';
import { ApiClientError } from '../../api/client';
import {
  changePassword,
  getAuthConfig,
  getMe,
  revokeAllSessions,
  startOidcBind,
  unbindOidc,
  updateProfile,
} from '../auth/api';
import {
  passwordChangeSchema,
  profileSchema,
  type PasswordChangeFormValues,
  type ProfileFormValues,
} from './accountProfileSchemas';

const OIDC_BIND_ERRORS: Record<string, string> = {
  access_denied: '已取消身份绑定授权。',
  already_bound: '该身份已绑定到其他账户，无法重复绑定。',
  invalid_state: '绑定状态已过期或会话已变化，请重新发起绑定。',
  provider_unavailable: '身份提供方暂不可用，请稍后重试。',
  callback_failed: '身份绑定校验失败，请稍后重试。',
};

function accountError(error: unknown): string | undefined {
  if (!error) return undefined;
  return error instanceof ApiClientError ? error.message : '操作失败，请稍后重试';
}

export function AccountProfileSettings() {
  const queryClient = useQueryClient();
  const location = useLocation();
  const navigate = useNavigate();
  const [notice, setNotice] = useState<string>();
  const userQuery = useQuery({ queryKey: ['auth', 'me'], queryFn: getMe, retry: false });
  const authConfigQuery = useQuery({
    queryKey: ['auth', 'config'],
    queryFn: getAuthConfig,
    retry: 1,
    staleTime: 60_000,
  });
  const profileForm = useForm<ProfileFormValues>({
    resolver: zodResolver(profileSchema),
    defaultValues: { displayName: '' },
  });
  const passwordForm = useForm<PasswordChangeFormValues>({
    resolver: zodResolver(passwordChangeSchema),
    defaultValues: { currentPassword: '', newPassword: '', confirmPassword: '' },
  });
  const resetProfile = profileForm.reset;

  useEffect(() => {
    if (userQuery.data) resetProfile({ displayName: userQuery.data.display_name });
  }, [resetProfile, userQuery.data]);

  const profileMutation = useMutation({
    mutationFn: updateProfile,
    onSuccess: (user) => {
      queryClient.setQueryData(['auth', 'me'], user);
      profileForm.reset({ displayName: user.display_name });
      setNotice('显示名称已更新');
    },
  });
  const passwordMutation = useMutation({
    mutationFn: changePassword,
    onSuccess: (user) => {
      queryClient.setQueryData(['auth', 'me'], user);
      passwordForm.reset();
      setNotice('密码已更新，其他登录会话已退出');
    },
  });
  const bindMutation = useMutation({
    mutationFn: () => startOidcBind('/settings'),
    onSuccess: ({ authorizationUrl }) => {
      window.location.assign(authorizationUrl);
    },
  });
  const unbindMutation = useMutation({
    mutationFn: unbindOidc,
    onSuccess: (user) => {
      queryClient.setQueryData(['auth', 'me'], user);
      setNotice('已解除单点登录身份绑定');
    },
  });
  const revokeAllMutation = useMutation({
    mutationFn: revokeAllSessions,
    onSuccess: async () => {
      queryClient.clear();
      await navigate('/login', { replace: true });
    },
  });

  const user = userQuery.data;
  const authConfig = authConfigQuery.data;
  const passwordLoginEnabled = authConfig ? authConfig.passwordLoginEnabled : true;
  const oidcEnabled = Boolean(authConfig?.oidcEnabled);
  const providerName = authConfig?.oidcProviderName || 'Pocket ID';
  const searchParams = new URLSearchParams(location.search);
  const oidcBoundSuccess = searchParams.get('oidcBound') === '1';
  const oidcBindErrorCode = searchParams.get('oidcError');
  const oidcBindErrorMessage = oidcBindErrorCode
    ? (OIDC_BIND_ERRORS[oidcBindErrorCode] ?? OIDC_BIND_ERRORS.callback_failed)
    : undefined;
  const profileError = accountError(profileMutation.error ?? userQuery.error);
  const passwordError = accountError(passwordMutation.error);
  const oidcActionError = accountError(
    bindMutation.error ?? unbindMutation.error ?? revokeAllMutation.error,
  );

  return (
    <>
      <Box>
        <Typography variant="h5" component="h2" sx={{ fontWeight: 700 }}>
          账户资料
        </Typography>
        <Typography sx={{ mt: 0.5, color: 'text.secondary', fontSize: 13 }}>
          管理左侧导航中显示的管理员名称，并定期更新登录密码。
        </Typography>
      </Box>
      <Paper
        variant="outlined"
        sx={{ borderRadius: 2.5, display: 'grid', gridTemplateColumns: { xs: '1fr', md: '1fr 1fr' } }}
      >
        <Box
          component="form"
          aria-label="修改账户资料"
          noValidate
          onSubmit={profileForm.handleSubmit((values) => profileMutation.mutate(values))}
          sx={{ p: { xs: 2, md: 2.5 } }}
        >
          <Stack spacing={2}>
            <Stack direction="row" spacing={1.5} sx={{ alignItems: 'center' }}>
              <Avatar sx={{ bgcolor: 'primary.light', color: 'primary.dark' }}>
                {user?.display_name.slice(0, 1) || '?'}
              </Avatar>
              <Box>
                <Typography sx={{ fontWeight: 700 }}>基本资料</Typography>
                <Typography sx={{ color: 'text.secondary', fontSize: 12 }}>
                  邮箱作为登录账号，暂不支持修改。
                </Typography>
              </Box>
            </Stack>
            <TextField
              label="管理员邮箱"
              value={user?.email ?? ''}
              slotProps={{ input: { readOnly: true } }}
              disabled={!user}
            />
            <TextField
              label="显示名称"
              autoComplete="name"
              error={Boolean(profileForm.formState.errors.displayName)}
              helperText={profileForm.formState.errors.displayName?.message}
              disabled={!user || profileMutation.isPending}
              {...profileForm.register('displayName')}
            />
            {profileError && <Alert severity="error">{profileError}</Alert>}
            <Button
              type="submit"
              variant="contained"
              startIcon={profileMutation.isPending ? <CircularProgress aria-label="正在保存显示名称" size={16} color="inherit" /> : <SaveOutlined />}
              disabled={!user || !profileForm.formState.isDirty || profileMutation.isPending}
              sx={{ alignSelf: 'flex-start' }}
            >
              保存显示名称
            </Button>
          </Stack>
        </Box>
        <Box
          component={passwordLoginEnabled ? 'form' : 'div'}
          aria-label="修改密码"
          {...(passwordLoginEnabled
            ? {
                noValidate: true,
                onSubmit: passwordForm.handleSubmit((values) =>
                  passwordMutation.mutate({
                    currentPassword: values.currentPassword,
                    newPassword: values.newPassword,
                  }),
                ),
              }
            : {})}
          sx={{
            p: { xs: 2, md: 2.5 },
            borderTop: { xs: '1px solid', md: 0 },
            borderLeft: { xs: 0, md: '1px solid' },
            borderColor: 'divider',
          }}
        >
          <Stack spacing={2}>
            <Stack direction="row" spacing={1.25} sx={{ alignItems: 'center' }}>
              <LockResetOutlined color="primary" />
              <Box>
                <Typography sx={{ fontWeight: 700 }}>修改密码</Typography>
                <Typography sx={{ color: 'text.secondary', fontSize: 12 }}>
                  {passwordLoginEnabled
                    ? '修改后会撤销其他设备上的登录会话。'
                    : `当前已启用纯 ${providerName} 单点登录模式。`}
                </Typography>
              </Box>
            </Stack>
            {passwordLoginEnabled ? (
              <>
                <TextField
                  label="当前密码"
                  type="password"
                  autoComplete="current-password"
                  error={Boolean(passwordForm.formState.errors.currentPassword)}
                  helperText={passwordForm.formState.errors.currentPassword?.message}
                  disabled={passwordMutation.isPending}
                  {...passwordForm.register('currentPassword')}
                />
                <TextField
                  label="新密码"
                  type="password"
                  autoComplete="new-password"
                  error={Boolean(passwordForm.formState.errors.newPassword)}
                  helperText={passwordForm.formState.errors.newPassword?.message ?? '至少 12 位字符'}
                  disabled={passwordMutation.isPending}
                  {...passwordForm.register('newPassword')}
                />
                <TextField
                  label="确认新密码"
                  type="password"
                  autoComplete="new-password"
                  error={Boolean(passwordForm.formState.errors.confirmPassword)}
                  helperText={passwordForm.formState.errors.confirmPassword?.message}
                  disabled={passwordMutation.isPending}
                  {...passwordForm.register('confirmPassword')}
                />
                {passwordError && <Alert severity="error">{passwordError}</Alert>}
                <Button
                  type="submit"
                  variant="outlined"
                  startIcon={passwordMutation.isPending ? <CircularProgress aria-label="正在更新密码" size={16} /> : <LockResetOutlined />}
                  disabled={passwordMutation.isPending}
                  sx={{ alignSelf: 'flex-start' }}
                >
                  更新密码
                </Button>
              </>
            ) : (
              <Alert severity="info">
                当前环境已禁用本地密码登录，请通过 {providerName} 管理你的 Passkey 凭据。
              </Alert>
            )}
          </Stack>
        </Box>
      </Paper>
      {oidcEnabled && (
        <Paper variant="outlined" sx={{ borderRadius: 2.5, p: { xs: 2, md: 2.5 } }}>
          <Stack spacing={2}>
            <Stack
              direction={{ xs: 'column', sm: 'row' }}
              spacing={1.5}
              sx={{ alignItems: { xs: 'flex-start', sm: 'center' }, justifyContent: 'space-between' }}
            >
              <Stack direction="row" spacing={1.25} sx={{ alignItems: 'center' }}>
                <ShieldOutlined color="primary" />
                <Box>
                  <Typography sx={{ fontWeight: 700 }}>{providerName} 单点登录与会话安全</Typography>
                  <Typography sx={{ color: 'text.secondary', fontSize: 12 }}>
                    显式绑定你的外部身份后即可通过 Passkey 登录知产，现有账本与 Rokid 设备授权不受影响。
                  </Typography>
                </Box>
              </Stack>
              <Chip
                size="small"
                color={user?.oidc_bound ? 'success' : 'default'}
                label={user?.oidc_bound ? '已绑定' : '未绑定'}
              />
            </Stack>
            {user?.oidc_bound && user.oidc_issuer && (
              <Typography sx={{ fontSize: 12, color: 'text.secondary' }}>
                已绑定发行方：{user.oidc_issuer}
              </Typography>
            )}
            {oidcBoundSuccess && <Alert severity="success">已成功绑定 {providerName} 身份。</Alert>}
            {oidcBindErrorMessage && <Alert severity="error">{oidcBindErrorMessage}</Alert>}
            {oidcActionError && <Alert severity="error">{oidcActionError}</Alert>}
            <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1.5}>
              <Button
                variant={user?.oidc_bound ? 'outlined' : 'contained'}
                startIcon={
                  bindMutation.isPending ? (
                    <CircularProgress aria-label="正在跳转绑定" size={16} color="inherit" />
                  ) : (
                    <ShieldOutlined />
                  )
                }
                disabled={!user || bindMutation.isPending}
                onClick={() => bindMutation.mutate()}
              >
                {user?.oidc_bound ? `重新绑定 ${providerName} 身份` : `绑定 ${providerName} 身份`}
              </Button>
              {user?.oidc_bound && authConfig?.authMode === 'hybrid' && (
                <Button
                  variant="outlined"
                  color="warning"
                  disabled={unbindMutation.isPending}
                  onClick={() => unbindMutation.mutate()}
                >
                  解除身份绑定
                </Button>
              )}
              <Button
                variant="outlined"
                color="error"
                startIcon={<LogoutOutlined />}
                disabled={revokeAllMutation.isPending}
                onClick={() => revokeAllMutation.mutate()}
              >
                退出所有设备会话
              </Button>
            </Stack>
            <Typography sx={{ fontSize: 12, color: 'text.secondary' }}>
              退出知产仅注销本地应用会话，不会自动退出 {providerName} 全局登录态；如需紧急撤回本应用在所有设备上的会话，请点击「退出所有设备会话」。
            </Typography>
          </Stack>
        </Paper>
      )}
      <Snackbar
        open={Boolean(notice)}
        autoHideDuration={3500}
        onClose={() => setNotice(undefined)}
        message={notice}
      />
    </>
  );
}
