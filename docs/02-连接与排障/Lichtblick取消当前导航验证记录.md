# Lichtblick 取消当前 Nav2 导航验证记录

日期：2026-12-02，北京时间。基于已部署的Foxy rosbridge目标入口，增加原生Service Call可用的
受限取消服务；未替用户执行任何实车取消操作，也没有发送实车目标。

## 接口与含义

| 接口 | 类型 | 用途 |
| --- | --- | --- |
| `/ops/navigation/cancel_current` | `std_srvs/srv/Trigger` | 请求取消唯一活动Nav2任务，请求为`{}` |
| `/ops/navigation/get_cancel_state` | `std_srvs/srv/Trigger` | 只读查询当前任务/取消状态 |
| `/ops/navigation/cancel_state` | `std_msgs/msg/String` | Transient Local保存状态快照，供Raw Messages查看 |

启用`--allow-goal-pose`的桥接才开放这些接口，默认只读启动不开放。内部通过
`/navigate_to_pose/_action/status`选择唯一活动任务，用明确的非零UUID和零stamp调用
`/navigate_to_pose/_action/cancel_goal`，没有把原始取消服务、cancel-all、参数写入或通用服务
写入开放给浏览器。

当前目标通过Nav2原生`/goal_pose`话题转换成Action，桥接不保存目标来源，因此按钮的明确范围
是“取消当前Nav2导航”，**包括从RViz或其他客户端发出的当前任务**。不能把它描述为只取消
本网页拥有的任务。无活动任务、未收到状态、多个活动任务或无取消服务时返回明确失败。

状态分开记录：

- `cancel_requested`：请求已提交。
- `cancel_acknowledged`：服务应答包含对应UUID，等待终态。
- `goal_canceled`、`final_outcome.status=5`：Nav2最终状态已确认取消。
- `cancel_rejected`：取消未获接受；任务可能继续或正常完成。
- `cancel_response_unknown`：5秒无应答或应答异常，不伪报取消；晚到状态仍更新结果。
- status=4/6分别保留为`goal_succeeded`/`goal_aborted`；终态字段不会被晚到取消应答覆盖。

浏览器断连/刷新本身不会触发取消；状态与服务属于共享车端节点，不随一个WebSocket断开销毁。

## 验证

3项纯策略测试通过，覆盖确切UUID选择、排除历史终态、拒绝全零/异常UUID、拒绝多任务、
保留canceling状态。与既有测试合计13项本地测试通过。

隔离集成测试使用域77、DDS loopback、临时19092端口、真实rclpy Action API上的mock
NavigateToPose服务器；没有底盘。经WebSocket调用与实际网页同名的Trigger入口，确认：

| 场景 | 结果 |
| --- | --- |
| 无当前任务 | 返回失败，未发送取消 |
| 唯一执行中任务 | 使用该UUID取消，Action结果status=5，状态快照确认终态 |
| 服务器拒绝取消 | 显示cancel_rejected，任务随后成功，不伪报取消 |
| 两个活动任务 | 返回歧义错误，未发送取消；测试清理再用两个已知handle分别取消 |
| 应答延迟6秒 | 5秒先显示unknown，之后仍收到真实取消终态 |
| Trigger结构查询 | 返回标准空请求与bool/string响应，绕开旧rosapi缺陷 |

第二轮集成全部通过，桥接返回0，临时端口关闭。第一轮业务测试已通过，但测试夹具未显式
销毁ActionClient，进程结束时有Foxy析构提示；夹具已补齐销毁，第二轮未出现该提示。

## 旧 rosapi 兼容问题与修复

为配置Service Call面板查询`/rosapi/service_response_details`时，官方Foxy rosapi 1.3.1会在
解析标准Trigger的bool字段时抛出`AttributeError: 'bool' object has no attribute '__module__'`。
首次生产接口只读核对因此导致rosapi退出，监督器关闭自己的桥接子进程；未重启或停止Nav2。

最终包装器直接返回`std_srvs/Trigger_Request`与`std_srvs/Trigger_Response`的标准结构：
请求无字段，响应为`bool success`、`string message`。只处理这个固定服务类型，其他类型的
结构查询保持拒绝，没有改动上游依赖文件。随后隔离测试与生产只读检查均通过。

真实域2部署后确认服务类型为`std_srvs/srv/Trigger`、两种结构查询正常、状态快照可读，
无关服务调用被拒绝。**没有调用实车`cancel_current`服务来验证停车，停车效果尚待现场验收。**

## 配置面板

Lichtblick选择Add panel → Service Call，填写：

```text
Service: /ops/navigation/cancel_current
Request: {}
```

建议标题设为“取消当前Nav2导航”。点击Call才会提交取消；返回`success=true`表示请求已受理或
正在取消，最终结果看Log中的`NAV_CANCEL`或Raw Messages的`/ops/navigation/cancel_state`。

部署沿用`/home/agilex/limo_records_validation/live-view-20261202/`的独立桥接，未加入开机启动。
机器可读摘要见[验证结果](../04-源码与依赖/Lichtblick取消导航验证_2026-12-02.json)。

## 实车反馈后的时序排查

用户反馈“导航过程中调用取消，但小车没有取消”。本轮没有代替用户发实车目标或取消，
也没有重启实车 Nav2。不能把隔离测试通过当作实车停车验收通过。

原桥接的三次调用均进入取消回调，日志如下（北京时间，精度截取到毫秒）：

| 后端处理时间 | 事件 | 结果 |
| --- | --- | --- |
| 11:09:07.785 | cancel_not_sent | No active Nav2 navigation task |
| 11:09:36.084 | cancel_not_sent | No active Nav2 navigation task |
| 11:11:35.255 | cancel_not_sent | No active Nav2 navigation task |

第一轮还有独立的控制器日志：11:08:56.098 开始控制，11:09:05.620 记录
`Reached the goal!`，比取消回调早约2.165秒。之后直接订阅原生 NavigateToPose 状态，
三个对应 UUID 均为 SUCCEEDED。以上证明请求到过后端，并且第一轮控制器已先报告到达；
**不能据此还原用户按按钮的时刻，也不能认定另外两轮的物理运动及网页延迟已查清。**

随后30秒只读对比原生 Action 和桥接快照，共60次：没有活动任务，未出现两边活动状态
不一致；查询延迟最小44.8ms、中位93.8ms、最大601.5ms。这个结果来自空闲窗口，不能证明
导航负载下或既有网页连接中的命令延迟。

额外建立 JSON 图像/雷达/里程计探针连接时，由于已有客户端使用 cbor-raw，共享的旧
rosbridge 订阅触发 JSON 转换异常，未得到可用的图像年龄测量。探针已关闭，不能把这个
失败样本解释成原网页的图像延迟，也没有为本轮改写上游多客户端订阅实现。

### 增补诊断信息

- `NAV_CANCEL_CALL`：请求 ID 和协议队列开始处理调用的时间。
- `NAV_CANCEL_EVALUATE`：执行取消回调时的任务状态快照。
- `NAV_GOAL_STATUS`：实际观察到的 UUID、状态、接受时间和观察时间。
- `observed_goals`：保留最近16条历史任务和当前活动任务；状态快照同时给出接收/查询时间。
- 无活动任务时返回 `success=false`，消息附上最近观察到的任务及终态。

注意 rosbridge 的外层 `result=true` 仅说明 RPC 正常完成；真正是否提交取消，看
`values.success`（Service Call 面板的响应对象里通常直接显示为 `success`）。
接受取消也仍不等于最后已经取消，最终需确认同一个 UUID 的 status=5。

观察时间不是服务器的状态转移时间，尤其桥接重启后会收到 Transient Local 历史状态。
上次取消的 `final_outcome` 会保留；如果开始新的任务，要以新的 `active_goals` 和 UUID
判断，不能只看旧的 `goal_canceled` 字段。

### 使用已安装的真实 Foxy BT 导航器验证

新增[验证脚本](../../scripts/validate-cancel-real-bt.py)，在域77、loopback、临时19093端口运行
小车已安装的 `nav2_bt_navigator` 二进制，仅替换隔离环境中的 ComputePathToPose 和
FollowPath 为模拟服务器，不连接底盘。行为树仅含规划和跟踪两个节点，未覆盖真实控制器
与恢复动作的全部组合。

最终 trial3 通过：

1. 经 WebSocket `/goal_pose` 下发隔离目标，真实 BT 导航器执行，模拟 FollowPath 正在运行。
2. 经同一个 WebSocket 调用 `cancel_current`，BT 主任务和下游 FollowPath 都进入 CANCELED。
3. 本次从提交服务调用到观察到取消终态约58ms，是隔离测试结果，不能当作实车停车时间。
4. 新任务正常完成后调用取消，明确返回 `success=false` 和 `SUCCEEDED`，没有伪报成功。
5. 测试进程返回0，临时19093端口关闭。

trial1 使用了较新消息版本的 `goal` 字段，而车端 Foxy 的 ComputePathToPose 字段为 `pose`，
测试夹具因此失败，已修正；trial2 的取消本身通过，但夹具把正常完成时的 FollowPath
更新次数限制得过严，已修正。两轮临时进程均已清理。

增加诊断后的原模拟服务器回归场景也全部通过，临时19092端口关闭。
最终增加了重启后多条历史状态同时到达的排序处理，以接受时间区分同一观察时刻的任务；
最终代码的 trial4 再次通过上述两个场景，取消调用到观察终态约54ms，两个子进程均返回0。
车端部署仅重启独立桥接，Nav2 launch PID8518、bt_navigator PID8535 均保持不变。
实车侧只读确认了新快照字段可用；**仍需现场在活动任务期间验证一次实际取消停车**。
