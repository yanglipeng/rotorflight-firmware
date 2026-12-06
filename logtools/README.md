# logtools/

跨架次复用的分析脚本。**全部纳入 git**——之前只有 4 个在库里，`fc_cli.py` 这种每次飞行都要用的
反而是未跟踪状态，换台机器就没了。

分析产物（CSV/图/报告）不放这里，放 `logs/<日期>_<主题>/`，见 `logs/INDEX.md`。

## 飞控交互

| 脚本 | 用途 |
| --- | --- |
| `fc_cli.py` | **常用**。串口发 CLI 命令并回读：`python logtools/fc_cli.py COM4 "version" "get debug_mode"` |
| `fc_backup.py` | 把整份 `diff all` 存成文件（刷机前后留证） |
| `fc_set.py` | 按顺序发一串 CLI 命令并打印回复 |

## 转速 / 定速器

| 脚本 | 用途 |
| --- | --- |
| `freq_reject.py` | **常用**。按 `debug[5]` 拒绝码归因"两电平跟踪器为什么没上报中点"；自带版本闸门，12-06 之前的日志直接拒收 |
| `freq_debug_check.py` | 用真实日志核对 `freq.c` 两电平跟踪器的行为 |
| `freq_step_cause.py` | 把转速读数台阶对齐到拾音器驱动自己的状态变量 |
| `freq_replay.py` / `freq_replay_real.py` | 把 `freq.c` 的电平逻辑抽出来重放（HEAD vs 补丁版）；合成流 / 真实样本流 |
| `gen_gate_test.py` | 从真实 `freq.c` 生成整链 C harness（门限 + 跟踪器 + EMA），验证毛刺抑制 |
| `freq_deadband.py` | 翻转容差放宽会不会制造死区 / 污染电平模型 |
| `gov_truth.py` | 用陀螺振动线独立测转速，对照拾音器读数 |
| `gov_bias.py` / `gov_rpm_verify.py` / `gov_step_compare.py` | 读数偏差、独立转速复核、各固件版本的读数台阶强度 |
| `gov_plateau.py` | 用实测 rpm 台阶检验两电平跟踪器假说 |
| `gov_noise_math.py` / `gov_noise_proof.py` | "转速抖动是测量伪影"这个说法的严格检验 / 可证伪证明 |
| `gov_hover.py` / `gov_hover_fig.py` | 悬停小信号健康检查与配图 |
| `gov_calib.py` / `gov_profile_check.py` | 从原始 CSV 复核增益；逐 profile 检查增益是否真的换了 |
| `gov_2day.py` / `gov_2day_plot.py` | 两日五架次定速对照表 |
| `gov_ff.py` / `gov_ff_plot.py` | 前馈（F）项分析 |
| `gov_transient.py` / `gov_transient_plot.py` | 大动态（重机动）定速瞬态 |
| `gov_id.py` / `gov_model.py` / `gov_plant.py` | 环路/对象辨识 |
| `gov_stage3.py` … `gov_stage7.py` | 一次辨识流程的第 3–7 步（带约束的增益搜索 + 不确定度敏感性）。按序跑，不是独立工具 |
| `gov_optimize.py` | **常用**。一条命令：黑盒日志 → 实测定速器 + 负载预算 + 增益建议 |
| `gov_plot.py` | 实测 vs 预测的定速误差谱 |

## 震动 / 阶次

| 脚本 | 用途 |
| --- | --- |
| `vib_order_stat.py` | **常用**。逐窗统计转子各阶次的 mean/sd/se，用来公平比较两个架次 |
| `vib_compare.py` | 在匹配的轻度飞行状态下比较陀螺振动 |

## 约定

- 输入一律用 `logs/` 下的 CSV（1 kHz 全字段导出）或原始 `.bbl`；脚本里不要硬编码绝对路径。
- 结论不要只留在 stdout：写进对应的 `logs/<日期>_<主题>/REPORT_*.md`。
- 新增脚本先想清楚是"跨架次复用"还是"一次性"——一次性的放分析目录，别放这里。
