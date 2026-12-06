# 触地区交班簿

Python 3.11+ 标准库、SQLite 和 unittest。所有输入和判据用于合成离线演练，不接入设备，也不用于真实工程设计、运行或放行。

## 启动

从仓库根目录执行。以下示例将数据库、请求文件和输出保存在临时目录。

```sh
work=$(mktemp -d)
python3 -B -m touchdown_ledger --help
python3 -B -m touchdown_ledger --db "$work/ledger.db" init
python3 -B -m touchdown_ledger --db "$work/ledger.db" demo --case joint-landing-rain > "$work/demo.json"
python3 -B -m touchdown_ledger --db "$work/ledger.db" assure show --case joint-landing-rain
python3 -B -m touchdown_ledger --db "$work/ledger.db" show --case joint-landing-rain --at 0,5
python3 -B -m touchdown_ledger --db "$work/ledger.db" audit --case joint-landing-rain
python3 -B -m unittest discover -s tests -v
```

`demo --case NAME` 自动建库并逐步重新打开连接。可选 `deposit-ok`、`deposit-fail`、`drain-ok`、`drain-fail`、`assure-ok`、`assure-fail`、`joint-landing-rain`、`joint-work-retest`、`joint-drain-expiry`、`drain-audit-trajectory`。演示输出包含每步结果与预期拒绝、期初、最新快照和只读自审计。用同库重跑会重放已有事实，已恢复的模拟失败步骤会显示原业务回执。

## 案与写请求

`seed --file PATH` 接收下列结构。合成案例文件为包含 `seed` 和 `steps` 的演示清单，单独加载时可提取 `seed` 对象。

```sh
python3 -B -c 'import json; print(json.dumps(json.load(open("fixtures/deposit-ok.json"))["seed"]))' > "$work/seed.json"
python3 -B -m touchdown_ledger --db "$work/ledger.db" seed --file "$work/seed.json"
cat > "$work/landing.json" <<'JSON'
{"case":"deposit-ok","request":"req-1","fact":"flight-1","action":"deposit.landing","minute":0,"version":0,"payload":{"aircraft":"trainer","shift":"early","n":1}}
JSON
python3 -B -m touchdown_ledger --db "$work/ledger.db" deposit landing --file "$work/landing.json"
python3 -B -m touchdown_ledger --db "$work/ledger.db" deposit show --case deposit-ok --request req-1
```

期初字段为 `case`、`sections`、`devices`、`aircraft`。`devices` 是非空设备 ID 列表。`sections` 的每项含 `section,start,end,width,M,W,D,s,g,b`。`aircraft` 以机型 ID 为键，每个值含 `q,p`，`p` 以区段 ID 为键。区段从 0 m 起连续且半开，数量 2–20，宽度 1–100 m，面积为段长乘宽。`M` 为克，`W` 为 0–5 mm，`D` 为 0–1，`s` 为 0–3 个百分点，`g` 为 0–2 mm/(min·百分点)，`b` 为 0–1。机型 `q` 大于 0 且至多 1000000 g/架，`p` 全段覆盖且和为 1。相同案名与等价期初返回原 `(0,0)` 快照。

每次业务写入用 `--file PATH` 接收一份 UTF-8 JSON 对象。`request` 是传输身份，`fact` 是业务事实身份，`action` 采用 `域.动作`，`version` 是期望案版本，`minute` 是事件所在分钟。普通写入使用当前分钟，`drain minute` 使用要到达的下一分钟。所有数值都接受 JSON 整数、十进制字符串或分数字符串，整数域要求转换后为整数。JSON 小数、布尔值和零分母均拒绝。时间、写版本等计数输出为 JSON 整数，业务量输出为约分字符串，例如 `"23/40"`。字符串 ID 按原值比较。

| 命令 | `payload` 字段 | 可观察结果 |
| --- | --- | --- |
| `deposit landing` | `aircraft,shift,n` | 航班批、分段增胶、密度、总量。`n` 为 1–1000 架 |
| `drain rain` | `rain,start,end,I` | 冻结不重叠的半开片段，持续 1–1440 分钟，`I` 为 0–300 mm/h |
| `drain minute` | `{}` | 封账上一分钟，列出雨片段、沟槽版本、进排溢余 |
| `drain inspect` | `section,b,source` | 实测堵塞与来源，改变时推进沟槽版本 |
| `drain clear` | `section,delta,source` | 清除实际比例，必须大于 0 且不超过旧堵塞 |
| `drain audit_open` | `audit,policy,sections,sets` | 开水尺核账单，2–4 段、2–8 套具名全组堵塞比例，`policy` 为 `trajectory` 或 `coverage` |
| `drain gauge` | `gauge,section,minute,W` | 带独立凭证号的补报水尺，按观测分钟淘汰解释，淘汰最后一套则退单 |
| `drain settle` | `audit` | 各段水深与堵塞均确定时整轮过账，出具具名调整 |
| `assure calibrate` | `device,z,u` | 标定点、代次和 `[c,c+10)` 有效期，`u-z` 至少 `1/5` |
| `assure measure` | `section,device,points` | `points` 恰为 `A,B`，各有 `r,v,T`。原始读数 0–1，速度 30–50 km/h，温度 0–40 ℃ |
| `assure close` | `section,work` | 本段工单 `ACTIVE` 并关段 |
| `assure strip` | `work,a,method` | 记录单道覆盖面积、去胶和损伤，工艺为 `gentle` 或 `hard` |
| `assure finish` | `work` | 至少一道成功实作后结束为 `COMPLETE`，等待重测 |
| `assure handover` | `{}` | 冻结整跑道裁定与证据关联 |

写回执提供 `case,minute,seq,version,affected,states,reasons`，成功回执另有 `fact,action,details`。同请求 ID 只重放相同规范化请求。同事实 ID 可用新请求 ID 重放，比较动作、分钟和载荷，忽略期望版本。班次 ID 另行唯一。拒绝回执可用旧请求 ID 查询，修正后用新请求 ID 重试。成功事实才推进案版本和分钟内序号。封账是新一分钟的序号 1。

`show --case ID` 返回快照与精确模型量，`--at MINUTE,SEQ` 查指定已接受坐标，`--request ID` 附带传输回执。三个域的 `show` 支持同样的参数，查看当前时另附本域业务凭证。`audit --case ID` 使用期初和接受事件在内存库重算，比较物化账、历史快照、交班与成功回执。差异给出表、区段、凭证、字段和两侧的值。

## 数值与资格

- 单段新增胶量 `n*q*p`，密度 `G=M/A`。以 8000 g、等面积 100 m²、概率 `3/4,1/4` 为例，分段为 6000、2000 g，密度为 60、20 g/m²。
- 水账以 mm 表示。`R=I/60`，`C=s*g*(1-b)`，`out=min(W+R,C)`，`spill=max(0,W+R-out-5)`，余深 `W'=W+R-out-spill`。深度乘面积的数值即升。雨强从零变正或水深改变，各段每次封账最多增加一次水代次。录入未来雨段不改资格。查验、清沟不直接动水。
- 每点修正 `x=clip((4/5)*(r-z)/(u-z)+(v-40)/1000+(T-20)/1000,0,1)`，`X=min(x_A,x_B)`。模型 `P=clip(4/5-G/200-W/10-D/20,0,1)`。`P` 和 `X` 均至少为 `1/2` 且差不超过 `1/20` 才合格。合格边界包含端点。完整低值或偏差测量仍成为本段最新证据。
- 每道实作以 `f=a/A` 移除当前胶量的 `f`，损伤增加 `k*f`，温和 `k=1`，强力 `k=3`。合成 100 m²、8000 g、`D=0` 的段以 50 m² 强力施工会达到 `3/2` 并拒绝。改用温和工艺，剩胶 4000 g，损伤 `1/2`，干面 `P=23/40`。
- 活动工单优先裁定为 `WORK_CLOSED`。缺测或最新证据的路表、水、标定代次或有效期失配为 `NEEDS_TEST`。匹配但测量未合格为 `BLOCKED`。匹配且合格为 `OPEN`。`available` 仅含 `OPEN`，`closed` 含 `WORK_CLOSED` 与 `BLOCKED`，同时提供 `work_closed`、`blocked`、`needs_test`。

## 水尺核账单

巡检班怀疑堵塞比例记反时开一轮 `drain.audit_open`。一案同时只挂一轮未结核账，覆盖 2–4 个区段，登记 2–8 套具名的全组堵塞比例，每套从开单到结清保持固定，开单时各区段当前水深即现场确认的起算水深。开单后最多观察三个封账分钟；每个封账分钟仍按普通水账结算进、排、溢、余，争议段的水账分录带 `pending=true` 并保留当时采用的台账沟槽值，核账投影单独写入 `audit_paths`（`projected=true`），绝不把计算余深当成水尺实测。未结期间争议段不能再走 `drain inspect` 或 `drain clear` 改堵塞值，其他段照常办理。

`drain.gauge` 提交带独立凭证号、区段和已封账观测分钟的水尺读数，允许在观测的次分钟才收到（迟报窗一个分钟）。每份读数在自己的观测时点与每套存活解释比对：至少一套相符才采信并淘汰矛盾解释；若会淘汰最后一套存活解释，整笔以 `GAUGE_CONTRADICTION` 退回，先前采信的读数、封账和测量继续有效。

值班员 `drain.settle` 时，只有各段当前水深和堵塞比例都收敛到唯一值才整轮过账。过账保存原账值（`ledger_W/ledger_b`）、认定值（`found_W/found_b`）、所用读数凭证（水尺认定标 `source=gauge`，否则为 `projection`），并通过具名调整把确定的水深与堵塞交给下一次普通封账。已封分钟的进水、排水、外溢和回执仍按原貌查询，调整量不伪列为本分钟降雨或排水。到期仍有不确定值时不自动采用台账原值结清，交班继续以 `WATER_AUDIT_PENDING` 提示待核，并允许补交窗口（最后观测分钟之后一个分钟）内迟到的水尺凭证。重送已成功的结清事实只取回原回执。

核账未结时受疑区段不能以待核水账交班开放。结清后能否沿用旧摩擦测量，取决于水证据连续性，且标定、路表、施工等其余条件仍须成立；堵塞值被证实不同于旧测量所依赖的沟槽值时给 `GROOVE_REVISED`，水深曾变化给 `WATER_CHANGED`，雨强从零变正给 `WET_START`，结清本身不会让旧测量恢复有效。开单时选定一种证据口径：`trajectory` 保存跨分钟的相容存活轨迹，用其共同推出的连续性签交班；`coverage` 只采信有逐分钟现场水尺覆盖的连续性，缺尺分钟给 `GAUGE_COVERAGE_GAP`，保留已结清水账并等待一次新的合格摩擦测量。即使起末水深相同、堵塞仍为 0，只要中途水深变化或发生雨起，旧测量都不能沿用。

## 理由码与退出码

| 类别 | 理由码 |
| --- | --- |
| 输入 | `INVALID_ARGUMENTS`, `INVALID_FILE`, `INVALID_INPUT`, `INVALID_JSON_NUMBER`, `DUPLICATE_JSON_KEY`, `INVALID_DISTRIBUTION`, `ACTION_MISMATCH`, `UNKNOWN_ACTION` |
| 案与重试 | `SCHEMA_VERSION`, `UNKNOWN_CASE`, `UNKNOWN_DEMO`, `SEED_CONFLICT`, `REQUEST_CONFLICT`, `FACT_CONFLICT`, `VERSION_CONFLICT`, `MINUTE_CONFLICT`, `UNKNOWN_REQUEST`, `UNKNOWN_SNAPSHOT` |
| 积胶与雨水 | `UNKNOWN_AIRCRAFT`, `SHIFT_CONFLICT`, `SHIFT_EXISTS`, `RAIN_INTERVAL`, `RAIN_ID_EXISTS`, `RAIN_OVERLAP`, `RAIN_GAP`, `UNKNOWN_SECTION`, `CLEAR_AMOUNT` |
| 水尺核账 | `UNKNOWN_AUDIT`, `AUDIT_ID_EXISTS`, `AUDIT_OPEN_EXISTS`, `AUDIT_NOT_OPEN`, `AUDIT_SECTION_RANGE`, `AUDIT_SECTION_LOCKED`, `AUDIT_POLICY`, `AUDIT_SET_LIMIT`, `AUDIT_SET_SECTIONS`, `AUDIT_DUPLICATE_SET`, `AUDIT_NO_EVIDENCE`, `AUDIT_NO_CANDIDATE`, `AUDIT_UNRESOLVED`, `AUDIT_SETTLE_WINDOW`, `GAUGE_ID_EXISTS`, `GAUGE_DUPLICATE`, `GAUGE_WINDOW`, `GAUGE_CONTRADICTION`, `GROOVE_REVISED`, `GAUGE_COVERAGE_GAP`, `WET_START` |
| 标定与施工 | `UNKNOWN_DEVICE`, `CALIBRATION_SPAN`, `NO_CALIBRATION`, `CALIBRATION_EXPIRED`, `MEASUREMENT_COVERAGE`, `WORK_ACTIVE`, `WORK_ID_EXISTS`, `UNKNOWN_WORK`, `WORK_NOT_ACTIVE`, `UNKNOWN_METHOD`, `COVERAGE_LIMIT`, `DAMAGE_LIMIT`, `NO_REMOVAL`, `NO_COMPLETED_STRIP` |
| 快照与测量 | `NO_MEASUREMENT`, `SURFACE_CHANGED`, `WATER_CHANGED`, `CALIBRATION_REPLACED`, `CALIBRATION_EXPIRED`, `MEASUREMENT_FAILED`, `MODEL_LOW`, `READING_LOW`, `MODEL_DISAGREEMENT` |
| 存储与核验 | `STORAGE_ERROR`, `AUDIT_DIFFERENCE`, `DEMO_MISMATCH` |

业务命令输出 JSON。退出码 0 表示接受或查询成功，2 表示输入、冲突或业务拒绝，3 表示存储或核验异常。完成但不合格的测量仍返回 0，由 `passed` 和理由反映所判结果。除 `--help` 的标准命令帮助外，结果均写到标准输出。

## 首版边界

可独立扩展的方向包括按触地点地理坐标采样、分布冻结后的正式换版流程、空间雨强、跨段汇流、沟槽容量随时间衰减、多设备交叉复核、工单覆盖几何与重叠追踪、交班签署与更正链。首版采用固定分布、全跑道同雨强、分段独立排水、显式查验更新、单设备证据、均匀混合和不可变交班。
