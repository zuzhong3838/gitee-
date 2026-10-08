"""
V2.1 测试：用户 + 推荐关系 + 按推荐链分润 + 余额账本聚合

每个测试用 TestClient 直接调 HTTP 接口，不启 uvicorn。
"""

import os
from decimal import Decimal
from fastapi.testclient import TestClient

from app.main import app, init_db

client = TestClient(app)


def reset_db():
    """删数据库 → 重新初始化（保证测试之间互不污染）"""
    if os.path.exists('circle_points.db'):
        os.remove('circle_points.db')
    init_db()


def setup_basic():
    """
    准备一个标准的"4 人推荐链"环境：
      U001 (顶层)
       ↑
      U002
       ↑
      U003
       ↑
      U004 (买家)
    + SKU001（1100 元商品）
    """
    reset_db()
    client.post('/users', json={'user_id': 'U001', 'display_name': 'A'})
    client.post('/users', json={'user_id': 'U002', 'display_name': 'B'})
    client.post('/users', json={'user_id': 'U003', 'display_name': 'C'})
    client.post('/users', json={'user_id': 'U004', 'display_name': 'D'})
    client.post('/skus', json={
        'sku_id': 'SKU001', 'name': '测试商品',
        'sale_price': '1100.00', 'cost_price': '100.00'})


# ============================================================
# 推荐链分润正确性
# ============================================================

def test_1100_full_chain_3_levels():
    """
    场景：U004 买东西，推荐链 3 层。
    验证：
      - 第 1 层 273.97 → U003
      - 第 2 层 136.98 → U002
      - 第 3 层 68.49  → U001
      - 第 4 层起（推荐链已断）→ UNALLOCATED_REWARD（V2.2.1 行为）
    """
    setup_basic()
    client.post('/referrals', json={'child_user_id': 'U002', 'parent_user_id': 'U001'})
    client.post('/referrals', json={'child_user_id': 'U003', 'parent_user_id': 'U002'})
    client.post('/referrals', json={'child_user_id': 'U004', 'parent_user_id': 'U003'})

    r = client.post('/orders', json={
        'order_id': 'ORDER100',
        'sku_id': 'SKU001',
        'user_id': 'U004'})
    assert r.status_code == 200, r.text
    data = r.json()
    assert Decimal(data['B']) == Decimal('1000.00')
    assert Decimal(data['company']) == Decimal('452.05')
    assert Decimal(data['pool']) == Decimal('547.94')

    rewards = data['rewards']
    assert len(rewards) == 15, f'expected 15 levels, got {len(rewards)}'
    assert rewards[0]['receiver_id'] == 'U003'
    assert rewards[1]['receiver_id'] == 'U002'
    assert rewards[2]['receiver_id'] == 'U001'
    assert rewards[0]['amount'] == '273.97'
    assert rewards[1]['amount'] == '136.98'
    assert rewards[2]['amount'] == '68.49'
    assert rewards[14]['amount'] == '0.01'
    # V2.2.1：第 4 层起归 PLATFORM（不是 None）
    assert rewards[3]['receiver_id'] == 'PLATFORM'
    assert rewards[14]['receiver_id'] == 'PLATFORM'
    # 未分配奖励字段 > 0
    assert Decimal(r.json()['unallocated_reward']) > Decimal('0.00')


def test_short_chain_falls_into_tail():
    """
    场景：U002 只有 1 个上级（U001），推荐链短。
    验证：第 1 层给 U001，第 2 层起归 PLATFORM。
    """
    reset_db()
    client.post('/users', json={'user_id': 'U001', 'display_name': 'A'})
    client.post('/users', json={'user_id': 'U002', 'display_name': 'B'})
    client.post('/referrals', json={'child_user_id': 'U002', 'parent_user_id': 'U001'})
    client.post('/skus', json={
        'sku_id': 'SKU001', 'name': '测试商品',
        'sale_price': '1100.00', 'cost_price': '100.00'})

    r = client.post('/orders', json={
        'order_id': 'ORDER200',
        'sku_id': 'SKU001',
        'user_id': 'U002'})
    assert r.status_code == 200, r.text
    rewards = r.json()['rewards']
    assert rewards[0]['receiver_id'] == 'U001'
    # V2.2.1：归 PLATFORM
    assert rewards[1]['receiver_id'] == 'PLATFORM'
    assert 'PLATFORM' in rewards[1]['note']
    assert Decimal(r.json()['unallocated_reward']) > Decimal('0.00')


# ============================================================
# 积分账本聚合（余额永远从账本算）
# ============================================================

def test_points_balance_is_ledger_sum():
    """
    验证：用户余额 = 所有 point_ledger.delta 代数和。
    不存余额字段，永远从账本聚合算。
    """
    setup_basic()
    client.post('/users', json={'user_id': 'BUYER', 'display_name': '买家'})
    client.post('/skus', json={
        'sku_id': 'SKU002', 'name': '另一商品',
        'sale_price': '500.00', 'cost_price': '100.00'})

    client.post('/orders', json={
        'order_id': 'ORDER300', 'sku_id': 'SKU002', 'user_id': 'BUYER'})

    r = client.get('/users/BUYER/points')
    assert r.status_code == 200
    assert r.json()['balance'] == '500.00'
    assert r.json()['entries'][0]['type'] == 'EARN'
    assert r.json()['entries'][0]['delta'] == '500.00'


# ============================================================
# 推荐关系安全约束
# ============================================================

def test_cannot_refer_self():
    """自推荐（A 推荐 A）应被拒绝"""
    setup_basic()
    r = client.post('/referrals', json={
        'child_user_id': 'U001', 'parent_user_id': 'U001'})
    assert r.status_code == 400


def test_cycle_prevention():
    """
    推荐环防护：
    链 U001<-U002<-U003<-U004
    试图设 U001 的 parent=U004（U004 是 U001 的后代）
    应被识别为环并拒绝。
    """
    setup_basic()
    client.post('/referrals', json={'child_user_id': 'U002', 'parent_user_id': 'U001'})
    client.post('/referrals', json={'child_user_id': 'U003', 'parent_user_id': 'U002'})
    client.post('/referrals', json={'child_user_id': 'U004', 'parent_user_id': 'U003'})
    r = client.post('/referrals', json={
        'child_user_id': 'U001', 'parent_user_id': 'U004'})
    assert r.status_code == 400, r.text


def test_buyer_must_exist():
    """买家必须先注册（V2.1 起订单消费者必须是已注册用户）"""
    setup_basic()
    r = client.post('/orders', json={
        'order_id': 'ORDER400', 'sku_id': 'SKU001', 'user_id': 'NOBODY'})
    assert r.status_code == 404


def test_uplink_endpoint():
    """GET /users/{id}/uplink 返回完整推荐链"""
    setup_basic()
    client.post('/referrals', json={'child_user_id': 'U002', 'parent_user_id': 'U001'})
    client.post('/referrals', json={'child_user_id': 'U003', 'parent_user_id': 'U002'})
    r = client.get('/users/U003/uplink')
    assert r.status_code == 200
    assert r.json()['uplink_chain'] == ['U002', 'U001']


def test_rewards_endpoint():
    """GET /users/{id}/rewards 返回累计奖励"""
    setup_basic()
    client.post('/referrals', json={'child_user_id': 'U002', 'parent_user_id': 'U001'})
    client.post('/referrals', json={'child_user_id': 'U003', 'parent_user_id': 'U002'})
    client.post('/referrals', json={'child_user_id': 'U004', 'parent_user_id': 'U003'})
    client.post('/orders', json={
        'order_id': 'ORDER500', 'sku_id': 'SKU001', 'user_id': 'U004'})

    r = client.get('/users/U001/rewards')
    assert r.status_code == 200
    total = Decimal(r.json()['total_reward'])
    # U001 是第 3 层，金额 = 68.49
    assert total == Decimal('68.49')


if __name__ == '__main__':
    test_1100_full_chain_3_levels()
    test_short_chain_falls_into_tail()
    test_points_balance_is_ledger_sum()
    test_cannot_refer_self()
    test_cycle_prevention()
    test_buyer_must_exist()
    test_uplink_endpoint()
    test_rewards_endpoint()
    print('ALL V2.1 TESTS PASSED')
