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

`demo --case NAME` 自动建库并逐步重新打开连接。可选 `deposit-ok`、`deposit-fail`、`drain-ok`、`drain-fail`、`assure-ok`、`assure-fail`、`joint-landing-rain`、`joint-work-retest`、`joint-drain-expiry`、`duplicate-review`。演示输出包含每步结果与预期拒绝、期初、最新快照和只读自审计。用同库重跑会重放已有事实，已恢复的模拟失败步骤会显示原业务回执。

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
| `deposit review` | `review,first,second` | 开具有名重报核对单，引用两个不同的已接受班次（整班次候选），一次只允许一张待结单 |
| `deposit confirm` | `review,duplicate,evidence` | 补具有名证据认定一个候选班次重报，按其当前仍残留的多记胶追加冲账分录 |
| `drain rain` | `rain,start,end,I` | 冻结不重叠的半开片段，持续 1–1440 分钟，`I` 为 0–300 mm/h |
| `drain minute` | `{}` | 封账上一分钟，列出雨片段、沟槽版本、进排溢余 |
| `drain inspect` | `section,b,source` | 实测堵塞与来源，改变时推进沟槽版本 |
| `drain clear` | `section,delta,source` | 清除实际比例，必须大于 0 且不超过旧堵塞 |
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

## 重报核对单与多解释资格

两张已入账班次可能有一张是重报、原始记录暂时无法分辨时，用 `deposit review` 办一张具名核对单，载荷引用两个**不同且已接受**的班次；候选以整个班次为单位，同一张单的各区段必须按同一个班次解释。引用案外班次、把同一班次填成两个候选、已存在待结单时再开、或拿已经确认冲销的班次再开单，分别以 `UNKNOWN_SHIFT`、`REVIEW_SAME_SHIFT`、`REVIEW_OPEN_EXISTS`、`DUPLICATE_SETTLED` 退回。待结期间正式胶账保留，普通着陆、水账和除胶照常办理。`deposit confirm` 只能在候选中认定一个班次并附具名证据，否则给 `REVIEW_CANDIDATE`；对不存在或已结的核对单确认给 `UNKNOWN_REVIEW` 或 `REVIEW_NOT_OPEN`。

每个候选班次在各区段的在场多记胶量按实绩实时重算，不冻结在开单时刻：从该班次原始入账量 `posted_g` 出发，对该班入账**之后**真正接受的每道除胶，按当时该部分余量的实作面积比例 `f` 扣减（同分钟先施工、后入账时按 `(minute, seq)` 实绩顺序区分，先于入账的除胶不扣这部分）。查询快照的 `review.views` 同时给出两个解释当前的 `posted_g / removed_g / residual_g`。结单只向 `adjustments` 追加调整分录并把正式 `M` 下调当前残留量，旧班次、工单、除胶回执和历史快照均不重办、不改写；每条分录都能从原班次多记量对到此前已随实作扣掉的部分（`removed_g`）和这次实际冲掉的部分（`-adjustment_g`），即 `posted_g = removed_g - adjustment_g`。

待结期间 A、B 两点复测照常接收，活动工单仍按原规则优先裁定为 `WORK_CLOSED`。受争议区段不采用正式胶账的单一判定：复测证据对每个仍相容的胶量解释各算一次模型值（正式余胶减去该候选在本段的残留多记量，水深与损伤为共同物理事实），只有**所有**相容解释同时满足模型下限 `P ≥ 1/2`、读数下限 `X ≥ 1/2` 和偏差限值 `|X-P| ≤ 1/20` 时，才能在结单前开放。

演练台默认采用**当场签出覆盖全部相容解释的复测依据**这一日常取证办法，报送人无需选择模式：复测记录内联每个解释的模型值、偏差和判定，全部合格即开放。结单若只是从原已验证的解释中认定一个，且期间水证据、标定和实际路表作业均未改变，已成立的开放资格延续，查询可沿原测量（`measurements` 中的 `review`、`interpretations`、`review_passed`）与结单证据（`reviews` 的 `resolved_by`、`evidence`、`duplicate`）复核；任一基础换代（水代次推进、标定换代或到期、测量后又有真实除胶）都使旧复测失效，结单后须按新胶账重新复测。若任一解释在当前测量下超限，则两种取证办法都不得开放。

## 理由码与退出码

| 类别 | 理由码 |
| --- | --- |
| 输入 | `INVALID_ARGUMENTS`, `INVALID_FILE`, `INVALID_INPUT`, `INVALID_JSON_NUMBER`, `DUPLICATE_JSON_KEY`, `INVALID_DISTRIBUTION`, `ACTION_MISMATCH`, `UNKNOWN_ACTION` |
| 案与重试 | `SCHEMA_VERSION`, `UNKNOWN_CASE`, `UNKNOWN_DEMO`, `SEED_CONFLICT`, `REQUEST_CONFLICT`, `FACT_CONFLICT`, `VERSION_CONFLICT`, `MINUTE_CONFLICT`, `UNKNOWN_REQUEST`, `UNKNOWN_SNAPSHOT` |
| 积胶与雨水 | `UNKNOWN_AIRCRAFT`, `UNKNOWN_SHIFT`, `SHIFT_CONFLICT`, `SHIFT_EXISTS`, `RAIN_INTERVAL`, `RAIN_ID_EXISTS`, `RAIN_OVERLAP`, `RAIN_GAP`, `UNKNOWN_SECTION`, `CLEAR_AMOUNT` |
| 重报核对 | `REVIEW_SAME_SHIFT`, `REVIEW_OPEN_EXISTS`, `UNKNOWN_REVIEW`, `REVIEW_NOT_OPEN`, `REVIEW_CANDIDATE`, `DUPLICATE_SETTLED` |
| 标定与施工 | `UNKNOWN_DEVICE`, `CALIBRATION_SPAN`, `NO_CALIBRATION`, `CALIBRATION_EXPIRED`, `MEASUREMENT_COVERAGE`, `WORK_ACTIVE`, `WORK_ID_EXISTS`, `UNKNOWN_WORK`, `WORK_NOT_ACTIVE`, `UNKNOWN_METHOD`, `COVERAGE_LIMIT`, `DAMAGE_LIMIT`, `NO_REMOVAL`, `NO_COMPLETED_STRIP` |
| 快照与测量 | `NO_MEASUREMENT`, `SURFACE_CHANGED`, `WATER_CHANGED`, `CALIBRATION_REPLACED`, `CALIBRATION_EXPIRED`, `MEASUREMENT_FAILED`, `MODEL_LOW`, `READING_LOW`, `MODEL_DISAGREEMENT` |
| 存储与核验 | `STORAGE_ERROR`, `AUDIT_DIFFERENCE`, `DEMO_MISMATCH` |

业务命令输出 JSON。退出码 0 表示接受或查询成功，2 表示输入、冲突或业务拒绝，3 表示存储或核验异常。完成但不合格的测量仍返回 0，由 `passed` 和理由反映所判结果。除 `--help` 的标准命令帮助外，结果均写到标准输出。

## 首版边界

可独立扩展的方向包括按触地点地理坐标采样、分布冻结后的正式换版流程、空间雨强、跨段汇流、沟槽容量随时间衰减、多设备交叉复核、工单覆盖几何与重叠追踪、交班签署与更正链。首版采用固定分布、全跑道同雨强、分段独立排水、显式查验更新、单设备证据、均匀混合和不可变交班。
