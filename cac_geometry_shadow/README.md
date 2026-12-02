# CAC V1.1 实验二 · RoboTwin 叠块几何旁路验证

在冻结的叠三块 π₀.₅ 上，PACE 与 Fixed50 产生真实仿真轨迹。旁路只在绿块已被抓稳、靠近红块且尚无两块间活跃接触的查询起点，用当时的仿真几何和原始指令预测后续前缀。两种实际执行方法分别提供自适应与长动作块的暴露。几何建议没有发给机器人。

- [结果报告](RESULTS.md)给出独立验证的分母、覆盖、停止原因、与两种主要对照的差异和物理解释。
- [研究协议](PROTOCOL.md)和[分析规则](analysis_rules.json)记录分组与判据。[开发集冻结值](results/calibration.json)绑定误差范围、对照阈值、源码和资产摘要。
- [采集与恢复](COLLECT.md)说明模型、SAPIEN 观测时序、颜色实体映射及场景配对。[分析与复算](ANALYSIS.md)说明六维坐标、校准、删失和图表。
- [验证集汇总](results/validation_summary.json)、[逐查询数据](results/validation_blocks.json)和[独立原始轨迹审计](results/audit_validation.json)可追到实际运行、场景、查询、原生步与物理子步。[示例曲线](results/validation_examples.png)使用预先固定的选择顺序。
- 公开检出可在仓库根目录运行 `python3 -B cac_geometry_shadow/verify_public.py`，用标准库从逐查询数据复算开发误差范围、中心距离预算匹配和验证判定。原始轨迹与模型保存在工作站。原始审计入口为 `audit_pilot.py --stage smoke|development|validation`，需使用已有 NumPy/SciPy 环境。

完整 V1.1 前缀需要整机安全和连续运动包络。此处的局部经验建议使用有限立方体、校准误差与离散路径节点，作用范围限于本批 oracle 旁路。
