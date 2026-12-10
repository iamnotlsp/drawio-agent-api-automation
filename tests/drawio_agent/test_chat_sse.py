from datetime import datetime
from decimal import Decimal
from uuid import uuid4
from xml.etree import ElementTree

import allure
import pytest

from helpers.diagram_images import build_simple_flowchart_data_url
from testdata import GROUP_BUY_CREDITS, GROUP_BUY_GOODS_ID, GROUP_BUY_GOODS_NAME


TEXT_RUN = "/api/v1/chat_stream_v2"
IMAGE_RUN = "/api/v1/analyze_diagram_image_stream"
SSE_ACCEPT = {"Accept": "text/event-stream"}
TERMINAL_EVENTS = {"run_completed", "run_failed", "run_cancelled"}
pytestmark = pytest.mark.regression


@pytest.fixture
def funded_user(api_client):
    user_id = f"pytest-sse-{uuid4().hex}"
    response = api_client.post("/api/v1/credit/purchase_credit_order", json={
        "userId": user_id,
        "orderId": f"{uuid4().int % 10**12:012d}",
        "outTradeNo": f"{uuid4().int % 10**12:012d}",
        "goodsId": GROUP_BUY_GOODS_ID,
        "goodsName": GROUP_BUY_GOODS_NAME,
        "credits": GROUP_BUY_CREDITS,
        "payPrice": 12.9,
        "paidTime": datetime.now().isoformat(timespec="milliseconds"),
    })
    assert response.status_code == 200
    assert response.json()["code"] == "0000"
    return user_id


def _account_credits(api_client, user_id):
    response = api_client.get(f"/api/v1/credit/query_credit_account/{user_id}")
    assert response.status_code == 200
    result = response.json()
    assert result["code"] == "0000"
    account = result["data"]
    return Decimal(str(account["availableCredits"])), Decimal(str(account["totalUsedCredits"]))


def _run_request(agent_id, user_id, request_id, **fields):
    return {
        "agentId": agent_id,
        "userId": user_id,
        "requestId": request_id,
        "conversationId": "pytest-conversation",
        "message": "请只回复 OK，无需绘图。",
        **fields,
    }


def _read_run(api_client, path, payload, terminal="run_completed"):
    with api_client.open_sse("POST", path, json=payload) as stream:
        events = list(stream)

    assert events, "SSE 没有返回事件"
    assert events[0]["event"] == "run_started"
    assert [event["event"] for event in events if event["event"] in TERMINAL_EVENTS] == [terminal], events
    assert events[-1]["event"] == terminal, events
    for seq, event in enumerate(events, start=1):
        assert event["id"] == str(seq)
        assert event["data"]["seq"] == seq
        assert event["data"]["type"] == event["event"]
        assert event["data"]["requestId"] == payload["requestId"]
    return events[-1]


@pytest.mark.negative
@pytest.mark.parametrize(("path", "agent_fixture"), [
    pytest.param(TEXT_RUN, "graph_drawio_agent_id", id="text"),
    pytest.param(IMAGE_RUN, "vision_drawio_agent_id", id="image"),
])
@allure.title("新版 SSE 对无额度的文本和图片请求发出唯一失败事件")
def test_run_without_credit(api_client, request, path, agent_fixture, no_credit_user_id, request_id):
    agent_id = request.getfixturevalue(agent_fixture)
    payload = _run_request(agent_id, no_credit_user_id, request_id)
    if path == IMAGE_RUN:
        payload["imageDataUrl"] = "invalid-image"

    terminal = _read_run(api_client, path, payload, terminal="run_failed")
    assert "额度不足" in terminal["data"]["data"]["message"]


@allure.title("断开文本 SSE 后按序号续传，原样重发只回放原有事件")
def test_resume_and_replay_run(api_client, graph_drawio_agent_id, no_credit_user_id, request_id):
    payload = _run_request(graph_drawio_agent_id, no_credit_user_id, request_id)
    with api_client.open_sse("POST", TEXT_RUN, json=payload) as stream:
        first = next(stream)
        assert first == {
            "id": "1",
            "event": "run_started",
            "data": {"requestId": request_id, "seq": 1, "type": "run_started", "data": None},
        }

    run_path = f"{TEXT_RUN}/{request_id}"
    with api_client.open_sse("GET", run_path, params={"userId": no_credit_user_id, "after": 1}) as stream:
        resumed = list(stream)

    assert len(resumed) == 1
    assert resumed[0]["id"] == "2"
    assert resumed[0]["event"] == "run_failed"
    assert resumed[0]["data"]["requestId"] == request_id
    assert "额度不足" in resumed[0]["data"]["data"]["message"]
    with api_client.open_sse("POST", TEXT_RUN, json=payload) as stream:
        assert list(stream) == [first, *resumed]


@pytest.mark.negative
@allure.title("同 requestId 更换会话返回冲突，已结束的运行不能取消")
def test_run_conflicts(api_client, graph_drawio_agent_id, no_credit_user_id, request_id):
    payload = _run_request(graph_drawio_agent_id, no_credit_user_id, request_id)
    terminal = _read_run(api_client, TEXT_RUN, payload, terminal="run_failed")

    conflict = api_client.post(TEXT_RUN, headers=SSE_ACCEPT, json={
        **payload, "conversationId": "another-conversation",
    })
    assert conflict.status_code == 409

    stopped = api_client.request("DELETE", f"{TEXT_RUN}/{request_id}", params={"userId": no_credit_user_id})
    assert stopped.status_code == 409
    with api_client.open_sse("GET", f"{TEXT_RUN}/{request_id}",
                             params={"userId": no_credit_user_id, "after": 1}) as stream:
        assert list(stream) == [terminal]


@pytest.mark.negative
@pytest.mark.parametrize("invalid_field", [
    pytest.param({"requestId": "invalid/id"}, id="request-id"),
    pytest.param({"conversationId": "invalid/id"}, id="conversation-id"),
    pytest.param({"message": " "}, id="message"),
])
@allure.title("新版文本 SSE 在建流前拒绝非法参数")
def test_text_rejects_invalid_fields(api_client, graph_drawio_agent_id, no_credit_user_id, request_id, invalid_field):
    payload = _run_request(graph_drawio_agent_id, no_credit_user_id, request_id)
    response = api_client.post(TEXT_RUN, headers=SSE_ACCEPT, json={**payload, **invalid_field})
    assert response.status_code == 400


@pytest.mark.slow
@allure.title("文本运行成功、重复请求回放同一结果且只扣一次额度")
def test_completed_text_run_charges_once(api_client, graph_drawio_agent_id, funded_user, request_id):
    payload = _run_request(graph_drawio_agent_id, funded_user, request_id)
    terminal = _read_run(api_client, TEXT_RUN, payload)
    result = terminal["data"]["data"]
    cost = result["costCredits"]

    assert result["requestId"] == request_id
    assert result["sessionId"]
    assert result["content"]
    assert cost > 0
    assert result["remainingCredits"] == GROUP_BUY_CREDITS - cost
    assert _account_credits(api_client, funded_user) == (GROUP_BUY_CREDITS - cost, cost)

    assert _read_run(api_client, TEXT_RUN, payload) == terminal
    assert _account_credits(api_client, funded_user) == (GROUP_BUY_CREDITS - cost, cost)


@pytest.mark.slow
@allure.title("收到开始事件后取消运行，流收到取消事件且账户未扣费")
def test_cancel_active_run_without_charging(api_client, graph_drawio_agent_id, funded_user, request_id):
    payload = _run_request(
        graph_drawio_agent_id, funded_user, request_id,
        message="请绘制一个包含下单、支付重试、退款和异常通知的完整订单流程图。",
    )
    before = _account_credits(api_client, funded_user)
    with api_client.open_sse("POST", TEXT_RUN, json=payload) as stream:
        first = next(stream)
        assert first["event"] == "run_started"
        cancelled = api_client.request(
            "DELETE", f"{TEXT_RUN}/{request_id}", params={"userId": funded_user}
        )
        assert cancelled.status_code == 204, "未能在运行结算前取消"
        events = list(stream)

    assert [event["event"] for event in events if event["event"] in TERMINAL_EVENTS] == ["run_cancelled"]
    assert events[-1]["event"] == "run_cancelled"
    assert events[-1]["data"]["requestId"] == request_id
    assert _account_credits(api_client, funded_user) == before


@pytest.mark.slow
@allure.title("同一账户的两个会话保持独立，带错 sessionId 时回到自己的会话")
def test_text_run_preserves_conversation_isolation(api_client, graph_drawio_agent_id, funded_user, request_id):
    payload = _run_request(graph_drawio_agent_id, funded_user, request_id, conversationId="chat-a")
    first = _read_run(api_client, TEXT_RUN, payload)["data"]["data"]
    second = _read_run(api_client, TEXT_RUN, {
        **payload, "requestId": f"{request_id}-b", "conversationId": "chat-b",
    })["data"]["data"]
    assert first["sessionId"] != second["sessionId"]

    recovered = _read_run(api_client, TEXT_RUN, {
        **payload,
        "requestId": f"{request_id}-b-recover",
        "conversationId": "chat-b",
        "sessionId": first["sessionId"],
    })["data"]["data"]
    assert recovered["sessionId"] == second["sessionId"]
    used = sum(result["costCredits"] for result in (first, second, recovered))
    assert used > 0
    assert _account_credits(api_client, funded_user) == (GROUP_BUY_CREDITS - used, used)


@pytest.mark.negative
@pytest.mark.parametrize(("fields", "expected_message"), [
    pytest.param({}, "请先上传", id="missing-image"),
    pytest.param({"imageDataUrl": "invalid-image"}, "无法读取图片", id="invalid-image"),
    pytest.param({"sessionId": "nonexistent-vision-session"}, "图片会话已过期", id="expired-session"),
])
@allure.title("新版图片流拒绝缺失或无效图片和已过期会话，额度保持不变")
def test_image_run_invalid_input(api_client, vision_drawio_agent_id, funded_user, request_id, fields, expected_message):
    payload = _run_request(vision_drawio_agent_id, funded_user, request_id, **fields)
    terminal = _read_run(api_client, IMAGE_RUN, payload, terminal="run_failed")
    assert expected_message in terminal["data"]["data"]["message"]
    assert _account_credits(api_client, funded_user) == (GROUP_BUY_CREDITS, 0)


@pytest.mark.slow
@allure.title("图片上传重发不重复扣费，不重传图片的续问复用会话并单独扣费")
def test_image_run_follow_up(api_client, vision_drawio_agent_id, funded_user, request_id):
    payload = _run_request(vision_drawio_agent_id, funded_user, request_id, message="请简要描述图中的流程。")
    upload = {
        **payload, "imageDataUrl": build_simple_flowchart_data_url(),
    }
    completed = _read_run(api_client, IMAGE_RUN, upload)
    first = completed["data"]["data"]
    assert first["content"]
    assert first["sessionId"]
    first_cost = first["costCredits"]
    assert first_cost > 0
    assert first["remainingCredits"] == GROUP_BUY_CREDITS - first_cost

    assert _read_run(api_client, IMAGE_RUN, upload) == completed
    assert _account_credits(api_client, funded_user) == (GROUP_BUY_CREDITS - first_cost, first_cost)

    follow_up = _read_run(api_client, IMAGE_RUN, {
        **payload,
        "requestId": f"{request_id}-follow",
        "sessionId": first["sessionId"],
        "message": "请说明刚才图中箭头的方向。",
    })["data"]["data"]
    assert follow_up["content"]
    assert follow_up["sessionId"] == first["sessionId"]
    assert follow_up["costCredits"] > 0
    used = first_cost + follow_up["costCredits"]
    assert follow_up["remainingCredits"] == GROUP_BUY_CREDITS - used
    assert _account_credits(api_client, funded_user) == (GROUP_BUY_CREDITS - used, used)


@pytest.mark.slow
@pytest.mark.ai_quality
@allure.title("结构化绘图后只修改目标节点，保留其他节点和连线")
def test_drawio_run_edits_only_target_node(api_client, graph_drawio_agent_id, funded_user, request_id):
    payload = _run_request(graph_drawio_agent_id, funded_user, request_id,
                           message="绘制从‘开始’指向‘结束’的流程图，只要两个节点和一条连线。")
    generated = _read_run(api_client, TEXT_RUN, payload)["data"]["data"]
    assert generated["type"] == "drawio"
    before = _canvas_cells(generated["content"])
    starts = [cell for cell in before.values() if cell.get("vertex") == "1" and cell.get("value") == "开始"]
    assert len(starts) == 1, generated["content"]
    target_id = starts[0].attrib["id"]
    assert any(cell.get("edge") == "1" and cell.get("source") == target_id for cell in before.values())

    patched = _read_run(api_client, TEXT_RUN, {
        **payload,
        "requestId": f"{request_id}-edit",
        "sessionId": generated["sessionId"],
        "canvasXml": generated["content"],
        "message": "只把当前画布的‘开始’节点改名为‘启动’，保留其他节点和连线。",
    })["data"]["data"]
    assert patched["type"] == "drawio"
    assert patched["canvasPatched"] is True
    after = _canvas_cells(patched["content"])
    assert after.keys() == before.keys()
    starts[0].set("value", "启动")
    for cell_id, cell in before.items():
        assert ElementTree.canonicalize(ElementTree.tostring(after[cell_id]), strip_text=True) == (
            ElementTree.canonicalize(ElementTree.tostring(cell), strip_text=True)
        ), f"画布元素发生额外变化: {cell_id}"


def _canvas_cells(xml):
    return {cell.attrib["id"]: cell for cell in ElementTree.fromstring(xml).findall(".//root/mxCell")}
