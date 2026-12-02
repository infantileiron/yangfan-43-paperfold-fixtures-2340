# 尺屿纸艺·折页短单压机班次排程

制版员按班次分钟换模、走台、交样，逾时单交下一班处理。

尺屿纸艺的 8 人打样组共用一台手压机，短单在同一班次交样。打样员登记纸材试折和夹具试条，制版员按交样时限、压次预算及换模耗时调度单工位。

- 近似纸厚的折页可能因槽宽和回弹不符而卡页。
- 工位同时消耗当班分钟和每套夹具的压次余额。

**上游** 试折轮廓、夹具压次余额和短单交样时限

**下游** 制版员按班次分钟换模、走台、交样，逾时单交下一班处理。

## 业务接口

| 模块 | 接口 |
|---|---|
| 试折轮廓与短单工票 | `GET /api/datasets` 查询，`POST /api/datasets` 按内容哈希登记 CSV |
| 单压机班次计划 | `POST /api/runs` 提交异步计算（可选 `supplement_quota` 当班补测额度），`GET /api/runs/{id}` 读取状态、结果和指标 |
| 交样可行性 | `GET /api/domain/crease-press-board/{run_id}` 提供下游结构化数据（含 `deferred[].reason`、`quota`、`supplements`），`GET /api/runs/{id}/csv` 导出明细 |
| 实测回传再判 | `POST /api/runs/{id}/feedback` 回传补测实测（精确值或更窄区间），收窄范围并用同一额度台账重新判定 |
| 换模与走台班次表 | `POST /api/runs/{id}/review` 复核签发，`GET /api/runs/{id}/handoff.csv` 导出已签发项目 |
| 审计 | `GET /api/audit` 读取导入、计算、签发、退回、实测回传记录 |

## 模型与输入

**Affinity Propagation 消息传递聚类与单工位排产**

按机械允差标准化五个截面量，以负平方距离迭代消息，选择真实试条作代表。在同族且满足逐列允差的候选夹具中对照剩余压次和交样时限。任务按业务优先级和时限进入单机序列，换模占用对应夹具的调机分钟，续用夹具免调机。每压次两分钟。运行重新规划本班；消息传递未收敛时停止签发。

| CSV 字段 | 含义 | 格式 |
|---|---|---|
| `sample_id` | 记录编号 | text |
| `split` | 用途 | 历史试条 / 夹具 / 待排单 |
| `thickness` | 纸叠厚度 mm | 0.1–3 |
| `channel` | 槽宽 mm | 0.2–8 |
| `depth` | 压线深度 mm | 0.05–2 |
| `rebound` | 折后回弹 ° | 1–65 |
| `offset` | 折脊偏移 mm | 0–2 |
| `presses` | 夹具压次余额或短单压次 | 1–60 · 可空 |
| `priority` | 短单优先级 | 1–5 · 可空 |
| `setup` | 换模分钟，仅夹具行 | 1–30 · 可空 |
| `due` | 班次内交样分钟，仅短单行 | 2–120 · 可空 |

运行参数 `preference_quantile` 默认 0.52，范围 0.2–0.8。较高偏好倾向保留更多分族。

数据不足或输入口径不成立时，任务返回 `failed` 及诊断信息。演示使用固定种子；可用数据版本 SHA-256、运行参数与依赖版本复现。

## 范围截面、候选族与补测额度

短单的五个截面量（厚度、槽宽、压线深度、回弹、折脊偏移）有些只量出范围。范围单元格可写 `0.42~0.68`、`0.42-0.68`、`[0.42, 0.68]`、`0.42至0.68` 等（端点仍受各列 min/max 约束，下界不得大于上界）；点值仍写普通数字。消息传递分族在标准化中点上进行，但排程判定不拿中点直接分族：

1. **找全可能的族**：以历史试条经 Affinity Propagation 选出的真实代表为族，按每列机械允差（标准化半径 1）的允差带与区间盒求交，列出全部候选族及候选编号。
2. **全范围才排**：只有当最近族代表在整个区间内唯一不变（对距离平方差做端点最小化验证），且同族同一夹具在区间每一端点都满足五列逐列允差时，才把该单按优先级/时限序列排入单机；压次不足、交样超时仍分别落 `压次不足`、`交样超时`。
3. **跨族单最多补测一项**：对每个候选截面列计算 minimax 得分——补测该列得到精确值后，最坏情况下仍存活的候选族数；选择“最坏情况下排除候选族最多”的列（并列取标准化区间更宽者，再按五列固定顺序）。结果行 `supplement` 与交接单 `supplements` 带完整打分表。
4. **当班额度共享且并发安全**：`src/business/supplement.py` 的 `ShiftQuota` 以锁内“检查-扣减”保证并发领用不超额；领用键为 `supplement:<sample_id>`，重试返回原记录（`replayed=true`）不重复扣；额度快照可序列化并恢复，供实测回传后的重判续用同一台账。运行参数 `supplement_quota`（`POST /api/runs` 可选，缺省取 `profile.json` 的 `supplement_quota.default=4`）。
5. **等待不挡确定单**：领到额度的跨族单决定为 `待补测`，不进入压机时钟与夹具占用；已确定的点值/窄范围单仍按原序列排产，时钟与换模续用规则不变。
6. **实测回传再判**：`POST /api/runs/{id}/feedback` 收 `measurements`（`{sample_id, field, value}` 或 `{sample_id, field, lo, hi}`），与登记区间取交集收窄后，用恢复的额度台账重新 `analyze` 并刷新产物；已签复核的运行返回 409。回传后能全范围合用的照常排产；每单只允许一项补测，仍不合用或当初未领到额度的单落 `独立试压`，并在 `GET /api/domain/crease-press-board/{run_id}` 的 `deferred[].reason` / 结果行 `reason`、`reason_code` 中写明缘由（`SUPPLEMENT_PENDING`、`QUOTA_DENIED`、`SUPPLEMENT_STILL_UNFIT`、`NO_CANDIDATE_FAMILY` 等）。

固定区间场景（36 条历史试条、3 套夹具、7 张含范围短单）在 `src/business/scenario.py`，可直接运行：

```bash
cd backend
python -m scripts.range_demo 2   # 参数为当班补测额度
python -m pytest tests -q         # 43 个用例：区间解析、额度并发/幂等、策略、CSV 往返、HTTP 全链路
```

## 启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl -fsS http://127.0.0.1:19532/healthz
```

API `http://127.0.0.1:19532`，OpenAPI 入口 `/docs`，数据库端口 `18032`（loopback）。
网关、FastAPI、计算 worker、PostgreSQL 16、Redis 均由 Compose 管理。SQLAlchemy 负责持久化，scikit-learn/NumPy 与 SciPy 用于计算。

默认演示账号的邮箱为 `analyst@demo.local`、`reviewer@demo.local` 和 `viewer@demo.local`，统一密码 `Yangfan-demo-2026`。

| 角色 | 权限 |
|---|---|
| 分析员 `analyst` | 导入 CSV、提交计算、读取结果与导出 |
| 复核员 `reviewer` | 检查业务结果、签发或退回复核 |
| 观察员 `viewer` | 读取数据、计算、交接与审计 |

```bash
curl -fsS http://127.0.0.1:19532/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"analyst@demo.local","password":"Yangfan-demo-2026"}'
```

携带返回的 `token`，以 `Authorization: Bearer <token>` 访问业务接口。

## 演示班次

种子数据 `尺屿纸艺_crease-press-board_2026-11-29.csv` 的文件可从数据版本接口导出。

1. 导入 尺屿纸艺_crease-press-board_2026-11-29.csv，核对历史试条、夹具余次与短单交样时限。
2. 运行消息传递计划，检查连续走台免换模和预留压次。
3. 回看逾时、压次不足与独立试压的未排单项，签发本班工票。

## 维护

- 在容器内重播 seed，执行 `docker compose exec -T backend python -m scripts.seed_demo`。同内容只登记一次。
- 本地开发可安装 `backend/requirements.txt`，进入 `backend/` 后为 API 与 worker 设置相同的数据库和 Redis 连接，再分别运行 `uvicorn src.main:app` 和 `python -m src.worker`。
- `backend/src/business` 存放数据生成、核心算法和业务交接，`models/routes/services` 管理存储、认证、任务和复核，`scripts/seed_demo.py` 与 `migrations` 负责初始化。
- `BACKEND_PORT`、`DB_PORT` 控制本机端口，`SEED_DEMO` 控制启动演示数据，`DB_PASSWORD` 和 `JWT_SECRET` 配置连接与签名。部署时使用独立签名密钥及数据库密码，并关闭演示数据。
- `Role`、`Stage`、`Decision` 位于 `src/constants/workflow.py`，用于 JWT、运行响应和复核接口。
- 停止本项目用 `docker compose down`，保留数据库与计算产物命名卷。

本项目采用 MIT 许可，详见 LICENSE。
