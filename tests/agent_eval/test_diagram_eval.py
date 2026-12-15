import base64
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re

import allure
import pytest
import requests

from .evaluation import EvaluationUnavailable, Langfuse, judge
from .canvas import check_canvas_edit
from .graph import check_structure, parse_graph


pytestmark = [pytest.mark.agent_eval, pytest.mark.ai_quality]
CASES = [json.loads(file.read_text(encoding="utf-8"))
         for file in sorted(Path(__file__).with_name("cases").glob("*.json"))]
ASSETS = Path(__file__).with_name("assets")
AGENT_MODEL = "qwen3.7-plus"
TERMINAL_EVENTS = {"run_completed", "run_failed", "run_cancelled"}


@dataclass(frozen=True)
class JudgeSettings:
    base_url: str
    public_key: str = field(repr=False)
    secret_key: str = field(repr=False)
    dashscope_key: str = field(repr=False)
    model: str


@pytest.fixture
def judge_settings():
    keys = ("LANGFUSE_BASE_URL", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "DASHSCOPE_API_KEY")
    missing = [key for key in keys if not os.getenv(key, "").strip()]
    if missing:
        pytest.skip("Agent 评测缺少环境变量：" + ", ".join(missing))
    model = os.getenv("AGENT_EVAL_JUDGE_MODEL", "qwen-plus").strip()
    assert model, "AGENT_EVAL_JUDGE_MODEL 不能为空"
    assert model != AGENT_MODEL, "裁判模型应与被测 Agent 使用的模型不同"
    return JudgeSettings(*(os.environ[key].strip() for key in keys), model=model)


def _unavailable(reason):
    return {"status": "unavailable", "reason": str(reason), "evidence": []}


def _grade(session, model, *, case, rubric, evidence, ids):
    try:
        return judge(session, model, prompt=case["prompt"], rubric=rubric, evidence=evidence, allowed_ids=ids)
    except EvaluationUnavailable as exc:
        return _unavailable(exc)


def _execution_policies(case):
    if case["mode"] == "image":
        rule = (
            "应读取上传的原图，返回可编辑图。允许成功调用 render_drawio_graph 或 validate_drawio_xml "
            "交付，也允许直接返回 XML。图的结构和格式由成图检查判定。"
        )
    else:
        tool = ("edit_drawio_styles" if case.get("edit", {}).get("kind") == "palette"
                else "edit_drawio_structure" if case["mode"] == "canvas" else "render_drawio_graph")
        rule = f"应成功调用 {tool}。允许工具报错后修正；未成功却声称已完成应判为失败。"
    return [
        {"id": "P1", "expectedModel": AGENT_MODEL, "rule": "使用配置的绘图模型。题目不需要外部搜索。"},
        {"id": "P2", "rule": rule},
    ]


@pytest.mark.parametrize("case", CASES, ids=[case["caseId"] for case in CASES])
def test_diagram_eval(case, judge_settings, api_client, request, funded_user, request_id):
    allure.dynamic.title(f'Agent 评测：{case["title"]}')
    allure.dynamic.parameter("case", case["caseId"])
    endpoint = "/api/v1/chat_stream_v2"
    agent = "graph_drawio_agent_id"
    payload = {"requestId": request_id, "userId": funded_user,
               "conversationId": case["caseId"], "message": case["prompt"]}
    before_xml = None
    if case["mode"] == "image":
        endpoint = "/api/v1/analyze_diagram_image_stream"
        agent = "vision_drawio_agent_id"
        image = (ASSETS / case["asset"]).read_bytes()
        payload["imageDataUrl"] = "data:image/png;base64," + base64.b64encode(image).decode("ascii")
        allure.attach(image, name="输入参考图", attachment_type=allure.attachment_type.PNG)
    elif case["mode"] == "canvas":
        before_xml = (ASSETS / case["asset"]).read_text(encoding="utf-8")
        payload["canvasXml"] = before_xml
        allure.attach(before_xml, name="初始画布", attachment_type=allure.attachment_type.XML)
    payload["agentId"] = request.getfixturevalue(agent)
    with api_client.open_sse("POST", endpoint, max_duration=120, json=payload) as stream:
        envelopes = [event["data"] for event in stream]
    assert all(event["requestId"] == request_id for event in envelopes), "SSE 混入了其他请求的事件"
    terminal = [event for event in envelopes if event["type"] in TERMINAL_EVENTS]
    assert len(terminal) == 1, "Agent 应返回一个结束事件"
    completed = terminal[0]["type"] == "run_completed"
    reply = terminal[0]["data"]
    trace_id = next((event["data"].get("traceId", "") for event in envelopes
                     if event["type"] == "trace_context"), "")
    graph = None
    before_graph = None
    canvas_evidence = None
    try:
        if not completed or reply.get("type") != "drawio":
            raise ValueError(f"Agent 未返回图表：{reply.get('message', reply.get('type', terminal[0]['type']))}")
        graph = parse_graph(reply.get("content"))
        structure = check_structure(case, graph)
        if before_xml is not None:
            before_graph = parse_graph(before_xml)
            problems = check_canvas_edit(case["edit"], before_xml, reply["content"])
            if reply.get("canvasPatched") is not True:
                problems.append("后端未确认这是对原画布的局部修改")
            canvas_evidence = {"id": "C1", "requestedEdit": case["edit"], "violations": problems}
            structure["evidence"].append("C1")
            if problems:
                if structure["status"] == "pass":
                    structure["reason"] = "；".join(problems)
                else:
                    structure["reason"] += "；" + "；".join(problems)
                structure["status"] = "fail"
            elif structure["status"] == "pass":
                structure["reason"] += "；原画布保留项检查通过"
    except ValueError as exc:
        structure = {"status": "fail", "reason": str(exc), "evidence": []}
    if isinstance(reply.get("content"), str) and reply.get("type") == "drawio":
        allure.attach(reply["content"], name="生成的 draw.io XML", attachment_type=allure.attachment_type.XML)

    trace_evidence = []
    trace_url = None
    trace_ready = False
    saved, score_errors = [], {}
    model = judge_settings.model
    with requests.Session() as cloud, requests.Session() as judge_api:
        cloud.auth = (judge_settings.public_key, judge_settings.secret_key)
        langfuse = Langfuse(cloud, judge_settings.base_url)
        judge_api.headers["Authorization"] = f"Bearer {judge_settings.dashscope_key}"
        try:
            if not isinstance(trace_id, str) or not re.fullmatch(r"[0-9a-f]{32}", trace_id):
                raise EvaluationUnavailable("SSE 未返回 traceId，请用 Agent 评测配置启动后端")
            tools = [event["data"]["name"] for event in envelopes if event["type"] == "tool_started"]
            trace_evidence, project_id = langfuse.wait_for_trace(trace_id, tools, require_model=completed)
            trace_ready = True
            if project_id:
                trace_url = f"{langfuse.base_url}/project/{project_id}/traces/{trace_id}"
                allure.dynamic.link(trace_url, name="Langfuse 运行记录")

            if any(item.get("model") == model for item in trace_evidence):
                raise EvaluationUnavailable("被测运行使用了裁判模型，请换一个裁判模型")
            policies = _execution_policies(case)
            execution = _grade(
                judge_api, model, case=case, rubric=policies,
                evidence={"observations": trace_evidence, "endEvent": terminal[0]["type"],
                          "readUploadedImage": any(event["type"] == "stage_completed"
                                                   and event["data"].get("name") == "read_uploaded_image"
                                                   for event in envelopes)},
                ids=[item["id"] for item in [*policies, *trace_evidence]],
            )
        except EvaluationUnavailable as exc:
            execution = _unavailable(exc)

        same_model = any(item.get("model") == model for item in trace_evidence)
        if graph is None:
            diagram = _unavailable("没有可解析的图，无法判断业务流程")
        elif same_model:
            diagram = _unavailable("被测运行使用了裁判模型，请换一个裁判模型")
        else:
            literal_evidence = {"generatedGraph": graph, "requiredEdges": case["edges"]}
            evidence_ids = [edge["id"] for edge in [*case["edges"], *graph["edges"]]]
            if canvas_evidence:
                literal_evidence.update({"beforeGraph": before_graph, "canvasVerification": canvas_evidence})
                evidence_ids.append(canvas_evidence["id"])
            diagram = _grade(
                judge_api, model, case=case, rubric=case["diagramRubric"],
                evidence=literal_evidence, ids=evidence_ids,
            )

        scores = {"diagram_structure": structure, "execution_quality": execution, "diagram_quality": diagram}
        if trace_ready:
            for name, verdict in scores.items():
                try:
                    langfuse.save_score(trace_id, name, verdict)
                    saved.append(name)
                except EvaluationUnavailable as exc:
                    score_errors[name] = str(exc)

    report = {
        "caseId": case["caseId"], "title": case["title"], "mode": case["mode"],
        "prompt": case["prompt"], "requestId": request_id,
        "traceId": trace_id or None, "traceUrl": trace_url, "judgeModel": model,
        "expectedEdges": case["edges"], "graph": graph, "observations": trace_evidence,
        "canvasVerification": canvas_evidence,
        "scores": scores, "langfuseScoresSubmitted": saved, "langfuseScoreErrors": score_errors,
    }
    allure.attach(json.dumps(report, ensure_ascii=False, indent=2), name="Agent 评测结果",
                  attachment_type=allure.attachment_type.JSON)
    for name, verdict in scores.items():
        allure.dynamic.parameter(name, verdict["status"], excluded=True)
        print(f'{name}: {verdict["status"]} | {verdict["reason"]}')
    print("Langfuse trace:", trace_url or trace_id or "不可用")
    if score_errors:
        print("Langfuse 评分提交错误：", score_errors)

    assert structure["status"] == "pass", structure["reason"]
