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
