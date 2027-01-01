# 本地 INT8 ONNX 意图路由器 · 四档全链路消融评测报告

> **零泄露评测红线**：全部 3 套 **Hard Hold-out Test 集（共 424 条）** 为独立手写高难度盲测样本，覆盖 `standard_colloquial` / `implicit_no_keyword` / `negation_trap` / `typo_asr_noise` / `multi_turn_ellipsis` / `boundary_ambiguous` 6 大分桶；训练数据经 **字符 3-gram Jaccard (>0.55) + `bge-small-zh-v1.5` 语义余弦 (>0.88)** 双重抗泄露剔除。

## 一、四档演进总表（本机 Windows CPU 零 PyTorch 实测）

| 任务 | 测试量 | 纯规则 Acc / F1 | V1 `bge-small` INT8 | V2 `bge-small` INT8 | **V2 `bge-base` Selective-INT8** | V2-Base 级联覆盖率 / 高置信精准率 | CPU P50 / P95 | 体积 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `charging_copilot` | 156 | 35.9% / 29.7% | 66.7% / 64.6% | 73.1% / 68.1% | **77.6% / 76.2%** | 72.4% / **90.3%** | **64.82 / 71.04 ms** | 146.38 MB |
| `ecommerce_customer` | 145 | 37.2% / 39.4% | 67.6% / 66.5% | 80.0% / 80.1% | **87.6% / 87.5%** | 90.3% / **90.8%** | **62.93 / 69.03 ms** | 146.38 MB |
| `ecommerce_ops` | 123 | 50.4% / 52.7% | 65.0% / 64.6% | 71.5% / 70.7% | **79.7% / 78.6%** | 90.2% / **86.5%** | **63.01 / 68.05 ms** | 146.38 MB |

## 二、分难度分桶准确率对比（纯规则 → V1-Small → V2-Base Selective-INT8）

### `charging_copilot`（校准温度 T=0.7122，Val ECE 0.0909 → 0.0324，量化策略 `selective_matmul_pc_quint8`）
| 难度分桶 | 纯规则 | V1-Small | **V2-Base Sel-INT8** | 总提升 vs 规则 |
| :--- | :---: | :---: | :---: | :---: |
| `boundary_ambiguous` | 21.1% | 57.9% | **79.0%** | +57.9 pp |
| `implicit_no_keyword` | 21.2% | 60.6% | **72.7%** | +51.5 pp |
| `multi_turn_ellipsis` | 22.7% | 63.6% | **68.2%** | +45.4 pp |
| `negation_trap` | 12.5% | 45.8% | **70.8%** | +58.3 pp |
| `standard_colloquial` | 71.0% | 81.6% | **86.8%** | +15.8 pp |
| `typo_asr_noise` | 50.0% | 85.0% | **85.0%** | +35.0 pp |

**典型真实误判案例（Bad Cases，诚实保留）：**
- `[negation_trap]` 「我不是问天气好不好，我是说雷雨天户外配电箱能不能带电测电阻」 → 预测 `route_and_env`（0.692），真实 `kb_troubleshoot`
- `[negation_trap]` 「不用帮我写周报，就想确认下巡检间隔是不是还是半个月一次」 → 预测 `personal_ops`（0.972），真实 `kb_troubleshoot`
- `[multi_turn_ellipsis]` 「[上轮:查完了手头工单] 对了这种高压操作要不要先开工作票」 → 预测 `personal_ops`（0.792），真实 `kb_troubleshoot`
- `[multi_turn_ellipsis]` 「[上轮:比亚迪兆瓦闪充参数] 咱们库里有收录它的数据吗」 → 预测 `multi_domain`（0.725），真实 `kb_troubleshoot`
- `[standard_colloquial]` 「看看我本月的完成率和逾期情况」 → 预测 `admin_analytics`（0.67），真实 `personal_ops`

### `ecommerce_customer`（校准温度 T=0.5616，Val ECE 0.0974 → 0.0204，量化策略 `selective_matmul_pc_quint8`）
| 难度分桶 | 纯规则 | V1-Small | **V2-Base Sel-INT8** | 总提升 vs 规则 |
| :--- | :---: | :---: | :---: | :---: |
| `boundary_ambiguous` | 12.5% | 68.8% | **87.5%** | +75.0 pp |
| `implicit_no_keyword` | 15.6% | 68.8% | **84.4%** | +68.8 pp |
| `multi_turn_ellipsis` | 31.2% | 68.8% | **100.0%** | +68.8 pp |
| `negation_trap` | 17.4% | 47.8% | **73.9%** | +56.5 pp |
| `standard_colloquial` | 80.5% | 80.5% | **100.0%** | +19.5 pp |
| `typo_asr_noise` | 29.4% | 58.8% | **70.6%** | +41.2 pp |

**典型真实误判案例（Bad Cases，诚实保留）：**
- `[implicit_no_keyword]` 「预算一百块出头能拿下你们那个通勤包吗」 → 预测 `knowledge`（0.326），真实 `price`
- `[negation_trap]` 「不是问还有没有货，我就想砍个价买两件」 → 预测 `stock`（0.634），真实 `price`
- `[negation_trap]` 「我不关心几天能送到，先说加上运费一共得掏多少」 → 预测 `logistics`（0.643），真实 `price`
- `[typo_asr_noise]` 「露营椅子便以点行不」 → 预测 `knowledge`（0.941），真实 `price`
- `[negation_trap]` 「我不是想退货，我就问问内胆到底是304还是316的」 → 预测 `knowledge`（0.845），真实 `spec`

### `ecommerce_ops`（校准温度 T=0.5209，Val ECE 0.1201 → 0.0172，量化策略 `selective_matmul_pc_quint8`）
| 难度分桶 | 纯规则 | V1-Small | **V2-Base Sel-INT8** | 总提升 vs 规则 |
| :--- | :---: | :---: | :---: | :---: |
| `boundary_ambiguous` | 37.5% | 68.8% | **68.8%** | +31.2 pp |
| `implicit_no_keyword` | 26.1% | 69.6% | **78.3%** | +52.2 pp |
| `multi_turn_ellipsis` | 64.3% | 71.4% | **85.7%** | +21.4 pp |
| `negation_trap` | 22.2% | 16.7% | **66.7%** | +44.4 pp |
| `standard_colloquial` | 86.1% | 80.6% | **88.9%** | +2.8 pp |
| `typo_asr_noise` | 37.5% | 68.8% | **81.2%** | +43.8 pp |

**典型真实误判案例（Bad Cases，诚实保留）：**
- `[implicit_no_keyword]` 「仓库里还有多少已买但没贴面单发出去的包裹」 → 预测 `stock`（0.992），真实 `orders`
- `[negation_trap]` 「别跟我说单品毛利，先看整店卖出去几单」 → 预测 `overview`（0.515），真实 `orders`
- `[boundary_ambiguous]` 「最近销量是不是有点下滑」 → 预测 `overview`（0.911），真实 `orders`
- `[implicit_no_keyword]` 「大家晒图打分的时候有没有夸我们做工好」 → 预测 `overview`（0.427），真实 `reviews`
- `[typo_asr_noise]` 「最近差平多不多 与情咋样」 → 预测 `overview`（0.555），真实 `reviews`

## 三、工程踩坑与量化修复实录（可直接写入简历）

1. **V1 英文标签名泄漏坑**：Qwen-3B 蒸馏 `negation_trap` 风格时把英文干扰标签写进中文问句（`ecommerce_ops` 检出并清洗 44 条），改用纯中文业务域定义 + 7B 自洽裁判后彻底根除。
2. **7B 自洽裁判误杀复合类坑**：`ecommerce_ops` 的 `multi_hop` 和 `charging_copilot` 的 `multi_domain` 因裁判子串匹配被大幅误杀；通过 **V2 黄金样本（weight=1.0）+ V1 均衡补齐（weight=0.75）** 解决类别失衡。
3. **短高频问句分布偏移坑**：Teacher 默认偏好生成长句，导致「这个保温杯多少钱」被 V1 误判；V2 新增 `short_direct`（3~12 字手机快打风格）彻底修复。
4. **ONNX INT8 动态量化掉点与 `QInt8` 溢出崩溃坑**：朴素 `quantize_dynamic(per_channel=False)` 让 12 层 `bge-base-zh-v1.5` 掉点 **6.3~9.8 pp**；直接切 `per_channel=True + QInt8` 更因动态激活饱和直接崩到 **7%**；最终定位为 **仅量化 `MatMul` + `per_channel=True` + `QUInt8` + 排除 `embeddings`/`classifier`/`pooler`**，实现体积 **390 MB → 146.4 MB（省 62.5%）** 且 **`ecommerce_customer` 零掉点（-0.02pp）、`charging_copilot` 仅掉 0.23pp**。

