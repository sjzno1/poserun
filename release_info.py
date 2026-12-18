"""Single application capability/version source, not a science validation claim."""
VERSION = '2.33.0'
# 内容源：r73 训练阈值录入引导——/activity-zones 增「本人近期分布」描述性统计块（生产
# zone_thresholds 实测 0 行，区间分析与教练规则整体空转，根因是用户没有填数依据）；同时修掉
# 配速单位口径缺陷：逐点配速/阈值边界为 min/km，而 znFmtValue 与 fcTickLabel 少乘 60（生产
# 真实数据实证：活动 95 的 7.5~156 min/km 线上显示成 0′08″~2′37″/km）。
# 能力面与 2.32.3 逐条一致，零新增旗标、零 schema 变更（引导块复用既有活动列表端点）。
SOURCE_COMMIT = '2753b9b'
CAPABILITIES = {
    # 本表＝发行声明（设计口径：默认值与门控设计），不是现网运行态。旗标在部署环境里
    # 打开后，这里的 'gated-default-off' 不会自动改口——历史上判现网只能 docker inspect
    # env 差集。r46 起 /api/health 另出只读 `flags` 视图逐项给 effective（推导见
    # running/flag_truth.py：扫源码开关读取点＋本块注释，禁止另抄清单）。
    # 注释约定：每个 'gated-*' 项的紧邻注释须先写出它的门（env 名，或 NAME=取值 形态的
    # 取值门），tests/running/test_flag_truth.py 据此断言「声明能解析到真实开关」。
    'measurement_revision': 'unscored-2d-v1',
    'subject_selection_mode': 'automatic_primary_runner',
    'subject_tracking_revision': 'primary-continuity-v12',
    'target_selection_supported': False,
    'scoring_validated': False,
    'contact_events_validated': False,
    'report_template': 'camp-two-page-v1',
    'session_logout': 'all_devices',
    # 以下三项是发行声明（无独立运行态字段）：各另有同名 env 门 GARMIN_ZIP_IMPORT_ENABLED／
    # VIDEO_LIBRARY_ENABLED／NUTRITION_ENABLED，现网到底开没开看 /api/health 的 flags.effective。
    'garmin_zip_import': True,
    'video_library': True,
    'nutrition': True,
    'weekly_professional_ui': True,
    # ④脱敏图片分享卡：SHARE_CARD_ENABLED 门控，默认关（关＝入口不渲染＋路由404，零行为变化）。
    'share_card': 'gated-default-off',
    # 主跑者锁定门救助：POSERUN_PRIMARY_GATE=persistent 旗标门控（默认 conservative 逐字节不变；
    # 未验证启发式，GT 标定支持前不作为默认）。
    'primary_gate_persistent': 'gated-default-off',
    # 离线 n→s 影子比较 harness（tools/form_ab_shadow：双模式＋单人无歧义一致性＋真值 oracle，零运行时路径影响）。
    'form_ab_shadow': 'offline-harness',
    # 细分跑步类型：activities.subtype 可空列（schema v14 additive；FIT sub_sport 显式映射 treadmill/street/trail/track/indoor_running，
    # 未知/缺失为 null，不回填、不推断，owner 隔离；无新运行时旗标，纯增量，默认零行为变化）。
    'running_subtype': 'additive-v14',
    # 三连切片A：佳明 API FIT 下载（GARMIN_API_FIT_ENABLED 门控，默认关＝端点404＋零行为变化；
    # 经既有 live adapter 下载活动 FIT 喂入导入管线，预算/冷却走 per-user 账本；端点待真实 key 实测）。
    'garmin_api_fit': 'gated-default-off',
    # 三连切片B：subtype 历史回填＋列表筛选（SUBTYPE_BACKFILL_ENABLED 门控，默认关＝端点404＋UI隐藏＋
    # 列表API忽略参数，零行为变化；只填 subtype IS NULL 且带 garmin_activity_id 行，不覆盖、不推断）。
    'subtype_backfill': 'gated-default-off',
    # 三连切片C fix：健康分片（GARMIN_HEALTH_SHARDS_ENABLED 门控，默认关＝读/拉取端点404＋UI卡片隐藏，
    # 零行为变化；schema v15 additive 新表 health_shards；睡眠/压力/Body Battery/HRV 按指标分服务
    # 端点——契约以官方 garmin/connect-personal-api-python 源码为准，2026-11-27 web 核验＋实连探针实测）。
    'health_shards': 'gated-default-off',
    # 训练建议『为什么这么练』解释层（2.18.0）：advice_explain 纯确定性模块（trigger 原样引用
    # evidence＋reading 模板句＋refs）＋/training-advice 响应 additive 扩展（why/recovery_context/
    # explanation_version）＋UI 可展开『为什么这么练』。无新外部调用、无新存储、无新旗标——
    # 复用 TRAINING_ADVICE_ENABLED（关＝端点 404，零行为变化不变）；recovery_context 经既有
    # store 读接口取本人 health_shards 近 7 天，无数据字段 null＋UI『暂无』，不推断。
    'advice_explain': 'additive-no-new-flag',
    # 字段级静态加密（2.20.0）：journal.private_notes 在 SQLite 静态数据中加密存储。
    # FIELD_ENCRYPTION_ENABLED 门控，默认关＝不加解密、不改写库、零行为变化；
    # 密文自识别前缀 enc:v1:（单一来源 key_vault.ENC_PREFIX），读路径双读兼容历史明文，
    # 不做一次性全库重写迁移。主密钥复用 key_vault Fernet 信封，目录绑定数据库所在持久卷
    # （<data_dir>/field-vault，生产实证 /app/data 为 bind 卷而 /app 随镜像重建）。
    # 修订快照 journal_revisions.prior_json 同规则：写时幂等补加密、本人读时解密。
    # 开启属生产数据变更（历史值此后依赖主密钥），需单独授权＋停机备份。
    'field_encryption': 'gated-default-off',
    # 专业界面呈现层统一（2.20.0）：running/ 全部页面声明值改用三主题令牌（无硬编码色），
    # 新增 --on-accent/--private/--private-soft 三主题齐备；纯呈现层，无新旗标、
    # 无 schema/API/数据口径变化。门禁＝tests/running/test_ui_pro_pages_p4.js 全站声明色扫描。
    'running_ui_tokens': 'presentation-only',
    # 均配（正距离∧正时长的同一活动参与配对）分三门：月/年统计＝STATS_PAIRED_PACE_ENABLED，
    # 周报＝WEEKLY_PAIRED_PACE_ENABLED；两者与「周报本身」（WEEKLY_REPORT_ENABLED）互相独立，
    # 周报开着而均配关着是合法现网态（r46 现网实测即此态）。
    'stats_paired_pace': 'gated-default-off',
    'weekly_paired_pace': 'gated-default-off',
    # 沿用 SHARE_CARD_ENABLED；开启后的来源白名单和日期脱敏不可单独关闭。
    'share_card_privacy': 'allowlist-local-date-only',
    # NUTRITION_COMPATIBLE_SWAPS_ENABLED 门控（在 NUTRITION_ENABLED 之内）：可选展示被排主餐中
    # 仍符合偏好的替换项，默认关＝替换项不出现。
    'nutrition_compatible_swaps': 'gated-default-off',
    # 训练完成事件外推 webhook（2.22.0）：WEBHOOK_ENABLED 门控，默认关＝不建投递线程、零网络 I/O。
    # 仅管理员环境配置 WEBHOOK_ENDPOINT＋WEBHOOK_SECRET；端点策略见 running/webhook.py
    # 2.23.0（r19）：投递同时携带 GitHub 标准头 X-Hub-Signature-256/X-GitHub-Event（与自定义头
    # 同值同算法），可被 GitHub 格式校验下游（含 Hermes webhook 平台 github pin 路由）原生验签路由。
    # （仅 RFC1918 数字 IP 字面量，http 须 WEBHOOK_ALLOW_LAN=1，http.client 直连不走代理不跟随重定向）。
    'webhook_delivery': 'gated-default-off',
    # journal 字段级并发合并（2.23.0，r18）：JOURNAL_FIELD_MERGE_ENABLED 门控，默认关＝不写时间戳、
    # 不发 409、响应键集与旧版逐字节一致（proof 测试）。开时 update/delete 走 base_revision 乐观锁，
    # 冲突 409 带服务器全字段＋逐字段时间戳＋墓碑，前端字段级合并自动重试恰好一次。
    # schema v15→v16 additive（journal.field_stamps_json 列，纯加列不受旗标控制，迁移实测 32/32）。
    'journal_field_merge': 'gated-default-off',
    # 装备字段级并发合并（2.24.0，r20 C.2）：GEAR_FIELD_MERGE_ENABLED 默认关，关态 gear 全部
    # 读路径逐字节零变化（proof 差分 30 步序列）。开态 update/retire 走 base_revision 乐观锁，
    # 冲突 409＋全字段现值＋逐字段时间戳＋退役墓碑。合并引擎与 journal 共用 static/field-merge.js
    # 单一实现源（r21 起路由协议亦收敛于 running/merge_protocol.py）。schema v16→v17 additive。
    'gear_field_merge': 'gated-default-off',
    # 活动字段级并发合并（2.24.0，r21 C.3）：ACTIVITY_FIELD_MERGE_ENABLED 默认关，关态零变化。
    # 开态手工更正走 base_revision 乐观锁——复用既有 activities.revision 与 activity_revisions
    # 版本链（不建第二套锁），逐字段时间戳为 additive 新列；老行退 imported_at 并标 stamp_source=row。
    # schema v17→v18 additive。
    'activity_field_merge': 'gated-default-off',
    # 逐圈数据通路（2.25.0，r22+r23）：LAPS_IMPORT_ENABLED 开时 FIT Lap 消息进 laps 表并在
    # 活动详情渲染圈表；LAP_BACKFILL_ENABLED 开时佳明页可批量补采历史活动圈数（守共享
    # 日预算/冷却，幂等）。两片须同开（backfill 单开会白花下载预算）。关态全部零变化。
    'laps_pipeline': 'gated-default-off',
    # 历史圈数批量补采：LAP_BACKFILL_ENABLED 门控（与 LAPS_IMPORT_ENABLED 须同开，见上；
    # 守共享日预算/冷却，幂等）。关态＝佳明页无补采入口＋端点 404，零行为变化。
    'lap_backfill': 'gated-default-off',
    # 圈数补采候选扩围（2.26.0，r24）：同一 LAP_BACKFILL_ENABLED 门内，候选白名单由
    # source='garmin_api' 扩到 legacy source='api'（探针实证那 86 条历史行同属佳明 API 通路），
    # 仍要求带 garmin_activity_id、未软删、当前零圈；demo/zip/fit 等来源继续排除。无新旗标、
    # 无 schema 变化，关态零行为变化（候选函数只在门内被调用）。
    'lap_backfill_legacy_scope': 'additive-no-new-flag',
    # 海拔回填（2.26.0，r25）：elevation_gain_m 只取设备记账 total_ascent
    # （session.total_ascent → Σlap.total_ascent → NULL），绝不逐点差分；写入仅在
    # LAP_BACKFILL_ENABLED 门内（批量补采／单条 fit-download／自动同步 flags 三条通路），
    # 且只补现值 IS NULL 的行（幂等、不覆盖既有）。共享解析层 want_elevation 默认 False＝
    # 连键都不出现，GPX 既有海拔算法不受影响。无新旗标、无 schema 迁移（v18 不变）。
    'elevation_backfill': 'additive-no-new-flag',
    # owner 模块开关（2.22.0）：ModulePreferences 支持 4 个模块（share_card/export/nutrition/video_library），
    # owner 可独立 opt-out；部署旗标（SHARE_CARD_ENABLED/EXPORT_ENABLED/NUTRITION_ENABLED/VIDEO_LIBRARY_ENABLED）
    # 仍为总开关——旗标关时 owner 开关无效果（零行为变化）。
    'owner_module_switches': 'additive-optout',  # 含区间、轨迹与训练计划草案
    # AI 急停（2.22.0）：POSE_AI_DISABLED 实例级旗标，优先于一切 AI 相关旗标（含 TRAINING_ADVICE_ENABLED）；
    # 急停时入口不渲染＋路由无条件 404，owner 设置不能解除。默认关＝零行为变化。
    'ai_emergency_stop': 'gated-default-off',
    # OpenAPI spec（2.22.0）：OPENAPI_SPEC_ENABLED 门控，默认关＝路由不注册＝真实 404（与任意 404 字节一致）。
    # 产物由 tools/openapi_gen.py 离线生成到 docs/openapi.json（不入 static/，无静态旁路）。
    'openapi_spec': 'gated-default-off',
    # 逐圈「无位移圈」治理（2.27.0，r27）：LAP_HYGIENE_ENABLED 门控，默认关＝详情响应无
    # lap_hygiene 键、UI 零新增节点（关态逐字节零变化）。开态只多一个 lap_hygiene 键
    # （counts/stationary_duration_s/stationary_distance_m/thresholds），laps 数组每行
    # 键集与数值不变。连续 stationary 圈前端折叠为 details 行（textContent，禁 innerHTML），
    # short 圈配速追加「可疑」；阈值默认 20m/200m，config 可覆盖。纯判据层，零库改动。
    'lap_hygiene': 'gated-default-off',
    # r30 页面 owner 提示 cookie 加固（2.27.1）：PAGE_PREF_OWNER_HINT_ENABLED 门控，
    # 默认关＝不注册 before/after_request 钩子，/api/* 全链路零 Set-Cookie（关态响应头
    # 与基线逐字节一致，byte_diff_headers 15/15 MATCH 实证）。开态 cookie 值改不透明
    # HMAC 句柄（不可解出 uid）、secure=True 恒定、max_age=30天、httponly+samesite=Strict。
    'page_pref_owner_hint': 'gated-default-off',
    # r31 未启用模块免发必然 404 的可选端点请求（2.28.0）：前端复用 dashboard 既有能力键
    # （load/training_advice/video_library/nutrition_enabled）＋新增 additive 键
    # health_shards_enabled（仅 GARMIN_HEALTH_SHARDS_ENABLED 开才追加，关态响应逐字节不变），
    # 未启用模块（env 旗标关或 owner 关闭）不再发 /load /training-advice /videos /nutrition
    # /health-shards 请求（console 404 噪声消除）；启用后请求照常发出、功能照常可用。
    # 服务端响应逻辑零改动（未启用仍 404，既有契约不变）；无新旗标、无新端点。
    'optional_module_request_gate': 'presentation-only',
    # r37：按个人阈值解释相邻完整周跑量增幅；既有 COACH_RULES_ENABLED 仅环境值 '1' 开启。
    'coach_focus': 'gated-default-off',
    # r40 容错通道（2.30.0 发版钉键）：CRC 不符 FIT 显式容错重导，仅 ZIP 后台导入任务内生效；
    # env 严格 '1' 门控 FIT_CRC_TOLERANT_IMPORT_ENABLED，默认关＝基线严格拒绝口径逐字不变
    # （四关判据见 running/garmin_zip_import.py）。与其他门控键不同，/api/health 的该值随旗标
    # 运行时呈 enabled／gated-default-off（app.py health_check）；关态输出与本静态值逐字节一致。
    'fit_crc_tolerant': 'gated-default-off',
    # r42c 训练建议采纳/忽略/撤销（2.31.0 发版钉键）：TRAINING_ADVICE_ACK_ENABLED 门控，默认关＝
    # ack 端点不注册（方法失配 405 基线面）＋建议响应键集逐字节不变＋页面零渲染＋advice_ack 零写入。
    # schema v18→v19 additive 新表 advice_ack（升级无条件、与旗标解耦，不回填老行）。
    # coach 运行时呈现（268b071）复用既有静态键 coach_focus，动态呈现于 /api/health，无新键。
    'advice_ack': 'gated-default-off',
    # 复用 WEBHOOK_ENABLED，关态无投递统计，无新开关。
    'webhook_observability': 'additive-no-new-flag',
    # v20 无条件建表；台账读写由 running/garmin_routes.py 的私有开关控制，默认关，不公开运行态。
    'garmin_sync_ledger': 'additive-v20',
}
NOTICE = '仅描述二维几何，不输出总分、等级、触地结论或训练诊断。覆盖率不是准确率。'
