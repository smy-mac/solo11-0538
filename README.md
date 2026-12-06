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

`demo --case NAME` 自动建库并逐步重新打开连接。可选 `deposit-ok`、`deposit-fail`、`drain-ok`、`drain-fail`、`assure-ok`、`assure-fail`、`joint-landing-rain`、`joint-work-retest`、`joint-drain-expiry`、`clearance-abc`。演示输出包含每步结果与预期拒绝、期初、最新快照和只读自审计。用同库重跑会重放已有事实，已恢复的模拟失败步骤会显示原业务回执。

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
| `assure calibrate` | `device,z,u` | 标定点、代次和 `[c,c+10)` 有效期，`u-z` 至少 `1/5` |
| `assure measure` | `section,device,points` | `points` 恰为 `A,B`，各有 `r,v,T`。原始读数 0–1，速度 30–50 km/h，温度 0–40 ℃ |
| `assure close` | `section,work` | 本段工单 `ACTIVE` 并关段 |
| `assure strip` | `work,a,method` | 记录单道覆盖面积、去胶和损伤，工艺为 `gentle` 或 `hard` |
| `assure finish` | `work` | 至少一道成功实作后结束为 `COMPLETE`，等待重测 |
| `assure handover` | `{}` | 冻结整跑道裁定与证据关联 |
| `clearance book` | `reservation,length,minutes` | 受理一张预约；对全部未过期、未兑现预约连同仍有间隔影响的已签放行求共同排法，成功回执带 `plan`，但 `locked_minute` 为 `null`、`dispatch` 为 `WINDOW_PENDING`（回执不是放行单） |
| `clearance issue` | `reservation` | 只办当前分钟：核对候选分钟、与已签放行的两分钟间隔、当前 `OPEN` 区段中满足长度的最早连续区间及逐段测量凭证，并确认签发后剩余预约仍有共同排法；成功返回放行单（`kind=CLEARANCE`） |

写回执提供 `case,minute,seq,version,affected,states,reasons`，成功回执另有 `fact,action,details`。同请求 ID 只重放相同规范化请求。同事实 ID 可用新请求 ID 重放，比较动作、分钟和载荷，忽略期望版本。班次 ID 另行唯一。拒绝回执可用旧请求 ID 查询，修正后用新请求 ID 重试。成功事实才推进案版本和分钟内序号。封账是新一分钟的序号 1。

`show --case ID` 返回快照与精确模型量，`--at MINUTE,SEQ` 查指定已接受坐标，`--request ID` 附带传输回执。四个域的 `show` 支持同样的参数，查看当前时另附本域业务凭证；`clearance show` 的 `ledger` 含 `reservations`（`BOOKED/EXPIRED/ISSUED`）与 `clearances`，顶层 `clearance` 另给当前时钟下的整组 `plan` 与 `feasible`。`audit --case ID` 使用期初和接受事件在内存库重算，比较物化账、历史快照、交班与成功回执。差异给出表、区段、凭证、字段和两侧的值。

## 数值与资格

- 单段新增胶量 `n*q*p`，密度 `G=M/A`。以 8000 g、等面积 100 m²、概率 `3/4,1/4` 为例，分段为 6000、2000 g，密度为 60、20 g/m²。
- 水账以 mm 表示。`R=I/60`，`C=s*g*(1-b)`，`out=min(W+R,C)`，`spill=max(0,W+R-out-5)`，余深 `W'=W+R-out-spill`。深度乘面积的数值即升。雨强从零变正或水深改变，各段每次封账最多增加一次水代次。录入未来雨段不改资格。查验、清沟不直接动水。
- 每点修正 `x=clip((4/5)*(r-z)/(u-z)+(v-40)/1000+(T-20)/1000,0,1)`，`X=min(x_A,x_B)`。模型 `P=clip(4/5-G/200-W/10-D/20,0,1)`。`P` 和 `X` 均至少为 `1/2` 且差不超过 `1/20` 才合格。合格边界包含端点。完整低值或偏差测量仍成为本段最新证据。
- 每道实作以 `f=a/A` 移除当前胶量的 `f`，损伤增加 `k*f`，温和 `k=1`，强力 `k=3`。合成 100 m²、8000 g、`D=0` 的段以 50 m² 强力施工会达到 `3/2` 并拒绝。改用温和工艺，剩胶 4000 g，损伤 `1/2`，干面 `P=23/40`。
- 活动工单优先裁定为 `WORK_CLOSED`。缺测或最新证据的路表、水、标定代次或有效期失配为 `NEEDS_TEST`。匹配但测量未合格为 `BLOCKED`。匹配且合格为 `OPEN`。`available` 仅含 `OPEN`，`closed` 含 `WORK_CLOSED` 与 `BLOCKED`，同时提供 `work_closed`、`blocked`、`needs_test`。

## 理由码与退出码

| 类别 | 理由码 |
| --- | --- |
| 输入 | `INVALID_ARGUMENTS`, `INVALID_FILE`, `INVALID_INPUT`, `INVALID_JSON_NUMBER`, `DUPLICATE_JSON_KEY`, `INVALID_DISTRIBUTION`, `ACTION_MISMATCH`, `UNKNOWN_ACTION` |
| 案与重试 | `SCHEMA_VERSION`, `UNKNOWN_CASE`, `UNKNOWN_DEMO`, `SEED_CONFLICT`, `REQUEST_CONFLICT`, `FACT_CONFLICT`, `VERSION_CONFLICT`, `MINUTE_CONFLICT`, `UNKNOWN_REQUEST`, `UNKNOWN_SNAPSHOT` |
| 积胶与雨水 | `UNKNOWN_AIRCRAFT`, `SHIFT_CONFLICT`, `SHIFT_EXISTS`, `RAIN_INTERVAL`, `RAIN_ID_EXISTS`, `RAIN_OVERLAP`, `RAIN_GAP`, `UNKNOWN_SECTION`, `CLEAR_AMOUNT` |
| 标定与施工 | `UNKNOWN_DEVICE`, `CALIBRATION_SPAN`, `NO_CALIBRATION`, `CALIBRATION_EXPIRED`, `MEASUREMENT_COVERAGE`, `WORK_ACTIVE`, `WORK_ID_EXISTS`, `UNKNOWN_WORK`, `WORK_NOT_ACTIVE`, `UNKNOWN_METHOD`, `COVERAGE_LIMIT`, `DAMAGE_LIMIT`, `NO_REMOVAL`, `NO_COMPLETED_STRIP` |
| 快照与测量 | `NO_MEASUREMENT`, `SURFACE_CHANGED`, `WATER_CHANGED`, `CALIBRATION_REPLACED`, `CALIBRATION_EXPIRED`, `MEASUREMENT_FAILED`, `MODEL_LOW`, `READING_LOW`, `MODEL_DISAGREEMENT` |
| 预约与签发 | `RESERVATION_EXISTS`, `RESERVATION_ISSUED`, `RESERVATION_EXPIRED`, `CLEARANCE_UNKNOWN_RESERVATION`, `CLEARANCE_BAD_MINUTES`, `CLEARANCE_MINUTES`, `CLEARANCE_MINUTE_NOT_ALLOWED`, `CLEARANCE_SCHEDULE_CONFLICT`, `CLEARANCE_SPACING_CONFLICT`, `CLEARANCE_NO_INTERVAL`, `CLEARANCE_REMAINING_INFEASIBLE` |
| 存储与核验 | `STORAGE_ERROR`, `AUDIT_DIFFERENCE`, `DEMO_MISMATCH` |

业务命令输出 JSON。退出码 0 表示接受或查询成功，2 表示输入、冲突或业务拒绝，3 表示存储或核验异常。完成但不合格的测量仍返回 0，由 `passed` 和理由反映所判结果。除 `--help` 的标准命令帮助外，结果均写到标准输出。

## 预约排期与放行签发（clearance）

`touchdown_ledger/clearance.py` 实现进场席从接预约到签发放行单的办理流程，动作经同一 `submit` 协议暴露为 `clearance book` 与 `clearance issue`，表为 `reservations`、`clearances`，并自动纳入 `audit` 重算比对。

- **预约单**：`payload` 为 `{"reservation": 单号, "length": 最少连续跑道米数（正整数）, "minutes": [允许着陆的整数分钟...]}`，分钟非空、互不重复、非负，且至少一个不早于接单时钟。单号是业务身份（载荷字段），事件的 `request/fact` 仍是传输与事件身份。
- **两分钟间隔**：同一跑道相邻两张实际签出的放行单至少相隔 2 分钟（边界 `|t1-t2| >= 2` 允许）。排期把所有已签放行的分钟作为固定约束，对全部 `BOOKED` 且未过期的预约做确定性的回溯共同排法（MRV + 升序候选），返回 `{预约号: 分钟}`；无解则接单被拒（`CLEARANCE_SCHEDULE_CONFLICT`），新预约不落表。三张候选均为 `[0,2]` 的单依次报入时，前两张可分占 0、2，第三张无可行位而退回。
- **默认采用“保留共同排法、签发时锁分钟”**：接单回执只承诺申报范围内存在机会，`locked_minute=null`、`dispatch=WINDOW_PENDING`，进场席据此知道须等窗口签发；回执不能当放行单。空账先报 R=`[0,2]` 再报 Q=`[0]` 时，整组排法为 Q→0、R→2；R 在第 0 分钟先来窗口办理会因“签发后剩余预约无共同排法”被拒（`CLEARANCE_REMAINING_INFEASIBLE`），Q 先签第 0 分钟后，R 可在时钟封账推进到第 2 分钟签发。
- **过期**：`drain minute` 封账把时钟推进到新一分钟时，最后一个允许分钟早于新时钟的 `BOOKED` 预约在同一事件内转为 `EXPIRED`（结果 `details.reservations_expired` 列出单号），随即退出排期，不再占用后续班次；对已过期单签发返回 `RESERVATION_EXPIRED`。
- **签发只办当前分钟**：`clearance issue` 的事件分钟由服务层锁定为案当前分钟，且该分钟必须在预约申报列表内。签发前依次校验：该分钟与所有已签放行满足两分钟间隔（`CLEARANCE_SPACING_CONFLICT`）；用 `assure.status` 取当前 `OPEN` 区段，按几何连续段找最早且长度足够的运行，取其起点起恰好 `length` 米的半开区间 `[start,end)`（`CLEARANCE_NO_INTERVAL` 时回执给出各开放运行与 `available`）；区间与逐段测量凭证写入放行单 `details.interval` 与 `details.credentials`（含测量事实 ID、标定代次、路表/水代次、`X/P` 等，B 段重测后凭证引用新测量）；再把本单拟签分钟并入固定约束，确认其余预约仍有共同排法。全部检查通过后才插入 `clearances` 并把预约置为 `ISSUED`（记录 `clearance` 事实、`issued_minute`、`interval`）；任何拒绝都发生在写入前并由保存点回滚，不消耗预约。
- **证据随现场变化**：普通 `deposit landing` 只要给某段增加实际胶量就推进该段路表证据代次，旧测量随即判 `SURFACE_CHANGED`（`NEEDS_TEST`）。A/B/C 各 100 m、宽 1 m、初态无胶无水无损伤，第 0 分钟以 `z=0,u=1` 标定、各段两测点原始读数均为 1（速度 40、温度 20）时三段 `X=P=4/5` 全开放；接 250 m 单后仅给 B 补 2000 g（机型 `q=2000,p_B=1,n=1`），开放段只剩孤立的 A、C，签发拒绝跨过 B；同一分钟把 B 两点改用 `7/8` 重测得 `X=P=7/10` 后，新请求可签出 `[0,250)`、横跨 A/B/C 的区间，B 凭证引用新测量。
- **幂等与一次性**：同一请求重送拿回原签单；同一事实换请求重放走事件重放；用另一事实对已 `ISSUED` 预约再签返回 `RESERVATION_ISSUED`，每张预约只兑现一次。
- **记录与核验**：`tests/test_clearance.py` 用本地 SQLite + unittest 留下上述全部办理记录，含关库重开后的签单/预约状态核对、`audit` 从接受事件重放比对，以及子进程 CLI 全流程；`fixtures/clearance-abc.json` 是可 `demo --case clearance-abc` 复跑的同一故事。

## 首版边界

可独立扩展的方向包括按触地点地理坐标采样、分布冻结后的正式换版流程、空间雨强、跨段汇流、沟槽容量随时间衰减、多设备交叉复核、工单覆盖几何与重叠追踪、交班签署与更正链。首版采用固定分布、全跑道同雨强、分段独立排水、显式查验更新、单设备证据、均匀混合和不可变交班。
