# fctools — 刷写 / 编译 / CLI 工具（版本控制镜像）

这五个脚本此前**只存在于仓库外**的 user 级技能目录
`%USERPROFILE%\.workbuddy\skills\rotorflight-firmware-build\scripts\`，git 里一个字都没有。
换机器或重新克隆时，`downloads\flash.ps1`（转发器）会指向一个不存在的路径。
这里放的是受版本控制的**镜像**，保证代码在 GitHub 上不会丢。

## 哪一份是"活的"

| 位置 | 角色 |
| --- | --- |
| `%USERPROFILE%\.workbuddy\skills\rotorflight-firmware-build\scripts\` | **活副本**，技能加载的就是它，日常改动改这里 |
| `fctools/`（本目录） | **镜像**，只用于版本控制与分发 |

之所以不把本目录当活副本：这台机器上本地脚本只在特定目录可执行（`logs/`、`obj/`、
用户技能目录），仓库根与 `fctools/` 会被执行策略拒绝（`-ExecutionPolicy Bypass`
子进程可绕过，但那是绕，不是常态）。

## 同步

改完活副本后同步镜像（在仓库根执行）：

```powershell
Copy-Item "$env:USERPROFILE\.workbuddy\skills\rotorflight-firmware-build\scripts\*.ps1" fctools\ -Force
git add fctools && git commit -m "fctools: sync from the skill copy"
```

`downloads\flash.ps1` 每次运行都会把活副本与本目录的 `flash.ps1` 做哈希对比，
不一致就打印 `WARNING: mirror drift` —— 漂移会变成可见提示，而不是静默错误。
（2026-12-06 的 dfu-util 发现 bug 就是因为两份 18 KB 实现各自演进、谁也不知道哪份是正版。）

## 内容

| 脚本 | 用途 |
| --- | --- |
| `flash.ps1` | 两段式刷写：整片备份 → hex→bin → 绕开参数区拆段 → 刷 → 整片回读逐字节校验。自动发现 dfu-util/objcopy，`-DryRun` 只解析工具与分段计划 |
| `verify-config.ps1` | 事后单独回读参数区，比对是否被改动 |
| `enter-dfu.ps1` | 找串口 → 进 CLI → 发 `dfu` → 等 DFU 设备枚举 |
| `build.ps1` | 设好 PATH 调 `make`，产出 `obj/*.hex` |
| `get-toolchain.ps1` | 下载 ARM 工具链到 `%USERPROFILE%\.dsh\toolchains` |

用法见 `AK700/README.md` 与技能内的 `SKILL.md`。日常刷机走
`downloads\flash.ps1`（转发器），不必直接调本目录。
