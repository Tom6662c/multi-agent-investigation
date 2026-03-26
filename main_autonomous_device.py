from config import api_type, api_key, api_base, api_version, model_name
from datetime import datetime
import re
import os
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError

from langchain.chat_models import AzureChatOpenAI, ChatOpenAI
from langchain.agents import (
    initialize_agent,
    AgentType,
    Tool,
)
from langchain.utilities import ArxivAPIWrapper
from langchain.prompts import PromptTemplate
from langchain.chains import LLMChain


def extract_urls(text: str):
    return sorted(set(re.findall(r"https?://[^\s)\]>\"']+", text)))


def check_url_once(url: str, timeout: int = 8):
    soft_ok_codes = {401, 403, 405, 406, 429}
    try:
        req = Request(url, method="HEAD", headers={"User-Agent": "Mozilla/5.0"})
        with urlopen(req, timeout=timeout) as resp:
            code = getattr(resp, "status", None) or resp.getcode()
            return True, int(code), "HEAD"
    except Exception:
        try:
            req = Request(url, method="GET", headers={"User-Agent": "Mozilla/5.0"})
            with urlopen(req, timeout=timeout) as resp:
                code = getattr(resp, "status", None) or resp.getcode()
                return True, int(code), "GET"
        except HTTPError as e:
            code = int(e.code)
            if code in soft_ok_codes:
                return True, code, "GET"
            return False, code, "GET"
        except URLError:
            return False, 0, "GET"
        except Exception:
            return False, 0, "GET"


def validate_urls_in_text(text: str):
    urls = extract_urls(text)
    results = []
    for u in urls:
        ok, code, method = check_url_once(u)
        results.append((u, ok, code, method))
    total = len(results)
    ok_count = sum(1 for _, ok, _, _ in results if ok)
    fail_count = total - ok_count
    ok_ratio = (ok_count / total) if total else 1.0
    return results, total, ok_count, fail_count, ok_ratio


def validate_urls_and_write_report(markdown_file: str, report_file: str):
    with open(markdown_file, "r", encoding="utf-8") as f:
        content = f.read()

    results, total, ok_count, fail_count, _ = validate_urls_in_text(content)

    lines = [
        "# 链接有效性检查报告\n",
        f"- 检查时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n",
        f"- 检查文件: {markdown_file}\n",
        f"- URL 总数: {total}\n",
        f"- 可访问: {ok_count}\n",
        f"- 不可访问: {fail_count}\n\n",
        "## 逐条结果\n",
    ]

    if not results:
        lines.append("未检测到 URL。\n")
    else:
        for u, ok, code, method in results:
            status = "OK" if ok else "FAIL"
            code_text = str(code) if code else "N/A"
            lines.append(f"- [{status}] ({method}, {code_text}) {u}\n")

    with open(report_file, "w", encoding="utf-8") as f:
        f.write("".join(lines))

    return total, ok_count, fail_count


def load_research_memory(memory_file: str, max_chars: int = 6000):
    if not os.path.exists(memory_file):
        return ""
    with open(memory_file, "r", encoding="utf-8") as f:
        content = f.read().strip()
    if not content:
        return ""
    # Keep only recent memory slice to avoid prompt bloat.
    return content[-max_chars:]


def build_research_retrospective(llm, topic: str, final_report: str, link_report: str):
    chain = LLMChain(
        llm=llm,
        prompt=PromptTemplate(
            input_variables=["topic", "final_report", "link_report"],
            template=(
                "你是研究流程复盘助手。"
                "请根据本次报告与链接检查结果，输出可复用复盘，Markdown 格式，中文。\n"
                "必须包含这四部分：\n"
                "1) 本次步骤（3-8条）\n"
                "2) 关键心得（3-6条）\n"
                "3) 踩过的坑与规避方法（至少3条）\n"
                "4) 下次可直接复用的执行清单（含 query 模板与链接筛选规则）\n\n"
                "主题：{topic}\n\n"
                "本次最终报告：\n{final_report}\n\n"
                "链接检查报告：\n{link_report}"
            ),
        ),
    )
    return chain.run(topic=topic, final_report=final_report, link_report=link_report)


def append_research_memory(memory_file: str, topic: str, retrospective: str):
    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    block = (
        "\n\n---\n"
        f"## 复盘时间\n{ts}\n\n"
        f"## 调研主题\n{topic}\n\n"
        f"{retrospective}\n"
    )
    with open(memory_file, "a", encoding="utf-8") as f:
        f.write(block)


def repair_report_links(llm, report_markdown: str, min_ok_ratio: float = 0.8, max_rounds: int = 2):
    current = report_markdown
    chain = LLMChain(
        llm=llm,
        prompt=PromptTemplate(
            input_variables=["report", "invalid_urls"],
            template=(
                "你是一名技术编辑，请只修复报告中的来源链接质量问题。\n"
                "要求：\n"
                "1) 删除或替换无效 URL；\n"
                "2) 优先替换为可长期访问的官方来源主页或官方文档页；\n"
                "3) 不要编造具体子页面；无法确认时使用站点主页并标注“待厂商确认”；\n"
                "4) 保留原有报告结构和结论，不要大幅改写内容；\n"
                "5) 输出完整 Markdown。\n\n"
                "检测到的疑似无效 URL：\n{invalid_urls}\n\n"
                "原报告：\n{report}"
            ),
        ),
    )

    for _ in range(max_rounds):
        results, total, _, _, ratio = validate_urls_in_text(current)
        if total == 0 or ratio >= min_ok_ratio:
            return current, results

        bad = [u for u, ok, _, _ in results if not ok]
        repaired = chain.run(report=current, invalid_urls="\n".join(bad))
        if repaired and repaired.strip():
            current = repaired

    final_results, _, _, _, _ = validate_urls_in_text(current)
    return current, final_results


def build_llm():
    if str(api_type).lower() == "azure":
        return AzureChatOpenAI(
            openai_api_base=api_base,
            openai_api_version=api_version,
            deployment_name=model_name,
            openai_api_key=api_key,
            openai_api_type=api_type,
            temperature=0.2,
        )

    return ChatOpenAI(
        openai_api_base=api_base,
        openai_api_key=api_key,
        openai_api_type="open_ai",
        model_name=model_name,
        temperature=0.2,
    )


def build_base_tools():
    arxiv = ArxivAPIWrapper(top_k_results=20, load_max_docs=20)

    def simplify_arxiv_query(query: str) -> str:
        # arXiv API is sensitive to long boolean expressions; keep concise keywords.
        cleaned = re.sub(r"[\(\)\[\]\{\}\"']", " ", query)
        cleaned = re.sub(r"\b(AND|OR|NOT)\b", " ", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        return cleaned[:220]

    def safe_arxiv_search(query: str) -> str:
        candidates = [
            query,
            simplify_arxiv_query(query),
            "Autoware Universe edge computing sensor fusion autonomous driving",
            "Jetson Orin autonomous driving perception planning deployment",
        ]
        seen = set()
        last_error = None

        for q in candidates:
            if not q or q in seen:
                continue
            seen.add(q)
            try:
                return arxiv.run(q)
            except Exception as e:
                last_error = e

        return (
            "arXiv 检索暂时失败（已自动重试多组简化 query）。"
            f"最后错误: {last_error}. "
            "请改用更短的英文关键词继续检索，例如："
            "'Autoware sensor fusion', 'Jetson Orin autonomous driving'。"
        )

    arxiv_tool = Tool(
        name="arxiv_search",
        func=safe_arxiv_search,
        description=(
            "检索自动驾驶边缘计算、车载AI算力平台、Autoware相关论文与公开技术资料，"
            "优先 2025-2026 年，若不足再补充 2023-2024。"
            "输入简洁英文关键词，不要使用超长布尔表达式。"
        ),
    )

    def vendor_source_scout(_: str) -> str:
        return (
            "非 arXiv 官方资料渠道建议（优先用于 2025-2026 最新信息）:\n"
            "1) NVIDIA Jetson/Thor 官方文档与产品页: https://developer.nvidia.com/embedded-computing\n"
            "2) NVIDIA DRIVE 平台文档: https://developer.nvidia.com/drive\n"
            "3) Autoware Foundation 官方文档: https://autowarefoundation.github.io/\n"
            "4) ROS 2 官方文档: https://docs.ros.org/\n"
            "5) Open Robotics Discourse: https://discourse.ros.org/\n"
            "6) Autoware Universe 仓库与文档: https://github.com/autowarefoundation/autoware\n"
            "7) AWS RoboMaker / 边缘机器人案例: https://aws.amazon.com/robomaker/\n"
            "8) Microsoft IoT Edge / Azure 边缘案例: https://learn.microsoft.com/azure/iot-edge/\n"
            "9) Intel Edge AI 参考设计: https://www.intel.com/content/www/us/en/artificial-intelligence/edge-ai.html\n"
            "10) Qualcomm Robotics RB 平台资料: https://www.qualcomm.com/developer/hardware/robotics\n"
            "11) ADLINK 边缘AI平台: https://www.adlinktech.com/\n"
            "12) Advantech 工业边缘计算: https://www.advantech.com/\n"
            "13) Neousys 车载/边缘GPU工控机: https://www.neousys-tech.com/\n"
            "14) AAEON 嵌入式AI平台: https://www.aaeon.com/\n"
            "15) 地平线开发者与产品资料: https://developer.horizon.cc/\n"
            "16) 华为 MDC 与智能驾驶平台资料: https://www.huawei.com/\n"
            "17) Black Sesame Technologies 平台资料: https://www.blacksesame.com/\n"
            "18) Ambarella CVflow 自动驾驶平台: https://www.ambarella.com/\n"
            "19) NVIDIA 开发者论坛（部署经验）: https://forums.developer.nvidia.com/\n"
            "20) Autoware 社区与 WG 资料: https://autoware.org/\n"
            "要求: 选型报告需给出来源类型（论文/官方文档/产品页/白皮书/部署案例）与可访问 URL，并标注年份。"
        )

    vendor_tool = Tool(
        name="vendor_source_scout",
        func=vendor_source_scout,
        description="提供非 arXiv 的厂商官方资料渠道与检索方向，用于补齐 2025-2026 信息。",
    )

    return arxiv_tool, vendor_tool


def build_paper_hunter_agent(llm, arxiv_tool, vendor_tool):
    agent = initialize_agent(
        tools=[arxiv_tool, vendor_tool],
        llm=llm,
        agent=AgentType.CHAT_ZERO_SHOT_REACT_DESCRIPTION,
        verbose=True,
        handle_parsing_errors=True,
    )
    tool = Tool(
        name="paper_hunter_agent",
        func=agent.run,
        description="资料检索 Agent，用于根据主题检索边缘计算设备与自动驾驶部署相关资料。",
    )
    return agent, tool


def build_paper_analyst_tool(llm):
    prompt = PromptTemplate(
        input_variables=["paper_info"],
        template=(
            "你是一名自动驾驶系统架构顾问。"
            "请根据下面资料，抽取可用于车端部署的候选设备并做结构化总结。"
            "以 JSON 数组输出，每个元素包含字段："
            'device_name, brand, ai_compute, gpu_cpu, memory, storage, io_ports, network, power, thermal, price_range, after_sales, technical_support, use_cases, supported_models, model_size_range, pros, cons, source_notes, source_urls, deployment_case_urls。\n\n'
            "要求：source_urls 与 deployment_case_urls 必须给出可访问的完整 URL（http/https），不要只写站点名。\n\n"
            "资料内容：\n{paper_info}\n"
        ),
    )
    chain = LLMChain(llm=llm, prompt=prompt)

    def analyze(paper_info: str) -> str:
        return chain.run(paper_info=paper_info)

    tool = Tool(
        name="paper_analyst_agent",
        func=analyze,
        description="设备分析 Agent，将检索资料转为结构化设备清单 JSON。",
    )
    return tool


def build_experiment_planner_tool(llm):
    prompt = PromptTemplate(
        input_variables=["paper_summary_json"],
        template=(
            "下面是候选设备的结构化总结（JSON）：\n{paper_summary_json}\n\n"
            "场景约束："
            "需要在边缘化设备运行 AutowareUniverse，"
            "并处理实车常规传感器输入（相机、激光雷达、毫米波雷达、GNSS/IMU、CAN/以太网）。"
            "后续将逐步替换为主流感知网络与规控端到端网络，因此需要预留充足算力与内存。\n\n"
            "请输出中文 Markdown，风格尽量接近 Word 技术报告，必须包含以下章节与内容：\n"
            "1) 封面信息：报告标题、日期、作者角色（自动驾驶系统架构顾问）；\n"
            "2) 执行摘要：3-6 条结论；\n"
            "3) 设备全量对比（至少 6 个平台）：必须包含 NVIDIA Jetson AGX Orin、NVIDIA Jetson Thor，并尽量补充 Orin NX、DRIVE AGX Orin、x86+RTX A系列工控机、国产替代平台；\n"
            "4) 对比表字段：算力、显存/内存、外设端口、网络、功耗、价格区间、品牌售后、技术支持；\n"
            "5) 使用案例：每个平台给出至少 1 个典型落地场景（Robotaxi/园区物流/矿区/港口/干线物流等）；\n"
            "   每个案例都要提供“部署实例源地址 URL”（可点击，完整 http/https）。\n"
            "6) 模型清单与体量：给出建议模型名称和参数规模范围（例如 BEVFusion、CenterPoint、YOLOv8、OccNet、端到端规控网络；参数量用 B/M 或近似范围）；\n"
            "7) 分预算分层推荐（低/中/高）与采购建议（主推+备选+淘汰理由）；\n"
            "8) 风险与落地建议（散热、电源冗余、时钟同步、软件兼容、供应链、备件与维保）。\n"
            "9) 时效性校验：关键结论后标注信息年份；报告中 2025/2026 信息占比不低于 60%，不足时给出缺口说明。\n"
            "10) 来源校验：每个关键结论标注来源类型（论文/官方文档/产品页/白皮书）。\n"
            "11) 报告末尾增加“来源链接汇总”章节："
            "按 论文来源、厂商资料、部署案例 三类分组列出 URL，避免重复链接。\n"
            "12) 链接稳定性优先：优先引用官方主页、官方文档目录页或稳定产品主页；"
            "不要编造不可验证的深层子页面 URL。\n"
            "注意：若某设备数据缺失，明确标注“待厂商确认”，不要编造。"
        ),
    )
    chain = LLMChain(llm=llm, prompt=prompt)

    def plan(paper_summary_json: str) -> str:
        return chain.run(paper_summary_json=paper_summary_json)

    tool = Tool(
        name="experiment_planner_agent",
        func=plan,
        description="选型规划 Agent，根据设备 JSON 输出分层推荐与采购建议。",
    )
    return tool


def build_supervisor(llm, paper_hunter_tool, paper_analyst_tool, experiment_planner_tool):
    tools = [paper_hunter_tool, paper_analyst_tool, experiment_planner_tool]

    system_msg = """
你是自动驾驶硬件选型总控 Agent，需要调用其他子 Agent 完成任务：
1. 先调用 paper_hunter_agent 检索 Autoware 与车载边缘计算相关资料；
2. 再调用 paper_analyst_agent 输出候选设备结构化总结；
3. 最后调用 experiment_planner_agent 给出分层推荐和采购建议。

检索时效性约束：
1. 优先使用 2025-2026 年资料；
2. 若 2025-2026 资料不足，再补充 2023-2024；
3. 最终关键结论必须标注年份，且 2025/2026 信息占比不少于 60%。

来源与链接约束：
1. 关键结论必须附来源 URL；
2. 部署实例必须附“部署实例源地址 URL”；
3. 至少覆盖 10 个不同网址来源（避免全部来自单一站点）。

工具调用格式约束：
1. 你的 Action Input 必须是字符串。
2. 如果需要传递结构化数据，先将其序列化为 JSON 字符串再传入。
3. 不要把 list 或 dict 直接作为 action_input。
4. 对 arxiv_search 使用短 query（关键词形式），避免复杂括号/AND/OR 组合。

最终输出请包含：
(A) 候选设备清单与关键参数简表
(B) JSON 形式的设备结构化总结（可以缩写）
(C) 分层推荐、预算建议、售后与技术支持结论
(D) 使用案例与模型名称/模型体量建议
"""

    supervisor = initialize_agent(
        tools=tools,
        llm=llm,
        agent=AgentType.CHAT_ZERO_SHOT_REACT_DESCRIPTION,
        verbose=True,
        handle_parsing_errors=True,
        agent_kwargs={"system_message": system_msg},
    )
    return supervisor


def main():
    llm = build_llm()
    arxiv_tool, vendor_tool = build_base_tools()

    _, paper_hunter_tool = build_paper_hunter_agent(llm, arxiv_tool, vendor_tool)
    paper_analyst_tool = build_paper_analyst_tool(llm)
    experiment_planner_tool = build_experiment_planner_tool(llm)

    supervisor = build_supervisor(
        llm,
        paper_hunter_tool,
        paper_analyst_tool,
        experiment_planner_tool,
    )

    topic = "AutowareUniverse 车端部署设备选型：扩展对比 AGX Orin、Jetson Thor 等平台，覆盖实车传感器接入与未来端到端网络演进"
    memory_file = "research_memory.md"
    memory_context = load_research_memory(memory_file)

    base_query = (
        f"请围绕主题「{topic}」，完成："
        "资料检索 + 设备结构化总结 + 中文报告式分层推荐（含使用案例与模型体量）。"
        "时间约束：优先使用 2025-2026 年资料；若不足可补 2023-2024。"
        "结论要求：关键结论标注年份，且 2025/2026 信息占比 >= 60%。"
        "来源要求：给出完整 URL，尤其是部署实例 URL，并尽量覆盖更多不同网站。"
    )

    if memory_context:
        base_query += (
            "\n\n以下是历史复盘记忆，请优先复用有效做法并规避已知问题：\n"
            f"{memory_context}"
        )

    total_rounds = 3
    previous_output_file = ""
    result = ""

    for round_idx in range(1, total_rounds + 1):
        if round_idx == 1:
            query = base_query
        else:
            with open(previous_output_file, "r", encoding="utf-8") as f:
                prev_markdown = f.read()

            query = (
                f"这是第 {round_idx} 轮优化。请读取并基于上一轮报告继续优化，目标是更完整、更可落地。\n\n"
                "优化要求：\n"
                "1) 补全设备对比维度，确保至少 6 个平台且包含 AGX Orin 与 Jetson Thor；\n"
                "2) 强化价格、售后、技术支持、采购风险与替代方案；\n"
                "3) 每个平台补充使用案例，以及建议模型名称和模型体量范围；\n"
                "4) 对不确定数据明确标注“待厂商确认”；\n"
                "5) 保持中文、Word 报告风格，结构清晰可直接汇报；\n"
                "6) 关键结论标注年份，确保 2025/2026 信息占比 >= 60%，不足时说明原因；\n"
                "7) 补充非 arXiv 来源（厂商官方文档/产品页/白皮书）并标注来源类型；\n"
                "8) 为关键结论和部署实例附完整 URL，且至少覆盖 10 个不同网站；\n"
                "9) 在报告末尾给出“来源链接汇总（论文/厂商资料/部署案例）”。\n\n"
                f"主题：{topic}\n\n"
                "上一轮报告如下：\n"
                f"{prev_markdown}"
            )
            if memory_context:
                query += (
                    "\n\n历史复盘记忆（用于减少重复踩坑）：\n"
                    f"{memory_context}"
                )

        result = supervisor.run(query)
        round_output_file = f"autonomous_device_recommendation_round{round_idx}.md"
        markdown_content = (
            "# 自动驾驶边缘设备选型技术报告\n\n"
            f"- 生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"- 主题: {topic}\n"
            f"- 优化轮次: 第 {round_idx} / {total_rounds} 轮\n\n"
            "## 执行结果\n\n"
            f"{result}\n"
        )
        with open(round_output_file, "w", encoding="utf-8") as f:
            f.write(markdown_content)

        previous_output_file = round_output_file
        print(f"\n第 {round_idx} 轮结果已保存到: {round_output_file}")

    print("\n===== 最终结果（第3轮）=====\n")
    print(result)

    output_file = "autonomous_device_recommendation.md"
    with open(previous_output_file, "r", encoding="utf-8") as f:
        final_markdown = f.read()

    repaired_markdown, _ = repair_report_links(llm, final_markdown, min_ok_ratio=0.8, max_rounds=2)

    with open(output_file, "w", encoding="utf-8") as f:
        f.write(repaired_markdown)

    print(f"\n最终结果已保存到: {output_file}")

    link_report_file = "autonomous_device_recommendation_link_check.md"
    total, ok_count, fail_count = validate_urls_and_write_report(output_file, link_report_file)
    print(
        f"链接检查完成: 总计 {total}，可访问 {ok_count}，不可访问 {fail_count}。"
    )
    print(f"链接检查报告已保存到: {link_report_file}")

    with open(link_report_file, "r", encoding="utf-8") as f:
        link_report_content = f.read()

    retrospective = build_research_retrospective(llm, topic, repaired_markdown, link_report_content)
    append_research_memory(memory_file, topic, retrospective)
    print(f"调研复盘记忆已更新: {memory_file}")


if __name__ == "__main__":
    main()

