# 实验档案地图

[学习入口](../README.md) · [代码讲解](../learn/01.md) · [项目首页](../../README.md)

## 先选问题，再读报告

| 研究线 | 入口 | 如何使用 |
| --- | --- | --- |
| 最初选题 | [空间余量与执行长度](../../research_spatial_action_round4_20261109/reports/PRIMARY_TOPIC.md) | 了解出发点。早期文献定位只反映当时的检索范围。 |
| Square-MH | [B1 全量](../../gate_b_v2/reports/B1_FULL_REPORT.md) · [B2 确认报告](../../gate_b_v2/reports/b2_confirmation_20261118/B2_CONFIRMATION_CLOSEOUT.md) · [后续 h=4 诊断](../../gate_b_v2/reports/b2_continuation_h4_20261119/B2_CONTINUATION_H4_DIAGNOSTIC_REPORT.md) | 固定长度影响成功率。B2 确认未达主要门槛，后续诊断不能替代确认。 |
| 重新观察后保留哪些动作 | [分量先导](../../component_commitment/FINDINGS.md) · [RoboTwin 双任务](../../pace_robotwin/RESULTS.md) | 叠块新增与损失各 13 次。手机任务也没有净改善。比较 PACE 与固定长度时要看不同固定基线。 |
| 堆叠与接触 | [数学条件](../../cac_geometry/README.md) · [实际轨迹](../../cac_geometry_shadow/RESULTS.md) · [2.1 至 Astra 复核索引](https://github.com/iC0ol/EAI/blob/ba5e8408469dcbd17a1a30495faa7a50308e047d/CAC_EXPERIMENTS.md) | 运动学驱动可重建，接触后的物体运动仍难预测。缺少已确认的危险碰撞，转向通道。 |

## 通道实验时间线

| 阶段 | 报告与证据 | 判断 |
| --- | --- | --- |
| 场景筛选 | [L0 搬书](cac_scene_screening_20261214/RESULTS.md) · [双侧门](cac_passage_20261215/README.md) | 原任务太容易。狭窄通道能暴露实体碰撞，但提高难度本身不能证明重看有用。 |
| A–C | [固定预算改时机与新旧图](cac_timing_20261215/README.md) | 保留作基础对照。等余量条件下三种时机成功的是相同两例。 |
| D–G | [移动门与响应延迟](cac_reactivity_20261215/README.md) | 原策略只改重看时机的上限很低，附加纠偏可改善过门。 |
| H–I | [运动分叉](cac_fork_20261215/README.md) | 有共同动作也能达到 35/36。仅与较弱固定方案比较会高估额外帧的价值。 |
| J–P | [方向冲突、放手与放稳](cac_postpassage_20261216/REPORT.md#j-p) | 保留作反馈干预正例。22 个方案的共同选择上限仅适用于第一组、有限菜单和相同初态。 |
| Q–T | [对准、腕图与幅度](cac_postpassage_20261216/REPORT.md#q-t) | 真值对准可以影响结果。方向识别率不能替代实际放稳。 |
| U–V | [门控与闭环续跑](cac_postpassage_20261216/REPORT.md#u-v) | 预设门控没有超过无条件方案，暂停调阈值。 |
| W–Y | [放置方向配对](cac_postpassage_20261216/REPORT.md#w-y) | W 选了已知反例，X 有天花板效应。不可合并。 |
| Z | [镜像架体](cac_mirror_20261216/REPORT.md) · [预设判据](cac_mirror_20261216/criteria.csv) | 腕图与自然续跑逐例一致，方向增量与整体改进均未通过。暂停这一放置路线。 |

## 对应的工作站源码

下表是本机目录名，公开副本只提供报告和选定的结果。阅读时先看协议，再找执行入口，最后对照评分脚本。不要从旧启动脚本开始。

| 想追踪的环节 | 工作站根目录下的源码或记录 |
| --- | --- |
| 何时取下一块、实际执行几步 | `cac_scene_screening_20261214/plan.py` → `cac_passage_20261215/run_passage.py` |
| 如何做同一初态的配对 | `cac_timing_20261215/complete_pairs.py` → `score.py` |
| 方向读取与横向动作修正 | `cac_reactivity_20261215/motion.py` → `cac_conflict_20261215/online_roll.py` |
| 原目标、实体接触、放稳 | `cac_settle_20261215/metrics.py`、`certificate.py`、`all_pairs.csv` |
| 放置误差、动作与释放 | `cac_placement_20261215`、`cac_observe_20261215`、`cac_control_20261215`、`cac_amplitude_20261215` |
| 门控、后缀及镜像设计 | `cac_trigger_20261216`、`cac_suffix_20261216`、`cac_pulse_20261216`、`cac_direction_20261216`、`cac_evidence_20261216` |
| Z 如何隔离五种放置方案 | `cac_mirror_20261216/engine.py` → `audit_z.py` → `report_z.py` |

## 来源和范围

本目录中的七个带日期子目录来自已公开的 [ba5e840](https://github.com/iC0ol/EAI/tree/ba5e8408469dcbd17a1a30495faa7a50308e047d)，共 59 份文件，按原文件名和内容保存。原发布分支、原始开发目录与各阶段口径均保留。后续复算放在独立分析目录。若旧报告写着“下一轮”，只代表写作当时的设想。
