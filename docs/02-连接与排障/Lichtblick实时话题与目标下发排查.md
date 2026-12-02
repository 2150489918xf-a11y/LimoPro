# Lichtblick 实时话题与目标下发排查

日期：2026-12-02，北京时间。ROS 2 Foxy，Lichtblick 1.31.0，官方Foxy rosbridge 1.3.1解压依赖。

## 现象与原因

先前页面显示`No data source`，但车端RViz正常：当时车端没有运行WebSocket桥接，网页未选择
实时数据源。`127.0.0.1:8088/viz/`实际由电脑托管；浏览器网页文件位置与ROS话题来源可不同。
导航运行在ROS域2，之前域77的mock测试已收尾，不能自动变成正式导航桥。

恢复只读桥接后，地图和相机实际显示。相机布局原来选择历史录制话题
`/limo/recording/camera/compressed`，当前导航只有`/camera/color/image_raw`，切换后画面正常。

用户随后把3D Publish配置为PoseStamped、`/goal_pose`，点击箭头后没有运动。车端日志确认：

```text
[id: publish:/goal_pose:937] Unknown operation: publish.
Allowed operations: ['call_service', 'subscribe', 'unsubscribe', 'fragment']
[id: publish:/goal_pose:939] Unknown operation: publish.
```

原因是当时的桥接刻意只读，配置与Nav2目标话题本身正确。源码
`nav2_bt_navigator/src/bt_navigator.cpp`的`goal_sub_`订阅`goal_pose`，
`onGoalPoseReceived()`调用`self_client_->async_send_goal()`。运行图也确认`bt_navigator`订阅
`/goal_pose`；其生命周期与AMCL均为active。旧请求已被拒绝，不会在修复后补发。

## 修复

新增独立的[桥接包装器](../../tools/ros2_lite_ops/readonly_bridge.py)与
[车端启动脚本](../../scripts/start-limo-readonly-view.sh)。默认保持只读；
显式`--allow-goal-pose`后单独开放目标，未启用通用发布能力。

```bash
bash /home/agilex/limo_records_validation/live-view-20261202/scripts/start-limo-readonly-view.sh \
  192.168.137.207 --allow-goal-pose
```

实际本轮由后台进程启动，监听同一个`192.168.137.207:9090`，网页可自动重连；没有重启Nav2。
包装器创建独立进程组，仅管理自己的rosapi和bridge。首次重启发现TCP TIME_WAIT使端口预检查
返回`Address already in use`，已为预检查socket设置SO_REUSEADDR，再次启动成功。
当前没有自动启动服务；该命令不能和已经占用9090的实例同时运行。

目标发布限制：

- 只允许精确话题`/goal_pose`，不开放`/cmd_vel`、`/initialpose`及取消服务。
- 位姿必须为map平面位姿、有限数值与单位四元数，拒绝latched目标。
- 每次发送前查询`bt_navigator`生命周期，要求active；无服务/2秒超时/无目标订阅则拒绝。
- 使用车端当前stamp，Volatile发布，断连不会补发或保留历史目标。
- 正常3D工具还会声明未使用的默认发布话题。包装器忽略这些声明，不创建相应ROS发布者；
  真正向未开放话题publish时仍明确报错。

## 验证证据

4项纯参数测试通过：有效map位姿；错误话题/latched；错误坐标系/非有限值/布尔值；
缺失、非平面和非法四元数。

隔离集成环境是域77、loopback，仅有模拟`bt_navigator`状态服务及目标订阅，
**没有Nav2 Action Server或底盘**。Windows经19091连接：

| 输入/状态 | 结果 |
| --- | --- |
| 有效目标，active | 转发一次，模拟订阅收到`map, x=1, y=2` |
| 有效目标，inactive | 拒绝，未转发 |
| 有效目标，状态响应超过2秒 | 拒绝，未转发 |
| `/cmd_vel`发布、latched目标、odom坐标目标 | 全部拒绝 |
| 最终目标条数 | 1条；状态查询3次 |
| 隔离桥退出 | 返回0；测试端口19091关闭 |

真实域2上线后查询到64个话题，独立JSON客户端收到3条`/limo_status`，错误坐标系的目标被拒绝。
没有由本轮自动测试发送有效实车目标，也没有声称完成真实行驶验收。用户重新点选后，需以
`Forwarded /goal_pose`日志与Nav2状态判断任务是否真正接受。

另发现旧rosbridge对同一话题混用Lichtblick的CBOR-raw订阅与另一个JSON订阅客户端会出现
`bytes ... get_fields_and_field_types`转换错误。停止该JSON诊断订阅后，用未被网页订阅的
`/limo_status`核对实时连接；该兼容问题没有在本轮做上游源码修改。

机器可读结果见[验证摘要](../04-源码与依赖/Lichtblick目标发布验证_2026-12-02.json)。
原始结果保存在电脑`LIMO实验数据/P1导航适配验证-20261202`与车端
`/home/agilex/limo_records_validation/goal-view-20261202-trial1/`，不提交原始运行数据。

## 使用与范围

网页选择Rosbridge，地址`ws://192.168.137.207:9090`；3D参考系`map`，Publish类型PoseStamped，
话题`/goal_pose`。刷新/重连后重新点位置与方向，先前被拒绝的箭头不会变成导航指令。

这条直接目标通路沿用Nav2自己的Action客户端，可能按Nav2原有行为替换当前目标；它不等同于
P1受管任务适配器。任务归属、初始位姿、鉴权、定位质量与完整模式检查仍待继续接入。
同日后续已加入受限取消服务，见[取消当前导航验证记录](Lichtblick取消当前导航验证记录.md)；
上文“未开放取消”的描述对应首次目标下发修复时的权限范围。
