# 既有代码的来源和许可

本仓库包含从 LIMO Pro 车端工作区采集的既有代码；首次提交不将这些代码的作者归属于本仓库维护者。原始作者、版权声明和许可说明保留在各文件、README、`package.xml` 及许可文件中。

| 内容 | 来源与许可记录 |
| --- | --- |
| ROS 1 `limo_ros` | 上游为 `agilexrobotics/limo_ros`；车端提交 `4d7dc934d4008ba579ad79936207accb7cdcc878`，有本地修改。原始许可见 [LICENSE](ros1/src/limo_ros/LICENSE)。 |
| ROS 2 `limo_ros2` | 车端提交 `416885fe706fa9d5a8667e6ed0cb02561e3b1630`；声明保留在包和文件中。部分包的许可字段仍为上游占位内容，本仓库未为其另行指定许可。 |
| `agilex_pure_pursuit`、`set_nav_point`、`fixed_point_navigation` | 来自车端现有工作区，保留各包内既有说明。完整 Git 状态见[源码初始基线](docs/04-源码与依赖/源码初始基线.json)。 |
| 手册 | 来源和官方链接见[手册阅读指南](docs/03-官方手册/手册阅读指南.md)。 |
| ROS 2 `rviz_2d_overlay_plugins` / `rviz_2d_overlay_msgs` | 来自 Team Spatzenhirn 的 [rviz_2d_overlay_plugins](https://github.com/teamspatzenhirn/rviz_2d_overlay_plugins)，固定 1.2.1、提交 `6d394d181c288cd44a64b84a0f82156450f15eab`；BSD-3-Clause。源码及许可见 [third_party](ros2/src/third_party/rviz_2d_overlay_plugins/UPSTREAM.md)。 |
| `limo_telemetry/rviz/navigation.rviz` | 基于车端 ROS 2 Foxy `nav2_bringup/rviz/nav2_default_view.rviz`，增加 TextOverlay 显示项；Nav2 上游为 [ros-navigation/navigation2](https://github.com/ros-navigation/navigation2)，Apache-2.0。 |

本文件用于记录来源，不替代各部分原有许可，也不为整个仓库统一授予新的软件许可。
