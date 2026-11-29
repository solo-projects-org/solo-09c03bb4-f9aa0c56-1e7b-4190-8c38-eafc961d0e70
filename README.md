# 光伏电站清洗增发核算 API

分批洗板后，运维需要回答一个会被“对照组选择”影响的问题：
**清洗到底带来多少增发电量，换一组对照串结论还成立吗？**

本服务用 FastAPI + SQLite 登记试验资料，枚举指定大小的全部候选对照组，
给出增发的上下界、达到上下界的组串与刻钟，并明确“是否每一组都估出了正增益”。
报告带输入指纹：补报电量、更正或删除清洗记录后，旧报告立即变为 `stale`
（待重算），只有基于当前资料算出的报告才能发布。

## 口径

* 日期均为 **UTC 日**；一天 96 个刻钟，`quarter_index` 0..95（0 = 00:00–00:15 UTC）。
* **配对刻钟**：同一 `quarter_index` 上，试验组串与对照组内**每一支**串
  在清洗前日、清洗后日都有电量，才算一个配对刻钟。逐刻钟独立判定，不要求相邻。
* 对照组是**同一组串集合贯穿两日**。对照组大小在创建试验时设定。
* 候选串在**前日、后日及其间每一天**都不得有清洗记录，否则整支剔除，
  不会只剔除某一天。
* 每支串先按额定容量归一化（kWh/kW），对配对刻钟求两日均值，
  前后均值之差为该串效应；对照组效应为成员效应均值；
  **增发 = 试验串效应 − 对照组效应**，单位 kWh/kW。
* 只有配对数达到 `min_pairs` 的组参与比较。所有组（含不达标组）都在
  `groups` / `evaluated_group_count` 中可见，拒绝估算的组会计数但不给结论。
* 上下界是**实际枚举到的组**产生的极值（不是渐近区间），并附该组的
  全量配对刻钟、逐刻钟增益，以及“极值刻钟”。

> 试验串容量 `test_rated_kw` 也要登记，因为归一化对试验串同样适用；
> 若两侧容量不同而只对对照串归一化，结果会被容量差异污染。

## 启动

```bash
docker compose up --build
# API:      http://localhost:8000
# OpenAPI:  http://localhost:8000/docs
# 健康检查: curl -s http://localhost:8000/health
```

SQLite 文件位于命名卷 `pv-data`（容器内 `/data/pv.db`），
`docker compose down` 不会删数据；需要清空时 `docker compose down -v`。

本地不使用 Docker 时：

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
PV_DB_PATH=./data/pv.db uvicorn app.main:app --reload
```

## 一键试跑

启动服务后执行内置脚本（会自动建试验、报数据、清洗、出报告、制造 stale 并重算）：

```bash
BASE_URL=http://localhost:8000 ./examples/walkthrough.sh
```

也可以先灌入演示数据：

```bash
curl -s -X POST http://localhost:8000/admin/seed-demo
curl -s -X POST http://localhost:8000/trials/demo-2026-06-01/reports | python3 -m json.tool
```

## 接口

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| GET | `/health` | 健康检查 |
| POST | `/trials` | 登记试验组串、两日、最多 12 支候选串及额定容量、对照组大小、最少配对数 |
| GET | `/trials/{trial_id}` | 查看试验定义 |
| POST | `/trials/{trial_id}/readings` | 按组串提交某日逐刻钟电量（同键覆盖，用于更正） |
| POST | `/cleanings` | 登记某组串某日清洗 |
| PATCH | `/cleanings/{id}` | 更正清洗记录（日期/组串） |
| DELETE | `/cleanings/{id}` | 撤销清洗记录 |
| POST | `/trials/{trial_id}/reports` | 基于当前资料计算并保存报告 |
| GET | `/trials/{trial_id}/reports` | 报告历史及各自状态 |
| GET | `/reports/{report_id}` | 报告详情（含 payload） |
| POST | `/reports/{report_id}/publish` | 发布；资料已变则 409 |
| POST | `/admin/seed-demo` | 生成可复现演示数据（幂等） |

`readings` 以 `(string_id, reading_date, quarter_index)` 为唯一键；
同一请求内重复刻钟会 400，跨请求重复则覆盖并计入 `updated`。
电量按**物理组串**存储，不按报告隔离：同一条串被多个试验引用时共用同一份
逐刻钟数据，修正一处即对所有相关试验生效（并让它们的旧报告转为待重算）。
提交时仍会校验 `reading_date` 必须是该试验的前日或后日。

### 报告状态

| 状态 | 含义 | 可否发布 |
| --- | --- | --- |
| `draft` | 基于当前资料，尚未发布 | 是 |
| `published` | 基于当前资料且已发布 | 是（幂等） |
| `stale` | 计算后资料发生变化，**待重算** | 否，返回 409 |

状态在读取时由“报告记录的输入指纹 vs 当前数据指纹”**推导**，不依赖可能漏掉的
失效钩子；同时 `invalidated_at` 会留下审计时间戳。资料若被改回报告计算时的
原样，该报告重新符合当前资料，可再次发布（不会永久锁死）。

### 报告关键字段

| 字段 | 说明 |
| --- | --- |
| `comparable` | 是否存在可比组 |
| `reason` | `insufficient_comparison_strings`（可用对照不够）或 `insufficient_paired_quarters`（配对刻钟不足） |
| `reason_detail` / `test_string_data` / `best_pair_count` | 诊断数字 |
| `eligible_comparison_strings` / `excluded_details` | 通过/被清洗记录剔除的对照串及具体日期 |
| `gain_lower_bound_per_kw` / `gain_upper_bound_per_kw` | 增发下/上界（kWh/kW） |
| `lower_bound` / `upper_bound` | 达到边界的 `group`、`pair_count`、该组 `paired_quarters`、`comparison_effects_per_kw`，以及达到边界的 `extreme_quarter`（含试验串/对照均值/逐刻钟增发） |
| `groups[].paired_quarters` | 每个可比组的配对刻钟列表 |
| `all_comparable_groups_positive_gain` | 所有**已估算**组是否都为正 |
| `all_groups_positive_gain` | 是否**每一组**（含因配对数不足未估算的组）都估出正增益 |
| `every_group_estimated` | 是否所有候选组都达标，可参考比较 |
| `non_positive_groups` | 增发 ≤ 0 的组明细 |
| `conclusion` | 上述结论的自然语言表述 |

## 请求示例

```bash
# 1) 登记试验：T1 为试验串，C1..C5 为候选串，群组大小 2，至少 3 个配对刻钟
curl -s -X POST http://localhost:8000/trials \
  -H 'Content-Type: application/json' -d '{
  "trial_id": "tower-A-20260601",
  "test_string_id": "T1",
  "test_rated_kw": 100.0,
  "before_date": "2026-06-01",
  "after_date": "2026-06-03",
  "group_size": 2,
  "min_pairs": 3,
  "candidates": [
    {"string_id": "C1", "rated_kw": 100.0},
    {"string_id": "C2", "rated_kw": 120.0},
    {"string_id": "C3", "rated_kw": 80.0},
    {"string_id": "C4", "rated_kw": 100.0},
    {"string_id": "C5", "rated_kw": 100.0}
  ]
}'

# 2) 提交 T1 的逐刻钟电量（两日各一条；实际一次可提交最多 96 个刻钟）
curl -s -X POST http://localhost:8000/trials/tower-A-20260601/readings \
  -H 'Content-Type: application/json' -d '{
  "string_id": "T1",
  "readings": [
    {"reading_date": "2026-06-01", "quarter_index": 40, "energy_kwh": 10.0},
    {"reading_date": "2026-06-03", "quarter_index": 40, "energy_kwh": 10.6}
  ]
}'

# 3) 登记清洗：C4 在前日清洗、C5 在两日之间清洗（均因此不可作对照）
curl -s -X POST http://localhost:8000/cleanings \
  -H 'Content-Type: application/json' -d '{"string_id":"C4","cleaned_date":"2026-06-01"}'
curl -s -X POST http://localhost:8000/cleanings \
  -H 'Content-Type: application/json' -d '{"string_id":"C5","cleaned_date":"2026-06-02"}'

# 4) 出报告
curl -s -X POST http://localhost:8000/trials/tower-A-20260601/reports | python3 -m json.tool

# 5) 补报一个刻钟后：旧报告 status 变为 stale，发布被拒
curl -s -X POST http://localhost:8000/trials/tower-A-20260601/readings \
  -H 'Content-Type: application/json' -d '{
  "string_id": "C1",
  "readings": [{"reading_date": "2026-06-03", "quarter_index": 41, "energy_kwh": 9.9}]
}'
curl -s -i -X POST http://localhost:8000/reports/<report_id>/publish   # -> 409

# 6) 更正/撤销清洗记录（同样会让相关报告待重算）
curl -s -X PATCH http://localhost:8000/cleanings/1 \
  -H 'Content-Type: application/json' -d '{"cleaned_date":"2026-05-30"}'
curl -s -X DELETE http://localhost:8000/cleanings/2
```

完整可执行版本见 `examples/walkthrough.sh`。

## 自测

```bash
python3 -m pytest -q      # 29 passed
```

测试使用每个用例独立的临时 SQLite 库，覆盖：

* 手算校验：归一化后的效应、对照组均值、增发 = 0.011 kWh/kW；
  反例证明“只比重时”会得到错误答案。
* 配对：缺任一日/任一组串即不配对；逐刻钟独立判定。
* `min_pairs` 过滤：未达标组计入 `groups_excluded_for_pairs` 且不给估算，
  此时 `all_groups_positive_gain` 为假而 `all_comparable_groups_positive_gain` 为真。
* 清洗窗口闭区间：前日、后日、其间任一日清洗均剔除；窗口外清洗不影响。
* 上下界由穷举组实际达到，并给出极值刻钟。
* 生命周期：补报、更正电量、增删改清洗记录 → 旧报告 `stale` 且发布 409；
  重算后可发布；资料还原后旧报告自动恢复为可发布；同一支串被两个试验共用时，
  改一次数据两个试验的旧报告都待重算。
* 参数校验：>12 支候选、试验串混入候选、组大小超候选数、非法日期/刻钟/负电量/未登记串。
* 两类不可比原因分别报告，并附诊断数字。
* 边界：96 刻钟整日配对、`group_size=1`、12 支候选、演示数据幂等与可复现、
  重复提交计为更新、同一请求重复刻钟拒绝。

## 结构

```
app/
  main.py       FastAPI 路由、请求模型与错误映射
  domain.py     登记校验、清洗窗口判定、配对与增发计算
  services.py   事务、输入指纹、报告状态与发布规则、演示数据
  db.py         SQLite 模式与连接
  errors.py     400/404/409 错误类型
tests/          29 个端点级与算例测试
examples/       可执行 walkthrough
```

## 已知取舍与待做

* 未处理逆变器/组串停机、限电、遮挡等混杂因素；当前只做“同刻钟对照差分”，
  必要时后续加入有效性筛选（如剔除 0 发电刻钟、低辐照刻钟）。
* 未做辐照度加权，仅按刻钟等权平均。
* 报告与数据在同一 SQLite 中，无鉴权与多租户；生产化需接入认证、备份与迁移工具。
* 未实现分页/导出（PDF/CSV）与定时重算队列。
* 本次环境没有 Docker，`docker compose up --build` **未在本机实跑**；
  Dockerfile/Compose 仅做了 YAML 结构校验，应用本身已用同一镜像内命令
  （`uvicorn app.main:app`）在本地实跑验证。首次部署请确认基础镜像可拉取。
