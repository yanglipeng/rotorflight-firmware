# downloads/

本机工具、实验中间物、历史归档。**git 忽略**（`/downloads/`），所以这里的东西换台机器就没了——
真正要留存的东西放 `AK700/`（跟仓库一起走）。

## 归位规则（新的按这个放，旧的别动）

| 你要放什么 | 放哪里 |
| --- | --- |
| 刚下载的压缩包 | `_import/`，装完即删 |
| 不用的旧交付物、旧 hex、旧实验 | `_archive/`（只移不删，需要能拿回） |
| 构建/刷写工具（dfu-util 之类） | 就地建子目录，如 `dfu-util/` |
| 跟固件无关的手机端东西 | `mobile/` |
| 要刷的固件 hex、参数快照 | **不要放这里** → `AK700/firmware/`、`AK700/config/` |
| 工具链 | **不在仓库** → `%USERPROFILE%\.dsh\toolchains\` |

## 条目说明

| 条目 | 是什么 |
| --- | --- |
| `build.ps1` | **构建入口**。`.\downloads\build.ps1 TARGET=STM32F7X2`（`README.md` 和 `AGENTS.md` 都引用这个路径，别改名） |
| `flash.ps1` | **转发器**。真正实现在 user 级技能里（`~/.workbuddy/skills/rotorflight-firmware-build/scripts/flash.ps1`），这里只透传参数，并对比 `../fctools/flash.ps1` 的哈希、漂移就告警。旧实现归档在 `_archive/flash.ps1.pre-20261206.bak` |
| `dfu-util/` | dfu-util 0.11 官方归档。`win64` 可用；**`win32\dfu-util.exe` 启动就失败**（`0xC0000135`，缺 mingw 运行库） |
| `mobile/` | 手机端刷机：`android-sdk/`（708 MB）、`dfu-app/`（自建 AK700-DFU.apk 源码 + `build-apk.sh`）、`apk-share/`、`phone_flash/`、`rfcfg230.apk`、`rotorflight-configurator_2.3.0_android.apk` |
| `aircraft-backup/` | 机体原始 CLI 抓包（含回显行，与仓库里的清洗版不同） |
| `ak700-widget/` | 遥控器 AK7HUD widget 源（正式版在 `AK700/AK7HUD/`） |
| `rotorflight-lua-scripts/` | 上游 Lua 脚本克隆（查参考用） |
| `gov_sim/` | 定速器离线仿真 |
| `gov_fix_20261109/` | 11-09 超速保护修复的中间产物 |
| `battery_cell_test/` | 电池节数自动判定的测试数据 |
| `patches/` | 补丁暂存（`.gitignore` 里已忽略） |
| `_archive/` | 历史归档。**找旧东西先看这里**，别以为丢了 |
| `_import/` | 新下载暂存，装完即删 |

## 零散脚本（顶层，历史遗留）

这些散在 `downloads/` 根下，被 `AGENTS.local.md` / 旧报告引用着，**不动位置**：

- `cli.ps1` — 老的 CLI 串口工具；现在优先用 `logtools/fc_cli.py`
- `bbl_decode.py` `dumper.ps1` — 黑盒/CLI dump 读取
- `bin2hex.py` `hex2img.py` — hex/bin 互转
- `check_cli_basis.py` `check_cli_basis2.py` `clean_cli_dump.py` — CLI 导出清洗与基线核对
- `gov_metric.py` `gov_vib.py` — 定速指标 / 振动指标
- `msp_peek.py` `probe.ps1` — MSP 探测
- `make_release_notes.py` — 发布说明生成
- `werror-check.ps1` — `-Werror` 构建检查

跨架次复用的新脚本请放 `logtools/`（那里跟踪），不要继续往这里堆。
