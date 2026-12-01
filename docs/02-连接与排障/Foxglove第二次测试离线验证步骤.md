# 用 Foxglove 验证“第二次测试”的离线分析流程

日期：2026-12-01（北京时间）。本次准备离线文件和操作步骤，随后在 Windows Foxglove 中排查
了地图空白并调整显示设置。未安装实车桥接节点，未向 ROS 网络回放 bag，未修改导航、底盘、
相机或录制配置。界面验证的已完成项和待完成项见下文。

## 1. 已准备的文件

小车上的原始实验：

```text
/home/agilex/limo_records/saved/2026-11-30_13-57-38_第二次测试_149e69d3/
```

已下载到当前 Windows 电脑并准备转换结果：

```text
C:\Users\User\Documents\ChatGPT\LIMO实验数据\第二次测试-Foxglove\
├── second-test.mcap          # 保持原始消息内容的转换文件
├── second-test-foxglove.mcap # 查看副本：仅补齐 /plan 内部空 frame_id，推荐后续查看用
├── verification.json         # 消息数量、逐话题比对结果及警告/错误日志
├── display-copy-verification.json # 查看副本的差异验证
├── ros2-schemas.json         # 从实车已安装的 Foxy 消息类导出的字段定义
├── prepare-and-verify.py     # 本次临时离线转换/验证脚本，不是新增的分析服务
├── prepare-display-copy.py   # 本次临时查看副本适配脚本
└── source\                  # 原始实验的下载副本，含 bag/config/logs 等
```

本机路径只是本次交付位置，文件名和父目录不是 Foxglove 的专用目录规范。原始实车数据未改动，
MCAP 内的消息定义、CDR 消息和时间索引可供独立读取；无需同时打开旁边的 schema JSON。

### 数据层检查结果

| 检查项 | 结果 |
| --- | --- |
| 原始 SQLite 完整性 | `ok` |
| 记录范围 | 2026-11-30 13:57:40.178886195—14:02:45.308955195，UTC+08:00 |
| bag 跨度 | 305.130069 秒 |
| 消息总数 | 123,774，26 个话题，其中部分话题为零条 |
| MCAP 大小 | 158,340,698 字节，未压缩 |
| 转换前后比较 | 每个有消息话题的消息数、原始 CDR 内容、bag 时间戳一致 |
| 离线解码 | 全部 123,774 条消息通过；包含自定义底盘状态和 Nav2 Action 反馈 |
| 相机 | 1,165 帧全部解码为 640×480，平均约 3.82 FPS |
| ROS 日志 | 452 条，其中 WARN/ERROR 共 48 条 |
| 官方 `mcap doctor` | 通过 |
| Foxglove 实际渲染 | 相机、曲线、日志已能显示；重新居中后地图和雷达可显示；局部代价地图专用配色可显示 |
| 完整界面验收 | 修正副本的全局路径、Action、跳转时所有面板的完整联动仍待验收 |

原始 `bag_0.db3` SHA-256：

```text
9901282d5ca744b27b63a32e3a3e1c8c90197a20d0a03ef3bfa0f7a7536eeda2
```

### Foxy 转换的兼容边界

最新版官方 MCAP CLI 对旧版、未嵌入定义的 `.db3` 不再直接补齐定义。此次试用支持
`AMENT_PREFIX_PATH` 的官方旧 CLI v0.0.62，发现它会在 Nav2 Action 反馈话题处报
`unrecognized channel 6`。没有以删除该话题的方式绕过问题。

最终用实车已安装消息类的 `SLOT_TYPES` 导出序列化字段，使用 MCAP Python 库 1.3.0 写入原始
CDR 字节和接收时间。普通话题用 `mcap-ros2-support` 0.5.7 解码，Action 反馈用
`rosbags` 0.11.11 解码；该版本 MCAP Python 动态解码器本身拒绝带下划线的生成 Action
类型名，因此不能单凭它验收 Action。这也是界面验收中需检查 Raw Messages 的原因。

导出定义不包含原 `.msg` 的常量和注释，但包含实际序列化字段。MCAP `log_time` 与
`publish_time` 均取原始 bag 接收时间，不把接收时间当成传感器采样时间；原消息
`header.stamp` 保持原样。本次临时适配不是正式、通用的生产转换工具。

### 2026-12-01：3D 空白及两项红色报错

1. **视角移到了地图以外。**实际窗口中视图目标约为 `X=33.032、Y=13.149`，地图在更远处。
   点击 3D 面板右侧工具栏的“重新居中到 map”后，地图立即可见。设置显示参考系为 `map`
   并不自动重置相机的平移和缩放；`map` 坐标系与 `/map` 话题是不同概念。
2. **全局代价地图盖住其他图层。**`/global_costmap/costmap` 使用不透明的自定义黑白配色，
   覆盖了底图与扫描。排查时暂时隐藏它，并把 `/local_costmap/costmap` 的颜色模式改为
   “代价地图”，将 `/map` 设为“在后方绘制”。`/scan` 改为红色单色、点大小 4 像素，
   扫描点随后可清楚辨认。需要全局代价地图时，也应配置“代价地图”配色并按需降低不透明度。
3. **3D 相机图层未选择 CameraInfo。**在 `/limo/recording/camera/compressed` 的
   “相机信息”中选择 `/camera/color/camera_info` 后，“未找到 CameraInfo 主题”消失。
   独立 Image 面板只显示 JPEG，本来就不需要这项；两个面板的配置互相独立。
4. **原始 `/plan` 内部位姿缺坐标系。**191 条 `Path.header.frame_id` 都是 `map`，但
   29,893 个 `poses[].header.frame_id` 全为空字符串。`/local_plan` 的内部坐标系为
   `odom`，没有这个问题。Foxglove 对路径的一致性检查更严格，所以只拒绝该全局路径。

原始文件中的坐标关系完整：`map → odom → base_link → laser_link`，以及相机相关 TF。
地图、雷达的空白不是本次 MCAP 文件缺失 TF。

“启用 `/map`、`/scan`”的具体操作是：选中 3D 面板，打开面板设置，在下面的 **主题**
列表找到对应名称，把鼠标放到该行，点击该行**最右侧的眼睛／可见性开关**。左边的小箭头只
展开设置，不代表打开显示。与顶部左侧“主题”数据浏览页签也要区分：这里指 3D 的图层列表。

已另做 `second-test-foxglove.mcap`。它仅在 `/plan` 的父坐标系非空且确认为 `map` 时，
将内部空坐标系补为父坐标系；非空但冲突的坐标系会拒绝处理，避免自动猜测坐标变换。
全部 123,774 条消息及原时间戳、序号保留；其余话题 CDR 字节逐条一致；所有路径的位置、
姿态及 header 时间不变，`mcap doctor` 通过。此文件包含变更来源的 MCAP metadata。
原始 `.db3` 和 `second-test.mcap` 不变，不能把查看副本当成完全未经适配的原始记录。

查看副本 SHA-256：

```text
14fd67587b9e4a145c2134a8a262df1895fa6101e3e4313cdfa8accf192a65d5
```

此次检测到用户正在操作窗口后停止自动点击。副本尚未在 Foxglove 中重新打开验收，布局尚未
导出或同步到云端；当前实际打开的仍是 `second-test.mcap`。

## 2. 先打开本地文件

1. 在 Windows 安装官方 Foxglove 桌面版，或在 Chrome 打开官方 Web 应用并登录。
2. 选择 **Open local file(s)**，打开上面的 `second-test-foxglove.mcap`。也可以拖入该文件。
   若要核对完全保留的原始消息，打开 `second-test.mcap`；它的 `/plan` 会报上述 frame_id 错误。
3. 先暂停播放，确认时间跨度约为 **5 分 5 秒**，话题列表能找到 `/scan`、`/odom`、
   `/limo_status`、`/rosout` 和 `/limo/recording/camera/compressed`。
4. 新建一个布局，命名为 `LIMO 导航离线分析`，按下一节添加面板。

这条路径不依赖小车在线，不需要 `foxglove_bridge`，也不需要 `ros2 bag play`。
Foxglove 读取电脑上的文件，不向小车发布历史速度指令。

## 3. 添加面板

建议先放相机、两个速度图和日志，确认可用后再放地图，避免一次配置太多内容。

### Image：相机

- 图像话题：`/limo/recording/camera/compressed`。
- 先播放一小段，确认画面变化，暂停后拖动时间轴，确认能定位到历史画面。
- 普通 Image 面板看 JPEG 不要求 CameraInfo 或 TF；三维投影才需要相机标定与坐标变换。
- 这份记录实际约 3.82 FPS。显示器上的画面不会变成原始相机的 10 FPS，软件不能补回未录的帧。

### Plot：前进速度

在同一个 Plot 的数据序列中添加：

```text
/cmd_vel.linear.x
/odom.twist.twist.linear.x
```

分别标为“指令速度”和“反馈速度”，单位 `m/s`。

### Plot：角速度

```text
/cmd_vel.angular.z
/odom.twist.twist.angular.z
```

分别标为“指令角速度”和“反馈角速度”，单位 `rad/s`。

### Plot：电压

```text
/limo_status.battery_voltage
```

单位 `V`。字段是已核对的当前自定义 `limo_msgs/msg/LimoStatus` 消息字段。

各 Plot 初次验收统一使用 **Log time**。不要混用接收时间和部分传感器的 Header stamp，
否则会把时间基准差异误认为播放器不同步。打开 **Sync with other plots** 以同步图表缩放。

需要北京时间时，在应用设置中选择 `Asia/Shanghai` 时区和可读时间格式，再将 Plot 的
**Timestamp format** 改成 **Absolute**；先用 Relative 秒数也可以完成下面的定位测试。

### Log：ROS 日志

- 话题：`/rosout`。
- 先使用 WARN 或 ERROR 过滤，减少普通日志干扰。
- 暂停并把播放位置拖到记录结尾，查看记录中的错误，再点击某条日志的时间戳跳回该时刻。
- 不同版本的搜索入口可能不同；可按节点 `controller_server`、`bt_navigator` 或错误文本查找。

### 3D：地图、雷达、路径和轮廓

添加 **3D** 面板，将固定/显示参考坐标设为 `map`。在话题列表中启用：

```text
/map
/scan
/plan
/local_plan
/local_costmap/costmap
/local_costmap/published_footprint
```

“启用”指打开每个话题行右端的眼睛／可见性开关，小箭头只展开话题设置。视图空白时先点
3D 面板右侧的“重新居中到 map”；室内场地可切成俯视，随后按面板大小调整视距。

`/tf`、`/tf_static` 用于把不同坐标系中的数据放到一起。先到录制开始后约 5 秒查看，避免
第一条地图/TF 尚未到达的短暂区间。代价地图可以使用 Costmap 配色并降低透明度，便于对照
底图与扫描；全局代价地图 `/global_costmap/costmap` 可以随后按需开启。

室内栅格地图应在 **3D** 面板中查看，不要误选主要用于地理经纬度的 Map 面板。
本次没有为 Foxglove 补充 URDF/模型资源，车体轮廓先使用已记录的 published_footprint。

### Raw Messages：检查自定义消息和 Action

分别选 `/limo_status`、`/navigate_to_pose/_action/feedback`，确认字段可以展开且无解码错误。
其中后者包含 26,804 条消息，不能因为主面板看不到问题就默认这个话题也已验证。

## 4. 用已知问题检查时间联动

这些时间来自本次记录中的真实日志，Relative 时间均相对于 **第一条 bag 消息**，
不是相对于菜单显示的会话启动时间。

| Relative 时间 | 北京时间 | 日志 |
| --- | --- | --- |
| 35.106 秒 | 13:58:15.284 | `No valid trajectories out of 800!` |
| 35.464 秒 | 13:58:15.642 | `Collision Ahead - Exiting Spin` |
| 50.540 秒 | 13:58:30.718 | `Failed to make progress` |
| 133.211 秒 | 13:59:53.389 | `Navigation failed` |

推荐从第一个问题开始：

1. 跳到约 **30 秒**，以 0.5× 或 1× 播放到 40 秒。
2. 观察相机前方有什么，速度指令和反馈如何变化，雷达与局部代价地图上的障碍在哪里。
3. 暂停并点选 35.106 秒附近的错误日志，确认播放游标跳到该处，画面、地图与曲线跟随。
4. 再跳到 133.211 秒，检查导航失败前后能否从同一界面观察现场和控制输出。
5. 前后拖动几次，确认历史图像、地图和自定义状态能重新出现，面板不残留未来数据。

`Collision Ahead` 是恢复行为的碰撞预测日志，不等于证明当时已发生实物碰撞。
此处首先验证工具是否能把证据放到同一时间轴上，再分析避障算法原因。

## 5. 什么结果算完成这次验证

- 相机可播放、暂停和历史跳转。
- 两组指令/反馈曲线可查看完整历史，并显示同一个播放游标。
- 电压和底盘状态可解码，未因缺少自定义消息定义而报错。
- 错误日志能定位到相关的画面、曲线和空间数据。
- 地图、雷达、局部代价地图与路径能在 `map` 坐标下显示；若不对齐，区分录制时本来就偏差
  与读取工具的 TF/话题配置问题。
- Action 反馈可在 Raw Messages 中解码。
- 导出布局 JSON，作为设备配置保存到仓库，下一次记录直接复用。

布局通过 **Layouts → Import/Export 对应菜单**导出。此次尚未从 Foxglove 实际导出布局文件，
不提供未经界面验收的手写 JSON 冒充可直接使用的布局。

外部 `tegrastats.log`、参数快照、人工 `events.jsonl` 仍作为实验附件保留，不会自动出现在
这些面板中。旧资源日志缺少逐行可靠时间戳，不能承诺它与图像精确对齐。本地核心回看通过后，
再单独验证 R2 的 MCAP URL、CORS、Range 和临时授权；此次没有上传到云端。

## 6. 官方资料

- [Foxglove：打开本地文件](https://docs.foxglove.dev/docs/visualization/connecting/local-data)
- [Foxglove：面板列表](https://docs.foxglove.dev/docs/visualization/panels)
- [Foxglove：Plot 面板](https://docs.foxglove.dev/docs/visualization/panels/plot)
- [Foxglove：Log 面板与时间跳转](https://docs.foxglove.dev/docs/visualization/panels/log)
- [Foxglove：导出和复用布局](https://docs.foxglove.dev/docs/visualization/layouts)
- [MCAP CLI 及旧版 bag 转换边界](https://mcap.dev/guides/cli)
