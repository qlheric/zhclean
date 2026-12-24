# zhclean · 中文脏数据净化器（v2.0 企业级严监管数据治理版）

给你的团队与 AI Agent 一套**纯离线、可审计、可回滚**的中文脏数据治理基础设施：

- **v1 全兼容核心**：`normalize`（8 类规范化 + 置信度）、`dedupe`（自适应分组去重）、`audit`（dry-run 报告 + checksum 备份应用）、`table`（CSV 整表清洗）、`rollback`（SHA-256 防篡改回滚）
- **v2.0 严监管数据治理升级**：
  - **零字典自动字段画像（`zhclean profile`）**：基于空值率、唯一率、正则/校验命中率、值域分布与长度香农熵自动推断 **8 类基础字段** + **4 类严监管扩展字段**（`batch_no` / `dosage` / `sop_version` / `subject_id`），支持 CSV / JSONL / 可选 XLSX，输出可审计推断依据；
  - **三层规则架构 + Layer 1 硬守卫**：内置 `general` / `pharma_gxp` / `finance` 三套 YAML 预设；`strict_compliance` 下固化硬下限——**严禁任何配置将自动修改阈值调低于 `0.95`，严监管字段强制 `flag_only` 绝不自动篡改，违反直接 `exit 2`**；
  - **跨列逻辑一致性检查**：支持 YAML 显式声明 + 零配置启发式自动发现（日期先后倒挂、同主键关键字段冲突）；
  - **单文件零外链离线交互报告（`zhclean report --html`）& 本地演示台（`zhclean serve`）**：内置 100% 合成脱敏药企临床/批记录脏数据样例，含自动画像、三色差异筛选、跨列冲突与 SHA-256 回滚验真步骤；
  - **标准审计回执（`--emit-receipt`）& 标准 stdio MCP Server（`zhclean mcp`）**：导出 `DataQualityReceipt v1.0` JSON（含输入/输出字节级 SHA-256 与三色计数），暴露只读 MCP 工具 `profile` / `audit_dry_run`。

- **一贯口径**：宁可漏改，绝不改坏——已规范的值原样返回、置信度 **0.95**；**没把握**的原样返回、置信度 **0.1**；严监管字段**绝不自动篡改**。

## 安装

在仓库根目录二选一（一条命令）：

```bash
uv tool install .          # 推荐：装成全局命令 zhclean
uv sync --extra xlsx       # 本地开发并启用 Excel (.xlsx) 读写支持（openpyxl）
pip install -e .           # 或：装进当前 Python 环境
pip install -e ".[xlsx]"   # 或：pip 方式一并启用 .xlsx 支持
```

> 不想安装也行：仓库里直接用 `uv run --project . zhclean --help`。

## 30 秒离线演示指南（v2.0 开箱即用）

无需联网、无需准备数据、不改动任何原文件，三条命令即可体验完整企业级严监管治理闭环：

```bash
# 1. 一键生成单文件零外链离线交互式审计报告 + DataQualityReceipt v1.0 回执（内置 100% 合成脱敏药企样例）
zhclean report --html --demo --out demo-report.html --emit-receipt demo-receipt.json
#    → 直接用浏览器双击打开 demo-report.html，可交互筛选 🟢绿 / 🟡黄 / 🔴红、查看字段画像、跨列冲突与回滚验真步骤

# 2. 对任意 CSV / JSONL / XLSX 跑零字典自动字段画像（纯统计特征驱动，含空值率/唯一率/长度熵/正则命中率）
zhclean profile --input docs/examples/sample.csv

# 3. 可选：启动本地轻量离线演示台（仅监听 127.0.0.1，支持切换预设、上传 CSV/JSONL、实时测试 strict_compliance 拦截）
zhclean serve --port 8765
```

### 体验 Layer 1 `strict_compliance` 硬守卫（能红验证）

```bash
# 试图把 pharma_gxp 的自动修改阈值调低到 0.90 → 直接被 Layer 1 守卫拒绝，退出码为 2
printf "extends: pharma_gxp\nauto_fix_threshold: 0.90\n" > bad-policy.yaml
zhclean report --html --demo --config bad-policy.yaml
# 输出：合规策略错误：违反 Layer 1 strict_compliance 硬下限守卫：auto_fix_threshold=0.9 低于硬下限 0.95（exit 2）
```

### 体验表级治理 + SHA-256 备份回滚验真

```bash
# 带预设与自动画像落盘清洗，同时产出 CSV 双向 SHA-256 备份与 DataQualityReceipt v1.0
zhclean table --input docs/examples/sample.csv --preset general --auto-profile \
  --apply --out sample.cleaned.csv --emit-receipt sample.receipt.json

# 逐字节无损回滚（篡改清洗产物或备份任意 1 字节都会触发 checksum 不匹配而拒绝）
zhclean rollback --cleaned sample.cleaned.csv --backup sample.cleaned.csv.backup.json --out sample.restored.csv
```

### 接入标准 stdio MCP Server（Claude Desktop / Cursor / Antigravity）

```json
{
  "mcpServers": {
    "zhclean": {
      "command": "zhclean",
      "args": ["mcp"]
    }
  }
}
```

也支持 `python -m zhclean.mcp_server` 启动。暴露两个严格只读、无写盘副作用的工具：
- `profile`：零字典自动字段画像（支持 `path` / `content` / `demo: true`）
- `audit_dry_run`：严监管三色干跑审计 + 跨列核验 + `DataQualityReceipt v1.0`（违规 YAML 返回 `isError: true`）

---

## 原有基础工具快速上手（全兼容）

支持八类基础字段：`person`（人名）/ `address`（地址）/ `phone`（电话）/ `company`（公司名）/ `amount`（金额）/ `date`（日期）/ `idcard`（身份证）/ `email`（邮箱）；以及四类严监管扩展字段：`batch_no`（批号）/ `dosage`（剂量）/ `sop_version`（SOP 版本）/ `subject_id`（受试者编号）。

仓库自带两份基础样例：`docs/examples/sample.jsonl`（8 行）、`docs/examples/sample.csv`（8 列 × 3 行）：

```bash
# 1. 规范化：每行追加 normalized 与 confidence（0.95 已规范 / 0.9 结构 / 0.7 推断 / 0.1 无把握原样）
zhclean normalize --input docs/examples/sample.jsonl

# 2. 去重：每行追加 _group 组序号（默认 adaptive 按字段相似度；--plain 为单一 ratio 对照）
zhclean dedupe --input docs/examples/sample.jsonl

# 3. 清洗报告：默认 dry-run 只看不写；加 --apply 写清洗结果 + 带 checksum 的备份；可加 --preset / --emit-receipt
zhclean audit --input docs/examples/sample.jsonl

# 4. 整表清洗：CSV 逐格规范化（列名 == 字段名时自动匹配，未映射列原样保留）
zhclean table --input docs/examples/sample.csv
```

应用与回滚：

```bash
zhclean audit --input rows.jsonl --apply --out clean.jsonl     # 写 clean.jsonl + clean.backup.json
zhclean rollback --cleaned clean.jsonl --backup clean.backup.json --out restored.jsonl
```

- `--apply` 默认拒绝覆盖已有文件（加 `--force` 才覆盖）；`rollback` 遇 checksum 不匹配即拒绝。
- 不写 `--out` 时数据写 stdout、汇总写 stderr，可直接接管道。
- 退出码：`0` 成功 / `1` 运行错（文件、数据、校验问题）/ `2` 参数错或 `strict_compliance` 合规策略违规。

## 三层规则架构与三色裁决口径

| 层级 | 说明 |
|---|---|
| **Layer 1（固化核心守卫）** | 硬编码于 `governance/policy.py`，不可被配置覆写：`strict_compliance=true` 时 `auto_fix_threshold >= 0.95`；四类严监管字段及严格模式受保护字段强制 `flag_only`；禁止继承严格预设后关闭 `strict_compliance`。违规直接 **exit 2**。 |
| **Layer 2（内置预设）** | `general`（通用，0.90）、`pharma_gxp`（药企 GxP，`strict_compliance=true`，0.95，保护严监管字段+身份证+日期，内置批记录/临床跨列规则）、`finance`（金融，`strict_compliance=true`，0.95，保护严监管字段+金额+身份证，内置账户/交易跨列规则）。 |
| **Layer 3（用户 YAML）** | 通过 `--config custom.yaml` 传入，支持 `extends: pharma_gxp \| finance \| general` 覆写字段与跨列规则，加载后强制过 Layer 1 守卫。 |

三色裁决口径（方案 A：宁可人工复核，绝不擅改原值）：
- **🟢 绿（PASS / AUTO_FIX）**：本就规范（0.95），或在非严格模式下满足 `conf >= auto_fix_threshold` 且非受保护列的无损自动修正；
- **🟡 黄（FLAG_ONLY / REVIEW）**：命中严监管 `flag_only` 字段，或置信度低于自动修改阈值（如 `pharma_gxp` 下的 0.9/0.7 建议值）——**原值绝对不动**，仅输出建议值待人工复核；
- **🔴 红（BLOCK）**：无法解析（0.1）、校验闸门失败、必填/严监管字段空值或格式非法，以及跨列逻辑一致性冲突（日期倒挂、同主键关键字段冲突）。

## Benchmark 真实数（M3 定版 · 八类基础规则）

八类 = M1+M2 六类（M1 四类 + M2 金额/日期）+ 第三批两类（身份证/邮箱）。**分两组报**——两组口径不同，混算会误导：

**规范化率**（heldout，规则版）：

| 组 | 人名 | 地址 | 电话 | 公司名 | 金额 | 日期 | 组内合计 |
|---|---|---|---|---|---|---|---|
| M1+M2 六类（对照 M2 定版，逐位复现） | 72.00% | 90.50% | 100.00% | 81.00% | 100.00% | 84.00% | **87.92%**（1055/1200） |

| 组 | 身份证 | 邮箱 | 组内合计 |
|---|---|---|---|
| 新两类（首次定版） | 100.00% | 52.50% | **76.25%**（305/400） |

> **八类总平均 1360/1600 = 85.00% 仅作信息，不与 M1+M2 六类的 87.92% 相比**——分母含「邮箱」这个有已知天花板的字段，两组不可混为一谈。

**去重**（heldout）：recall 100.00% / precision 100.00%（样本小；train 复核 recall 99.90% / precision 99.25%，作真实水平基准）。

## 失败案例公开

- **[docs/failures-m3.md](docs/failures-m3.md)** —— **M3 八类定版**（含新增的身份证 / 邮箱）。
- [docs/failures-m2.md](docs/failures-m2.md) —— M2 六类定版（金额 / 日期）。
- [docs/failures-m1.md](docs/failures-m1.md) —— M1 四类字段归因（历史文档，数字仍有效）。

## 已知限制

- **人名缩写缺字不猜**：abbrev 0%——缺掉的字不可恢复，正确行为是原样返回。
- **公司名缩写天花板 2/40**：只有「股份公司」型能无歧义补回，去城市/去后缀型不猜。
- **地址「市/市中区」歧义**：8 条改坏——缺「市」字时无法判断它属于城市还是区名（市中区/市北区/市南区），根因是真实区县表缺失。
- **日期缩写缺年 / 年月不猜**：基础 `rules/date.py` 规范范围为 1970–2026；治理层 `governance` 额外支持 2027–2099 远期合法日期（如药企效期）。
- **邮箱分隔符 / 缩写不猜**：email 的 sep 与 abbrev 为 0%；typo 只修位置可判定的字符。
- **15 位身份证只补 19xx 世纪**：15→18 展开固定补 `19`。
- **dedupe hub 桥接**：两个人的唯一最佳匹配都指向同一条缩写时会被三合一。

## License

[MIT](LICENSE) © 2026 qlheric
