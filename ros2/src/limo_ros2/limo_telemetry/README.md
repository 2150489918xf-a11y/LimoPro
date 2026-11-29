# RViz 固定运行状态显示

使用社区 `rviz_2d_overlay_plugins/TextOverlay` 显示固定在地图窗口右上角的运行数据。
`limo_telemetry` 只订阅车辆数据、发布显示消息，不发送运动指令，也不改变定位和导航参数。

## 数据与含义

| 行 | 输入 | 单位 / 说明 |
| --- | --- | --- |
| 反馈前进速度 | `/odom.twist.twist.linear.x` | m/s；EKF 估计的车体前向速度，前进为正 |
| 指令前进速度 | `/cmd_vel.linear.x` | m/s；超过 1 秒无消息显示“无近期指令”，不冒充零速度 |
| 反馈角速度 | `/odom.twist.twist.angular.z` | rad/s；标准 ROS 坐标下俯视逆时针为正 |
| 指令角速度 | `/cmd_vel.angular.z` | rad/s |
| 前向加减速率 | `/odom` 中 `v_x` 按消息时间戳差分，再一阶低通 | m/s²；不是原始 IMU 加速度，也不是完整三维车体加速度 |
| 电池电压 | `/limo_status.battery_voltage` | V；不根据电压臆算电量百分比 |
| 底盘错误码 | `/limo_status.error_code` | 十六进制；非零时标红 |

里程计超过 1 秒、底盘状态超过 2 秒未收到消息，数字改成“数据过期”；初次未收到数据时显示
“等待数据”。新进程启动、时间戳倒退或数据间隔过大时，加减速率重新初始化，避免跨断流计算尖峰。
显示刷新默认 5 Hz。超时按本机单调时钟的接收间隔判断，仿真时钟暂停时仍能提示断流。

## 构建

仓库附带固定版本的第三方插件，不需要在每台车上追踪上游主分支。版本和 BSD 许可见
[UPSTREAM.md](../../third_party/rviz_2d_overlay_plugins/UPSTREAM.md)。首次需有 ROS 2 Foxy、Qt5、
RViz2 开发依赖，以及已有 `limo_msgs`。

在包含这些包的工作区执行：

```bash
cd ~/limo_ros2_ws
colcon build --packages-select rviz_2d_overlay_msgs rviz_2d_overlay_plugins limo_telemetry limo_bringup
source install/setup.bash
```

本仓库对应的包目录是：

```text
ros2/src/
├── limo_ros2/limo_telemetry/        # Python 数据转换、显示配置、启动文件
└── third_party/rviz_2d_overlay_plugins/
    ├── rviz_2d_overlay_msgs/       # 显示消息
    └── rviz_2d_overlay_plugins/    # 社区显示插件
```

## 使用

### 已运行导航，只添加显示

在相同 ROS 环境启动一次转换节点：

```bash
ros2 launch limo_telemetry telemetry.launch.py
```

若 RViz 是安装插件之前打开的，关闭并重新打开 **RViz 本身**，让它发现新插件；底盘和导航节点
不需要为了显示重启。通过 `Add → By display type → rviz_2d_overlay_plugins → TextOverlay`
添加显示，话题选择 `/limo/telemetry_overlay`，Reliability 选择 Reliable，Durability 选择
Transient Local。保存 `.rviz` 配置即可保存该显示项。

也可打开一个单独的轻量预览窗口：

```bash
ros2 launch limo_telemetry telemetry.launch.py rviz:=true
```

预览以 `odom` 为固定坐标系，只启动转换节点和 RViz，不会启动另一套底盘、雷达或导航。

### 随导航自动启动

更新后的导航入口默认启动转换节点和彩色相机，并加载附带 TextOverlay 和 Camera 的导航视图：

```bash
ros2 launch limo_bringup limo_nav2.launch.py \
  map:=/home/agilex/limo_maps/lab_20261128_v3.yaml \
  use_sim_time:=false
```

Camera 使用 `/camera/color/image_raw`，QoS 为 Best Effort / Volatile，并根据相机内参和 TF
渲染相机视角下的地图、路径等内容。图像为 640×480、10 FPS；深度、红外和点云保持关闭。

如果相机已经单独启动，导航时使用 `use_camera:=false` 复用已有相机，避免两个驱动同时打开
相机设备。Camera 显示仍会订阅已有图像。正常从零启动时保留默认值，不再手动启动相机。
`use_camera` 与 `use_telemetry` 独立，关闭文字显示节点不会关闭相机启动动作。

默认导航视图基于车上的 Nav2 默认布局，新增 TextOverlay 和 Camera。它不覆盖此前在其他
RViz 窗口中尚未保存的视角或布局。已有自定义 RViz 文件可继续使用：

```bash
ros2 launch limo_bringup limo_nav2.launch.py \
  map:=/home/agilex/limo_maps/lab_20261128_v3.yaml \
  rviz_config:=/绝对路径/自己的导航.rviz
```

自行在该文件中添加并保存 TextOverlay 和 Camera。若转换节点已单独运行，可在导航命令中加
`use_telemetry:=false`，避免重复发布显示消息。建图时也可单独启动此转换节点并在建图 RViz
中添加 TextOverlay，不需要修改建图算法。

Camera 画面里的叠加内容可在 `Camera → Visibility` 中选择；地图、代价地图、路径等显示项的
Alpha 决定相应图形透明度。`Image Rendering` 默认 `background and overlay`，图像同时作为背景
和前景叠加，`Overlay Alpha` 默认为 0.5，用于调节前景图像与空间图形的混合程度。此改动仅针对
导航入口，`limo_telemetry/telemetry.launch.py` 的独立用法保持不变。
运行状态 TextOverlay 的 `Main View Only` 默认为 true，只显示在主地图窗口，避免文字覆盖
小尺寸 Camera 图像；此项是仓库记录的本地兼容补丁。

### 调整显示与换设备

配置文件：`config/telemetry.yaml`。

- `rows`：选择、排列已经支持的显示字段；新增消息类型或字段时再扩展 Python 转换代码。
- `odom_topic`、`cmd_vel_topic`、`status_topic`：替换设备话题。
- `overlay_width/height`、`text_size`、`font`：窗口大小与文字。
- `horizontal_alignment`：`left/right/center`；`vertical_alignment`：`top/bottom/center`。
- `horizontal_distance/vertical_distance`：距所选窗口边缘的像素距离，默认右上角 16 px。
- `background_alpha`：背景不透明度，默认 0.88。
- `acceleration_tau`：速度差分低通时间常数，单位秒，默认 0.3；0 表示不滤波。
- `acceleration_max_gap`：差分允许的最大间隔，默认 0.5 秒。

频繁调显示时，直接指定源码配置，无须每次构建：

```bash
ros2 launch limo_telemetry telemetry.launch.py \
  params_file:=/home/agilex/limo_ros2_ws/src/limo_ros2/limo_telemetry/config/telemetry.yaml
```

随导航启动时，使用 `telemetry_params_file:=/绝对路径/telemetry.yaml`。修改后重启转换节点；
该节点暂不支持参数动态重载。字体依赖系统字体，出现中文方框时安装支持中文的字体或换用
相应 `font`。颜色之外始终保留“等待数据 / 数据过期”等文字状态。

## 检查与测试

```bash
ros2 topic info /limo/telemetry_overlay --verbose
ros2 topic echo /limo/telemetry_overlay
python3 -m unittest discover -s src/limo_ros2/limo_telemetry/test -v
```

正常应只有一个显示消息发布者。测试覆盖断流、无指令、时间跳变、速度差分滤波和错误码格式。
运行 ROS 集成测试时使用独立测试话题，不向真实 `/cmd_vel` 发布。

停止转换节点后，RViz 可能仍显示最后一条文字：数据过期判断由转换节点执行，**面板本身不是
安全监控器**。重新启动转换节点会从“等待数据”开始刷新。

## 实车验证记录

2026-11-29，Jetson Orin Nano、Ubuntu 20.04、ROS 2 Foxy、Qt5、RViz 8.2.8：

- 构建 `rviz_2d_overlay_msgs`、`rviz_2d_overlay_plugins`、`limo_telemetry` 和 `limo_bringup` 成功。
- 7 项模型测试和 1 项 ROS 消息集成测试通过；集成测试仅向隔离测试话题发布。
- 独立 RViz 验证窗口正常加载插件，约 14 秒收到 66 条真实数据的显示消息，电压 12.80 V、
  错误码 0x0000。中文、单位及说明文字完整显示；缺少近期指令时正确显示“无近期指令”。
- 验证后停止临时显示节点与 RViz 窗口，底盘、导航和原有 RViz 会话保持运行。
- `limo_nav2.launch.py --show-args` 已确认新的启动参数可解析。未为验证界面而重启导航或下发目标。

同日导航相机集成验证：

- 导航入口默认 `use_camera=true`；解析启动动作确认默认包含一次相机启动，设置 false 后不包含。
- 导航 RViz 配置只有一个 Camera 显示，订阅图像的 Reliability 为 Best Effort。
- 实车启动相机并短时预览，确认图像与 CameraInfo 持续接收、相机发布者只有一个。
- 发现上游 Ogre 文字叠加会覆盖 Camera 子视图后，增加 `Main View Only` 属性并完成 Foxy 构建。
  截图确认主窗口状态文字保留，Camera 图像不再被文字遮挡。
- 最后一次图像渲染检查时导航未运行，使用仅供验证的临时 `odom` 配置；正式导航配置保持 `map`。
  临时相机、文字节点和 RViz 均正常退出；没有启动第二套导航或发送运动指令。
