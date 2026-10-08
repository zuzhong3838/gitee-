"""
================================================================================
                circle-points  后端主程序  V2.2.2
================================================================================

【给小白看的修改手册】(读这一段就够了，后面的代码会自动看懂)

────────────────────────────────────────────────────────────────────
■ 这个程序是干什么的
────────────────────────────────────────────────────────────────────
一个本地运行的"积分 + 多层分润"后端。
你给它一个商品(SKU)，再给它一个买家下单，它会自动算：
  - 买家得到多少积分
  - 公司拿走多少
  - 推荐链上每层的人分到多少
  - 剩下的"零头"归谁
并把所有动作记到账本里，永远不删除，只能"反向冲账"。


────────────────────────────────────────────────────────────────────
■ 改之前必须知道的硬规则（不要违反）
────────────────────────────────────────────────────────────────────
1. MAX_REWARD_LEVEL = 15
   多层分润最多算 15 层。改这个数 → 业务变更 → 必须发新版。
   改它的后果：所有 (1/2)^n 公式的层数会变化，账目全部重算。
   怎么改：把 15 改成 12 / 20 都可以，但改了后要：
     a) 重启 uvicorn
     b) 跑测试 .venv\Scripts\python.exe -m pytest tests/ -v
     c) 旧订单不会被重算（schema 不变也能跑，只是新订单用新规则）

2. PLATFORM_RECEIVER_ID = 'PLATFORM'
   所有"截断尾差"和"未分配奖励"归这个 ID。
   不要改成具体的真实用户 ID，会污染账目。

3. append-only 原则（绝对不能违反）
   point_ledger / reward_ledger / platform_take / orders 表的记录
   一旦写入就不能 DELETE，只能再写一条反向流水。
   想"删除" → 写一条负金额 + reason='取消原因'。
   想"修改" → 不允许。只能写冲账 + 新账。


────────────────────────────────────────────────────────────────────
■ 可以改的东西（安全）
────────────────────────────────────────────────────────────────────
- DB = 'circle_points.db'            数据库文件名
- RULE_VERSION = 'V2.2.1'            规则版本号（改了表示这是一版新规则）
- 商品的 sale_price / cost_price       通过 API 改，不要改这里
- HTTP 接口路径（/users /orders 等）   但改了记得同步测试


────────────────────────────────────────────────────────────────────
■ 改了之后怎么验证
────────────────────────────────────────────────────────────────────
1. 重启 uvicorn：
   Ctrl + C 停掉旧的
   .venv\\Scripts\\python.exe -m uvicorn app.main:app --reload

2. 跑全部测试：
   .venv\\Scripts\\python.exe -m pytest tests/ -v
   应该看到 24 passed

3. 浏览器打开：
   http://127.0.0.1:8000/docs
   测一遍正常的下单流程


────────────────────────────────────────────────────────────────────
■ 常见错误
────────────────────────────────────────────────────────────────────
✗ "我想让退款能多次退"           → 不要改状态机！重复退款会扣错钱。
✗ "我想加个 /admin 接口动态改层数" → 不要加！MAX_REWARD_LEVEL 必须硬编码。
✗ "我想 DELETE 掉一条旧奖励"      → 不要！append-only，违反审计。
✗ "我想直接 UPDATE 积分余额"      → 不要！余额永远从账本聚合算。


────────────────────────────────────────────────────────────────────
■ 文件结构
────────────────────────────────────────────────────────────────────
顶部：常量定义 + 数据库初始化
中间：Pydantic 数据模型（API 输入格式）
      工具函数（now / chain_record / resolve_uplink_chain）
      API 接口（按顺序：/health, /skus, /users, /referrals,
                       /orders, /orders/{id}/refund,
                       /orders/{id}, /orders/{id}/audit,
                       /users/{id}/points, /users/{id}/rewards,
                       /platform/take）
================================================================================
"""

from decimal import Decimal, ROUND_DOWN, getcontext
"""
Decimal：高精度小数计算器。
  我们这里用 Decimal 而不是 float，是因为 float 在 0.1 + 0.2 = 0.30000000000000004。
  金额计算绝对不能用 float，否则会有 1 分钱的误差，账对不上。

getcontext().prec = 40：
  Decimal 的全局精度设为 40 位有效数字。
  够我们算 165/365、200/365、(1/2)^15 这么多位的除法/乘方了。

ROUND_DOWN：截断模式（不是四舍五入）。
  这是规则硬要求："保留两位小数，第三位及以后直接舍弃"。
  0.019 → 0.01（不是 0.02）。
"""

from fastapi import FastAPI, HTTPException, Query
"""
FastAPI：用来写 HTTP API 的框架。
HTTPException(status_code, message)：手动抛错，比如订单不存在返 404。
Query(...)：让 URL 上的 ?key=value 参数变成函数参数。
"""

from pydantic import BaseModel, Field
"""
BaseModel：定义 API 入参的格式，自动校验。
Field(...)：给字段加约束，比如 gt=0 表示必须大于 0。
"""

from typing import List, Optional
"""
List[str]：字符串列表（推荐链）。
Optional[str]：可以为 None 的字符串。
"""

from datetime import datetime, timezone
"""
datetime.now(timezone.utc)：拿当前 UTC 时间，转成字符串存数据库。
  为什么用 UTC 而不是北京时间？
  因为审计需要无歧义时间；多时区系统如果都用本地时间会乱。
"""

import sqlite3
"""内置的 SQLite 数据库，不需要安装。"""

import hashlib, json
"""
hashlib：SHA256 哈希，用于给"待上链"的事件算指纹。
json：把数据序列化算哈希。
"""


# ============================================================
# 全局常量（这一段是"规则"，业务变更时改这里并升级版本号）
# ============================================================

getcontext().prec = 40            # Decimal 全局精度
DB = 'circle_points.db'          # SQLite 数据库文件名（可以改）

RULE_VERSION = 'V2.2.2'          # 规则版本号（改了 = 发新规则）
CENT = Decimal('0.01')            # "分"单位，用于 quantize 截断

# ── 规则 #1：最大分润层数 ──
# 业务变更流程：业务规则委员会决议 → 改这里 → 发 V2.3 / V3.0 → 全节点同步
MAX_REWARD_LEVEL = 15
# 改它的方法：直接把 15 改成别的数字
# 改它的代价：旧账目不会自动重算（按创建时的 RULE_VERSION 解释）

# ── 规则 #2：尾差归平台 ──
# 所有"截断尾差"和"推荐链不存在"的金额都归这个 ID
PLATFORM_RECEIVER_ID = 'PLATFORM'
# 注意：这不是一个真实 user 表里的用户，是一个特殊标识符
# 审计时通过 GET /platform/take 查询


# ============================================================
# 工具函数（这一段是"积木"，下面所有接口都会调用）
# ============================================================

def trunc2(x: Decimal) -> Decimal:
    """
    【功能】把一个 Decimal 截断到 2 位小数（向下舍入，不是四舍五入）。
    【规则】第三位及以后全部舍弃。
    【例子】
      trunc2(Decimal('1.239'))   -> Decimal('1.23')   # 不是 1.24
      trunc2(Decimal('1000.01')) -> Decimal('1000.01')
      trunc2(Decimal('0.009'))   -> Decimal('0.00')
    """
    return x.quantize(CENT, rounding=ROUND_DOWN)


def db():
    """
    【功能】打开数据库连接。
    【每次调用】都会新开一个连接，调用方负责 close()。
    【为什么这样写】SQLite 单文件数据库，简单粗暴；生产环境应换 PostgreSQL。
    """
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row  # 让查询结果可以按列名访问，否则只能按下标
    return c


def init_db():
    """
    【功能】初始化所有表（CREATE TABLE IF NOT EXISTS）。
    【何时调用】模块加载时执行一次（文件最后一行 init_db()）。
    【特性】已经存在的表不会被重建，所以老数据不会丢。
    【新加表的方法】在这里加一段 CREATE TABLE IF NOT EXISTS ...
    """
    c = db()
    c.executescript('''
    -- ===== V2.0 表（最早一版的账目）=====
    -- 商品表：sku_id 唯一，存售价和成本
    CREATE TABLE IF NOT EXISTS sku (
      sku_id TEXT PRIMARY KEY, name TEXT NOT NULL,
      sale_price TEXT NOT NULL, cost_price TEXT NOT NULL,
      rule_version TEXT NOT NULL
    );

    -- 订单表：order_id 唯一，每张订单一行
    -- status: COMPLETED（已完成）/ REFUNDED（已退款）
    CREATE TABLE IF NOT EXISTS orders (
      order_id TEXT PRIMARY KEY, sku_id TEXT NOT NULL, user_id TEXT NOT NULL,
      sale_price TEXT NOT NULL, cost_price TEXT NOT NULL, gross_profit TEXT NOT NULL,
      points_earned TEXT NOT NULL, status TEXT NOT NULL, rule_version TEXT NOT NULL,
      created_at TEXT NOT NULL,
      refunded_at TEXT, refund_reason TEXT
    );

    -- 积分账本（append-only，永远不删，只能加反向流水）
    -- type: EARN（获得）/ SPEND（消费）/ REFUND（退款扣回）/ CANCEL（取消扣回）
    CREATE TABLE IF NOT EXISTS point_ledger (
      id INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT NOT NULL,
      user_id TEXT NOT NULL, delta TEXT NOT NULL, type TEXT NOT NULL,
      reason TEXT, created_at TEXT NOT NULL
    );

    -- 利润分配总账：每张订单一行
    CREATE TABLE IF NOT EXISTS profit_allocation (
      order_id TEXT PRIMARY KEY, gross_profit TEXT NOT NULL,
      company_amount TEXT NOT NULL, reward_pool_amount TEXT NOT NULL,
      allocation_tail TEXT NOT NULL, rule_version TEXT NOT NULL
    );

    -- 分润账本（append-only）
    -- reversal_of: NULL=正向流水；非NULL=反向流水，指向被冲账的那条 id
    -- reason: PURCHASE_REWARD（购买奖励）/ 退款原因
    CREATE TABLE IF NOT EXISTS reward_ledger (
      id INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT NOT NULL,
      receiver_id TEXT NOT NULL, level INTEGER NOT NULL,
      amount TEXT NOT NULL, rule_version TEXT NOT NULL,
      created_at TEXT NOT NULL,
      reversal_of INTEGER,
      reason TEXT
    );

    -- ===== V2.1 表（推荐关系）=====
    -- 用户表：user_id 唯一
    -- role: CONSUMER（消费者）/ MERCHANT（商户）/ CHANNEL（渠道）
    CREATE TABLE IF NOT EXISTS user (
      user_id TEXT PRIMARY KEY,
      display_name TEXT NOT NULL,
      role TEXT NOT NULL DEFAULT 'CONSUMER',
      status TEXT NOT NULL DEFAULT 'ACTIVE',
      created_at TEXT NOT NULL
    );

    -- 推荐关系表：child_user_id 的直接上级是 parent_user_id
    -- child_user_id 是主键（一个用户只能有一个直接上级）
    CREATE TABLE IF NOT EXISTS referral (
      child_user_id TEXT PRIMARY KEY,
      parent_user_id TEXT NOT NULL,
      created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_referral_parent ON referral(parent_user_id);

    -- ===== V2.2 表（尾差归平台）=====
    -- platform_take：append-only
    -- kind 三种取值：
    --   ALLOCATION_TAIL    → 公司 165/365 与分润池 200/365 之间的截断尾差
    --   REWARD_TAIL        → 多层 (1/2)^n 截断尾差（当前公式下不触发，未来兼容）
    --   UNALLOCATED_REWARD → 推荐链不存在时的未分配奖励
    CREATE TABLE IF NOT EXISTS platform_take (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      order_id TEXT NOT NULL,
      receiver_id TEXT NOT NULL DEFAULT 'PLATFORM',
      kind TEXT NOT NULL,
      amount TEXT NOT NULL,
      reason TEXT,
      rule_version TEXT NOT NULL,
      created_at TEXT NOT NULL
    );

    -- ===== 链存证表（暂未上链，先把 hash 算出来）=====
    CREATE TABLE IF NOT EXISTS chain_transaction (
      id INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT NOT NULL,
      event_type TEXT NOT NULL, payload_hash TEXT NOT NULL,
      tx_id TEXT, status TEXT NOT NULL, created_at TEXT NOT NULL
    );
    ''')
    c.commit()
    c.close()


# 模块加载时立即初始化数据库
init_db()


# ============================================================
# FastAPI 应用初始化
# ============================================================

app = FastAPI(title='circle-points V2.2.2', version='0.3.2')
"""
FastAPI 应用实例。
title 显示在 /docs 页面顶部。
version 显示在 /openapi.json 的 info.version。
"""


# ============================================================
# Pydantic 数据模型（API 入参的格式定义）
# ============================================================

class SKUIn(BaseModel):
    """
    POST /skus 的入参。
    sale_price 必须 > 0（用 gt=0）
    cost_price 必须 >= 0（用 ge=0）
    """
    sku_id: str
    name: str
    sale_price: Decimal = Field(gt=0)
    cost_price: Decimal = Field(ge=0)


class OrderIn(BaseModel):
    """
    POST /orders 的入参。
    """
    order_id: str
    sku_id: str
    user_id: str


class UserIn(BaseModel):
    """
    POST /users 的入参。
    role 必须是 CONSUMER / MERCHANT / CHANNEL 之一。
    """
    user_id: str
    display_name: str
    role: str = 'CONSUMER'


class ReferralIn(BaseModel):
    """
    POST /referrals 的入参。
    含义：child_user_id 的直接上级 = parent_user_id。
    """
    child_user_id: str
    parent_user_id: str


class RefundIn(BaseModel):
    """
    POST /orders/{id}/refund 的入参。
    reason 必填且 1-500 字符（合规审计要求有理由）。
    actor 必填（谁操作的，审计需要）。
    """
    reason: str = Field(min_length=1, max_length=500)
    actor: str = Field(min_length=1, max_length=100)


# ============================================================
# 工具函数
# ============================================================

def now():
    """
    【功能】返回当前 UTC 时间（ISO 格式字符串）。
    【例子】'2024-11-15T03:45:12.123456+00:00'
    【为什么用 ISO 格式】无歧义，跨时区可排序。
    """
    return datetime.now(timezone.utc).isoformat()


def chain_record(order_id, event_type, payload):
    """
    【功能】把一个事件算 SHA256 哈希，写入 chain_transaction 表。
    【作用】未来上链时，这就是要提交的交易内容。
    【现状】只算了 hash，没真正上链（接口桩）。
    """
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                     separators=(',', ':')).encode()
    h = hashlib.sha256(raw).hexdigest()
    c = db()
    c.execute(
        'INSERT INTO chain_transaction(order_id,event_type,payload_hash,status,created_at)'
        ' VALUES(?,?,?,?,?)',
        (order_id, event_type, h, 'PENDING', now()))
    c.commit()
    c.close()
    return h


def resolve_uplink_chain(buyer_user_id: str, max_level: int = MAX_REWARD_LEVEL) -> List[str]:
    """
    【功能】从买家向上爬推荐链，返回 [直接上级, 上级的上级, ...]。
    【用途】订单分润时使用——硬上限 max_level（业务规则，业务硬规则 #1）。
    【返回】index 0 = 第 1 层，index 1 = 第 2 层 ...
    【例子】
      推荐链：U001 <- U002 <- U003 <- U004（U004 是买家）
      resolve_uplink_chain('U004', max_level=15) → ['U003', 'U002', 'U001']
    【停止条件】
      1. 爬到 max_level 层（默认 15）
      2. 某层没有 parent（推荐链中断）
    【找不到上级】返回空列表（不是 None）。
    """
    chain = []
    current = buyer_user_id
    c = db()
    for _ in range(max_level):
        row = c.execute(
            'SELECT parent_user_id FROM referral WHERE child_user_id=?',
            (current,)).fetchone()
        if not row:
            break
        parent = row['parent_user_id']
        chain.append(parent)
        current = parent  # 继续往上爬
    c.close()
    return chain


def resolve_uplink_chain_unbounded(buyer_user_id: str) -> List[str]:
    """
    【功能】从买家向上爬推荐链，**无层数上限**，用于环检测和调试。
    【用途】环检测（POST /referrals）和调试接口（GET /uplink）。
    【和 resolve_uplink_chain 的区别】
      - 那个有 max_level 硬上限（业务规则）
      - 这个无上限，爬到根为止
    【重要】内部用 visited set 防推荐环；
      理论上推荐关系表里不应该有环（被 /referrals 防住），但这里再防一次。
    【返回】完整推荐链 list[str]
    """
    chain = []
    visited = set()
    visited.add(buyer_user_id)  # 买家本身算已访问，避免从买家直接指回买家
    current = buyer_user_id
    c = db()
    while True:
        row = c.execute(
            'SELECT parent_user_id FROM referral WHERE child_user_id=?',
            (current,)).fetchone()
        if not row:
            break
        parent = row['parent_user_id']
        if parent in visited:
            # 理论上不该发生（/referrals 已经阻止过环）
            # 如果发生，说明数据被外部篡改，安全起见直接停
            break
        visited.add(parent)
        chain.append(parent)
        current = parent
    c.close()
    return chain


# ============================================================
# 健康检查
# ============================================================

@app.get('/health')
def health():
    """
    GET /health
    【功能】看一眼服务在不在、当前是什么规则版本。
    【什么时候调】部署后第一次验证；监控系统定时调用。
    """
    return {
        'ok': True,
        'rule_version': RULE_VERSION,
        'max_reward_level': MAX_REWARD_LEVEL,
        'platform_receiver_id': PLATFORM_RECEIVER_ID,
        'note': 'MAX_REWARD_LEVEL 是硬编码常量，业务变更必须发新版（V2.3+）。',
    }


# ============================================================
# SKU（商品）接口
# ============================================================

@app.post('/skus')
def create_sku(x: SKUIn):
    """
    POST /skus
    【功能】创建一件商品。
    【入参】x 是 SKUIn，自动校验 sale_price > cost_price 在下面手写。
    【错误】
      400 - 成本超过售价
      409 - SKU 已存在
    """
    if x.cost_price > x.sale_price:
        raise HTTPException(400, 'cost_price cannot exceed sale_price')
    c = db()
    try:
        c.execute('INSERT INTO sku VALUES (?,?,?,?,?)',
                  (x.sku_id, x.name, str(x.sale_price), str(x.cost_price),
                   RULE_VERSION))
        c.commit()
    except sqlite3.IntegrityError:
        raise HTTPException(409, 'SKU already exists')
    finally:
        c.close()
    return {'sku_id': x.sku_id, 'rule_version': RULE_VERSION}


# ============================================================
# 用户接口
# ============================================================

@app.post('/users')
def create_user(x: UserIn):
    """
    POST /users
    【功能】注册一个用户。
    【入参 role】CONSUMER（消费者）/ MERCHANT（商户）/ CHANNEL（渠道）
    """
    if x.role not in ('CONSUMER', 'MERCHANT', 'CHANNEL'):
        raise HTTPException(400, 'role must be CONSUMER / MERCHANT / CHANNEL')
    c = db()
    try:
        c.execute('INSERT INTO user(user_id, display_name, role, status, created_at)'
                  ' VALUES(?,?,?,?,?)',
                  (x.user_id, x.display_name, x.role, 'ACTIVE', now()))
        c.commit()
    except sqlite3.IntegrityError:
        raise HTTPException(409, 'user already exists')
    finally:
        c.close()
    return {'user_id': x.user_id, 'role': x.role, 'status': 'ACTIVE'}


# ============================================================
# 推荐关系接口
# ============================================================

@app.post('/referrals')
def create_referral(x: ReferralIn):
    """
    POST /referrals
    【功能】设置两个用户之间的"直接上级"关系。
    【业务含义】child_user_id 推荐人是 parent_user_id。
    【防护】
      - 不能自推荐（自己推荐自己）
      - 不能形成推荐环（A→B→C→A 会被拒绝）
    """
    if x.child_user_id == x.parent_user_id:
        raise HTTPException(400, 'cannot refer to self')
    c = db()
    try:
        if not c.execute('SELECT 1 FROM user WHERE user_id=?',
                         (x.child_user_id,)).fetchone():
            raise HTTPException(404, 'child user not found')
        if not c.execute('SELECT 1 FROM user WHERE user_id=?',
                         (x.parent_user_id,)).fetchone():
            raise HTTPException(404, 'parent user not found')
        # 防推荐环：如果把 parent 设成 child 的某个下级，就会形成环
        # 用 unbounded + visited-set 严格检测，无 100 层漏洞
        chain = resolve_uplink_chain_unbounded(x.parent_user_id)
        if x.child_user_id in chain:
            raise HTTPException(400, 'referral would create a cycle')
        c.execute('INSERT INTO referral(child_user_id, parent_user_id, created_at)'
                  ' VALUES(?,?,?)',
                  (x.child_user_id, x.parent_user_id, now()))
        c.commit()
    finally:
        c.close()
    return {'child_user_id': x.child_user_id,
            'parent_user_id': x.parent_user_id}


@app.get('/users/{user_id}/uplink')
def get_uplink(user_id: str):
    """
    GET /users/{user_id}/uplink
    【功能】查这个用户的完整推荐链（调试用，无层数上限）。
    """
    chain = resolve_uplink_chain_unbounded(user_id)
    c = db()
    u = c.execute('SELECT user_id, display_name, role, status FROM user WHERE user_id=?',
                  (user_id,)).fetchone()
    c.close()
    if not u:
        raise HTTPException(404, 'user not found')
    return {'user': dict(u), 'uplink_chain': chain}


# ============================================================
# 订单 + 利润分配 + 真实多层分润（核心逻辑）
# ============================================================

@app.post('/orders')
def create_order(x: OrderIn):
    """
    POST /orders
    【功能】下一张订单，自动算积分 + 公司分配 + 多层分润。
    【业务流程】
      1. 校验 SKU 存在、订单号不重复、买家存在
      2. 算：P=售价, C=成本, B=P-C（毛利润）
      3. 算：积分=P, 公司=trunc2(B*165/365), 分润池=trunc2(B*200/365)
      4. 算：allocation_tail = B - 公司 - 分润池（截断尾差，归平台）
      5. 写订单 + 积分账本 + 利润分配
      6. 算多层分润：从买家往上爬推荐链，每层写一条 reward_ledger
         - 推荐链断 → UNALLOCATED_REWARD → 平台
      7. 算 hash（待上链）
    【返回】完整账务结果 + chain_payload_hash
    """
    c = db()
    # ── 第 1 步：校验 ──
    sku = c.execute('SELECT * FROM sku WHERE sku_id=?', (x.sku_id,)).fetchone()
    if not sku:
        c.close(); raise HTTPException(404, 'SKU not found')
    if c.execute('SELECT 1 FROM orders WHERE order_id=?',
                 (x.order_id,)).fetchone():
        c.close(); raise HTTPException(409, 'order already exists')
    buyer = c.execute('SELECT 1 FROM user WHERE user_id=? AND status=\'ACTIVE\'',
                      (x.user_id,)).fetchone()
    if not buyer:
        c.close(); raise HTTPException(404, 'buyer user not found or inactive')

    # ── 第 2 步：算金额 ──
    # Decimal(sku['sale_price'])：从字符串解析回 Decimal（数据库里存的是字符串）
    P = Decimal(sku['sale_price'])
    C = Decimal(sku['cost_price'])
    B = P - C                          # 毛利润
    points = P                         # 消费者积分 = 售价
    # 公司分配：毛利润 × 165/365，向下截断到分
    company = trunc2(B * Decimal(165) / Decimal(365))
    # 分润池：毛利润 × 200/365，向下截断到分
    pool = trunc2(B * Decimal(200) / Decimal(365))
    # 分配尾差：B - 公司 - 分润池，截断到分（这就是 ALLOCATION_TAIL）
    allocation_tail = trunc2(B - company - pool)

    t = now()                           # 当前时间，所有流水都用同一个时间戳

    # ── 第 3 步：写订单主表 ──
    c.execute('INSERT INTO orders VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
              (x.order_id, x.sku_id, x.user_id, str(P), str(C), str(B),
               str(points), 'COMPLETED', RULE_VERSION, t, None, None))

    # ── 第 4 步：写积分账本（EARN 类型，正 delta）──
    c.execute('INSERT INTO point_ledger(order_id,user_id,delta,type,reason,created_at)'
              ' VALUES(?,?,?,?,?,?)',
              (x.order_id, x.user_id, str(points), 'EARN', 'PURCHASE', t))

    # ── 第 5 步：写平台尾差（ALLOCATION_TAIL）──
    # 规则 #2：尾差归平台
    c.execute('INSERT INTO platform_take(order_id,receiver_id,kind,amount,reason,'
              'rule_version,created_at) VALUES(?,?,?,?,?,?,?)',
              (x.order_id, PLATFORM_RECEIVER_ID, 'ALLOCATION_TAIL',
               str(allocation_tail), '165/365 vs 200/365 truncation', RULE_VERSION, t))

    # ── 第 6 步：写利润分配总账 ──
    c.execute('INSERT INTO profit_allocation VALUES (?,?,?,?,?,?)',
              (x.order_id, str(B), str(company), str(pool),
               str(allocation_tail), RULE_VERSION))

    # ── 第 7 步：多层分润 ──
    uplink = resolve_uplink_chain(x.user_id, max_level=MAX_REWARD_LEVEL)
    rewards = []
    distributed_total = Decimal('0.00')      # 实际发放给会员的累加（不计入 UNALLOCATED_REWARD）
    level = 1
    unallocated_reward_acc = Decimal('0.00')  # UNALLOCATED_REWARD 累计（推荐链断的层）

    # 公式：(B × 200/365) × (1/2)^level，截断到分
    # 第 1 层 = 一半，第 2 层 = 四分之一，第 3 层 = 八分之一 ...
    while True:
        raw = B * Decimal(200) / Decimal(365) * (Decimal(1) / (Decimal(2) ** level))
        amount = trunc2(raw)
        # 截断到 0.00 立即停止（业务硬规则）
        if amount == Decimal('0.00'):
            break
        # 超过 MAX_REWARD_LEVEL 强制停止
        if level > MAX_REWARD_LEVEL:
            break

        # 推荐链存在 → 写正向 reward_ledger
        if level - 1 < len(uplink):
            receiver = uplink[level - 1]
            c.execute(
                'INSERT INTO reward_ledger(order_id,receiver_id,level,amount,'
                'rule_version,created_at,reversal_of,reason) '
                'VALUES(?,?,?,?,?,?,NULL,?)',
                (x.order_id, receiver, level, str(amount),
                 RULE_VERSION, t, 'PURCHASE_REWARD'))
            rewards.append({
                'level': level, 'receiver_id': receiver, 'amount': str(amount),
            })
            distributed_total += amount
        else:
            # 推荐链不存在 → UNALLOCATED_REWARD
            unallocated_reward_acc += amount
            rewards.append({
                'level': level, 'receiver_id': PLATFORM_RECEIVER_ID,
                'amount': str(amount),
                'note': 'unresolved uplink, recorded as UNALLOCATED_REWARD -> PLATFORM',
            })

        level += 1

    # ── 第 8 步：算 REWARD_TAIL ──
    # REWARD_TAIL = pool - (distributed_total + unallocated_reward_acc)
    # 含义：奖励池减去"实际发放给会员 + 推荐链不存在但走公式累加的值"
    #      = 截断尾差（公式理论值 vs 截断累加值的差，账务闭合用）
    # 例如 1100/100 案例：547.94 - 547.87 = 0.07
    reward_tail = trunc2(pool - distributed_total - unallocated_reward_acc)

    # ── 第 9 步：写 platform_take（REWARD_TAIL + UNALLOCATED_REWARD）──
    if reward_tail > Decimal('0.00'):
        c.execute('INSERT INTO platform_take(order_id,receiver_id,kind,amount,reason,'
                  'rule_version,created_at) VALUES(?,?,?,?,?,?,?)',
                  (x.order_id, PLATFORM_RECEIVER_ID, 'REWARD_TAIL',
                   str(reward_tail),
                   'pool - sum(actual distributed): (1/2)^n truncation tail -> PLATFORM',
                   RULE_VERSION, t))

    # ── 第 9 步：写 UNALLOCATED_REWARD ──
    if unallocated_reward_acc > Decimal('0.00'):
        c.execute('INSERT INTO platform_take(order_id,receiver_id,kind,amount,reason,'
                  'rule_version,created_at) VALUES(?,?,?,?,?,?,?)',
                  (x.order_id, PLATFORM_RECEIVER_ID, 'UNALLOCATED_REWARD',
                   str(unallocated_reward_acc),
                   'short uplink chain, no real receiver -> PLATFORM (no fake member)',
                   RULE_VERSION, t))

    c.commit()
    c.close()

    # ── 第 10 步：组装返回值 + 算 hash ──
    payload = {
        'order_id': x.order_id,
        'P': str(P), 'C': str(C), 'B': str(B),
        'points': str(points),
        'company': str(company),
        'pool': str(pool),
        'allocation_tail': str(allocation_tail),
        'reward_tail': str(reward_tail),
        'unallocated_reward': str(unallocated_reward_acc),
        'platform_take_total': str(
            allocation_tail + reward_tail + unallocated_reward_acc),
        'rewards': rewards,
        'rule_version': RULE_VERSION,
        'max_reward_level_enforced': MAX_REWARD_LEVEL,
    }
    h = chain_record(x.order_id, 'ORDER_SETTLED', payload)
    return {**payload, 'chain_payload_hash': h}


# ============================================================
# 退款接口（规则 #3：原路回滚）
# ============================================================

@app.post('/orders/{order_id}/refund')
def refund_order(order_id: str, x: RefundIn):
    """
    POST /orders/{order_id}/refund
    【功能】退一张订单，原路回滚分润。
    【必填】reason（退款原因）、actor（操作人）
    【状态机】订单状态 COMPLETED → REFUNDED，重复退款返 409。
    【回滚逻辑】
      1. 买家积分：写一条负 delta 的 REFUND 流水
      2. 每行正向 reward_ledger：写一条负金额的反向流水，reversal_of 指向原行
      3. 平台尾差（platform_take）：不退（规则 #2 决定）
      4. 订单状态机：COMPLETED → REFUNDED
    【append-only】绝不 DELETE，只追加反向流水。
    """
    c = db()
    try:
        # 校验订单存在 + 状态
        o = c.execute('SELECT * FROM orders WHERE order_id=?', (order_id,)).fetchone()
        if not o:
            raise HTTPException(404, 'order not found')
        if o['status'] != 'COMPLETED':
            raise HTTPException(409, f'order status is {o["status"]}, cannot refund')

        t = now()

        # 1) 买家积分反向：负 delta
        c.execute('INSERT INTO point_ledger(order_id,user_id,delta,type,reason,created_at)'
                  ' VALUES(?,?,?,?,?,?)',
                  (order_id, o['user_id'], str(Decimal('0') - Decimal(o['points_earned'])),
                   'REFUND', f'refund by {x.actor}: {x.reason}', t))

        # 2) 分润反向：扫所有正向 reward_ledger，每行写一条反向
        #    排除已经被反向了行（reversal_of IS NULL 表示是原始正向流水）
        forward_rewards = c.execute(
            'SELECT id, receiver_id, level, amount FROM reward_ledger'
            ' WHERE order_id=? AND reversal_of IS NULL',
            (order_id,)).fetchall()
        reversed_rewards = []
        for rw in forward_rewards:
            neg_amount = str(Decimal('0') - Decimal(rw['amount']))
            c.execute(
                'INSERT INTO reward_ledger(order_id,receiver_id,level,amount,'
                'rule_version,created_at,reversal_of,reason) '
                'VALUES(?,?,?,?,?,?,?,?)',
                (order_id, rw['receiver_id'], rw['level'], neg_amount,
                 RULE_VERSION, t, rw['id'],
                 f'refund by {x.actor}: {x.reason}'))
            reversed_rewards.append({
                'original_level': rw['level'],
                'original_receiver': rw['receiver_id'],
                'original_amount': rw['amount'],
                'reversal_amount': neg_amount,
            })

        # 3) 状态机：COMPLETED → REFUNDED
        c.execute('UPDATE orders SET status=?, refunded_at=?, refund_reason=? WHERE order_id=?',
                  ('REFUNDED', t, x.reason, order_id))

        c.commit()
    finally:
        c.close()

    payload = {
        'order_id': order_id,
        'event': 'REFUND',
        'actor': x.actor,
        'reason': x.reason,
        'reversed_rewards': reversed_rewards,
        'note': 'platform_take (allocation_tail / reward_tail) is NOT refunded per rule #2',
        'rule_version': RULE_VERSION,
    }
    h = chain_record(order_id, 'ORDER_REFUNDED', payload)
    return {**payload, 'chain_payload_hash': h}


# ============================================================
# 查询接口
# ============================================================

@app.get('/orders/{order_id}')
def get_order(order_id: str):
    """
    GET /orders/{order_id}
    【功能】查一张订单的完整账目（订单 + 利润分配 + 分润 + 积分流水 + 平台尾差）。
    """
    c = db()
    o = c.execute('SELECT * FROM orders WHERE order_id=?', (order_id,)).fetchone()
    if not o:
        c.close(); raise HTTPException(404, 'order not found')
    a = c.execute('SELECT * FROM profit_allocation WHERE order_id=?',
                  (order_id,)).fetchone()
    r = c.execute('SELECT level,receiver_id,amount,reversal_of,reason FROM reward_ledger'
                  ' WHERE order_id=? ORDER BY id', (order_id,)).fetchall()
    pl = c.execute('SELECT delta,type,reason,created_at FROM point_ledger'
                   ' WHERE order_id=? ORDER BY id', (order_id,)).fetchall()
    pt = c.execute('SELECT kind,amount,reason,receiver_id FROM platform_take'
                   ' WHERE order_id=? ORDER BY id', (order_id,)).fetchall()
    c.close()
    return {
        'order': dict(o),
        'allocation': dict(a) if a else None,
        'rewards': [dict(x) for x in r],
        'point_ledger': [dict(x) for x in pl],
        'platform_take': [dict(x) for x in pt],
    }


@app.get('/orders/{order_id}/audit')
def audit_order(order_id: str):
    """
    GET /orders/{order_id}/audit
    【功能】合规审计时间线：合并所有正向 + 反向流水，按时间排序。
    【用途】上链前的合规评估必须能跑这个接口。
    【包含】
      - ORDER（订单本身）
      - POINT_LEDGER（积分流水）
      - REWARD_LEDGER（分润流水，标记 direction=REVERSAL/FORWARD）
      - PLATFORM_TAKE（平台尾差）
      - REFUND_EVENT（退款事件）
    """
    c = db()
    o = c.execute('SELECT * FROM orders WHERE order_id=?', (order_id,)).fetchone()
    if not o:
        c.close(); raise HTTPException(404, 'order not found')

    timeline = []

    # 1) 订单本身
    timeline.append({
        'seq': 0,
        'kind': 'ORDER',
        'ts': o['created_at'],
        'data': {
            'order_id': o['order_id'],
            'sku_id': o['sku_id'],
            'user_id': o['user_id'],
            'sale_price': o['sale_price'],
            'cost_price': o['cost_price'],
            'gross_profit': o['gross_profit'],
            'points_earned': o['points_earned'],
            'status': o['status'],
            'rule_version': o['rule_version'],
        },
    })

    # 2) 积分账本
    pl = c.execute('SELECT * FROM point_ledger WHERE order_id=? ORDER BY id',
                   (order_id,)).fetchall()
    for i, r in enumerate(pl):
        timeline.append({
            'seq': i + 1,
            'kind': 'POINT_LEDGER',
            'ts': r['created_at'],
            'data': dict(r),
        })

    # 3) 分润账本（带正反向标记）
    rw = c.execute('SELECT * FROM reward_ledger WHERE order_id=? ORDER BY id',
                   (order_id,)).fetchall()
    for i, r in enumerate(rw):
        timeline.append({
            'seq': len(pl) + i + 1,
            'kind': 'REWARD_LEDGER',
            'ts': r['created_at'],
            'data': {
                **dict(r),
                'direction': 'REVERSAL' if r['reversal_of'] else 'FORWARD',
            },
        })

    # 4) 平台尾差
    pt = c.execute('SELECT * FROM platform_take WHERE order_id=? ORDER BY id',
                   (order_id,)).fetchall()
    for i, r in enumerate(pt):
        timeline.append({
            'seq': len(pl) + len(rw) + i + 1,
            'kind': 'PLATFORM_TAKE',
            'ts': r['created_at'],
            'data': dict(r),
        })

    # 5) 退款事件（如果有）
    if o['refunded_at']:
        timeline.append({
            'seq': 999999,
            'kind': 'REFUND_EVENT',
            'ts': o['refunded_at'],
            'data': {
                'order_id': order_id,
                'refunded_at': o['refunded_at'],
                'refund_reason': o['refund_reason'],
            },
        })

    c.close()
    # 按时间排序（同一时间按 seq 稳定排序）
    timeline.sort(key=lambda x: (x['ts'], x['seq']))
    return {
        'order_id': order_id,
        # 关键：用订单创建时的 RULE_VERSION，而不是当前运行版本。
        # 否则历史订单的审计报告会随版本升级而改变（"V2.3 看到的 V2.2 订单"
        # 顶层却写 V2.3），这是审计歧义。
        'rule_version': o['rule_version'],
        'timeline': timeline,
        'note': 'append-only audit trail. Any reversal entries are flagged with direction=REVERSAL.',
    }


@app.get('/users/{user_id}/points')
def get_user_points(user_id: str):
    """
    GET /users/{user_id}/points
    【功能】查用户的积分余额和完整流水。
    【关键】余额 = 所有 point_ledger.delta 的代数和（不存余额字段，永远聚合算）。
    """
    c = db()
    u = c.execute('SELECT user_id, display_name, role, status FROM user'
                  ' WHERE user_id=?', (user_id,)).fetchone()
    if not u:
        c.close(); raise HTTPException(404, 'user not found')
    rows = c.execute(
        'SELECT delta, type, reason, order_id, created_at FROM point_ledger'
        ' WHERE user_id=? ORDER BY id', (user_id,)).fetchall()
    c.close()
    total = Decimal('0.00')
    entries = []
    for r in rows:
        total += Decimal(r['delta'])
        entries.append({**dict(r)})
    return {'user': dict(u), 'balance': str(total), 'entries': entries}


@app.get('/users/{user_id}/rewards')
def get_user_rewards(user_id: str):
    """
    GET /users/{user_id}/rewards
    【功能】查用户的累计奖励（含正向和反向流水）。
    【关键】总奖励 = 所有 amount 代数和（反向流水 amount 是负数，自动减）。
    """
    c = db()
    rows = c.execute(
        'SELECT order_id, level, amount, reversal_of, reason, created_at FROM reward_ledger'
        ' WHERE receiver_id=? ORDER BY id', (user_id,)).fetchall()
    c.close()
    total = Decimal('0.00')
    entries = []
    for r in rows:
        total += Decimal(r['amount'])
        entries.append({**dict(r)})
    return {'user_id': user_id, 'total_reward': str(total), 'entries': entries}


@app.get('/platform/take')
def list_platform_take(order_id: Optional[str] = Query(None),
                       limit: int = Query(100, ge=1, le=10000)):
    """
    GET /platform/take?order_id=xxx&limit=100
    【功能】查平台尾差（合规审计用）。
    【过滤】order_id 可选；不传则按时间倒序返最近 limit 条。
    【永远归 PLATFORM】receiver_id 永远是 PLATFORM_RECEIVER_ID。
    """
    c = db()
    if order_id:
        rows = c.execute(
            'SELECT * FROM platform_take WHERE order_id=? ORDER BY id',
            (order_id,)).fetchall()
    else:
        rows = c.execute(
            'SELECT * FROM platform_take ORDER BY id DESC LIMIT ?',
            (limit,)).fetchall()
    total = Decimal('0.00')
    entries = []
    for r in rows:
        total += Decimal(r['amount'])
        entries.append(dict(r))
    c.close()
    return {
        'receiver_id': PLATFORM_RECEIVER_ID,
        'total_platform_take': str(total),
        'note': '尾差归属规则：永远归平台，不返推荐链。',
        'entries': entries,
    }
