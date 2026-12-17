# 知产

## Rokid 字段修改

配套后端新增 `GET /review-options`（版本 1，完整分类、启用币种及所属启用账户），`POST /review-correction` 支持可选 `targetField`，定向响应增加 `fieldOutcome`：`matched`、`unchanged`、`ambiguous`、`unmatched`。前后端均限制字段边界。有限选项先按规范化名称/别名精确匹配，再按唯一包含项及保守文字相似度匹配（至少 0.72，领先次项至少 0.15）；多项接近或否定指令需澄清，不等于通用拼音/语义匹配。自由字段沿用模型但明确目标，并丢弃其他字段修改，不写账。候选仅存内存，隐藏/退出时清除。安装原生新包前须部署这项后端增量，候选接口缺失/无效时明确失败；未传目标字段的旧请求保持原行为。 详见[单据审核](docs/receipt-review-workflow.zh-CN.md)。

[English](README.md) | **简体中文**

知产（原 Flow Ledger）是一个面向个人使用的私有资产管理 Web 应用。它以月度快照为核心，集中管理机构、账户、资产项目、历史汇率和债权债务，并将不同币种统一折算为人民币，用于查看总资产、总负债、净资产及其月度变化。

项目以月度资产快照为核心，也提供独立的每日开销记录；不连接银行或券商 API，不计算真实投资收益率。

> [!NOTE]
> flow-ledger-2 是 FlowLedger 的第二代全栈重写版本，取代了第一版前后端分离的仓库实现：
>
> - [FlowLedger-ui](https://github.com/zcorw/FlowLedger-ui) — v1 前端
> - [FlowLedger-server](https://github.com/zcorw/FlowLedger-server) — v1 后端

## 主要功能

- 首页看板：按月份查看总资产、总负债、净资产、较上月变化和外币资产占比。
- 净资产趋势：支持最近 12 个月、最近 24 个月和全部历史。
- 资产层级：按“机构 → 账户 → 项目”维护资产，账户也可以先创建、后关联机构。
- 月度快照：批量录入资产余额，自动按历史汇率折算 CNY，并支持修改单条金额与日期。
- 债权债务：通过新增、还款、调整和结清事件计算指定月份的未偿本金。
- 汇率管理：定时同步启用币种的汇率，也支持导入历史汇率。
- 每日开销按设置的基础币种显示筛选范围总计和各分类合计。每笔消费使用当天或此前最近的汇率。各分类合计四舍五入后相加得到总计，日元保留整数，人民币、美元、港币和欧元保留两位小数。缺少汇率时，总计和受影响的分类会提示暂时无法计算。原币小计和按日汇总保留原有精度。
- 导入导出：集中导入或导出主数据、历史汇率、月度快照和债权债务事件。
- 账户资料：修改管理员显示名称和密码。
- 运维能力：数据库迁移、健康检查、审计日志、生产部署和定时备份。

## 票据 OCR 与语音解析

每日开销支持手工录入和图片辅助填写。后端默认通过 Google AI Studio Gemini API（`gemini-3.8-flash`）完成票据 OCR 和语音修改解析。保留原有 OpenAI Responses 实现。两条链路共用 `AI_PROVIDER` 和 `AI_API_KEY`，通过 `OCR_MODEL`、`VOICE_CORRECTION_MODEL` 分别指定模型，两家服务使用相同变量名。眼镜沿用现有语音转写服务，将识别文字交给后端分析。

本地开发配置根目录 `.env`，生产环境配置 `deploy/.env.production`。在 [Google AI Studio](https://aistudio.google.com/apikey) 创建密钥并替换占位文字：

```dotenv
AI_PROVIDER=gemini
AI_API_KEY=your-server-gemini-key
OCR_MODEL=gemini-3.8-flash
VOICE_CORRECTION_MODEL=gemini-3.8-flash
RECEIPT_TIMEOUT_SECONDS=45
RECEIPT_REQUESTS_PER_MINUTE=6
```

密钥只放在后端环境，不使用 `VITE_` 前缀。未配置 `AI_API_KEY` 时，仍可手工录入，AI 请求返回配置错误。图片或语音转写文字会发送给选定服务商，可能产生 API 费用。原图和候选字段继续私有保存，不保存供应商原始响应或音频。字段需核对后明确保存，AI 不自动创建开销或改变资产统计。

使用 OpenAI 时，设置 `AI_PROVIDER=openai`，将 OpenAI 密钥填入 `AI_API_KEY`，并在 `OCR_MODEL`、`VOICE_CORRECTION_MODEL` 中选择 OpenAI 模型（例如保留实现使用的 `gpt-6-luna`）。原有按服务商拆分的变量及 `RECEIPT_MODEL` 不再读取，已有环境文件需迁移到这四项配置。不自动跨供应商回退。

配置修改后，本地执行 `docker compose up -d --build --no-deps --force-recreate backend`，或重启 Python 后端。本次服务商切换不需要数据库迁移或新眼镜资源包。完整配置、生产命令、验证及隐私说明见 [AI 服务配置](docs/receipt-ai-providers.zh-CN.md)。

## 单据原图

开发分支新增带版本的单据草稿（迁移 `0014_receipt_drafts`）。眼镜点击 **草稿** 将当前审核字段保存到原始单据，不创建开销。网站 **识别单据** 可筛选未入账草稿或搜索商户，继续编辑后再明确记录开销。版本校验拒绝旧页面覆盖，稳定请求 ID 保证重试幂等。包含草稿的 JSON 备份使用版本 4，仍能恢复旧版备份。

从 **每日开销 → 识别单据** 查看上传原图及识别结果，字段不全或识别失败的单据也可保留原图。保存为开销后可继续关联并查看同一原图。原始字节保存在 VPS 的 PostgreSQL 持久卷中，纳入全量备份，仅登录后的所属用户可访问，不自动记账。网页 JSON 备份包含图片（上限 64 MiB），更大的归档使用服务器全量备份。新版本部署需要迁移 `0013_receipt_originals`；此前未保存的照片无法补回。详见[原图存储说明](docs/receipt-originals.zh-CN.md)。

执行迁移 `0018_receipt_suggestions` 后，眼镜会显示匹配到的支付账户所属的机构（如已关联）。即使不写备注，新单据也会保留建议分类和账户。网页“编辑草稿”和“记录开销”均优先使用已保存的草稿，包括你手动清空的字段。

## Rokid 设备授权

开发分支新增 `POST /api/v1/receipt-devices/review-correction`，用于用户主动触发的语音修改。接收转写文本与有大小限制的当前字段，由服务端配置的模型按严格结构返回修正，并校验账户归属和启用币种；结果为带修改字段与提示的未保存候选。不保存音频或供应商原始响应，不创建开销。使用前需配套部署网站/后端和新的眼镜资源包。

手机登录后从 **设置 → 设备授权** 进入，输入眼镜授权码并明确允许收据识别。保留 `/receipt-devices` 直达地址供眼镜配对链接使用。配对码 10 分钟有效，识别专用授权长期有效，直到撤销或修改账号密码。眼镜退出 Agent 或重启后自动恢复授权，清除 Agent 数据后需重新授权。创建开销默认关闭；账户主人可核对指定设备并勾选确认后，单独开启 **允许确认入账**，每笔仍需在眼镜明确确认。此权限可单独撤销，不修改资产余额。更新眼镜前应配套部署前后端、迁移到 `0015_device_expense_grants`，并设置规范 HTTPS `APP_BASE_URL`。详见[审核流程与恢复](docs/receipt-review-workflow.zh-CN.md)和[设备协议](docs/receipt-devices.zh-CN.md)。

## 首页统计口径

- 首页只统计所选自然月内的月度快照。
- 同一项目当月有多条记录时，取日期最晚的一条。
- 项目当月没有记录时，不沿用以前月份的数据。
- 只要当月存在记录，即使机构、账户或项目当前已停用，仍计入当月资产和净资产趋势。
- 债权按月末未偿本金计入总资产，债务按月末未偿本金计入总负债。

## 技术栈

| 层级 | 技术 |
| --- | --- |
| 前端 | React 19、TypeScript、Vite、MUI、TanStack Query、ECharts |
| 后端 | FastAPI、SQLAlchemy、Alembic、Pydantic |
| 数据库 | PostgreSQL 16 |
| 定时任务 | APScheduler |
| 部署 | Docker Compose、Nginx；生产入口可选容器 Caddy 或宿主机代理 |
| 测试 | Vitest、Pytest、Playwright |

## 快速启动

### 环境要求

- Docker Engine 或 Docker Desktop
- Docker Compose v2

### 1. 创建本地配置

PowerShell：

```powershell
Copy-Item .env.example .env
```

macOS / Linux：

```bash
cp .env.example .env
```

打开 `.env`，至少替换以下配置中的示例值：

```env
SECRET_KEY=一段至少32位的随机字符串
BOOTSTRAP_TOKEN=用于首次初始化的随机令牌
POSTGRES_PASSWORD=本地数据库密码
```

如果修改了 `POSTGRES_PASSWORD`，请同步修改 `DATABASE_URL` 中的密码。

### 2. 初始化数据库并启动服务

```bash
docker compose up -d postgres
docker compose run --rm backend alembic upgrade head
docker compose up -d --build
```

查看服务状态：

```bash
docker compose ps
```

启动成功后可访问：

| 服务 | 地址 |
| --- | --- |
| Web 页面 | http://localhost:3000 |
| API 文档（开发环境） | http://localhost:8000/api/docs |
| 健康检查 | http://localhost:8000/api/v1/system/health |

停止服务：

```bash
docker compose down
```

上述停止命令会保留 PostgreSQL 数据卷。

## 初始化管理员账号

系统没有默认账号或默认密码。

1. 第一次打开 `http://localhost:3000` 时，系统会自动进入初始化页面。
2. 输入 `.env` 中设置的 `BOOTSTRAP_TOKEN`。
3. 设置管理员邮箱、显示名称和至少 12 位的密码。
4. 初始化完成后，`/setup` 入口自动失效，之后使用该邮箱和密码登录。

忘记密码时无法从环境变量找回原密码；已登录用户可以在账户资料中修改密码。

## 推荐的数据录入顺序

首次使用可以手动创建数据，也可以在“设置 → 导入、导出与恢复”中按以下顺序导入：

1. 机构、账户与项目
2. 历史汇率
3. 月度快照
4. 债权债务事件

建议先下载对应 CSV 模板并参考模板中的类型值。系统会先校验整份文件；存在业务冲突时会拒绝整批导入，避免写入部分脏数据。历史汇率会按“币种 + 日期 + 来源”更新同键记录。

## 本地开发

除 Docker 外，本地开发需要 Node.js 22、pnpm 10.33.1 和 Python 3.11。

安装前端依赖并启动开发服务器：

```bash
corepack enable
pnpm install --frozen-lockfile
pnpm dev
```

前端开发服务器默认运行在 `http://localhost:5173`，并将 `/api` 请求代理到 `http://localhost:8000`。

安装后端开发依赖并启动 API：

```bash
cd backend
python -m venv .venv
```

激活虚拟环境：

```powershell
# Windows PowerShell
.\.venv\Scripts\Activate.ps1
```

```bash
# macOS / Linux
source .venv/bin/activate
```

将 `DATABASE_URL` 设置为宿主机可以访问的 PostgreSQL 或 SQLite 地址，然后运行：

```bash
python -m pip install -e ".[dev]"
alembic upgrade head
uvicorn app.main:app --reload
```

Compose 默认没有将 PostgreSQL 端口暴露给宿主机，因此不能直接使用 `.env.example` 中主机名为 `postgres` 的连接地址启动宿主机后端；也可以继续让后端运行在 Docker 中，只在宿主机启动前端开发服务器。

## 测试与质量检查

前端：

```bash
pnpm lint
pnpm typecheck
pnpm test
pnpm build
pnpm bundle:check
```

后端：

```bash
cd backend
ruff check .
pytest
```

端到端测试：

```bash
pnpm exec playwright install chromium
pnpm e2e
```

## 项目结构

```text
Flow-Ledger2/
├── backend/                 FastAPI、数据模型、迁移和后端测试
├── frontend/                React 前端应用
├── e2e/                     Playwright 端到端测试
├── deploy/                  生产 Compose、可选代理、备份和部署脚本
├── docs/                    产品、交互、数据模型、API 和运维文档
├── prototype/               静态页面与设计原型
├── scripts/                 工程检查脚本
├── docker-compose.yml       本地开发与集成环境
└── package.json             Monorepo 前端命令入口
```

## 生产部署与备份

根目录的 `docker-compose.yml` 用于本地开发和集成测试。生产环境请使用 [deploy/README.md](deploy/README.md) 中的部署方案。部署者可以通过 `PROXY_MODE=caddy` 自动启动容器 Caddy，也可以设置 `PROXY_MODE=external`，将应用交给宿主机已有的 Nginx、Traefik 或其他代理。

GitHub Actions 会在主分支提交通过 CI、且两个 SHA 标签镜像均发布成功后部署。手动运行生产部署必须选择 `main`，会在连接 VPS 前等待同一提交的 CI 和镜像发布，最长 20 分钟。CI 失败或镜像任务缺失、被跳过时，会在修改服务器前停止。

- 可选择的 Caddy 或外部代理入口
- 生产环境变量校验
- Alembic 数据库迁移
- 健康检查
- PostgreSQL 定时备份与校验
- 恢复、发布和回滚流程

## 项目文档

- [产品总文档](docs/00-master-spec.md)
- [产品需求](docs/01-prd.md)
- [交互规范](docs/02-ux-spec.md)
- [数据模型](docs/03-data-model.md)
- [API 规范](docs/04-api-spec.md)
- [实现计划](docs/05-implementation-plan.md)
- [部署与运维](docs/06-deployment-ops.md)
- [票据 OCR 与语音 AI 配置](docs/receipt-ai-providers.zh-CN.md)
- [保留的 OpenAI 收据实现](docs/10-openai-receipts.md)
- [质量预算](docs/quality-budgets.md)

## 安全说明

- 不要提交 `.env`、生产密钥、数据库备份或导出的真实资产数据。
- 生产环境必须使用随机且足够长的 `SECRET_KEY`、`BOOTSTRAP_TOKEN` 和数据库密码。
- 不要在系统中保存完整银行卡号、券商账号、密钥或银行登录凭据，账户标识应使用脱敏尾号或自定义简称。
- 完成管理员初始化后，建议轮换 `BOOTSTRAP_TOKEN`。
