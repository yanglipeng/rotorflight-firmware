# AK700 · Rotorflight 4.7.0（上游 4.7.0 + 定速器 / 救机 / 电池本地修复）

这是我（yanglipeng）的 **AK700 700 级直升机**固件树：以 Rotorflight 上游 `master`
[`3bc524d`](https://github.com/rotorflight/rotorflight-firmware/commit/3bc524d)（固件版本 **4.7.0**，
MSP API **12.10**）为基础合并，并在其上保留本地几处修复（定速器恢复 / 起转自限幅 / 独立超速保护、
救机总距限速、电池节数检测、转速拾音门限与双电平跟踪）。具体见下方「与上游的差异」。

| 项 | 值 |
| --- | --- |
| 机体 | AK700 |
| 飞控 | FlyDragon V2.2（`board_name FLYDRAGON_V2_2`） |
| MCU | STM32F722 · 统一目标 `STM32F7X2` · 512 KB flash |
| 飞机里实际运行的固件 | `4.7.0 Dec 12 2026 / 08:10:05 (norevision)` · MSP API **12.10** |
| 仓库最新构建 | 在飞机上那份已归档：`AK700/firmware/AK700_firmware_4.7.0_20261212_freqcollapse.hex`（与刷入镜像逐字节相同）。之后仓库源码又删掉一段「只写不读」的簿记（不改变飞行行为），重编 489 684 B，见下方「一致性验证」 |
| 配套地面站 | 需 **4.7 代** Rotorflight Configurator（API 12.10；旧版会提示版本不支持） |
| Flash 占用 | 489 932 B / 491 520 B，余 **1 588 B**（AXIM_FLASH1；删掉死代码后重编为 489 684 B，余 1 836 B） |

> ⚠️ **当前状态（2026-12-12 08:11 刷入）**：飞机上跑的是 `4.7.0 Dec 12 2026 / 08:10:05`，
> 归档 hex `AK700/firmware/AK700_firmware_4.7.0_20261212_freqcollapse.hex`（1 385 513 B，
> SHA256 `3A8AD584577B5736ADA89FC1EF08CC45099467A9AC8E9D5836E3F116D95BB420`）。
> 刷前整片备份 `obj/flashwork/backup_20261212_081143.bin`；刷后整片回读逐字节校验：
> 参数区 **0/16 384** 差异、custom defaults **0/6 144** 差异、主镜像 489 932 B 全同。
> **尚未飞行验证**（地面只确认了能启动、版本行正确）。
>
> **这一版修的是「悬停时转速读数抽搐」的根因**：旋翼没抽，是**读数**在抽，读数骗过定速器，
> 定速器才真的砍了油门（真值用陀螺上的尾桨 5.0× 谱线独立测得，读数与真值相关系数只有 0.035）。
> 机制：双电平跟踪器的分类带宽原来绑在**绝对频率**上（`15000/f²`），两个电平估计互相漂近后，
> 一个电平的样本会落进另一个的带、把它拖过去 —— 间距从 5.4 % 塌到 2.1 %，band 随之缩小，
> 正反馈把两个估计并到中间；随后 candidate 分支 5 个样本就重置模型、上报裸样本，
> 读数 20–30 ms 内跳 +4~5 %。
>
> 修法（`src/main/drivers/freq.c`，提交 `630f063`）：① 带宽改为**实测间距的 0.40 倍**（上限 6 %），
> 两带永不相遇，塌陷无法启动；② 新增「两带之间」的过渡分支 —— 算成对、继续报均值，但**不动任何
> 电平估计**，连续超过 16 个样本才按真实变速处理；③ 只要成对就**始终**报驻留加权均值
> （原来在均值 / 裸样本之间切换，切换本身就是一整个间距的台阶）；④ 输出再走一个 0.12 的一阶连续量。
>
> 验收（用日志自身的边沿流回放，过定速器 10 Hz 输入滤波后）：三档波动 rms **1.001/0.733/0.609 % →
> 0.268/0.494/0.247 %**，p99 帧间跳变 0.056/0.254/0.268 % → **0.014/0.035/0.014 %**；场景台 14 项
> 无回归，4 % droop 54 ms 跟上（旧 HEAD 34 ms，差异来自「成对时不再回退裸样本」）。
> 报告与可复跑脚本：`logs/2026-12-12_hover-twitch/REPORT_HOVER_TWITCH.md`、`logs/2026-12-12_freqfix/`。
>
> 诊断通道（`debug_mode = FREQ_SENSOR`）沿用 12-06 的布局：`debug[4]` = `level[0]` (mHz)、
> `debug[5]` = 拒绝原因（0 上报中点、1 只有一个电平、3 已成对但还没测到 dwell、4 间距过宽、
> 5 被门限拒所以跟踪器没看到；**2 已废弃，不再产生**）、`debug[6]` = 间距 ‰、`debug[7]` = 是否上报中点。
> **12-06 之前的任何日志都没有拒绝码**（当时 `debug[4]/[5]` 是 prescaler），`logtools/freq_reject.py`
> 会按 `debug[4]` 的量级直接拒收，不会贴错标签。
>
> 12-06 那版（`Dec  6 2026 / 09:57:08`）只改诊断通道与 prescaler 分支写法的等价化，**判决路径与 12-04
> 逐行一致**；它的归档 hex 是 `AK700_firmware_4.7.0_20261206_rpm-gate.hex`，回退用。

> 上游说明文档保留在 [README-upstream.md](README-upstream.md)。

## 直接下载

| 文件 | 说明 |
| --- | --- |
| **[`AK700/firmware/AK700_firmware_4.7.0_20261212_freqcollapse.hex`](AK700/firmware/AK700_firmware_4.7.0_20261212_freqcollapse.hex)** | **最新固件（4.7.0，2026-12-12，飞机当前）**：双电平跟踪器不再自塌陷（带宽跟实测间距、过渡带、成对时始终报均值）。1 385 513 B，SHA256 `3A8AD584577B5736ADA89FC1EF08CC45099467A9AC8E9D5836E3F116D95BB420`。**不含 custom defaults**（`0x08002800–0x08003FFF` 不在 hex 里），请用 `downloads/flash.ps1` 刷；**不含参数区** |
| [`AK700/firmware/AK700_firmware_4.7.0_20261206_rpm-gate.hex`](AK700/firmware/AK700_firmware_4.7.0_20261206_rpm-gate.hex) | 上一版（4.7.0，2026-12-06）：双电平跟踪器 + 出口唯一化 + 拒绝原因诊断通道（修掉陈旧值）。回退用 |
| [`AK700/config/AK700_cli_diff_all_20261206.txt`](AK700/config/AK700_cli_diff_all_20261206.txt) | 在飞机上的参数快照（12-06 导出；12-12 刷机未改任何参数，逐字节保留） |
| [`AK700/firmware/AK700_firmware_4.7.0_20261127_rpm-gate.hex`](AK700/firmware/AK700_firmware_4.7.0_20261127_rpm-gate.hex) | 上一版（4.7.0，2026-11-27）：转速拾音「门限分级 + 双电平跟踪器」+ 超速保护分级计时。回退用 |
| [`AK700/firmware/AK700_flash_full_512k_20261127.bin`](AK700/firmware/AK700_flash_full_512k_20261127.bin) | 2026-11-27 刷机前的整片 512 KB 备份（11-19 固件 + 当时参数 + 统计），整片回滚用 |
| [`AK700/firmware/AK700_firmware_4.7.0_20261119.hex`](AK700/firmware/AK700_firmware_4.7.0_20261119.hex) | 上一版固件（4.7.0，2026-11-19）：已含 custom defaults（板级资源映射），可直接刷到同为 FlyDragon V2.2 的飞控；**不含参数区** |
| [`AK700/firmware/AK700_flash_full_512k_20261119.bin`](AK700/firmware/AK700_flash_full_512k_20261119.bin) | 2026-11-19 刷机前的整片 512 KB 备份（4.6.0 固件 + 当日参数 + 154 次飞行统计），整片回滚用 |
| [`AK700/config/AK700_cli_restore_4.7.0.txt`](AK700/config/AK700_cli_restore_4.7.0.txt) | **4.7.0 参数恢复文件**（315 行，5 个电池项已改成 6 元数组），刷完粘进 CLI |
| [`AK700/config/AK700_cli_diff_all_20261119.txt`](AK700/config/AK700_cli_diff_all_20261119.txt) | 4.6.0 刷机前的原始 `diff all` 留档 |
| **[`AK700/firmware/AK700_firmware_4.6.0_20261109_overspeed-fix.hex`](AK700/firmware/AK700_firmware_4.6.0_20261109_overspeed-fix.hex)** | 4.6.0 最后一版（2026-11-09），回退用 |
| [`AK700/firmware/AK700_firmware_4.6.0_20261106_battery-apply.hex`](AK700/firmware/AK700_firmware_4.6.0_20261106_battery-apply.hex) | 2026-11-06 构建（电池节数立即生效），回退用 |
| [`AK700/firmware/AK700_firmware_4.6.0_20261105_governor-recovery.hex`](AK700/firmware/AK700_firmware_4.6.0_20261105_governor-recovery.hex) | 2026-11-05 构建（定速器恢复修复），回退用 |
| [`AK700/firmware/AK700_firmware_4.6.0_20261103_battery-refresh.hex`](AK700/firmware/AK700_firmware_4.6.0_20261103_battery-refresh.hex) | 2026-11-03 构建（不含定速器恢复修复），回退用 |
| [`AK700/firmware/AK700_firmware_4.6.0_20261023.hex`](AK700/firmware/AK700_firmware_4.6.0_20261023.hex) | 飞机最初那一版的原样镜像（从飞控 DFU 整片读出） |
| [`AK700/firmware/AK700_flash_full_512k_20261109.bin`](AK700/firmware/AK700_flash_full_512k_20261109.bin) | 2026-11-09 整片备份（11-07 固件 + 当日参数 + 统计） |
| [`AK700/firmware/AK700_config_sector_16k.bin`](AK700/firmware/AK700_config_sector_16k.bin) | 参数区 16 KB 备份（`0x08004000–0x08007FFF`，2026-11-09 状态） |
| [`AK700/AK7HUD/`](AK700/AK7HUD/README.md) | 遥控器主屏 widget（4.7.0 / MSP API 12.10 可用；新增 RFSuite 桥接 `rfsuite_bridge.lua`）。Release 里另有打包好的 `AK7HUD-20261119.zip` |

> **刷 4.7.0 前必读**：[AK700/UPGRADE-4.7.0.md](AK700/UPGRADE-4.7.0.md) —— 含参数迁移、刷机安全流程、
> 以及 2026-11-19 那次 `dfu-util` 静默失败（固件未落盘导致 USB 不枚举）的完整复盘。

多个 hex 之间只差编译日期串和所带修复的多少；详细说明、SHA256、刷写步骤、逐版本 changelog 见
**[AK700/README.md](AK700/README.md)**。

## 与上游的差异

**1. `src/main/flight/governor.c` —— 定速器转速信号故障处理**

上游在转速传感器出现单个毛刺时就判故障，会退出闭环甚至切油门；实测中出现过转速瞬时跳变、频繁掉速。
本修复的做法：

- 故障判定去抖 **100 ms**（`GOV_HS_FAULT_DELAY`），单采样毛刺不改变状态、不动油门；
- `govDataUpdate()` 在滤波前做**合理性闸门**：门限 = `max(0.25 × 当前转速, 0.10 × 设定转速)`，
  越界样本冻结估计值而不是跟随（正常飞行不触发，0 延迟）；
- `motorRPMLatch`：本次启动只要测到过一次有效转速，之后信号故障**只保持油门、绝不切油**；
- FALLBACK 油门改用 `slewUpDownLimit`，进出 fallback 不再台阶；
- 起转段 `govSlowStartRate()`：油门底部 15% 按 1/4 速率爬升，抑制起转瞬间尾桨反扭；
- 转速 ≥95% 目标时直接回 ACTIVE（`GOV_HS_RESUME_RATIO`），不绕一圈 RECOVERY。

**2. `src/main/flight/rescue.c` —— 救机总距限幅**

`max_collective` 原来只被高度控制器使用，CLIMB 模式的救机总距没有上限；且总距设定值随倾斜角缩放，
快速旋转时会在满正 / 满负之间摆动。本修复加了硬上限 + 800 units/s 的斜坡限速（`RESCUE_COLL_MAX_RATE`）。

**3. `src/main/sensors/battery.c` / `src/main/msp/msp.c` —— 电池节数立即生效 + 13S/14S**

- MSP 写入 `battery_cell_count` 后立即重算生效节数 / 告警 / 临界 / 迟滞电压（不再等拔插电池或重启）；
  **2026-11-06 修正**：原来的提前返回条件是 `voltageState != BATTERY_OK`，节数设错时电压被判为
  CRITICAL，刷新会被跳过 —— 现在只在「完全没插电池」时跳过；
- 自动检测表扩到 13/14（**不含 9/11**，否则 12S 半电会被判成 11S），检测窗口改为固定窄窗口
  `3.91–4.20 V/节`（`13×4.20 < 14×3.91`），找不到时回退宽窗口。

**4. `src/main/flight/governor.c` —— 恢复（bailout）不再冲向满油门**

- 恢复 / BAILOUT 原来把油门**开环爬向输入油门**（定速器用户曲线通常 100%），实测 2100 档超调 5%，
  低转速档更严重；
- 新增 `govRecoveryControl()`：把 **I 项预置成 `requestedHeadSpeed / motorRPMK`**（目标转速需要的稳态
  油门），转子朝「平衡点 = 目标转速」加速——既是最快加速，也不可能超速；PID 仍修残差；
- `motorRPMLatch` 在转子实际停转（转速比 < 5%）时清零，避免给不转的电机加油门。

**5. `src/main/flight/governor.c` —— 起转自限幅 + 独立超速保护（2026-11-07），以及切档掉油门的修复（2026-11-09）**

背景：2026-11-07 起转险情 —— 转速估计冻结在 59 rpm，定速器的 P/I 完全失明，起转的开环油门一路上爬，
实际冲到 2425 转（目标 1150）。据此加了三条：

- **起转 / 恢复前馈限幅**：`govSpoolupThrottleTarget()` 的起转目标从「输入油门（通常 100%）」改为
  `min(输入, 目标转速所需稳态油门 × 1.10)`，恢复段被 `×1.20` 限住。**不依赖转速估计**，即使估计全死，
  油门也只停在平衡点附近（1150 档 ~37%、2100 档 ~68%）；
- **合理性闸门分上下**：起转段（估计低于 90% 目标）向上的大跳变**去抖 100 ms 后跟随**（原来会永久冻结，
  正是 11-07 那次的原因）；到达/超过目标后仍然永久冻结（假超速保护不变）；
- **独立超速跳闸** `govOverspeedCheck()`：用**电机侧转速**（不经过闸门）判断，> 1.2× 目标持续 1 s
  或 > 1.5× 持续 250 ms 就强制把油门清零；顺带新增跨电池通用的电机常数 `motorRPMKV`
  （转速 /（油门 × 电压），14S 与 7S 实测 60.7 vs 59.7，差 1.5%）。

**2026-11-09 修复**：上面的跳闸原来拿「瞬变的 `requestedHeadSpeed`」当基准，于是**每次往下切转速档**
（1950 → 1150）都被判成超速 —— 开关一拨，目标瞬间变成 1150，而转子还在 1930 rpm（>1.5× 新目标），
250 ms 后油门被清零、转速掉到 ~400 rpm、1–2 秒才拉回来。2026-11-08 的三个架次 **3/3 复现**
（旧固件没有这个现象）。现在的判据是：基准**向上立刻跟请求、向下等转子真的掉进新目标 1.2× 以内才跟**，
请求一变就清超速计时器，另加 2500 ms 兜底防止卡死。仿真验证：切档不再切油，而「目标不变、转速持续
超 1.2×」仍然在 251 ms 内跳闸（保护完好）。

**2026-11-23 补强（同一函数）**：两个档位原来**共用一个计时器**、每帧按当前档位选延时，于是「单帧超
1.5×」会把「1.2× 已经累计的时间」当成自己的起点 —— 11-22 救援中因此 310 ms 就切了油门，而实际上两个
档位都没有被连续越限到各自的门限。现在软 / 硬两档**各用各的计时器**；硬档另加一条**加速度天花板**：
读数上升快于 `8000 rpm/s`（实测转子最快 ~600 rpm/s，拾音器伪迹 13 000–51 000 rpm/s）就判为该档的伪迹、
重启它的计时，真实超速按几百 rpm/s 上来，永远碰不到这条线。

**6. 2026-11-19 合并上游 4.7.0**

从 `be6a67f`（4.6.0）合并到上游 `master` `3bc524d`（4.7.0，29 个提交）。上游带来的主要新功能：

- **#508 电池配置改为「每个 profile 各存一份节数和 4 个单节电压」** —— 对 7S / 13S / 14S 混用最实用；
- #538 cyclic / yaw **master gain**（按比例缩放 P/D/I，换旋翼头不用重调 PID）；
- #533 `SYSTEM_STATUS` / `SYSTEM_CONFIG` 遥测传感器；
- #499 / #500 RX 串口与 ESC 遥测**接线自动识别**；#540 飞控板**自动找平**；
- #518 XACT 舵机 F.Bus 编程；#497 CRSF 外置传感器解码；#523 tune advisor；
- 行为变更：#527 遥测**默认打开**；#514 统一目标禁用 GHOST / PPM / PARALLEL_PWM；#492 关闭 CMS。

冲突只有 3 个文件 6 块，解决方式：

- `README.md`：取本地中文版（上游只是把文档链接改到 doc 站）；
- `src/main/sensors/battery.c`：保留本地的节数检测（armed 锁定、4.05/3.91/3.80 三段窗口、13S/14S），
  把 7 处标量字段换成 `getBatteryProfileCellCount()` / `getBattery*CellVoltage()` 访问器，
  `batteryCellCountLocked` 声明上移，并在 `applyBatteryProfile()` 里清锁（切 profile 时交回自动检测）；
- `src/main/msp/msp.c`：回复里报告**实际生效**的节数；保留上游 54 字节的分 profile 解析块并在尾部调用
  `batteryRefreshCellCount()`；legacy 标量字节在数组之后生效，保证遥控器 `cellcount.lua` 的
  「读出整包→改字节→写回」仍然有效。

**`governor.c` 与 `rescue.c` 上游一次都没碰**，所以 1–5 节的本地修复合并后逐字未变。

> ⚠️ **PG 版本变化**：battery 5→6、pid 0→1、feature 1→2、telemetry 6→8。刷 4.7.0 后这些参数组会
> 恢复默认值，必须重新灌 CLI。跨版本**不能**只回灌参数区 dump。迁移文件见
> [`AK700/config/AK700_cli_restore_4.7.0.txt`](AK700/config/AK700_cli_restore_4.7.0.txt)。

**7. `src/main/drivers/freq.c` —— 转速拾音链路重做（2026-11-23 ~ 12-12）**

背景：转速拾音（好赢传感器，从电机两根相线取信号 → FREQ 输入）会给出两类伪迹。① **突发毛刺**：4 个
边沿读高约 17%、持续 2.7 ms，被下游滤波器抹成 10 ms 的转速跳动；② **双电平翻转**：边沿间隔在两个
固定电平之间跳（驻留 20–250 ms，幅度 2–4%）。两者都会被定速器当成真实转速变化：它给出的扭矩脉冲就是
用户体感的那一下「抽」，而翻转还会造成 2–3 Hz 的读数锯齿 → 油门反向追 → 极限环（「喘」）。

三条改动，全部是比值/自适应常数，不含机型专用的绝对转速或油门：

- **单采样合理性门限** `freqAcceptPeriod()`：允许偏差 = `clamp(27000/f², 3%, 50%)`。真实转子每个边沿
  只变 <0.2%（实测最猛 600 rpm/s），所以 3% 底就是"不可能"；起转时 1/f² 项自动放宽到几十个百分点。
  连续越界计数**不分方向**（旧版一遇方向翻转就清零，正负交替的振铃由此把计数钉在 1、估计永久冻死）；
  **大台阶再加一级**：超过 `max(13%, 1.6 × 实测抖幅)` 的跳变必须持续"物理上转得出来"的时间（按 1%/s
  加速度换算，上限 150 ms）才采信 —— 29 ms 的 +61% 平台在旧逻辑里会被采纳，新判据 100% 拒绝。
- **双电平跟踪器** `freqFilterLevel()`：跟踪两个电平与各自驻留时间，成对期间输出**驻留加权均值**
  （= 真实电周期，零附加延迟）；单电平时**原样透传**，所以其他机型、其他拾音器的行为与延迟完全不变。
  2026-12-12 再修三处（都是「读数自己在抽搐」的根因，见上方状态块）：
  ① 分类带宽从「跟绝对频率的 `15000/f²`」改为**实测间距的 0.40 倍**（`FREQ_LEVEL_BAND_GAIN`，上限 6 %），
  两带永不相遇，估计不可能互相拖塌；② 两带之间新增**过渡分支**（`FREQ_LEVEL_BRIDGE_MAX = 16`，
  算成对、继续报均值，但不更新任何电平估计 —— 否则过渡样本会走 candidate 分支把模型重置）；
  ③ 成对时**始终**报均值（删掉 onPair / dwell≥16 的切换条件）并加一个 0.12 的输出一阶量，
  使「均值 ↔ 裸样本」不再是一整个间距的台阶。
- **取证**：`debug_mode = FREQ_SENSOR` 时 `debug[0..3]` = 滤波后频率 / 原始样本 / 滤波后周期 / 原始周期；
  `debug[4]` = `level[0]` (mHz)、`debug[5]` = 拒绝原因、`debug[6]` = 实测间距 ‰、`debug[7]` = 是否上报中点。
  拒绝码：0 上报中点、1 只有一个电平、3 已成对但还没测到 dwell、4 间距超过 `FREQ_LEVEL_SEP_MAX`、
  5 被门限拒（跟踪器没评估）；**2 已废弃**。12-06 之前的日志这两个通道装的是 prescaler，不能按拒绝码读。
- **预分频重构** `freqProcessPeriod()`：`freq = clock / (prescaler × period)` 统一到一处、16/32 位路径
  共用（旧 32 位路径漏除 prescaler，定时器扩程后读数 ×8，撞上 10 kHz 上限被滤成 0 → 定速器读 0 转速
  而拒绝起转）；换挡时门限参考同步缩放，否则换挡本身就看起来像 100% 毛刺。

> **12-12 之前**那条「跟踪器偶发退出翻转模式 → ±2.3 % 读数台阶、大负载下 15 次/分的 3–8 % 单步跳变」
> 已经定位：就是上面①的带宽自塌陷 + ③的均值/裸样本切换，不是电调 PWM，也不是门限。
> 修完后回放同一批日志边沿流，波动降到 0.25–0.49 %，p99 帧间跳变 ≤0.035 %。
> **残留**：1800 档还有约 0.49 %，来源是伪迹占空比本身在摆动（高簇占比 44.6 %，接近对半），
> 不是模型失效；要再压只能动 `FREQ_LEVEL_DUTY_ALPHA`，但 0.15 已是最优区间（见该常量注释）。

查看具体改动：

```bash
git log -1 --stat
git diff be6a67f HEAD -- src/main/flight/          # 定速器 / 救机
git diff 3bc524d HEAD -- src/main/drivers/freq.c   # 转速拾音链路
git log --oneline be6a67f..HEAD -- src/main/       # 含上游 29 个提交
```

## 发布（Release）

| tag | 内容 |
| --- | --- |
| [`ak700-4.7.0-20261119`](https://github.com/yanglipeng/rotorflight-firmware/releases/tag/ak700-4.7.0-20261119)（Latest） | 4.7.0 固件 + 刷前整片 512 KB 备份 + `diff all` / restore 参数文件 + `AK7HUD-20261119.zip` + 全量打包 |
| `ak700-4.6.0-20261109` / `-20261106` / `-20261105` / `-20261103` / `-20261102` | 4.6.0 各版本（回退用） |

> 2026-11-23 之后的固件（11-27 / 12-06 / 12-12 三版转速拾音修复）**只进仓库、没建 Release**：
> 它们还在等飞行验证，算法常量也可能再动。要回退就直接刷上一节表格里对应的 hex。

## 遥控器脚本（AK7HUD）

`AK700/AK7HUD/` 是配套的主屏 widget（从 KSE4 fork），**4.7.0 / MSP API 12.10 可直接用**。
2026-11-19 新增 `rfsuite_bridge.lua`：装上官方 **RFSuite** 也能用 —— 探测不到 `rf2` 时用 `rfsuite.msp`
构造兼容对象接管 MSP，RF Tool 在场时桥接层完全不生效，两条路径互不干扰。

> **RFSuite 与 RF Tool 只能启用一套**（`crossfireTelemetryPush` 只有一个发送槽，两套后台会互相丢包）。
> 用 RFSuite 时必须启用 RFSuite Service widget（连接 / 传感器 / MSP 泵都靠它）。
> 详见 [AK700/AK7HUD/README.md](AK700/AK7HUD/README.md) 第十二、十三节。

## 编译

```bash
git clone https://github.com/yanglipeng/rotorflight-firmware.git
cd rotorflight-firmware

# 上游 Makefile 期望 ARM GCC 9.3.1；本机用 12.2.1，需要放行新警告
make TARGET=STM32F7X2 \
     ARM_SDK_DIR=/path/to/xpack-arm-none-eabi-gcc-12.2.1-1.2 \
     GCC_REQUIRED_VERSION=12.2.1 \
     EXTRA_FLAGS=-Wno-error
```

产物：`obj/rotorflight_4.7.0_STM32F7X2.hex`。

> 本机（Windows）的现成入口是 `downloads\build.ps1 TARGET=STM32F7X2`：它自己把工具链拼进 PATH，工具链放在
> `%USERPROFILE%\.dsh\toolchains`（`rotorflight-firmware-build` skill 的 `get-toolchain.ps1` 安装到这里）。
> `downloads\`、`logs\`、`obj\`、`make\local.mk` 都是本地目录，不跟踪。

> ⚠️ **编出来的 hex 不含 custom defaults！** 板级资源映射（BEEPER / MOTOR / SERVO / SPI / ADC /
> timer / dma / 陀螺仪 / 串口）存在独立的 `0x08002808–0x08003FFF` 区，由链接脚本预留位置但**不在 hex 里**。
> 直接刷这个 hex，飞控会报 `###WARNING: NO CUSTOM DEFAULTS FOUND###`，板级映射全部缺失。
>
> 所以刷机要用**整片 512 KB 镜像**：把 hex 的固件段 + 从旧备份取来的 custom defaults 与参数区拼在一起。
> 本仓库的 `AK700/firmware/AK700_firmware_4.7.0_20261119.hex` 已经补齐 custom defaults，可直接用。

## 一致性验证

4.7.0 刷入后，在 DFU 模式下逐处读回比对：

| 地址 | 内容 | 结果 |
| --- | --- | --- |
| `0x08000000` | 向量表：SP=`0x20010000`、Reset=`0x08067261` | 逐字节一致 |
| `0x08002808` | `## Rotorflight Custom Defaults` 标记 | 一致，板级映射生效 |
| `0x08008000` | 代码段首 `08 4A 03 46` | 一致 |
| `0x0807F9CB` | 代码段末（12-12 在飞版），之后全 `FF` | 一致 |

> ⚠️ **不要相信 `dfu-util` 的返回码。** 2026-11-19 出现过三段写入全部报 `EXIT=0` /
> `File downloaded successfully`、实际 flash 一个字节都没写进去的情况（起因：把 `.hex` 直接喂给 `-D`，
> dfu-util 不支持 Intel HEX，地址算到 `0x08151493` 越界，设备进入 `firmware is corrupt` 状态后
> 后续写入静默失效）。**每次写完必须 `-U` 读回比对。** 详见 [AGENTS.md](AGENTS.md) 的
> 「Local Build and Flash Safety」与 [AK700/UPGRADE-4.7.0.md](AK700/UPGRADE-4.7.0.md)。

Flash 占用（480 KB 代码区 `0x08008000–0x0807FFFF` = 491 520 B）：

| 构建 | 占用 | 余量 |
| --- | --- | --- |
| 4.6.0 + 本地改动（2026-11-10，刷机前在飞） | 490 100 B | 1 420 B |
| 纯上游 4.7.0（未叠加本地修复） | 486 280 B | 5 240 B |
| 4.7.0 + 本地改动（2026-11-19 发版） | 488 516 B | 3 004 B |
| 4.7.0 + 转速拾音链路（2026-11-27） | 489 676 B | 1 844 B |
| 4.7.0 + 拒绝码诊断通道（2026-12-06） | 489 836 B | 1 684 B |
| **4.7.0 + 跟踪器自塌陷修复（2026-12-12，飞机当前）** | **489 932 B** | **1 588 B** |
| 同上，删掉「只写不读」的簿记后重编（仓库当前源码） | 489 684 B | 1 836 B |

> 上游 4.7.0 反而比 4.6.0 小：新增 `fbus_xact` / `crsf_sensors` / `tune_advisor` / `status` 约 5.4 KB，
> 但 #514 关掉 GHOST / PPM / PARALLEL_PWM、#492 关掉 CMS，连带剔掉一批协议栈，净减约 1.6 KB。
> 本地四块修复（定速器 + 救机 + 电池 + 转速拾音）实测占 3 396 B，其中频率链路 1 160 B；
> 12-12 的跟踪器改写净增 256 B，删掉死代码再收回 248 B。
> **余量只有 1.6–1.8 KB，再加功能前先砍东西。**
> RAM 不是瓶颈：DTCM 40 952 / 64 KB（62%），SRAM1 92 192 / 176 KB（51%）。

## 许可

沿用上游 [GPLv3](LICENSE)。Rotorflight 项目：<https://github.com/rotorflight/rotorflight-firmware>
