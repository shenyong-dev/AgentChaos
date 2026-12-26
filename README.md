# AgentChaos · 智能体可靠性测试平台

**Agent 说“已预约”，数据库里真的有记录吗？如果提交成功后回执丢失，再试一次会不会重复写入？**

AgentChaos 把多轮对话、工具调用、故障事件和业务快照放到同一次执行中核对。你可以在正常条件下运行用例，再注入故障，检查 Agent 如何确认、恢复和解释结果。

[项目介绍与演示](https://sheny.asia/intro/) · [六组离线回放](#六组离线回放) · [本地部署](#docker-compose-本地配置) · [外部 Agent 模板](docs/design/external-agent/runtime/registry.example.json) · [OpenAPI 契约](docs/architecture/openapi.json)

| 想测试的对象 | 从哪里开始 | 可以核对的证据 |
| --- | --- | --- |
| 场地预约 | 内置预约用例 | 预约草稿、用户确认、工具请求和 SQL 前后快照 |
| 模拟订单退款 | 内置退款用例 | 原请求标识、退款回执和独立模拟账本中的入账笔数与金额 |
| 自建 Agent | 在「Agent 管理」中配置模型连接并发布版本 | 各轮输入、模型回复、请求状态、用量和规则判定 |
| 外部 Agent | 接入通用 HTTP 服务或 Dify 应用 | 请求和回执，以及接入方提供的检索、工具与业务证据 |

## 六组离线回放

只需 Node.js（22.12 及以上的 22.x，或 24 及以上）和 npm。首次安装依赖需要联网，回放无需启动后端、配置数据库或提供模型密钥。

```powershell
git clone https://github.com/shenyong-dev/AgentChaos.git
cd AgentChaos/frontend
npm ci --no-fund --no-audit
npm run dev
```

打开 [本地离线演示](http://127.0.0.1:5173/offline-demo)。可以切换场地预约、模拟退款、自建助手、外部接入、多轮改口和评价校准六组案例。场地预约提供五步查证及 HTML、Markdown 报告导出。其余案例可以按步骤核对证据，再查看分析。回放读取保存的记录，不会创建新运行或调用模型。

如需离线携带，在 `frontend` 下运行 `npm run build:replay`，然后用浏览器打开仓库根目录下的 `.local/offline-demo/AgentChaos.html`。

![AgentChaos 从用例到复核的测试链路](docs/competition/images/flow.png)

## 工作台与报告

| 要解决的问题 | 操作 |
| --- | --- |
| 哪一轮出了问题？ | 在「结果概览」选中执行，切换回放节点，或只看需核对的步骤。 |
| 故障真的触发了吗？ | 打开「链路诊断」，对照输入、回执和错误信息，定位对应的原始事件。 |
| 任务是否完成？ | 将「判定结果」与业务快照交叉核对。执行结束、规则通过、任务达成分别记录，证据不足时保留未知。 |
| 新版本是否退化？ | 在「缺陷与报告」查看趋势、有效样本与故障分布。比较前核对版本、用例、种子和运行限制。 |
| 如何复现失败？ | 从运行证据复用条件做故障对照，或将失败对话提炼为用例，审核后复验。 |

小狐狸测试助手可以结合当前用例和执行证据回答追问，提供记录入口。明确要求运行指定用例时，预检通过后可能直接创建任务并产生费用。原请求结果未知时，先查证回执，避免重复提交。

**选择安装方式**　用 Docker Compose 启动完整平台，或按[本机开发配置](#本机开发配置)分别准备服务。已有数据库请先阅读[升级说明](#已有库升级与-sql-包维护)。

## 环境要求

| 组件 | 要求或已验证环境 |
| --- | --- |
| Python | 3.12，后端依赖锁为 `backend/uv.lock` |
| Node.js | `^22.12.0` 或 `>=24.0.0`，前端使用 `package-lock.json` |
| MySQL | SQL 包已验证 8.0.39；依赖 JSON、CHECK、触发器及 `utf8mb4_0900_ai_ci`，不能直接用于 MariaDB/SQLite |
| Redis | 必须支持 JSON 和 Search，只有 PING 成功不够 |
| 执行服务 | Celery Worker、Dispatcher；团队 Windows 脚本使用已配置的 Docker Linux 引擎 |
| 模型 | 服务端 DeepSeek API；真实调用需要对应角色的授权和持久账本 |

本机开发可分别启动 API、前端、MySQL 和 Redis。Windows 团队脚本使用 `D:\RedisSearch` 与现有 Docker Linux 引擎。希望统一运行服务时，可按下节配置根目录 Compose。

## Docker Compose 本地配置

以下步骤在新的 PowerShell 终端执行。已克隆仓库时直接进入项目根目录，跳过前两行。Windows 使用 Docker Desktop 的 Linux 容器，推荐启用 WSL 2 后端。从项目根目录打开 PowerShell，先确认引擎返回 `linux`，再生成项目专用的 `.env`。[Docker Desktop 配置说明](https://docs.docker.com/desktop/features/wsl/)

```powershell
git clone https://github.com/shenyong-dev/AgentChaos.git
cd AgentChaos
docker compose version
docker info --format '{{.OSType}}'
python scripts/init_env.py
```

新生成的 `.env` 含独立的 MySQL、Redis 和演示账号密码。保留 `MYSQL_DATABASE=agentchaos`，与根目录 [compose.yaml](compose.yaml) 中的初始化库一致。API、Worker 和 Dispatcher 在容器内通过 `mysql:3306` 和 `redis:6379` 访问依赖。需要修改宿主机端口时，在 `.env` 配置下列字段。

| 字段 | 默认宿主机端口 | 用途 |
| --- | --- | --- |
| `FRONTEND_PORT` | `5173` | 页面与同源 API 代理 |
| `API_PORT` | `8000` | 直接访问 API 与接口文档 |
| `COMPOSE_MYSQL_PORT` | `13306` | 本机数据库客户端 |
| `COMPOSE_REDIS_PORT` | `16379` | 本机 Redis 客户端 |

**首次初始化。** 先启动数据服务，等健康检查通过。MySQL 和 Redis 数据分别写到当前检出目录的 `.local/compose/mysql` 和 `.local/compose/redis`。使用已有工作库时，请按[升级说明](#已有库升级与-sql-包维护)操作。

```powershell
docker compose config --quiet
docker compose up -d --wait mysql redis
docker compose build api
```

初始化容器用只读挂载取得 SQL 文件和脚本。以下三条初始化命令依次执行，每一步成功后再继续。演示用例的准备过程见[SQL 文件与初始化](#sql-文件与初始化)。[Docker Compose 单次任务说明](https://docs.docker.com/reference/cli/docker/compose/run/)

```powershell
$repo = (Get-Location).Path.Replace('\', '/')
$initMounts = @(
    '--volume', "${repo}/backend/scripts:/workspace/AgentChaos/backend/scripts:ro",
    '--volume', "${repo}/database:/workspace/AgentChaos/database:ro"
)
docker compose run --rm --no-deps @initMounts api python scripts/database_setup.py import-schema --empty-database
docker compose run --rm --no-deps @initMounts api python scripts/database_setup.py prepare-demo --reference-data
docker compose run --rm --no-deps @initMounts api python scripts/database_setup.py verify
```

**启动并核对。** `worker` profile 会把 Worker 和 Dispatcher 一起启动。前端默认入口是 `http://127.0.0.1:5173`，用 `demo_operator` 或 `demo_reviewer` 登录，密码是本机 `.env` 中的 `DEMO_SEED_PASSWORD`。

```powershell
docker compose --profile worker up -d --build
docker compose --profile worker ps
Invoke-RestMethod http://127.0.0.1:8000/api/v1/health
```

进入「工程环境」检查数据库、Redis 的 JSON 与 Search 模块、Worker 和 Dispatcher 回执。真实模型需按[模型权限与云端](#模型权限与云端)配置后再调用。Linux 宿主使用绑定目录时，应用容器以 UID 10001 运行，应给该用户 `.local` 和 `.cache/jieba` 的写权限。

```powershell
docker compose --profile worker logs --tail 80 api worker dispatcher
docker compose --profile worker stop
```

确认运行结束后再停止，绑定目录会保留数据库、Redis 和实验记录。团队云端使用 [deploy/cloud/compose.yaml](deploy/cloud/compose.yaml)，由维护者提供对应镜像和私有环境配置。

管理员可在「平台管理 → 登录日志」查看登录活动。现有库通过 Alembic 升级，新记录自升级后开始采集。日志保留最近 90 天，由调度服务定期清理。

公网地点使用本地 IP 地区库估算。下载并核对解压后的校验和，将 MMDB 放到 `.local/geoip/dbip-city-lite.mmdb`。团队云端对应宿主的 `/opt/agentchaos/data/geoip/dbip-city-lite.mmdb`，需对 API 容器可读。也可用 `LOGIN_GEOIP_DB_PATH` 配置其他路径。查不到的地点显示「地点未识别」。[DB-IP City Lite 下载与校验](https://db-ip.com/db/download/ip-to-city-lite)

## 本机开发配置

```powershell
git clone https://github.com/shenyong-dev/AgentChaos.git
cd AgentChaos
python scripts/init_env.py
cd backend
uv sync --locked --python 3.12
cd ../frontend
npm ci --no-fund --no-audit
cd ..
```

`init_env.py` 只在 `.env` 不存在时创建配置和随机密码，不覆盖既有文件、不打印密码。填写实际 MySQL、Redis 地址和凭据；团队本机 Redis 为 `16380`，模板默认端口不代表运行时已安装。API 密钥只能放服务端，不能放 `VITE_*` 或提交到仓库。

由维护者新建独立数据库（例如 `agentchaos_demo`），给专用账号配置该库的建表、触发器和运行读写权限，将连接填入 `.env` 的 `MYSQL_*` 字段。不要将演示导入指向工作库或云端历史库。

```sql
CREATE DATABASE agentchaos_demo
  CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
```

## SQL 文件与初始化

| 文件 | 内容 |
| --- | --- |
| `database/schema.sql` | 从 Alembic 迁移生成，含 22 张业务表及 `alembic_version`，修订 `20261210_0015` |
| `database/demo_data.sql` | 4条预约参考用例、8条退款参考用例、6项故障；不含密码、历史运行、订单或独立标签 |
| `database/verify.sql` | 只读核对版本、账号角色、自建 Agent 模型连接与会话、用例、故障和空历史 |
| `database/manifest.json` | SQL SHA256、迁移源指纹及预期数量 |

**建表 SQL 仅用于新空库。已有库使用迁移或原备份恢复，不能重复灌表。MySQL DDL 不支持整包事务回滚，出错须停止检查，不要忽略错误或使用 `--force` 继续。**

演示材料是开发者参考种子，不是新完成的真人独立标注。预约使用 `DEMO-T13-*` 新编号，退款沿用 `T18-*` 参考目录；技术上的 `approved` 和审核种子账号不代表真人做过新的审核。已有环境中的用例数量可能与起步数据不同。

### 推荐导入方式

先确认 `.env` 指向新空库，从项目根目录执行：

```powershell
cd backend
.venv\Scripts\python.exe scripts/database_setup.py import-schema --empty-database
.venv\Scripts\python.exe scripts/database_setup.py prepare-demo --reference-data
.venv\Scripts\python.exe scripts/database_setup.py verify
```

三步依次执行：

1. 核对 SQL 指纹、实际检查库为空，导入 `schema.sql`，拒绝覆盖已有表。
2. 用本机私有 `DEMO_SEED_PASSWORD` 创建 `demo_operator`、`demo_reviewer`，初始化规则和三个房间，导入 `demo_data.sql`，登记两个对象的当前源码版本。
3. 检查迁移结构、12条用例哈希、6项故障、账号角色，以及工作台里两个当前可执行对象。

成功回执应显示选中的数据库名、修订 `20261210_0015`、`targets: 2`、`development_cases: 12`、`fault_profiles: 6`、`model_calls: 0`。导入不启动服务、不调用模型、不创建测试运行。重复准备不会覆盖、清空或重置已有数据。

需要登录「平台管理」时，可在 `backend` 的终端执行 `.venv\Scripts\python.exe scripts/manage_db.py create-admin`。默认账号为 `demo_admin`，可用 `--username` 指定账号。按提示输入两次独立管理员密码，使用 12–128 个字符，并与演示账号密码区分。创建后可继续执行只读的 `database_setup.py verify`。

### 手工导入方式

需要直接使用 SQL 文件时，按以下顺序操作，**不再重复执行上面的 `import-schema` 或 `prepare-demo`**：

1. 在 MySQL Workbench 选中新空库，打开并完整执行 `database/schema.sql`。脚本含 `DELIMITER`，不能按每个分号机械拆开触发器。
2. `.env` 指向同一个库，在 `backend` 执行 `.venv\Scripts\python.exe scripts/manage_db.py seed`，使用私有随机密码创建账号、规则和房间。
3. 回到同一个数据库，完整执行 `database/demo_data.sql`。数据文件依赖第2步的审核种子账号。
4. 在 `backend` 执行 `.venv\Scripts\python.exe scripts/database_setup.py finalize-demo --reference-data`，核对导入材料并登记实际源码版本；否则退款对象和当前版本未必出现在选择器。
5. 执行 `database_setup.py verify`，并可在客户端运行 `database/verify.sql`。

MySQL 命令行也可在连接到目标库后使用 `SOURCE`，路径替换为实际项目位置：

```sql
SOURCE D:/AgentChaos/database/schema.sql;
-- 先完成 Python seed，再执行下一行
SOURCE D:/AgentChaos/database/demo_data.sql;
SOURCE D:/AgentChaos/database/verify.sql;
```

SQL 不包含账号密码、`CREATE USER`、固定 `USE` 或 `CREATE DATABASE`；由维护者选择数据库和身份。

### 已有库升级与 SQL 包维护

已有库先备份，再在 `backend` 执行：

```powershell
.venv\Scripts\python.exe scripts/manage_db.py migrate
.venv\Scripts\python.exe scripts/manage_db.py check
```

`seed` 遇到不同的已有密码或规则会拒绝覆盖。SQL 与 Alembic 是两种建表入口；SQL 已包含迁移版本，无需重复从零建表，后续仍可正常迁移。

维护 SQL 交付包时，在 `backend` 执行下列命令。生成过程只读迁移和公开参考材料，不连接或导出工作数据库：

```powershell
.venv\Scripts\python.exe scripts/export_database_sql.py
.venv\Scripts\python.exe scripts/export_database_sql.py --check
```

SQL 不能恢复 Redis 检查点、模型授权账本、未知请求、退款 SQLite 历史或私有附件。完整恢复须使用相互匹配的组件备份，不能用新空库解释原结果0笔。

## 已配置 Windows 环境的启动与停止

先确认 MySQL、Redis 外部运行时和 Docker Linux 引擎可用，在项目根目录执行：

```powershell
powershell -File scripts/start-redis.ps1
powershell -File scripts/start-dev.ps1
powershell -File scripts/workers.ps1 -Action status
powershell -File scripts/workers.ps1 -Action start
```

前端 `http://127.0.0.1:5173`，API `http://127.0.0.1:8000`，本机接口文档 `/docs`。用 `demo_operator` 或 `demo_reviewer` 登录，密码来自本机 `.env` 的 `DEMO_SEED_PASSWORD`。云端凭据另行提供。

开发时统一用 `scripts/start-dev.ps1` 启动。5173 代理到同一个 8000，脚本会核对代理与 API 的接口清单。Vue 组件保存后热更新，后端应用和参考 Agent 的源码改动由 Uvicorn 重载。旧启动进程或环境变量有变化时，在项目根目录执行 `powershell -File scripts/start-dev.ps1 -Restart`。涉及实际任务时，源码和登记版本还须与 Worker 匹配。

进入“工程环境”重新检测，核对 API、数据库、Redis 模块、匹配源码/数据库/队列的 Worker 回执及 Dispatcher 扫描。仅进程存在不代表就绪。

```powershell
powershell -File scripts/workers.ps1 -Action logs
powershell -File scripts/workers.ps1 -Action status
# 确认没有在途任务或未知提交后再停止
powershell -File scripts/workers.ps1 -Action stop
powershell -File scripts/stop-dev.ps1
```

`stop-dev` 只停止其管理的 API 和前端，不删除数据库。端口冲突时先核对归属，不自动杀死其他进程。

## 完成第一次测试

1. **核对版本**。在「对象与版本」检查当前源码与配置。源码变化后需登记匹配版本，API 和 Worker 应使用相同代码。
2. **选择用例**。从「开发用例库」选一条已审核的用例，进入「测试工作台」。也可以在「Agent 测试」中保存对话作为个人开发用例。
3. **建立基线**。先选择一次执行、无故障，核对模型来源、预算与时限。预检通过后确认创建，检查 Worker 是否已领取执行。
4. **核对结果**。从「结果概览」进入「链路诊断」，再检查「调用轨迹」和「判定结果」。遇到业务确认时，先核对草稿和操作对象。
5. **做故障对照**。复用原运行条件，选择适用的故障再执行一次。先检查故障是否触发，再比较恢复过程、最终回复和业务数据变化。

AI 生成的候选用例经审核后进入开发库。AI 辅助评价与规则结论分别展示，可在「辅助评价与校准」核对独立标注与分歧。

## 模型权限与云端

- **平台模型**由部署方配置和付费。新环境默认关闭付费调用。根据 [.env.example](.env.example) 配置模型、服务端开关及对应角色的预算和授权。聊天、执行、生成、评判和助手分别检查调用条件。
- **个人模型**可从顶部工具栏配置，调用费用计入对应厂商账户。API 与 Worker 需要共用稳定的 `HOSTED_MODEL_ENCRYPTION_KEY`。首次初始化会生成该密钥，已有连接的环境请妥善备份原值。
- **数据恢复**需要同时保留 MySQL、Redis、退款 SQLite、私有配置与授权记录。请勿清空 Redis 重置额度。项目用量估算仅供参考，实际费用以供应商账单为准。
- **云端部署**参考 [部署配置](deploy/cloud/)。账号、私有镜像和生产密钥由维护者单独管理。

## 验证范围与材料

在项目根目录执行以下检查。后端自检比对 SQL 包、OpenAPI、接口结构与四类适配器，前端构建包含 TypeScript 类型检查。

```powershell
cd backend
.venv\Scripts\python.exe scripts/self_check.py
cd ../frontend
npm run build
cd ..
```

集成测试需要独立的 MySQL 测试库与 Redis JSON/Search 实例。[负载测试](backend/tests/test_workload.py)覆盖批量执行、游标续读、重复请求和长对话重连。它使用离线模型替身，不能据此估算真实模型的吞吐量或费用。

[历史实验材料](docs/evidence/)包含规则评估、构造缺陷、故障配对与人工复核记录。T16 两版各执行 160 次，规则分别通过 146 次和 145 次，尚无证据表明 V1 整体改善。T17B 的 12 条受控样本用于观察裁判行为。T19 真人对照提前结束，无法据此判断助手对效率的影响。

## 仓库结构

```text
backend/app/          API、Agent、领域工具、执行、证据和复核
backend/alembic/      迁移和不可变约束
backend/scripts/     初始化、SQL生成和导入工具
backend/tests/       控制与隔离集成测试
frontend/src/        页面、组件、主题和类型
database/            SQL和文件指纹
datasets/            公开候选材料及分区
knowledge/           自建预约规则
scripts/             本机启动停止与执行服务管理
deploy/cloud/        团队云端配置
docs/competition/images/ 平台界面、架构和测试链路插图
docs/evidence/       历史实验摘要及公开证据
```

源码和依赖分别以实际工作区、锁文件为准。`.env`、API密钥、私钥、私有备份及未公开真人记录不纳入提交。
