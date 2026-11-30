# LIMO Pro DNS 解析故障与修复记录

记录日期：2026-11-30（北京时间）。状态：**当前 Wi-Fi 连接的 DNS 故障已修复，R2 实际存储终结点的域名解析和 TLS 证书校验通过。**

本次只调整车端 NetworkManager 的 DNS 配置，没有修改 ROS、导航、录制程序或代理配置，也没有重启小车、断开 Wi-Fi 或重启导航节点。

## 1. 故障现象与网络环境

小车连接 Windows 电脑热点，可以通过局域网 IP 使用 SSH 登录，但访问外部服务时出现域名解析超时，影响 Cloudflare R2 上传测试。

| 项目 | 本次现场值 |
| --- | --- |
| 小车 | LIMO Pro，用户 `agilex` |
| 无线接口 | `wlan0` |
| NetworkManager 活动连接名 | `win` |
| 小车 IPv4 地址 | `192.168.137.207` |
| 热点网关 | `192.168.137.1` |
| 原运行中 DNS | `fe80::a0af:dcff:feae:c351` |

故障时，`www.baidu.com`、`speed.cloudflare.com` 和 `r2.cloudflarestorage.com` 等域名查询超时。NetworkManager 曾显示连接状态为 `connected (site only)`，联网检测结果受限。该状态本身不足以确认原因，需要结合 DNS 查询结果判断。

SSH 能通过 IP 连接，只说明电脑到小车的局域网连接正常；它没有使用外部域名，不能证明小车的 DNS 或互联网访问正常。

## 2. 原因与定位依据

当时 `wlan0` 实际使用的 IPv6 DNS 没有正常响应解析请求。将 DNS 改为可响应的服务器并应用到当前连接后，域名解析恢复，因此本次故障定位在 DNS 配置及其访问链路。

`fe80::` 开头的是 IPv6 链路本地地址，**这种地址可以作为 DNS 服务器地址，不能仅凭地址形式判断它有问题**。本次依据是实际查询超时和更换 DNS 后的恢复结果。原 DNS 为什么没有响应，以及它最初由哪个网络组件下发，本次没有进一步确认。

排查时还发现了两个容易混淆的环节：

- **保存配置与运行配置不同。** `nmcli connection modify` 修改的是连接配置；修改后，当前运行的连接仍可能使用旧 DNS，需要执行 `nmcli device reapply`。
- **重新应用连接需要权限。** 初次未使用 `sudo`，返回 `not authorized`，所以即使配置文件已经修改，运行中的 DNS 仍未改变。使用 `sudo` 重新应用后生效。

## 3. 复查当前网络和 DNS

以下命令在**小车终端**执行，与是否加载 ROS 环境无关。

```bash
# 先确认活动连接和接口，不要假设其他热点也叫 win
nmcli -f NAME,TYPE,DEVICE connection show --active
nmcli -f GENERAL.CONNECTION,IP4.ADDRESS,IP4.GATEWAY device show wlan0

# 查看已保存的 DNS 配置
nmcli -f ipv4.dns,ipv4.ignore-auto-dns,ipv6.dns,ipv6.ignore-auto-dns \
  connection show 'win'

# 查看当前运行连接实际使用的 DNS
resolvectl status wlan0

# 检查系统域名解析
resolvectl query speed.cloudflare.com
getent ahostsv4 r2.cloudflarestorage.com
```

`nmcli connection show` 和 `resolvectl status` 应结合查看：前者用于确认持久配置，后者用于确认运行状态。查询返回的公网 IP 可能随 Cloudflare 调度变化，不需要固定为某一个地址。

## 4. 本次修复命令

以下针对本次接口 `wlan0`、连接配置 `win`。连接其他网络时，先按上一节查询名称，再替换命令中的连接名和接口名。

```bash
# 为当前 Wi-Fi 连接设置 IPv4 DNS，并忽略网络自动提供的 DNS
sudo nmcli connection modify 'win' \
  ipv4.dns '223.5.5.5 119.29.29.29' \
  ipv4.ignore-auto-dns yes \
  ipv6.dns '' \
  ipv6.ignore-auto-dns yes

# 无需断开 Wi-Fi，重新应用到当前连接
sudo nmcli device reapply wlan0

# 清理本机 DNS 缓存
sudo resolvectl flush-caches

# 确认当前运行状态
resolvectl status wlan0
```

配置项的作用：

| 配置项 | 本次设置 | 含义 |
| --- | --- | --- |
| `ipv4.dns` | `223.5.5.5 119.29.29.29` | 配置两个可用的 DNS 服务器；实际选择和重试由解析器管理 |
| `ipv4.ignore-auto-dns` | `yes` | 忽略网络自动提供的 IPv4 DNS |
| `ipv6.dns` | 空 | 清除手动配置的 IPv6 DNS |
| `ipv6.ignore-auto-dns` | `yes` | 忽略网络自动提供的 IPv6 DNS，避免继续使用本次无响应的服务器 |

这些设置**没有关闭 IPv6**，只改变了该连接的 DNS 来源。配置保存在 NetworkManager 的 `win` 连接中，重连这条连接后仍会使用；本次没有通过重启整车验证，也没有修改其他连接配置。

本次 `reapply` 成功返回：

```text
Connection successfully reapplied to device 'wlan0'.
```

随后 `resolvectl status wlan0` 显示：

```text
DNS Servers: 223.5.5.5
             119.29.29.29
```

如果其他现场执行 `reapply` 失败，应先检查权限和错误信息。只有确实需要重新激活连接时，才在小车本地终端执行 `sudo nmcli connection up 'win' ifname wlan0`；重新激活可能中断当前 SSH，本次没有执行这一步。

## 5. 修复后的验证结果

| 检查 | 本次结果 | 说明 |
| --- | --- | --- |
| 持久 DNS 配置 | 两个 IPv4 DNS 已保存，IPv4/IPv6 自动 DNS 均被忽略 | 配置修改成功 |
| 运行中的 DNS | 显示 `223.5.5.5`、`119.29.29.29` | 旧 DNS 已被替换 |
| 通用 R2 域名解析 | 返回公网 IPv4 地址 | 系统域名解析恢复 |
| 实际账户 R2 存储终结点解析 | 成功，本次耗时约 `143 ms` | 目标存储终结点可解析；单次耗时不代表长期平均延迟 |
| 直连实际存储终结点的 TLS | 系统默认 CA 校验通过，使用 `TLSv1.3` | 该次检查未通过 HTTP 代理，也未跳过证书校验 |
| 不带凭据的 HTTP 请求 | 收到 `HTTP/1.1 400 Bad Request` | 请求已到达服务；该请求不能用于验证上传权限 |

复查实际 R2 终结点时，把下面的占位符替换成控制台提供的地址。这些命令不需要访问密钥：

```bash
R2_HOST='<账户ID>.r2.cloudflarestorage.com'
getent ahostsv4 "$R2_HOST"

# 绕过环境中的 HTTP 代理，验证直接连接；不要加 -k
curl --noproxy '*' -I --connect-timeout 8 --max-time 15 \
  "https://${R2_HOST}/"
```

不带认证的探测可能返回 `4xx`。是否能上传，还要通过带认证的实际对象写入单独验证；不要把访问密钥写进本文、仓库或可公开的诊断输出。

### 通用域名的证书提示

本次对通用地址 `https://r2.cloudflarestorage.com/` 做 HTTPS 检查时，曾遇到 `SSL certificate problem: certificate has expired`。随后检查**账户实际使用的 R2 存储终结点**，证书校验通过，因此没有修改系统时间、CA 信任库或关闭 TLS 校验。

DNS 查询和 TLS 证书校验属于不同阶段。域名能解析后仍报证书错误，应核对目标主机、系统时间、证书有效期和代理路径。诊断中对通用地址做过不带凭据的临时跳过校验探测，但没有将跳过校验用于正式上传配置。

## 6. 验证范围与后续排查

本次确认 DNS 已生效，并验证了实际 R2 终结点的一次直接 HTTPS 连接。**修复后没有重新进行大文件上传测速**，也没有做长时间稳定性测试，因此不能据此宣称上传带宽已提高或所有上传超时已解决。

如果之后仍上传失败，按下面的顺序区分问题：

| 现象 | 优先检查 |
| --- | --- |
| 域名查询超时、`Could not resolve host` | 当前连接、实际 DNS、DNS 服务器是否可达 |
| 域名有结果，但连接超时 | 默认路由、热点互联网连接、目标端口和网络路径 |
| 证书校验失败 | 系统时间、目标域名、CA、证书有效期及代理路径 |
| 返回认证或权限错误 | R2 访问密钥、权限、桶名、终结点及请求签名 |
| 可以上传，但很慢或中途超时 | 上行带宽、网络波动、请求超时、分片大小和重试策略 |

DNS 修复不会自动改变录制的数据产生速度，也不决定能否边录边传。后台上传可以使用本地队列吸收暂时积压；长期平均上传速度低于数据产生速度时，才需要进一步控制磁盘积压。

## 7. 需要时恢复自动 DNS

如果将来网络要求使用它下发的 DNS，可以对这条连接恢复自动获取：

```bash
sudo nmcli connection modify 'win' \
  ipv4.dns '' ipv4.ignore-auto-dns no \
  ipv6.dns '' ipv6.ignore-auto-dns no
sudo nmcli device reapply wlan0
sudo resolvectl flush-caches
resolvectl status wlan0
```

这会恢复“接受网络自动 DNS”的行为，不保证恢复后的服务器可用；如果网络仍下发本次无响应的服务器，故障可能再次出现。不要直接覆盖由系统管理的 `/etc/resolv.conf` 来替代连接配置。

其他有线连接和 Wi-Fi 关联故障见[网络故障排查与恢复](网络故障排查与恢复.md)。
