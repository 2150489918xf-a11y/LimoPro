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

更新后的导航入口默认启动转换节点，并加载附带 TextOverlay 的导航视图：

```bash
ros2 launch limo_bringup limo_nav2.launch.py \
  map:=/home/agilex/limo_maps/lab_20261128_v3.yaml \
  use_sim_time:=false
```

默认导航视图基于车上的 Nav2 默认布局，新增加一个 TextOverlay。它不覆盖此前在其他 RViz 窗口
中尚未保存的相机面板、视角或布局。已有自定义 RViz 文件可继续使用：

```bash
ros2 launch limo_bringup limo_nav2.launch.py \
  map:=/home/agilex/limo_maps/lab_20261128_v3.yaml \
  rviz_config:=/绝对路径/自己的导航.rviz
```

自行在该文件中添加并保存 TextOverlay。若转换节点已单独运行，可在导航命令中加
`use_telemetry:=false`，避免重复发布显示消息。建图时也可单独启动此转换节点并在建图 RViz
中添加 TextOverlay，不需要修改建图算法。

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
