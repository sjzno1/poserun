"""Single application capability/version source, not a science validation claim."""
VERSION = '2.22.0'
CAPABILITIES = {
    'measurement_revision': 'unscored-2d-v1',
    'subject_selection_mode': 'automatic_primary_runner',
    'subject_tracking_revision': 'primary-continuity-v12',
    'target_selection_supported': False,
    'scoring_validated': False,
    'contact_events_validated': False,
    'report_template': 'camp-two-page-v1',
    'session_logout': 'all_devices',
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
    # 月/年统计与周报分别门控；仅同一活动的正距离、正时长参与配对均配。
    'stats_paired_pace': 'gated-default-off',
    'weekly_paired_pace': 'gated-default-off',
    # 沿用 SHARE_CARD_ENABLED；开启后的来源白名单和日期脱敏不可单独关闭。
    'share_card_privacy': 'allowlist-local-date-only',
    # NUTRITION_ENABLED 内可选展示被排主餐中仍符合偏好的替换项。
    'nutrition_compatible_swaps': 'gated-default-off',
    # 训练完成事件外推 webhook（2.22.0）：WEBHOOK_ENABLED 门控，默认关＝不建投递线程、零网络 I/O。
    # 仅管理员环境配置 WEBHOOK_ENDPOINT＋WEBHOOK_SECRET；端点策略见 running/webhook.py
    # （仅 RFC1918 数字 IP 字面量，http 须 WEBHOOK_ALLOW_LAN=1，http.client 直连不走代理不跟随重定向）。
    'webhook_delivery': 'gated-default-off',
    # owner 模块开关（2.22.0）：ModulePreferences 支持 4 个模块（share_card/export/nutrition/video_library），
    # owner 可独立 opt-out；部署旗标（SHARE_CARD_ENABLED/EXPORT_ENABLED/NUTRITION_ENABLED/VIDEO_LIBRARY_ENABLED）
    # 仍为总开关——旗标关时 owner 开关无效果（零行为变化）。
    'owner_module_switches': 'additive-optout',
    # AI 急停（2.22.0）：POSE_AI_DISABLED 实例级旗标，优先于一切 AI 相关旗标（含 TRAINING_ADVICE_ENABLED）；
    # 急停时入口不渲染＋路由无条件 404，owner 设置不能解除。默认关＝零行为变化。
    'ai_emergency_stop': 'gated-default-off',
    # OpenAPI spec（2.22.0）：OPENAPI_SPEC_ENABLED 门控，默认关＝路由不注册＝真实 404（与任意 404 字节一致）。
    # 产物由 tools/openapi_gen.py 离线生成到 docs/openapi.json（不入 static/，无静态旁路）。
    'openapi_spec': 'gated-default-off',
}
NOTICE = '仅描述二维几何，不输出总分、等级、触地结论或训练诊断。覆盖率不是准确率。'
