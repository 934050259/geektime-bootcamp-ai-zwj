---
description: 一键执行数据库查询并导出为 CSV 或 JSON。用法：/query-export <自然语言或SQL> [--db 库名] [--format csv|json]
argument-hint: <query> [--db name] [--format csv|json]
---

# Query & Export（查询 + 导出）

将「生成/执行查询」与「导出结果」合并为一条命令，适合 Cursor Agent 多步骤自动化。

## User Input

```text
$ARGUMENTS
```

## Goal

用户给出自然语言问题或 SQL 后，自动完成：

1. 解析目标数据库与导出格式
2. 生成安全的 SELECT SQL（如需要）
3. 执行查询
4. 将结果写入 CSV 或 JSON 文件
5. 向用户报告文件路径与行数

## Argument Parsing

从 `$ARGUMENTS` 解析：

| 参数 | 默认值 | 说明 |
|------|--------|------|
| 位置参数 / 自然语言 | （必填） | 查询意图，或直接是 SQL |
| `--db <name>` | 根据意图推断 | `blog_small` / `ecommerce_medium` / `saas_crm_large` 或 db_query 中已注册的连接名 |
| `--format <fmt>` | `csv` | `csv` 或 `json` |
| `--output-dir <dir>` | `w2/db_query/exports` | 导出目录 |

若用户未指定数据库且意图模糊，先简短询问再继续。

## Sub-task Decomposition（Agent 任务分解）

严格按以下子任务执行，不要跳步：

### 1. 获取查询意图

- 若输入以 `SELECT` 开头 → 视为 SQL，跳过 NL→SQL
- 否则 → 使用 `pg-data` skill（或 db_query NL2SQL API）生成只读 SELECT

### 2. 校验 SQL 安全

拒绝任何非 SELECT / 含写操作 / 危险函数的语句。默认补 `LIMIT 100`（若无 LIMIT）。

### 3. 执行并导出

**优先路径 A — db_query API 一键导出**（后端已启动时）：

```bash
python w2/db_query/backend/scripts/query_export.py \
  --db <database> \
  --sql "<SQL>" \
  --format <csv|json> \
  --output-dir w2/db_query/exports
```

该脚本调用：

`POST /api/v1/dbs/{name}/query/export` → 服务端执行查询并返回文件流。

**回退路径 B — psql 直连**（API 不可用且目标为本地 PostgreSQL 示例库时）：

```bash
# CSV
PGPASSWORD=postgres psql -h localhost -p 5432 -U postgres -d <database> \
  -c "\copy (<SQL>) TO 'w2/db_query/exports/<file>.csv' WITH CSV HEADER"

# JSON（先查再写文件）
PGPASSWORD=postgres psql -h localhost -p 5432 -U postgres -d <database> \
  -c "<SQL>" --json > w2/db_query/exports/<file>.json
```

### 4. 反馈用户

输出：

```
## Export Complete

- Database: <name>
- Format: <csv|json>
- Rows: <n>
- File: <absolute or repo-relative path>
- SQL:
  ```sql
  <sql>
  ```

需要将这次结果再导出为另一种格式吗？（CSV / JSON）
```

## User Interaction Rules

- 若用户只说「导出」而未指明格式 → 默认 CSV，并告知可改 JSON
- 查询完成后，**主动询问**：
  > 需要将这次查询结果导出为 CSV 或 JSON 文件吗？
- 若用户说「导出 JSON」/「给我 csv」→ 直接走本命令流程，无需再次确认格式以外的细节
- 空结果时说明原因，不写空文件（或写仅含表头的 CSV，并明确告知 0 行）

## Examples

```text
/query-export 查询 blog 里发帖最多的前 10 位作者 --format json
/query-export --db ecommerce_medium --format csv 本月销量最高的 20 个商品
/query-export --db blog_small --format csv SELECT id, title FROM posts LIMIT 5
```

## Notes

- 设计说明见：`w2/db_query/FEATURE_EXPORT.md`
- 前端 UI 同样支持结果区「EXPORT CSV / EXPORT JSON」按钮
- 工具链：Cursor 适合快速改代码；本 Command 适合把多步「查 + 导」固化为可重复触发的自动化
