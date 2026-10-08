"""
================================================================================
                circle-points  测试文件总览
================================================================================

【给小白看的】

所有测试都在 tests/ 目录下：
  test_model.py  - V2.0 经济模型纯计算测试（不需要数据库）
  test_v21.py    - V2.1 用户 + 推荐关系测试
  test_v22.py    - V2.2 退款 + 尾差 + 审计 + V2.2.1 三种 kind 测试

────────────────────────────────────────────────────────────────────
■ 怎么跑
────────────────────────────────────────────────────────────────────
全部测试：
  .venv\\Scripts\\python.exe -m pytest tests/ -v

跑单个文件：
  .venv\\Scripts\\python.exe -m pytest tests/test_v22.py -v

跑单个测试函数：
  .venv\\Scripts\\python.exe -m pytest tests/test_v22.py::test_refund_resets_user_points -v

────────────────────────────────────────────────────────────────────
■ 怎么写新测试
────────────────────────────────────────────────────────────────────
1. 抄一个已有的测试函数改
2. 用 setup() 或 reset_db() 准备干净环境
3. 用 client.post(...) / client.get(...) 调用 API
4. assert 验证返回值

────────────────────────────────────────────────────────────────────
■ 什么时候必须改测试
────────────────────────────────────────────────────────────────────
- 加了新接口 → 加测试
- 改了业务规则（MAX_REWARD_LEVEL / 公式 / 状态机）→ 改测试
- 加了新表 → 加测试覆盖

================================================================================
"""

from decimal import Decimal, ROUND_DOWN


def t(x):
    """Decimal 截断到 2 位小数（和 main.py 的 trunc2 同语义）"""
    return Decimal(x).quantize(Decimal('0.01'), rounding=ROUND_DOWN)


def test_1100_sku():
    """
    V2.0 经济模型验证：
    P=1100, C=100, B=1000
    公司 = trunc2(B*165/365) = 452.05
    分润池 = trunc2(B*200/365) = 547.94
    15 层分润 = [273.97, 136.98, 68.49, ..., 0.01]
    """
    P = Decimal('1100')
    C = Decimal('100')
    B = P - C
    assert B == Decimal('1000')
    assert P == Decimal('1100')
    assert t(B * Decimal(165) / Decimal(365)) == Decimal('452.05')
    assert t(B * Decimal(200) / Decimal(365)) == Decimal('547.94')
    expected = ['273.97', '136.98', '68.49', '34.24', '17.12',
                '8.56', '4.28', '2.14', '1.07', '0.53',
                '0.26', '0.13', '0.06', '0.03', '0.01']
    got = []
    n = 1
    while True:
        a = t(B * Decimal(200) / Decimal(365) * (Decimal(1) / (Decimal(2) ** n)))
        if a == Decimal('0.00'):
            break
        got.append(str(a))
        n += 1
    assert got == expected
    assert sum(map(Decimal, got)) == Decimal('547.87')
