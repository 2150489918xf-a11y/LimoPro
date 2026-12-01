# Foxy 与 Foxglove 实时连接兼容验证记录

日期：2026-12-01（北京时间）。有效并行录制窗口为 21:21:01—21:23:01。

## 结论

**官方 Foxglove Bridge 无法在当前 Foxy 上直接使用；rosbridge 备用路径的核心实时查看与
本地 SQLite 录制并行已经验证，但完整兼容验收尚未通过。**

| 项目 | 结果 |
| --- | --- |
| 官方 `foxglove_bridge` 原生 Foxy 安装 | 没有 Foxy 二进制包；检查旧源码发现依赖 Foxy 缺少的 rclcpp 通用订阅/发布 API，未开展源码移植 |
| 官方 Foxy `rosbridge_server` 1.3.1 | 可在隔离目录运行，无需系统安装 |
| Windows → 小车 WebSocket | JSON 实时订阅和解码通过 |
| Foxglove 桌面版实际连接 | 新标签选择 **Rosbridge** 后显示更新的相机、地图、扫描、局部代价地图及曲线 |
| 与 rosbag2 并行录制 | 120 秒内的 48,088 条原始消息全部录到，数量和各话题内容哈希一致 |
| 客户端断开与重连 | 断开 15 秒不影响本地记录；重连后再次收到地图、静态 TF 和动态数据 |
| Action 实时反馈 | 旧 rosbridge 订阅失败；本地 SQLite 录制不受这一类型限制 |
| 消息定义查询 | `/rosapi/topics_and_raw_types` 成功；单独查询 `LimoStatus` 的 `/rosapi/message_details` 会导致 rosapi 崩溃 |
| 实时日志完整性 | 混合 durability 的 `/rosout` 在 rosbridge 出现 QoS 警告，未通过完整性验收 |
| 自主导航期间负载和延迟 | 未测，本轮机器人没有启动真实导航 |

机器证据见 [Foxy_Bridge兼容验证_2026-12-01.json](../04-源码与依赖/Foxy_Bridge兼容验证_2026-12-01.json)。

## 1. 官方 Bridge 的支持边界

软件源不存在 `ros-foxy-foxglove-bridge`。检查官方历史版本：

- 0.2.1：`8fdef727f2f63b3b9fbfd50fff5c790fe7c78567`。
- 0.7.0：`21ebdf08c1686580b7e75c9a694a14ae7265f49b`。

0.2.1 README 已明确 ROS 2 从 Galactic 开始支持，旧发行版不受支持。两个版本源码均使用
`rclcpp::GenericSubscription`、`create_generic_subscription` 和 `create_generic_publisher`。
实车 `/opt/ros/foxy/include/rclcpp` 没有对应的 generic subscription/publisher 头文件。
因此，“选择旧 tag 后直接 colcon build”不是已经可行的接入方法。

此次没有修改 rclcpp，没有把其他 ROS 发行版的二进制混装到 Foxy，也没有用未验收的社区
移植冒充官方支持。Foxglove 的实时连接可以通过另一种协议 rosbridge 完成，不能把它与
Foxglove Bridge 当成同一个组件或连接类型。

## 2. 隔离方式与依赖

- 机器人：Jetson Orin Nano / aarch64 / ROS 2 Foxy，rosbag2 0.3.11。
- ROS 数据源：之前“第二次测试”的原始 SQLite bag，只读访问，按 1 倍速重新发布前 120 秒。
- 所有测试发布者、rosbridge、rosapi、录制器均使用 **ROS_DOMAIN_ID=77**，Cyclone DDS
  只绑定 `lo`，IPv4 UDP、禁用 multicast、显式 localhost peer 和 auto participant index。
- 原实车控制域为 2，测试中的历史 `/cmd_vel` 不进入控制域。
- 临时 WebSocket TCP 端口为 19090，电脑通过热点局域网读取测试数据。
- 电脑客户端只使用订阅、话题和消息定义查询。历史速度消息仅在隔离域中回放；未向实车
  控制域发送速度、导航目标、初始位姿、生命周期或参数修改。

使用软件源记录中的 SHA-256 校验官方 Debian 包，从 ROS Foxy 最终快照及 Ubuntu 官方
包源取得依赖，解压到：

```text
/home/agilex/limo_records_validation/bridge-20261201/dependency-root/
```

包为 rosbridge_server、rosbridge_library、rosbridge_msgs、rosapi、rosapi_msgs 1.3.1，
以及 python3-bson 和 python3-tornado。通过测试进程的环境变量提供这些路径，**没有 dpkg/apt
安装、没有升级系统 ROS、没有修改正常终端环境或导航启动文件**。

Windows 协议检查使用隔离 Python 环境的 websocket-client 1.8.0 和 Pillow。原始数据未
上传到 Foxglove 云端或 R2；本轮没有测速或继续原生 MCAP 测试。

## 3. 核心实时链路与断连验证

Windows 客户端订阅图像、雷达、TF、静态 TF、里程计、底盘状态、地图、全局和局部路径、
局部代价地图，同时小车 rosbag2 录制 21 个有原始消息的话题。

客户端分为连接约 30 秒、断开 15 秒、重连约 35 秒三段。收到：

| 数据 | 收到条数 |
| --- | ---: |
| 压缩相机 | 239，全部 JPEG 解码为 640×480 |
| 雷达 `/scan` | 631 |
| 动态 TF | 3,767 |
| 静态 TF | 8，两个连接各收到 4 条 |
| 里程计 `/odom` | 3,139 |
| 底盘状态 `/limo_status` | 126，电压和错误码字段可读 |
| 地图 `/map` | 2，重连可再次收到 |
| 局部代价地图 | 114 |
| 全局路径 | 37 |
| 局部预测路径 | 370 |

共接收约 29.58 MB 的 JSON WebSocket 数据，包括 base64 图像和网格等内容。这是本轮选择
话题和数据频率下的通信量，不等于最低网络需求，也不能直接与 SQLite 字节率等同。

`/rosapi/topics`、`/rosapi/topics_and_raw_types` 在两次连接中均成功返回。

之后在 Windows Foxglove 桌面中新建一个标签，选择 **Rosbridge** 连接
`ws://192.168.137.207:19090`。实际看到了更新的图像、地图、雷达、代价地图和数值曲线。
没有在地图上点击发布工具。GUI 显示与协议解码是分别观察的，不以协议脚本替代界面验证。

本轮相机来自历史 JPEG，原记录平均约 3.8 FPS；不是实时相机驱动、10 FPS 编码或实车运动
负载测试。原始 `/plan` 的空内部 frame_id 问题仍属于消息兼容问题，不因 rosbridge 自动修复。

## 4. 本地录制的独立性

rosbag2 仍使用系统自带 SQLite 存储，不依赖 WebSocket 客户端。

- bag 大小：65,507,328 字节。
- 发布的原始消息：48,088 条。
- 录到的对应原始消息：48,088 条，各话题数量和按顺序原始 CDR 内容的 SHA-256 均相等。
- 额外录到本轮 rosbridge 自己的日志 45 条，单独分类，不将其误算为原始数据差异。
- 相机：456 帧；Action 反馈：10,104 条，全部录到。
- SQLite `PRAGMA integrity_check` 返回 `ok`。
- 正常 SIGINT 后约 0.315 秒退出，生成 metadata；Foxy ros2cli 返回 2 是本次显式 SIGINT
  对应的退出码，不是仅凭这个退出码判断保存失败。

WebSocket 客户端断开的 15.002 秒里，bag 仍录到了：

| 数据 | 条数 |
| --- | ---: |
| 相机 | 59 |
| `/odom` | 750 |
| `/scan` | 151 |
| Action 反馈 | 1,412 |
| `/plan` | 10 |
| `/local_plan` | 90 |

这验证“实时查看与车端本地录制分开”的结构成立，不代表任意网络、负载、磁盘或进程异常
都不会丢数据。按用户要求，没有机器重启或磁盘不足测试。

原始实车 SQLite 的 SHA-256 仍为：

```text
9901282d5ca744b27b63a32e3a3e1c8c90197a20d0a03ef3bfa0f7a7536eeda2
```

## 5. 失败项与限制

### Nav2 Action 实时类型

订阅 `nav2_msgs/action/NavigateToPose_FeedbackMessage` 时，旧 rosbridge 返回类型加载错误：

```text
subscribe: Unable to import msg class NavigateToPose_FeedbackMessage from package nav2_msgs
module 'nav2_msgs.msg' has no attribute 'NavigateToPose_FeedbackMessage'
```

Action 反馈是 `action` 命名空间中的生成类型，不能简单按普通 `msg` 类型加载。此项没有
通过；没有关闭 Action 的本地录制来隐藏问题。

### rosapi 消息定义查询崩溃

调用 `/rosapi/message_details` 查询自定义 LimoStatus 时出现：

```text
AttributeError: 'float' object has no attribute '__module__'
```

rosapi 1.3.1 的字段反射路径不适配此处的字段类型表示。第一次测试由协调脚本检测到 rosapi
退出后主动收尾全部测试子进程；不能据此误认为 rosbag 自身依赖 rosapi 才能继续录制。

没有查询该失败接口的核心测试成功，当前 Foxglove 桌面使用的
`/rosapi/topics_and_raw_types` 查询也成功。因此不是“完全无法连接”，但不能宣布所有消息
反射、扩展客户端和 Action 均兼容。

### 日志 QoS

测试中 replay `/rosout` 为 Volatile，而 rosbridge/rosapi 的日志发布者存在 Transient Local。
录制器通过明确的 QoS 覆盖保存了全部原始日志；rosbridge 实时日志订阅仍报告 durability
不匹配。实际实车日志是否完整需要进一步验收，不能因为相机正常就默认日志同样完整。

初始化测试还出现过依赖发现顺序造成录制器的 `/rosout` QoS 不匹配。明确为录制器配置
Volatile `/rosout`、Transient Local `/map` 和 `/tf_static` 后，本轮核心测试完整通过。

## 6. 状态与下一步

测试服务器、rosapi、发布者、录制器均已退出，19090 已不再监听。临时 Foxglove 连接标签
已关闭，恢复原先的离线回放。原导航参数和正常录制默认配置未修改。

结果与日志保留在车端：

```text
/home/agilex/limo_records_validation/bridge-20261201/
├── debs/                    # 包与校验清单
├── dependency-root/         # 解压依赖，不是系统安装
├── trial-1/                 # Action / 消息反射失败证据
├── trial-2-core/            # 初始化 QoS 问题记录
└── trial-3-core/            # 核心流、并行录制和断连验证
    ├── bag/
    ├── result.json
    ├── readback.json
    ├── websocket-core-result.json
    └── *.log
```

电脑副本在 `C:\Users\User\Documents\ChatGPT\LIMO实验数据\Bridge兼容验证-20261201`。

复现工具：

- [隔离 rosbridge 与 SQLite 录制测试](../../scripts/validate-foxy-rosbridge.py)。
- [只读 WebSocket 连接/断开/重连检查](../../scripts/validate-rosbridge-websocket.py)。

建议继续保留 SQLite 录制；当前 Foxy 上若选择 rosbridge 作为实时入口，需要明确记录 Action
与消息反射限制，处理日志 QoS，随后再验收真实导航负载。不要为了实时查看直接升级整车 ROS，
也不要把本次隔离测试目录默认写进正式开机启动。

## 官方参考

- [Foxglove Bridge 0.2.1 README 支持范围](https://github.com/foxglove/ros-foxglove-bridge/blob/0.2.1/README.md)
- [Foxglove Bridge 0.7.0 源码](https://github.com/foxglove/ros-foxglove-bridge/blob/0.7.0/ros2_foxglove_bridge/src/ros2_foxglove_bridge.cpp)
- [ROS Bridge Suite](https://github.com/RobotWebTools/rosbridge_suite)
- [rosbridge 1.3.1 消息反射实现](https://github.com/RobotWebTools/rosbridge_suite/blob/1.3.1/rosapi/src/rosapi/objectutils.py)
