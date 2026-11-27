# 陶艺工坊装窑 API

用 FastAPI + SQLite 实现的装窑排程服务。启动后打开 <http://localhost:8000/docs> 即可交互演示。

## 快速启动

```bash
docker compose up --build
# 浏览器打开 http://localhost:8000/docs
```

数据持久化在命名卷 `kiln-data`（容器内 `/data/kiln.db`）。停止并清空数据：

```bash
docker compose down -v
```

本地开发（无 Docker）：

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/uvicorn app.main:app --reload
.venv/bin/pytest
```

## 业务规则

| 规则 | 实现位置 |
| --- | --- |
| 窑容量 1–30 格，默认 30 | `app/repository.py` 表约束 + `app/models.py` 校验 |
| 每窑最多登记 60 件（单次请求最多 60） | `app/service.py::register_pieces`、`PieceBatchCreate` |
| 每件填写占格数、釉号、温区（端点含） | `PieceCreate` |
| 同釉全窑共用 1 格试片，随首件入窑 | `app/domain.py::slot_usage` |
| 已装件继续占位 | 占用按全部已装件计算，不因后续确认而变化 |
| 任选未装件确认入窑 | `POST /kiln/load`，不要求按登记顺序 |
| 并发确认也计入试片且不超容量 | SQLite `BEGIN IMMEDIATE` 写事务串行化 |
| 全窑存在共用烧成温度 | 所有陶件温区交集非空（含端点） |
| 拒绝时保留原记录 | 约束校验在事务内、写入前完成；异常整笔回滚 |
| 查询给出已装件 + 最多件数的补装名单 + 补装后共用温区 | `app/domain.py::plan_backfill` |
| 查询结果取自同一装窑快照 | `app/repository.py::snapshot`（只读事务） |
| 备用探头只读试算：修正区间、整度读数范围与限制来源 | `app/domain.py::evaluate_probe_trial` |

### 关键语义

- **试片**：一个釉号在本次装窑中第一次出现时，额外占 1 格，记在该釉首件名下
  （`brings_test_tile=true`）。同釉其他件复用，不重复占格。
- **共用温度**：所有已装件与拟补装件的温区交集必须非空。交集退化成单点也算
  有共用温度（端点闭区间）。
- **补装最优**：在剩余容量（含新增试片）与共用温度约束下，使「已装件 + 补装件」
  总件数最大；并列时取占用格更少，再并列按 id 序打破平局，保证同一状态结果确定。
- **原子性**：一次 `POST /kiln/load` 携带多件时整批成功或整批拒绝，部分陶件不会
  被偷偷写入。
- **探头试算（只读）**：换备用探头后，提交在用/参比探头编号、参比的已知固定修正值
  与最多 40 条同温比对。修正值与「在用读数 − 参比读数」的上下限均按 **0.1℃ 记为
  整数**；实际温度 = 读数 + 修正值/10，每支探头在本次试算中只用一个固定修正值。
  - 单条比对（温差 d∈[da, db]，参比修正 cr）推出在用修正界
    `cr − db ≤ x ≤ cr − da`；全部比对取交集即最紧修正区间，下界 > 上界即矛盾。
  - 读数范围按当前装窑版本**实装件的共用温区** `[Tlo, Thi]` 计算：对区间内**任意**
    修正值（含端点）换算结果都必须在温区内（端点也算），整度读数范围为
    `[Tlo − ⌊L/10⌋, Thi − ⌈H/10⌉]`（L/H 为修正区间下/上界，0.1℃ 整数）。
  - 每个读数边界都回传限制它的陶件 id（共用温区对应端点的全部实装件，并列全列）
    与推出相应修正界的比对记录序号（1 起）。
  - 五种状态：`ok`、`unbounded`（无比对无法定界）、`contradiction`（比对矛盾）、
    `empty_kiln`（空窑，仍回传修正区间）、`no_usable_reading`（有界却无整度读数，
    两个理论边界与来源仍回传）。试算不写库、不递增版本。

## 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/health` | 健康检查 |
| `POST` | `/pieces` | 登记陶件：单对象、`{"pieces": [...]}` 或裸数组，单次 1–60 件 |
| `GET` | `/pieces?loaded=true\|false` | 列出陶件 |
| `GET` | `/kiln` | 装窑状态 + 补装建议 + 补装后共用温区（同一快照） |
| `POST` | `/kiln/load` | 确认入窑 `{"piece_ids": [...]}` |
| `PUT` | `/kiln/capacity` | 调整容量 `{"capacity": n}`（不得小于当前占用） |
| `POST` | `/kiln/reset` | 卸窑：已装件恢复未装，登记保留 |
| `POST` | `/kiln/probe-trial` | 备用探头只读试算：修正区间 + 整度读数范围（不写库） |

错误统一返回：

```json
{"error": {"code": "capacity_conflict", "message": "计入共用试片后超出窑容量", "details": {...}}}
```

错误码：`not_found`(404)、`capacity_conflict`、`temperature_conflict`、
`already_loaded`、`piece_limit`、`duplicate_code`（均 409）。

## 演示脚本（curl）

```bash
B=http://localhost:8000

curl -s -X POST $B/pieces -H 'content-type: application/json' -d '{"pieces":[
 {"code":"A1","slots":6,"glaze":"GLZ-A","temp_min":1180,"temp_max":1220},
 {"code":"A2","slots":4,"glaze":"GLZ-A","temp_min":1190,"temp_max":1230},
 {"code":"B1","slots":5,"glaze":"GLZ-B","temp_min":1200,"temp_max":1240},
 {"code":"B2","slots":2,"glaze":"GLZ-B","temp_min":1210,"temp_max":1250},
 {"code":"C1","slots":3,"glaze":"GLZ-C","temp_min":900,"temp_max":980}
]}'

# 入窑：A1 与 B1（各带一块 A、B 釉试片），已占 6+5+2 = 13 格
curl -s -X POST $B/kiln/load -H 'content-type: application/json' -d '{"piece_ids":[1,3]}'

# 查询：补装建议会把 A2、B2 补上（复用试片），共用温区收紧为 1210–1220
curl -s $B/kiln | python3 -m json.tool

# C1 温区 900–980 与当前 1200–1220 无交集 -> 409 temperature_conflict
curl -s -X POST $B/kiln/load -H 'content-type: application/json' -d '{"piece_ids":[5]}'

# 换备用探头：参比修正 +0.3℃（=3），两条同温比对（温差单位 0.1℃）
curl -s -X POST $B/kiln/probe-trial -H 'content-type: application/json' -d '{
  "active_probe": "PROBE-SPARE-02",
  "reference_probe": "PROBE-REF-01",
  "reference_correction": 3,
  "comparisons": [
    {"active_reading": 1203, "reference_reading": 1200, "diff_min": 2, "diff_max": 5},
    {"active_reading": 1186, "reference_reading": 1185, "diff_min": -1, "diff_max": 3}
  ]
}' | python3 -m json.tool
# -> status=ok；修正区间收紧为 0–1（0.1℃ 整数）；当前实装共用温区 1200–1220，
#    整度读数范围 1200–1219℃（上限 1220 因 +0.1℃ 修正被排除）；
#    reading_min/max 各带 limiting_piece_ids 与 limiting_evidence（比对序号从 1 起）
```

## 测试

```bash
.venv/bin/pytest            # 56 项：领域 / API / 并发 / 探头试算
```

- `tests/test_domain.py`：试片共用、端点交集、容量与温度校验、补装最优性
  （含 60 组与穷举的对拍）。
- `tests/test_api.py`：登记上限、原子拒绝、原记录保留、补装建议可落地、
  容量调整、卸窑。
- `tests/test_concurrency.py`：真实 uvicorn + 多线程并发确认（容量边界、同釉
  共享试片、温度冲突、重复确认、查询快照自洽）。
- `tests/test_probe_domain.py`：修正区间定界与并列证据、取整端点、500 组读数
  边界的穷举对拍（`test_reading_limits_cover_every_correction_in_interval`）、
  五种状态与优先级。
- `tests/test_probe_api.py`：端到端五状态、限制来源陶件/比对序号、只读不递增
  版本、422 入参校验、`/docs` 与 OpenAPI 可见。

## 设计说明

- **并发控制**：写路径使用 `BEGIN IMMEDIATE`，在事务一开始就拿 SQLite 写锁，
  容量/温度校验与写入处于同一事务，不存在「先查后写」竞态；失败整体回滚。
  因此容量与试片计数在并发下仍然准确。SQLite 写是串行的，容器固定
  `--workers 1`。
- **读一致性**：`GET /kiln` 在只读事务中取「容量、已装件、未装件、总件数」，
  保证返回的已装列表、占用格、补装建议互相自洽。
- **补装算法**：按釉号分组做背包 DP（每件 1 票、同釉共享 1 格试片），并枚举
  候选共用温度点（已装温区下限，或某补装件温区下限）。容量 ≤ 30、件数 ≤ 60，
  计算量可忽略。
- **探头试算**：纯领域函数 `evaluate_probe_trial` 不碰数据库，service 仅在
  `snapshot()` 只读事务内取版本与实装件，因此试算与查询共用同一快照语义，且
  天然不写库、不递增版本。温差与修正值统一用 0.1℃ 整数，全程整数运算（取整用
  `floor/ceil`），无浮点误差；读数边界的限制来源按 id/序号升序输出，结果确定。

## 已知余项

- 无鉴权与操作审计日志：任何调用方可登记/确认/卸窑。
- 单实例假设：SQLite 适合单容器；多副本需换成 PostgreSQL 并把容量约束放入
  数据库事务。
- 补装建议只保证「件数最多」，不按工人熟练度、窑内位置等做二次排序。
- 未提供陶件修改/删除接口（避免已装件被改写）。
- 探头试算不持久化比对记录与试算结果（按只读要求设计）；每次调用需重新提交。
  比对中的两支探头读数仅作留痕回显，定界只采用温差上下限，因此不校验读数与
  温差是否互相吻合（温差按 0.1℃、读数按整度，粒度不同，强校验会误拒）。
- 试算假设每支探头在本次试算内修正值恒定；探头漂移、多点分段修正不在范围内。
  修正值/温差的量程校验为固定上限（±50.0℃、±100.0℃），未按探头型号配置。
