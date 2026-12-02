# RoboTwin 叠三块原生轨迹采集

## 运行与恢复

在 `/home/asus/EAI` 运行以下命令。队列在用户级 systemd 服务中持续运行，可以关闭当前终端。

```bash
bash cac_geometry_shadow/run.sh start
bash cac_geometry_shadow/run.sh status
systemctl --user status eai-cac-shadow.service
journalctl --user -u eai-cac-shadow.service -n 40 --no-pager
```

队列使用冻结的 `stack_blocks_three` 策略服务器和仿真解释器。服务器只监听 `127.0.0.1:14827`。新缓存、分词器副本、服务器和采集日志位于 `logs/`。`raw/COLLECTION_MANIFEST.json` 记录场景、采集源码、检查点、ALOHA 资产和原生适配器的指纹。`raw/STATUS.json` 记录当前阶段、完成的回合与场景配对数、原生命令数和物理子步数。工程冒烟验收见 `raw/SMOKE.json`。

队列先验收官方第 2 批 index 1 的 PACE 与 Fixed50 配对，再采集 index 2–13 的开发集和 index 14–25 的验证集。每组以整场景配对，两个方法的执行顺序随场景索引奇偶交替。独立的历史场景核对读取官方第 0、1 批以及已有历史回合记录。

暂停采集可执行 `systemctl --user stop eai-cac-shadow.service`。若工程阶段单独启动过 `eai-cac-shadow-smoke.service` 或 `eai-cac-shadow-policy.service`，可分别检查并停止仍在运行的对应单元。恢复时重复 `run.sh start`。回合证据生成哈希后从临时目录原子提交。恢复时核对已有回合的身份和哈希，跳过完整回合，从尚未完成的回合继续。强制中断可能留下带点号前缀的暂存目录，这些目录保留供故障诊断。出现校验异常时查看 `raw/STATUS.json` 和 `logs/` 中对应批次日志。完成后队列核对全部场景配对并关闭策略服务器。

## 目录与时序

每个回合位于 `raw/{smoke,development,validation}/scene_{index:03d}/{pace,fixed50}/`。同一场景的 `initial.npz` 位于其两个方法目录的上一级。

| 文件 | 内容 |
| --- | --- |
| `initial.npz` | 第一个方法的三路原生 RGB、14 维观测、物理重置状态和指令。两组执行前均按历史配对容差核对各自的真实初态与相机，首个查询使用同一份输入。 |
| `chunks.npz` | `raw[query,50,14]` 保留原始策略块，`issued[step,14]` 保留实际下发命令，`states[query,14]` 保留策略输入的关节与夹爪向量。 |
| `events.jsonl.gz` | 按实际发生顺序排列的原生采集事件，全部 `state` 使用同一结构。 |
| `record.json` | 任务终点、截断原因、配对校验、每块建议与执行长度、时序和服务元数据。 |
| `sha256.json` | 回合内三个证据文件的哈希。共享初态的哈希写入 `record.json`。 |

`events.jsonl.gz` 的首行为 `metadata`。其中 `index` 是官方场景索引。其后的 `block_start`、`physics_step` 和 `action_end` 中，`index` 是从 0 开始的查询索引。

- `block_start` 在本块第一个动作前记录。`step` 和 `physics` 为已完成的命令数与物理子步数。`h` 是实际方法选用的计划长度。`pace_h` 是 PACE 对同一原始块的建议，在两种方法中均有记录。
- `physics_step` 在原生 `scene.step()` 返回后同步读取。`step`、`physics` 从 1 开始连续计数，`substep` 从 1 开始在每个原生命令内重新计数。
- `action_end` 的 `offset` 是本条命令在原始动作块中的零基下标。`substeps` 是该命令实际产生的物理步数。`reason` 为 `command_completed`、`native_success` 或 `step_limit`。原生成功检查可在命令内部终止物理步进。
- `episode_end` 记录终点和计数。`record.json` 中的 `query_log[*].executed` 给出各块实际下发条数，可用 `issued` 逐条核对 `raw` 前缀。

状态记录三色块世界位姿和线速度、角速度，双臂原生 TCP，完整原生关节位置、速度与驱动目标，以及夹爪归一化请求、驱动目标、实际开度和两指关节位置。位姿顺序为 `[x,y,z,qw,qx,qy,qz]`。`metadata` 保存实际物理步长、桌面高度、关节索引和原生盒形碰撞几何。ALOHA 为共享关节体，`joint_layout[side].arm_indices` 给出对应六个命令关节在全关节数组中的索引。

接触流包含涉及任一色块的原生 PhysX 接触对及其全部点。每一对保存双方的场景实体 ID、原生名称及角色，每个点保存世界位置、法向、冲量和分离量。三色块同名为 `box`，按仿真实体 ID 区分。指爪按对应 articulation link 的 ID 区分。体序和向量符号沿用原生 API。冒烟前 40 个物理子步中，两方法共 960 个桌面支撑法向均与从 `bodies[1]` 指向 `bodies[0]` 的约定一致。

## 旁路边界

策略和滚动执行沿用官方实现。采集器在命令发给原生规划器后读取物理状态，并另外记录起点。每个子步的状态和原生接触报告提供离散证据。接触点的出现、零冲量、空数组与有意义的碰撞或失抓之间的关系由事后规则解释。未执行后缀和原生提前终止后的轨迹保持删失。连续运动与未采样时间的安全结论需要独立证书。

`raw/` 与 `logs/` 被版本控制忽略。原始轨迹含仿真真值、完整策略块及配对初态图像，留在本机供复核。
