# PortForwarder（Decky Loader 端口转发插件）

[English](README_EN.md) | 简体中文

在 Steam Deck 的快捷访问菜单（Quick Access Menu）里管理 TCP/UDP 端口转发。
后端由 [rinetd 0.73](https://github.com/samhocevar/rinetd) 驱动，随插件附带静态
链接的 x86-64 二进制，不依赖 SteamOS 的软件源，也不需要保持 SSH 会话。

## 功能

- 添加、编辑、启用/停用、删除转发规则
- 支持 TCP 与 UDP；UDP 可配置会话超时
- 支持 IPv4 与 IPv6 的监听地址和目标地址
- 全局总开关：暂停时保留规则，重新打开后自动恢复
- 规则变更通过 `SIGHUP` 热重载，已有 TCP/UDP 会话不中断
- 设置持久化到 Decky 的设置目录，重启 Decky 或 Steam Deck 后自动恢复
- 绑定失败等错误会显示在界面中，并保留“重试启动”
- 卸载插件时停止 rinetd 并清理配置、日志与设置

## 兼容性

- Decky Loader **v4.0.0**（2026-12 时最新稳定版），`api_version: 1`
- Decky Loader v4.0.1-pre1 / pre2 预发布版同样使用该 API
- SteamOS 3.x（Arch 系，glibc，x86-64）

插件使用 Decky v4 的 `@decky/api` 1.2 和 `@decky/ui` 5.0.4；后端遵循
`api_version: 1` 的调用约定（所有参数按位置传递），前端不会调用已废弃的
legacy serverAPI。

## 安装

### 方式一：从 URL 安装（推荐）

在 Decky 设置页打开“开发者 / Developer”，在“从 URL 安装插件”中填入：

```text
https://raw.githubusercontent.com/lipancs/PortForwarderDecky/main/dist/PortForwarder.zip
```

确认安装并重启 Decky（或重新加载插件）。URL 最后一段必须保持为
`PortForwarder.zip`，因为 Decky 会用它作为插件名去匹配 `plugin.json`。

如果自行构建或把 ZIP 放在其他 HTTPS 地址，也请保持同样的文件名。

### 方式二：从 ZIP 安装

1. 下载本仓库的 `dist/PortForwarder.zip`，或自行运行
   `pnpm install && pnpm run package` 生成。
2. 在 Steam Deck 上打开 Decky 设置页（齿轮图标）。
3. 进入“开发者 / Developer”页面，选择“从 ZIP 安装插件”。
4. 选中 `PortForwarder.zip`，确认安装并重启 Decky。

> ZIP 内顶层目录必须是 `PortForwarder/`，且其中 `plugin.json` 的
> `name` 必须是 `PortForwarder`。Decky 会用 ZIP 文件名作为初始插件名去
> 查找 `plugin.json` 中同名的条目。

### 方式三：本地开发部署

```sh
pnpm install
pnpm run build
```

把整个 `decky-port-forward/` 目录复制到 Decky 的插件目录，例如
`/home/deck/homebrew/plugins/PortForwarder/`，然后重启 Decky，或在 Decky
设置中重新加载插件。目录名建议与 `plugin.json` 的 `name` 一致。

## 使用

1. 打开快捷访问菜单 → Decky 图标 → **PortForwarder**。
2. 保持“总开关”打开。
3. 点击“添加转发规则”，填写监听地址、监听端口、目标地址、目标端口。
4. 保存后规则立即生效；点击现有规则可以编辑、停用或删除。

字段说明：

| 字段 | 说明 |
| --- | --- |
| 协议 | TCP 或 UDP |
| 监听地址 | 填写本机要监听的 IP；`0.0.0.0` 表示所有 IPv4 网卡，`::` 表示所有 IPv6 网卡（Linux 下通常同时占用同端口的 IPv4） |
| 监听端口 | 1–65535。低于 1024 的端口也可用，因为插件后端以 root 运行 |
| 目标地址 | 目标设备的 IPv4/IPv6 地址，**暂不支持域名** |
| 目标端口 | 目标设备上的端口，1–65535 |
| UDP 会话超时 | 仅 UDP 显示，无数据后关闭会话的秒数，默认 72，最大 86400 |

示例：

- 把 Deck 的 `25565/tcp` 转发到局域网主机 `192.168.1.50:25565`：
  监听地址 `0.0.0.0`，监听端口 `25565`，目标地址 `192.168.1.50`，目标端口 `25565`，协议 `TCP`。
- 把本机 `5353/udp` 转发到 `2001:db8::10:53`：
  监听地址 `::1`（或 `::`），监听端口 `5353`，目标地址 `2001:db8::10`，目标端口 `53`，协议 `UDP`。

保存规则后，配置会写入：

```text
~/homebrew/data/PortForwarder/rinetd.conf
```

用户设置写入：

```text
~/homebrew/settings/PortForwarder/settings.json
```

运行日志写入：

```text
~/homebrew/data/PortForwarder/rinetd.log
~/homebrew/data/PortForwarder/rinetd.stderr.log
```

## 架构

```text
Decky QAM UI (React + @decky/ui)
        │  @decky/api callable
        ▼
main.py (Plugin, api_version 1)
        │
        ▼
py_modules/rinetd_manager.py
  ├─ 校验规则/检测端口冲突
  ├─ 原子写入 settings.json 与 rinetd.conf
  ├─ 启动 bin/rinetd -f -c <runtime>/rinetd.conf
  ├─ SIGHUP 热重载，进程退出时捕获 stderr 报错
  └─ 管理生命周期：initialize / shutdown / cleanup
```

rinetd 以 `-f` 前台模式作为子进程运行，由 Decky 后端的 asyncio 事件循环托管；
`pidlogfile` 指向插件运行时目录，避免和系统可能存在的 `/run/rinetd.pid`
冲突。销毁/卸载插件时会终止子进程。

### 为什么随插件分发 rinetd

SteamOS 默认未安装 rinetd，且 SteamOS 的根文件系统是只读的。插件因此附带
静态链接的 rinetd x86-64 二进制。`rinetd_manager.py` 会在启动时检查
`bin/rinetd`，如果 ZIP 解压后丢失了可执行位，会自动补上 `0755`。

### Root 权限

`plugin.json` 中声明了 `"flags": ["root"]`，Decky 会以 root 身份运行插件后端。
只有在 root 下才能绑定 1024 以下端口并稳定管理子进程。用户态无法启动时，
界面会显示明确的错误提示。

### 配置校验与安全

- 监听地址/目标地址必须是合法的 IPv4 或 IPv6 地址，拒绝域名和带区域后缀的
  IPv6 地址，避免 rinetd 解析外部域名或接受任意配置文本。
- 规则名称只用于生成注释，控制字符会被替换，避免配置文件注入。
- 同一协议、同一监听端口且监听地址重叠（含 `0.0.0.0`，以及双栈的 `::` 与 IPv4
  地址）的两条规则会被拒绝，因此不会出现 rinetd 绑定到一半失败的情况。
- 规则变更采用“先写临时文件再 `os.replace`”的原子替换；设置写入失败时
  内存状态回滚，配置写入失败时 rinetd 保持已加载的旧配置。
- 如果 rinetd 因监听地址不可绑定等原因无法重载，规则仍会保存，界面会显示
  rinetd 的 stderr 错误，并允许用户删除问题规则后自动恢复。
- 已知限制：如果启动时持久化的全部规则都无法绑定，rinetd 会退出；用户需要
  修复或删除问题规则。插件会显示错误和“重试启动”。

## 从源码构建

环境要求：Node.js 18+、pnpm 9+、Python 3.10+、gcc、make、zip。

```sh
pnpm install
pnpm run build          # 生成 dist/index.js
pnpm test               # TypeScript 检查 + 后端测试
./scripts/build-rinetd.sh   # 可选：用归档源码重建静态 rinetd
pnpm run package        # 生成 dist/PortForwarder.zip（会再次构建前端）
```

`scripts/build-rinetd.sh` 会校验 `vendor/rinetd/rinetd-0.73.orig.tar.gz` 的
SHA-256 后编译静态二进制。当前附带二进制的编译来源、许可证与构建方式见
[THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)。

## 开发调试

```sh
pnpm run watch          # 监听前端改动并重建 dist
pnpm run typecheck
pnpm run test:backend
```

后端测试直接调用 `RinetdManager`，使用随机回环端口进行真实的 TCP、UDP、
IPv6 转发与热重载测试，并用模拟的 `decky` 模块测试 `main.py` 的完整
生命周期。测试不需要 root，也不会修改系统文件或系统 rinetd 服务。

日常使用优先使用插件自带的 rinetd。如果希望改用系统安装的 rinetd（或在开发
机上调试系统二进制），可以在启动 Decky 的环境中设置：

```sh
export PORT_FORWARDER_RINETD_BIN=/usr/sbin/rinetd
```

在 Steam Deck 上调试时，可查看：

```sh
tail -f ~/homebrew/logs/PortForwarder/*.log
tail -f ~/homebrew/data/PortForwarder/rinetd.stderr.log
```

### 验证范围

- 已对照 Decky Loader v4.0.0 源码检查 `plugin.json`、`root` 标志、
  `api_version: 1` 调用约定以及 `_main` / `_unload` / `_uninstall` 生命周期。
- 自动化测试在 Linux x86-64 上真实启动随附的静态 rinetd，验证 TCP、UDP、
  IPv6 转发、SIGHUP 热重载保持连接、绑定失败恢复和设置持久化。
- 已模拟 Decky 的 ZIP 解压流程（Python `zipfile` 会丢失可执行位），验证插件
  能恢复 `bin/rinetd` 的执行权限并完成端到端转发。
- 前端通过 TypeScript 严格检查并成功构建；由于开发环境没有 Steam Deck 硬件，
  尚未在 Game Mode 的 Steam UI 中实际点击验证界面交互。首次在 Deck 上安装后，
  建议先添加一条本地回环规则验证。

## 卸载

在 Decky 设置页卸载本插件。后端 `_uninstall` 会停止 rinetd，并删除运行时
配置、pid、日志以及 `settings.json`。如果手动删除插件目录，建议先确认没有
残留的 `rinetd -f -c ~/homebrew/data/PortForwarder/rinetd.conf` 进程。

## 已知限制

- rinetd 只做 L4 TCP/UDP 转发；目标地址仅接受 IPv4/IPv6，不支持域名；也不支持
  FTP 这类需要多个连接/动态端口的协议。
- 不支持按来源 IP 的 allow/deny 规则（后续可扩展为高级选项）。
- 本插件使用 x86-64 静态二进制，仅适用于 Steam Deck（x86-64 SteamOS）。
- 修改规则后，rinetd 会关闭所有监听 socket 再重新绑定；已有连接不受影响，
  但极短的重载窗口内新连接可能被拒绝。
- 端口转发流量本身是明文，不提供 TLS 或认证。
- rinetd 在创建一条新的 UDP 转发会话时会向目标发送一个长度为 0 的 UDP 数据包
  （上游用来“模拟连接”）。极少数对空数据包敏感的服务可能会收到这个探测包。

## 许可证

本项目以 GPL-2.0-or-later 发布，详见 [LICENSE](LICENSE)。随附的 rinetd
二进制及其源码同样以 GPL-2.0-or-later 发布，详见
[THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md) 与
`vendor/rinetd/COPYING`。
