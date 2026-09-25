# 工具描述约定（capability 的模型侧契约）

- 日期：2026-09-22
- 状态：约定生效中
- 适用范围：所有 `@kg.tool` 装饰的函数（demo/ 与未来的框架 contrib）

工具的 docstring 是 LLM 选择和使用工具的**唯一依据**——它是给模型读的 API 文档，
不是给人读的注释。本约定规定 docstring 的段落结构。

## 1. 关键机制：只有第一段进 schema

`kitegen.tool._build_description` 只取 docstring 的**第一段落**（`\n\n` 之前）作为
发给 LLM 的 `description`。后续段落目前不进 OpenAI/Anthropic schema。

由此得出硬规则：

- **第一段必须自包含**：做什么 + 何时用，压进第一段。模型看不到的提示等于没写。
- **后续段落**给人读，也预留给 capability catalog（Step 3，`capability_catalog()`）
  渲染使用——写边界、代价、例子。

## 2. 三段式结构

```python
@kg.tool
def compute_signal(symbol: str, risk_mode: str | None = None) -> str:
    """Compute a composite technical signal for a stock.      ← 第一段：做什么+何时用
    Use whenever giving short-term trading advice.

    第二段（可选）：边界与代价——和哪些工具重叠、各自分工、
    什么时候【不要】用、外部依赖是否慢/可能失败。

    第三段（可选）：歧义触发词的中英文例子。                ← record_position 是范本
    """
```

## 3. 各段落要求

| 段落 | 内容 | 模型可见 |
|---|---|---|
| 第一段 | 做什么（一句话）+ 何时用（一句话）。触发词要具体（"止损/stop loss"） | ✅（唯一） |
| 第二段 | 边界：和相近工具的分工（谁粗谁细、谁快谁慢）；不要用它的场景 | ❌（预留给 catalog） |
| 第三段 | 中英文触发例子，尤其是中文口语表达 | ❌（预留给 catalog） |

反面模式：

- 第一段只有 "Get the user's current position" 而触发条件写在第二段
  ——模型永远看不到触发条件
- 例子写了很多但都在第二段之后——同上

## 4. 2026-09-22 审计结果（11 个工具）

| 工具 | 现状 | 处置 |
|---|---|---|
| `record_position` | 结构完整（触发词+中英例子），**但触发词和例子都在第二段起，模型实际只看到第一句** | 已在本次补第二段边界说明；第一段是否压缩进触发词，待 Step 3/4 统一决策（改第一段 = 改模型可见面） |
| `compute_signal` | 优秀：做什么、何时用、原理、输出都有 | 不动 |
| `calculate_position_size` | 优秀：公式+参数说明 | 不动 |
| `set_stop_loss` / `set_take_profit` / `remove_position` | 有触发词和例子 | 不动 |
| `get_my_position` | 有 when-to-use | 不动 |
| `lookup_stock` | ⚠️ 没说返回什么、不返回什么 | ✅ 已补第二段（与 fundamentals/technicals 的分工） |
| `get_fundamentals` | ⚠️ 没说外部依赖慢、A股/港股覆盖不全 | ✅ 已补第二段 |
| `get_technical_summary` | ⚠️ 只有一句话，与 `compute_signal` 边界不清（最大缺口） | ✅ 已补第二段（原始指标 vs 综合判决的分工） |
| `list_my_positions` | ⚠️ 与 `get_my_position` 分工未说明 | ✅ 已补第二段 |

## 5. 与元数据的关系

描述约定管"模型怎么理解工具"；`domain` / `cost` / `side_effect` 元数据（Step 1，
`src/kitegen/tool.py`）管"框架怎么组织工具"。两者互补：

- 元数据不进 LLM schema（保持模型可见面稳定）
- catalog 渲染时把元数据标记和第二段边界说明一起呈现给 plan 节点
