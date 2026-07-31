# FEATURE_EXPORT — 查询结果导出模块设计

## 1. 背景与目标

在第二周「智能数据库查询工具」(`w2/db_query`) 的基础上，新增**数据导出**能力，让用户在查完数据后，能以 **CSV / JSON** 两种格式落盘，并支持「执行查询 + 导出」一键完成。

核心练习点覆盖：

| 练习点 | 本模块对应做法 |
|--------|----------------|
| 代码库理解与扩展 | 在已有 `QueryResult` 契约上切入，不破坏查询主流程 |
| AI Agent 任务分解 | 将导出拆成「获取结果 → 格式化 → 写文件」子任务，固化为 Command |
| 工具链整合 | Cursor 快速迭代代码；Claude Code `/query-export` 负责多步自动化 |

## 2. 设计思路

### 2.1 双通道导出

```
┌─────────────────────────────────────────────────────────────┐
│                     触发方式（三层）                          │
│  UI 按钮  │  自然语言 / AI 询问  │  /query-export 命令        │
└───────────┴─────────────────────┴───────────────────────────┘
                              │
              ┌───────────────┴───────────────┐
              ▼                               ▼
   ┌──────────────────┐            ┌──────────────────────┐
   │ 客户端导出        │            │ 服务端一键导出         │
   │ (内存 QueryResult │            │ POST .../query/export │
   │  → Blob 下载)     │            │ 执行 SQL + 返回文件流  │
   └──────────────────┘            └──────────────────────┘
              │                               │
              └───────────┬───────────────────┘
                          ▼
                 CSV (RFC 4180) / JSON (rows[])
```

**为何两套都要？**

- **客户端导出**：查询页已拿到结果，二次请求浪费；交互延迟最低，适合日常 UI。
- **服务端一键导出**：CLI / Agent 无需维护会话状态；「查 + 导」原子化，适合自动化与大结果落盘。

### 2.2 子任务分解（Agent 视角）

复杂任务「导出数据」拆为：

1. **获取查询结果** — 执行校验后的 SELECT，得到 `columns` + `rows`
2. **格式化数据** — `export.to_csv` / `export.to_json`（统一序列化 NULL、日期、嵌套对象）
3. **创建文件** — 生成 `{db}_{timestamp}.{ext}`，写入 `exports/` 或触发浏览器下载
4. **反馈用户** — 报告行数、路径，并询问是否需要另一种格式

该分解与 Claude Code Agent 的「逐步工具调用」模型对齐：每一步可独立失败与重试。

### 2.3 用户交互设计

| 场景 | 行为 |
|------|------|
| Web UI 查询成功 | 结果区展示 `EXPORT CSV` / `EXPORT JSON`；>1 万行弹出确认 |
| AI 助手查完数据 | **主动询问**：「需要将这次查询结果导出为 CSV 或 JSON 文件吗？」 |
| 用户说「导出成 JSON」 | 直接走导出，默认使用最近一次查询的 SQL / 结果 |
| 用户调用 `/query-export ...` | 一键完成 NL→SQL（可选）→ 执行 → 写文件 |
| 未指定格式 | 默认 CSV，并提示可改 JSON |

自然语言触发示例：

- 「把刚才的结果导出成 CSV」
- 「查询本月畅销商品并导出 JSON」
- `/query-export 发帖最多的前 10 位作者 --db blog_small --format json`

## 3. 架构与切入点

### 3.1 后端

| 文件 | 职责 |
|------|------|
| `backend/app/services/export.py` | 纯函数：`to_csv` / `to_json` / `format_export` / `build_export_filename` |
| `backend/app/models/schemas.py` | `ExportQueryInput { sql, format }` |
| `backend/app/api/v1/queries.py` | `POST /{name}/query/export` → 执行查询 + `Response` 文件流 |
| `backend/scripts/query_export.py` | CLI 封装，供 Agent / 本地脚本调用 |

**API 契约：**

```http
POST /api/v1/dbs/{name}/query/export
Content-Type: application/json

{
  "sql": "SELECT id, title FROM posts LIMIT 10",
  "format": "csv"   // 或 "json"
}
```

响应：

- Body：文件内容（UTF-8）
- `Content-Disposition: attachment; filename="blog_small_2026-07-31T03-20-00.csv"`
- `X-Row-Count` / `X-Execution-Time-Ms` / `X-Export-Format` 便于 CLI 打印摘要

安全策略与普通查询一致：仅 SELECT、自动 LIMIT、sqlglot 校验。

### 3.2 前端

| 文件 | 职责 |
|------|------|
| `frontend/src/utils/exportResults.ts` | 客户端格式化 + Blob 下载（从 `Home.tsx` 抽出，可复用） |
| `frontend/src/services/api.ts` | `exportQueryFromServer()` — 可选的服务端一键导出 |
| `frontend/src/pages/Home.tsx` | 结果区按钮调用 `handleExport('csv' \| 'json')` |

### 3.3 自动化（Claude Code / Cursor Command）

| 文件 | 职责 |
|------|------|
| `.claude/commands/query-export.md` | Claude Code 斜杠命令 |
| `.cursor/commands/query-export.md` | Cursor 斜杠命令（同逻辑） |
| `.claude/skills/pg-data/SKILL.md` | 查询返回后强制询问是否导出 |

Command 优先走 API CLI；API 不可用时回退 `psql`（本地示例库）。

## 4. 数据格式约定

### CSV

- Header = 列名顺序（与 `QueryResult.columns` 一致）
- NULL → 空字符串
- 含逗号 / 引号 / 换行的字段按 RFC 4180 双引号转义
- 嵌套对象 / 数组 → `json.dumps` 后写入单元格

### JSON

- 顶层为**行对象数组**（与前端原先行为一致，便于表格工具消费）
- Pretty-print（2 空格），`ensure_ascii=False`
- `datetime` → ISO 8601 字符串

### 文件命名

```
{safe_database_name}_{UTC_timestamp}.{csv|json}
```

示例：`blog_small_2026-07-31T03-20-00.csv`

## 5. Cursor vs Claude Code 分工

```
┌────────────────────┐         ┌─────────────────────────┐
│ Cursor             │         │ Claude Code             │
│ · 快速读懂代码库     │         │ · /query-export 多步编排 │
│ · 实现 export 服务   │  互补   │ · 分解子任务并重试        │
│ · 重构 Home / 测例   │◄──────►│ · 结合 pg-data skill     │
│ · UI 交互打磨        │         │ · 一键查+导落盘          │
└────────────────────┘         └─────────────────────────┘
              │                           │
              └───────────┬───────────────┘
                          ▼
                 w2/db_query 同一套 API / CLI
```

原则：

- **改代码、补测试、做 UI** → 优先 Cursor Agent
- **重复性运维式流程（查一批数据并导出）** → 优先 Claude/Cursor Command
- 两边共享同一后端契约，避免两套导出逻辑漂移

## 6. 使用方式速查

### Web UI

1. 启动后端 / 前端
2. 选库 → 执行 SQL 或自然语言生成 SQL
3. 在 RESULTS 卡片点击 **EXPORT CSV** 或 **EXPORT JSON**

### CLI

```bash
# 需后端已运行
python w2/db_query/backend/scripts/query_export.py \
  --db blog_small \
  --sql "SELECT id, title FROM posts LIMIT 10" \
  --format csv \
  --output-dir w2/db_query/exports
```

### 斜杠命令

```text
/query-export 查询 blog 发帖最多的前 10 位作者 --format json
```

## 7. 测试要点

- [ ] `to_csv`：逗号、引号、换行、NULL、嵌套 JSON 字段
- [ ] `to_json`：中文、日期序列化、空数组
- [ ] `POST .../query/export`：成功下载、404 库不存在、非法 SQL → 400
- [ ] 前端：无数据提示、大结果 Modal、文件名含库名
- [ ] CLI：API 不可达时给出启动后端提示

## 8. 已知限制与后续

| 限制 | 说明 |
|------|------|
| 默认 LIMIT 1000 | 与查询引擎一致；超大数据需显式提高 LIMIT 或后续做流式导出 |
| 无 XLSX | 当前仅 CSV/JSON；Excel 可作为后续格式扩展点（在 `ExportFormat` 枚举加成员即可） |
| 客户端内存 | 浏览器 Blob 受内存限制；超大集建议走服务端/CLI |

## 9. 变更文件清单

- 新增：`backend/app/services/export.py`
- 新增：`backend/scripts/query_export.py`
- 新增：`backend/tests/unit/test_export.py`
- 新增：`frontend/src/utils/exportResults.ts`
- 新增：`.claude/commands/query-export.md`
- 新增：`.cursor/commands/query-export.md`
- 修改：`backend/app/api/v1/queries.py`（export 端点）
- 修改：`backend/app/models/schemas.py`（`ExportQueryInput`）
- 修改：`frontend/src/pages/Home.tsx`（复用 utils）
- 修改：`frontend/src/services/api.ts`（服务端导出 helper）
- 修改：`.claude/skills/pg-data/SKILL.md`（查询后询问导出）
- 新增：本文件 `FEATURE_EXPORT.md`
