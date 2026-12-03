# 实验数据与分析索引

**百度网盘 `/LIMO实验数据` 是当前实验录制、标定数据和分析结果的正式存放位置。Git 只保存 SOP、复现工具和小型索引。**

2026-12-03 已完成迁移 `20261203-001`：7 份车辆录制、10 个会话共 67 档转向试验、两次导航分析，以及相关标定工具。41 个数据对象加清单和完成标记，共 44 个对象、623,900,520 字节，全部完整下载回读核对 SHA-256 与字节数通过。车辆录制的 314 个源文件也已与归档包内文件或直接存储的 MCAP 逐个核对。原车、本地和旧 R2 文件未删除。

当前结构化索引：[baidu-index.json](baidu-index.json)。后续上传与下载按 [SOP-002 百度网盘实验归档](../SOP/SOP-002_百度网盘实验归档.md) 操作。

## 网盘目录

在百度网盘客户端进入 `LIMO实验数据`：

```text
LIMO实验数据/
├── recordings/limo-pro-01/<原实验目录>/
│   ├── bag/*.mcap                 # 新版录制全部分卷
│   ├── metadata.zip               # 新版录制的参数、日志与其他原始附件
│   ├── session_package.zip        # 仅早期 SQLite 录制：完整原生 bag 与附件
│   └── source_manifest.json       # 原始源文件清单和 SHA-256
├── experiments/limo-pro-01/
│   └── turn-calibration/20261202-001/
│       ├── experiment_package.zip # 原始采样、报告、图表、CSV 和当时运行脚本
│       └── 自动转向复核报告.md
├── analyses/
│   ├── 20261202-001/分析报告.md、analysis_package.zip
│   └── 20261202-002/分析报告.md、analysis_package.zip
├── tools/calibration/
└── _migrations/20261203-001/
    ├── manifest.json
    ├── vehicle-recording-manifest.json
    └── complete.json
```

每份录制使用 `metadata.zip` 或 `session_package.zip` 中的一种。早期 SQLite 数据保留原格式；新版 MCAP 可直接下载，附件解压后保留原相对路径。Foxglove 使用本地 MCAP 回放，网盘分享链接不能直接替代原 R2 的回放 URL。

## 已归档录制

以下目录均位于 `recordings/limo-pro-01/`。完整来源、文件哈希和分卷清单见网盘各目录的 `source_manifest.json`。

| 录制目录 | 格式与打包方式 |
| --- | --- |
| `2026-11-30_11-17-06_第一次测试_8c8744b3` | SQLite，完整 `session_package.zip` |
| `2026-11-30_13-57-38_第二次测试_149e69d3` | SQLite，完整 `session_package.zip` |
| `2026-12-02_12-50-05_ops-deployment-check-20261202_5aff3341` | SQLite，完整 `session_package.zip` |
| `2026-12-02_15-20-28_test_65b85cdc` | MCAP，1 分卷及 `metadata.zip` |
| `2026-12-02_16-29-58_过缝隙测试_76356aae` | MCAP，1 分卷及 `metadata.zip` |
| `2026-12-02_17-03-46_缝隙测试第二次_7af7ff43` | MCAP，1 分卷及 `metadata.zip` |
| `2026-12-02_20-01-12_缝隙测次_9a374093` | MCAP，2 分卷及 `metadata.zip` |

## 已完成分析与标定

| 类型 / 编号 | 主题与范围 | 百度网盘相对位置 |
| --- | --- | --- |
| 导航分析 `20261202-001` | 缝隙测试第二次：零前进速度、极慢转向与导航卡顿 | `analyses/20261202-001/` |
| 导航分析 `20261202-002` | 缝隙测次：DWB 候选同分、低速转向与碰撞拒绝；使用完整两分卷 | `analyses/20261202-002/` |
| 转向标定 `20261202-001` | 10 个会话、67 档试验，包含 16 档初测、3 档补测和 48 档自动测量 | `experiments/limo-pro-01/turn-calibration/20261202-001/` |

直接下载 `分析报告.md` 阅读结论；完整分析包内包含图表、对齐数据、来源引用和复现脚本。原始录制只在录制目录保存，不随每次分析重复归档。

最低平移速度工具见 [脚本说明](../scripts/limo-linear-calibration.md)。该工具已完成离线检查和隔离 ROS 域的模拟验证；本次存储迁移没有运行实车运动，也没有新增平移实测数据。

## 后续归档与历史记录

每次采集或分析使用独立编号，既有结果不覆盖。使用 [百度上传工具](../scripts/baidu-archive.py) 上传完整闭合目录，逐文件完整回读校验，最后写入 `.archive-complete.json`。随后在 `baidu-index.json` 追加小型索引；原始数据、完整报告、PNG 和 CSV 不进入 Git。

**车辆现有 `limo-record` 的旧 R2 自动上传入口尚未替换。** 当前选择菜单 `3` 仅保存本地，再按 SOP-002 取回并上传百度网盘。

[r2-index.json](r2-index.json) 仅保留旧 R2 上传回执与历史来源；其路径和当时的上传完整性描述不代表当前百度网盘状态。此次迁移已从车辆补齐全部录制文件，包括分析 `20261202-002` 对应的第二 MCAP 分卷。历史压缩包内的 R2 引用保留用于追溯。

索引不保存密钥、访问令牌或临时下载链接。迁移完成不触发原始数据删除。
