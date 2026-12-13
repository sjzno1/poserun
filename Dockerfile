# poseRun 运行管理面镜像 recipe。
# 发版构建（票A）只把下面 FROM 行整行替换为当次现役生产镜像——BuildKit 不认
# `FROM sha256:<id>`（会去 docker.io 拉取超时），必须用本地 tag——其余 recipe 原样使用。
# r50 起票A不再整份替换本文件，故镜像内 /app/Dockerfile 与真实构建面同源。
FROM poserun-analyzer:recovery-v14-20261112
WORKDIR /app
COPY . /app/

# 镜像卫生（r50）：清掉基底里传承下来的 macOS AppleDouble 资源叉。
# 现役链 2280→2311 每份镜像 /app 内都带同样的 284 个 `._*`（各 163B、头 16 字节
# `00 05 16 07 … Mac OS X`、与真名文件一一对应、`__MACOSX`/`.DS_Store` 均 0），
# 全部来自最早那次 Mac 时代构建上下文被烤进层里；此后每版都是 FROM 现役 + COPY，
# COPY 只能覆盖同名文件、删不掉旧文件，`.dockerignore`（r48 加）也只止增量。
# 这 284 个不是源码而会被 `*.py` 一类的整树扫描命中（175 个是 `._*.py`），r47 正是
# 因此把只读 `/api/health` 打成 500。应用侧容错已修（r48），这里把文件系统面也归零：
# RUN 层走 overlay2 whiteout，容器视图 / docker export / 后续增量构建的可见面都是 0。
# 断言写在同一层里——清洗不干净就让构建直接失败，不把「已清洗」变成口头声明。
RUN set -eu; \
    ad0=$(find / -xdev -name '._*' 2>/dev/null | wc -l); \
    mac0=$(find / -xdev -type d -name '__MACOSX' 2>/dev/null | wc -l); \
    ds0=$(find / -xdev -name '.DS_Store' 2>/dev/null | wc -l); \
    echo "HYGIENE BEFORE apple_double=$ad0 macosx=$mac0 ds_store=$ds0"; \
    find / -xdev -name '._*' -print -delete 2>/dev/null | sed 's/^/DEL /'; \
    find / -xdev -type d -name '__MACOSX' -prune -exec rm -rf {} + 2>/dev/null || true; \
    find / -xdev -name '.DS_Store' -delete 2>/dev/null || true; \
    ad1=$(find / -xdev -name '._*' 2>/dev/null | wc -l); \
    mac1=$(find / -xdev -type d -name '__MACOSX' 2>/dev/null | wc -l); \
    ds1=$(find / -xdev -name '.DS_Store' 2>/dev/null | wc -l); \
    echo "HYGIENE AFTER apple_double=$ad1 macosx=$mac1 ds_store=$ds1"; \
    test "$ad1" -eq 0 && test "$mac1" -eq 0 && test "$ds1" -eq 0
