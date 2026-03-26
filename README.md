# Multi-Agent 自动驾驶设备调研助手

这是一个基于 LangChain 的多 Agent 调研脚本，面向 AutowareUniverse 车端部署设备选型。

主要参考文档：[【Multi-agent】智能科研助手实战项目-腾讯云开发者社区-腾讯云](https://cloud.tencent.com/developer/article/2592591)

核心目标：

- 检索设备与部署资料（论文 + 厂商官方来源）
- 生成中文报告（Markdown，接近 Word 报告结构）
- 进行多轮优化（默认 3 轮）
- 自动检查链接有效性并生成检查报告
- 自动沉淀调研复盘（步骤、心得、踩坑）

## 1. 环境准备

推荐环境：Python 3.11（Windows）

1) 创建并激活环境

```powershell
conda create -n my_multi_agent python=3.11
```

2) 安装依赖

```powershell
python -m pip install -U pip
pip install langchain==0.0.332 openai==0.28.1 arxiv tiktoken
```

## 2. 配置 API

编辑 [config.py](config.py)：

```python
api_type = "openai"
api_key = "YOUR_API_KEY"
api_base = "https://dashscope.aliyuncs.com/compatible-mode/v1"
api_version = ""
model_name = "qwen-plus"
```

说明：

- 当前脚本支持 Azure/OpenAI 兼容模式。
- 如使用千问兼容接口，保持 api_type="openai"。

## 3. 运行方法

主脚本： [main_autonomous_device.py](main_autonomous_device.py)

```powershell
python main_autonomous_device.py
```

脚本执行后会完成：

- 三轮调研优化（round1/round2/round3）
- 最终报告落盘
- 链接有效性检查
- 调研复盘记忆更新

## 4. 输出文件说明

- [autonomous_device_recommendation_round1.md](autonomous_device_recommendation_round1.md)：第 1 轮报告
- [autonomous_device_recommendation_round2.md](autonomous_device_recommendation_round2.md)：第 2 轮报告
- [autonomous_device_recommendation_round3.md](autonomous_device_recommendation_round3.md)：第 3 轮报告，最终报告
- [autonomous_device_recommendation_link_check.md](autonomous_device_recommendation_link_check.md)：链接有效性检查结果
- [research_memory.md](research_memory.md)：每次调研的步骤/心得/踩坑沉淀

## 5. 如何修改调研主题

在 [main_autonomous_device.py](main_autonomous_device.py) 的 `main()` 中修改 `topic` 变量即可：

```python
topic = "你的新调研主题"
```

建议主题写法（更容易检索到有效来源）：
- 说明应用场景：如 Robotaxi / 物流园区 / 矿区
- 说明设备范围：如 AGX Orin / Thor / x86+RTX
- 说明约束条件：如 2025-2026、预算区间、传感器类型

示例：

```python
topic = "Robotaxi 场景车端计算平台选型：对比 AGX Orin、Jetson Thor 与 x86+RTX，覆盖 LiDAR+Camera+Radar 融合与端到端规控部署（2025-2026）"
```

修改后重新运行：

```powershell
python main_autonomous_device.py
```

## 6. 调研方法简介

本项目采用“检索 -> 结构化 -> 规划 -> 复盘”的多 Agent 方法：

1) 检索 Agent：收集论文与官方资料来源
2) 分析 Agent：抽取设备参数、案例、模型体量等结构化信息
3) 规划 Agent：输出分层推荐和采购建议
4) 后处理：链接检查、报告修复、经验沉淀

优点：

- 输出结构稳定，便于汇报和追溯
- 自动保留历史经验，后续调研效率更高
- 能识别并修复部分无效链接

局限：

- 公开网页可访问性受网络与站点策略影响
- 非公开数据（真实成交价、内部交付案例）可能缺失
- 仍建议人工复核关键结论和采购决策
