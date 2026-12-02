# 导览播放器 · 换录发版 + 换语言补听单（FastAPI + SQLite + Docker Compose）

一件展品配两条音轨（中/英），每轨最多 16 个首尾相接的音段；每段带时长与
要点编号，同一要点可在多段重复。播放器按「会话 + 音轨 + **设备播放的剪辑表
版号**」上报已播毫秒区间（半开 `[start_ms, end_ms)`，含起点不含终点），
服务端合并区间、判定整段覆盖，并在切换语言时为指定音轨算出两种补听单：

1. **总时长最短**的覆盖单；
2. **连续播放块数最少**的覆盖单（块数并列时取总时长更短者）。

听齐所有未听要点时返回空单。

本次新增的**剪辑表换录/版号**能力：

- 馆员换录一段导览后，通过 `POST /api/tracks/{track_id}/publish` 提交
  「当前版号 + 被替换段号 + 新时长 + 新要点」，服务端发布新版剪辑表；
  目录、进度、补听单都标明**现行版号**。
- 上报按设备播放的版号校验时间区间；**旧库记录**与**未带版号**的上报都按
  **初版（版号 1）**解释。
- **沿用**的音段把已播部分搬到新版对应位置；**换录**段即使时长和要点与旧版
  完全相同也**从零计**。
- 发布请求**过期**（期望版号 != 现行版号）或**内容无效**（段号/时长/要点非法）
  时**整次发布退回**：不新建版本、不搬移进度，继续按现行版计算。
- 换版前后成功上报的区间都按上述规则计入（含换版后才到的旧版上报）。
- 重启后仍能查现行版、收旧版上报。

---

## 1. 快速开始（Docker Compose，推荐）

```bash
# 在本目录（含 docker-compose.yml）执行
docker compose up --build
# 服务启动后：
#   Swagger 文档（可直接 Try it out）： http://localhost:8000/docs
#   极简试用页（选会话/换轨/上报/换录发布）： http://localhost:8000/
#   健康检查：                           http://localhost:8000/api/health
```

- 容器内数据库路径 `DB_PATH=/data/guide.db`，由命名卷 `guide-data` 持久化；
  首次启动自动建表并写入 `demo` 样例会话的演示进度（幂等）。发布过的版本、
  旧版上报都存在同一个卷里，重启不丢。
- 端口映射 `8000:8000`，可用环境变量/修改 compose 调整。
- 停止：`docker compose down`（加 `-v` 会删除数据卷）。

### 在 `/docs` 演示「换录 + 旧机补报」（建议顺序）

前提：用 `session_id=demo`（种子进度：中文轨听完第 1、2 段）。

1. **看现行版号**：`GET /api/tracks/tr-bianzhong-zh/versions` →
   `current_version=1`，版本列表只有初版。
2. **换录并发布**：`POST /api/tracks/tr-bianzhong-zh/publish`
   ```json
   {
     "expected_version": 1,
     "replacements": [
       {"segment_no": 4, "duration_ms": 12000, "point_nos": [4, 5]}
     ]
   }
   ```
   返回 `previous_version=1, current_version=2, replaced_segment_nos=[4],
   kept_segment_nos=[1,2,3,5,6,7,8], total_duration_ms=96000`。
   第 4 段从 20s 换成 12s，后续段起点整体前移 8s；demo 已听的 1、2 段
   属于沿用段，其已播部分被搬到新版。
3. **看目录现行版号**：`GET /api/catalog`（或 `/api/exhibits/ex-bianzhong`）
   → 中文轨 `version=2`，第 5 段起点由 52000 前移到 44000。
4. **进度与补听单带版号**：`GET /api/makeup-list?session_id=demo&track_id=tr-bianzhong-zh`
   → `version=2`；和第 2 步之前相比，第 4 段因换录从零计，未听要点与补听单
   按新版时间轴计算。想看旧版答案加 `&version=1`。
5. **旧机补报（带版号）**：`POST /api/progress/reports`
   ```json
   {"session_id":"demo","track_id":"tr-bianzhong-zh","version":1,
    "intervals":[{"start_ms":44000,"end_ms":52000}]}
   ```
   这是旧设备还在放初版时上报的第 4 段（初版 [44000,52000)）。上报按
   **初版 104000ms** 校验通过；它计入初版进度，并在读取**现行版**进度时
   投影进新版（换录段不搬移，所以它不会让新版第 4 段算听过）。
6. **过期发布**：再用 `expected_version: 1` 发布一次 → `409
   publish_version_stale`；版本历史仍是 `[1, 2]`，进度不变，一切继续按现行版 2。
   内容无效（如要点写 `9`）→ `422 invalid_publish_content`，同样整次退回。
7. **换录段从零计**：版号 2 时用 `expected_version: 2` 把第 5 段以**完全相同**
   的时长/要点再换录一次 → 版号 3；demo 在新版第 5 段的已播进度被清零。

也可以打开 `http://localhost:8000/`：页面上有现行版号徽标、换录发布表单、
「用过期版号发布（应被退回）」「旧机补报：按初版上报第 1 段」等按钮。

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
.venv/bin/pytest -q                      # 93 个用例
.venv/bin/uvicorn app.main:app --port 8000 &
python3 scripts/selftest.py               # 纯标准库，也可用系统 python3
```

`scripts/selftest.py` 会新建带随机后缀的会话，完整跑一遍两种单、乱序重叠、
越界退回、迟到上报、换轨独立、听齐空单，以及**换录发版**（目录版号、沿用段
搬移、换录段清零、旧版上报校验与投影、跨段上报、过期/无效发布整次退回），
共 57 项断言，失败时退出码为 1。

## 3. 实现说明

### 代码结构

| 文件 | 职责 |
| --- | --- |
| `app/catalog.py` | 样例展品目录：1 件展品、2 条轨（中文 8 段 / 英文 7 段，均 ≤16）、6 个要点；`Track.version` 标出版号（静态目录是初版 1） |
| `app/versions.py` | 剪辑表版本：读取版本历史、现行版、发布校验/原子发布、沿用段已播部分搬移、旧版晚到上报投影 |
| `app/progress.py` | 半开区间排序合并（重叠/相接都合并）；逐段覆盖毫秒数与「整段覆盖」判定；已听要点集合 |
| `app/planner.py` | `2^n` 精确枚举全部子集（n≤16 → 最多 65536），一次枚举产出两套选优结果；块 = 段号连续的入选段 run |
| `app/db.py` | SQLite 表 `sessions` / `play_intervals(version)` / `track_versions`、旧库迁移、请求级连接、WAL、索引与仓储函数 |
| `app/seed.py` | 启动建表 + 幂等写入 `demo` 会话的乱序重叠演示区间（初版 1） |
| `app/schemas.py` | Pydantic 入参模型（上报单区间简写/批量、发布换录单段简写/批量） |
| `app/service.py` | 按版号组装进度状态与两种单的响应 DTO（段详情、块时长、覆盖要点、来源版号条数） |
| `app/main.py` | FastAPI 路由、CORS、生命周期初始化、`/docs`、`/` 试用页 |
| `app/static/index.html` | 原生 JS 单文件试用页（含换录发布与过期发布演示） |
| `tests/` | 93 个 pytest：合并/覆盖边界、规划器手算 + 60 组随机对拍、HTTP 全流程、版号/发布语义 14 个 |
| `scripts/selftest.py` | 对运行中服务的 57 项端到端自测 |
| `Dockerfile` / `docker-compose.yml` | 容器化启动（Python 3.12-slim，固定依赖版本，健康检查，命名卷） |

### 关键语义与决策

- **半开区间**：`[start, end)`。两条上报 `[0,500)` 与 `[500,1000)` 在
  500 相接，合并后完整覆盖 `[0,1000)`；若只覆盖到 999ms 则该段不算听完
  （有测试锁定）。
- **整段才算**：某音段的 `[start,end)` 被同轨区间并集完全覆盖，该段所有
  要点才记为已听。两条轨各自独立计算，跨轨的半段绝不拼接。
- **要点级覆盖**：要点编号在展品内共享；同一要点在多段重复时，任一包含它
  的整段听完，该要点即已听。未听要点集合 = 该版该轨全部段引用的要点 − 已听
  要点。
- **优化模型**：在该轨**该版全部音段的子集**上枚举可行解（条件：覆盖全部
  未听要点）。最短时长按 `(总时长, 块数, 段号序列)` 取最小；最少块数按
  `(块数, 总时长, 段号序列)`——第二关键字正是「块数并列取更短」。
  为把两个相邻入选段连成一块，**允许选入本身不覆盖未听要点的衔接段**，
  其时长计入目标（有专门单测锁定）。
- **版号模型**：
  - 版号 1 = 代码内样例目录（初版），不落库；发布从 2 起写入
    `track_versions(track_id, version, segments_json, replaced_json)`。
  - 发布是**乐观锁**：请求里的 `expected_version` 必须等于库中现行版，
    否则 `409 publish_version_stale`。成功后版号严格 +1。
  - 发布的事务性：搬移沿用段进度、写版本行在**同一连接/事务**中完成；
    校验失败不会写任何一行，`GET /api/tracks/{id}/versions` 与进度均不变。
  - 播报校验用「设备播放的版号」：`ReportRequest.version`，
    缺省/未带 = 初版 1；区间必须落在**该版**总长内，否则整批 422。
- **沿用 vs 换录**：
  - 沿用段（未出现在 `replacements` 中）：段号/时长/要点不变，旧版中该段
    已播的毫秒部分按「段首对齐 + 段内偏移不变」搬到新版对应段。
    因为音段首尾相接，只有换录段会改变后续段起点，这一搬移是精确定义。
  - 换录段：不搬运任何上报，新版从零计——即使时长和要点与旧版完全相同。
- **换版前后的上报**：
  - 发布时已在库中的旧版进度 → 发布事务内搬到新版。
  - 发布后才到的旧版上报 → 保留在旧版（旧版查询照旧），并在读取新版/现行版
    进度时**逐版投影**：每跨一版，换录段进度丢弃、沿用段段内偏移保留。
    响应里的 `projected_from` 标出来源版号，`interval_source_counts` 给出
    本次计算实际计入的来源版号条数。
  - 更新版本的上报**不会**回流到旧版；查旧版只用旧版自己记录。
- **越界退回**：区间必须满足 `0 ≤ start < end ≤ 该版轨总长`。路由先校验
  整批，任一非法即 `422`（`detail.code=interval_out_of_bounds` 并带
  `rejected` 明细），且一条都不写入——「进度照旧」。
- **迟到上报**：取单接口每次都从 SQLite 现算，没有缓存/快照；先取单、后到
  的上报会自动进入下一次取单。
- **空单**：未听要点为空时两个目标都直接返回
  `{segment_nos:[], total_duration_ms:0, block_count:0, empty:true}`。
- **旧库迁移**：`init_db` 检测 `play_intervals` 缺 `version` 列时
  `ALTER TABLE ... DEFAULT 1` 回填——旧记录因此全部解释为初版进度；
  迁移幂等，对已带版号的库不做任何改动。

### HTTP API 一览

| 方法与路径 | 说明 |
| --- | --- |
| `GET /api/health` | 健康检查 |
| `GET /api/catalog` / `/api/exhibits` / `/api/exhibits/{id}` / `/api/tracks/{id}` | 目录（音段按**现行版**，带 `version`） |
| `GET /api/tracks/{id}/versions` | 全部剪辑表版本（升序）与 `current_version` |
| `GET /api/tracks/{id}/versions/{version}` | 指定版号的剪辑表 |
| `POST /api/tracks/{id}/publish` | **换录发布新版**：`{expected_version, replacements:[{segment_no,duration_ms,point_nos}]}`（也支持单段简写 `segment_no/duration_ms/point_nos`）；过期 409、内容无效 422，均整次退回 |
| `POST /api/sessions`、`GET /api/sessions` | 创建/列出会话（ID 可自定义） |
| `POST /api/progress/reports` | 上报区间：`{session_id, track_id, version?, intervals:[{start_ms,end_ms}]}` 或顶层 `start_ms/end_ms` 简写；`version` 缺省 = 初版 1；返回该版写入后的完整进度 |
| `GET /api/progress/{sid}/tracks/{tid}?version=` | 原始/搬移/投影区间、合并区间、逐段覆盖与听取状态；缺省现行版 |
| `DELETE /api/progress/{sid}/tracks/{tid}` | 清空该轨全部版号的进度 |
| `POST /api/sessions/{sid}/reset` | 清空会话全部音轨进度 |
| `GET /api/makeup-list?session_id=&track_id=&version=&objective=both\|duration\|blocks` | **两种补听单**（别名 `/api/makeup-lists`）；缺省现行版 |
| `GET /api/sessions/{sid}/exhibits/{eid}/makeup` | 一次返回两轨各自的两种单（换轨对比） |
| `GET /docs`、`GET /openapi.json`、`GET /` | Swagger / OpenAPI / 试用页 |

## 4. 样例数据与期望答案（可用于核对）

中文轨 `tr-bianzhong-zh`：初版总长 104000ms，8 段
`10s{1} · 16s{2,3} · 6s{3} · 20s{4,5} · 8s{5} · 14s{6,1} · 12s{2} · 18s{6}`。

| 会话进度（版号 1） | 未听要点 | 最短时长单 | 最少块数单 |
| --- | --- | --- | --- |
| 零进度 | 1–6 | `[2,4,6]` = 50000ms / 3 块 | `[3,4,5,6,7]` = 60000ms / 1 块 |
| `demo` 种子（听完 1、2 段） | 4,5,6 | `[4,6]` = 34000ms / 2 块 | `[4,5,6]` = 42000ms / 1 块 |
| 迟到补全第 4 段后（听完 1、2、4 段） | 6 | `[6]` = 14000ms / 1 块 | `[6]` = 14000ms / 1 块（与 `[8]` 并列，取短） |

| 版号 2（换录第 4 段 20s→12s，demo 种子进度） | 结果 |
| --- | --- |
| 轨长 | 96000ms；第 5 段起点 52000→44000，第 8 段起点 86000→78000 |
| 新版已听段 | `[1,2]`（沿用段搬移）；第 4 段换录 → 从零计 |
| 未听要点 | 4,5,6 |
| 最短时长单 | `[4,6]` = 26000ms / 2 块 |
| 最少块数单 | `[4,5,6]` = 34000ms / 1 块 |

英文轨 `tr-bianzhong-en`：初版总长 105000ms，7 段
`12s{1,2} · 14s{3} · 18s{3,4} · 10s{5} · 16s{5,6} · 20s{6,1} · 15s{2}`。

| 会话进度 | 最短时长单 | 最少块数单 |
| --- | --- | --- |
| 零进度 | `[1,3,5]` = 46000ms / 3 块 | `[1,2,3,4,5]` = 70000ms / 1 块 |
| 听完英文第 1 段（第 2 段仅半段） | `[3,5]` = 34000ms / 2 块 | `[3,4,5]` = 44000ms / 1 块 |

## 5. 实测结果（本交付环境实际执行）

- `python -m pytest tests/ -q` → **93 passed**
  （含 60 组随机小目录与独立 `itertools` oracle 对拍；版号专项 14 个：
  现行版号展示、沿用段搬移、换录段同内容清零、旧版上报按旧时间轴校验、
  无版号=初版、新版跨段上报、过期/无效发布整次退回、重启后版本与旧版上报
  仍可查、旧库迁移回填版号 1）。
- 启动真实 `uvicorn app.main:app`（端口 8127）后运行
  `python3 scripts/selftest.py` → **57 项断言全部通过，退出码 0**
  （原 30 项 + 换录/版号 27 项）。
- 跨段上报实测：新版英文轨 E5+E6 一条区间 `[46000,82000)` →
  整段覆盖 E1–E6 中的 E5、E6（配合先前 E3 的上报得到 `[1,2,3,4,5,6]`）；
  初版同一批区间 `[0,38000)` 在中文轨只覆盖第 4 段前 6000ms（不算整段）。
- 发布被退回实测：`expected_version=1` 在现行版为 2 时 → `409
  publish_version_stale`；要点 `9` 不存在 → `422 invalid_publish_content`
  （`reasons=["point_nos_unknown"]`）；两次退回后 `current_version` 仍为 2、
  版本列表仍 `[1,2]`、现行版进度逐字段不变。
- 重启实测：同库重启 uvicorn 后 `current_version=3`、版本列表 `[1,2,3]`，
  旧版（1）与新版的进度都可查、来源条数一致；随后再收初版上报返回 201。
- `/docs` 200、`/` 200、`/api/health` 200；`docker-compose.yml` 通过
  PyYAML 结构校验；全部 Python 源码 `compileall` 通过；前端脚本
  `node --check` 通过。

## 6. 未完成项 / 已知限制

- **本构建沙箱没有 Docker CLI 也没有容器守护进程**，因此未能在这里实际
  执行 `docker compose up --build` 与容器内自测；Compose/Dockerfile 按标准
  写法交付并做了 YAML/结构校验，应用逻辑已用本机 uvicorn（Python 3.11，
  依赖版本与 `requirements.txt` 一致）完整实测。在带 Docker 的交付/评分
  环境中执行第 1 节命令即可；若构建期无法访问 PyPI/镜像仓库，需要先准备
  基础镜像与依赖缓存。
- 目录仍是随代码发布的**样例目录**；没有提供「新增/删除展品或音轨」的管理
  API——发布只替换**已有**音段的时长与要点，不增删段号（题面是「换录一段
  导览」）。如需增删段，需要扩展发布契约与时间轴搬移规则。
- 发布没有身份鉴权；隔离维度是题面规定的 `session_id`。任何调用者只要拿到
  现行版号即可发布，因此 `expected_version` 只是并发保护，不是权限控制。
- 换版搬移按「段首对齐 + 段内偏移不变」实现。对沿用段这是精确的（段时长
  不变）；如果将来允许发布时修改段号或跨段合并，需要更细的区间映射策略。
- 补听单枚举为 `2^n`；当前每轨 ≤16 段，发布不改段数，因此上界仍是 65536
  个子集，性能不变。
- 试用页是无构建步骤的单文件原生页面，定位为 `/docs` 之外的辅助演示，
  生产前端可直接对接第 3 节的 API。
