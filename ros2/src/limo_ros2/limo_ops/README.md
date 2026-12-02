# P1 受管导航任务适配原型

当前 **仅支持 ROS 域77、loopback、模拟 Action Server**。没有生产控制入口，不应加入整车启动。
公开可执行程序 `isolated_navigation` 要求 `--isolated-test` 并校验DDS环境，Action固定为
`/ops_test/navigate_to_pose`，初始位姿输出固定为`/ops_test/initialpose`。

模块实现浏览器位姿请求到NavigateToPose Action的转换，记录目标、请求/task/UUID、接受、反馈、
取消和结果。正常Foxy的Result只有Empty字段，结果状态来自Action状态码，不伪造Nav2错误字段。
启动时需要新journal文件，当前不实现服务重启后的持久任务恢复。

| 输入 | 类型 | 说明 |
| --- | --- | --- |
| `/ops/navigation/request_goal` | PoseStamped | Lichtblick位姿工具可用；生成request ID，每次消息视为新操作 |
| `/ops/navigation/request` | String | JSON `{request_id, pose:{frame_id,position,orientation}}`，最近256条内幂等 |
| `/ops/navigation/request_cancel` | String | JSON `{task_id}`，仅取消当前拥有的任务，不使用cancel-all |
| `/ops/localization/request_initial_pose` | PoseWithCovarianceStamped | map平面位姿/有限协方差校验，活动任务期间拒绝 |

| 输出 | 类型 | 说明 |
| --- | --- | --- |
| `/ops/navigation/goal` | PoseStamped | 已接受目标，Transient Local保存最后一条供显示 |
| `/ops/navigation/context` | String | 版本化JSON事件，可靠发布、全事件journal原文，供录制与结构化分析 |
| `/ops/navigation/events` | rcl_interfaces/Log | 同源事件，方便Log面板时间跳转 |
| `/ops/navigation/state` | String | 当前任务和最近事件快照，Transient Local供晚加入订阅者 |
| `/ops/navigation/get_state` | std_srvs/Trigger | 有界状态快照，连接前查询`test_only`、mock action和validation ID |

输入拒绝非map坐标、非有限值、非平面位姿和非单位四元数。一个活动任务期间新目标拒绝，
不会隐式覆盖；需要显式取消完成后再发新目标。发送超时保留unknown归属，晚到接受可以继续
处理已排队取消，取消响应本身不代表任务已经结束。结果与取消竞态以后到的终态事实为准。
Feedback最多输出5Hz摘要，原始Action反馈可另录。目标/状态/上下文保存的机器人时间与客户端
原始stamp区分，不能把来自浏览器的时间直接当机器人采样时间。

实现的ready provider当前由隔离fixture提供。生产接入仍需真实模式/地图/定位/控制权检查、
管理器恢复、鉴权和白名单，以及真实Nav2现场联调。外部Action只能观察其状态并阻止新任务，
不声称知道其原始目标，不接管/取消外部任务。域号不是安全认证，当前隔离约束用于防误用。

## 测试

普通状态机测试不依赖ROS：

```bash
PYTHONPATH=ros2/src/limo_ros2/limo_ops python -m unittest discover \
  -s ros2/src/limo_ros2/limo_ops/test -p test_model.py -v
```

ROS测试需要显式`LIMO_OPS_ISOLATED_TEST=1`及守卫要求的环境；否则跳过。先确认域77无其他
设备。`scripts/validate-ops-p1.py`建立有界fixture、临时rosbridge/rosapi及SQLite录制，Windows
`scripts/validate-ops-websocket.py`在nonce验证mock身份后才会发布测试请求。
此测试不是生产启动脚本，不会安装正式常驻服务。

已用 Lichtblick 1.31.0 的原生面板验证隔离地图点选、成功状态和初始位姿转发：

1. 使用独立浏览器来源/布局，选择 **Rosbridge** 连接测试协调器输出的地址；先核对
   `/ops/navigation/state` 中的 `test_only`、模拟 Action 和本轮 `validation_id`。
2. 在 3D 面板启用 `/ops_test/map`，Display frame 选择 `map`。
3. 在 Publish 中选择 **Pose (geometry_msgs/PoseStamped)**，Topic 填
   `/ops/navigation/request_goal`。启用点选工具后，第一次点击位置，第二次点击确定方向并发送。
4. Raw Messages 选择 `/ops/navigation/state`；Log 选择 `/ops/navigation/events`。
   成功状态包含目标坐标、request/task/Action UUID 与时间戳。
5. 初始位姿使用 **Pose estimate (geometry_msgs/PoseWithCovarianceStamped)**，Topic 填
   `/ops/localization/request_initial_pose`，同样分两次点击位置和方向。
   `initial_pose_published` 只表示转发到 `/ops_test/initialpose`，不表示真实定位已完成。

协调器默认运行110秒，人工UI验证可指定 `--seconds 600`，最高600秒；写入本轮输出目录的
`stop`文件可提前结束并收尾录制。取消协议已通过Windows客户端验证，GUI取消按钮、可分发的
固定布局和平板交互尚未验收。详见[隔离验证记录](../../../../docs/02-连接与排障/P1导航任务适配隔离验证记录.md)。
