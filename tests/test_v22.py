"""
V2.2 测试覆盖：
  - 规则 #1：MAX_REWARD_LEVEL 硬上限
  - 规则 #2：尾差归平台（PLATFORM），不进推荐链
  - 规则 #3：退款原路回滚分润
  - 规则 #4：审计时间线 + append-only + 防重复退款

V2.2.1 新增测试：
  - A：截断尾差 ALLOCATION_TAIL → PLATFORM
  - B：多层截断 REWARD_TAIL 是保留 kind，当前公式不触发
  - C：推荐链不足 → UNALLOCATED_REWARD → PLATFORM（不伪造虚拟 receiver）
"""

import os
from decimal import Decimal
from fastapi.testclient import TestClient

from app.main import app, init_db, MAX_REWARD_LEVEL, PLATFORM_RECEIVER_ID

client = TestClient(app)


def reset_db():
    """清库 + 重新初始化"""
    if os.path.exists('circle_points.db'):
        os.remove('circle_points.db')
    init_db()


def setup():
    """
    准备标准 4 人推荐链：
      U001 <- U002 <- U003 <- U004
    """
    reset_db()
    for uid, name in [('U001', 'A'), ('U002', 'B'), ('U003', 'C'), ('U004', 'D')]:
        client.post('/users', json={'user_id': uid, 'display_name': name})
    client.post('/referrals', json={'child_user_id': 'U002', 'parent_user_id': 'U001'})
    client.post('/referrals', json={'child_user_id': 'U003', 'parent_user_id': 'U002'})
    client.post('/referrals', json={'child_user_id': 'U004', 'parent_user_id': 'U003'})
    client.post('/skus', json={
        'sku_id': 'SKU001', 'name': '测试商品',
        'sale_price': '1100.00', 'cost_price': '100.00'})


def setup_deep_chain(n=15):
    """
    建 n 层深的推荐链（U001 顶层, U(n+1) 是买家）。
    用于测试"推荐链够长"场景下没有 UNALLOCATED_REWARD。
    """
    reset_db()
    users = [f'U{i:03d}' for i in range(1, n + 2)]
    for uid in users:
        client.post('/users', json={'user_id': uid, 'display_name': uid})
    for i in range(1, n + 1):
        client.post('/referrals',
                    json={'child_user_id': f'U{i+1:03d}',
                          'parent_user_id': f'U{i:03d}'})
    client.post('/skus', json={
        'sku_id': 'SKU001', 'name': '测试商品',
        'sale_price': '1100.00', 'cost_price': '100.00'})
    return users[-1]


# ============================================================
# 规则 #1：MAX_REWARD_LEVEL 硬编码
# ============================================================

def test_deep_chain_15_levels_no_tail():
    """
    15 层深的推荐链 → 全部 15 层都有正向 reward_ledger，没有 UNALLOCATED_REWARD。
    """
    buyer = setup_deep_chain(n=15)
    r = client.post('/orders', json={
        'order_id': 'ORDER_DEEP', 'sku_id': 'SKU001', 'user_id': buyer})
    assert r.status_code == 200, r.text
    data = r.json()
    # 15 层都应进入推荐链，没有 PLATFORM receiver
    for reward in data['rewards']:
        assert reward['receiver_id'] != 'PLATFORM', \
            f'level {reward["level"]} should not be PLATFORM with deep chain'
    # UNALLOCATED_REWARD 应为 0
    assert Decimal(data['unallocated_reward']) == Decimal('0.00')


def test_max_reward_level_constant():
    """MAX_REWARD_LEVEL 是硬编码常量"""
    assert MAX_REWARD_LEVEL == 15
    r = client.get('/health')
    assert r.json()['max_reward_level'] == 15
    assert r.json()['platform_receiver_id'] == 'PLATFORM'


# ============================================================
# 规则 #2：尾差归平台
# ============================================================

def test_allocation_tail_goes_to_platform():
    """
    验证：1000 - 452.05 - 547.94 = 0.01 → ALLOCATION_TAIL → PLATFORM
    """
    setup()
    r = client.post('/orders', json={
        'order_id': 'ORDER001', 'sku_id': 'SKU001', 'user_id': 'U004'})
    assert r.status_code == 200
    assert Decimal(r.json()['allocation_tail']) == Decimal('0.01')
    assert Decimal(r.json()['platform_take_total']) >= Decimal('0.01')


def test_reward_tail_goes_to_platform_not_uplink():
    """
    V2.2.1：推荐链不存在 → UNALLOCATED_REWARD（不再是 REWARD_TAIL）。
    验证没有虚拟 receiver。
    """
    setup()
    r = client.post('/orders', json={
        'order_id': 'ORDER002', 'sku_id': 'SKU001', 'user_id': 'U004'})
    assert r.status_code == 200
    data = r.json()
    assert Decimal(data['unallocated_reward']) > Decimal('0.00')
    for reward in data['rewards']:
        assert reward['receiver_id'] is not None, \
            f'no fake receivers allowed, level {reward["level"]}'
        if reward['level'] >= 4:
            assert reward['receiver_id'] == 'PLATFORM'


def test_platform_take_queryable():
    """
    GET /platform/take 应返回当前订单的尾差记录。
    V2.2.1 现实：
      - ALLOCATION_TAIL 和 UNALLOCATED_REWARD 一定会触发
      - REWARD_TAIL 是未来兼容 kind，当前 (1/2)^n + break 公式下不触发
    """
    setup()
    client.post('/orders', json={
        'order_id': 'ORDER003', 'sku_id': 'SKU001', 'user_id': 'U004'})
    r = client.get('/platform/take')
    assert r.status_code == 200
    data = r.json()
    assert data['receiver_id'] == 'PLATFORM'
    kinds = {e['kind'] for e in data['entries']}
    assert 'ALLOCATION_TAIL' in kinds
    assert 'UNALLOCATED_REWARD' in kinds
    assert Decimal(data['total_platform_take']) > Decimal('0.00')


# ============================================================
# 规则 #3：退款原路回滚
# ============================================================

def test_refund_rolls_back_rewards_to_original_receivers():
    """
    验证退款时：
      - 每个正向 reward_ledger 都生成反向流水
      - 接收人还是原人（U003 / U002 / U001）
      - 金额变成负数
    """
    setup()
    client.post('/orders', json={
        'order_id': 'ORDER004', 'sku_id': 'SKU001', 'user_id': 'U004'})
    r = client.get('/users/U001/rewards')
    assert Decimal(r.json()['total_reward']) == Decimal('68.49')

    rr = client.post('/orders/ORDER004/refund',
                     json={'reason': '客户申请退款', 'actor': 'admin@company'})
    assert rr.status_code == 200
    data = rr.json()

    # 推荐链 3 层 → 3 行正向 → 3 行反向
    assert len(data['reversed_rewards']) == 3

    reversed_by_receiver = {}
    for rw in data['reversed_rewards']:
        reversed_by_receiver.setdefault(rw['original_receiver'], Decimal('0.00'))
        reversed_by_receiver[rw['original_receiver']] += Decimal(rw['reversal_amount'])

    assert reversed_by_receiver['U003'] == Decimal('-273.97')
    assert reversed_by_receiver['U002'] == Decimal('-136.98')
    assert reversed_by_receiver['U001'] == Decimal('-68.49')


def test_refund_resets_user_points():
    """验证退款后买家积分归零"""
    setup()
    client.post('/orders', json={
        'order_id': 'ORDER005', 'sku_id': 'SKU001', 'user_id': 'U004'})
    r = client.get('/users/U004/points')
    assert Decimal(r.json()['balance']) == Decimal('1100.00')

    client.post('/orders/ORDER005/refund',
                json={'reason': '测试退款', 'actor': 'qa'})

    r = client.get('/users/U004/points')
    assert Decimal(r.json()['balance']) == Decimal('0.00')


def test_refund_is_idempotent_no_double_refund():
    """验证状态机防重复退款：第二次返 409"""
    setup()
    client.post('/orders', json={
        'order_id': 'ORDER006', 'sku_id': 'SKU001', 'user_id': 'U004'})
    client.post('/orders/ORDER006/refund',
                json={'reason': 'first refund', 'actor': 'admin'})
    r = client.post('/orders/ORDER006/refund',
                    json={'reason': 'second refund', 'actor': 'admin'})
    assert r.status_code == 409


def test_refund_reason_required():
    """验证退款时 reason 必填"""
    setup()
    client.post('/orders', json={
        'order_id': 'ORDER007', 'sku_id': 'SKU001', 'user_id': 'U004'})
    r = client.post('/orders/ORDER007/refund',
                    json={'reason': '', 'actor': 'admin'})
    assert r.status_code == 422  # Pydantic 校验


def test_platform_take_not_refunded():
    """
    规则 #2：尾差归平台后即使退款也不退。
    验证：退款前后 platform_take 总和不变。
    """
    setup()
    client.post('/orders', json={
        'order_id': 'ORDER008', 'sku_id': 'SKU001', 'user_id': 'U004'})

    r = client.get('/platform/take')
    total_before = Decimal(r.json()['total_platform_take'])

    client.post('/orders/ORDER008/refund',
                json={'reason': '测试', 'actor': 'qa'})

    r = client.get('/platform/take')
    total_after = Decimal(r.json()['total_platform_take'])
    assert total_before == total_after


# ============================================================
# 规则 #4：审计时间线
# ============================================================

def test_audit_timeline_returns_full_history():
    """
    GET /orders/{id}/audit 应返回完整正向 + 反向时间线。
    包含：ORDER / POINT_LEDGER / REWARD_LEDGER / PLATFORM_TAKE / REFUND_EVENT
    """
    setup()
    client.post('/orders', json={
        'order_id': 'ORDER009', 'sku_id': 'SKU001', 'user_id': 'U004'})
    client.post('/orders/ORDER009/refund',
                json={'reason': 'audit test', 'actor': 'auditor'})

    r = client.get('/orders/ORDER009/audit')
    assert r.status_code == 200
    data = r.json()
    kinds = [e['kind'] for e in data['timeline']]

    assert 'ORDER' in kinds
    assert 'POINT_LEDGER' in kinds
    assert 'REWARD_LEDGER' in kinds
    assert 'PLATFORM_TAKE' in kinds
    assert 'REFUND_EVENT' in kinds

    # 推荐链 3 层 → 3 行反向 reward_ledger
    reversal_count = sum(
        1 for e in data['timeline']
        if e['kind'] == 'REWARD_LEDGER' and e['data']['direction'] == 'REVERSAL')
    assert reversal_count == 3


def test_audit_timeline_preserves_rule_version():
    """审计时间线必须带当前 RULE_VERSION"""
    setup()
    client.post('/orders', json={
        'order_id': 'ORDER010', 'sku_id': 'SKU001', 'user_id': 'U004'})
    r = client.get('/orders/ORDER010/audit')
    assert r.json()['rule_version'] == 'V2.2.1'


# ============================================================
# V2.2.1：把"推荐链不存在"拆出为 UNALLOCATED_REWARD
# ============================================================

def test_v221_A_allocation_tail_kind():
    """
    测试 A：截断尾差 → ALLOCATION_TAIL → PLATFORM
    1000 - 452.05 - 547.94 = 0.01
    """
    setup()
    r = client.post('/orders', json={
        'order_id': 'ORDER_A', 'sku_id': 'SKU001', 'user_id': 'U004'})
    assert r.status_code == 200
    r2 = client.get('/platform/take?order_id=ORDER_A')
    entries = r2.json()['entries']
    allocation_entries = [e for e in entries if e['kind'] == 'ALLOCATION_TAIL']
    assert len(allocation_entries) == 1
    assert allocation_entries[0]['receiver_id'] == 'PLATFORM'
    assert Decimal(allocation_entries[0]['amount']) == Decimal('0.01')


def test_v221_B_multi_level_truncation_reward_tail():
    """
    测试 B：REWARD_TAIL 是保留 kind，当前公式下不触发。
    验证截断到 0 时立即停止，不积累 REWARD_TAIL。
    """
    setup()
    r = client.post('/orders', json={
        'order_id': 'ORDER_B', 'sku_id': 'SKU001', 'user_id': 'U004'})
    assert r.status_code == 200
    r2 = client.get('/platform/take?order_id=ORDER_B')
    kinds = {e['kind'] for e in r2.json()['entries']}
    assert 'REWARD_TAIL' not in kinds, \
        f'REWARD_TAIL should not trigger under (1/2)^n + break logic, got {kinds}'


def test_v221_C_short_uplink_uses_unallocated_reward():
    """
    测试 C：推荐链不足 → UNALLOCATED_REWARD → PLATFORM
    没有虚拟会员，没有 LEVEL_X_RECEIVER。
    """
    reset_db()
    # 只建 3 层链：U002 <- U003 <- U004
    client.post('/users', json={'user_id': 'U002', 'display_name': 'B'})
    client.post('/users', json={'user_id': 'U003', 'display_name': 'C'})
    client.post('/users', json={'user_id': 'U004', 'display_name': 'D'})
    client.post('/referrals', json={'child_user_id': 'U003', 'parent_user_id': 'U002'})
    client.post('/referrals', json={'child_user_id': 'U004', 'parent_user_id': 'U003'})
    client.post('/skus', json={
        'sku_id': 'SKU001', 'name': '测试商品',
        'sale_price': '1100.00', 'cost_price': '100.00'})

    r = client.post('/orders', json={
        'order_id': 'ORDER_C', 'sku_id': 'SKU001', 'user_id': 'U004'})
    assert r.status_code == 200
    data = r.json()

    # 三种 kind 应有
    r2 = client.get('/platform/take?order_id=ORDER_C')
    kinds = {e['kind'] for e in r2.json()['entries']}
    assert 'UNALLOCATED_REWARD' in kinds

    unalloc = [e for e in r2.json()['entries'] if e['kind'] == 'UNALLOCATED_REWARD']
    assert all(e['receiver_id'] == 'PLATFORM' for e in unalloc)
    assert Decimal(unalloc[0]['amount']) > Decimal('0.00')

    # 没有虚拟 receiver
    for reward in data['rewards']:
        if reward['level'] >= 4:  # 推荐链只到第 3 层
            assert reward['receiver_id'] == 'PLATFORM'
            assert 'UNALLOCATED' in reward['note']

    # 验证 reward_ledger 表里没有任何 LEVEL_X_RECEIVER 或 None
    r3 = client.get('/orders/ORDER_C')
    order_data = r3.json()
    fake_rewards = [x for x in order_data['rewards']
                    if x['receiver_id'] and 'LEVEL_' in x['receiver_id']]
    none_rewards = [x for x in order_data['rewards']
                    if x['receiver_id'] is None and x['amount'] != '0.00']
    assert len(fake_rewards) == 0, f'no fake LEVEL_X_RECEIVER: {fake_rewards}'
    assert len(none_rewards) == 0, f'no None receiver with positive amount: {none_rewards}'


if __name__ == '__main__':
    test_deep_chain_15_levels_no_tail()
    test_max_reward_level_constant()
    test_allocation_tail_goes_to_platform()
    test_reward_tail_goes_to_platform_not_uplink()
    test_platform_take_queryable()
    test_refund_rolls_back_rewards_to_original_receivers()
    test_refund_resets_user_points()
    test_refund_is_idempotent_no_double_refund()
    test_refund_reason_required()
    test_platform_take_not_refunded()
    test_audit_timeline_returns_full_history()
    test_audit_timeline_preserves_rule_version()
    # V2.2.1
    test_v221_A_allocation_tail_kind()
    test_v221_B_multi_level_truncation_reward_tail()
    test_v221_C_short_uplink_uses_unallocated_reward()
    print('ALL V2.2.1 TESTS PASSED')
