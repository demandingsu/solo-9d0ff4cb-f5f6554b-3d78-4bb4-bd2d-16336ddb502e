# 导览播放器 · 换语言补听单（FastAPI + SQLite + Docker Compose）

一件展品配两条音轨（中/英），每轨最多 16 个首尾相接的音段；每段带时长与
要点编号，同一要点可在多段重复。播放器按「会话 + 音轨」上报已播毫秒区间
（半开 `[start_ms, end_ms)`，含起点不含终点），服务端合并区间、判定整段
覆盖，在切换语言时为指定音轨算出两种补听单：

1. **总时长最短**的覆盖单；
2. **连续播放块数最少**的覆盖单（块数并列时取总时长更短者）。

听齐所有未听要点时返回空单。

---

## 1. 快速开始（Docker Compose，推荐）

```bash
# 在本目录（含 docker-compose.yml）执行
docker compose up --build
# 服务启动后：
#   Swagger 文档（可直接 Try it out）： http://localhost:8000/docs
#   极简试用页（选会话/换轨/上报/看两种单）： http://localhost:8000/
#   健康检查：                           http://localhost:8000/api/health
```

- 容器内数据库路径 `DB_PATH=/data/guide.db`，由命名卷 `guide-data` 持久化；
  首次启动自动建表并写入 `demo` 样例会话的演示进度（幂等）。
- 端口映射 `8000:8000`，可用环境变量/修改 compose 调整。
- 停止：`docker compose down`（加 `-v` 会删除数据卷）。

### 在 `/docs` 用样例试换轨（建议顺序）

1. `GET /api/makeup-list`，参数填
   `session_id=demo`、`track_id=tr-bianzhong-zh`（中文轨）→
   看到预置进度下的两种单：最短 `[4,6]`（34s/2 块）、最少块 `[4,5,6]`
   （42s/1 块）。
2. 把 `track_id` 改成 `tr-bianzhong-en`（英文轨）再 Execute →
   英文轨没有任何进度，返回整轨覆盖单，直观体现「换语言」。
3. 用 `POST /api/progress/reports` 上报，例如：
   ```json
   {
     "session_id": "demo",
     "track_id": "tr-bianzhong-zh",
     "intervals": [{"start_ms": 32000, "end_ms": 52000}]
   }
   ```
   这是「迟到的上报」（在取单之后才到）；再次 `GET /api/makeup-list`
   即可看到未听要点收敛为 `{6}`，两种单都变为第 6 段（14s，按并列取短
   击败第 8 段 18s）。
4. 试一次越界上报：`{"session_id":"demo","track_id":"tr-bianzhong-zh",
   "start_ms":100000,"end_ms":105000}`（中文轨总长 104000ms）→
   返回 `422 interval_out_of_bounds`，且 `GET /api/progress/...` 里进度不变。

也可以打开 `http://localhost:8000/`，页面上有「迟到上报补全第4段」
「越界上报（应被退回）」「清空本轨进度」等按钮和换轨下拉框。

## 2. 本地直接运行（无 Docker 时）

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
# 可选：DB_PATH=/path/to/guide.db 自定义数据库位置（默认 ./data/guide.db）
```

自测：

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest -q                      # 79 个用例
.venv/bin/uvicorn app.main:app --port 8000 &
python3 scripts/selftest.py               # 纯标准库，也可用系统 python3
```

`scripts/selftest.py` 会新建带随机后缀的会话，完整跑一遍两种单、乱序重叠、
越界退回、迟到上报、换轨独立与听齐空单，共 30 项断言，失败时退出码为 1。

## 3. 实现说明

### 代码结构

| 文件 | 职责 |
| --- | --- |
| `app/catalog.py` | 样例展品目录：1 件展品、2 条轨（中文 8 段 / 英文 7 段，均 ≤16）、6 个要点；构造时校验连续性、时长、要点引用与段数上限 |
| `app/progress.py` | 半开区间排序合并（重叠/相接都合并）；逐段覆盖毫秒数与「整段覆盖」判定；已听要点集合 |
| `app/planner.py` | `2^n` 精确枚举全部子集（n≤16 → 最多 65536），一次枚举产出两套选优结果；块 = 段号连续的入选段 run |
| `app/db.py` | SQLite 表 `sessions` / `play_intervals`、请求级连接、WAL、索引与仓储函数 |
| `app/seed.py` | 启动建表 + 幂等写入 `demo` 会话的乱序重叠演示区间 |
| `app/schemas.py` | Pydantic 入参模型（单区间简写 / 批量两种写法） |
| `app/service.py` | 组装进度状态与两种单的响应 DTO（段详情、块时长、覆盖要点） |
| `app/main.py` | FastAPI 路由、CORS、生命周期初始化、`/docs`、`/` 试用页 |
| `app/static/index.html` | 原生 JS 单文件试用页 |
| `tests/` | 79 个 pytest：合并/覆盖边界、规划器手算用例 + 60 组随机目录与独立 oracle 对拍、HTTP 全流程 |
| `scripts/selftest.py` | 对运行中服务的 30 项端到端自测 |
| `Dockerfile` / `docker-compose.yml` | 容器化启动（Python 3.12-slim，固定依赖版本，健康检查，命名卷） |

### 关键语义与决策

- **半开区间**：`[start, end)`。两条上报 `[0,500)` 与 `[500,1000)` 在
  500 相接，合并后完整覆盖 `[0,1000)`；若只覆盖到 999ms 则该段不算听完
  （有测试锁定）。
- **整段才算**：某音段的 `[start,end)` 被同轨区间并集完全覆盖，该段所有
  要点才记为已听。两条轨各自独立计算，跨轨的半段绝不拼接（有 API 测试：
  同一会话中文听 `[0,1000)`、英文听 `[600,1000)`，两轨第 1 段都不是整段）。
- **要点级覆盖**：要点编号在展品内共享；同一要点在多段重复时，任一包含它
  的整段听完，该要点即已听。未听要点集合 = 该轨全部段引用的要点 − 已听
  要点。
- **优化模型**：在该轨**全部音段的子集**上枚举可行解（条件：覆盖全部未听
  要点）。
  - 最短时长：`min (总时长, 块数, 段号序列)`；
  - 最少块数：`min (块数, 总时长, 段号序列)` —— 第二关键字正是题面要求的
    「块数并列取更短」；再并列用段号字典序保证确定性。
  - 因此为把两个相邻入选段连成一块，**允许选入本身不覆盖未听要点的衔接段**
    （它是合法补听单，时长计入目标）。样例中期状态的最少块单 `[4,5,6]`
    中的第 5 段即此类衔接（其要点 5 同时被第 4 段覆盖）。该语义有专门
    单测 `test_min_blocks_uses_bridge_segment_and_charge_duration` 锁定；
    响应中 `selection_policy` 字段也明示了这一点。
- **越界退回**：区间必须满足 `0 ≤ start < end ≤ 轨总长`。路由先校验整批，
  任一非法即返回 `422`（`detail.code=interval_out_of_bounds` 并带
  `rejected` 明细），且在同一事务内一条都不写入——「进度照旧」。
- **迟到上报**：取单接口每次都从 SQLite 现算，没有任何缓存/快照，所以
  先取单、后到的上报会自动进入下一次取单。
- **空单**：未听要点为空时两个目标都直接返回
  `{segment_nos:[], total_duration_ms:0, block_count:0, empty:true}`。

### HTTP API 一览

| 方法与路径 | 说明 |
| --- | --- |
| `GET /api/health` | 健康检查 |
| `GET /api/catalog` / `/api/exhibits` / `/api/exhibits/{id}` / `/api/tracks/{id}` | 样例目录 |
| `POST /api/sessions`、`GET /api/sessions` | 创建/列出会话（ID 可自定义） |
| `POST /api/progress/reports` | 上报区间：`{session_id, track_id, intervals:[{start_ms,end_ms}]}` 或顶层 `start_ms/end_ms` 简写；返回写入后的完整进度 |
| `GET /api/progress/{session_id}/tracks/{track_id}` | 原始区间、合并区间、逐段覆盖与听取状态 |
| `DELETE /api/progress/{session_id}/tracks/{track_id}` | 清空某轨进度 |
| `POST /api/sessions/{session_id}/reset` | 清空会话全部音轨进度 |
| `GET /api/makeup-list?session_id=&track_id=&objective=both|duration|blocks` | **两种补听单**（别名 `/api/makeup-lists`） |
| `GET /api/sessions/{sid}/exhibits/{eid}/makeup` | 一次返回展品两条轨各自的两种单（换轨对比） |
| `GET /docs`、`GET /openapi.json`、`GET /` | Swagger / OpenAPI / 试用页 |

## 4. 样例数据与期望答案（可用于核对）

中文轨 `tr-bianzhong-zh`：总长 104000ms，8 段
`10s{1} · 16s{2,3} · 6s{3} · 20s{4,5} · 8s{5} · 14s{6,1} · 12s{2} · 18s{6}`。

| 会话进度 | 未听要点 | 最短时长单 | 最少块数单 |
| --- | --- | --- | --- |
| 零进度 | 1–6 | `[2,4,6]` = 50000ms / 3 块 | `[3,4,5,6,7]` = 60000ms / 1 块 |
| `demo` 种子（听完 1、2 段） | 4,5,6 | `[4,6]` = 34000ms / 2 块 | `[4,5,6]` = 42000ms / 1 块 |
| 迟到补全第 4 段后（听完 1、2、4 段） | 6 | `[6]` = 14000ms / 1 块 | `[6]` = 14000ms / 1 块（与 `[8]`=18s 并列 1 块，取短） |

英文轨 `tr-bianzhong-en`：总长 105000ms，7 段
`12s{1,2} · 14s{3} · 18s{3,4} · 10s{5} · 16s{5,6} · 20s{6,1} · 15s{2}`。

| 会话进度 | 最短时长单 | 最少块数单 |
| --- | --- | --- |
| 零进度 | `[1,3,5]` = 46000ms / 3 块 | `[1,2,3,4,5]` = 70000ms / 1 块 |
| 听完英文第 1 段（第 2 段仅半段） | `[3,5]` = 34000ms / 2 块 | `[3,4,5]` = 44000ms / 1 块 |

## 5. 实测结果（本交付环境实际执行）

- `python -m pytest tests/ -q` → **79 passed**
  （含 60 组随机小目录与独立 `itertools` oracle 的对拍、块数并列取短、
  衔接段桥接、半开边界、越界原子退回、迟到上报、换轨独立、听齐空单、
  `/docs` 与首页可达）。
- 启动真实 `uvicorn app.main:app --port 8000` 后运行
  `python3 scripts/selftest.py` → **30 项断言全部通过，退出码 0**；
  同样脚本用系统 `/usr/bin/python3`（仅标准库）再跑一遍，仍 **30/30 通过**。
- 手工 curl 核对：`/docs` 200、`/` 200、`/api/health` 200；
  `demo` 中文/英文两种单与上表完全一致；越界上报返回 422 且后续查询
  区间条数不变；服务日志无异常栈。
- `docker-compose.yml` 通过 PyYAML 结构校验（服务名、构建上下文、
  `8000:8000`、`DB_PATH=/data/guide.db`、命名卷 `guide-data`）；
  全部 Python 源码 `compileall` 通过。

## 6. 未完成项 / 已知限制

- **本构建沙箱没有 Docker CLI 也没有容器守护进程（且无 sudo）**，因此
  未能在这里实际执行 `docker compose up --build` 与容器内自测；
  Compose/Dockerfile 按标准写法交付并做了 YAML 与结构校验，应用逻辑已用
  本机 uvicorn（Python 3.11，依赖版本与 `requirements.txt` 一致）完整实测。
  在带 Docker 的交付/评分环境中执行第 1 节命令即可；若构建期无法访问
  PyPI/镜像仓库，需要先准备基础镜像与依赖缓存。
- 目录数据目前是随代码发布的**样例目录**（题面只要求一件展品两条轨）；
  没有提供目录增改的管理 API——目录是播放器的内容配置，不是运行时上报。
  `app/catalog.py` 的常量结构可直接扩展更多展品/音轨（启动校验会强制
  每展品恰好两轨、每轨 1–16 段）。
- 未做身份鉴权与多用户体系；隔离维度就是题面规定的 `session_id`
  （会话可任意创建，也可直接用任意 ID 上报，首次上报自动建会话）。
- 进度只记录区间本身，不使用客户端上报时间戳，因此不依赖设备时钟；
  时间单位统一为整数毫秒。
- 试用页是无构建步骤的单文件原生页面，定位为 `/docs` 之外的辅助演示，
  生产前端可直接对接第 3 节的 API。
