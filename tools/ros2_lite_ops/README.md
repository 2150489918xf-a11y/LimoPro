# ros2-lite-ops

实施基线见[完整设计](../../docs/01-项目与开发/ros2-lite-ops轻量运维与数据分析设计方案.md)。
本目录当前交付 P0：固定版本的 Lichtblick 获取与只读静态托管，不是正式设备控制 API。
静态HTTP服务没有 ROS 发布、服务启停、自动上传或车端开机修改。实时桥接独立运行，见下文。

P1任务适配原型位于[limo_ops](../../ros2/src/limo_ros2/limo_ops/README.md)。它只在域77与模拟
Action Server运行，独立于此只读HTTP服务；没有把控制API悄悄加到8088端口。

## Foxy 实时查看与直接发送目标

网页加载成功与ROS数据接通是两件事。当前LIMO的网页在电脑 `127.0.0.1:8088/viz/`，
选择 **Rosbridge** 连接小车 `ws://192.168.137.207:9090`；不要选Foxglove WebSocket。
Foxy依赖复用此前校验并解压在车端验证目录的官方rosbridge/rosapi 1.3.1，不改系统安装。

车端启动（该脚本路径可随仓库位置变化，内部依赖路径是这台LIMO的验证目录）：

```bash
# 默认只读
bash scripts/start-limo-readonly-view.sh 192.168.137.207
# 明确允许目标下发，仅/goal_pose
bash scripts/start-limo-readonly-view.sh 192.168.137.207 --allow-goal-pose
```

当前修复部署副本：`/home/agilex/limo_records_validation/live-view-20261202/`。
脚本设置与导航相同的ROS域2/CycloneDDS环境，只绑定指定的车端接口IP。
Ctrl+C只停止桥接及其rosapi子进程；未加入开机启动或Nav2启动文件。

`readonly_bridge.py`默认只注册订阅和有限rosapi查询。显式启用目标后，只允许精确的
`/goal_pose`、有限map平面位姿、单位四元数，拒绝latched目标；每次发送前异步查询
`/bt_navigator/get_state`并要求active，检查其目标订阅已被发现。超时2秒拒绝，消息时间戳
使用车端当前时间。其他发布、参数写入和通用服务写入仍拒绝，包括`/cmd_vel`和`/initialpose`。
显式启用导航后，还开放下述受限的“取消当前导航”服务。
没有修改上游依赖文件，未开放通用rosbridge写操作。

Lichtblick 3D配置：Display frame=`map`，Publish Type=`Pose (geometry_msgs/PoseStamped)`，
Topic=`/goal_pose`。点选工具第一次点击位置、第二次点击方向后发送；箭头预览不等于已转发。
桥接日志中的`Forwarded /goal_pose ...`只表示发布成功，Nav2是否接受与最终结果应查看
`/navigate_to_pose/_action/status`和导航日志。当前Nav2内置话题入口会自行发送Action；它不是
P1受管任务接口，重复目标行为沿用Nav2，不具备P1任务归属和幂等语义。

本入口仅用于当前局域网开发联调，不是完成鉴权、定位质量和完整控制权验收的正式管理器。
初始位姿仍需下一步按接口单独接入。详细问题与实测见
[Lichtblick实时话题与目标下发排查](../../docs/02-连接与排障/Lichtblick实时话题与目标下发排查.md)。

### 取消当前 Nav2 导航

添加原生 **Service Call** 面板，服务填 `/ops/navigation/cancel_current`，类型为
`std_srvs/srv/Trigger`，Request填 `{}`，点击Call调用。建议面板标题设为“取消当前Nav2导航”。
状态可通过Raw Messages订阅 `/ops/navigation/cancel_state`，或Service Call查询
`/ops/navigation/get_cancel_state`（同样是Trigger、请求`{}`）。

检查响应中的 `success` 和 `message`。rosbridge 外层 `result=true` 只说明服务调用正常返回，
响应里的 `success=false` 表示没有提交取消。无活动任务时，`message` 会附上最近观察到的任务
及其 `SUCCEEDED/CANCELED/ABORTED` 状态。快照的 `active_goals` 用于判断当前是否仍有任务，
`final_outcome` 保留的是上一次取消所跟踪任务的终态，应连同 UUID 阅读。

为排查时序，快照包含 `snapshot_at_ns`、`status_received_at_ns` 和最近16条历史任务的
`observed_goals`（以及当前活动任务）。日志记录 `NAV_CANCEL_CALL`、`NAV_CANCEL_EVALUATE`、
`NAV_GOAL_STATUS`。`observed_at_ns` 是桥接观察状态的时间，重连/重启时收到的历史终态不能
当作刚刚发生的任务结束；`protocol_received_at_ns` 是协议队列开始处理调用的时间，不能
代替浏览器点击时间。

服务只选择 `/navigate_to_pose/_action/status` 中唯一的活动UUID，再向内部取消服务发
**非零明确UUID、零stamp**的请求。没有任务则返回失败，有多个活动任务则拒绝；不开放cancel-all
或原始取消服务给网页。取消应答与最终结束分开：`cancel_requested` →
`cancel_acknowledged`只表示受理，`goal_canceled`/最终status=5才表示已取消；status=4/6则
分别记录为成功/失败。5秒无应答记录unknown，不伪报取消，晚到终态仍可确认。

**该按钮的范围是当前Nav2任务，不区分来自本网页、RViz或其他客户端。** 话题入口本身不保留
目标来源，因此它不声称具有P1受管适配器的任务归属。浏览器刷新/断连不会自动取消任务。
标准Trigger结构在包装器内提供，绕开旧rosapi解析bool字段时退出的问题；未修改官方依赖文件。
验证见[取消导航记录](../../docs/02-连接与排障/Lichtblick取消当前导航验证记录.md)。

## 准备固定版本

需要 Python 3.8+；不需要 ROS、Node.js、npm 或 Docker。Windows/Linux 共用脚本。

```bash
python tools/ros2_lite_ops/fetch_lichtblick.py --cache /绝对路径/软件缓存
# 下载需要代理时，仅为这次下载指定：
python tools/ros2_lite_ops/fetch_lichtblick.py --cache /绝对路径/软件缓存 \
  --proxy http://127.0.0.1:7890
```

`third_party.lock.json` 固定官方 v1.31.0 的提交、归档大小、发布 SHA-256 和许可证 SHA-256。
中断下载在服务端正确响应 Range 时续取，完整校验后才解压。安装产物、许可证和逐文件校验
记录在缓存内，不放进 Git。不修改上游源码；再次运行会核对已有安装内容。

## 本机离线分析

```bash
python tools/ros2_lite_ops/serve.py \
  --web-root /绝对路径/软件缓存/lichtblick-1.31.0/web \
  --data-file /绝对路径/实验/recording.mcap
```

打开 `http://127.0.0.1:8088/viz/`，可用本地文件选择器打开 MCAP；也可选择远程文件入口，
输入同源地址 `http://127.0.0.1:8088/data/recording.mcap`。后者支持 GET/HEAD/单区间 Range，
便于验证随机访问，不要求上传到外网。MCAP 只暴露命令行明确指定的那一个文件。

默认只绑定本机。受信局域网验证可显式传 `--host 0.0.0.0`；此实验服务没有鉴权，不能暴露到
公网，不能替代设计中带鉴权的运维服务。Ctrl+C 结束服务，不影响 ROS。`--layout layout.json`
可以使用上游默认布局占位符加载已验收布局，只在内存替换 index，保留上游产物不变。

界面常用路径：

```text
/cmd_vel.linear.x                 指令前进速度，m/s
/cmd_vel.angular.z                指令转向角速度，rad/s
/odom.twist.twist.linear.x        反馈前进速度
/odom.twist.twist.angular.z       反馈转向角速度
```

平面行驶时 angular.x 和 linear.z 通常为零。Plot 先按 Receive Time 查看，清理空白示例序列。
地图、相机、曲线由用户在浏览器中确认正常；这不替代平板、无外网首次加载、实时链路和云端
签名地址的独立验收。当前未导出经界面验证的布局文件，不提供手写 JSON 冒充已验收布局。

## 自动检查

在仓库根目录执行：

```bash
python -m unittest discover -s tools/ros2_lite_ops/tests -v
```

检查包括子路径/刷新、缺失资源、Range/HEAD、路径边界、只读接口、中断下载、哈希失败和归档
路径/链接拒绝。官方发布包另外按固定哈希实际核对，第三方大文件不放测试仓库。
