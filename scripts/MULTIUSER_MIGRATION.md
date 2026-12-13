# poseRun 多用户归属迁移（⑤）— 设计 / 回滚预案 / 生产执行清单

脚本：`scripts/migrate_multiuser_ownership.py`（stdlib-only，AGPL-3.0）
回归测试：`tests/running/test_multiuser_migration.py`（7 例）
分支：`feature/multiuser-migration`（off `release/private-p1`，不提交发布分支、不 push）
副本演练证据：`~/.poserun-workdir/`（chmod 700，本机隔离）

> 生产执行须另行授权。本工具只操作 `--db` 指定的本地文件，绝不联网、绝不接触 NAS/生产。
> 凭证/密钥/用户私密数据不出本机/内网。

---

## 1. 现状与真实缺口（活体核验结论）

对权威仓库 HEAD（f27fe2c，v2.13.0）与生产副本逐表比对：

- running.db `user_version=13`，**18 张表全部含 `user_id INTEGER NOT NULL`**，仓库与生产
  **零 schema 漂移**（表集、列集完全一致）。
- 存储层 `RunningStore` 每个公开方法首参 `uid`，SQL 一律 `WHERE user_id=?`；路由 uid 仅来自
  会话 `g.current_user['id']`，`routes.py` 明确拒绝客户端 `owner/user_id` 参数（135 处 owner 查询）。
- 子表 FK 为 **owner 复合键** `(user_id, activity_id) → activities(user_id, id)`，DB 层强制子表
  继承父表归属；删号级联 `DELETION_ORDER`（先引用侧后被引用侧）在 `foreign_keys=ON` 下安全。
- `journal_list` 在 SQL 层就不取 `private_notes`（分享/导出结构上拿不到私密备注）；`journal`
  详情是唯一返回 `private_notes` 的读路径，且按 uid 过滤。

**因此「补 user_id 列」不是本迁移的工作——归属与隔离在代码/DB 层已成立。** 真实缺口有二：

1. **跨库归属完整性未校验**：running.db 与 auth.db 是两个独立 SQLite 文件，`running.db.user_id`
   软引用 `auth.db.users.id`，**无跨库 FK**。账号若经级联之外的路径消失（手工删 auth 行、历史
   遗留、导入错误），会留下孤儿行（user_id 指向不存在/停用账号），没有任何机制发现或处置。
2. **无持久归属审计轨迹**：无法回答「哪些行归属哪个账号、何时核验过、孤儿如何处置」。

生产现有数据极少且归属已正确：`garmin_connection` 1 行（uid=4）、`sync_state` 1 行（uid=4），
其余 16 表 0 行；auth.db 活跃账号 admin(id=1)、runner(id=4)。uid=4 是有效活跃账号 → **生产迁移是安全 no-op**。

## 2. 设计（additive，绝不 DROP 业务表/列/数据）

四个模式：

| 模式 | 读写 | 作用 |
|---|---|---|
| `audit` | 只读 | 逐表统计行数/distinct user_id/孤儿行；有孤儿 exit 2，干净 exit 0 |
| `migrate` | 写（须 `--allow-mutate`） | 备份 → 孤儿隔离 → 台账 → 复核；干净时零写 no-op |
| `verify` | 只读 | 归属断言（每行 user_id ∈ 活跃账号）＋ schema/完整性断言 |
| `rollback` | 写（须 `--allow-mutate`） | 逻辑回滚（按原样恢复隔离行）或物理回滚（用备份覆盖） |

### 逐表归属规则（18 表统一，隔离边界 A 不可见 B）

- 行 `user_id ∈ 活跃账号集`（auth.db.users.active=1）→ **归属正确，原样保留，绝不改动**。
- 行 `user_id ∉ 活跃账号集`（账号不存在或已停用）→ **孤儿**，保守处置＝隔离（quarantine）：
  - **绝不把孤儿行改挂到另一个账号**（那会跨用户合并数据、破坏隔离）；
  - **绝不静默删除**（保留全量行 JSON 供管理员复核）；
  - 整行移入 `_ownership_quarantine` 台账并从源表移除，使任何账号都看不到它。
- 孤儿按 user_id 分组，沿 `DELETION_ORDER`（与删号级联同序，先引用侧后被引用侧）逐表隔离；
  owner 复合 FK 保证同一孤儿子树 user_id 一致，整组移除不违约。

涉及的 18 表（＝DELETION_ORDER）：gear_activity, gear_default, journal_revisions, laps,
activity_tracks, activity_metrics, saved_routes, zone_thresholds, training_plan,
garmin_import_jobs, video_asset, nutrition_pref, activities, activity_revisions, gear,
journal, garmin_connection, sync_state。

### 台账（additive，应用忽略未知表，空表留存无害）

- `_ownership_migration_run`：每次 run 的 started/finished、mode、schema_version、活跃账号快照、
  孤儿前后计数、隔离/恢复数、status、summary。
- `_ownership_quarantine`：逐行 run_id、table_name、row_pk_json、**row_json（全量行）**、
  original_user_id、reason、quarantined_at、restored_at。逻辑回滚据此逐行还原。

### 幂等 / 备份 / 不改 user_version

- **幂等零写 no-op**：归属已全部正确时不建台账、不写库（审计轨迹存外部证据报告）。对已正确的库
  重复 `migrate` 永不修改文件（演练 A 实测副本 sha256 前后完全一致）。
- **备份**：sqlite 在线 backup API 一致性快照，源以只读 URI 打开（零源库写入），文件名
  `running.db.bak-multiuser-<run_id>`，权限 0600，与 store 自带 `running.db.bak-v<ver>` 命名互不冲突。
  注意：backup API 逐页重建目标文件，备份与源主文件**可能字节不同**（头部 change-counter/空闲页
  布局），但**逻辑数据完全一致**；回滚正确性以「业务数据逐行等价」判定，而非 sha256 字节相等。
- **不改 `PRAGMA user_version`**：应用 `__init__` 每次开库都会把 user_version 重置为
  SCHEMA_VERSION(=13)，擅自 bump 到 14 会被回写。台账与 v13 共存，零行为变化。

## 3. 用法

```bash
PY=.venv/bin/python
TOOL=scripts/migrate_multiuser_ownership.py

# 账号注册表：只读 auth.db（仅取 id/username/role/active，不取密码/TOTP），或外部 JSON
$PY $TOOL audit   --db <copy>/running.db --auth-db <path>/auth.db --report audit.json
$PY $TOOL migrate --db <copy>/running.db --registry-json registry.json --allow-mutate --report migrate.json
$PY $TOOL verify  --db <copy>/running.db --registry-json registry.json --report verify.json

# 逻辑回滚（恢复某 run 隔离的行，按原样回源表）
$PY $TOOL rollback --db <copy>/running.db --registry-json registry.json --allow-mutate --run <run_id>
# 物理回滚（用备份覆盖，完全 undo 含台账；须先停应用）
$PY $TOOL rollback --db <copy>/running.db --allow-mutate --physical --backup <backup_path>
```

`registry.json` 形如 `{"users":[{"id":1,"active":1},{"id":4,"active":1}]}`（active=1 计入活跃集）。
`migrate`/`rollback` 不带 `--allow-mutate` 直接拒绝（SystemExit），防止误写。

## 4. 回滚预案

两条独立回滚路径，演练 B 均验证通过（业务数据逐行还原）：

### 4.1 逻辑回滚（首选，精确、保留台账审计）
1. 适用：迁移后发现误隔离（如某账号其实活跃），需把隔离行恢复回源表。
2. 命令：`rollback --allow-mutate --run <run_id>`。
3. 机制：从 `_ownership_quarantine` 取该 run 未恢复行，按 `DELETION_ORDER` **逆序**（先被引用侧/父，
   后引用侧/子，满足 FK）逐行 `INSERT` 回源表，标记 `restored_at`。
4. 验证：`business_dump(回滚后) == business_dump(迁移前)`（18 表逐行等价）；孤儿 user_id 回到源表；
   `verify` 视注册表而定（若账号仍不活跃，verify 会再次标孤儿——这是预期，需先修正注册表/账号状态）。
5. 演练 B 实测：restored=18=quarantined，business==orig，counts==orig。

### 4.2 物理回滚（完全 undo，含台账）
1. 适用：需把库整体还原到迁移前快照（放弃本次迁移的一切改动）。
2. **前置：停止应用**（避免开库写 user_version 头/并发写）。
3. 命令：`rollback --allow-mutate --physical --backup <run 的备份路径>`。
4. 机制：用备份文件覆盖目标库（shutil.copyfile），chmod 0600。
5. 验证：`matches_backup=True`（db 字节==备份）；`business_dump(回滚后)==迁移前`（逻辑等价）。
   **不要求 sha==原始主文件**（backup API 字节差异属正常）。
6. 演练 B 实测：matches_backup=True，business==orig，counts==orig，backup business==orig。

### 4.3 回滚决策
- 仅误隔离个别行 → 逻辑回滚（保留其余迁移成果与审计）。
- 迁移整体不可接受 → 物理回滚到该 run 备份。
- 备份文件本身是迁移前一致性快照，独立于台账，物理回滚不依赖台账完整性。

## 5. 生产执行清单（留待另行授权，当前一律不执行）

> 下列步骤**仅在用户明确授权生产迁移后**执行。本任务全程零生产写入/重启/迁移。

前置条件（全部满足方可执行）：
- [ ] 用户明确授权对生产 running.db 执行迁移（独立于本次副本演练授权）。
- [ ] 本分支迁移脚本＋回归测试经主控核查、`tests/running` 全绿。
- [ ] 在**新鲜生产副本**上重跑 audit/migrate/verify 通过（生产数据可能已变化）。
- [ ] 确认 auth.db 活跃账号集（只读查询 id/username/role/active），核对预期归属。
- [ ] 停止 poseRun 应用容器（避免并发写与开库头写入），记录停止前容器 Id/Image/State 快照。
- [ ] 新鲜一致性备份生产 running.db（sqlite backup API，0600，独立留存路径）。

执行步骤：
- [ ] `audit --db <生产副本或停应用后的生产库> --auth-db <auth.db>` 确认孤儿计数与预期一致。
- [ ] 若孤儿=0 → no-op，无需写库；记录审计证据即可。
- [ ] 若孤儿>0 → `migrate --allow-mutate`，核对 quarantined==orphan_before、orphan_after==0、备份生成。
- [ ] `verify` 归属断言全过；抽查隔离台账 row_json 完整。
- [ ] 重启应用，live HTTP 200 冒烟；确认账号数据可见性正确、跨账号不可见。
- [ ] 对比容器重启前后 Id/Image（应仅 State 变化），确认未误改镜像/挂载。

回滚就绪：
- [ ] 逻辑回滚命令与 run_id 记录在案；物理回滚备份路径记录在案。
- [ ] 任何异常 → 先物理回滚到备份，再排查。

收尾：
- [ ] 生产执行证据（audit/migrate/verify/冒烟）归档；推送结果卡。
- [ ] 凭证/密钥/私密数据全程不出本机/内网，不推送负一屏。

## 6. 副本演练结论摘要

- **演练 A（示例副本）**：注册表 admin(1)/runner(4) 均活跃；audit/migrate/verify/重跑/verify 全 exit 0；
  migrate=noop、孤儿 0、隔离 0、归属 ok；**副本 sha256 前后完全一致**（真零写幂等）。
  → 生产数据归属已正确，迁移为安全 no-op。
- **演练 B（合成多用户＋孤儿压力副本）**：活跃 1/2＋孤儿 999，18 表全填充含 FK 子树；
  **18 项判据全 True**：孤儿审计 exit2、隔离 18 行、源表孤儿清零、A/B 数据完整且跨用户隔离、
  幂等零写、逻辑回滚 18 行逐行还原、物理回滚业务等价＋matches_backup。
- **回归测试**：`tests/running/test_multiuser_migration.py` 7/7；`tests/running` 全套 443 passed。

详细证据与文件索引见 `~/.poserun-workdir/evidence/REHEARSAL_REPORT.md`。

## 7. 安全边界

- 工具只操作 `--db` 本地文件；audit/verify 只读（mode=ro）；migrate/rollback 须显式 `--allow-mutate`。
- 账号注册表只取 id/username/role/active，**不取密码哈希/TOTP 密钥**；auth.db 含敏感字段，不可整库复制外发。
- 孤儿处置保守（隔离＋全量留存），绝不跨用户改挂、绝不静默删除。
- 生产接触零：本任务仅只读 Docker archive GET 取副本＋只读 exec 查注册表，零容器写入/重启/迁移。
