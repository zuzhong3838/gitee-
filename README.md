# circle-points V2.2.2

继承 V2.1：
- user / referral / point_ledger
- 多层分润按推荐链
- 余额 = 账本聚合

V2.2 新增 / 硬化 4 条业务规则（不可运行时变更）：

## 规则 #1 — MAX_REWARD_LEVEL 硬编码

```python
# app/main.py
MAX_REWARD_LEVEL = 15
```

- 是 Python 模块级常量，编译期固化
- 没有任何 HTTP / gRPC / RPC 可以调整它
- 业务变更流程：**业务规则委员会决议 → 改此处常量 → 发 V2.3 / V3.0 → 全节点同步 → 全账本回填**
- `GET /health` 返回当前硬编码值，业务方可以读到

## 规则 #2 — 尾差归平台，永不返推荐链

| kind | 来源 | 归属 | 公式 |
|---|---|---|---|
| `ALLOCATION_TAIL` | 公司 165/365 与分润池 200/365 之间的截断尾差 | `PLATFORM` | `trunc2(B - 165/365B - 200/365B)` |
| `REWARD_TAIL` | (1/2)^n 多层累加 vs pool 的截断尾差（账务闭合） | `PLATFORM` | `trunc2(pool - sum(trunc2 每层理论值))` |
| `UNALLOCATED_REWARD` | 推荐链不够长时未实际发放的层 | `PLATFORM` | 循环里累积 |

**V2.2.2 修复**：REWARD_TAIL 之前始终为 0（账务闭合漏洞，0.07 元未入账）。
现在正确计算并归平台。

- `platform_take` 表 append-only
- 业务方可以读：`GET /platform/take?order_id=...`
- **不允许**通过任何渠道把尾差补发给推荐链上层
- 即使订单退款，平台尾差也不退（合规 + 经济闭环）

## 规则 #2.1 — 推荐环严格检测（V2.2.2 起）

防推荐环的算法**不依赖 100 层上限**，而是用 visited-set 严格检测：

- 拆分两个函数：
  - `resolve_uplink_chain(user_id, max_level=15)` —— 订单分润用，硬上限
  - `resolve_uplink_chain_unbounded(user_id)` —— 环检测 + 调试用，无上限
- 任何深度的环都能被识别（避免"100 层以上藏着环"的极端漏洞）

## 规则 #3 — 退款原路回滚

`POST /orders/{order_id}/refund`

```json
{"reason": "客户申请退款", "actor": "admin@company"}
```

必填字段：`reason`（退款原因）、`actor`（操作人）

执行内容：
1. 校验订单状态 `COMPLETED`（已退款则 409，状态机严格）
2. 买家积分：写 `REFUND` 类型反向流水（负 delta）
3. 每行正向 `reward_ledger`：写反向流水（负 amount，`reversal_of` 指向原行）
4. `platform_take` 不退（规则 #2）
5. 订单状态 `COMPLETED → REFUNDED`，记录 `refunded_at` + `refund_reason`
6. 全程 append-only，禁止 DELETE

## 规则 #4 — 合规前置（原型全部做完 → 合规评估 → 再上链）

⚠️ **部署到长安链 ≠ 自动合规。**

合规清单（V2.2 已经为这条做工程准备，但**合规结论必须由规则委员会出具书面评估**）：

- [x] 所有账本带 `rule_version`（V2.0 / V2.1 / V2.2）
- [x] 所有反向流水带 `reason` + `reversal_of` 双向追溯
- [x] `GET /orders/{id}/audit` 输出完整正向 + 反向时间线（合规审计材料）
- [x] 防重复退款（状态机 `COMPLETED → REFUNDED` 单向）
- [x] 防自推荐 / 防推荐环
- [ ] **业务规则委员会出具书面合规评估报告** ← 必须
- [ ] **律师事务所出具合规意见书**（多层分销是否构成传销）← 必须
- [ ] **税务处理方案**（165/365、200/365、尾差、积分的税务定性）← 必须
- [ ] **消费者保护**（退款时效、退款条件披露）← 必须
- [ ] **数据隐私**（用户实名 / 个人信息保护）← 必须

**上链前必须全部勾完。**

## 启动

```bash
.venv\Scripts\activate
uvicorn app.main:app --reload
```

浏览器 `http://127.0.0.1:8000/docs`。

## 跑测试

```bash
.venv\Scripts\python.exe -m pytest tests/ -v
```

## 端到端示例（1100元商品，3层推荐链 + 退款 + 审计）

```bash
# 1) 建 4 个用户
POST /users {"user_id":"U001","display_name":"顶层"}
POST /users {"user_id":"U002","display_name":"二级"}
POST /users {"user_id":"U003","display_name":"三级"}
POST /users {"user_id":"U004","display_name":"买家"}

# 2) 推荐关系 U001<-U002<-U003<-U004
POST /referrals {"child_user_id":"U002","parent_user_id":"U001"}
POST /referrals {"child_user_id":"U003","parent_user_id":"U002"}
POST /referrals {"child_user_id":"U004","parent_user_id":"U003"}

# 3) SKU
POST /skus {"sku_id":"SKU001","name":"测试商品","sale_price":"1100.00","cost_price":"100.00"}

# 4) U004 下单
POST /orders {"order_id":"ORDER100","sku_id":"SKU001","user_id":"U004"}
#   -> 第 1 层 273.97 → U003
#   -> 第 2 层 136.98 → U002
#   -> 第 3 层 68.49  → U001
#   -> 第 4 层起归 PLATFORM（reward_tail）
#   -> allocation_tail 0.01 归 PLATFORM

# 5) 查平台尾差
GET /platform/take?order_id=ORDER100

# 6) 退款
POST /orders/ORDER100/refund {"reason":"客户取消","actor":"admin"}
#   -> U004 积分 1100 → 0
#   -> U003 奖励 -273.97 / U002 奖励 -136.98 / U001 奖励 -68.49
#   -> 平台尾差不退
#   -> 订单状态 COMPLETED → REFUNDED

# 7) 审计时间线（合规评估材料）
GET /orders/ORDER100/audit
#   -> ORDER + POINT_LEDGER + REWARD_LEDGER(15 条, 12 FORWARD + 3 REVERSAL) +
#      PLATFORM_TAKE + REFUND_EVENT
```

## 数据流图（V2.2 状态机）

```
            COMPLETED ──refund──> REFUNDED   (单向, 防重复)
                │
                └──query──> /audit (append-only 时间线)
```

## Gitee 自动同步

仓库地址：`https://gitee.com/duzhonglxj/365-sharing.git`

### 怎么同步

| 场景 | 怎么做 |
|---|---|
| 手动双击 | 双击 `sync.bat` |
| 命令行 | `.venv\\Scripts\\python.exe sync.py` |
| DeepSeek 对话开始时 | 让 DeepSeek 在第一次回答前跑一次 sync.py（已配置） |
| 每天定时 | Windows 任务计划程序配任务，每天 12:00 跑 `sync.bat` |

### sync.py 的行为

- 有变更 → `git add .` + `git commit -m "auto sync <时间戳>"` + `git push origin main`
- 无变更 → 直接退出（**不污染 Gitee 历史**）

### `.gitignore` 不推的内容

- `.venv/`（虚拟环境，巨大）
- `*.db`（本地测试数据库）
- `__pycache__/`、`.pytest_cache/`（编译/测试缓存）
- `.vscode/`、`.idea/`（IDE 配置）

### Windows 任务计划程序配置（可选）

如果你想完全自动、不依赖 DeepSeek：

1. 打开"任务计划程序"（Win + R，输入 `taskschd.msc`）
2. "创建任务"
3. 触发器：每天 12:00
4. 操作：启动程序 `F:\Obsidian\circle-points-v2\sync.bat`
5. 保存

之后每天 12:00 自动同步，即使你不开 DeepSeek。
