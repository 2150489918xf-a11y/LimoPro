# 实验数据与分析索引

**百度网盘 `/LIMO实验数据` 是正式实验存储。按“设备 → 实验类型 → 单次实验”组织；同一次实验内，原始数据放 `raw/`，每次分析的报告、CSV、图表和复现脚本放在各自的 `analyses/<编号>/`。**

当前索引：[baidu-index.json](baidu-index.json)。操作步骤：[SOP-002 百度网盘实验归档](../SOP/SOP-002_百度网盘实验归档.md)。Git 只保存 SOP、工具和小型索引。

## 当前目录

```text
LIMO实验数据/
├── experiments/limo-pro-01/
│   ├── navigation/<日期_实验名_session短号>/
│   │   ├── README.md
│   │   ├── raw/
│   │   │   ├── bag/*.mcap            # 新版录制全部分卷
│   │   │   ├── metadata.zip          # 新版录制的参数、日志和其他附件
│   │   │   ├── session_package.zip   # 仅早期 SQLite：完整原生 bag 与附件
│   │   │   └── source_manifest.json
│   │   └── analyses/<分析编号>/
│   │       ├── README.md、分析报告.md、来源.json
│   │       ├── 数据/
│   │       ├── 图表/
│   │       ├── 原始数据/              # 分析引用、参数及源码证据，不含重复 MCAP
│   │       └── 复现脚本/
│   └── turn-calibration/20261202-001/
│       ├── README.md、trial_index.json
│       ├── raw/sessions.zip、source_manifest.json、source_info.json
│       ├── raw/recorded-scripts/
│       └── analyses/
│           ├── 20261202-001_手动初测/ # 报告、数据、图表、来源及复现脚本
│           └── 20261202-002_自动复核/
├── tools/calibration/
└── _migrations/<迁移编号>/            # 历史清单、旧说明、路径对应关系及完成标记
```

每份导航录制使用 `metadata.zip` 或 `session_package.zip` 中的一种。转向原始会话在 `sessions.zip` 中压缩保存一份；每次分析的 CSV 和图表直接可见，无需再解压整份实验包。下载一份实验时保持目录层级，复现脚本可找到共享输入。

## 已归档实验

导航实验均位于 `experiments/limo-pro-01/navigation/`：

| 实验目录 | 原始数据 | 分析入口 |
| --- | --- | --- |
| `2026-11-30_11-17-06_第一次测试_8c8744b3` | 原生 SQLite 完整包 | 暂无 |
| `2026-11-30_13-57-38_第二次测试_149e69d3` | 原生 SQLite 完整包 | 暂无 |
| `2026-12-02_12-50-05_ops-deployment-check-20261202_5aff3341` | 原生 SQLite 完整包 | 暂无 |
| `2026-12-02_15-20-28_test_65b85cdc` | MCAP，1 分卷及附件 | 暂无 |
| `2026-12-02_16-29-58_过缝隙测试_76356aae` | MCAP，1 分卷及附件 | 暂无 |
| `2026-12-02_17-03-46_缝隙测试第二次_7af7ff43` | MCAP，1 分卷及附件 | 本实验 `analyses/20261202-001/` |
| `2026-12-02_20-01-12_缝隙测次_9a374093` | MCAP，2 分卷及附件 | 本实验 `analyses/20261202-002/` |

转向实验位于 `experiments/limo-pro-01/turn-calibration/20261202-001/`，包含 10 个会话、67 档试验；手动初测和自动复核各有独立分析目录。后续平移实验使用 `experiments/limo-pro-01/linear-calibration/<编号>/`，目前没有新增平移实测数据。

## 校验与历史

2026-12-03 的目录统一 `20261203-002` 已完成。全部 148 个整理涉及的文件已完整下载回读，SHA-256 与字节数一致；其中当前实验及工具为 127 个文件、641,449,185 字节，其余为迁移历史说明与原始回执。车辆录制的 314 个源文件保留，转向采样的 21 个原始文件在新 ZIP 内逐个核对一致。两份转向分析的复现入口已实际运行通过，导航分析输入路径及文档链接也已核对。

原始录制通过网盘服务端移动，未重复上传大体积 MCAP。两份旧分析 ZIP 和一份旧转向整包 ZIP 在展开内容全部校验成功后移入网盘回收站；旧的空 `recordings/`、`analyses/` 根目录已清理。车辆、本地和 R2 源资料未修改或删除。

本次清单和完成标记在网盘 `_migrations/20261203-002/`；旧版清单及完成标记继续保留，里面的路径代表当时位置，当前路径以 `baidu-index.json` 和本次清单为准。[r2-index.json](r2-index.json) 仅为历史来源。

## 后续归档

原始数据和分析分别作为不可变上传单元：先归档一次 `raw/`，每次新分析上传到新的 `analyses/<编号>/`，完成后追加索引。各单元逐文件回读校验，最后发布自己的 `.archive-complete.json`。已有结果不覆盖，不把 MCAP 再装进每次分析包。

**车辆 `limo-record` 的旧自动上传入口仍指向 R2。** 当前选择菜单 `3` 仅保存本地，再按 SOP-002 归档到百度网盘。最低平移速度工具见 [脚本说明](../scripts/limo-linear-calibration.md)。
