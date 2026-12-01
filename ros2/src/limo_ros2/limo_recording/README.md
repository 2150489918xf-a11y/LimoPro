# 独立导航实验采集

导航、底盘、相机可以常驻。需要实验时单独打开这个菜单，开始录制；实验结束后选择保存或丢弃。
它不启动或重启导航，不发送速度、目标、初始位姿或生命周期命令。

离线分析的 v1 采集范围、条件话题和上传前验收标准见
[导航离线分析采集清单与验收规则](../../../../docs/01-项目与开发/导航离线分析采集清单与验收规则.md)。
该文档区分已实现的基础文件检查与待开发的时间、TF、转换及云端验收；当前 `saved` 不代表这些
后续检查已经全部通过。

## 安装与启动

依赖 ROS 2 Foxy、rosbag2 的 SQLite 存储、PyYAML、OpenCV、cv_bridge，以及被录制话题的消息包。
LIMO 的现有系统已有这些依赖。标准 `compressed_image_transport` 可用时仍可另行复用，但本包不依赖
它：现有 OpenCV JPEG 编码足以生成标准 `sensor_msgs/CompressedImage`，无需修改导航相机驱动。

```bash
cd ~/limo_ros2_ws
colcon build --packages-select limo_recording
source install/setup.bash
ros2 run limo_recording recorder
```

新终端选择 `2` 加载 Foxy 和工作区后，只需要执行最后一条命令。菜单操作：

```text
1 凳子绕行测试     开始；可带备注名
4                  查看时长、大小、磁盘和各输入接收计数/最后接收时间
5 车头贴近凳腿     记录一个带时间戳的事件，不影响运动
2                  正常结束、检查并保存
3                  请求丢弃；再输入 discard 确认删除本次临时数据
0                  退出；有正在录制的会话时先保存
```

相机默认记录 640×480 输入的 JPEG 图像，最多 **5 FPS，质量 80**；保持原始图像 header 时间戳。
相机输入更换或需要 10 FPS 时修改 `config/topics.yaml` 的 camera 配置。CPU JPEG 编码不自动使用 GPU。
开始后输入 `4` 检查 `camera_output` 计数是否增加、最后接收时间是否正常。
这是输入接收状态；真正写入 bag 的各话题消息数在结束检查后报告。
静止时 `/cmd_vel` 可能没有消息，不代表录制程序异常。

默认输出 `~/limo_records`，可指定：

```bash
ros2 run limo_recording recorder --output-root /外接磁盘/limo_records
ros2 run limo_recording recorder --no-camera
ros2 run limo_recording recorder --config /绝对路径/topics.yaml --qos /绝对路径/qos.yaml
```

## 保存内容与生命周期

```text
~/limo_records/
├── pending/                         # 活动会话或异常退出留下的会话
└── saved/
    └── 日期时间_备注_随机编号/
        ├── session.yaml             # 开始/结束时间、状态、消息数、警告、采集环境
        ├── events.jsonl             # 人工事件标记（有标记时创建）
        ├── bag/
        │   ├── metadata.yaml
        │   └── *.db3                # 默认按 1 GiB 分卷
        ├── config/
        │   ├── topics.yaml
        │   ├── qos.yaml
        │   ├── start/               # 开始时实际节点参数、话题列表、地图副本
        │   └── end/                 # 结束时再次快照
        └── logs/
            ├── rosout.jsonl         # 本会话收到的 ROS 日志（含节点名和源时间戳）
            ├── rosbag.log           # 录制进程 stdout/stderr
            ├── recorder/            # rosbag2 自身的 ROS 日志
            └── tegrastats.log       # Jetson 1 Hz 资源状态；不存在时报告警告
```

录制从 rosbag2 成功启动开始，快照期间也会采集。刚开始的发现过程需要短暂时间；开始前的数据不会补录。
默认 QoS 明确处理相机 Best Effort，以及地图/静态 TF 的 Transient Local，以便导航中途开始也能收到它们。
图像使用独立 `/limo/recording/camera/compressed` 话题，关闭采集时停止压缩，导航相机继续运行。
不会额外录原始图像、全量点云或大量 DWB 候选轨迹。话题白名单见配置。

`/rosout` 和 `rosout.jsonl` 保存录制期间节点发出的 ROS 日志，**不保证覆盖非 ROS 的 printf/stderr、
开始前的日志或崩溃转储**。导航本身的 `~/.ros/log` 仍独立保留；没有重定向正在运行导航进程的终端。
保存实际运行参数、地图图像及哈希、启动命令、安装配置哈希；部署目录不是 git 仓库时不会伪造提交号。
参数快照逐个查询，不是全系统原子快照，缺失或超时的节点在 summary 中列出。

结束时停止本程序的相机压缩，向 rosbag2 发 SIGINT，等待完成数据库和 metadata 写入，再做 SQLite
完整性检查。完整会话标记 `saved`；不完整会话也保留在 saved 中，但明确标记 `incomplete`，不会冒充成功。
缺失相机、地图、TF 或关键数据会在会话警告中列出。不会因为缺一个话题就自动删除整次实验。

- Ctrl+C、正常关闭 stdin、SIGTERM：尽量正常收尾并保存。
- rosbag2 异常退出或剩余磁盘低于默认 **3 GiB**：停止采集并保留数据，导航继续运行。
- 进程被 SIGKILL：Linux 父进程退出信号尽量通知 rosbag2 收尾；仍不能保证 metadata 完整。
  断电同样不能保证。重新启动时提示 pending 目录，保留原数据，不自动删除或归档。
- 同一记录根目录有独占锁；丢弃校验 pending 路径和会话身份，只删除本次目录。不会自动清理旧实验。
- `--max-bag-size` 分卷不是循环覆盖，也不是整体容量上限。
- 退出时先停止 rosbag2、完成记录收尾并释放目录锁，再清理 ROS/DDS 资源。最后这一阶段最多等待
  **10 秒**；若底层 DDS 卡住，独立看护进程会提示原因并仅终止录制菜单进程，以异常退出码结束。
  此时限不覆盖 bag 收尾或参数快照，不会提前截断正常保存，也不会结束导航、底盘或相机驱动。
  因此看到“正在释放 ROS/DDS 资源”时，录制已经停止。

如果出现 `ddsi_udp_conn_write ... failed with retcode -1`，应核对 DDS 使用的 IP、接口和路由。
例如原 IPv6 地址在热点切换后消失，旧进程仍可能向失效地址发包。该错误不是 R2 上传或 DNS
查询失败；退出保护用于避免菜单无限卡住，不能修复网络通信。实车定位和处理见
[DDS 网络异常与录制退出卡住排查记录](../../../../docs/02-连接与排障/DDS网络异常与录制退出卡住排查记录.md)。

## 回看相机与导航

**先在独立分析终端设置不同的 ROS_DOMAIN_ID**，避免回放的 `/cmd_vel` 到达实车。
每个回放、图像解码和 RViz 终端都要使用同一个分析域，例如 `77`。先验证此域未用于控制其他设备。

```bash
export ROS_DOMAIN_ID=77
ros2 bag info ~/limo_records/saved/某次测试/bag
ros2 bag play ~/limo_records/saved/某次测试/bag
```

另一个相同分析域终端：

```bash
export ROS_DOMAIN_ID=77
ros2 run limo_recording camera_preview
```

在该域启动 RViz，添加 **Image** 显示 `/limo/recording/camera/image_raw`，QoS Best Effort。
不启动实车导航。当前 Foxy rosbag2 不提供新版 `--clock`，不要照搬新版回放命令或将 RViz 改用一个
不存在的仿真时钟。先用默认墙钟并尽量在回放前启动显示；排查 TF 时还应检查回放时间戳与 RViz
版本对历史消息的处理，不能宣称恢复了实车算法执行过程。

需要普通视频时离线导出，不必在录制时额外编码另一份 MP4：

```bash
ros2 run limo_recording export_camera \
  ~/limo_records/saved/某次测试/bag /输出目录/camera.avi
```

导出无音频的 MJPEG AVI，保留 bag 接收时间间隔；相机断流时重复上一帧。配套
`camera.timestamps.csv` 标出视频时间、原始 header 时间和重复帧，便于区分卡帧和静止。
不覆盖已存在的视频文件。相机看不到的车身外侧间距仍需外拍录像，车载录像无法替代全部现场视角。

## 验证

```bash
python3 -m pytest src/limo_ros2/limo_recording/test -q
ros2 run limo_recording recorder --duration 10 --label smoke
ros2 run limo_recording recorder --duration 5 --label discard_test --discard
```

`--duration` 从采集启动和开始快照完成后计时，bag 总时长可能略长。测试只订阅和存储，不发送运动。
检查结束报告的消息数、session.yaml 的状态，以及相机能否解码。记录有隐私内容时按实际需要管理
本地保存和共享；本包不上传数据，也不开放网络控制端口。

### 2026-11-29 实车验证

- Jetson / ROS 2 Foxy 构建成功；9 项自动检查通过，包括丢弃路径保护、地图复制、SQLite 检查、
  Foxy QoS 兼容、正常 SIGINT 返回码和多行终端输入。
- 实车短录制取得雷达、里程计、相机、地图、4 条静态 TF、参数快照及 tegrastats；正常保存并通过
  SQLite 检查。静止期间没有速度指令，结束报告如实提示 `/cmd_vel` 无消息。
- 同一个菜单中完成开始→丢弃→再次开始→事件标记→保存→退出，只有选择保存的那一次进入归档。
  测试中的 ROS 日志标记出现在 `rosout.jsonl`，导航和底盘进程 PID 前后相同。
- 在 ROS 域 77 中回放并解码 29 帧相机图像；AVI 导出后可读，分辨率 640×480，逐帧时间表存在。
- 模拟低磁盘条件会停止并保留记录；同一目录拒绝第二个采集器；强制杀死采集主进程后，rosbag2
  退出、锁释放、pending 数据保留。断电恢复和长时间满负载录制尚未验证。

### 2026-11-30 退出保护验证

- 车端 11 项测试通过，包含模拟底层持有 GIL 的 DDS 清理卡住，验证已保存文件不受影响。
- 包重新构建成功；安装后的菜单在隔离 ROS 域输入 `0` 后约 1.51 秒正常退出。
- 仅清理旧残留菜单；未重启导航或改变全局 DDS 网络配置，实时通信需单独检查。
