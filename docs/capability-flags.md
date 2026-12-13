# 能力面口径：`capabilities`（设计）与 `flags`（运行态）

`GET /api/health` 回答两个不同的问题，别再混用：

| 字段 | 语义 | 会不会随部署变化 |
| --- | --- | --- |
| `capabilities` | **发行声明**：这个版本设计了什么、默认关不关（`release_info.CAPABILITIES`） | 否（仅 `coach_focus`／`fit_crc_tolerant` 两项历史上已做运行时改口） |
| `flags` | **本实例运行态**：这台机器上每个能力现在到底开没开 | 是，随部署环境的开关变化 |

判「现网到底开着什么」一律读 `flags`，不要拿 `capabilities` 的 `gated-default-off` 当结论——
旗标在部署环境里打开后，声明值照旧写默认关（历史上这层只能靠容器 env 差集得知）。

## `flags` 结构

```
flags
├── model                 两层的口径说明（声明 vs 运行态）
├── summary               capabilities 计数、declared_gated、gated_effective_on/off、
│                         distorted、switches/switches_on、unresolved_gated、unclassified_values
├── mismatch              声明为门控默认关、运行态实开的能力（含表上已改口的项）
├── distorted             其中「表上也没改口」的项——真正自述与现网不符的能力
├── by_capability.<cap>
│   ├── declared          release_info 里的静态声明值
│   ├── presented         仅当 `capabilities` 表上的现值与声明不同才出现（动态改口项）
│   ├── effective         on / off / not-applicable（该能力在此实例上的实际状态）
│   ├── source            env / code-constant / no-switch / offline-tool /
│   │                     declaration-label / unresolved
│   ├── env               该能力的门（环境变量的**名字**，恒 0 或 1 个）
│   ├── related_env       同名/相邻的其它门（仅供判断牵连，不参与 effective 计算）
│   ├── polarity          disable-when-on：急停/关停类反向旗标
│   └── on_value          取值门的开启取值（如 POSERUN_PRIMARY_GATE=persistent）
└── by_env.<NAME>
    ├── effective         on / off（本进程实际生效值，优先取 app.config，回落 env）；
    │                     取值门固定 not-applicable——值开关本身没有开/关语义
    ├── polarity          enable-when-set / disable-when-on / value-switch
    ├── default_on        代码里默认即为真（如 FIELD_ENCRYPTION_USE_KEYRING 默认 '1'）；
    │                     value-switch 项不带此键
    ├── values            仅 value-switch：源码里的取值域（如 conservative / persistent），
    │                     是本仓库代码常量，不是 env 现值
    └── owners            哪些能力声明骑在这个门上
```

**红线**：`flags` 只输出布尔与变量名。任何非开关环境变量的值（密钥、口令、URL、路径）
一律不出现，凭证类名字也不进清单——这条由 `tests/running/test_flag_truth.py` 用金丝雀值守住。

## 映射从哪里来（为什么不是第二份清单）

`running/flag_truth.py` 只用两处代码作输入：

1. **开关清单**：AST 扫描产品源码（`*.py`、`running/*.py`、`calibration/*.py`）里所有
   `os.environ` 读取点，只有被当作判定用的（与 `'1'` 比较，或默认值落在某个成员取值域内）
   才算开关；从不参与比较的配置项不入清单。
2. **能力↔开关**：`release_info.CAPABILITIES` 声明块及每项的紧邻注释。注释里写出的变量名
   必须在 1 的清单里命中，否则该项判 `unresolved`（门控项即红）。

解析优先级：能力名词集⊆变量名词集的唯一命中 → 多命中时与注释候选取交集、再取额外词最少者 →
注释里第一个命中的变量名 → 落空即 `unresolved`。

因此**新增门控能力时**：在 `release_info.py` 给该项写紧邻注释，第一句点名它的 env
（取值门写成 `NAME=取值`）。忘写或改名后没跟上，`test_flag_truth.py` 会红，而不是悄悄失真。

**健壮性（r48）**：扫描面只认真源码——`._*`（macOS AppleDouble 资源叉）、`__MACOSX/`、
`.DS_Store` 一律跳过；真读不出来的文件（非 UTF-8／IO 错）按「该文件的开关不存在」处理，
对应能力落 `unresolved`＝unknown。只读健康面不许因一个杂散文件返回 500（r47 票 A 在镜像里
就是被基底遗留的 284 个 `._*` 打穿的）——这条由 `test_flag_truth.py` 的 `*_survives_*` 用例守住，
含把扫描根换成垃圾目录后仍断言真实端点 200 的那条。

## 反向旗标

`POSE_AI_DISABLED` 这类「置 1＝关停」的开关不满足「env=1 即开」的正向映射：
`by_env` 标 `polarity: disable-when-on`，`by_capability.ai_emergency_stop.effective` 按
**功能语义**给（急停处于作用态＝on），读的人必须结合 `polarity` 判断，不得当成「AI 已开启」。

## 端点与文档位置

- 生产入口 `app.py: health_check()` 输出 `flags`；`running/preview.py` 的 P1 预览态健康
  端点不含此层（预览无部署开关语境）。
- OpenAPI 里 `GET /api/health` 的 200 描述由 `tools/openapi_gen.py` 的 `RESPONSE_NOTES`
  生成，落 `docs/openapi.json`；改了本契约要重跑 `python tools/openapi_gen.py`。
- 零行为边界：本片只加只读视图，不改任何开关默认值、不新增业务旗标、不动
  `VERSION`/`SCHEMA_VERSION`/`CAPABILITIES` 键集；`capabilities` 对象字节仍与
  `tests/running/proof_flags_off_zero_behavior.py` 的 2.31.0 钉值一致。
