# CAC 研究与学习入口

**一次预测很多步，究竟走到哪一步值得更新计划？** 读这组实验时，先看机器人何时拿到新信息，再看谁把信息变成了新动作，最后核对任务有没有真正完成。

## 从一个例子开始

1. **十分钟读懂控制循环。** [讲解 01](learn/01.md) 从第 105 步开始，跟着初态 36 和 37 找到第二次查询。只需要会读 Python 的循环和切片。
2. **自己给三种方案打分。** 打开 [静态门逐条记录](archive/cac_timing_20261215/tables/outcomes.csv)，筛选 `stage=observed`、`width_mm=150`。行按初态、列按 k 摆开。先选整列，再尝试每行分别选。两种得分回答不同问题。
3. **跟着程序复算。** [复算 01](analysis/01_timing/README.md) 用 500 条 Square-MH 整局记录核对改长度的代价，再看搬书时的图像变化、动作和物理结局。无需 GPU。
4. **读一个正例和一个反例。** 对照 [动态门 J–P](archive/cac_postpassage_20261216/REPORT.md#j-p) 与 [镜像架体 Z](archive/cac_mirror_20261216/REPORT.md)。前者的门在共同动作执行后才开始移动，后者的架体位置从重置时就能观察到。
5. **换一张画面看结果。** [交互讲解 02](analysis/02_swap/lesson.html) 默认打开 39 右。切换 S0、X0 和 SS，再对照[实验报告](analysis/02_swap/README.md)和[执行代码](analysis/02_swap/experiment.py#L112-L131)，区分画面改变、动作改变和任务成功。
6. **同样的纠偏，什么时候要先换计划？** 打开[交互讲解 03](analysis/03_choice/lesson.html)，连点两次“37 号切换手偏方向”，比较 P 和 B。再看[结果图](analysis/03_choice/conditions.png)与[代码讲解](analysis/03_choice/REPRODUCE.md)。交互页可下载后用浏览器离线打开。
7. **需要追查出处时再查[档案地图](archive/README.md)。** 同一初态的多个方向、采样键、控制方案是配对重复，不能当成多批独立验证。

## 四个很容易混淆的问题

| 研究问题 | 实际改变了什么 | 可以用的证据 |
| --- | --- | --- |
| 整个回合固定走几步再看？ | 回合内每次执行相同长度，调用次数也变 | [B1 Full](../gate_b_v2/reports/B1_FULL_REPORT.md) |
| 只有一次额外重看机会，放在哪一步？ | 十步内只调整两段长度，后面恢复原频率 | [反馈时机 A–C](archive/cac_timing_20261215/README.md) |
| 看到了以后，原策略能解决吗？ | 固定时刻后单独改变模型或纠偏规则的输入 | [动态通道 D–G](archive/cac_reactivity_20261215/README.md) · [J–P](archive/cac_postpassage_20261216/REPORT.md#j-p) · [实验 02](analysis/02_swap/README.md) |
| 已有纠偏时还需要重新规划吗？ | 保持同一次纠偏，比较加在原计划和新计划上的成败 | [实验 03](analysis/03_choice/README.md) · [逐例表](analysis/03_choice/runs.csv) |

最值得继续查的是**已有局部纠偏时，哪些信号能提前判断换计划的收益**。同向偏移时继续执行常能成功。反向偏移时，有些初态需要同时换计划和纠偏。即使两个方向的视觉变化幅度一样，能否从中获益也取决于允许执行的动作。[研究定位与投稿边界](analysis/03_choice/RELATED.md)

## 文件放在哪里

| 路径 | 用途 |
| --- | --- |
| `cac/learn/` | 可按行学习的中文教程，区分教学代码与实际实验 |
| `cac/analysis/` | 配对复算与开发集干预。每项研究分目录记录方案、输入、程序和结论 |
| `cac/archive/` | 已公开的通道研究、协议、报告、图及精选结果表。原始版本和早期研究见档案地图 |
| `gate_b_v2/`、`component_commitment/`、`pace_robotwin/` | 各自独立冻结的旧项目，沿用原代码入口和配置 |
| `cac_geometry/`、`cac_geometry_shadow/` | 几何证书和堆叠诊断，适合进阶阅读 |

工作站根目录还保存带日期的原始实验。旧脚本跨目录导入、检查清单和断点，故保留原路径。公开仓库提供学习和复算所需的材料，不含本机运行环境、权重、轨迹快照或正式留出输入。档案中的旧启动命令仅用于理解当时的实验。
