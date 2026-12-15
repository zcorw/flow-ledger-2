# Pocket ID / OIDC 单点登录接入与切换指南

知产（Flow-Ledger2）支持通过标准 OIDC Authorization Code Flow + PKCE（`S256`）以机密客户端（Confidential Client）方式接入 Pocket ID（Passkey），同时完整保留现有本地 `users.id`、会话体系（`auth_sessions`）、账本数据及 Rokid 眼镜设备授权。

## 安全与架构边界

- **保留本地会话**：OIDC 回调验签通过后，后端会轮换并签发原有的 `HttpOnly`、`SameSite=Lax`（生产环境 `Secure`）本地会话 Cookie `flow_ledger_session`。
- **严格显式身份绑定**：登录时仅严格按 `(oidc_issuer, oidc_subject)` 查找已有本地用户；绝不按邮箱自动匹配，绝不自动创建管理员账户。
- **不共享父域 Cookie**：知产仅维护自身主机的会话 Cookie；跨应用免重复输入凭据（如与 `PasswdMan2` 联动）完全依托共享 Pocket ID 登录态。
- **设备与后台任务不受影响**：Rokid 设备端 API（`/api/v1/receipt-devices/*`）与后台定时任务不经过浏览器 OIDC 流程。

## 环境变量说明（仅限后端）

严禁将真实密钥提交到仓库，也严禁将 `OIDC_CLIENT_SECRET` 暴露给前端。

| 变量名 | 默认值 | 说明 |
| --- | --- | --- |
| `AUTH_MODE` | `local` | `local`（仅本地密码）、`hybrid`（密码 + OIDC 并行，用于过渡绑定）、`oidc`（纯 OIDC，禁用本地密码登录与改密）。 |
| `OIDC_ISSUER` | `""` | OIDC 发行方地址（生产环境必须为 `https://`，例如 `https://id.example.com`）。 |
| `OIDC_CLIENT_ID` | `""` | 在 Pocket ID 中为知产单独创建的机密客户端 ID。 |
| `OIDC_CLIENT_SECRET` | `""` | 客户端密钥，仅配置在服务端 `.env` 中。 |
| `OIDC_REDIRECT_URI` | `{APP_BASE_URL}/api/v1/auth/oidc/callback` | 在 Pocket ID 中登记的精确回调地址（禁止包含 query 或 fragment）。 |
| `OIDC_SCOPES` | `openid profile email` | 必须包含 `openid`。 |
| `OIDC_PROVIDER_NAME` | `Pocket ID` | 登录页与设置页展示的身份提供方名称。 |
| `OIDC_TIMEOUT_SECONDS` | `10` | OIDC Discovery、JWKS 与换票请求的超时秒数（1–30 秒）。 |

## 分阶段切换流程（`local` -> `hybrid` -> `oidc`）

1. **切换前备份**：
   - 在修改 `.env.production` 前，先执行数据库完整备份（`deploy/backup.sh`）并确认备份可读。
2. **阶段一：启用 `hybrid` 模式并显式绑定**：
   - 在 `.env.production` 中设置 `AUTH_MODE=hybrid` 及 `OIDC_*` 参数，重启 `backend`。
   - 使用原有本地邮箱密码登录知产，进入 **设置 → 账户资料 → Pocket ID 单点登录与会话安全**，点击 **绑定 Pocket ID 身份** 并完成 Passkey 认证。
   - 退出登录后，点击登录页的 **使用 Pocket ID 登录（Passkey）**，确认能正常进入原账户，且历史资产、开销、快照、单据与 Rokid 设备状态全部正常。
   - 与同伴应用（如 `PasswdMan2`）完成跨应用 SSO 联调验收。
3. **阶段二：人工确认后切换为 `oidc` 模式**：
   - 确认联调无误后，将 `AUTH_MODE=oidc` 写入 `.env.production` 并重启 `backend`。
   - 此时本地密码登录（`POST /api/v1/auth/login`）、修改密码（`POST /api/v1/auth/change-password`）及纯密码初始化将被后端统一拒绝（`403 PASSWORD_AUTH_DISABLED`）。

## 登出语义与紧急会话撤销

- 点击知产中的「退出登录」仅撤销当前浏览器的本地知产会话，不会自动退出 Pocket ID 全局会话或其他应用。
- 如需立即撤销知产在所有设备上的登录态，请点击设置页中的 **退出所有设备会话**（`POST /api/v1/auth/sessions/revoke-all`）。

## 紧急回退方案

若 Pocket ID 故障或需要恢复本地密码登录：
1. 将 `.env.production` 中的 `AUTH_MODE` 改回 `hybrid` 或 `local`。
2. 重启 `backend` 容器即可立即恢复原有密码登录，无需破坏性数据库回滚（原有 `password_hash` 与账本数据均完整保留）。
