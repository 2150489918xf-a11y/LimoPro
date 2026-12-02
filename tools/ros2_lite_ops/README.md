# ros2-lite-ops

实施基线见[完整设计](../../docs/01-项目与开发/ros2-lite-ops轻量运维与数据分析设计方案.md)。
本目录当前交付 P0：固定版本的 Lichtblick 获取与只读静态托管，不是正式设备控制 API。
没有 ROS 发布、服务启停、自动上传或车端开机修改。

P1任务适配原型位于[limo_ops](../../ros2/src/limo_ros2/limo_ops/README.md)。它只在域77与模拟
Action Server运行，独立于此只读HTTP服务；没有把控制API悄悄加到8088端口。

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
