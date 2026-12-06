# LightRAG 构建日志（WP3）

> 用途：WP3 负责人自用的构建记录与原理备忘。所有结论尽量绑定可核验的证据点（源码行 / 实际命令输出 / 数据文件），不写猜测。
> 关联：`01-技术建设分工.md`（WP3）、`server/config/ontology.json`、`server/tools/export_to_lightrag.py`

---

## 0. 一句话总览

LightRAG 把南音资料同时做成 **图谱层 + 向量层 + 关键词层** 三份索引；查询时按模式选一条或多路召回证据，再交给大模型组织成带 `D###` 引用的回答。
- 图谱层：实体 ↔ 关系 ↔ 实体（精准、可沿关系跳转）
- 向量层：文本 → 向量，语义近似召回（兜底字面匹配不到的）
- 关键词层：BM25，字面匹配

---

## 1. 原理

### 1.1 建库（导入）流程

```
documents.jsonl（175 篇：FAQ/曲目/术语/资料）
  │
  ▼
① 分块 chunking        长文档切小段，每块带 chunk_id
  │
  ▼
② 向量化 embedding     每块 → embedding 模型 → 向量；实体/关系描述也向量化
  │
  ▼
③ 实体关系抽取（LLM）  每块 → chat 模型 → (实体1, 关系, 实体2)，并做实体消歧合并
  │                     受 ontology.json 白名单约束：只允许白名单里的实体/关系类型
  ▼
④ 写入存储
   ├─ graph_storage：节点（实体）+ 边（关系，带证据 chunk_id）
   ├─ vdb_chunks / vdb_entities / vdb_relations：三类向量（NanoVectorDB，JSON 文件）
   └─ 关键词索引：每块关键词，用于 BM25
```

> 我们已有 409 条手工三元组（从 CSV 结构化字段导出，见 `triples.csv`），但正文里还藏着隐含关系，由模型在第③步补充抽取。

### 1.2 图谱层

- **节点** = 实体。类型来自 `ontology.json` 白名单：FAQ(Q) / 曲目(S) / 术语(T) / 资料(D) / 类别(N) / 滚门(G) / 管门(M) / 传承人(P) / 曲馆(E) / 乐器(I) / 民俗场景(R) / 唱腔风格(V)。
- **边** = 关系。12 种：引用 / 关联 / 属于 / 属滚门 / 用管门 / 师承 / 代表作 / 任职于 / 使用乐器 / 流传于 / 别名 / 见于。
- **每条边带证据来源（chunk_id）**，这是引用回溯的根基：回答事实 → chunk → `D###` → 原文页码/段落。
- 默认文件存储（NetworkX 内存加载 + JSON 落盘），生产可换 PostgreSQL。

### 1.3 向量层

- 三类向量：`vdb_chunks`（文本块）、`vdb_entities`（实体）、`vdb_relations`（关系）。
- 底层是 LightRAG 自带 `NanoVectorDB`，数据存成 `{embedding_dim, data, matrix}` 的 JSON 容器——**看到 `vdb_*.json` 体积小或键少，先确认是不是索引容器格式，不要误判为"向量没建全"**。
- 查询：问题向量化 → 余弦相似度 → top-k。意思越近分越高。

### 1.4 四种查询模式

| 模式 | 走的路 | 适合 |
|---|---|---|
| naive | 只向量块检索（纯 RAG） | 简单事实题 |
| local | 先向量找相关实体 → 图谱 2 跳局部子图 | 具体实体的关系题 |
| global | 图谱全局汇总（社区/关键词） | 宏观概览题 |
| hybrid | local + global 融合 | 兼顾具体与整体 |
| mix（默认） | naive + local + global + 关键词，四路融合 | 通用，最全但最慢、最耗 token |

WP3 验收：20 个代表问题在四种模式下都能召回正确实体/关系，引用可回溯到 `D###`。

### 1.5 与 Dify 的衔接（后续 WP4/WP5）

```
用户问题 → 选模式(默认 mix) → LightRAG 返回证据(块+实体关系+chunk_id)
→ /retrieval 适配器把 chunk_id 映射回 D### 和原文定位 → Dify 生成带引用回答
```

---

## 2. 本项目落地形态

```
server/data/export/            导出产物（gitignored，可由源 CSV 重生成）
  documents.jsonl              175 篇，喂给 LightRAG 导入
  triples.csv                  409 条手工三元组（可作先验图谱增量灌入）
  manifest.json                统计/错误/警告（错误须为 0）

server/rag_storage/            LightRAG 建库后生成（gitignored）
  graph_chunk_entity_relation.graphml
  vdb_chunks.json / vdb_entities.json / vdb_relations.json
  kv_store.json / full_docs.json …
```

当前数据：90 FAQ + 7 曲目 + 30 术语 + 48 资料 = **175 文档 / 409 三元组**（dev，含 Week1 草稿）；生产闸门只放 `已发布`（目前 0 条），所以先用 dev 库调通。

---

## 3. 环境与配置速查（已核实源码）

> 以下变量名来自 `.venv/Lib/site-packages/lightrag/api/config.py` 的实际读取点，非猜测。

| 环境变量 | 作用 | 默认值 / 备注 |
|---|---|---|
| `WORKING_DIR` | 存储目录 | 默认 `./rag_storage`（DEFAULT_WORKING_DIR，行 395） |
| `LLM_BINDING` | 大模型 provider | 默认 **`ollama`**（行 545），可选 openai/ollama/gemini 等 |
| `LLM_BINDING_HOST` | provider 地址 | ollama 默认 `http://localhost:11434`（行 81） |
| `LLM_MODEL` | 问答/抽取模型 | 默认 `mistral-nemo:latest`（行 745），ollama 下填模型 tag |
| `LLM_BINDING_API_KEY` | provider key | ollama 本地可留空 |
| `EMBEDDING_BINDING` | 向量 provider | 默认 **`ollama`**（行 561） |
| `EMBEDDING_MODEL` | 向量模型 | 默认空，**必须填**（行 748），如 `bge-m3` |
| `EMBEDDING_DIM` | 向量维度 | 默认空，**必须填且与模型一致**（行 751），如 bge-m3 为 1024 |

**关键约束（踩坑提醒）**：
- 只改 `EMBEDDING_MODEL` 不够，必须同步 `EMBEDDING_DIM`，否则向量维度不一致，建库/查询报错。
- 用 `LightRAG.aquery(query, param=QueryParam(...))` 时，`mode` 要通过 `QueryParam` 传，不是直接关键字参数（运行时用 `inspect.signature` 确认）。
- 评测脚本若系统性报错（如每题同类错误），错误率 >10% 应直接停止汇总，不要把错误结果当实验结论。

---

## 4. 进度日志

### 2026-12-06

- [x] 决策：审校卡按"拟定正确"处理、Week1 暂停、工程并行推进（见 `01-技术建设分工.md`）。
- [x] WP3 负责人定为"你"。
- [x] 建立虚拟环境 `haisi-nanyin-agent/.venv`（Python 3.13.16）。
- [x] `pip install lightrag-hku` → **lightrag-hku 1.5.8** 安装成功（含 numpy/pandas/networkx/nano-vectordb 等依赖）。
- [x] 确认本机未装 Docker → 走纯 Python 本地运行，不影响。
- [x] 检测本地模型运行时：
  - GPU ✅ RTX 5060 Laptop 8GB
  - Ollama ❌ 未安装
  - llama.cpp ⚠️ 源码在 `D:\0001\RACE\llama.cpp` 但未编译，无可用 GGUF 权重
- [x] 核实 LightRAG 默认 binding 为 `ollama`，模型/维度变量须自填。
- [ ] **待办：决定模型来源** → 见第 5 节。

---

## 5. 待决策：模型来源

三选一（需你拍板）：

1. **本地 Ollama（推荐，隐私好、零费用、有 GPU）**
   - 装 Ollama → `ollama pull qwen2.5:7b`（或 `:3b` 提速）+ `ollama pull bge-m3`
   - `.env` 只需：`LLM_MODEL=qwen2.5:7b`、`EMBEDDING_MODEL=bge-m3`、`EMBEDDING_DIM=1024`
   - 代价：7B 抽取 175 篇会较慢（分钟级），dev 可接受。

2. **云端 DeepSeek（国内可直连、便宜、快）**
   - `LLM_BINDING=openai`、`LLM_BINDING_HOST=https://api.deepseek.com`、`LLM_MODEL=deepseek-chat`、key
   - Embedding 同家：`EMBEDDING_MODEL=deepseek-embedding`、维度按文档填
   - 代价：需 API key，有微量费用，数据出域。

3. **本地 llama.cpp（现有源码，不推荐先用）**
   - 编译源码 → 跑 `llama-server` → LightRAG 用 `LLM_BINDING=openai` 指向 `http://localhost:8080/v1`
   - 最折腾，等有特殊需求再考虑。

> 决策后：写 `.env` → 起 LightRAG Server → 灌 175 篇建索引 → 跑四种模式 20 题验证 → 产出验收报告。

---

## 6. 命令速查（建好模型后）

```powershell
# 1. 生成 dev 导出物（已有则跳过；--include-draft 含待预审）
.\.venv\Scripts\python.exe server\tools\export_to_lightrag.py --include-draft

# 2. 起服务（读取根目录 .env）
.\.venv\Scripts\python.exe -m lightrag.api.lightrag_server   # 或 lightrag-server

# 3. 验证服务
Invoke-WebRequest http://localhost:9621/health -UseBasicParsing
```

（端口以 LightRAG 实际启动日志为准；本文档会随实测更新。）
