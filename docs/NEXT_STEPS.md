# 下一步开发清单

## P0：现在立即做
1. 本地运行 FastAPI MVP。
2. 用 1100/100 SKU 创建 ORDER001，验证结果。
3. 建立真实的 channel genealogy（不要使用 LEVEL_x_RECEIVER 占位）。
4. 确认尾差账户归属；当前代码只记录，不自动归属。
5. 增加积分消费/退款/取消订单反向流水。

## P1：本地MVP第二版
- 用户表、商户表、渠道关系表
- SKU成本/价格历史
- 订单支付、完成、退款状态机
- 积分余额从流水聚合
- 分润结算批次
- 幂等键与重复订单保护
- 审计日志
- 规则版本表与SHA256 hash

## P2：长安链PoC
- ChainMaker本地网络
- Merchant/Order/Ledger三个合约
- 后端ChainAdapter替换当前hash stub
- 链上只存关键结果和hash，不存PII

## P3：腾讯云/建行PoC
- 腾讯云部署业务API、DB、ChainMaker PoC
- 建行确认接口、节点角色、网络/云环境要求
- 再决定生产部署位置
